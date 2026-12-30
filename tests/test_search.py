# -*- coding: utf-8 -*-
"""检索层单元测试（不联网，纯离线断言）。

覆盖的是"改一处就把别处弄坏"的高风险点：
查询理解、2-gram 切分、日期抽取、RRF 融合、去重、正文关键句筛选。
运行：python tests/test_search.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.search import rank
from tools.search.content import key_sentences
from tools.search.query import analyze, entity_terms
from tools.search.textutil import extract_date, grams, norm_url, overlap


def test_grams():
    g = grams("2026年最新的网络热梗")
    # 数字必须整体成词，否则任何带 2026 的无关标题都会命中
    assert "2026" in g, g
    assert "20" not in g and "26" not in g, g
    assert "网络" in g and "热梗" in g, g
    # 虚词不参与 2-gram，避免"的带"这种跨词噪音
    assert not any(set(x) & {"的"} for x in g)


def test_overlap():
    assert overlap(set(), {"a"}) == 1.0
    assert overlap({"a", "b"}, {"a"}) == 0.5


def test_norm_url():
    a = norm_url("https://www.example.com/news/1/?utm_source=x&id=9#top")
    b = norm_url("http://m.example.com/news/1?id=9")
    assert a == b, (a, b)


def test_extract_date():
    assert extract_date("3小时前更新")[1] is not None
    assert extract_date("昨天 10:42")[1] == 1.0
    assert extract_date("2026-11-26 报道")[0] == "2026-11-26"
    assert extract_date("没有任何时间")[1] is None


def test_query_analyze():
    p = analyze("2026年最新的网络热梗是什么")
    assert p.time_sensitive and p.is_meme and p.wants_definition
    # 关键词串里不能残留语气词/疑问尾巴
    for bad in ("是什么", "的", "？？"):
        assert bad not in p.keywords or bad == "的", p.keywords

    p2 = analyze("APEC 期间特朗普赞美的带帽子美食")
    assert "特朗普" in p2.keywords and "带帽子美食" in p2.keywords
    assert "赞美" not in p2.keywords

    p3 = analyze("御坂美琴为什么叫炮姐")
    assert "御坂美琴" in p3.keywords


def test_entity_terms():
    assert entity_terms("御坂美琴为什么叫炮姐")[0] == "御坂美琴"
    # 纯数字/年份不能当实体，否则百科会返回一堆日期词条
    assert "2026" not in entity_terms("2026年最新的网络热梗是什么")
    assert "GTA6" in entity_terms("GTA6 什么时候发售")


def test_rank_fusion_dedup():
    runs = [
        ("toutiao", 1.25, [
            {"title": "特朗普帽子菜是冷盘", "url": "https://a.com/1", "snippet": "帽子菜 冷盘", "days": 1},
            {"title": "特朗普又发照片", "url": "https://a.com/2", "snippet": "照片", "days": 2},
        ]),
        ("360", 0.9, [
            {"title": "特朗普帽子菜是冷盘（转载）", "url": "https://b.com/9", "snippet": "帽子菜 冷盘 转载", "days": 1},
            {"title": "无关的体育新闻", "url": "https://c.com/3", "snippet": "足球", "days": 1},
        ]),
    ]
    cands = rank.fuse(runs)
    out = rank.rank(cands, grams("特朗普 帽子菜"), time_sensitive=False)
    titles = [x["title"] for x in out]
    assert len(titles) == 3, titles               # 同一事件被合并
    assert titles[0].startswith("特朗普帽子菜")    # 多源共振的排第一
    assert out[0]["relevance"] > out[-1]["relevance"]


def test_rank_time_weight():
    """时间敏感时，近期内容的分数必须高于同相关度的旧内容。"""
    runs = [("toutiao", 1.0, [
        {"title": "2026年最新热梗盘点", "url": "https://x.com/new", "snippet": "热梗", "days": 1},
        {"title": "2026年最新热梗盘点（旧）", "url": "https://x.com/old", "snippet": "热梗", "days": 300},
    ])]
    out = rank.rank(rank.fuse(runs), grams("2026 最新 热梗"), time_sensitive=True)
    assert out[0]["url"] == "https://x.com/new", [x["url"] for x in out]


def test_key_sentences():
    text = ("素颜巴黎是 2026 年走红的网络热梗，最早出自一条街头采访视频。"
            "视频里主持人问路人怎么看待滤镜，路人回答了一句“素颜巴黎”。"
            "随后这句话在短视频平台被大量二次创作。"
            "另外本文还介绍了排版规范和版权声明。")
    pts = key_sentences(text, "素颜巴黎 什么梗", k=2)
    assert pts and "素颜巴黎" in pts[0], pts


def main():
    funcs = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for name, fn in funcs:
        try:
            fn()
            print("  PASS  %s" % name)
        except AssertionError as e:
            failed += 1
            print("  FAIL  %s -> %s" % (name, e))
    print("\n%d/%d 通过" % (len(funcs) - failed, len(funcs)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
