# -*- coding: utf-8 -*-
"""多源网页搜索。

设计要点：
1. 中文问题走高时效性搜索源（今日头条），英文/正式信息走 Bing；
2. 每个结果都用查询词做相关性打分，把"搜'瓦龙'返回'瓦'字百科"这类垃圾结果过滤掉；
3. 第一个源没拿到有效结果就自动换下一个，而不是拿到脏数据就返回。
"""
import json
import re
import time
from collections import OrderedDict
from functools import wraps
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_CACHE = OrderedDict()
_CACHE_MAX = 64

# 口语疑问尾巴，去掉后关键词更集中
_STOP_PATTERNS = (
    r"是多少", r"是什么", r"是啥", r"为什么", r"为啥", r"怎么样", r"怎么",
    r"给我(一个)?链接", r"给我", r"请问", r"帮我", r"查一下", r"搜一下",
    r"是不是", r"有哪些", r"多少", r"吗", r"呢", r"吧", r"啊", r"呀",
)


def _clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def _cached(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        key = "|".join(str(a) for a in args) + "|" + str(sorted(kwargs.items()))
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
        value = func(*args, **kwargs)
        _CACHE[key] = value
        if len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
        return value
    return wrapper


# 港台/大陆译名差异会让召回直接掉一半，统一成大陆媒体常用写法
_SYNONYMS = {
    "川普": "特朗普",
    "泽伦斯基": "泽连斯基",
    "普丁": "普京",
    "贺锦丽": "哈里斯",
}


def _simplify(query):
    q = query
    for src, dst in _SYNONYMS.items():
        q = q.replace(src, dst)
    for pat in _STOP_PATTERNS:
        q = re.sub(pat, " ", q)
    q = _clean(q)
    return q if len(q) >= 2 else _clean(query)


_MODIFIER_WORDS = (
    "赞美", "称赞", "夸奖", "表扬", "喜欢", "爱吃", "提到", "表示", "认为",
    "称为", "号称", "吐槽", "爆料",
)


def _keyword_variant(query):
    """把长问句压成关键词串：去掉评价性动词，虚词换成空格。

    "APEC 期间川普赞美的带帽子美食" -> "APEC 期间川普 带帽子美食"
    搜索源对这种"名词 + 空格"的查询召回率明显高于整句。
    """
    t = query
    for w in _MODIFIER_WORDS:
        t = t.replace(w, " ")
    t = re.sub("[" + "".join(_FUNC_CHARS) + "]", " ", t)
    t = re.sub(r"[，。？！、,.?!;；:：]", " ", t)
    parts = [p for p in t.split() if len(p) >= 2]
    return " ".join(parts) if parts else query


# 虚词：切 2-gram 时会把"美的""的带"这类跨词噪音切出来，含这些字的 gram 直接丢掉
_FUNC_CHARS = set("的了是在和与及就都也被把给让对从到而并等这那么吗呢吧啊呀啥我你他她它们有会能要个还又很太")


def _grams(text):
    """中文按 2-gram、英文/数字按词切分，用于相关性打分。"""
    norm = re.sub(r"[^\w\u4e00-\u9fff]+", " ", (text or "").lower())
    out = set()
    for seg in norm.split():
        if re.search(r"[\u4e00-\u9fff]", seg):
            if len(seg) == 1:
                out.add(seg)
            for i in range(len(seg) - 1):
                g = seg[i:i + 2]
                if not (set(g) & _FUNC_CHARS):
                    out.add(g)
        elif len(seg) > 1:
            out.add(seg)
    return out


def _relevance(item, grams):
    if not grams:
        return 1.0
    text = _grams(str(item.get("title", "")) + " " + str(item.get("snippet", "")))
    return len(grams & text) / len(grams)


def _is_chinese(query):
    han = len(re.findall(r"[\u4e00-\u9fff]", query))
    # 中英混排（"workbuddy 1000 积分 等于多少 token"）本质还是中文题，
    # 只按比例判会把它推给 Bing，而 Bing 对这种问题基本没有中文结果
    return han >= 3 and han >= len(query) * 0.15


# ---------------- 百科词条（背景知识） ----------------
# 通用搜索引擎对"这个词是什么"这类问题给不出定义，反而全是新闻碎片。
# 百科接口免费、无 key、结构化，还能自动做别名重定向（炮姐 -> 御坂美琴）。

_BAIKE_API = "https://baike.baidu.com/api/openapi/BaikeLemmaCardApi"
_ENTITY_SKIP = set("叫做为是有和与及的了在吗呢吧啊什么怎多少哪谁我你他她它们请问帮查")
# 这些词是"要找的东西"，不是"要解释的实体"，拿去查百科只会拿到无关定义
_ENTITY_GENERIC = {
    "表情包", "视频", "链接", "账号", "图片", "资料", "信息", "学历", "任职",
    "地址", "官网", "价格", "多少", "几号", "时间", "来源", "出处", "原版",
}

# 问"是什么/为什么/由来"的题，补一条词条定义往往比多一条新闻更有用
_WHY_PAT = re.compile(r"为什么|为啥|是什么|是啥|什么意思|由来|来源|溯源|出处|说法|梗|谁|怎么叫|为什么叫")


def _entity_terms(query):
    """从问句里猜可能的词条名，2~4 字的专名优先。

    "陶阿狗君老公抖音号" -> 陶阿狗君 / 陶阿 / 原串
    "瓦龙三人组"        -> 瓦龙三人 / 瓦龙 / 原串
    """
    out = []
    for tok in re.split(r"[^\w\u4e00-\u9fff]+", query):
        tok = tok.strip()
        han = len(re.findall(r"[\u4e00-\u9fff]", tok))
        has_latin = bool(re.search(r"[A-Za-z]", tok))
        # 纯中文要求 2 字以上；英文只认带大写的专名/缩写（GTA6、APEC、WorkBuddy），
        # 全小写的普通词（token、gif）不去查，否则会撞上一堆无关词条
        if han < 2:
            if not (has_latin and 2 <= len(tok) <= 12 and tok != tok.lower()):
                continue
        if len(tok) > 16:
            continue
        if any(ch in _ENTITY_SKIP for ch in tok):
            continue
        if tok in _ENTITY_GENERIC:
            continue
        # 只有中文长串才值得试前缀（"瓦龙三人组" -> "瓦龙"）；
        # 英文词拆前缀会把 WorkBuddy 拆成 Work，直接撞上"联通沃"
        if han >= 2 and len(tok) >= 4:
            out.extend([tok[:4], tok[:2], tok] if len(tok) > 5 else [tok, tok[:2]])
        else:
            out.append(tok)
    seen, uniq = set(), []
    for t in out:
        if len(t) >= 2 and t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq[:3]


@_cached
def lookup_baike(query):
    """查百科词条，返回定义卡；查不到返回 None。"""
    grams = _grams(query)
    for term in _entity_terms(query):
        try:
            r = requests.get(
                _BAIKE_API,
                params={"scope": 103, "format": "json", "appid": 379020, "bk_key": term},
                headers=HEADERS, timeout=6,
            )
            d = r.json()
        except Exception:
            continue
        if d.get("errno") not in (None, 0) or not d.get("abstract"):
            continue
        abstract = re.sub(r"<[^>]+>", "", d.get("abstract") or "")
        abstract = _clean(abstract).replace("\u3000", " ")
        if len(abstract) < 20:
            continue
        title = d.get("title") or term
        desc = _clean(d.get("desc") or "")
        # 词条可能只是字面撞上（"闪身步"命中的是花鼓灯步法），
        # 用词条名判断是否贴题，再用整句判断是否跑题，两层都不像就丢掉。
        # 英文缩写要先做一次子串直查：GTA6 的词条标题是 "Grand Theft Auto VI"，
        # 字面完全不同，但摘要里会写"简称 GTA6"，按 2-gram 算反而会被误杀。
        blob = (title + " " + desc + " " + abstract).lower()
        probe = {"title": title + " " + desc, "snippet": abstract}
        if term.lower() not in blob:
            if _grams(term) and _relevance(probe, _grams(term)) < 0.5:
                continue
            if grams and _relevance(probe, grams) < 0.12:
                continue
        card = []
        for c in (d.get("card") or [])[:5]:
            val = re.sub(r"<[^>]+>", "", str((c.get("value") or [""])[0]))
            if val and c.get("name"):
                card.append(f"{c['name']}：{_clean(val)[:30]}")
        return {
            "term": term,
            "title": title,
            "desc": desc,
            "abstract": abstract[:420],
            "card": card,
            "url": str(d.get("url") or "").replace("http://", "https://"),
        }
    return None


# ---------------- 各搜索源 ----------------

def _search_toutiao(query, max_results):
    """今日头条综合搜索：中文热点、短视频博主、网络梗覆盖最好。"""
    r = requests.get(
        "https://so.toutiao.com/search",
        params={"keyword": query, "pd": "synthesis"},
        headers=HEADERS, timeout=10,
    )
    soup = BeautifulSoup(r.text, "lxml")
    results = []
    for blk in soup.select("div.result-content"):
        txt = _clean(blk.get_text(" ", strip=True))
        txt = re.sub(r"^(全文|收起)\s*", "", txt)
        if len(txt) < 10:
            continue
        # 搜索建议、纠错提示、相关搜索之类的推荐块不是真实结果
        head = txt[:60]
        if txt.startswith(("大家都在搜", "其他人还搜了", "相关搜索", "猜你想搜", "热搜榜")):
            continue
        if any(k in head for k in ("仍然搜索", "当前结果为", "查看更多", "为您找到", "相关结果约")):
            continue
        # 头条的跳转链接是页面级 token，指不到具体结果，只有真实外链才采用
        link = ""
        for a in blk.find_all("a", href=True):
            href = str(a.get("href", ""))
            if href.startswith("http") and "profile.zjurl.cn" not in href:
                link = href
                break
        results.append({
            "title": txt[:60],
            "url": link or ("https://so.toutiao.com/search?keyword=" + quote(query)),
            "snippet": txt[:320],
            "source": "toutiao",
        })
        if len(results) >= max_results * 2:
            break
    return results


def _search_bing(query, max_results):
    r = requests.get(
        "https://www.bing.com/search?q=" + quote(query),
        headers=HEADERS, timeout=7,
    )
    soup = BeautifulSoup(r.text, "lxml")
    results = []
    for item in soup.select("li.b_algo")[:max_results * 2]:
        a = item.select_one("h2 a")
        if not a:
            continue
        p = item.select_one(".b_caption p")
        results.append({
            "title": _clean(a.get_text(" ", strip=True)),
            "url": a.get("href", ""),
            "snippet": _clean(p.get_text(" ", strip=True)) if p else "",
            "source": "bing",
        })
    return results


def _search_360(query, max_results):
    r = requests.get(
        "https://www.so.com/s?q=" + quote(query),
        headers={**HEADERS, "Referer": "https://www.so.com/"},
        timeout=7,
    )
    soup = BeautifulSoup(r.text, "lxml")
    results = []
    for item in soup.select("li.res-list")[:max_results * 2]:
        a = item.select_one("h3 a")
        if not a:
            continue
        p = item.select_one(".res-desc")
        results.append({
            "title": _clean(a.get_text(" ", strip=True)),
            "url": a.get("href", ""),
            "snippet": _clean(p.get_text(" ", strip=True)) if p else "",
            "source": "360",
        })
    return results


def _search_bilibili(query, max_results):
    """B 站视频搜索：网络梗、二次元、流行语的出处常常先出现在这里。"""
    r = requests.get(
        "https://api.bilibili.com/x/web-interface/search/type",
        params={"search_type": "video", "keyword": query, "page": 1},
        headers={**HEADERS, "Referer": "https://www.bilibili.com/"},
        timeout=7,
    )
    data = r.json()
    if data.get("code") != 0:
        return []
    items = (data.get("data") or {}).get("result") or []
    out = []
    for x in items[:max_results * 2]:
        title = re.sub(r"<[^>]+>", "", x.get("title", ""))
        out.append({
            "title": _clean(title),
            "url": "https://www.bilibili.com/video/" + str(x.get("bvid", "")),
            "snippet": _clean(x.get("description", ""))[:200],
            "source": "bilibili",
        })
    return out


_ENGINE_FUNCS = {
    "toutiao": _search_toutiao,
    "bing": _search_bing,
    "360": _search_360,
    "bilibili": _search_bilibili,
}


def _reorder(query):
    """把最长的词挪到最前面。

    头条的召回很吃词的顺序：以「APEC」开头会召回一堆 APEC 会议通稿，
    以「特朗普」开头才会召回那条"帽子菜"新闻。把最有辨识度的长词前置能显著提准。
    """
    toks = query.split()
    if len(toks) < 2:
        return query
    # 中文词比英文缩写更有辨识度，按"汉字的个数"排，而不是字符数
    return " ".join(sorted(
        toks, key=lambda t: (len(re.findall(r"[\u4e00-\u9fff]", t)), len(t)), reverse=True
    ))


def _try_engine(name, query, max_results, grams, threshold=0.34):
    try:
        items = _ENGINE_FUNCS[name](query, max_results)
    except Exception:
        return []
    # 长问句的 gram 多，命中率天然偏低，第一轮没结果就放低阈值再筛一次
    for th in (threshold, 0.2):
        scored = []
        for it in items:
            s = _relevance(it, grams)
            if s >= th:
                it["score"] = round(s, 2)
                scored.append((s, it))
        scored.sort(key=lambda x: -x[0])
        if len(scored) >= 2:
            return [it for _, it in scored]
        if th == 0.2:
            return [it for _, it in scored]
    return []


def _pack(results, q, tried, started, background=None):
    if not results and not background:
        return json.dumps(
            {
                "ok": False,
                "query": q,
                "error": "没有搜到相关内容，换一组更具体的关键词（加平台名、人名、年份）再试。",
                "tried": tried,
            },
            ensure_ascii=False,
        )
    results = results[:4]
    for r in results:
        r["snippet"] = r["snippet"][:180]
    payload = {
        "ok": True,
        "query": q,
        "count": len(results),
        "hint": "结果按相关性排序，第一条最相关；能回答就直接作答，不要重复搜索。",
        "results": results,
    }
    if background:
        payload["background"] = {
            "title": background["title"],
            "desc": background["desc"],
            "definition": background["abstract"],
            "fields": background["card"],
            "url": background["url"],
            "note": "百科词条的静态定义，用于补充背景；与最新新闻冲突时以新闻为准，不要把它当新闻事实引用。",
        }
        if not results:
            payload["hint"] = "没有搜到新闻，只拿到一条百科定义，可以据此回答概念类问题。"
    return json.dumps(payload, ensure_ascii=False)


@_cached
def web_search(query, max_results=4, engine="auto"):
    started = time.time()
    q = _simplify(query)

    results = []
    tried = []

    def _bg(question, hits):
        """需要的时候补一条词条定义，白跑一次请求的地方尽量少。"""
        if not _is_chinese(question):
            return None
        top = hits[0].get("score", 0) if hits else 0
        if len(hits) >= 3 and top >= 0.55 and not _WHY_PAT.search(query):
            return None
        bg = lookup_baike(question)
        tried.append("baike:" + (bg["title"] if bg else "0"))
        return bg

    # 中文查询：头条对词的顺序极敏感（"APEC 特朗普…" 召回会议通稿，
    # "特朗普 APEC…" 才召回那条新闻），所以先试长词前置，再用原序、关键词串兜底
    if engine in ("auto", "toutiao") and _is_chinese(q):
        cands = [_reorder(q)]
        if q not in cands:
            cands.append(q)
        kv = _keyword_variant(q)
        if kv not in cands:
            cands.append(kv)
        for cand in cands:
            got = _try_engine("toutiao", cand, max_results, _grams(cand))
            tried.append(f"toutiao({cand[:14]}):{len(got)}")
            if got and got[0].get("score", 0) >= 0.55:
                results, q = got, cand
                break
            if got and not results:
                results, q = got, cand
        if engine == "toutiao" or (results and results[0].get("score", 0) >= 0.55):
            return _pack(results, q, tried, started, _bg(q, results))

    order = ["bing", "toutiao", "360"] if not _is_chinese(q) else ["bing", "360"]
    if engine != "auto":
        order = [engine]

    for name in order:
        got = _try_engine(name, q, max_results, _grams(q))
        tried.append(f"{name}:{len(got)}")
        if len(got) >= 2:
            results = got
            break
        if got and not results:
            results = got

    # 长问句搜不到时，压成关键词串再试一次（搜索引擎对"名词 + 空格"更友好）
    if not results:
        alt = _keyword_variant(q)
        if alt != q:
            got = _try_engine("toutiao", alt, max_results, _grams(alt))
            tried.append(f"toutiao-alt:{len(got)}")
            if got:
                results = got
                q = alt

    # 中文短问题在通用搜索里常常没有结果，补一次 B 站（网络梗/出处类信息密度高）
    if len(results) < 2 and _is_chinese(q):
        extra = _try_engine("bilibili", q, max_results, _grams(q))
        tried.append(f"bilibili:{len(extra)}")
        seen = {r["title"] for r in results}
        results += [e for e in extra if e["title"] not in seen]

    return _pack(results, q, tried, started, _bg(q, results))


SCHEMA = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "联网搜索，返回标题、链接、摘要。query 请用 2~4 个空格分隔的关键词，"
            "例如「APEC 特朗普 帽子 美食」，不要直接传整句问句；"
            "涉及最新消息、具体事实、数据、流行语时必须先搜索，不要凭记忆回答。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词或完整问句"},
                "engine": {
                    "type": "string",
                    "description": "搜索引擎：auto（默认，中文走头条、英文走 Bing）/ toutiao / bing / 360 / bilibili",
                },
            },
            "required": ["query"],
        },
    },
}
