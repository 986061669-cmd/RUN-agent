# -*- coding: utf-8 -*-
"""检索源实现。

每个源只做一件小事：把某个网站的搜索结果页解析成统一的
`{title, url, snippet, source, date, days}` 结构，失败就抛异常，
由上层统一做熔断与降级——这样新增一个源只要写一个函数 + 注册一行。
"""
import concurrent.futures as cf
import json
import re
import threading
import time
from datetime import datetime
from urllib.parse import quote

import requests

from .textutil import HEADERS, clean, extract_date, make_soup, strip_tags

# ---------------- 统一的条目构造函数 ----------------


def _mk(title, url, snippet, source, extra=""):
    title = clean(strip_tags(title))
    snippet = clean(strip_tags(snippet))
    date, days = extract_date(title + " " + snippet + " " + (extra or ""))
    return {
        "title": title[:120],
        "url": url or "",
        "snippet": snippet[:400],
        "source": source,
        "date": date,
        "days": days,
    }


def _drop(title):
    """搜索建议、纠错提示、相关搜索之类的推荐块不是真实结果。"""
    head = (title or "")[:60]
    if head.startswith(("大家都在搜", "其他人还搜了", "相关搜索", "猜你想搜", "热搜榜", "搜索发现")):
        return True
    return any(k in head for k in ("仍然搜索", "当前结果为", "查看更多", "为您找到", "相关结果约", "以下结果由"))


# ---------------- 各检索源 ----------------


# 头条是最重要的召回源，也最容易被"连打"限流：这里做两件事——
# 保证两次请求之间至少隔 0.4 秒，空结果时延迟重试一次。
_TOUTIAO_LOCK = threading.Lock()
_TOUTIAO_LAST = [0.0]


def _toutiao_get(query, retry=True):
    with _TOUTIAO_LOCK:
        wait = 0.4 - (time.time() - _TOUTIAO_LAST[0])
        if wait > 0:
            time.sleep(wait)
        r = requests.get(
            "https://so.toutiao.com/search",
            params={"keyword": query, "pd": "synthesis"},
            headers=HEADERS, timeout=8,
        )
        _TOUTIAO_LAST[0] = time.time()
    if retry and "result-content" not in r.text:
        time.sleep(0.6)
        return _toutiao_get(query, retry=False)
    return r


def search_toutiao(query, limit=10):
    """今日头条综合搜索：中文热点、短视频博主、网络梗覆盖最好。"""
    r = _toutiao_get(query)
    soup = make_soup(r.text)
    out = []
    for blk in soup.select("div.result-content"):
        txt = clean(blk.get_text(" ", strip=True))
        txt = re.sub(r"^(全文|收起)\s*", "", txt)
        if len(txt) < 10 or _drop(txt):
            continue
        # 头条的跳转链接是页面级 token，指不到具体结果，只有真实外链才采用
        link = ""
        for a in blk.find_all("a", href=True):
            href = str(a.get("href", ""))
            if href.startswith("http") and "profile.zjurl.cn" not in href:
                link = href
                break
        out.append(_mk(txt[:90], link or ("https://so.toutiao.com/search?keyword=" + quote(query)),
                       txt, "toutiao"))
        if len(out) >= limit:
            break
    return out


def search_bing(query, limit=10):
    """Bing 中文/英文网页搜索：正式信息、外媒报道、时效性新闻。"""
    r = requests.get("https://cn.bing.com/search?q=" + quote(query) + "&setlang=zh-CN",
                     headers=HEADERS, timeout=8)
    soup = make_soup(r.text)
    out = []
    for item in soup.select("li.b_algo"):
        a = item.select_one("h2 a")
        if not a:
            continue
        p = item.select_one(".b_caption p") or item.select_one(".b_algoSlug") or item.select_one("p")
        extra = item.get_text(" ", strip=True)[:200]
        out.append(_mk(a.get_text(" ", strip=True), a.get("href", ""),
                       p.get_text(" ", strip=True) if p else "", "bing", extra))
        if len(out) >= limit:
            break
    return out


def search_seznam(query, limit=10):
    """Seznam（捷克）网页搜索：英文长尾/外媒报道的补充召回线。

    cn.bing.com 对很多英文长尾查询（人名+事件、地方新闻）会退回百科/无关条目，
    而 Seznam 对英文网页索引尚可；解析结果页的 h3 标题 + 所在块摘要。
    """
    r = requests.get("https://search.seznam.cz/?q=" + quote(query),
                     headers={**HEADERS, "Accept-Language": "en-US,en;q=0.9,cs;q=0.8"},
                     timeout=10)
    if r.status_code != 200:
        return []
    r.encoding = "utf-8"          # 站点响应头不带 charset，默认会被解成 latin-1
    soup = make_soup(r.text)
    out, seen = [], set()
    for h3 in soup.select("h3"):
        title = h3.get_text(" ", strip=True)
        if not title:
            continue
        node = h3
        a = h3.find_parent("a") or h3.find("a", href=True)
        for _ in range(4):
            if a and str(a.get("href", "")).startswith("http"):
                break
            if node is None:
                break
            node = node.parent
            if node is not None:
                a = node.find("a", href=True)
        href = a.get("href") if a else ""
        if not href or not href.startswith("http") or "seznam.cz" in href:
            continue
        if href in seen:
            continue
        seen.add(href)
        node = h3
        text = ""
        for _ in range(4):
            node = node.parent
            if node is None:
                break
            text = node.get_text(" ", strip=True)
            if len(text) > len(title) + 30:
                break
        snippet = text[len(title):].strip() if text.startswith(title) else text
        out.append(_mk(title, href, snippet[:220], "seznam", snippet[:200]))
        if len(out) >= limit:
            break
    return out


# 360 的跳转链（so.com/link?m=...）本身是一页 JS 跳转：真正网址在 location.replace 里。
# 不还原的话，这些结果会在排序层被当成"跳转页/垃圾"整体丢掉，等于 360 源白召回。
_REDIRECT_JS = re.compile(r"""location\.replace\(\s*["']([^"']+)["']""")
_REDIRECT_META = re.compile(r"""URL=['"]([^'"]+)['"]""")


def _resolve_so_link(url, timeout=4):
    if "so.com/link" not in url:
        return url
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
        m = _REDIRECT_JS.search(r.text) or _REDIRECT_META.search(r.text)
        if m:
            return m.group(1).replace("&amp;", "&")
    except Exception:
        pass
    return url


def search_360(query, limit=10):
    """360 搜索：作为 Bing/头条 之外的第三条召回线，中文覆盖较广。"""
    r = requests.get("https://www.so.com/s?q=" + quote(query),
                     headers={**HEADERS, "Referer": "https://www.so.com/"}, timeout=8)
    soup = make_soup(r.text)
    out = []
    for item in soup.select("li.res-list"):
        a = item.select_one("h3 a")
        if not a:
            continue
        p = item.select_one(".res-desc")
        extra = item.get_text(" ", strip=True)[:160]
        out.append(_mk(a.get_text(" ", strip=True), a.get("href", ""),
                       p.get_text(" ", strip=True) if p else "", "360", extra))
        if len(out) >= limit:
            break
    links = [it["url"] for it in out if "so.com/link" in it["url"]]
    if links:
        with cf.ThreadPoolExecutor(max_workers=min(8, len(links))) as ex:
            real = dict(zip(links, ex.map(_resolve_so_link, links)))
        for it in out:
            it["url"] = real.get(it["url"], it["url"])
    return out


def _bili_api(search_type, query, limit, _retry=True):
    r = requests.get(
        "https://api.bilibili.com/x/web-interface/search/type",
        params={"search_type": search_type, "keyword": query, "page": 1},
        headers={**HEADERS, "Referer": "https://www.bilibili.com/"}, timeout=8,
    )
    # 频率高时 B 站会返回风控 HTML 或空结果，等一会儿重试一次；
    # 连续搜索时这个源最容易掉，掉一次就少一整片"梗的出处"
    if not r.text.lstrip().startswith("{"):
        if _retry:
            time.sleep(0.5)
            return _bili_api(search_type, query, limit, _retry=False)
        return []
    try:
        data = r.json()
    except ValueError:
        return []
    if data.get("code") != 0:
        if _retry:
            time.sleep(0.5)
            return _bili_api(search_type, query, limit, _retry=False)
        return []
    return (data.get("data") or {}).get("result") or []


def _ts_date(ts):
    try:
        d = datetime.fromtimestamp(int(ts))
    except Exception:
        return "", None
    days = (datetime.now() - d).total_seconds() / 86400.0
    return d.strftime("%Y-%m-%d"), max(days, 0.0)


def search_bili_video(query, limit=8):
    """B 站视频：网络梗、二次元、流行语的出处常常先出现在这里。"""
    out = []
    for x in _bili_api("video", query, limit)[:limit]:
        title = re.sub(r"<[^>]+>", "", x.get("title", ""))
        date, days = _ts_date(x.get("pubdate"))
        item = _mk(title, "https://www.bilibili.com/video/" + str(x.get("bvid", "")),
                   x.get("description", ""), "bilibili")
        item["date"], item["days"] = date, days
        out.append(item)
    return out


def search_bili_article(query, limit=8):
    """B 站专栏：文字密度高，讲一个梗的来龙去脉比视频标题详细得多。"""
    out = []
    for x in _bili_api("article", query, limit)[:limit]:
        title = re.sub(r"<[^>]+>", "", x.get("title", ""))
        date, days = _ts_date(x.get("pub_time"))
        item = _mk(title, "https://www.bilibili.com/read/cv" + str(x.get("id", "")),
                   x.get("desc", ""), "bili-article")
        item["date"], item["days"] = date, days
        out.append(item)
    return out


def search_so_news(query, limit=8):
    """360 资讯：按时间排序的新闻流，每条自带"3天前/2026-11-28"这类发布时间。

    时效性问题的关键是"能不能拿到带日期的新内容"，这个源每一条都带日期，
    比通用网页搜索更适合判断"是不是最近的"。
    """
    r = requests.get("https://news.so.com/ns", params={"q": query},
                     headers={**HEADERS, "Referer": "https://news.so.com/"}, timeout=8)
    soup = make_soup(r.text)
    out = []
    for item in soup.select("li.res-list"):
        a = item.select_one("a[href]")
        title = ""
        if a is not None:
            title = a.get("title") or ""
        if not title:
            node = item.select_one("div.g-txt-inner") or item.select_one("h3")
            title = node.get_text(" ", strip=True) if node else ""
        if not title:
            continue
        snip = item.select_one("p.summary") or item.select_one("p")
        date_node = item.select_one("span.time") or item.select_one(".g-linkinfo-txt")
        out.append(_mk(title, (a.get("href") if a is not None else ""),
                       snip.get_text(" ", strip=True) if snip else "",
                       "360-news", date_node.get_text(" ", strip=True) if date_node else ""))
        if len(out) >= limit:
            break
    return out


# ---------------- 引擎表 ----------------
# weight：融合排序里的先验权重。中文热点源权重最高，英文源用于外媒/技术话题，
# 视频/专栏源只在特定问题（梗、出处、评价）上更有价值，权重给中等。
# q = 该源偏好的检索式（natural 自然短语 / keywords 关键词串）。
# 实测结论：六个源全部吃关键词串。整句问句丢给头条，召回的是同主题通稿；
# 去掉疑问句外壳、只留 2~4 个实词，才能精确命中细节新闻。
# 自然短语只在关键词串完全没结果时作为兜底检索式。
ENGINES = {
    "toutiao":      {"fn": search_toutiao,     "weight": 1.25, "lang": "zh", "q": "keywords", "desc": "综合热点"},
    "bing":         {"fn": search_bing,        "weight": 1.10, "lang": "any", "q": "keywords", "desc": "网页搜索"},
    "360-news":     {"fn": search_so_news,     "weight": 1.15, "lang": "zh", "q": "keywords", "desc": "资讯时效"},
    "360":          {"fn": search_360,         "weight": 0.90, "lang": "zh", "q": "keywords", "desc": "中文通用"},
    "bilibili":     {"fn": search_bili_video,  "weight": 0.85, "lang": "zh", "q": "keywords", "desc": "视频出处"},
    "bili-article": {"fn": search_bili_article,"weight": 0.95, "lang": "zh", "q": "keywords", "desc": "专栏长文"},
    "seznam":       {"fn": search_seznam,      "weight": 1.10, "lang": "any", "q": "keywords", "desc": "外文通用"},
}


def engine_query(name, plan):
    """给某个源挑它最吃得动的检索式。"""
    meta = ENGINES.get(name) or {}
    raw = getattr(plan, "raw", "") or ""
    # 带引号的短语检索（如搜索摘要里的 "某人" "人赞同了该回答"）必须保留引号原样交给
    # 搜索引擎，压成关键词后引号丢失，精确短语约束就没了
    if ('"' in raw or "“" in raw or "”" in raw) and name in ("360", "bing", "toutiao"):
        nat = getattr(plan, "natural", "") or ""
        return nat if nat.count('"') + nat.count("“") >= 2 else raw
    # 英文查询保持原句：外文源（Bing）对自然语序的英文召回最好
    if getattr(plan, "lang", "zh") == "en":
        return plan.natural or plan.raw
    if meta.get("q") == "keywords":
        return plan.keywords or plan.natural or plan.raw
    return plan.natural or plan.keywords or plan.raw


def run_engine(name, query, limit=10):
    meta = ENGINES.get(name)
    if not meta:
        return []
    t0 = time.time()
    items = meta["fn"](query, limit) or []
    for it in items:
        it["engine"] = name
        it["latency"] = round(time.time() - t0, 2)
    return items
