# -*- coding: utf-8 -*-
"""web_search 工具入口。

真正的检索逻辑在 `tools/search/` 子包里（查询理解 → 多源并发 → 融合排序 → 正文精读），
这里只做参数校验、把结果包装成模型能吃的 JSON，以及保持对外接口稳定。

旧版本只有"单源 + 4 条摘要"，问题是一句摘要回答不了"为什么/怎么回事"，
且某些源被风控时整轮就没结果。现在一次搜索内部会并发跑 6 个源、多条检索式，
并把最相关几条的正文原句抽出来一起返回。
"""
import json
import queue
import threading

from .search import HEADERS, lookup_baike, search as _search, trending as _trending

# 12-27 第一轮里 3 道题的 web_search 挂到 55s 工具硬上限才返回（占掉大半时间预算）：
# 在工具入口加一层墙钟闸门，超时就快速返回失败，让模型换关键词或直接用已有材料作答。
SEARCH_WALL_TIMEOUT = 22.0


def _search_capped(query, max_results, depth):
    q = queue.Queue(maxsize=1)

    def _work():
        try:
            q.put(("ok", _search(query, max_results=max_results, depth=depth)))
        except Exception as e:  # noqa: BLE001
            q.put(("err", "%s: %s" % (type(e).__name__, str(e)[:120])))

    threading.Thread(target=_work, daemon=True).start()
    try:
        kind, val = q.get(timeout=SEARCH_WALL_TIMEOUT)
    except queue.Empty:
        return json.dumps({
            "ok": False,
            "error": "检索超过 %.0f 秒未返回，已中止。请改用更短的关键词，或直接用已有材料作答。"
                     % SEARCH_WALL_TIMEOUT,
        }, ensure_ascii=False)
    if kind == "err":
        return json.dumps({"ok": False, "error": "检索异常 " + val}, ensure_ascii=False)
    return val

# 保持 `from .web_search import HEADERS` 的老引用可用（web_fetch 等模块在用）
__all__ = ["web_search", "lookup_baike", "trending", "HEADERS", "SCHEMA", "TREND_SCHEMA"]


def web_search(query, max_results=6, depth="auto", engine="auto"):
    """query: 关键词或问句；depth: quick 只要摘要 / auto 精读 3 篇 / deep 精读 5 篇。"""
    query = (query or "").strip()
    if not query:
        return json.dumps({"ok": False, "error": "query 不能为空"}, ensure_ascii=False)
    try:
        n = max(3, min(int(max_results or 6), 10))
    except (TypeError, ValueError):
        n = 6
    if depth not in ("quick", "auto", "deep"):
        depth = "auto"
    return _search_capped(query, n, depth)


def trending(topic="", limit=20):
    return _trending(topic=topic, limit=limit)


SCHEMA = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "多源联网搜索：并行查询头条/Bing/Bing资讯/360/B站视频/B站专栏，"
            "自动精读最相关网页正文并抽出一手原句；公司财报/业绩类问题还会自动查通讯社原文"
            "（source=prwire）。返回标题、链接、日期、摘要、key_points；原文表格会放在 tables"
            "（每行 `科目 | 本期 | 上期`）。"
            "query 用 2~4 个空格分隔的关键词，例如「APEC 特朗普 帽子 美食」，不要整句照搬；"
            "涉及最新消息、具体事实、数据、流行语时必须先搜，不要凭记忆回答。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词（2~4 个，空格分隔）"},
                "depth": {
                    "type": "string",
                    "enum": ["quick", "auto", "deep"],
                    "description": "quick=只取摘要(最快)；auto=自动精读最相关 3 篇(默认)；deep=精读 5 篇(信息最全)",
                },
                "max_results": {"type": "integer", "description": "返回条数，默认 6，最多 10"},
            },
            "required": ["query"],
        },
    },
}

TREND_SCHEMA = {
    "type": "function",
    "function": {
        "name": "trending",
        "description": (
            "查当前实时热榜：微博热搜 / 抖音热榜 / 头条热榜（每榜前 20~30 条）。"
            "问「最近最火的梗」「今天有什么热搜」「现在大家都在聊什么」时先用它，"
            "再用 web_search 查具体条目的细节。传 topic 则只返回榜单里相关的条目。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "可留空；填了就在榜单里筛相关条目"},
                "limit": {"type": "integer", "description": "每个榜返回条数，默认 20"},
            },
            "required": [],
        },
    },
}
