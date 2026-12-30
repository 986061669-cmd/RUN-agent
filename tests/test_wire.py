# -*- coding: utf-8 -*-
"""通讯社原文层（wire）与正文表格抽取的离线测试。

对应实测：问"某公司中期业绩里某个科目金额是多少"，
- 新闻摘要里没有明细科目，通讯社电头稿的表格里才有；
- 旧正文抽取把短单元格（"5,733" / "Listing expenses"）全当噪声过滤，表也整个丢了。
这两条都必须在离线测试里锁住，避免以后改抽取/排序又把它们弄回去。
"""
import json

import pytest

from tools.search import wire
from tools.search.content import _extract, _table_rows, fetch_page, key_sentences
from tools.search.textutil import make_soup


# ---------------- 触发条件 ----------------

def test_wants_wire_only_for_company_financial_queries():
    assert wire.wants_wire("minimax 2026 年中期业绩当中，上市开支是多少美元？")
    assert wire.wants_wire("MiniMax 2026 中期业绩 上市开支")
    assert wire.wants_wire("What were MiniMax's listing expenses in H1 2026?")
    # 人物 / 索引图 / 计数题不该触发（不增加它们的耗时，也不混入无关原文）
    assert not wire.wants_wire("截止到 2026年12月9日，知乎大v赵泠共计回答多少个问题？")
    assert not wire.wants_wire("先数出图片中的骰子总数，用这个数作为 RFC 编号。")
    assert not wire.wants_wire("请根据索引图找到联合国教科文组织世界遗产中心的项目页面。")
    assert not wire.wants_wire("喝大水 练薄肌 睡大觉 最早提出者学历")
    # 有英文词但不是财报语境
    assert not wire.wants_wire("iPhone 17 值得买吗")


def test_latin_tokens_skip_years_and_generic_words():
    assert wire.latin_tokens("minimax 2026 年中期业绩 上市开支") == ["minimax"]
    assert wire.latin_tokens("TSMC 2026 Q3 gross margin") == ["TSMC"]
    assert wire.latin_tokens("什么是 the best AI app") == []


def test_phrase_from_query():
    assert wire._phrase("MiniMax 2026 中期业绩") == "interim results"
    assert wire._phrase("MiniMax annual results 2025") == "annual results"
    assert wire._phrase("MiniMax 第三季度 业绩") == "quarterly results"
    assert wire._phrase("MiniMax 上市开支") == "financial results"


# ---------------- 通讯社结果解析 ----------------

_LIST_HTML = """
<div class="row">
  <a href="/news-releases/minimax-announces-first-half-2026-financial-results-302860489.html">
    MiniMax Announces First Half 2026 Financial Results</a>
  <div class="card">Aug 26, 2026, 06:51 ET MiniMax Announces First Half 2026 Financial Results
     HONG KONG, Aug. 26, 2026 /PRNewswire/ -- MiniMax Group Inc. today announced its unaudited results.</div>
</div>
<div class="row">
  <a href="/news-releases/minimax-to-report-2026-interim-financial-results-on-august-26-2026-302851740.html">
    MiniMax to Report 2026 Interim Financial Results on August 26, 2026</a>
  <div class="card">Aug 14, 2026, 05:30 ET MiniMax to Report 2026 Interim Financial Results</div>
</div>
<div class="row">
  <a href="/news-releases/other-company-wins-award-302000001.html">Other Company Wins Award</a>
  <div class="card">Aug 01, 2026, 09:00 ET Other Company Wins Award</div>
</div>
"""


def test_parse_list_and_relevant_filter():
    items = wire._parse_list(_LIST_HTML, limit=8)
    assert len(items) == 3
    first = items[0]
    assert first["source"] == "prwire" and first["primary"] is True
    assert first["date"] == "2026-08-26"
    assert first["url"].startswith("https://www.prnewswire.com/news-releases/minimax-announces-")
    assert first["snippet"].startswith("HONG KONG") or "PRNewswire" in first["snippet"]
    # 只要这家公司自己的业绩稿：预告（to report）和其他公司都排除
    picked = wire._relevant(items, "minimax")
    assert [p["title"] for p in picked] == ["MiniMax Announces First Half 2026 Financial Results"]


class _Resp:
    def __init__(self, status=200, text=""):
        self.status_code = status
        self.text = text


def test_lookup_queries_wire_and_filters(monkeypatch):
    seen = []

    def fake_get(url, params=None, headers=None, timeout=None):
        seen.append((url, (params or {}).get("keyword")))
        return _Resp(200, _LIST_HTML)

    monkeypatch.setattr(wire.requests, "get", fake_get)
    got = wire.lookup("minimax 2026 年中期业绩 上市开支", limit=2)
    assert len(got) == 1
    assert "Financial Results" in got[0]["title"]
    assert seen and seen[0][0].startswith("https://www.prnewswire.com/search/")
    assert seen[0][1] == "minimax interim results"


def test_lookup_empty_on_network_error(monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("timeout")

    monkeypatch.setattr(wire.requests, "get", boom)
    assert wire.lookup("MiniMax 2026 中期业绩") == []


# ---------------- 中英科目对照高亮 ----------------

_ROWS = [
    "Notes:",
    "Adjusted for:",
    "Share-based payment expenses | 28,208 | 6,634",
    "Listing expenses | 5,733 | 2,943",
    "Administrative expenses | (30,230) | (14,843)",
]


def test_highlight_maps_chinese_item_to_english_table_row():
    hits = wire.highlight("MiniMax 2026 年中期业绩当中，上市开支是多少美元？", _ROWS)
    assert hits and hits[0] == "Listing expenses | 5,733 | 2,943", hits
    assert wire.highlight("MiniMax 研发开支", _ROWS) == []
    assert wire.highlight("MiniMax 行政开支", _ROWS) == ["Administrative expenses | (30,230) | (14,843)"]


# ---------------- 正文表格抽取 ----------------

_PAGE_HTML = """
<html><head><title>MiniMax Announces First Half 2026 Financial Results</title></head>
<body>
<article>
  <p>HONG KONG, Aug. 26, 2026 /PRNewswire/ -- MiniMax Group Inc. today announced its unaudited
     financial results for the six months ended June 30, 2026. The Company is a leading global
     artificial intelligence company listed on the Main Board of The Stock Exchange of Hong Kong.</p>
  <p>Revenue increased significantly and gross margin improved during the reporting period,
     while the Group continued to invest in research and development and compute capacity.</p>
  <table>
    <tr><td><p>Reconciliation of Non-IFRS Measures</p></td></tr>
    <tr><td><p>Loss for the period</p></td><td><p>(357,997)</p></td><td><p>(402,188)</p></td></tr>
    <tr><td><p>Adjusted for:</p></td></tr>
    <tr><td><p>Share-based payment expenses</p></td><td><p>28,208</p></td><td><p>6,634</p></td></tr>
    <tr><td><p>Listing expenses</p></td><td><p>5,733</p></td><td><p>2,943</p></td></tr>
    <tr><td><p>Adjusted net loss</p></td><td><p>(293,031)</p></td><td><p>(138,735)</p></td></tr>
  </table>
</article>
</body></html>
"""


def test_short_table_cells_survive_extraction():
    title, text, tables = _extract(_PAGE_HTML)
    assert "Financial Results" in title
    # 旧逻辑按"长度 < 24"把表格格子全丢了；现在必须作为表格行保留
    assert "Listing expenses | 5,733 | 2,943" in tables, tables
    assert "Share-based payment expenses | 28,208 | 6,634" in tables


def test_non_numeric_layout_tables_are_ignored():
    html = "<html><body><table><tr><td>首页</td><td>关于我们</td></tr>\
            <tr><td>联系我们</td><td>加入我们</td></tr></table></body></html>"
    soup = make_soup(html)
    assert _table_rows(soup) == []


def test_fetch_page_appends_table_block_and_returns_tables(monkeypatch):
    from tools.search import content as C

    class R:
        status_code = 200
        encoding = "utf-8"
        apparent_encoding = "utf-8"

        def __init__(self, text):
            self.text = text

    monkeypatch.setattr(C.requests, "get", lambda *a, **kw: R(_PAGE_HTML))
    C.PAGE_CACHE.clear() if hasattr(C.PAGE_CACHE, "clear") else None
    page = fetch_page("https://www.prnewswire.com/news-releases/example.html")
    assert page and page["tables"]
    assert "【表格】" in page["text"]
    assert "Listing expenses | 5,733 | 2,943" in page["text"]
    # 表格行可以直接作为关键句命中（中文问句里没有英文词也能被 key_points 兜住的情形）
    pts = key_sentences(page["text"], "Listing expenses", k=3)
    assert any("5,733" in p for p in pts), pts
