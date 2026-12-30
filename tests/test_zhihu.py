# -*- coding: utf-8 -*-
"""知乎公开成员接口层单测（离线）：触发判断、姓名清洗、token 解析与载荷格式。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.search import zhihu


def test_wants_profile():
    assert zhihu.wants_profile("截止到 2026年12月9日，知乎大v赵泠共计回答多少个问题？")
    assert zhihu.wants_profile("赵泠 知乎 回答数")
    assert not zhihu.wants_profile("今天北京天气怎么样")
    assert not zhihu.wants_profile("知乎的推荐算法是怎么做的")


def test_name_candidates():
    names = zhihu.name_candidates("截止到 2026年12月9日，知乎大v赵泠共计回答多少个问题？")
    assert names == ["赵泠"], names
    names = zhihu.name_candidates("赵泠 知乎 粉丝数")
    assert names == ["赵泠"], names


def test_tokens_from_html():
    html = ('<a href="https://www.zhihu.com/people/MarryMea">x</a> '
            '<a href="https://www.zhihu.com/people/MarryMea">dup</a> '
            '<a href="https://www.zhihu.com/people/people/about">bad</a>')
    assert zhihu.tokens_from_html(html) == ["MarryMea"]


def test_profile_payload():
    p = zhihu.profile_payload({"name": "赵泠", "url_token": "MarryMea", "answer_count": 21542,
                               "follower_count": 905307, "headline": "要为真理而斗争"}, source_url="")
    assert p["name"] == "赵泠" and p["answer_count"] == 21542
    assert p["url"] == "https://www.zhihu.com/people/MarryMea"
    assert "历史快照" in p["note"] and p["as_of"]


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
