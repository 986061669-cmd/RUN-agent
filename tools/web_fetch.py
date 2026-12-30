# -*- coding: utf-8 -*-
"""web_fetch 工具：打开指定网页并提取正文。

正文抽取复用检索层同一套逻辑（tools/search/content.py），
这样"搜索时自动精读"和"模型主动抓网页"看到的是同一份正文，
不会出现两套阈值、两套清洗规则。

除普通网页外，这个入口还承担几类"只有它能做"的抓取：
- PDF 公告/财报 → 文字层；
- 图片 URL → OCR（rapidocr-onnxruntime 优先、easyocr 兜底，均为可选依赖）；网页带 ocr=true 时把正文配图也 OCR；
- 列表页 + count_from/count_to → 自动翻页统计区间内条目数（tools/search/listcount.py）；
- 微博个人主页/单条微博 → 新浪镜像 / 无头浏览器渲染（tools/search/weibo.py、browser.py）；
- find 关键词：长文里只回关键词附近的原句，避免 8000 字截断把关键数字切掉。
"""
import io
import json
import re
import time

from .search import HEADERS
from .search.weibo import status_url as wb_status_url
from .search.content import _table_rows, extract_html, extract_images, extract_links, fetch_page
from .search.textutil import clean, make_soup

import requests

__all__ = ["web_fetch", "SCHEMA", "HEADERS"]


# 公告 / 财报的网址形态：xxx.pdf、/pdf/xxx、?format=pdf 都有
_PDF_URL = re.compile(r"(\.pdf\b|/pdf/|/pdfs?/|format=pdf|download=pdf)", re.I)
_IMG_URL = re.compile(r"\.(?:jpe?g|png|webp|bmp)(?:\?|#|$)", re.I)
_XLS_URL = re.compile(r"\.(?:xlsx|xls|csv)(?:\?|#|$)", re.I)

# 知乎个人主页：页面有登录墙，但公开成员接口给 JSON（answer_count / follower_count 等）
_ZHIHU_PEOPLE = re.compile(r"^https?://(?:www\.)?zhihu\.com/people/([A-Za-z0-9_%\-]+)", re.I)

# 这些站点直连只会拿到 JS 挑战 / 访客页，直接走无头渲染
_RENDER_HOSTS = ("weibo.com", "weibo.cn", "douyin.com", "iesdouyin.com")


def _zhihu_profile(url):
    m = _ZHIHU_PEOPLE.match(str(url))
    if not m:
        return None
    from .search.zhihu import member_by_token, profile_payload
    d = member_by_token(m.group(1))
    if not d:
        return None
    p = profile_payload(d, source_url=url)
    text = ("知乎用户：%s\n回答数：%s\n粉丝数：%s\n签名：%s\n抓取时间：%s"
            "（知乎公开成员接口的实时值，接口没有历史快照）") % (
        p["name"], p["answer_count"], p["follower_count"], p["headline"] or "（空）", p["as_of"])
    return json.dumps({
        "ok": True, "url": url, "type": "zhihu_profile",
        "title": "知乎用户 %s 的主页资料" % p["name"],
        "content": text, "truncated": False,
        "profile": p,
    }, ensure_ascii=False)


def _looks_binary(text):
    """正文里出现大量控制字符 = 这其实是二进制（PDF/图片）被当成网页解了。"""
    if not text:
        return False
    sample = text[:2000]
    ctrl = sum(1 for ch in sample if ch < " " and ch not in "\n\r\t")
    return "\x00" in sample or ctrl / max(1, len(sample)) > 0.05


def _pdf_text(url, limit, timeout=25):
    """把 PDF 转成正文文字。

    财报 / 公告 / 白皮书大量以 PDF 发布，之前遇到 PDF 只能放弃，
    等于把"一手原文"整条通道关掉。pypdf 是可选依赖：没装就返回 None，
    其它抓取路径完全不受影响。
    返回 None = 不是 PDF 或读不了；返回 "" = 是 PDF 但没有文字层（扫描件）。
    """
    try:
        from pypdf import PdfReader
    except Exception:
        return None
    # PDF 不玩多入口轮询：一次带超时的直连就够，失败就走别的来源，省时间给下一发检索
    body = b""
    try:
        r = requests.get(url, headers=HEADERS, timeout=(6, timeout),
                         stream=True, allow_redirects=True)
        if r.status_code in (401, 403, 999, 405, 429):
            raise Blocked(url, r.status_code, "")
        if r.status_code >= 400:
            return None
        ctype = (r.headers.get("Content-Type") or "").lower()
        for chunk in r.iter_content(65536):
            body += chunk
            if len(body) > 8_000_000:      # 公告一般 <8MB，超了就别下了
                break
    except Blocked:
        raise
    except Exception:
        return None
    if b"%PDF" not in body[:1024] and "pdf" not in ctype:
        return None
    try:
        reader = PdfReader(io.BytesIO(body))
    except Exception:
        return None
    chunks, total = [], 0
    for page in reader.pages:
        try:
            piece = page.extract_text() or ""
        except Exception:
            continue
        if piece.strip():
            chunks.append(piece)
            total += len(piece)
        if total > limit:      # 几十页的公告不必全部解析，够用即停
            break
    return clean("\n".join(chunks))


def _pdf_payload(url, text, n):
    if not text.strip():
        return json.dumps({
            "ok": False, "type": "pdf",
            "error": "这个 PDF 没有可提取的文字层（可能是扫描件 / 图片版）",
            "hint": "换 HTML 版公告、公司官网业绩新闻稿，或通讯社转载页",
        }, ensure_ascii=False)
    return json.dumps({
        "ok": True, "url": url, "type": "pdf",
        "content": text[:n] + ("\n...[内容已截断]" if len(text) > n else ""),
        "truncated": len(text) > n,
    }, ensure_ascii=False)


_MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
              "Mobile/15E148 Safari/604.1")


class Blocked(Exception):
    """站点拒绝直连（403 / 需要登录 / 反爬）。带上状态码，让模型知道换路而不是重试。"""

    def __init__(self, url, status, body=""):
        self.url, self.status, self.body = url, status, body
        super().__init__("%s 返回 HTTP %s" % (url, status))


def _mirror_variants(url):
    """同一页面的其他入口：移动端子域、去掉 www。反爬站点常常只放其中一种。"""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    host, out = parts.netloc, []
    if host.startswith("www."):
        bare = host[4:]
        out.append(urlunsplit(parts._replace(netloc="m." + bare)))
        out.append(urlunsplit(parts._replace(netloc=bare)))
    elif not host.startswith("m."):
        out.append(urlunsplit(parts._replace(netloc="m." + host)))
    return out


def _get_any(url, timeout=20):
    """桌面 UA → 移动端 UA → 移动端子域，逐路尝试；全被挡就抛 Blocked。

    连接层就失败（DNS/连接被墙、连接超时）时不再换 UA/子域重试——
    同一台主机换个 UA 照样连不上，重试只会把整道题的时间预算耗光。
    """
    urls = [url] + _mirror_variants(url)
    last_status, last_body = None, ""
    conn_err = None
    for candidate in urls:
        for headers in (HEADERS, {**HEADERS, "User-Agent": _MOBILE_UA,
                                  "Accept": "text/html,application/xhtml+xml,*/*"}):
            try:
                r = requests.get(candidate, headers=headers, timeout=(3, timeout),
                                 allow_redirects=True)
            except (requests.ConnectionError, requests.Timeout) as e:
                # 连接不上：同一主机重试没意义，立刻放弃
                conn_err = e
                break
            except Exception:
                continue
            if r.status_code in (401, 403, 999, 405, 429):
                last_status, last_body = r.status_code, r.text[:200]
                continue
            return r
        if conn_err is not None:
            break
    if conn_err is not None:
        raise requests.ConnectionError(
            "站点在当前网络连不上（被墙或连接超时），已放弃直连，请换其它来源或用 web_search")
    if last_status:
        raise Blocked(url, last_status, last_body)
    raise requests.RequestException("所有抓取路径都失败: %s" % url)


# 登录墙 / 反爬拦截页的特征：HTTP 200 但正文只有一句"请登录"。这类页面比 403 更坑，
# 模型会以为抓到了，然后拿"扫码登录"当正文。出现这些特征时按"被挡住"处理。
_WALL_MARKS = ("其他方式登录", "扫码登录", "安全验证", "验证码", "请登录后",
               "登录后查看", "当前环境异常", "Access Denied", "Forbidden",
               "Just a moment", "Enable JavaScript", "Sina Visitor System")


def _looks_like_wall(text):
    return len(text or "") < 400 and any(m in text for m in _WALL_MARKS)


# 连不上的主机（网络不通/被墙）在进程内记住一段时间，后续同域名直接快失败，
# 免得模型对同一个打不开的站一连抓几次、把每题 150s 的预算耗光。
_DEAD_HOST_TTL = 600
_DEAD_HOSTS = {}


def _is_dead_host(url):
    h = _host(url)
    if not h:
        return False
    exp = _DEAD_HOSTS.get(h)
    if exp and exp > time.time():
        return True
    if exp:
        _DEAD_HOSTS.pop(h, None)
    return False


def _mark_dead_host(url):
    h = _host(url)
    if h:
        _DEAD_HOSTS[h] = time.time() + _DEAD_HOST_TTL


def _blocked_payload(status, error):
    return json.dumps({
        "ok": False,
        "blocked": True,
        "status": status,
        "error": error,
        "hint": ("换个方式拿数据：① 改用 web_search，检索式里加量词"
                 "（回答数 / 共 / 累计 / 条 / 个）；② 找转载、镜像或第三方统计里引用的数字；"
                 "③ 拿到数值后务必带上日期。不要在同一个 URL 上重试。"),
    }, ensure_ascii=False)


def _host(url):
    try:
        from urllib.parse import urlsplit
        return urlsplit(str(url)).netloc.lower()
    except Exception:
        return ""


def _render_page(url, mobile=False, wait_ms=8000, timeout=32):
    """无头浏览器渲染 + 正文/配图抽取；渲染失败或仍是登录墙返回 None。"""
    from .search.browser import available, render
    if not available():
        return None
    html = render(url, wait_ms=wait_ms, timeout=timeout, mobile=mobile)
    if not html:
        return None
    page = extract_html(html)
    page["images"] = extract_images(html, url)
    page["links"] = extract_links(html, url)
    if len(page.get("text") or "") < 40:
        return None
    if _looks_like_wall(page["text"]):
        return None
    return page



def _xlsx_rows(data, max_chars=8000):
    """最小 XLSX 读取器（zipfile + XML，不依赖 openpyxl）：返回 [(sheet名, [行文本, ...])]。"""
    import io
    import zipfile
    import xml.etree.ElementTree as ET

    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    z = zipfile.ZipFile(io.BytesIO(data))
    names = z.namelist()
    shared = []
    if "xl/sharedStrings.xml" in names:
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root.findall(ns + "si"):
            shared.append("".join(t.text or "" for t in si.iter(ns + "t")))

    # 工作表名称 <-> 文件路径
    rels = {}
    rid2name = {}
    try:
        rel_root = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        for rel in rel_root:
            rid2name[rel.get("Id")] = (rel.get("Target") or "").lstrip("/")
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        for sh in wb.iter(ns + "sheet"):
            rid = sh.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            target = rid2name.get(rid, "")
            if target and not target.startswith("xl/"):
                target = "xl/" + target
            if target in names:
                rels[target] = sh.get("name") or target
    except Exception:
        pass
    sheet_files = [n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)]
    sheet_files.sort(key=lambda x: int(re.search(r"(\d+)", x).group(1)))
    out, budget = [], max_chars
    for fn in sheet_files:
        label = rels.get(fn) or fn.split("/")[-1]
        try:
            root = ET.fromstring(z.read(fn))
        except Exception:
            continue
        lines = []
        for row in root.iter(ns + "row"):
            vals = []
            for c in row.findall(ns + "c"):
                t = c.get("t")
                v = c.find(ns + "v")
                if t == "s" and v is not None:
                    try:
                        vals.append(shared[int(v.text)])
                    except Exception:
                        vals.append("")
                elif t == "inlineStr":
                    vals.append("".join(x.text or "" for x in c.iter(ns + "t")))
                elif v is not None:
                    vals.append(v.text or "")
                else:
                    vals.append("")
            while vals and vals[-1] == "":
                vals.pop()
            if not any(v.strip() for v in vals):
                continue
            line = " | ".join(vals)
            lines.append(line)
            budget -= len(line) + 1
            if budget <= 0:
                break
        if lines:
            out.append((label, lines))
        if budget <= 0:
            break
    return out


def _xlsx_payload(url, n=8000):
    """抓取 .xlsx/.csv 表格文件并返回纯文本行；不是表格或失败返回 None。"""
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code >= 400:
            return json.dumps({"ok": False, "error": "表格文件下载失败 HTTP %s" % r.status_code,
                               "hint": "换一个数据源或改用网页版表格"}, ensure_ascii=False)
        low = url.lower()
        if low.endswith(".csv") or "text/csv" in (r.headers.get("Content-Type") or ""):
            text = r.content.decode("utf-8-sig", "replace")
            return json.dumps({"ok": True, "type": "csv", "url": url,
                               "content": text[:n] + ("\n...[已截断]" if len(text) > n else ""),
                               "truncated": len(text) > n}, ensure_ascii=False)
        sheets = _xlsx_rows(r.content, max_chars=n)
        if not sheets:
            return None
        parts, shown = [], []
        left = n
        for name, lines in sheets:
            body = "\n".join(lines)[:max(500, left)]
            left -= len(body)
            parts.append("【%s】\n%s" % (name, body))
            shown.append({"sheet": name, "rows": len(lines)})
            if left <= 0:
                break
        return json.dumps({"ok": True, "type": "xlsx", "url": url,
                           "content": "\n\n".join(parts),
                           "sheets": shown, "truncated": left <= 0}, ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        return json.dumps({"ok": False, "error": "表格解析失败: %s: %s" % (type(e).__name__, str(e)[:100])},
                          ensure_ascii=False)


def _proxy_payload(url, n, find=None, ocr=False, timeout=6.0):
    """直连不通时的最后一路：经公共只读代理取正文（维基走 API 纯文本提取）。

    失败返回 None（不抛异常）；代理连续失败会在 proxy 模块里冷却 120s，
    不会让后续同域名的尝试反复白等。
    """
    from .search.proxy import wiki_via_proxy, proxy_fetch
    try:
        got, _err = wiki_via_proxy(url, timeout=timeout, attempts=1)
        if got:
            page = {
                "title": got.get("title", ""),
                "text": got.get("extract", ""),
                "images": [], "links": [],
            }
            payload = _build_payload(got.get("fullurl") or url, page, n, find, ocr)
            payload["via"] = "proxy"
            payload["note"] = "该站点直连不通，正文经公共只读代理从维基百科接口取得"
            return json.dumps(payload, ensure_ascii=False)
        text, _err = proxy_fetch(url, timeout=timeout, attempts=1)
        if text and len(text) > 200:
            page = extract_html(text)
            page["images"] = extract_images(text, url)
            page["links"] = extract_links(text, url)
            if len(page.get("text") or "") >= 60 and not _looks_like_wall(page.get("text") or ""):
                payload = _build_payload(url, page, n, find, ocr)
                payload["via"] = "proxy"
                payload["note"] = "该站点直连不通，正文经公共只读代理取得"
                return json.dumps(payload, ensure_ascii=False)
    except Exception:
        return None
    return None


def _find_matches(text, find, ctx=130, limit=8):
    """返回关键词（可逗号分隔多个）在全文中的上下文片段。"""
    terms = [t.strip() for t in re.split(r"[,，;；|]", str(find)) if t.strip()] or [str(find)]
    out, low = [], (text or "").lower()
    for term in terms:
        t = term.lower()
        start, hit = 0, 0
        while hit < 4 and len(out) < limit:
            i = low.find(t, start)
            if i < 0:
                break
            out.append(text[max(0, i - ctx): i + len(term) + ctx].replace("\n", " "))
            start = i + len(term)
            hit += 1
        if len(out) >= limit:
            break
    return out


def _download_image(url, timeout=18, max_bytes=8_000_000):
    headers = {**HEADERS, "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}
    low = url.lower()
    if "sinaimg" in low or "weibo" in low:
        headers["Referer"] = "https://m.weibo.cn/"
    elif "douyin" in low or "byteimg" in low or "douyinpic" in low:
        headers["Referer"] = "https://www.douyin.com/"
    r = requests.get(url, headers=headers, timeout=timeout)
    if r.status_code >= 400:
        raise requests.RequestException("HTTP %s" % r.status_code)
    data = r.content
    if len(data) > max_bytes:
        data = data[:max_bytes]
    return data


def _ocr_image_payload(url, timeout=25):
    from .search.ocr import available, ocr_bytes
    if not available():
        return json.dumps({"ok": False, "type": "image_ocr",
                           "error": "本机没有可用的 OCR 依赖（rapidocr-onnxruntime / easyocr 均未安装）",
                           "hint": "改用 web_search 找转载了图中文字的页面"}, ensure_ascii=False)
    try:
        data = _download_image(url, timeout=timeout)
    except Exception as e:
        return json.dumps({"ok": False, "type": "image_ocr",
                           "error": "图片下载失败: %s" % e}, ensure_ascii=False)
    t0 = time.time()
    text = ocr_bytes(data)
    payload = {
        "ok": True, "type": "image_ocr", "url": url,
        "content": text[:6000] if text else "（图片里没有识别到文字）",
        "truncated": len(text) > 6000,
        "ocr_seconds": round(time.time() - t0, 1),
    }
    try:
        from .search.chart import analyze_chart
        chart = analyze_chart(data, text)
        if chart:
            payload["chart"] = chart
    except Exception:
        pass
    return json.dumps(payload, ensure_ascii=False)


def _build_payload(url, page, n, find=None, ocr=False, rendered=False):
    from .search.weibo import upgrade_img
    text = page.get("text") or ""
    payload = {
        "ok": True,
        "url": url,
        "title": page.get("title", ""),
        "content": text[:n] + ("\n...[内容已截断]" if len(text) > n else ""),
        "truncated": len(text) > n,
    }
    if rendered:
        payload["rendered"] = True
    tables = page.get("tables") or []
    if tables:
        # 表格单独给一份：正文按字数截断时，财报/公告的表格往往在页面后半段
        block = "\n".join(tables)
        payload["tables"] = block[:6000] + ("\n...[表格已截断]" if len(block) > 6000 else "")
        if len(text) > n:
            payload["hint"] = ("正文较长已截断；tables 是页面里的表格行（按 | 分列：科目 | 本期 | 上期），"
                               "明细科目金额、分项数字以它为准。")

    seen, imgs = set(), []
    for u in (page.get("images") or []):
        u2 = upgrade_img(u)
        if u2 and u2 not in seen:
            seen.add(u2)
            imgs.append(u2)
    if imgs:
        payload["images"] = imgs[:8]
    links = page.get("links") or []
    if links:
        payload["links"] = links[:12]

    if find:
        matches = _find_matches(text, find)
        payload["matches"] = matches
        if not matches:
            payload["match_note"] = "正文里没找到关键词「%s」原样出现；换关键词或换来源页" % find
        if len(text) > 2500:
            # 有关键词定位时正文不用给满，省 token 留给 matches
            payload["content"] = text[:1800] + "\n...[仅保留开头，完整定位看 matches]"
            payload["truncated"] = True

    if ocr:
        from .search.ocr import available, ocr_bytes
        if not imgs:
            payload["ocr_note"] = "页面里没找到可识别的正文配图（images 为空）"
        elif not available():
            payload["ocr_note"] = "本机没有可用的 OCR 依赖（rapidocr-onnxruntime / easyocr 均未安装）"
        else:
            from concurrent.futures import ThreadPoolExecutor, as_completed
            urls = imgs[:4]
            blob = {}
            with ThreadPoolExecutor(max_workers=max(1, len(urls))) as pool:
                futs = {pool.submit(_download_image, u, 12): u for u in urls}
                for fut in as_completed(futs):
                    try:
                        blob[futs[fut]] = fut.result()
                    except Exception:
                        blob[futs[fut]] = b""
            outs = []
            for u in urls:
                data = blob.get(u) or b""
                got = ""
                if len(data) >= 12000:          # 小图标/占位图不值得 OCR
                    try:
                        got = ocr_bytes(data)
                    except Exception:
                        got = ""
                if got:
                    note = got[:3000]
                elif len(data) < 12000:
                    note = "（图片太小/下载失败，已跳过）"
                else:
                    note = "（未识别到文字）"
                outs.append({"url": u, "text": note})
            payload["image_text"] = outs
    return payload


def _youtube_payload(url):
    """YouTube 频道 → 按播放量排序的视频列表（数据源：Viewstats 公开统计接口）。

    YouTube 直连不通时，web_search 也搜不到频道视频页；Viewstats 抓取了 YouTube
    公开频道数据，能按播放量从高到低返回视频标题/播放量/日期，直接回答
    「某频道视频页里播放量最高的视频是什么/涉及什么领域」。
    """
    from .search.viewstats import parse_channel_url, channel_videos
    channel = parse_channel_url(url)
    if not channel:
        return None
    try:
        got = channel_videos(channel, limit=12, order_by="mostPopular")
    except Exception:
        return None
    videos = got.get("videos") or []
    if not videos:
        return None
    lines = ["频道 %s（%s）的视频，按播放量从高到低排列（数据源：Viewstats 对 YouTube 公开频道的统计）："
             % (got.get("channel_name") or "", channel)]
    for v in videos:
        lines.append("%d. %s ｜ %s 次播放 ｜ 发布 %s ｜ 时长 %s ｜ %s" % (
            v["rank"], v["title"], format(int(v["view_count"] or 0), ","),
            v["upload_date"] or "未知", v["duration"] or "未知", v["url"]))
    return json.dumps({
        "ok": True,
        "type": "youtube_channel_videos",
        "url": url,
        "channel": got.get("channel_name") or "",
        "channel_id": got.get("channel_id") or "",
        "source": "viewstats",
        "sorted_by": "mostPopular（播放量从高到低）",
        "top_video": videos[0],
        "videos": videos,
        "content": "\n".join(lines),
        "note": ("这是按播放量从高到低排序的完整列表，第 1 条（top_video）就是该频道视频页播放量最高的视频；"
                 "回答「涉及什么领域」时引用第 1 条的标题与播放量。"),
    }, ensure_ascii=False)


def _dove_payload(url, n, find, ocr):
    """Dove's Guide 专用入口：换可用 UA、过搜索确认页、塔页附带完整更新日志。"""
    from urllib.parse import parse_qs, urlsplit
    from .search import dove

    parts = urlsplit(url)
    path = parts.path or "/"
    qs = parse_qs(parts.query or "")

    # 站内搜索：/towers?text=...
    if path.rstrip("/") in ("/towers", "/dove") and qs.get("text"):
        query = qs["text"][0]
        # 站内搜索对整串做 AND 匹配：词太多会 0 命中（三四个词的长查询→0，
        # 两词地名→命中），所以整串没结果时自动退到前两个词 / 第一个词再搜
        words = query.split()
        candidates = [query]
        if len(words) > 2:
            candidates.append(" ".join(words[:2]))
        if len(words) > 1:
            candidates.append(words[0])
        towers, used, tried_q, last_err = [], "", [], None
        for cand in candidates:
            if cand in tried_q:
                continue
            tried_q.append(cand)
            try:
                res = dove.search_towers(cand)
            except Exception as e:  # noqa: BLE001
                last_err = e
                break
            towers = res.get("towers") or []
            if towers:
                used = cand
                break
        if last_err is not None:
            return json.dumps({
                "ok": False, "type": "dove_search", "query": query,
                "error": "Dove 站内搜索失败: %s" % last_err,
                "hint": ("站点对搜索有确认页/限流。稍后重试同一 URL，或直接用 web_search 搜 "
                         "`site:dove.cccbr.org.uk <地名> tower`、或直接 web_fetch 已知的 /tower/<id>。"),
            }, ensure_ascii=False)
        lines = ["Dove 站内搜索「%s」命中 %d 座塔：" % (used or query, len(towers))]
        for t in towers:
            lines.append("- %s ｜ Dove tower ID %s ｜ %s" % (t["name"], t["id"], t["url"]))
        return json.dumps({
            "ok": True, "type": "dove_search", "url": url, "query": query,
            "searched": used or query, "tried_queries": tried_q,
            "count": len(towers), "towers": towers,
            "content": "\n".join(lines),
            "note": ("找到目标塔后 web_fetch 它的 /tower/<id> 链接：塔页会返回塔的资料、钟架表（frames/tables）"
                     "以及从完整更新日志页抓到的 updates 列表（含 date / change / source）。"
                     "站内搜索词太多会 0 命中，用 2~3 个词的地名组合（如 St Mary Church）最好。"),
        }, ensure_ascii=False)

    # 完整更新日志：/updates.php?tower=<id>
    if path.startswith("/updates"):
        tid = (qs.get("tower") or [""])[0]
        if not tid:
            return None
        try:
            html_text = dove.updates_html(tid)
        except Exception as e:  # noqa: BLE001
            return json.dumps({"ok": False, "type": "dove_updates", "tower": tid,
                               "error": "Dove 更新日志抓取失败: %s" % e}, ensure_ascii=False)
        ups = dove.parse_updates(html_text)
        lines = ["塔 %s 的全部更新记录（新→旧），共 %d 条：" % (tid, len(ups))]
        for u in ups:
            lines.append("- %s（%s）｜ %s ｜ Source: %s" % (u["date"], u["date_raw"], u["change"], u["source"]))
        return json.dumps({
            "ok": True, "type": "dove_updates", "url": url, "tower": tid,
            "count": len(ups), "updates": ups,
            "content": "\n".join(lines),
            "note": ("每条含 date（ISO，由 date_raw 转换）、date_raw（页面原样）、change（更新内容）、"
                     "source（Source 列原样，含 via）。按 change 里的关键词（如 frame id added）筛出目标行。"),
        }, ensure_ascii=False)

    # 塔页：/tower/<id> —— 正文 + 表格 + 完整更新日志一并返回
    tid = dove.tower_id_from_url(url) if path.startswith("/tower/") else ""
    if tid:
        try:
            html_text = dove.tower_html(tid)
        except Exception as e:  # noqa: BLE001
            return json.dumps({"ok": False, "type": "dove_tower", "tower": tid,
                               "error": "Dove 塔页抓取失败: %s" % e}, ensure_ascii=False)
        plain = dove.text_from_html(html_text)
        page = extract_html(html_text)
        page["text"] = plain or (page.get("text") or "")
        page["images"] = extract_images(html_text, url)
        page["links"] = extract_links(html_text, url)
        # 通用表格抽取在该站会抓到装饰性表格（逐字母单元格），改用专用钟架表解析
        frames = dove.parse_frames(html_text)
        page["tables"] = dove.frames_lines(frames) if frames else []
        payload = _build_payload(url, page, n, find, ocr)
        payload["type"] = "dove_tower"
        payload["tower_id"] = tid
        payload["full_updates_url"] = dove.updates_url(tid)
        if frames:
            payload["frames"] = frames
        try:
            ups = dove.parse_updates(dove.updates_html(tid))
        except Exception:
            ups = []
        if ups:
            payload["updates"] = ups
            payload["updates_count"] = len(ups)
            payload["note"] = (
                "塔页正文的 Update log 只列最近几条；updates 是从完整日志页 %s 抓到的全部 %d 条记录"
                "（新→旧，每条含 date / date_raw / change / source）。查历史更新以 updates 为准，"
                "Source 字段原样抄录。2023 年等新装钟架见 frames / tables：Frame=钟架编号、Bells=该架上的钟号、"
                "Year=年份、Truss=桁架代码、Layout=布局代码（共用的钟看 Bells 列，如 1, 3）。"
                % (dove.updates_url(tid), len(ups)))
        return json.dumps(payload, ensure_ascii=False)

    # 其他 Dove 页面：用站点能接受的 UA 抓回再抽取
    try:
        html_text = dove.get_html(url)
    except Exception:
        return None
    page = extract_html(html_text)
    page["images"] = extract_images(html_text, url)
    page["links"] = extract_links(html_text, url)
    if len(page.get("text") or "") >= 40 and not _looks_like_wall(page.get("text") or ""):
        payload = _build_payload(url, page, n, find, ocr)
        if path.rstrip("/") == "/updates":
            ups = dove.parse_updates(html_text)
            if ups:
                payload["updates"] = ups
        return json.dumps(payload, ensure_ascii=False)
    return None


def _weibo_payload(url, n, find, ocr):
    """微博相关 URL 的专用入口：主页 → 新浪镜像列表；单条 → 渲染后取正文和配图。"""
    from .search import weibo as wb
    uid = wb.profile_uid(url)
    if uid:
        posts, err = wb.media_posts(uid)
        if posts:
            return json.dumps({
                "ok": True, "type": "weibo_media", "url": url,
                "media_url": wb.MEDIA_URL % uid,
                "count": len(posts), "posts": posts,
                "note": ("这是新浪「媒体主页」镜像（匿名可读，只含该账号最近 %d 条微博，时间倒序）。"
                         "需要正文全文/配图就 web_fetch 对应 link；要更早的月份，"
                         "用 web_fetch 抓微博站内搜索页：https://m.weibo.cn/search?containerid=100103type%%3D1%%26q%%3D<URL编码关键词>"
                         "（工具会自动用无头浏览器渲染），或直接 web_fetch 已知的 https://m.weibo.cn/status/<mid>。"
                         % len(posts)),
            }, ensure_ascii=False)
        # 镜像解析失败就继续正常抓取（可能传的是别的 weibo 页面）
        _ = err
    mid = wb.status_mid(url)
    if mid:
        canonical = wb.status_url(mid)
        html = ""
        try:
            from .search.browser import available, render
            if available():
                html = render(canonical, wait_ms=9000, mobile=True) or ""
        except Exception:
            html = ""
        page = None
        if html:
            page = extract_html(html)
            page["images"] = extract_images(html, canonical)
            page["links"] = extract_links(html, canonical)
            if len(page.get("text") or "") < 40 or _looks_like_wall(page.get("text") or ""):
                page = None
        if page:
            payload = _build_payload(canonical, page, n, find, ocr, rendered=True)
            pub = _weibo_created_at(html)
            if pub:
                payload["published"] = pub
                payload["content"] = "[发帖时间 %s] %s" % (pub, payload.get("content", ""))
            return json.dumps(payload, ensure_ascii=False)
    return None


def _weibo_created_at(html):
    """从渲染后的微博页内嵌 JSON 里取发帖时间：Thu Oct 08 15:34:12 +0800 2026 → 2026-10-08 15:34。"""
    m = re.search(r'created_at"\s*:\s*"([A-Z][a-z]{2} [A-Z][a-z]{2} \d{1,2} [\d:]+ [+-]\d{4} \d{4})"', html or "")
    if not m:
        return ""
    try:
        from datetime import datetime
        dt = datetime.strptime(m.group(1), "%a %b %d %H:%M:%S %z %Y")
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def web_fetch(url, max_chars=8000, find=None, count_from=None, count_to=None, ocr=False):
    if not str(url).startswith(("http://", "https://")):
        return json.dumps(
            {"ok": False, "error": "URL 必须以 http:// 或 https:// 开头"},
            ensure_ascii=False,
        )
    url = str(url).strip()
    try:
        n = max(500, min(int(max_chars or 8000), 20000))
    except (TypeError, ValueError):
        n = 8000

    if _is_dead_host(url):
        got = _proxy_payload(url, n, find, ocr)
        if got:
            return got
        return json.dumps({
            "ok": False,
            "error": "该站点刚才已确认在当前网络连不上（被墙/连接超时），代理也取不到，不要在同一域名上重试",
            "hint": "改用 web_search 检索，或换其它能打开的来源/镜像站点",
        }, ensure_ascii=False)

    # 0) 列表页区间计数：一次调用完成翻页 + 抽日期 + 计数
    if count_from or count_to:
        from .search.listcount import count_list
        try:
            return json.dumps(count_list(url, count_from or "", count_to or ""),
                              ensure_ascii=False)
        except Exception as e:
            return json.dumps({"ok": False, "type": "list_count",
                               "error": "列表统计失败: %s: %s" % (type(e).__name__, e)},
                              ensure_ascii=False)

    # 1) 图片 URL：直接 OCR
    if _IMG_URL.search(url) and "weibo.com" not in _host(url):
        return _ocr_image_payload(url)

    # 2) 知乎个人主页：登录墙站点改走公开成员接口，拿结构化数据而不是「扫码登录」页
    zh = _zhihu_profile(url)
    if zh:
        return zh

    # 3) 微博主页 / 单条微博：镜像页或浏览器渲染
    if any(h in _host(url) for h in ("weibo.com", "weibo.cn")):
        got = _weibo_payload(url, n, find, ocr)
        if got:
            return got

    # 3.5) YouTube 频道（或 Viewstats 频道页）：直连不通，改走 Viewstats 的按播放量统计
    yt = _youtube_payload(url)
    if yt:
        return yt

    # 3.6) Dove's Guide：站点拒旧 UA、搜索页有确认表单、完整更新日志在独立页面
    from .search.dove import is_dove_url
    if is_dove_url(url):
        got = _dove_payload(url, n, find, ocr)
        if got:
            return got

    # 3.7) 数据表文件（xlsx / csv）：直接解成文本行，统计类题最常缺的就是这张表
    if _XLS_URL.search(url):
        got = _xlsx_payload(url, n)
        if got:
            return got

    # 4) 公告 / 财报大多是 PDF：网址看着像 PDF 就先按 PDF 读，读不出来再走网页流程
    if _PDF_URL.search(url):
        try:
            pdf = _pdf_text(url, n)
        except Blocked as e:
            return _blocked_payload(e.status, "该页面被站点拒绝直连（需要登录 / 反爬）")
        if pdf is not None:
            return _pdf_payload(url, pdf, n)

    render_site = any(h in _host(url) for h in _RENDER_HOSTS)

    # 5) 抖音等纯 JS 挑战站点：直接走无头渲染
    if render_site:
        mobile_flag = "m.weibo.cn" in _host(url)
        try:
            from .search.browser import available as _bav, render as _brender
        except Exception:
            _bav, _brender = (lambda: False), None
        if _bav():
            html = _brender(url, mobile=mobile_flag)
            if html:
                if "douyin.com" in _host(url):
                    from .search.douyin import profile_payload
                    prof = profile_payload(url, html)
                    if prof:
                        return json.dumps(prof, ensure_ascii=False)
                page = extract_html(html)
                page["images"] = extract_images(html, url)
                page["links"] = extract_links(html, url)
                if len(page.get("text") or "") >= 40 and not _looks_like_wall(page.get("text") or ""):
                    payload = _build_payload(url, page, n, find, ocr, rendered=True)
                    if "weibo" in _host(url) and "/search" in url:
                        mids, seen_m = [], set()
                        for m in re.finditer(r'/(?:status|detail)/(\d{12,})', html or ""):
                            mid = m.group(1)
                            if mid not in seen_m:
                                seen_m.add(mid)
                                mids.append(mid)
                        if mids:
                            payload["related_posts"] = [wb_status_url(x) for x in mids[:6]]
                            payload["note"] = ("站内搜索混有不同年份的帖子；related_posts 是页面里的微博链接，"
                                               "核对方便：抓其中一条会返回 published（发帖日期）。")
                    return json.dumps(payload, ensure_ascii=False)

    page = fetch_page(url, timeout=10)
    if not page:
        # 精读抓不到时退回原始做法，宁可给噪声也不要直接失败
        try:
            r = _get_any(url, timeout=10)
            r.raise_for_status()
            if not r.encoding or r.encoding.lower() == "iso-8859-1":
                r.encoding = r.apparent_encoding
            page = extract_html(r.text)
            page["images"] = extract_images(r.text, url)
            page["links"] = extract_links(r.text, url)
            if _looks_like_wall(page.get("text") or ""):
                # 登录/验证页：试试无头渲染
                got = _render_page(url, mobile=("m.weibo.cn" in _host(url)))
                if got:
                    return json.dumps(_build_payload(url, got, n, find, ocr, rendered=True),
                                      ensure_ascii=False)
                return _blocked_payload(200, "该页面返回的是登录/验证页，不是正文")
            if _looks_binary(page.get("text") or ""):
                # 其实是 PDF / 图片被当成网页解了：再按 PDF 试一次
                pdf = _pdf_text(url, n)
                if pdf is not None:
                    return _pdf_payload(url, pdf, n)
                return json.dumps({
                    "ok": False,
                    "error": "该地址返回的是二进制文件（PDF / 图片），提取不到文字",
                    "hint": "换这个内容的 HTML 版页面，或换成另一个来源",
                }, ensure_ascii=False)
            return json.dumps(_build_payload(url, page, n, find, ocr), ensure_ascii=False)
        except Blocked as e:
            return _blocked_payload(e.status, "该页面被站点拒绝直连（需要登录 / 反爬）")
        except Exception as e:
            # 连接层失败（站点连不上/被墙）：别再去试 PDF 抓取（那次请求同样会卡 25s）
            conn_fail = (isinstance(e, (requests.ConnectionError, requests.Timeout))
                         or isinstance(e.__cause__, (requests.ConnectionError, requests.Timeout))
                         or "连不上" in str(e))
            if conn_fail:
                got = _proxy_payload(url, n, find, ocr)
                if got:
                    _mark_dead_host(url)
                    return got
                _mark_dead_host(url)
                return json.dumps({
                    "ok": False,
                    "error": f"抓取失败: 站点在当前网络连不上，代理也取不到（{type(e).__name__}）",
                    "hint": "不要重试该域名，改用 web_search 或其它能打开的来源",
                }, ensure_ascii=False)
            # 有些公告地址不带 .pdf 后缀，最后再按 PDF 试一次
            try:
                pdf = _pdf_text(url, n)
            except Exception:
                pdf = None
            if pdf:
                return _pdf_payload(url, pdf, n)
            return json.dumps({"ok": False, "error": f"抓取失败: {type(e).__name__}: {e}"},
                              ensure_ascii=False)

    text = page.get("text") or ""
    if _looks_like_wall(text):
        # 200 但正文是登录墙：先试无头渲染拿真实内容
        got = _render_page(url, mobile=("m.weibo.cn" in _host(url)))
        if got:
            return json.dumps(_build_payload(url, got, n, find, ocr, rendered=True),
                              ensure_ascii=False)
        return _blocked_payload(200, "该页面返回的是登录/验证页，不是正文")
    return json.dumps(_build_payload(url, page, n, find, ocr), ensure_ascii=False)


SCHEMA = {
    "type": "function",
    "function": {
        "name": "web_fetch",
        "description": (
            "打开指定网页并提取正文文字（自动去广告/导航，只留文章主体）。"
            "**也支持 PDF 与图片**：财报、公告、白皮书给网址就返回正文文字，不要因为链接是 .pdf 就跳过；"
            "图片 URL（.jpg/.png…）会直接 OCR 返回图中文字。"
            "**YouTube 频道网址（youtube.com/@handle/videos 或 /channel/UC…）** 会返回按播放量从高到低排序的视频列表"
            "（source=viewstats，字段 videos/top_video）；**Dove's Guide（dove.cccbr.org.uk）** 的 /tower/<id> 会附带"
            "完整更新日志 updates，/towers?text=<关键词> 可直接站内搜塔，/updates.php?tower=<id> 返回日志行。"
            "**页面里的表格会单独放在返回的 `tables` 字段**（每行 `科目 | 数值1 | 数值2`）。"
            "扩展参数："
            "find=关键词（长文只回关键词周围的上下文原句，用来在几万字博客里定位某个数字/句子）；"
            "count_from/count_to=YYYY-MM-DD（列表/栏目页自动翻页，统计该日期区间内的条目数并返回 count 与逐条清单）；"
            "ocr=true（把页面正文配图做 OCR，榜单/海报/截图里的文字放 image_text）；"
            "返回里 `images` 是页面配图地址（按可能性排序，已升到 large 尺寸）。"
            "当已有 URL 想读全文，或搜索返回的 key_points 仍不够回答时使用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "完整网址，以 http:// 或 https:// 开头"},
                "max_chars": {"type": "integer", "description": "最多返回多少字，默认 8000"},
                "find": {"type": "string", "description": "关键词（逗号分隔可多个）：只返回原文中出现位置前后的上下文片段，放在 matches 字段"},
                "count_from": {"type": "string", "description": "列表页区间统计起始日 YYYY-MM-DD；与 count_to 同传时启用自动翻页计数"},
                "count_to": {"type": "string", "description": "列表页区间统计结束日 YYYY-MM-DD（含首尾）"},
                "ocr": {"type": "boolean", "description": "true = 对页面配置图做 OCR（识别图中文字到 image_text）；图片 URL 默认就会 OCR"},
            },
            "required": ["url"],
        },
    },
}
