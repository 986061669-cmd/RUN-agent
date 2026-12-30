# -*- coding: utf-8 -*-
"""排序融合。

多源检索的经典问题是"各源各自有一份排名，怎么合成一份"。这里用 RRF
（Reciprocal Rank Fusion）做基础融合，再叠加三个业务信号：

  score = 0.50 * RRF + 0.30 * 相关度 + 0.20 * 时效
  （时间敏感问题：0.40 / 0.30 / 0.30）

RRF 的好处是不依赖各源分数的量纲（头条没有分数、B 站有播放量、Bing 有隐式排序），
只用名次，抗"某个源整体分虚高"的能力很强。
"""
import math

from .textutil import grams, norm_url, overlap, title_similar

RRF_K = 20          # RRF 平滑常数，越大越弱化头部名次差异
DUP_TITLE = 0.72    # 标题相似度超过这个值视为同一事件

# 这些不是"能读的文章"，而是站内功能页/聚合页，正文精读抓不到东西，
# 留在结果里只会挤掉真正有用的条目
_JUNK_HOSTS = (
    "wenku.so.com", "image.so.com", "so.com/link", "so.com/s?",
    "baike.so.com/doc", "zhidao.baidu.com/question", "v.qq.com/x/cover",
    "tv.360kan.com", "ai.so.com/search",
)
_JUNK_TITLE = ("360文库", "360图片", "360视频", "短视频大全", "百度图片", "百度文库",
               "相关搜索", "图片大全")


def _junk(item):
    url = str(item.get("url", ""))
    title = str(item.get("title", ""))
    if any(h in url for h in _JUNK_HOSTS):
        return True
    if any(t in title for t in _JUNK_TITLE):
        return True
    # 没有链接、摘要又特别短，基本是搜索页的导航块
    if not url.startswith("http") and len(item.get("snippet", "")) < 40:
        return True
    return False


def _relevance(item, qgrams):
    title_g = grams(item.get("title", ""))
    snip_g = grams(item.get("snippet", ""))
    # 标题命中比摘要命中更有说服力，权重 3:1
    t = overlap(qgrams, title_g)
    s = overlap(qgrams, snip_g)
    return round(0.75 * t + 0.25 * s, 3)


def fuse(runs):
    """runs: [(engine_name, weight, [items...]), ...] -> 带 rrf 分数的候选列表。"""
    scores = {}
    for name, weight, items in runs:
        for rank, it in enumerate(items):
            key = norm_url(it.get("url", "")) or ("title:" + it.get("title", "")[:60])
            item = scores.get(key)
            if item is None:
                item = dict(it)
                item["_engines"] = []
                item["rrf"] = 0.0
                scores[key] = item
            item["rrf"] += weight / (RRF_K + rank + 1)
            if name not in item["_engines"]:
                item["_engines"].append(name)
            # 保留信息量更大的摘要 / 更近的日期
            if len(it.get("snippet", "")) > len(item.get("snippet", "")):
                item["snippet"] = it["snippet"]
            if it.get("days") is not None and (item.get("days") is None or it["days"] < item["days"]):
                item["days"], item["date"] = it["days"], it.get("date") or item.get("date")
    return list(scores.values())


def rank(candidates, qgrams, time_sensitive=False, want_def=False):
    """打分 + 去重 + 截断，返回排好序的列表。"""
    from .textutil import freshness

    candidates = [c for c in candidates if not _junk(c)]

    for it in candidates:
        it["relevance"] = _relevance(it, qgrams)
        it["fresh"] = round(freshness(it.get("days")), 3)
        it["multi"] = len(it.get("_engines", []))
        it["_rrf_norm"] = math.log1p(it["rrf"] * 100) / 6.0

    # 权重随问题类型调整：时效题给新鲜度加权，定义题给相关度加权
    if time_sensitive:
        w = (0.42, 0.28, 0.30)
    elif want_def:
        w = (0.45, 0.45, 0.10)
    else:
        w = (0.50, 0.35, 0.15)

    for it in candidates:
        base = w[0] * it["_rrf_norm"] + w[1] * it["relevance"] + w[2] * it["fresh"]
        # 同一事件被多个源同时召回，说明是真实热点，给一点加成
        base += min(0.06 * (it["multi"] - 1), 0.12)
        it["score"] = round(base, 3)

    # 去重：URL 相同已在 fuse 里合并，这里再压一遍"同一事件不同站点"。
    # 但同一站点的不同路径类型（/user/ 主页 vs /hashtag/ 话题 vs /video/ 视频）不是同一实体，
    # 标题都叫「XX - 抖音」也不能互相顶掉（曾把官方主页顶成话题页）。
    candidates.sort(key=lambda x: -x["score"])
    kept = []
    for it in candidates:
        dup = False
        for k in kept:
            if title_similar(it["title"], k["title"]) < DUP_TITLE:
                continue
            ua, ub = it.get("url", ""), k.get("url", "")
            # 同站但路径类型不同（/user/ 主页 vs /hashtag/ 话题）不是同一实体，不能互顶
            if _host_key(ua) == _host_key(ub) and _path_key(ua) != _path_key(ub):
                continue
            dup = True
            break
        if not dup:
            kept.append(it)
    for it in kept:
        it.pop("_rrf_norm", None)
        it.pop("_engines", None)
    return kept


def _host_key(url):
    try:
        from urllib.parse import urlsplit
        h = (urlsplit(str(url)).netloc or "").lower()
        return h[4:] if h.startswith("www.") else h
    except Exception:
        return ""


def _path_key(url):
    """URL 路径的第一段（/user/xxx → user，/hashtag/xxx → hashtag），用于判断是否同一类实体。"""
    try:
        from urllib.parse import urlsplit
        parts = [p for p in urlsplit(str(url)).path.split("/") if p]
        return parts[0] if parts else ""
    except Exception:
        return ""


def filter_low(kept, threshold=0.16, min_keep=2):
    """相关度太低的结果宁可不给，否则会把模型带偏（出现过搜"美食"返回"带"字字典页）。

    只有确实一条都不达标时，才退而求其次给最靠前的两条，并让上层标注低置信度。
    """
    good = [x for x in kept if x.get("relevance", 0) >= threshold]
    if len(good) >= min_keep:
        return good
    return kept[:max(min_keep, len(good))] if kept else []
