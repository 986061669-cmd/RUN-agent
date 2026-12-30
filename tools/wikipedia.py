# -*- coding: utf-8 -*-
import json
import time

import requests

from .web_search import web_search, lookup_baike

HEADERS = {"User-Agent": "BigFishAgent/1.0 (course project)"}

ENDPOINTS = [
    "https://zh.wikipedia.org/w/api.php",
    "https://en.wikipedia.org/w/api.php",
    "https://zh.wikipedia.org/api/rest_v1/page/summary/",
]

# 本机网络对 *.wikipedia.org 连不上（ReadTimeout）：失败一次后 10 分钟内直接快速失败，
# 不再每条英文词条都白等 4s；同时彻底删掉"拿中文头条搜索当维基百科返回"的兜底——
# 12-27 实测它把 Fieschi family 返回成酒店预订、把 San Pietro in Banchi 返回成存储区域网络。
_WIKI_DEAD_UNTIL = [0.0]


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


def _proxy_wiki(term, lang):
    """直连不通时经公共只读代理取词条简介；失败返回 None。"""
    from .search.proxy import wiki_search_via_proxy
    got = wiki_search_via_proxy(term, lang=lang, timeout=6.0, attempts=1)
    if not got:
        return None
    return {
        "ok": True, "source": f"wikipedia-{lang}-proxy",
        "title": got.get("title", ""),
        "url": got.get("fullurl", ""),
        "summary": (got.get("extract") or "")[:1500],
    }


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
    if time.time() < _WIKI_DEAD_UNTIL[0]:
        # 直连已确认不通：改走公共只读代理（proxy 模块自带冷却，失败会很快返回）
        lang_code = "en" if language == "en" else "zh"
        got = _proxy_wiki(term, lang_code)
        if got:
            return json.dumps(got, ensure_ascii=False)
        return json.dumps(
            {"ok": False, "error": "维基百科接口当前网络不可达（直连和代理都失败），请直接用 web_search 换关键词搜索，"
                                  "不要重复调用 wikipedia 工具"},
            ensure_ascii=False,
        )
    try:
        result = _query_via_api(api, term, language)
        if result:
            return json.dumps(result, ensure_ascii=False)
    except Exception:
        _WIKI_DEAD_UNTIL[0] = time.time() + 600
        lang_code = "en" if language == "en" else "zh"
        got = _proxy_wiki(term, lang_code)
        if got:
            return json.dumps(got, ensure_ascii=False)
        return json.dumps(
            {"ok": False, "error": "维基百科接口当前网络不可达（直连和代理都失败），请直接用 web_search 换关键词搜索，"
                                  "不要重复调用 wikipedia 工具"},
            ensure_ascii=False,
        )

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
            "直连不可达时会自动改走只读代理取维基接口。"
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
