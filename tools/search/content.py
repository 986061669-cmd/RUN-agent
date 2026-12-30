# -*- coding: utf-8 -*-
"""正文精读层。

搜索摘要只有一两句话，回答"为什么/怎么回事"时信息量远远不够；
但让模型自己去 web_fetch 又要多一轮往返。这里在搜索内部就把最相关的
2~3 条结果抓下来，抽正文 + 挑出"直接回答这个问题"的原句，一起塞给模型。

抽出正文的做法是简化版 readability：先按段落做文本密度打分，
取密度最高的容器，再回退到全页 <p> 聚合。
"""
import concurrent.futures as cf
import html as html_mod
import re

import requests

from .cache import PAGE_CACHE, TTL_PAGE
from .textutil import HEADERS, clean, grams, make_soup, overlap

_BOILERPLATE = ("script", "style", "noscript", "nav", "footer", "aside", "form",
                "svg", "iframe", "header", "button", "select", "figure")

_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;])|(?<=[.!?])\s+|\n+")
_JUNK_LINE = re.compile(
    r"(登录|注册|下载APP|责任编辑|扫码|点击查看|原标题|来源：|编辑：|声明：|免责声明|版权所有|"
    r"热门推荐|相关阅读|上一篇|下一篇|返回首页|©|Copyright|All Rights Reserved)"
)


def _table_rows(soup, max_rows=120, max_cell=60):
    """把页面里的 <table> 还原成一行行「单元格 | 单元格」。

    财报 / 业绩公告 / 统计公报的明细数字几乎都在表格里，而且是短单元格
    （"Listing expenses"、"5,733"、"2,943"）。正文段落抽取会按"太短 / 没标点"
    把它们全过滤掉——页面抓成功了，数字却看不到。表格行单独抽出来，
    并标明用 | 分列，模型才能把科目名和数值对上行。
    """
    rows = []
    for tbl in soup.find_all("table"):
        trs = tbl.find_all("tr")
        if len(trs) < 2:          # 单行表格多半是布局用的
            continue
        got = []
        for tr in trs:
            cells = []
            for cell in tr.find_all(["td", "th"]):
                if cell.find("table"):     # 嵌套表格交给它自己的 <tr> 处理
                    continue
                t = clean(cell.get_text(" ", strip=True))
                if t:
                    cells.append(t[:max_cell])
            if cells:
                got.append(" | ".join(cells)[:240])
        if not got:
            continue
        # 没有数字的表格一般是导航 / 版权布局，不是数据表
        if not any(re.search(r"\d", r) for r in got):
            continue
        rows.extend(got)
        if len(rows) >= max_rows:
            rows = rows[:max_rows]
            break
    seen, out = set(), []
    for r in rows:
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


def _extract(html):
    """返回 (title, 正文, 表格行列表)。"""
    soup = make_soup(html)
    for tag in soup(_BOILERPLATE):
        try:
            tag.decompose()
        except Exception:
            pass

    title = ""
    if soup.title:
        title = clean(soup.title.get_text(" ", strip=True))

    tables = _table_rows(soup)

    # 1) 语义容器优先
    for sel in ("article", "main", "div.post", "div.article", "div.content", "div#content"):
        node = soup.select_one(sel)
        if node:
            text = _paragraphs(node)
            if len(text) >= 180:
                return title, text, tables

    # 2) 退化为全页 <p> 聚合（大多数新闻站也够用）
    text = _paragraphs(soup)
    if len(text) >= 180:
        return title, text, tables

    # 3) 最后兜底：整页纯文本
    body = soup.body or soup
    return title, clean(body.get_text(" ", strip=True)), tables


def _paragraphs(node):
    parts = []
    for p in node.find_all(["p", "div", "span", "li"]):
        t = p.get_text(" ", strip=True)
        if len(t) < 24:
            continue
        if _JUNK_LINE.search(t[:40]):
            continue
        if p.find(["p", "div"]):
            continue          # 只取叶子节点，避免整块重复取
        parts.append(clean(t))
    text = "\n".join(parts)
    if len(text) < 180:
        text = clean(node.get_text(" ", strip=True))
    return text


_IMG_SKIP = ("face.t.sinajs.cn", "h5.sinaimg.cn", "unipro", "beacon", "pixel", "stat.",
             "doubleclick", "googletagmanager", "google-analytics", "/icon", "logo",
             "avatar", "qrcode", "emoji", "expression", "emoticon", "/static/")


def extract_images(html, base_url, limit=10):
    """从页面 HTML 里挑出可能的正文配图（懒加载属性也算，过滤头像/图标/表情）。"""
    from urllib.parse import urljoin
    out = []
    try:
        soup = make_soup(html or "")
    except Exception:
        return out
    for img in soup.find_all("img"):
        src = (img.get("data-src") or img.get("data-original") or img.get("data-lazy-src")
               or img.get("src") or "").strip()
        if not src or src.startswith("data:"):
            continue
        try:
            absu = urljoin(base_url, html_mod.unescape(src))
        except Exception:
            continue
        low = absu.lower()
        if not low.startswith("http"):
            continue
        if any(k in low for k in _IMG_SKIP):
            continue
        if "sinaimg.cn" in low and ("/crop." in low or "tvax" in low or "/180/" in low):
            continue
        if absu not in out:
            out.append(absu)
        if len(out) >= limit:
            break
    return out


def extract_links(html, base_url, limit=12):
    """抽页面里的正文链接（锚文本够长、指向 http），给模型看"这一页能点去哪"。
    官方博客首页只有摘要没有链接时，links 里的 /2026/<slug>/ 就是文章入口。"""
    from urllib.parse import urljoin
    out, seen = [], set()
    try:
        soup = make_soup(html or "")
    except Exception:
        return out
    for a in soup.find_all("a"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        text = clean(a.get_text(" ", strip=True))
        if len(text) < 8:
            continue
        if len(text) > 110:
            text = text[:110] + "…"
        try:
            absu = urljoin(base_url, href)
        except Exception:
            continue
        if not absu.lower().startswith("http") or absu in seen:
            continue
        low = absu.lower()
        if any(k in low for k in ("/login", "/signin", "/signup", "facebook.com", "twitter.com",
                                   "x.com/", "instagram.com", "youtube.com/", "/privacy", "/terms",
                                   "/cookie", "/rss", "/feed")):
            continue
        # 同一锚文本只留第一条
        if any(x["text"] == text for x in out):
            continue
        seen.add(absu)
        out.append({"text": text, "url": absu})
        if len(out) >= limit:
            break
    return out


def extract_html(html):
    """把一段 HTML 抽成 {"title","text","tables"}（正文末尾附「【表格】」区块）。"""
    title, text, tables = _extract(html)
    text = clean(text)
    if tables:
        block = "【表格】\n" + "\n".join(tables)
        text = (text + "\n" + block) if text else block
    return {"title": title, "text": text, "tables": tables}


def fetch_page(url, timeout=7):
    """抓单页正文，带 15 分钟缓存。

    返回 {"url", "title", "text", "tables"}；text 末尾会附上「【表格】」区块
    （每行 `科目 | 本期 | 上期`），tables 是同样的行列表，方便上层单独展示。
    """
    key = "page|" + url
    hit = PAGE_CACHE.get(key)
    if hit is not None:
        return hit or None

    result = None
    try:
        r = requests.get(url, headers=HEADERS, timeout=(3, timeout))
        if r.status_code < 400:
            if not r.encoding or r.encoding.lower() == "iso-8859-1":
                r.encoding = r.apparent_encoding
            page = extract_html(r.text)
            page["images"] = extract_images(r.text, url)
            page["links"] = extract_links(r.text, url)
            if len(page["text"]) >= 120:
                result = {"url": url, "title": page["title"], "text": page["text"],
                          "tables": page["tables"], "images": page["images"],
                          "links": page["links"]}
    except Exception:
        result = None

    PAGE_CACHE.set(key, result or {}, TTL_PAGE)
    return result


def key_sentences(text, query, k=4, max_len=140):
    """挑出最可能直接回答问题的原句（按查询词覆盖率排序，保留原文顺序）。"""
    qg = grams(query)
    if not text:
        return []
    sents = []
    for s in _SENT_SPLIT.split(text):
        s = clean(s)
        if not (12 <= len(s) <= max_len * 3):
            continue
        if _JUNK_LINE.search(s[:30]):
            continue
        sents.append(s)
    if not sents:
        return []

    scored = []
    for idx, s in enumerate(sents):
        cover = overlap(qg, grams(s))
        if cover <= 0:
            continue
        # 覆盖率高优先；太长的句子略降权（信息密度低）
        length_penalty = 1.0 if len(s) <= max_len else 0.85
        scored.append((cover * length_penalty, idx, s))
    scored.sort(key=lambda x: (-x[0], x[1]))

    picked = sorted(scored[:k], key=lambda x: x[1])
    return [s[:max_len] for _, _, s in picked]


# 这些 URL 是"搜索页"而不是文章页，抓下去只会拿到一串导航文字
_SEARCH_PAGES = ("so.toutiao.com/search", "s.weibo.com/weibo", "douyin.com/search",
                 "so.com/s?", "bing.com/search", "baidu.com/s?")


def deep_read(items, query, top=4, timeout=7):
    """并发精读前几条结果，把关键句回填到 item['key_points']。"""
    # 从更宽的窗口里挑"有真实文章链接"的条目：头条很多结果是站内搜索页，
    # 抓下去只有导航文字，占着名额反而拉低精读收益
    usable = [
        it for it in items[: max(top * 2, top)]
        if str(it.get("url", "")).startswith("http")
        and not any(p in str(it.get("url", "")) for p in _SEARCH_PAGES)
    ]
    targets = usable[:top]
    if not targets:
        return 0

    done = 0
    ex = cf.ThreadPoolExecutor(max_workers=min(4, len(targets)))
    try:
        futures = {ex.submit(fetch_page, it["url"], timeout): it for it in targets}
        try:
            for fut in cf.as_completed(futures, timeout=timeout + 2):
                it = futures[fut]
                try:
                    page = fut.result()
                except Exception:
                    continue
                if not page:
                    continue
                points = key_sentences(page["text"], query, k=4)
                if points:
                    it["key_points"] = points
                # 原文层（通讯社电头稿 / 公告）把表格行直接带进搜索结果：
                # 明细科目金额在摘要里往往没有，表格行才是答案所在
                if it.get("primary") and page.get("tables"):
                    it["tables"] = page["tables"][:120]
                it["read_chars"] = len(page["text"])
                done += 1
        except (cf.TimeoutError, TimeoutError):
            # 精读只是加分项：有页面慢就丢掉它，别让整次搜索报错
            pass
    finally:
        # 不等慢页面收尾：with 语法会 wait=True，把整次 web_search 拖过 22s 墙钟上限
        ex.shutdown(wait=False)
    return done
