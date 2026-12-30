# -*- coding: utf-8 -*-
"""web_fetch 的反爬兜底：被站点挡住时要给出可操作的信号，而不是一句"抓取失败"。

对应实测：知乎主页直连 403（需登录），只换 UA 也拿不到；
这种情况下模型应当换检索式 / 换来源，而不是在同一个 URL 上重试。
"""
import json

import pytest

from tools import web_fetch as wf
from tools.web_fetch import Blocked, _mirror_variants, web_fetch


class _Resp:
    def __init__(self, status=403, text="", url="https://example.com"):
        self.status_code = status
        self.text = text
        self.url = url
        self.encoding = "utf-8"
        self.apparent_encoding = "utf-8"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP %s" % self.status_code)


@pytest.fixture
def all_blocked(monkeypatch):
    def fake_get(*a, **kw):
        return _Resp(403, "受限制")

    monkeypatch.setattr(wf.requests, "get", fake_get)
    monkeypatch.setattr(wf, "fetch_page", lambda *a, **kw: None)
    # 这两条测的是 HTTP 抓取路径；知乎主页现在会先走公开成员接口，这里关掉保持离线
    monkeypatch.setattr(wf, "_zhihu_profile", lambda *a, **kw: None)


def test_blocked_returns_actionable_json(all_blocked):
    out = json.loads(web_fetch("https://www.zhihu.com/people/someone"))
    assert out["ok"] is False
    assert out["blocked"] is True
    assert out["status"] == 403
    # 提示里必须包含"换路"的动作，模型才知道下一步做什么
    assert "量词" in out["hint"] or "web_search" in out["hint"]
    assert "日期" in out["hint"]


def test_mirror_variants_cover_mobile_and_bare_host():
    got = _mirror_variants("https://www.zhihu.com/people/x")
    assert "https://m.zhihu.com/people/x" in got
    assert "https://zhihu.com/people/x" in got
    # 没有 www 的站点补 m. 前缀
    assert "https://m.example.com/a" in _mirror_variants("https://example.com/a")


def test_get_any_tries_every_route_then_raises(monkeypatch):
    seen = []

    def fake_get(url, **kw):
        seen.append(url)
        return _Resp(403)

    monkeypatch.setattr(wf.requests, "get", fake_get)
    with pytest.raises(Blocked):
        wf._get_any("https://www.zhihu.com/people/x")
    # 三个入口 × 两个 UA 都试过，才判定被挡
    assert len(seen) >= 4


def test_first_success_wins(monkeypatch):
    def fake_get(url, **kw):
        if "m.zhihu.com" in url:
            return _Resp(200, "<html><body><p>ok</p></body></html>")
        return _Resp(403)

    monkeypatch.setattr(wf.requests, "get", fake_get)
    r = wf._get_any("https://www.zhihu.com/people/x")
    assert r.status_code == 200 and "ok" in r.text


def test_login_wall_200_is_treated_as_blocked(monkeypatch):
    """知乎这类站点返回 200 + 一句"其他方式登录"，比 403 更容易骗过模型。"""
    wall = "打开知乎App 在「我的页」左上角打开扫一扫 其他方式登录：微信 下载知乎App"
    monkeypatch.setattr(wf, "fetch_page", lambda *a, **kw: {"text": wall, "title": "知乎"})
    monkeypatch.setattr(wf, "_zhihu_profile", lambda *a, **kw: None)
    monkeypatch.setattr(wf, "_render_page", lambda *a, **kw: None)
    out = json.loads(web_fetch("https://www.zhihu.com/people/x"))
    assert out["ok"] is False and out["blocked"] is True
    assert "登录" in out["error"]


def test_normal_short_page_not_misjudged(monkeypatch):
    body = "封面新闻记者报道：某博主提出的说法在社交平台走红，相关话题登上热搜，网友讨论热烈。"
    monkeypatch.setattr(wf, "fetch_page", lambda *a, **kw: {"text": body, "title": "新闻"})
    out = json.loads(web_fetch("https://example.com/news/1"))
    assert out["ok"] is True and body[:6] in out["content"]


def test_prompt_has_generic_rules_not_question_examples():
    from core.agent import system_prompt

    p = system_prompt()
    # 通用能力：多子项溯源看时间、学历要落到学位层次、登录墙要多路获取
    assert "最早把这几种合起来讲" in p
    assert "本科（学士）" in p
    assert "登录墙" in p
    # 不能把具体题目/人名/答案写进提示词
    for word in ("APEC", "大水理论", "薄肌", "赵泠", "邵艾伦", "孙浩然", "21477"):
        assert word not in p, word
