# -*- coding: utf-8 -*-
"""v2 能力层离线测试：列表区间计数、find 定位、微博 URL 识别、图片 URL 识别。"""
import json

import pytest

from tools import web_fetch as wf
from tools.search import listcount, weibo
from tools.web_fetch import web_fetch


def test_weibo_url_recognition():
    assert weibo.profile_uid("https://weibo.com/u/7398784815") == "7398784815"
    assert weibo.profile_uid("https://weibo.com/p/1005057398784815/home") == "7398784815"
    assert weibo.profile_uid("https://m.weibo.cn/u/5999816956") == "5999816956"
    assert weibo.profile_uid("https://www.weibo.com/5999816956") == "5999816956"
    # 单条微博不是主页
    assert weibo.profile_uid("https://weibo.com/5999816956/5351769964282267") is None
    assert weibo.status_mid("https://weibo.com/5999816956/5351769964282267") == "5351769964282267"
    assert weibo.status_mid("https://m.weibo.cn/status/5351769964282267") == "5351769964282267"
    assert weibo.status_mid("https://weibo.com/u/7398784815") is None
    assert "containerid=100103type%3D1" in weibo.search_url("9月互动榜")


def test_upgrade_img_to_large():
    u = "https://wx1.sinaimg.cn/orj360/006y2Ctegy1ihuzebypk7j30yi1jkkjl.jpg"
    assert weibo.upgrade_img(u).startswith("https://wx1.sinaimg.cn/large/")
    assert weibo.upgrade_img("https://example.com/a.jpg") == "https://example.com/a.jpg"


def test_listcount_parse_items_and_count(monkeypatch):
    pages = {
        1: "<ul class='news_ul'>" + "".join(
            "<li><a href='/x/%d.htm'>标题%d</a><span>2024-10-%02d</span></li>" % (i, i, 28 - i)
            for i in range(1, 5)) + "</ul>",
        2: "<ul class='news_ul'><li><a>标题5</a><span>2024-09-30</span></li>"
           "<li><a>标题6</a><span>2024-08-01</span></li>"
           "<li><a>标题7</a><span>2024-07-31</span></li></ul>",
        3: "<ul class='news_ul'><li><a>标题8</a><span>2024-06-01</span></li></ul>",
    }

    def fake_get(url, timeout=8):
        import re
        m = re.search(r"list(\d*)\.htm", url)
        n = int(m.group(1) or 1) if m else 1
        return pages.get(n, "")

    monkeypatch.setattr(listcount, "_get", fake_get)
    monkeypatch.setattr(listcount, "_total_pages", lambda html: 3)
    r = listcount.count_list("https://example.edu.cn/news/list.htm", "2024-08-01", "2024-09-30")
    assert r["ok"] and r["type"] == "list_count"
    # 第 1 页的 4 条（10 月）不算；第 2 页 09-30 与 08-01 两条计入（含首尾）；07-31 不算
    assert r["count"] == 2
    assert {it["date"] for it in r["items"]} == {"2024-09-30", "2024-08-01"}
    # 翻到命中早于区间起点（07-31）就停，不会把第 3 页也当需要扫描的遗留问题
    assert r["pages"][0] == 1 and r["pages"][1] >= 2


def test_listcount_href_date_fallback():
    html = ("<ul><li><a href='/cs/2024/0909/c1/page.htm'>通知A</a></li>"
            "<li><a href='/cs/2024/0821/c1/page.htm'>通知B</a></li></ul>")
    its = listcount.parse_items(html)
    assert [i["date"] for i in its] == ["2024-09-09", "2024-08-21"]


def test_find_matches_and_fetch_find_payload(monkeypatch):
    text = ("The narrow filter favors precision (0.15% of tokens), while the broad filter "
            "favors recall (3% of tokens) at the cost of benign documents." + " 填充" * 2000)
    monkeypatch.setattr(wf, "fetch_page",
                        lambda *a, **kw: {"text": text, "title": "t", "tables": [], "images": []})
    out = json.loads(web_fetch("https://example.com/blog", find="broad filter"))
    assert out["ok"] and out["matches"]
    assert "3% of tokens" in out["matches"][0]
    assert len(out["content"]) < len(text)


def test_image_url_routes_to_ocr_payload(monkeypatch):
    called = {}

    def fake_ocr_payload(url, timeout=25):
        called["url"] = url
        return json.dumps({"ok": True, "type": "image_ocr", "url": url, "content": "No.1 测试"})

    monkeypatch.setattr(wf, "_ocr_image_payload", fake_ocr_payload)
    out = json.loads(web_fetch("https://wx1.sinaimg.cn/large/abc.jpg"))
    assert out["type"] == "image_ocr"
    assert called["url"].endswith("abc.jpg")


def test_weibo_media_profile_payload(monkeypatch):
    monkeypatch.setattr(weibo, "media_posts",
                        lambda uid, **kw: ([{"date": "2026-12-01 17:30", "text": "11月互动榜单来咯",
                                            "link": "http://www.sina.cn/news/detail/1.html"}], ""))
    out = json.loads(web_fetch("https://weibo.com/u/7398784815"))
    assert out["ok"] and out["type"] == "weibo_media"
    assert out["posts"][0]["text"].startswith("11月互动榜单")


def test_douyin_profile_parse():
    from tools.search import douyin
    html = ('<script>{"nickname":"测试用户","uniqueId":"abc123","signature":"简介\\n第二行",'
            '"followerCount":100,"mplatformFollowersCount":120,"totalFavorited":999,'
            '"ipLocation":"IP属地：湖南","age":-1,"province":"","city":"","awemeCount":5}</script>')
    p = douyin.parse_profile(html.replace('"', '\\"'))
    assert p and p["nickname"] == "测试用户" and p["uniqueId"] == "abc123"
    assert p["age"] == -1
    pay = douyin.profile_payload("https://www.douyin.com/user/x", html.replace('"', '\\"'))
    assert "主页未标注" in pay["content"]
    assert "IP属地：湖南" in pay["content"] and "IP属地：IP属地" not in pay["content"]


# ---------------- v2.1：YouTube 频道（Viewstats）/ Dove's Guide / 引号短语检索 ----------------

def test_viewstats_parse_channel_url():
    from tools.search import viewstats
    assert viewstats.parse_channel_url("https://www.youtube.com/@NGCTaiwan/videos") == "@NGCTaiwan"
    assert viewstats.parse_channel_url("https://www.youtube.com/channel/UCzuH3UncFcXOKrz4XOYARTw/videos") \
        == "UCzuH3UncFcXOKrz4XOYARTw"
    assert viewstats.parse_channel_url("https://www.viewstats.com/@ourislandTAIWAN/videos") \
        == "@ourislandTAIWAN"
    assert viewstats.parse_channel_url("https://www.youtube.com/watch?v=-uDgGn6jAM0") is None
    assert viewstats.parse_channel_url("https://example.com/@abc/videos") is None


def test_viewstats_channel_videos_decrypt(monkeypatch):
    pytest.importorskip("cryptography")
    from tools.search import viewstats

    body = {"data": [{
        "id": "-uDgGn6jAM0", "channelId": "UCzuH3UncFcXOKrz4XOYARTw",
        "channelName": "國家地理 National Geographic TW",
        "title": "《台灣菁英戰士:陸戰蛙人》第五集 浴火重生",
        "viewCount": 9282859, "likeCount": 64983, "commentCount": 8349,
        "uploadDate": "2018-07-31T16:00:00Z", "duration": 2702,
    }]}
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    ct = AESGCM(viewstats._decode_const(viewstats._KEY_B64)).encrypt(
        viewstats._decode_const(viewstats._IV_B64), json.dumps(body).encode("utf-8"), None)

    class R:
        status_code = 200
        headers = {"Content-Type": "application/octet-stream"}
        content = ct

        def json(self):
            raise ValueError("should decrypt")

    seen = {}

    def fake_get(url, params=None, headers=None, timeout=15):
        seen.update({"url": url, "params": params, "auth": (headers or {}).get("Authorization")})
        return R()

    monkeypatch.setattr(viewstats.requests, "get", fake_get)
    got = viewstats.channel_videos("@NGCTaiwan", limit=5)
    assert got["channel_name"].startswith("國家地理")
    assert got["videos"][0]["rank"] == 1 and got["videos"][0]["view_count"] == 9282859
    assert got["videos"][0]["upload_date"] == "2018-07-31"
    assert got["videos"][0]["duration"] == "45:02"
    assert got["videos"][0]["url"].endswith("v=-uDgGn6jAM0")
    assert seen["params"]["orderBy"] == "mostPopular"
    assert "channels/@NGCTaiwan/videos" in seen["url"]
    assert seen["auth"].startswith("Bearer ")


def test_youtube_channel_route_uses_viewstats(monkeypatch):
    from tools.search import viewstats

    monkeypatch.setattr(viewstats, "channel_videos", lambda ch, **kw: {
        "channel_id": "UCiNrmbGfxRnzVVqg4a9banQ", "channel_name": "公共電視-我們的島",
        "videos": [{"rank": 1, "id": "G8n3oKY0Mhk", "title": "【海洋研究】東沙二十part1",
                    "view_count": 1593282, "like_count": 1, "comment_count": 1,
                    "upload_date": "2017-12-04", "duration": "24:00",
                    "url": "https://www.youtube.com/watch?v=G8n3oKY0Mhk"}],
    })
    out = json.loads(web_fetch("https://www.youtube.com/@ourislandTAIWAN/videos"))
    assert out["ok"] and out["type"] == "youtube_channel_videos"
    assert out["top_video"]["title"].startswith("【海洋研究】")
    assert "1,593,282" in out["content"]


def test_dove_parse_updates_and_frames():
    from tools.search import dove
    ups_html = (
        '<table><tr><td class="nowrap">25 Sep 2023</td><td>Overhaul added</td>'
        '<td>Andrew Nicholson</td></tr>'
        '<tr><td class="nowrap">5 Sep 2009</td><td>1-3: turning, frame id added</td>'
        '<td>Rod Bickerton <span class="label">via</span> 00008070</td></tr></table>')
    ups = dove.parse_updates(ups_html)
    assert [u["date"] for u in ups] == ["2023-09-25", "2009-09-05"]
    assert ups[1]["date_raw"] == "5 Sep 2009"
    assert ups[1]["source"] == "Rod Bickerton via 00008070"
    assert "frame id added" in ups[1]["change"]

    frames_html = (
        '<table><thead><tr><td class="highlight-slot"></td><th>Frame</th><th>Bells</th>'
        '<th>Year</th><th>Material</th><th>Maker</th><th>Truss</th><th>Layout</th></tr></thead>'
        '<tr valign="top" class="frame" id="frame-7840"><td class="highlight-slot"></td><td>2</td>'
        '<td class="bells-ref">2</td><td>2023</td><td>Steel</td>'
        '<td><a href="/contractor/11">Nicholson Engineering Ltd</a></td>'
        '<td><span class="truss-help">8.1.B.a</span></td>'
        '<td><span data-code="1" class="layout-help">1</span></td>'
        '<td class="highlight-slot"></td></tr>'
        '<tr valign="top" class="frame" id="frame-7841"><td class="highlight-slot"></td><td>1</td>'
        '<td class="bells-ref">1,&thinsp;3</td><td>2023</td><td>Steel</td>'
        '<td><a href="/contractor/11">Nicholson Engineering Ltd</a></td>'
        '<td><span class="truss-help">8.1.B.a</span></td>'
        '<td><span data-code="2.X1" class="layout-help">2.X1</span></td>'
        '<td class="highlight-slot"></td></tr></table>')
    fr = dove.parse_frames(frames_html)
    assert len(fr) == 2
    assert fr[1]["frame"] == "1" and fr[1]["bells"] == "1, 3"
    assert fr[1]["truss"] == "8.1.B.a" and fr[1]["layout"] == "2.X1"
    assert fr[0]["layout"] == "1"


def test_dove_tower_route_attaches_full_log(monkeypatch):
    from tools.search import dove
    tower_html = (
        '<html><head><title>Tower details</title></head><body><main>'
        '<div class="panel">Rings 3 (full-circle ring) Frames 2</div>'
        '<div class="panel pad wide" id="frames"><div class="header">Details of frames </div>'
        '<table class="stripe"><thead class="header2"><tr><td class="highlight-slot"></td>'
        '<th>Frame</th><th>Bells</th><th>Year</th><th>Material</th><th>Maker</th><th>Truss</th>'
        '<th>Layout</th><td class="highlight-slot"></td></tr></thead>'
        '<tr valign="top" class="frame" id="frame-7841"><td class="highlight-slot"></td><td>1</td>'
        '<td class="bells-ref">1,&thinsp;3</td><td>2023</td><td>Steel</td>'
        '<td><a href="/contractor/11">Nicholson Engineering Ltd</a></td>'
        '<td><span class="truss-help">8.1.B.a</span></td>'
        '<td><span data-code="2.X1" class="layout-help">2.X1</span></td>'
        '<td class="highlight-slot"></td></tr></table></div>'
        '<p>This is a long enough paragraph about Arundel Castle Chapel of Our Lady bells.</p>'
        '</main></body></html>')
    ups_html = (
        '<table><tr><td class="nowrap">12 Oct 2009</td><td>1-3: date amended</td>'
        '<td>Chris Pickford <span class="label">via</span> e-mail</td></tr>'
        '<tr><td class="nowrap">5 Sep 2009</td><td>1-3: turning, frame id added</td>'
        '<td>Rod Bickerton <span class="label">via</span> 00008070</td></tr></table>')
    monkeypatch.setattr(dove, "tower_html", lambda tid, timeout=25: tower_html)
    monkeypatch.setattr(dove, "updates_html", lambda tid, timeout=25: ups_html)
    out = json.loads(web_fetch("https://dove.cccbr.org.uk/tower/10180"))
    assert out["ok"] and out["type"] == "dove_tower"
    assert out["updates_count"] == 2
    row = next(u for u in out["updates"] if "frame id added" in u["change"])
    assert row["date"] == "2009-09-05" and row["source"] == "Rod Bickerton via 00008070"
    assert out["frames"][0]["bells"] == "1, 3" and out["frames"][0]["layout"] == "2.X1"
    assert "Layout" in out["tables"]


def test_engine_query_keeps_quoted_phrases():
    from tools.search.query import analyze
    from tools.search.engines import engine_query
    plan = analyze('"法途萤光" "人赞同了该回答"')
    q = engine_query("360", plan)
    assert q.count('"') >= 4 and "法途萤光" in q and "人赞同了该回答" in q
    # 普通查询仍然走压缩后的关键词
    p2 = analyze("知乎 法途萤光 回答")
    assert engine_query("360", p2) == (p2.keywords or p2.natural or p2.raw)


def test_dove_search_shortens_overlong_query(monkeypatch):
    from tools.search import dove
    calls = []

    def fake_search(text, limit=10, timeout=25):
        calls.append(text)
        if text == "Arundel Castle":
            return {"towers": [{"id": "10180", "name": "Arundel",
                                "url": "https://dove.cccbr.org.uk/tower/10180"}], "html": ""}
        return {"towers": [], "html": ""}

    monkeypatch.setattr(dove, "search_towers", fake_search)
    out = json.loads(web_fetch("https://dove.cccbr.org.uk/towers?text=Arundel+Castle+Chapel+of+Our+Lady"))
    assert out["ok"] and out["type"] == "dove_search"
    assert out["searched"] == "Arundel Castle" and out["count"] == 1
    assert out["towers"][0]["id"] == "10180"
    assert calls[0] == "Arundel Castle Chapel of Our Lady" and calls[1] == "Arundel Castle"


def test_paper_search_abstract_rebuild_and_year_parse():
    from tools import paper_search as ps
    assert ps._abstract_text({"world": [1], "hello": [0]}) == "hello world"
    assert ps._parse_year("2022") == ("publication_year:2022", None)
    assert ps._parse_year("2020-2023") == (None, ("2020", "2023"))
    assert ps._parse_year("") == (None, None)


def test_paper_search_openalex_parse(monkeypatch):
    from tools import paper_search as ps

    class Resp:
        status_code = 200

        def json(self):
            return {"meta": {"count": 1}, "results": [{
                "title": "Paper A", "publication_year": 2022,
                "doi": "https://doi.org/10.1/a",
                "primary_location": {"source": {"display_name": "Sensors"}},
                "authorships": [{"author": {"display_name": "A. One"}}],
                "abstract_inverted_index": {"sample": [0], "abstract": [1]},
                "cited_by_count": 5, "type": "article",
            }]}

    seen = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        seen.update(params or {})
        return Resp()

    monkeypatch.setattr(ps.requests, "get", fake_get)
    r = json.loads(ps.paper_search("fault prediction", year="2022", limit=3))
    assert r["ok"] and r["source"] == "openalex" and r["total"] == 1
    assert r["results"][0]["title"] == "Paper A"
    assert r["results"][0]["abstract"] == "sample abstract"
    assert r["results"][0]["venue"] == "Sensors"
    assert seen["filter"] == "publication_year:2022" and seen["search"] == "fault prediction"


def test_paper_search_falls_back_to_crossref(monkeypatch):
    from tools import paper_search as ps

    def fail_oa(*a, **kw):
        raise RuntimeError("openalex http 429")

    class CR:
        status_code = 200

        def json(self):
            return {"message": {"total-results": 1, "items": [{
                "title": ["Disaster paper"], "DOI": "10.2/b",
                "issued": {"date-parts": [[2012]]},
                "container-title": ["Natural Hazards"],
                "author": [{"given": "Lixin", "family": "Yi"}],
            }]}}

    monkeypatch.setattr(ps, "_openalex", fail_oa)
    monkeypatch.setattr(ps.requests, "get", lambda *a, **kw: CR())
    r = json.loads(ps.paper_search("disaster", year="2012"))
    assert r["ok"] and r["source"] == "crossref"
    assert r["results"][0]["title"] == "Disaster paper"
    assert r["results"][0]["year"] == 2012 and r["results"][0]["authors"] == ["Lixin Yi"]


def test_clean_answer_drops_tool_markup():
    from core.agent import _clean_answer
    assert _clean_answer('<｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="web_fetch">') == ""
    assert _clean_answer("答案：例子\n<｜工具｜> 后面") == "答案：例子"
    assert _clean_answer("答案：正常") == "答案：正常"
    tbl = "答案：\n```markdown\n| 刊名 | 日期 |\n| --- | --- |\n| A | 2022-03 |\n```"
    assert _clean_answer(tbl) == "答案：\n| 刊名 | 日期 |\n| --- | --- |\n| A | 2022-03 |"


def test_english_pick_engines_includes_seznam():
    from tools.search.query import analyze
    from tools.search import pipeline
    plan = analyze("Lesotho High Court man sues police assault")
    assert "seznam" in pipeline._pick_engines(plan)


def test_seznam_parse_results(monkeypatch):
    from tools.search import engines

    html = (
        '<div class="cfb4f6"><a href="https://lestimes.com/a"><h3>Crime & Courts - Lesotho Times</h3></a>'
        '<p>Police officer accused of assault at station appears in High Court today</p></div>'
        '<div class="cfb4f6"><a href="https://search.seznam.cz/junk"><h3>Seznam junk</h3></a></div>'
        '<div class="cfb4f6"><a href="https://example.org/b"><h3>Second result</h3></a>'
        '<p>Another snippet with enough characters to pass the length check</p></div>'
    )

    class R:
        status_code = 200

        def __init__(self):
            self.text = html
            self.encoding = None

    monkeypatch.setattr(engines.requests, "get", lambda *a, **kw: R())
    out = engines.search_seznam("lesotho court assault", limit=5)
    assert len(out) == 2
    assert out[0]["title"] == "Crime & Courts - Lesotho Times"
    assert out[0]["url"] == "https://lestimes.com/a"
    assert "Police officer" in out[0]["snippet"]


def test_paper_search_journal_filter_and_biblio(monkeypatch):
    from tools import paper_search as ps

    class Src:
        status_code = 200

        def json(self):
            return {"results": [{
                "id": "https://openalex.org/S2764360065",
                "display_name": "American Journal of Cultural Sociology",
                "issn": ["2049-7113"], "works_count": 500,
            }]}

    class Works:
        status_code = 200

        def json(self):
            return {"meta": {"count": 1}, "results": [{
                "title": "From incorporation to emplacement",
                "publication_date": "2024-01-13", "publication_year": 2024,
                "doi": "https://doi.org/10.1/x",
                "primary_location": {"source": {"display_name": "American Journal of Cultural Sociology"}},
                "biblio": {"volume": "12", "issue": "3", "first_page": "557", "last_page": "573"},
                "authorships": [{"author": {"display_name": "Ann Lee"}}],
                "cited_by_count": 3, "type": "article",
            }]}

    seen = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        if url.endswith("/sources"):
            return Src()
        seen.update(params or {})
        return Works()

    monkeypatch.setattr(ps.requests, "get", fake_get)
    r = json.loads(ps.paper_search(journal="American Journal of Cultural Sociology",
                                   year="2020-2024",
                                   title_keywords="migration, immigration, migrant",
                                   sort="date", limit=30))
    assert r["ok"] and r["journal_resolved"]["name"] == "American Journal of Cultural Sociology"
    assert "primary_location.source.id:S2764360065" in seen["filter"]
    assert "title.search:migration|immigration|migrant" in seen["filter"]
    assert seen["sort"] == "publication_date" and seen["per-page"] == 30
    it = r["results"][0]
    assert it["date"] == "2024-01-13" and it["volume"] == "12" and it["issue"] == "3"
    assert it["pages"] == "557-573"


def test_resolve_journal_fuzzy_via_crossref(monkeypatch):
    from tools import paper_search as ps

    class Empty:
        status_code = 200

        def json(self):
            return {"results": []}

    class CR:
        status_code = 200

        def json(self):
            return {"message": {"items": [{
                "title": "American Journal of Economics and Sociology",
                "ISSN": ["0002-9246", "1536-7150"],
            }]}}

    def fake_get(url, params=None, headers=None, timeout=None):
        if "crossref" in url:
            return CR()
        return Empty()

    monkeypatch.setattr(ps.requests, "get", fake_get)
    j = ps._resolve_journal("American Journal of Economic Sociology")
    assert j and j["name"] == "American Journal of Economics and Sociology"
    assert j["issn"] == ["0002-9246", "1536-7150"] and j["matched_by"] == "crossref-fuzzy"


def test_looks_like_clarification_and_active_tools():
    from core.agent import _looks_like_clarification, _active_tools, TOOL_BUDGET
    assert _looks_like_clarification("看起来你的条件没有发出来，请补充一下这个电视季需要满足的具体条件")
    assert _looks_like_clarification("Which one do you mean?")
    assert not _looks_like_clarification("答案：The Buckle\n\n依据……")
    full = {k: v for k, v in TOOL_BUDGET.items()}
    names = [t["function"]["name"] for t in _active_tools(full)]
    assert "web_search" not in names and "paper_search" not in names
    assert "calculator" in names


def test_hard_chat_retries_transient_502(monkeypatch):
    import core.agent as ag
    from core.llm import LLMError
    calls = {"n": 0}

    def fake_chat(messages, tools=None, timeout=None, retries=0):
        calls["n"] += 1
        if calls["n"] == 1:
            raise LLMError("API 返回 HTTP 502: ")
        return {"role": "assistant", "content": "答案：ok"}

    monkeypatch.setattr(ag, "chat", fake_chat)
    msg = ag._hard_chat([{"role": "user", "content": "x"}], None, 8)
    assert msg["content"] == "答案：ok"
    assert calls["n"] == 2


def test_hard_chat_gives_up_after_repeated_502(monkeypatch):
    import core.agent as ag
    from core.llm import LLMError
    calls = {"n": 0}

    def fake_chat(messages, tools=None, timeout=None, retries=0):
        calls["n"] += 1
        raise LLMError("API 返回 HTTP 502: ")

    monkeypatch.setattr(ag, "chat", fake_chat)
    import pytest
    with pytest.raises(LLMError):
        ag._hard_chat([{"role": "user", "content": "x"}], None, 8)
    assert calls["n"] == 3


def test_web_search_wall_timeout_returns_fast(monkeypatch):
    import json as _json
    import time as _time
    import tools.web_search as ws

    monkeypatch.setattr(ws, "SEARCH_WALL_TIMEOUT", 0.3)

    def slow(*a, **kw):
        _time.sleep(3)
        return "late"

    monkeypatch.setattr(ws, "_search", slow)
    t0 = _time.time()
    r = _json.loads(ws.web_search("some query"))
    assert _time.time() - t0 < 1.5
    assert r["ok"] is False and "未返回" in r["error"]


def test_wikipedia_fails_fast_after_dead(monkeypatch):
    import json as _json
    import tools.wikipedia as wp

    monkeypatch.setattr(wp, "_WIKI_DEAD_UNTIL", [0.0])
    calls = {"n": 0}

    def boom(*a, **kw):
        calls["n"] += 1
        raise wp.requests.exceptions.ConnectionError("blocked")

    monkeypatch.setattr(wp.requests, "get", boom)
    import tools.search.proxy as px
    monkeypatch.setattr(px, "proxy_fetch", lambda *a, **kw: (None, "proxy down"))
    r1 = _json.loads(wp.wikipedia("Fieschi family", language="en"))
    r2 = _json.loads(wp.wikipedia("Strade Nuove", language="en"))
    assert r1["ok"] is False and r2["ok"] is False
    assert calls["n"] == 1          # 第二次直接快速失败，不再等网络
    assert "web_search" in r2["error"]


def test_wikipedia_uses_proxy_when_direct_blocked(monkeypatch):
    import json as _json
    import tools.wikipedia as wp
    import tools.search.proxy as px

    monkeypatch.setattr(wp, "_WIKI_DEAD_UNTIL", [0.0 + 1e12])

    def boom(*a, **kw):
        raise wp.requests.exceptions.ConnectionError("blocked")

    monkeypatch.setattr(wp.requests, "get", boom)
    seen = {}

    def fake_proxy(url, timeout=9.0, attempts=2):
        seen["url"] = url
        return _json.dumps({"query": {"pages": {"1": {
            "title": "Fieschi family", "fullurl": "https://en.wikipedia.org/wiki/Fieschi_family",
            "extract": "The Fieschi were a noble family of Genoa."}}}}), None

    monkeypatch.setattr(px, "proxy_fetch", fake_proxy)
    r = _json.loads(wp.wikipedia("Fieschi family", language="en"))
    assert r["ok"] is True and "Fieschi" in r["summary"]
    assert r["source"] == "wikipedia-en-proxy"
    assert "Fieschi" in seen["url"]


def test_web_fetch_proxy_fallback_for_dead_host(monkeypatch):
    import json as _json
    import tools.web_fetch as wf
    import tools.search.proxy as px

    monkeypatch.setattr(wf, "_DEAD_HOSTS", {"en.wikipedia.org": 1e18})
    monkeypatch.setattr(px, "proxy_fetch", lambda url, **kw: (_json.dumps({"query": {"pages": {"1": {
        "title": "Strade Nuove", "fullurl": "https://en.wikipedia.org/wiki/Strade_Nuove",
        "extract": "The Strade Nuove is a group of palaces in Genoa built between 1558 and 1561."}}}}), None))
    out = _json.loads(wf.web_fetch("https://en.wikipedia.org/wiki/Strade_Nuove"))
    assert out["ok"] is True and "Genoa" in out["content"]
    assert out.get("via") == "proxy"


def _mini_xlsx():
    import io, zipfile
    buf = io.BytesIO()
    z = zipfile.ZipFile(buf, "w")
    z.writestr("[Content_Types].xml", "<Types/>")
    z.writestr("xl/workbook.xml",
               '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
               'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
               '<sheets><sheet name="SheetA" sheetId="1" r:id="rId1"/></sheets></workbook>')
    z.writestr("xl/_rels/workbook.xml.rels",
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               '<Relationship Id="rId1" Target="worksheets/sheet1.xml" '
               'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"/></Relationships>')
    z.writestr("xl/sharedStrings.xml",
               '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
               '<si><t>State</t></si><si><t>California</t></si><si><t>Count</t></si></sst>')
    z.writestr("xl/worksheets/sheet1.xml",
               '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
               '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>2</v></c></row>'
               '<row r="2"><c r="A2" t="s"><v>1</v></c><c r="B2"><v>1256646</v></c></row>'
               '</sheetData></worksheet>')
    z.close()
    return buf.getvalue()


def test_web_fetch_reads_xlsx(monkeypatch):
    import json as _json
    import tools.web_fetch as wf

    class FakeResp:
        status_code = 200
        content = _mini_xlsx()
        headers = {"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}

    monkeypatch.setattr(wf.requests, "get", lambda *a, **kw: FakeResp())
    out = _json.loads(wf.web_fetch("https://example.gov/files/table.xlsx", max_chars=2000))
    assert out["ok"] is True and out["type"] == "xlsx"
    assert out["sheets"][0]["sheet"] == "SheetA"
    assert "State | Count" in out["content"]
    assert "California | 1256646" in out["content"]
