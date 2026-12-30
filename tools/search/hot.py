# -*- coding: utf-8 -*-
"""热榜层：微博 / 抖音 / 头条 三个实时榜单。

为什么单独一层：
"最新的梗是什么"这类问题，通用搜索往往只能召回旧文章（索引没跟上），
而热榜是按当前热度实时排序的，天然覆盖"刚火起来的东西"。
两个用途：
1. 时间敏感/网络梗类问题，把榜单里与提问相关的条目作为额外证据；
2. 用户直接问"今天有什么热搜"时，单独作为工具返回。
"""
import concurrent.futures as cf

import requests

from .textutil import HEADERS, clean, grams, overlap

BOARDS = {
    "weibo": "https://weibo.com/ajax/side/hotSearch",
    "douyin": "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/",
    "toutiao": "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc",
}


def _weibo():
    r = requests.get(BOARDS["weibo"], headers={**HEADERS, "Referer": "https://weibo.com/"}, timeout=6)
    data = (r.json() or {}).get("data") or {}
    out = []
    for x in data.get("realtime") or []:
        word = clean(x.get("word") or x.get("note") or "")
        if word:
            out.append({"title": word, "hot": _num(x.get("num") or x.get("raw_hot")),
                        "board": "微博热搜", "url": "https://s.weibo.com/weibo?q=" + word})
    return out


def _toutiao():
    r = requests.get(BOARDS["toutiao"], headers=HEADERS, timeout=6)
    out = []
    for x in (r.json() or {}).get("data") or []:
        title = clean(x.get("Title") or "")
        if title:
            out.append({"title": title, "hot": _num(x.get("HotValue")),
                        "board": "头条热榜", "url": x.get("Url") or ""})
    return out


def _douyin():
    r = requests.get(BOARDS["douyin"], headers={**HEADERS, "Referer": "https://www.douyin.com/"}, timeout=6)
    out = []
    for x in (r.json() or {}).get("word_list") or []:
        word = clean(x.get("word") or "")
        if word:
            out.append({"title": word, "hot": _num(x.get("hot_value")),
                        "board": "抖音热榜", "url": "https://www.douyin.com/search/" + word})
    return out


_FETCHERS = {"微博热搜": _weibo, "头条热榜": _toutiao, "抖音热榜": _douyin}

# 榜单里政治/时政类条目与"网络梗/流行语"无关，且不适合作为聊天素材，
# 直接挡掉，避免模型把时政新闻当成"最近流行的梗"来回答
_SENSITIVE = (
    "政治局", "中央", "解放军", "台湾", "台独", "外交部", "国防部", "白宫", "国务院",
    "人大", "政协", "主席", "总书记", "省委", "纪委", "反腐", "立案", "逮捕", "判决",
    "战争", "军事", "导弹", "演习", "制裁", "关税", "外交",
)


def _num(v):
    """热度值有的平台给数字、有的给字符串（"1234567"、"12.3万"），统一成 int。"""
    if isinstance(v, (int, float)):
        return int(v)
    t = str(v or "").strip()
    m = re.search(r"[\d.]+", t)
    if not m:
        return 0
    n = float(m.group(0))
    if "万" in t:
        n *= 10000
    elif "亿" in t:
        n *= 100000000
    return int(n)


def _keep(item):
    title = item.get("title", "")
    return not any(w in title for w in _SENSITIVE)


def hot_items(max_each=30, timeout=7):
    """并发拉三个榜单，任一失败不影响其他。"""
    out = []
    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        futures = {ex.submit(fn): name for name, fn in _FETCHERS.items()}
        try:
            for fut in cf.as_completed(futures, timeout=timeout):
                try:
                    items = fut.result() or []
                except Exception:
                    continue
                out.extend([x for x in items[:max_each] if _keep(x)])
        except (cf.TimeoutError, TimeoutError):
            pass
    return out


def match(query, items, threshold=0.34, limit=6):
    """从榜单里挑出与提问真正相关的条目。"""
    qg = grams(query)
    scored = []
    for it in items:
        s = overlap(qg, grams(it["title"]))
        if s >= threshold:
            it = dict(it)
            it["match"] = round(s, 2)
            scored.append((s, it))
    scored.sort(key=lambda x: -x[0])
    return [it for _, it in scored[:limit]]
