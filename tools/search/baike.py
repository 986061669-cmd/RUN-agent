# -*- coding: utf-8 -*-
"""百科词条层（背景知识）。

通用搜索引擎对"这个词是什么"给不出定义，返回的全是新闻碎片；
百科接口免费、无 key、结构化，还能做别名重定向（炮姐 -> 御坂美琴、川普 -> 特朗普），
所以定义类问题先查这里，再用新闻补最新动态。
"""
import re

import requests

from .cache import TTL_BAIKE, SEARCH_CACHE
from .query import entity_terms
from .textutil import HEADERS, clean, grams, overlap

API = "https://baike.baidu.com/api/openapi/BaikeLemmaCardApi"


def _relevant(term, title, desc, abstract, qgrams):
    blob = (title + " " + desc + " " + abstract).lower()
    probe = grams(title + " " + desc)
    # 词条只是"前缀撞上"的情况（term="网络热梗" 查到词条"网络"）必须挡掉，
    # 否则会给出一个语法正确、但完全答非所问的定义
    if len(title) < len(term) and term.startswith(title):
        return False
    # 英文缩写先做子串直查（GTA6 的词条是 Grand Theft Auto VI，简称写在摘要里），
    # 中文则用词条名的 2-gram 覆盖率判断是否贴题
    literal = term.lower() in blob
    if not literal and probe and overlap(grams(term), probe) < 0.6:
        return False
    # 不管字面多像，最终必须和整句问话有关：否则"网络热梗"会拿到"网络"的定义。
    # 例外只有"词条名本身够具体"（≥3 字或含英文/数字），这种字面命中可以信
    if qgrams and overlap(qgrams, grams(title + " " + desc + " " + abstract)) < 0.2:
        if not (literal and (len(term) >= 3 or re.search(r"[A-Za-z0-9]", term))):
            return False
    return True


def lookup(query, limit_terms=3):
    """查词条定义卡；查不到返回 None。"""
    key = "baike|" + query
    hit = SEARCH_CACHE.get(key)
    if hit is not None:
        return hit or None

    qgrams = grams(query)
    result = None
    for term in entity_terms(query, limit=limit_terms):
        try:
            r = requests.get(
                API,
                params={"scope": 103, "format": "json", "appid": 379020, "bk_key": term},
                headers=HEADERS, timeout=6,
            )
            d = r.json()
        except Exception:
            continue
        if d.get("errno") not in (None, 0) or not d.get("abstract"):
            continue
        abstract = clean(re.sub(r"<[^>]+>", "", d.get("abstract") or ""))
        if len(abstract) < 20:
            continue
        title = d.get("title") or term
        desc = clean(d.get("desc") or "")
        if not _relevant(term, title, desc, abstract, qgrams):
            continue
        fields = []
        for c in (d.get("card") or [])[:6]:
            val = re.sub(r"<[^>]+>", "", str((c.get("value") or [""])[0]))
            if val and c.get("name"):
                fields.append("%s：%s" % (c["name"], clean(val)[:30]))
        result = {
            "term": term,
            "title": title,
            "desc": desc,
            "abstract": abstract[:500],
            "card": fields,
            "url": str(d.get("url") or "").replace("http://", "https://"),
        }
        break

    SEARCH_CACHE.set(key, result or {}, TTL_BAIKE)
    return result
