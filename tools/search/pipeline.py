# -*- coding: utf-8 -*-
"""检索流水线：查询理解 -> 多源并发召回 -> 融合排序 -> 正文精读 -> 打包。

设计目标（相对"单源、一次、返回 4 条摘要"的旧实现）：
* 召回：6 个检索源 × 多条检索式并发，任一源失败自动降级；
* 精度：RRF 融合 + 字段加权相关度 + 时效信号，跨源去重；
* 深度：自动精读前几条正文，抽出"直接回答问题的原句"，而不是只给一句摘要；
* 时效：热榜层补"刚火起来"的内容，时间敏感问题强制按新鲜度加权；
* 可观测：返回 coverage / elapsed / 引擎健康度，方便调参与写报告。
"""
import concurrent.futures as cf
import json
import time

from . import hot, rank, wire
from .baike import lookup as baike_lookup
from .cache import HEALTH
from .content import deep_read
from .engines import ENGINES, engine_query, run_engine
from .query import analyze
from .zhihu import lookup as zhihu_lookup
from .textutil import grams, norm_url, truncate

MAX_CANDIDATES = 90


def _pick_engines(plan):
    if plan.lang == "en":
        names = ["bing", "seznam", "360"]
    elif plan.is_meme:
        # 网络梗：视频/专栏里才有一手出处，权重高的通用源照旧保留
        names = ["toutiao", "bilibili", "bili-article", "bing", "360", "360-news"]
    else:
        names = ["toutiao", "bing", "360-news", "360", "bilibili", "bili-article"]
    return [n for n in names if n in ENGINES and HEALTH.good(n)]


def _run(tasks, deadline, plan=None):
    """并发跑一批 (engine, query, limit)，超时就丢掉未完成的部分。

    空结果是否算"这个源坏了"要区分：中文源拿到英文查询本来就会空，
    这种情况不能计入熔断，否则一次英文提问就会把三个中文源关掉 90 秒。
    """
    runs = []
    if not tasks:
        return runs
    remaining = max(1.0, deadline - time.time())
    ex = cf.ThreadPoolExecutor(max_workers=min(8, len(tasks)))
    try:
        futures = {ex.submit(run_engine, name, q, limit): (name, q) for name, q, limit in tasks}
        try:
            for fut in cf.as_completed(futures, timeout=remaining):
                name, q = futures[fut]
                try:
                    items = fut.result() or []
                except Exception:
                    items = []
                zh_ok = bool(plan) and getattr(plan, "lang", "zh") != "en"
                if items:
                    HEALTH.record(name, len(items))
                elif zh_ok and ENGINES[name].get("lang") == "zh":
                    HEALTH.record(name, 0)
                runs.append((name, ENGINES[name]["weight"], items))
        except (cf.TimeoutError, TimeoutError):
            pass
    finally:
        # 到点就交已完成的源，不等慢引擎（with 会 wait=True 拖死整次检索）
        ex.shutdown(wait=False)
    return runs


def _try_lock(payload, query):
    """同一问句 10 分钟内只真跑一次（缓存放在这里，命中时补一个 cached 标记）。"""
    from .cache import SEARCH_CACHE, TTL_SEARCH
    key = "search|v2|" + query + "|" + json.dumps(payload, sort_keys=True)
    hit = SEARCH_CACHE.get(key)
    return hit


def _save_cache(key, value, ttl):
    from .cache import SEARCH_CACHE
    SEARCH_CACHE.set(key, value, ttl)


def _pack(plan, results, tried, started, extras):
    elapsed = round(time.time() - started, 2)
    if not results and not extras.get("background") and not extras.get("hot") and not extras.get("profile"):
        return json.dumps({
            "ok": False,
            "query": plan.raw,
            "keywords": plan.keywords,
            "error": "六个检索源都没拿到相关内容。换个说法再搜：加平台名（抖音/微博/知乎/B站）、"
                     "加时间（2026）、加人物身份，或把人名/作品名写全。",
            "tried": tried,
            "elapsed": elapsed,
        }, ensure_ascii=False)

    out = []
    for it in results:
        row = {
            "title": it["title"],
            "url": it["url"],
            "source": it["source"],
            "date": it.get("date") or "",
            "relevance": it.get("relevance", 0),
            "snippet": truncate(it.get("snippet", ""), 260),
        }
        if it.get("key_points"):
            row["key_points"] = it["key_points"]
        if it.get("tables"):
            row["tables"] = it["tables"][:100]
        out.append(row)

    payload = {
        "ok": True,
        "query": plan.raw,
        "keywords": plan.keywords,
        "queries_used": plan.variants[:3],
        "count": len(out),
        "results": out,
        "coverage": {
            "engines": sorted({r["source"] for r in out}),
            "tried": tried,
            "candidates": extras.get("candidates", len(out)),
            "deduped": extras.get("deduped", 0),
            "deep_read": extras.get("deep_read", 0),
        },
        "elapsed": elapsed,
        "hint": "结果已按 相关度×时效×多源一致性 排序，带 key_points 的是正文原句、可信度最高。"
                "带 tables 的是公告/财报原文里的表格行（按 | 分列：科目 | 本期 | 上期），"
                "明细科目金额、分项数字直接看这里，引用时写清币种和单位（千美元/百万美元等）。"
                "能回答就直接作答；确实缺某一块（比如具体账号、具体数字）再换关键词补搜一次。",
    }
    if plan.time_sensitive:
        payload["hint"] += " 这是时效性问题：优先采信带近期日期（date 字段）的条目，旧闻只作背景。"
    if extras.get("hot"):
        payload["hot_board"] = extras["hot"]
        payload["hint"] += " hot_board 是当前实时热榜命中的条目，代表「正在被讨论」，判断最新梗优先看它。"
    if extras.get("hot_general"):
        payload["current_hot"] = [
            {"title": x["title"], "hot": x["hot"], "board": x["board"]} for x in extras["hot_general"]]
        payload["hint"] += (" current_hot 是各平台此刻最热的话题（与提问无直接关联），"
                            "用来判断「最近在流行什么」，不要把无关条目说成答案。")
    if extras.get("background"):
        bg = extras["background"]
        payload["background"] = {
            "title": bg["title"],
            "desc": bg["desc"],
            "definition": bg["abstract"],
            "fields": bg["card"],
            "url": bg["url"],
            "note": "百科定义用于补充背景，不是新闻事实；与搜索到的最新消息冲突时以新闻为准。",
        }
    if extras.get("profile"):
        p = extras["profile"]
        payload["zhihu_profile"] = {
            "name": p["name"],
            "answer_count": p["answer_count"],
            "follower_count": p["follower_count"],
            "headline": p["headline"],
            "url": p["url"],
            "as_of": p["as_of"],
            "note": p["note"],
        }
        payload["hint"] += (" zhihu_profile 是知乎公开成员接口返回的资料与实时计数（as_of 为抓取时间），"
                            "回答数类问题直接引用并写明该截止时刻；没有历史快照，不要编造过去某天的数值。")
    if extras.get("stale_warning"):
        payload["warning"] = extras["stale_warning"]
    if extras.get("low_conf"):
        payload["warning"] = ("结果与提问的关联度偏低，可能关键词不对；"
                              "换一组更具体的词（人名/作品名/平台名/年份）再搜一次更靠谱。")
    return json.dumps(payload, ensure_ascii=False)


def search(query, max_results=6, depth="auto"):
    started = time.time()
    plan = analyze(query)
    # 相关度基准用"自然短语"：它包含全部实词，不会因为压关键词而丢掉语义
    qgrams = grams(plan.natural or plan.keywords or plan.raw)
    if not qgrams:
        qgrams = grams(plan.raw)

    eng_cache_key = "search|q|%s|%s|%s" % (query, max_results, depth)
    cached = _try_lock(eng_cache_key, "same")
    if isinstance(cached, dict) and cached.get("payload"):
        payload = json.loads(cached["payload"])
        payload["cached"] = True
        return json.dumps(payload, ensure_ascii=False)

    deadline = started + 9.0          # 整轮召回的时间上限
    tried = []
    candidates = []

    # ---------- 通讯社原文层：财报 / 科目类问题，并行查电头稿 ----------
    # 新闻摘要里往往没有明细科目，公告原文（PR Newswire 等）的表格里才有；
    # 单独放一个线程，和六个引擎的召回同时跑，不额外占时间。
    wire_pool = wire_fut = None
    if wire.wants_wire(plan.raw):
        wire_pool = cf.ThreadPoolExecutor(max_workers=1)
        wire_fut = wire_pool.submit(wire.lookup, plan.raw, 2, 7.0)

    # ---------- 第一轮：所有引擎跑主检索式 ----------
    names = _pick_engines(plan)
    runs = _run([(n, engine_query(n, plan), 10) for n in names], deadline, plan)
    for name, _, items in runs:
        tried.append("%s:%d" % (name, len(items)))
    if runs:
        candidates = rank.fuse(runs)

    wire_items = []
    if wire_fut is not None:
        try:
            wire_items = wire_fut.result(timeout=max(0.5, deadline - time.time())) or []
        except Exception:
            wire_items = []
        finally:
            wire_pool.shutdown(wait=False)
        if wire_items:
            tried.append("prwire:%d" % len(wire_items))

    # ---------- 第二轮：覆盖率不够时，用别的检索式补 ----------
    def coverage_ok():
        if not candidates:
            return False
        top = max(c.get("relevance", 0) for c in candidates[:5]) if candidates else 0
        return len(candidates) >= 8 and top >= 0.55

    if not coverage_ok() and time.time() < deadline - 3:
        alt = [v for v in plan.variants[1:3]]
        alt_names = ("toutiao", "bing", "seznam") if getattr(plan, "lang", "zh") == "en" else ("toutiao", "bing")
        tasks = [(n, v, 8) for v in alt for n in alt_names if n in ENGINES and HEALTH.good(n)]
        runs2 = _run(tasks, deadline, plan)
        for name, _, items in runs2:
            tried.append("%s(alt):%d" % (name, len(items)))
        if runs2:
            candidates = rank.fuse(runs + runs2)

    ranked = rank.rank(candidates, qgrams, plan.time_sensitive, plan.wants_definition)
    total_before = len(ranked)
    ranked = rank.filter_low(ranked)
    results = ranked[:max_results]
    # 实体主页（抖音/微博/知乎/B站账号页）别被聚合页/百科挤掉：问到某个博主时它是最该点开的一页
    entity_keys = ("douyin.com/user/", "weibo.com/u/", "weibo.com/p/100505", "zhihu.com/people/",
                   "space.bilibili.com/")
    if results and not any(any(k in str(r.get("url", "")) for k in entity_keys) for r in results):
        ent = next((c for c in ranked if any(k in str(c.get("url", "")) for k in entity_keys)), None)
        if ent is not None:
            results = results[:-1] + [ent] if len(results) >= max_results else results + [ent]
    if wire_items:
        # 原文层置顶：业绩公告 / 通讯社电头稿比二手报道更该先被精读
        wranked = rank.rank(rank.fuse([("prwire", 1.05, wire_items)]),
                            qgrams, plan.time_sensitive, plan.wants_definition)
        wurls = {norm_url(it.get("url", "")) for it in wranked}
        results = (wranked[:2] + [r for r in results if norm_url(r.get("url", "")) not in wurls])
        results = results[:max_results]
    low_conf = bool(results) and max(r.get("relevance", 0) for r in results) < 0.2

    # ---------- 热榜：时效/梗类问题补"正在被讨论"的内容 ----------
    hot_hits, hot_general = [], []
    if plan.time_sensitive or plan.is_meme:
        try:
            items = hot.hot_items()
            hot_hits = hot.match(plan.keywords or plan.raw, items, limit=5)
            tried.append("hot:%d" % len(hot_hits))
            if not hot_hits and items:
                # 榜单里没有直接相关条目时，把当前最热的几条作为"环境信息"给模型，
                # 让它判断"用户说的这个梗是不是最近才火的"
                hot_general = sorted(items, key=lambda x: -(x.get("hot") or 0))[:6]
        except Exception:
            pass

    # ---------- 精读：把前几条正文抓下来 ----------
    deep = 0
    top_n = {"quick": 0, "auto": 4, "deep": 6}.get(depth, 4)
    if top_n and results:
        need = (not plan.time_sensitive) or plan.wants_definition or len(results) < 5
        if need or depth == "deep":
            deep = deep_read(results, plan.keywords or plan.raw, top=top_n)

    # 原文表格里按科目词定位对应行（中英对照），置顶并写进 key_points
    if results:
        for it in results:
            rows = it.get("tables")
            if not rows:
                continue
            hits = wire.highlight(plan.raw, rows)
            if not hits:
                continue
            it["tables"] = hits + [r for r in rows if r not in hits]
            kp = [("表格： " + h) for h in hits[:3]] + list(it.get("key_points") or [])
            it["key_points"] = kp[:6]

    # ---------- 背景定义 ----------
    background = None
    if plan.wants_definition or plan.is_meme or len(results) < 3:
        if plan.lang != "en":
            background = baike_lookup(plan.raw)
            tried.append("baike:" + (background["title"] if background else "0"))

    # ---------- 知乎用户资料：主页/回答页有登录墙，改走公开成员接口 ----------
    profile = None
    if plan.lang != "en":
        profile = zhihu_lookup(plan.raw)
        if profile:
            tried.append("zhihu-profile")

    # ---------- 时效告警：全都很旧，说明可能是"上一届" ----------
    stale = ""
    if plan.time_sensitive and results:
        fresh_cnt = sum(1 for r in results if (r.get("days") is not None and r["days"] <= 45))
        if fresh_cnt == 0:
            stale = ("这批结果里没有 45 天内的内容，可能搜到的是上一届/旧版本；"
                     "建议按当前年份加限定词再搜一次。")

    extras = {"background": background, "hot": hot_hits, "hot_general": hot_general,
              "profile": profile,
              "candidates": total_before,
              "deduped": max(total_before - len(results), 0), "deep_read": deep,
              "stale_warning": stale, "low_conf": low_conf}
    payload = _pack(plan, results, tried, started, extras)
    _save_cache(eng_cache_key, {"payload": payload}, 600)
    return payload


# ---------------- 对外工具：趋势 / 热榜 ----------------

def trending(topic="", limit=20):
    """不带 topic 时给当前热榜，带 topic 时只挑相关条目。"""
    started = time.time()
    items = hot.hot_items(max_each=30)
    if not items:
        return json.dumps({"ok": False, "error": "热榜接口暂时不可用，改用 web_search 搜索。"},
                          ensure_ascii=False)
    if topic:
        hits = hot.match(topic, items, threshold=0.2, limit=limit)
        if hits:
            payload = {"ok": True, "topic": topic, "count": len(hits), "items": hits}
        else:
            payload = {"ok": False, "topic": topic,
                       "error": "当前热榜里没有和「%s」相关的条目，说明它还没上榜或已经过气；"
                                "用 web_search 搜它的出处和历史。" % topic}
        payload["elapsed"] = round(time.time() - started, 2)
        return json.dumps(payload, ensure_ascii=False)

    grouped = {}
    for it in items:
        grouped.setdefault(it["board"], []).append(it)
    payload = {
        "ok": True,
        "count": len(items),
        "boards": {k: [{"title": v["title"], "hot": v["hot"], "url": v["url"]} for v in vals[:limit]]
                   for k, vals in grouped.items()},
        "hint": "这是各大平台此刻的实时榜单，判断「最新梗/今天发生了什么」以此为起点，"
                "要细节再用 web_search 搜具体条目。",
        "elapsed": round(time.time() - started, 2),
    }
    return json.dumps(payload, ensure_ascii=False)
