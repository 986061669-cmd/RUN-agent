# -*- coding: utf-8 -*-
"""带过期的缓存 + 引擎健康度（简易熔断）。

两个作用：
1. 同一个问题在同一轮里被反复改写重搜时，不用重复打外部接口；
2. 某个源临时抽风（返回 0 条、超时、被风控）时，本轮后面就跳过它，
   不让一个坏源拖慢每次搜索——这是"搜得全"和"搜得快"能同时成立的前提。
"""
import threading
import time
from collections import OrderedDict

LOCK = threading.Lock()

TTL_SEARCH = 600      # 检索结果 10 分钟
TTL_PAGE = 900        # 网页正文 15 分钟
TTL_BAIKE = 3600      # 百科词条 1 小时


class TTLCache:
    def __init__(self, maxsize=128):
        self.maxsize = maxsize
        self._data = OrderedDict()

    def get(self, key):
        with LOCK:
            item = self._data.get(key)
            if not item:
                return None
            value, expire = item
            if expire < time.time():
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return value

    def set(self, key, value, ttl):
        with LOCK:
            self._data[key] = (value, time.time() + ttl)
            if len(self._data) > self.maxsize:
                self._data.popitem(last=False)


class Health:
    """记录每个源的连续失败次数；连续失败达到阈值就暂时跳过，冷却后再放它回来。

    必须有冷却：外部搜索源偶发空结果（限流、抖动）很常见，
    永久熔断会让一次抖动把某个源在整个会话里关掉。
    """

    def __init__(self, threshold=3, cooldown=45):
        self.threshold = threshold
        self.cooldown = cooldown
        self._fails = {}
        self._last_fail = {}
        self._ok = {}

    def good(self, name):
        if self._fails.get(name, 0) < self.threshold:
            return True
        return (time.time() - self._last_fail.get(name, 0)) > self.cooldown

    def record(self, name, count):
        with LOCK:
            if count > 0:
                self._fails[name] = 0
                self._ok[name] = self._ok.get(name, 0) + count
            else:
                self._fails[name] = self._fails.get(name, 0) + 1
                self._last_fail[name] = time.time()

    def report(self):
        return {k: {"ok": self._ok.get(k, 0), "fail": v} for k, v in
                list(self._fails.items())}


SEARCH_CACHE = TTLCache()
PAGE_CACHE = TTLCache(64)
HEALTH = Health()
