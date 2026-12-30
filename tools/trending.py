# -*- coding: utf-8 -*-
"""tools/registry.py 之外的独立入口：热榜工具。

放在单独文件是为了让"搜索"和"趋势"在注册表里是两个并列的原子能力，
模型可以自己决定先看榜单再搜细节，而不是把两件事揉进一个工具里。
"""
from .web_search import trending as _trending


def trending(topic="", limit=20):
    try:
        n = max(5, min(int(limit or 20), 50))
    except (TypeError, ValueError):
        n = 20
    return _trending(topic=topic, limit=n)


SCHEMA = None  # 由 web_search.TREND_SCHEMA 提供，注册表里统一取
