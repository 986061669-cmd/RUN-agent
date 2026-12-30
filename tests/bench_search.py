# -*- coding: utf-8 -*-
"""检索层评测：只看"搜索给不给得出证据"，不跑大模型。

指标（也是毕设报告里要写的）：
  cover      最终 5~6 条结果覆盖了几个不同源（越多说明交叉验证越强）
  best_rel   最高相关度
  fresh      结果里最近 30 天内容的条数
  deep       精读成功的篇数（有正文原句）
  ms         单次搜索耗时

运行：python tests/bench_search.py            # 全量
      python tests/bench_search.py 3          # 只跑前 3 题
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.web_search import web_search, trending

CASES = [
    # 时效 / 网络梗（最容易答错的一类）
    "2026年最新的网络热梗是什么",
    "最近很火的「素颜巴黎」是什么梗",
    "2026年12月 微博热搜",
    "最近有什么流行的网络用语",
    # 时事（需要等到最新一届，而不是上一届）
    "APEC 特朗普 帽子 美食",
    "特朗普 深圳 APEC 发了什么照片",
    # 人物 / 定义
    "御坂美琴为什么叫炮姐",
    "GTA6 什么时候发售",
    "什么是 RAG 检索增强生成",
    "DeepSeek V4 是什么",
    # 数据 / 具体事实
    "2026年 中国 GDP 增速 目标",
    "iPhone 18 发布时间",
    "2026 春节 放假安排",
    # 多跳 / 强依赖召回
    "某博主 老公 抖音号",           # 故意模糊，测"搜不到时的降级"
    "《咬文嚼字》2026年度十大流行语",
    # 英文 / 技术
    "OpenAI latest model release",
    "python asyncio best practices",
    # 应该搜不到 → 验证不会硬编
    "zzzqqq 不存在的词 12345",
]


def one(q, depth="auto", max_results=6):
    t0 = time.time()
    raw = web_search(q, max_results=max_results, depth=depth)
    cost = time.time() - t0
    d = json.loads(raw)
    res = d.get("results") or []
    return {
        "q": q,
        "ok": d.get("ok", False),
        "n": len(res),
        "cover": len({r["source"] for r in res}),
        "best_rel": max([r.get("relevance", 0) for r in res] or [0]),
        "fresh": sum(1 for r in res if r.get("date")),
        "deep": sum(1 for r in res if r.get("key_points")),
        "warn": bool(d.get("warning")),
        "hot": len(d.get("hot_board") or []),
        "bg": bool(d.get("background")),
        "ms": round(cost, 1),
    }


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else len(CASES)
    print("检索评测：%d 题（每条内部并发 6 源 + 精读）\n" % limit)
    print("%-30s %2s %2s %5s %5s %5s %5s %6s %s" %
          ("问题", "n", "源", "相关性", "日期", "精读", "告警", "耗时", "结论"))
    rows = []
    for q in CASES[:limit]:
        r = one(q)
        rows.append(r)
        flag = "OK" if r["n"] >= 4 and r["best_rel"] >= 0.3 else ("弱" if r["n"] else "空")
        print("%-30s %2d %2d %5.2f %5d %5d %5s %5.1fs %s" %
              (q[:30], r["n"], r["cover"], r["best_rel"], r["fresh"],
               r["deep"], "是" if r["warn"] else "-", r["ms"], flag))

    ok = [r for r in rows if r["n"] >= 4 and r["best_rel"] >= 0.3]
    avg_ms = sum(r["ms"] for r in rows) / max(len(rows), 1)
    print("\n汇总：")
    print("  有效召回率  %.0f%% (%d/%d)" % (100.0 * len(ok) / len(rows), len(ok), len(rows)))
    print("  平均源覆盖  %.1f 个/题" % (sum(r["cover"] for r in rows) / len(rows)))
    print("  平均耗时    %.1fs" % avg_ms)
    print("  带原句精读  %.1f 条/题" % (sum(r["deep"] for r in rows) / len(rows)))

    t = json.loads(trending())
    print("  热榜可用    %s（%d 条）" % (t.get("ok"), t.get("count", 0)))


if __name__ == "__main__":
    main()
