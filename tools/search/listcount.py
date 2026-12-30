# -*- coding: utf-8 -*-
"""列表页区间计数：给一个栏目列表首页 + 日期区间，自动翻页数出区间内的条目数。

典型题：「进入某学院官网，统计该栏目 2024-08-01 至 2024-09-30 共发布多少条通知？」
这类栏目往往 6 条/页、几十页才到目标月份；模型的 web_fetch 预算（10 次）根本翻不完，
逐页手动翻还会被正文抽取截断。这里把「翻页 + 抽日期 + 计数」收进一次工具调用：
- 分页模板从首页 URL 推断（list2.htm、index_2.htm、?page=2 等），推不出就跟「下一页」链；
- 并发按批翻页，命中「比区间起点更早的日期」就停，避免把整个站翻完；
- 列表页没有日期文字时，回退从详情链接里的 /2024/0909/ 取日期；
- 只认「装日期条目最多的那个列表容器」，页头页脚导航里的日期不会混进来。
"""
import concurrent.futures as cf
import re
import time
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests

from .textutil import HEADERS, clean, make_soup

_DATE_RE = re.compile(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
_HREF_DATE_RE = re.compile(r"/(20\d{2})/(\d{2})(\d{2})/")
_TOTAL_PAGES_RE = re.compile(r"页码\s*\d+\s*/\s*(\d+)|/\s*(\d+)\s*页|共\s*(\d+)\s*页")


def _norm(y, m, d):
    y, m, d = int(y), int(m), int(d)
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return ""
    return "%04d-%02d-%02d" % (y, m, d)


def norm_date(text):
    m = _DATE_RE.search(str(text or ""))
    return _norm(*m.groups()) if m else ""


def _get(url, timeout=8):
    r = requests.get(url, headers=HEADERS, timeout=timeout)
    if r.status_code >= 400:
        return ""
    if not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = r.apparent_encoding
    return r.text or ""


def _date_of_block(node):
    """一个条目块里的日期：先看文字，再看链接里的 /YYYY/MMDD/。"""
    txt = node.get_text(" ", strip=True)
    m = _DATE_RE.search(txt)
    if m:
        return _norm(*m.groups())
    for a in node.find_all("a", href=True):
        hm = _HREF_DATE_RE.search(a["href"])
        if hm:
            return _norm(*hm.groups())
    return ""


def _item_of_block(block):
    date = _date_of_block(block)
    if not date:
        return None
    a = block.find("a", href=True)
    title, href = "", ""
    if a:
        title = clean(a.get("title") or a.get_text(" ", strip=True))
        href = a.get("href") or ""
    return {"date": date, "title": title[:100], "href": href}


def parse_items(html):
    """从列表页 HTML 抽条目 [{date,title,href}]。"""
    soup = make_soup(html or "")
    best = []
    for node in soup.find_all(["ul", "ol", "tbody", "div"]):
        children = node.find_all(["li", "tr"], recursive=False)
        if not children:
            continue
        got = []
        for ch in children:
            it = _item_of_block(ch)
            if it:
                got.append(it)
        if len(got) > len(best):
            best = got
    if len(best) >= 2:
        return best
    # 退化 1：所有 li / tr
    items, seen = [], set()
    for li in soup.find_all(["li", "tr"]):
        it = _item_of_block(li)
        if not it:
            continue
        key = (it["date"], it["title"], it["href"])
        if key in seen:
            continue
        seen.add(key)
        items.append(it)
    if items:
        return items
    # 退化 2：全页日期
    for m in _DATE_RE.finditer(soup.get_text(" ", strip=True)):
        d = _norm(*m.groups())
        if d:
            items.append({"date": d, "title": "", "href": ""})
    return items


def _page_number(url):
    """从当前 URL 推断它是第几页（list.htm=1，list3.htm=3，?page=3）。"""
    path = urlsplit(url).path
    m = re.search(r"(?:list|index)[_-]?(\d+)\.(?:s?html?|aspx|jsp|php)$", path, re.I)
    if m:
        return int(m.group(1))
    qs = dict(parse_qsl(urlsplit(url).query))
    for k in ("page", "p", "pageNum", "pageNo", "current"):
        if k in qs and qs[k].isdigit():
            return int(qs[k])
    if re.search(r"(?:list|index)\.(?:s?html?|aspx|jsp|php)$", path, re.I):
        return 1
    return None


def _make_page_url(base, n):
    """按列表首页 URL 的形态生成第 n 页 URL；无法推断返回 None。"""
    parts = urlsplit(base)
    path = parts.path
    m = re.search(r"^(.*?)(list|index)(?:[_-]?\d+)?(\.(?:s?html?|aspx|jsp|php))$", path, re.I)
    if m:
        prefix, word, ext = m.group(1), m.group(2), m.group(3)
        if n <= 1:
            return urlunsplit((parts.scheme, parts.netloc, prefix + word + ext, parts.query, ""))
        return urlunsplit((parts.scheme, parts.netloc, "%s%s%d%s" % (prefix, word, n, ext),
                           parts.query, ""))
    qs = parse_qsl(parts.query, keep_blank_values=True)
    keys = [k for k, _ in qs if k in ("page", "p", "pageNum", "pageNo", "current")]
    if keys:
        k = keys[0]
        qs = [(kk, str(n) if kk == k else vv) for kk, vv in qs]
        return urlunsplit((parts.scheme, parts.netloc, path, urlencode(qs), ""))
    if n <= 1:
        return base
    return None


def _total_pages(html):
    m = _TOTAL_PAGES_RE.search(clean(make_soup(html or "").get_text(" ", strip=True)))
    if not m:
        return 0
    for g in m.groups():
        if g and g.isdigit():
            return int(g)
    return 0


def _next_link(html, base):
    soup = make_soup(html or "")
    for a in soup.find_all("a", href=True):
        t = clean(a.get_text(" ", strip=True))
        if "下一页" in t or t in ("下页", ">", "»", "下一頁", "下一页>>"):
            return urljoin(base, a["href"])
    return None


def count_list(url, start, end, max_pages=80, time_budget=40.0, workers=6):
    """抓取栏目列表并统计 start<=date<=end 的条目。返回 dict（可直接 json.dumps 给模型）。"""
    t0 = time.time()
    start, end = norm_date(start), norm_date(end)
    if not start or not end:
        return {"ok": False, "type": "list_count",
                "error": "count_from / count_to 需要 YYYY-MM-DD 格式的日期"}
    if start > end:
        start, end = end, start

    html = _get(url, timeout=10)
    if not html:
        return {"ok": False, "type": "list_count",
                "error": "列表首页抓取失败（HTTP 错误或超时）: %s" % url}
    first_items = parse_items(html)
    if not first_items:
        return {"ok": False, "type": "list_count",
                "error": "这个页面上没解析到带日期的列表条目（列表页可能不显示日期，或列表由 JS 渲染）",
                "hint": "换栏目的列表页 URL（如通知公告首页），或改用 web_search 找转载的条数"}

    n0 = _page_number(url) or 1
    base_url = url
    if n0 > 1:
        parts = urlsplit(url)
        m = re.search(r"(.*?)(list|index)[_-]?\d+(\.(?:s?html?|aspx|jsp|php))$", parts.path, re.I)
        if m:
            base_url = urlunsplit((parts.scheme, parts.netloc, m.group(1) + m.group(2) + m.group(3),
                                   parts.query, ""))
    total = _total_pages(html)
    cap = min(max_pages, total) if total else max_pages
    template_ok = _make_page_url(base_url, 2) is not None
    cache = {n0: first_items}

    def fetch(n):
        u = _make_page_url(base_url, n)
        if not u:
            return n, []
        try:
            h = _get(u, timeout=8)
        except Exception:
            h = ""
        if not h:
            return n, None
        return n, parse_items(h)

    stop_at = None
    empty_streak = 0
    if template_ok:
        todo = [n for n in range(1, cap + 1) if n != n0]
        idx = 0
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            while stop_at is None and idx < len(todo) and time.time() - t0 < time_budget:
                batch = todo[idx: idx + workers]
                idx += workers
                futs = [ex.submit(fetch, n) for n in batch]
                got_any = False
                for fut in futs:
                    try:
                        n, items = fut.result()
                    except Exception:
                        items = None
                    if items is None or not items:
                        empty_streak += 1
                        continue
                    empty_streak = 0
                    cache[n] = items
                    got_any = True
                    if min(it["date"] for it in items) < start:
                        stop_at = "old"
                if not got_any and empty_streak >= 3:
                    stop_at = "empty"
    else:
        cur, cur_html, n = url, html, n0
        while stop_at is None and time.time() - t0 < time_budget and len(cache) < cap:
            nxt = _next_link(cur_html, cur)
            if not nxt or nxt == cur:
                break
            try:
                cur_html = _get(nxt, timeout=8)
            except Exception:
                cur_html = ""
            if not cur_html:
                break
            its = parse_items(cur_html)
            if not its:
                break
            n += 1
            cache[n] = its
            cur = nxt
            if min(it["date"] for it in its) < start:
                stop_at = "old"

    all_items, seen = [], set()
    for n in sorted(cache):
        for it in cache[n]:
            key = (it["date"], it["title"], it.get("href", ""))
            if key in seen:
                continue
            seen.add(key)
            all_items.append(it)
    hit = [it for it in all_items if start <= it["date"] <= end]
    hit.sort(key=lambda x: x["date"], reverse=True)

    out = {
        "ok": True,
        "type": "list_count",
        "url": url,
        "start": start,
        "end": end,
        "count": len(hit),
        "pages_scanned": len(cache),
        "pages": [min(cache), max(cache)] if cache else [],
        "items": [{"date": it["date"], "title": it["title"]} for it in hit],
        "note": ("已自动按分页翻页、逐条按日期统计：count 即落在 %s ~ %s（含首尾）的条目数。"
                 "items 是命中的逐条日期与标题，可直接引用；不要再用 web_fetch 逐页翻。" % (start, end)),
    }
    if not template_ok:
        out["note"] += "（分页无固定模板，已按「下一页」链顺序翻到第 %d 页附近）" % max(cache)
    return out
