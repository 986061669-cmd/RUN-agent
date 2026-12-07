# -*- coding: utf-8 -*-
"""题库压力测试：逐题跑 agent，输出耗时、工具链路与答案。"""
import sys
import time

sys.path.insert(0, ".")

from core.agent import AgentStats, run_agent  # noqa: E402

QUESTIONS = [
    "APEC 期间，川普赞美的带帽子的美食是啥",
    "御坂美琴为什么叫做炮姐",
    "抖音当中陶阿狗君的老公账号是多少，给我链接",
    "高市早苗是不是在 APEC 期间和各国领导谈笑风生",
    "瓦龙三人组的学历和任职信息",
    "大学生常说的大结果这个说法的溯源",
    "喝大水练薄肌睡大觉的原版视频",
    "名人变饮料的梗，科比为什么配冰红茶，孙宇晨又是什么",
    "GTA6 的迈阿密宣发和游戏场景图在哪看",
    "奶娃闪身步的 GIF 表情包链接发我",
    "workbuddy 1000 积分等于多少 token",
]


def ask(q):
    stats = AgentStats()
    t0 = time.time()
    out = ""
    for chunk in run_agent(q, [], verbose=False, stats=stats, stream=False):
        out += chunk
    return out.strip(), time.time() - t0, stats


def main():
    only = sys.argv[1:] and [int(x) for x in sys.argv[1:]] or list(range(len(QUESTIONS)))
    for idx in only:
        q = QUESTIONS[idx]
        print("=" * 70)
        print(f"[{idx + 1}] {q}")
        try:
            ans, cost, st = ask(q)
            print(f"工具: {st.tools_used} | 步数 {st.steps} | 耗时 {cost:.1f}s")
            print("-" * 70)
            print(ans[:900])
        except Exception as e:
            print(f"!! 异常 {type(e).__name__}: {e}")
        print()


if __name__ == "__main__":
    main()
