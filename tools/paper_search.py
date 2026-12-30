# -*- coding: utf-8 -*-
"""学术论文检索：OpenAlex 主通道 + Crossref 兜底。

对外暴露 paper_search(query, year, author, title_only, journal, title_keywords, sort, limit)。

- OpenAlex：覆盖期刊/会议/预印本，支持 free-text 检索（标题+摘要+全文）、年份过滤、
  作者过滤、**期刊过滤（按刊名模糊解析出真实刊名与 ISSN）**、标题关键词 OR 过滤，
  返回标题/出版日期/年份/期刊/卷期页码/DOI/作者/被引数/摘要片段。
- 题面给的刊名可能是错记/简写（如 "American Journal of Economic Sociology"），
  OpenAlex 查不到时用 Crossref 的期刊库做模糊匹配，返回最接近的真实刊名。
- Crossref：OpenAlex 不可用或 0 命中时兜底。
"""

import json
import re

import requests

_OA_WORKS = "https://api.openalex.org/works"
_OA_AUTHORS = "https://api.openalex.org/authors"
_OA_SOURCES = "https://api.openalex.org/sources"
_CR_WORKS = "https://api.crossref.org/works"
_CR_JOURNALS = "https://api.crossref.org/journals"
_UA = "bigfish-agent/1.0 (academic search; mailto:bigfish-agent@example.com)"
_TIMEOUT = 16

_SELECT = ("id,doi,title,publication_year,publication_date,primary_location,authorships,"
           "biblio,abstract_inverted_index,cited_by_count,type")

_SORT_MAP = {
    "date": "publication_date",
    "year": "publication_year",
    "citations": "cited_by_count",
}


def _parse_year(year):
    """'2022' -> ('publication_year:2022', None)；'2020-2023' -> (None, (from, to))。"""
    if year is None:
        return None, None
    s = str(year).strip()
    if not s:
        return None, None
    if re.match(r"^\d{4}$", s):
        return "publication_year:%s" % s, None
    m = re.match(r"^(\d{4})\s*[-~—到至]\s*(\d{4})$", s)
    if m:
        a, b = sorted((m.group(1), m.group(2)))
        return None, (a, b)
    return None, None


def _abstract_text(inv):
    if not isinstance(inv, dict) or not inv:
        return ""
    pairs = []
    for word, poss in inv.items():
        if not isinstance(poss, list):
            continue
        for p in poss:
            if isinstance(p, int):
                pairs.append((p, word))
    if not pairs:
        return ""
    pairs.sort(key=lambda x: x[0])
    return " ".join(w for _, w in pairs)


def _norm_journal(name):
    s = str(name or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _looks_issn(s):
    return bool(re.match(r"^\d{4}-\d{3}[\dXx]$", str(s or "").strip()))


def _resolve_author(name):
    try:
        r = requests.get(_OA_AUTHORS, params={"search": name, "per-page": 1},
                         headers={"User-Agent": _UA}, timeout=_TIMEOUT)
        if r.status_code == 200:
            res = (r.json() or {}).get("results") or []
            if res:
                return str(res[0].get("id") or "").rsplit("/", 1)[-1] or None
    except Exception:
        pass
    return None


def _norm_issns(val):
    if isinstance(val, str):
        val = [val]
    return [str(x) for x in (val or []) if x]


def _resolve_journal(name):
    """刊名 -> {name, issn:[...], id, matched_by, candidates:[...]}；解析不到返回 None。

    先查 OpenAlex sources；查不到（题面刊名是错记/简写）时用 Crossref journals 模糊匹配，
    这样 "American Journal of Economic Sociology" 能落到真实的 "...Economics and Sociology"。
    """
    s = str(name or "").strip()
    if not s:
        return None
    if _looks_issn(s):
        return {"name": s, "issn": [s], "id": None, "matched_by": "issn"}

    candidates = []
    chosen = None
    try:
        r = requests.get(_OA_SOURCES, params={"search": s, "per-page": 5}, headers={"User-Agent": _UA},
                         timeout=_TIMEOUT)
        if r.status_code == 200:
            for it in (r.json() or {}).get("results") or []:
                nm = it.get("display_name") or ""
                cand = {
                    "name": nm,
                    "issn": _norm_issns(it.get("issn")),
                    "id": str(it.get("id") or "").rsplit("/", 1)[-1] or None,
                    "works_count": it.get("works_count"),
                }
                candidates.append(cand)
                if not chosen and _norm_journal(nm) == _norm_journal(s):
                    chosen = dict(cand, matched_by="openalex-exact")
    except Exception:
        pass

    if not chosen and candidates:
        # OpenAlex 有近似结果但没有逐字同名：取第一条但标成近似，由模型/答案注明
        top = dict(candidates[0])
        # 词集合覆盖率太低时宁可走 Crossref 再核一次
        a = set(_norm_journal(s).split())
        b = set(_norm_journal(top["name"]).split())
        cover = len(a & b) / max(1, len(a))
        if cover >= 0.6:
            chosen = dict(top, matched_by="openalex-fuzzy")

    if not chosen:
        try:
            r = requests.get(_CR_JOURNALS, params={"query": s, "rows": 3},
                             headers={"User-Agent": _UA}, timeout=_TIMEOUT)
            if r.status_code == 200:
                items = ((r.json() or {}).get("message") or {}).get("items") or []
                seen = {c["name"] for c in candidates}
                for it in items:
                    nm = (it.get("title") or "").strip()
                    issns = _norm_issns(it.get("ISSN"))
                    if not nm:
                        continue
                    if nm not in seen:
                        candidates.append({"name": nm, "issn": issns,
                                           "id": None, "works_count": None})
                    if not chosen:
                        chosen = {"name": nm, "issn": issns, "id": None,
                                  "matched_by": "crossref-fuzzy"}
                if chosen and not chosen.get("id") and not chosen.get("issn"):
                    # 既无 source id 又无 ISSN 时才再查一次 OpenAlex 取 source id
                    try:
                        r2 = requests.get(_OA_SOURCES, params={"search": chosen["name"], "per-page": 3},
                                          headers={"User-Agent": _UA}, timeout=_TIMEOUT)
                        if r2.status_code == 200:
                            for it in (r2.json() or {}).get("results") or []:
                                if _norm_journal(it.get("display_name")) == _norm_journal(chosen["name"]):
                                    chosen["id"] = str(it.get("id") or "").rsplit("/", 1)[-1] or None
                                    if not chosen["issn"]:
                                        chosen["issn"] = _norm_issns(it.get("issn"))
                                    break
                    except Exception:
                        pass
        except Exception:
            pass

    if not chosen:
        return None
    chosen["candidates"] = candidates[:5]
    chosen["query_journal"] = s
    return chosen


def _openalex(query, year=None, author=None, title_only=False, limit=8,
              journal=None, title_keywords=None, sort=None):
    filters = []
    yfilter, yrange = _parse_year(year)
    if yfilter:
        filters.append(yfilter)
    if yrange:
        filters.append("from_publication_date:%s-01-01" % yrange[0])
        filters.append("to_publication_date:%s-12-31" % yrange[1])
    if author:
        aid = _resolve_author(author)
        if aid:
            filters.append("authorships.author.id:%s" % aid)
        else:
            filters.append("raw_author_name.search:%s" % author)
    if journal:
        if journal.get("id"):
            filters.append("primary_location.source.id:%s" % journal["id"])
        elif journal.get("issn"):
            filters.append("primary_location.source.issn:%s" % "|".join(journal["issn"]))
    kws = [k.strip() for k in re.split(r"[,;，、\s]+", str(title_keywords or "")) if k.strip()]
    if kws:
        filters.append("title.search:%s" % "|".join(kws))
    params = {
        "per-page": max(1, min(int(limit or 8), 50)),
        "select": _SELECT,
        "mailto": "bigfish-agent@example.com",
    }
    q = (query or "").strip()
    if q:
        if title_only:
            if not kws:
                filters.append("title.search:%s" % q)
            # title_keywords 已给时，query 退化为补充检索词（保持 OR 语义更可控）
        else:
            params["search"] = q
    if filters:
        params["filter"] = ",".join(filters)
    if sort and _SORT_MAP.get(str(sort).lower()):
        params["sort"] = _SORT_MAP[str(sort).lower()]
    r = requests.get(_OA_WORKS, params=params, headers={"User-Agent": _UA},
                     timeout=_TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError("openalex http %s: %s" % (r.status_code, r.text[:160]))
    data = r.json() or {}
    items = data.get("results") or []
    out = []
    for w in items:
        loc = w.get("primary_location") or {}
        src = loc.get("source") or {}
        auths = []
        for a in (w.get("authorships") or [])[:8]:
            nm = ((a or {}).get("author") or {}).get("display_name")
            if nm:
                auths.append(nm)
        abs_text = _abstract_text(w.get("abstract_inverted_index"))
        bib = w.get("biblio") or {}
        fp, lp = bib.get("first_page"), bib.get("last_page")
        pages = "%s-%s" % (fp, lp) if fp and lp else (fp or "")
        out.append({
            "title": w.get("title") or "",
            "date": w.get("publication_date") or "",
            "year": w.get("publication_year"),
            "venue": src.get("display_name") or "",
            "volume": bib.get("volume") or "",
            "issue": bib.get("issue") or "",
            "pages": pages,
            "doi": w.get("doi") or "",
            "authors": auths,
            "cited_by": w.get("cited_by_count"),
            "type": w.get("type") or "",
            "abstract": re.sub(r"\s+", " ", abs_text)[:360],
        })
    return out, (data.get("meta") or {}).get("count")


def _crossref(query, year=None, author=None, limit=8, journal=None, title_keywords=None):
    params = {
        "rows": max(1, min(int(limit or 8), 50)),
        "select": "title,DOI,issued,published,container-title,author,type,volume,issue,page",
    }
    yfilter, yrange = _parse_year(year)
    bits = []
    if yfilter:
        bits.append("from-pub-date:%s-01-01,until-pub-date:%s-12-31" % ((yfilter.split(":")[1],) * 2))
    if yrange:
        bits.append("from-pub-date:%s-01-01,until-pub-date:%s-12-31" % yrange)
    if journal and journal.get("issn"):
        bits.append("issn:%s" % journal["issn"][0])
    if bits:
        params["filter"] = ",".join(bits)
    q = (query or "").strip()
    kws = str(title_keywords or "").strip()
    if kws:
        params["query.title"] = " ".join(re.split(r"[,;，、\s]+", kws))
    elif q:
        params["query.bibliographic"] = q
    if author:
        params["query.author"] = author
    r = requests.get(_CR_WORKS, params=params, headers={"User-Agent": _UA},
                     timeout=_TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError("crossref http %s: %s" % (r.status_code, r.text[:160]))
    msg = (r.json() or {}).get("message") or {}
    out = []
    for it in (msg.get("items") or []):
        title = (it.get("title") or [""])[0] if isinstance(it.get("title"), list) else (it.get("title") or "")
        ct = it.get("container-title") or ""
        venue = ct[0] if isinstance(ct, list) and ct else (ct or "")
        yr, dt = None, ""
        parts = ((it.get("issued") or {}).get("date-parts") or [[None]])
        if parts and parts[0]:
            yr = parts[0][0]
            if len(parts[0]) >= 3:
                dt = "%04d-%02d-%02d" % (parts[0][0], parts[0][1], parts[0][2])
            elif len(parts[0]) == 2:
                dt = "%04d-%02d" % (parts[0][0], parts[0][1])
        auths = []
        for a in (it.get("author") or [])[:8]:
            nm = " ".join(x for x in [a.get("given"), a.get("family")] if x)
            if nm:
                auths.append(nm)
        out.append({
            "title": re.sub(r"<[^>]+>", "", title or ""),
            "date": dt,
            "year": yr,
            "venue": venue,
            "volume": it.get("volume") or "",
            "issue": it.get("issue") or "",
            "pages": it.get("page") or "",
            "doi": ("https://doi.org/%s" % it.get("DOI")) if it.get("DOI") else "",
            "authors": auths,
            "cited_by": None,
            "type": it.get("type") or "",
            "abstract": "",
        })
    return out, msg.get("total-results")


def paper_search(query="", year=None, author=None, title_only=False, limit=8,
                 journal=None, title_keywords=None, sort=None):
    """按标题/主题词/作者/期刊检索论文，返回紧凑 JSON 字符串。"""
    q = str(query or "").strip()
    author = str(author or "").strip() or None
    journal_name = str(journal or "").strip() or None
    tkw = str(title_keywords or "").strip() or None
    if not q and not author and not journal_name and not tkw:
        return json.dumps({"ok": False, "error": "query / author / journal / title_keywords 至少给一个"},
                          ensure_ascii=False)
    try:
        n = int(limit or 8)
    except (TypeError, ValueError):
        n = 8
    n = max(1, min(n, 50))

    resolved = None
    if journal_name:
        resolved = _resolve_journal(journal_name)
        if not resolved:
            return json.dumps({
                "ok": False,
                "error": "未解析到期刊 %r：OpenAlex 与 Crossref 都没有匹配的期刊，请换一个更接近的真实刊名再查"
                         % journal_name,
                "journal": journal_name, "results": [],
            }, ensure_ascii=False)

    errors = []
    try:
        results, total = _openalex(q, year=year, author=author,
                                   title_only=bool(title_only), limit=n,
                                   journal=resolved, title_keywords=tkw, sort=sort)
        if results:
            payload = {
                "ok": True, "source": "openalex", "total": total,
                "query": q, "year": year, "author": author,
                "title_keywords": tkw, "results": results,
            }
            if resolved:
                payload["journal_resolved"] = {
                    "query": resolved.get("query_journal"),
                    "name": resolved.get("name"),
                    "issn": resolved.get("issn"),
                    "matched_by": resolved.get("matched_by"),
                    "candidates": resolved.get("candidates"),
                }
            return json.dumps(payload, ensure_ascii=False)
        errors.append("openalex: 0 命中")
    except Exception as e:  # noqa: BLE001
        errors.append("openalex: %s" % str(e)[:160])

    if q or author or tkw:
        try:
            cq = q or ""
            results, total = _crossref(cq, year=year, author=author, limit=n,
                                       journal=resolved, title_keywords=tkw)
            if results:
                payload = {
                    "ok": True, "source": "crossref", "total": total,
                    "query": cq, "year": year, "author": author,
                    "title_keywords": tkw, "results": results,
                }
                if resolved:
                    payload["journal_resolved"] = {
                        "query": resolved.get("query_journal"),
                        "name": resolved.get("name"),
                        "issn": resolved.get("issn"),
                        "matched_by": resolved.get("matched_by"),
                        "candidates": resolved.get("candidates"),
                    }
                return json.dumps(payload, ensure_ascii=False)
            errors.append("crossref: 0 命中")
        except Exception as e:  # noqa: BLE001
            errors.append("crossref: %s" % str(e)[:160])
    payload = {
        "ok": False, "error": "；".join(errors) or "没有找到相关论文",
        "query": q, "year": year, "author": author,
        "title_keywords": tkw, "results": [],
    }
    if resolved:
        payload["journal_resolved"] = {
            "query": resolved.get("query_journal"),
            "name": resolved.get("name"),
            "issn": resolved.get("issn"),
            "matched_by": resolved.get("matched_by"),
            "candidates": resolved.get("candidates"),
        }
    return json.dumps(payload, ensure_ascii=False)


SCHEMA = {
    "type": "function",
    "function": {
        "name": "paper_search",
        "description": (
            "学术论文检索（OpenAlex 主库，Crossref 兜底）。按标题/主题词/作者/期刊查论文，"
            "返回标题、出版日期(YYYY-MM-DD)、年份、期刊/会议、卷(期)、起止页码、DOI、作者列表、被引数与摘要片段。"
            "适合：找某篇论文的准确标题/作者/期刊/年份；按作者+年份列出其全部论文；"
            "**按某本期刊 + 年份 + 标题关键词列出该刊的相关文章（含卷期页码与日期）**；"
            "用技术词核对某主题有哪些论文。journal 支持模糊匹配错记/简写的刊名（会返回最近的真实刊名）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "检索词：2~5 个英文实词/短语（技术名+对象+限定），不要整句长问句",
                },
                "year": {
                    "type": "string",
                    "description": "年份过滤：'2022' 或区间 '2020-2023'（可选）",
                },
                "author": {
                    "type": "string",
                    "description": "作者姓名（可选）；给 author 时可只传作者名列出其论文",
                },
                "journal": {
                    "type": "string",
                    "description": "期刊名或 ISSN（可选）：按某本期刊过滤；支持错记/简写（如 Economic Sociology → Economics and Sociology 自动匹配真实刊名）",
                },
                "title_keywords": {
                    "type": "string",
                    "description": "标题必须包含其中任一关键词（OR 语义），逗号或空格分隔（如 'migration, immigration, migrant, migrate, migrating'）；用完整单词及常见词形，不要用词干截断（migrat 匹配不到）",
                },
                "title_only": {
                    "type": "boolean",
                    "description": "true 表示只搜标题（默认 false 搜标题+摘要+全文）",
                },
                "sort": {
                    "type": "string",
                    "description": "排序：date(按出版日期) / year / citations(按被引)；默认相关度",
                },
                "limit": {
                    "type": "integer",
                    "description": "返回条数，默认 8，最多 50",
                },
            },
            "required": [],
        },
    },
}
