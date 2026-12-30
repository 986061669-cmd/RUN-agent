# -*- coding: utf-8 -*-
"""直连失败后的只读文本兜底代理（allorigins 公共 CORS 代理）。

背景（12-27 第一轮 20 题复盘）：本机网络对 *.wikipedia.org / wikidata / tpwd 等主机
直接连接超时，英文题（Fieschi 家族、San Pietro in Banchi、Tyrannosaurus 物种等）
多次 web_fetch 全部 ConnectionError，模型只能靠猜。
实测 https://api.allorigins.win/get?url=... 约一半时候能取回维基 API 的 JSON
（单次 5~12s，也会返回 520/超时），因此只作为"直连失败后的最后一路"：
单次 6s、失败即冷却 180s，避免把整题 150s 预算耗在代理上。

这里只做 GET，不抛异常；调用方负责把 text 当成页面正文处理。
"""
import json
import re
import time
import urllib.parse

import requests

PROXY_API = "https://api.allorigins.win/get?url="
_HEADERS = {"User-Agent": "Mozilla/5.0"}

# 代理整体失败（连着几次都超时/报错）后短时间不再尝试，防止反复白等
_DEAD_UNTIL = [0.0]


def proxy_fetch(url, timeout=6.0, attempts=1):
    """通过公共代理 GET 一个 URL。成功返回 (text, None)，失败返回 (None, 错误说明)。"""
    if time.time() < _DEAD_UNTIL[0]:
        return None, "proxy cooling down"
    enc = urllib.parse.quote(url, safe="")
    last = "proxy failed"
    for _ in range(max(1, attempts)):
        try:
            r = requests.get(PROXY_API + enc, headers=_HEADERS, timeout=timeout)
            if r.status_code == 200:
                data = r.json()
                text = data.get("contents") if isinstance(data, dict) else None
                if text:
                    # 部分站点会返回 HTML 错误页（Just a moment / 403），按失败处理
                    head = (text[:300] or "").lower()
                    if "just a moment" in head or "access denied" in head:
                        last = "proxy got wall page"
                        continue
                    return text, None
            last = "HTTP %s" % r.status_code
        except Exception as e:  # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, str(e)[:60])
    _DEAD_UNTIL[0] = time.time() + 180
    return None, last


_WIKI_RE = re.compile(r"^https?://([a-z-]+)\.(?:m\.)?wikipedia\.org/wiki/([^?#]+)")


def wiki_api_url(page_url):
    """把维基百科条目页地址转成 API 纯文本提取地址；不是维基地址返回 None。"""
    m = _WIKI_RE.match(str(page_url or ""))
    if not m:
        return None
    lang, title = m.group(1), urllib.parse.unquote(m.group(2))
    title = title.replace("_", " ")
    return (
        "https://%s.wikipedia.org/w/api.php?action=query&format=json&redirects=1"
        "&prop=extracts|info&inprop=url&explaintext=1&titles=%s"
        % (lang, urllib.parse.quote(title))
    )


def parse_wiki_extract(text):
    """解析 MediaWiki query.extracts 响应，返回 {title, fullurl, extract} 或 None。"""
    try:
        data = json.loads(text)
    except Exception:
        return None
    pages = (data.get("query") or {}).get("pages") or {}
    for _, page in pages.items():
        if "missing" in page:
            continue
        extract = page.get("extract") or ""
        if not extract.strip():
            continue
        return {
            "title": page.get("title") or "",
            "fullurl": page.get("fullurl") or "",
            "extract": extract,
        }
    return None


def wiki_via_proxy(page_url, timeout=6.0, attempts=1):
    """直连打不开时，经代理取维基条目正文：返回 (page_dict, None) 或 (None, err)。"""
    api = wiki_api_url(page_url)
    if not api:
        return None, "not a wikipedia url"
    text, err = proxy_fetch(api, timeout=timeout, attempts=attempts)
    if not text:
        return None, err
    got = parse_wiki_extract(text)
    if not got:
        return None, "empty extract"
    return got, None


def wiki_search_via_proxy(term, lang="en", timeout=6.0, attempts=1):
    """经代理取维基词条简介；返回 {title, extract} 或 None。"""
    api = (
        "https://%s.wikipedia.org/w/api.php?action=query&format=json&redirects=1"
        "&prop=extracts|info&inprop=url&explaintext=1&titles=%s"
        % (lang, urllib.parse.quote(str(term)))
    )
    text, err = proxy_fetch(api, timeout=timeout, attempts=attempts)
    if not text:
        return None
    return parse_wiki_extract(text)
