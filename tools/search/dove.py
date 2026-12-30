# -*- coding: utf-8 -*-
"""Dove's Guide for Church Bell Ringers（dove.cccbr.org.uk）专用抓取。

该站有两个坑，普通抓取会直接失败：
1. 对较旧的浏览器 UA（如 Chrome/124）一律返回 403（358 字节空页）；
2. 站内搜索 /towers?text=... 从外部直接打开会返回「Press button to continue」
   的确认页（429），需要按页面表单把 ring_type=all&bells=all&verified=Continue
   再提交一次（浏览器里点 Continue 按钮就是同一个 GET 表单），之后同一会话可正常看结果。

另外塔页 /tower/<id> 只显示最近 4 条 Update log，完整历史在
/updates.php?tower=<id>&importance=minor（页面上的 "See full public log"）。
"""

import html as html_mod
import re
import threading
import time
from datetime import datetime

import requests

BASE = "https://dove.cccbr.org.uk"
# 该站只放行它认识的浏览器版本：Chrome/124 与 Chrome/131 都实测 403，Chrome/126.0 稳定 200
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
_HEADERS = {
    "User-Agent": _UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}

_LOCK = threading.Lock()
_LAST = [0.0]
_MIN_GAP = 0.8          # 站点对密集请求敏感，串行 + 最小间隔，避免被 429


class DoveBlocked(Exception):
    """站点返回确认页 / 拒绝访问。"""


def _pace():
    with _LOCK:
        wait = _MIN_GAP - (time.time() - _LAST[0])
        if wait > 0:
            time.sleep(wait)
        _LAST[0] = time.time()


def _new_session():
    s = requests.Session()
    s.headers.update(_HEADERS)
    return s


def _txt(s):
    s = re.sub(r"<br\s*/?>", " ", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html_mod.unescape(s)).strip()


def _iso(date_raw):
    for fmt in ("%d %b %Y", "%d %B %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_raw.strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def is_dove_url(url):
    from urllib.parse import urlsplit
    try:
        host = urlsplit(str(url)).netloc.lower()
    except Exception:
        return False
    return host == "dove.cccbr.org.uk" or host.endswith(".dove.cccbr.org.uk")


def get_html(url, timeout=25):
    """用站点能接受的请求头抓任意 Dove 页面。"""
    _pace()
    r = requests.get(url, headers=_HEADERS, timeout=timeout)
    if r.status_code >= 400:
        raise requests.RequestException("Dove HTTP %s" % r.status_code)
    return r.text


def tower_id_from_url(url):
    m = re.search(r"/tower/(\d+)", str(url))
    return m.group(1) if m else ""


def search_towers(text, limit=10, timeout=25):
    """站内搜索塔，返回 {"towers": [{"id","name","url"}], "html": 原始页面}。"""
    text = str(text or "").strip()
    if not text:
        return {"towers": [], "html": ""}
    _pace()
    s = _new_session()
    html_text = ""
    last_err = None
    for attempt in range(3):
        try:
            if attempt == 0:
                # 先访问一次 /towers（普通页面）让会话拿到 PHPSESSID，再提交查询
                s.get(BASE + "/towers", timeout=timeout)
            r = s.get(
                BASE + "/towers",
                params={"text": text, "ring_type": "all", "bells": "all", "verified": "Continue"},
                headers={"Referer": BASE + "/towers"},
                timeout=timeout,
            )
            body = r.text or ""
            if "Press button to continue" in body:
                last_err = "Continue 确认页"
                time.sleep(1.5 + attempt * 1.5)
                _pace()
                continue
            if r.status_code >= 400:
                last_err = "HTTP %s" % r.status_code
                time.sleep(1.2)
                continue
            html_text = body
            break
        except Exception as e:  # noqa: BLE001
            last_err = "%s: %s" % (type(e).__name__, e)
            time.sleep(1.0)
    if not html_text:
        raise DoveBlocked("Dove 搜索被拒绝（%s）" % (last_err or "未知原因"))

    towers, seen = [], set()
    for m in re.finditer(r'href="(?:https?://dove\.cccbr\.org\.uk)?(/tower/(\d+))"[^>]*>(.*?)</a>',
                         html_text, re.S | re.I):
        tid, name = m.group(2), _txt(m.group(3))
        if tid in seen:
            continue
        seen.add(tid)
        towers.append({"id": tid, "name": name[:80], "url": BASE + "/tower/" + tid})
        if len(towers) >= limit:
            break
    return {"towers": towers, "html": html_text}


def tower_html(tower_id, timeout=25):
    """抓塔页原始 HTML（/tower/<id>）；失败抛异常。"""
    _pace()
    r = requests.get(BASE + "/tower/%s" % tower_id, headers=_HEADERS, timeout=timeout)
    if r.status_code >= 400:
        raise requests.RequestException("Dove tower HTTP %s" % r.status_code)
    if "Press button to continue" in (r.text or ""):
        raise DoveBlocked("Dove 塔页返回确认页")
    return r.text


def updates_html(tower_id, timeout=25):
    """抓完整更新日志页 HTML（/updates.php?tower=<id>&importance=minor）。"""
    _pace()
    r = requests.get(BASE + "/updates.php",
                     params={"tower": str(tower_id), "importance": "minor"},
                     headers=_HEADERS, timeout=timeout)
    if r.status_code >= 400:
        raise requests.RequestException("Dove updates HTTP %s" % r.status_code)
    return r.text


def parse_updates(html_text):
    """把更新日志表解析成 [{date(ISO), date_raw, change, source}]（保持页面原顺序）。"""
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text or "", re.S | re.I):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 3:
            continue
        date_raw, change, source = _txt(tds[0]), _txt(tds[1]), _txt(tds[2])
        if not date_raw or not change:
            continue
        iso = _iso(date_raw)
        out.append({
            "date": iso or date_raw,
            "date_raw": date_raw,
            "change": change,
            "source": source,
        })
    return out


def updates_url(tower_id):
    return "%s/updates.php?tower=%s&importance=minor" % (BASE, tower_id)


def parse_frames(html_text):
    """解析塔页「Details of frames」表：返回 [{"frame","bells","year","material","maker","truss","layout"}]。"""
    from .textutil import make_soup
    try:
        soup = make_soup(html_text or "")
    except Exception:
        return []
    out = []
    for tr in soup.select("tr.frame"):
        cells = []
        for c in tr.find_all(["td", "th"]):
            cls = " ".join(c.get("class") or [])
            if "highlight-slot" in cls:
                continue
            t = re.sub(r"\s+", " ", c.get_text(" ", strip=True)).strip()
            cells.append(t)
        if len(cells) < 7:
            continue
        out.append({
            "frame": cells[0], "bells": cells[1], "year": cells[2], "material": cells[3],
            "maker": cells[4], "truss": cells[5], "layout": cells[6],
        })
    return out


def frames_lines(frames):
    lines = ["Frame | Bells | Year | Material | Maker | Truss | Layout"]
    for f in frames:
        lines.append(" | ".join([f["frame"], f["bells"], f["year"], f["material"],
                                 f["maker"], f["truss"], f["layout"]]))
    return lines


def tower_updates(tower_id, timeout=25):
    return parse_updates(updates_html(tower_id, timeout=timeout))


def text_from_html(html_text):
    """塔页正文纯文本（去脚本/导航，保留标题、字段与表格行）。"""
    body = html_text or ""
    body = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", body, flags=re.S | re.I)
    m = re.search(r"<main\b.*?</main>", body, re.S | re.I)
    seg = m.group(0) if m else body
    # 表格按行还原：单元格用 | 分列，原位保留
    def _tr(mt):
        cells = [_txt(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", mt.group(1), re.S | re.I)]
        cells = [c for c in cells if c]
        return ("\n" + " | ".join(cells) + "\n") if cells else "\n"

    seg = re.sub(r"<tr[^>]*>(.*?)</tr>", _tr, seg, flags=re.S | re.I)
    txt = re.sub(r"</(?:p|div|li|h[1-6]|table|tr)>", "\n", seg, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html_mod.unescape(txt)
    lines = []
    for ln in txt.splitlines():
        ln = re.sub(r"[ \t\u00a0]+", " ", ln).strip()
        if ln:
            lines.append(ln)
    return "\n".join(lines)
