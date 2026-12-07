# -*- coding: utf-8 -*-
import json
import requests

from .web_search import web_search, lookup_baike

HEADERS = {"User-Agent": "BigFishAgent/1.0 (course project)"}

ENDPOINTS = [
    "https://zh.wikipedia.org/w/api.php",
    "https://en.wikipedia.org/w/api.php",
    "https://zh.wikipedia.org/api/rest_v1/page/summary/",
]


def _query_via_api(api, term, lang):
    params = {
        "action": "query", "format": "json", "prop": "extracts|info",
        "exintro": 1, "explaintext": 1, "inprop": "url",
        "titles": term, "redirects": 1,
    }
    r = requests.get(api, params=params, headers=HEADERS, timeout=4)
    data = r.json()
    pages = data.get("query", {}).get("pages", {})
    for _, page in pages.items():
        if "missing" in page:
            continue
        return {
            "ok": True, "source": f"wikipedia-{lang}",
            "title": page.get("title", ""),
            "url": page.get("fullurl", ""),
            "summary": (page.get("extract") or "")[:1500],
        }
    return None


def wikipedia(term, language="zh"):
    if not term or not str(term).strip():
        return json.dumps({"ok": False, "error": "词条名为空"}, ensure_ascii=False)
    term = str(term).strip()

    # 中文词条优先走百科接口：国内直连、无需翻墙、还自带别名重定向，
    # 比先等维基超时快得多（维基在国内基本连不上，只能当英文词条的备选）
    if language != "en":
        try:
            bg = lookup_baike(term)
            if bg:
                return json.dumps({
                    "ok": True,
                    "source": "baike",
                    "title": bg["title"],
                    "url": bg["url"],
                    "summary": (bg["desc"] + "。" + bg["abstract"]).strip("。 "),
                    "fields": bg["card"],
                }, ensure_ascii=False)
        except Exception:
            pass

    api = ENDPOINTS[0] if language == "zh" else ENDPOINTS[1]
    try:
        result = _query_via_api(api, term, language)
        if result:
            return json.dumps(result, ensure_ascii=False)
    except Exception:
        pass

    try:
        r = json.loads(web_search(f"{term} 维基百科 简介", max_results=3))
        if r.get("ok") and r.get("results"):
            top = r["results"][0]
            return json.dumps({
                "ok": True, "source": "web-search-fallback",
                "title": top.get("title", term),
                "url": top.get("url", ""),
                "summary": top.get("snippet", ""),
                "note": "维基百科当前不可访问，以下为网络搜索摘要",
            }, ensure_ascii=False)
    except Exception:
        pass

    return json.dumps(
        {"ok": False, "error": f"未能获取「{term}」的百科信息"},
        ensure_ascii=False,
    )


SCHEMA = {
    "type": "function",
    "function": {
        "name": "wikipedia",
        "description": (
            "查询百科词条，返回权威的简介摘要和原文链接。"
            "适合查询人物、作品、概念、流行语的定义与背景（中文词条走百科接口，秒回）。"
            "查不到时会自动用网络搜索兜底。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "term": {"type": "string", "description": "词条名称"},
                "language": {"type": "string", "description": "语言：zh 中文 / en 英文，默认 zh"}
            },
            "required": ["term"],
        },
    },
}
