# -*- coding: utf-8 -*-
"""YouTube 频道视频列表（按播放量/最新排序）。

YouTube 本体在本机网络下不可直连（DNS 污染 + 代理超时），但第三方统计站
Viewstats 的公开 API 仍可用：它抓取 YouTube 公开频道数据，提供按播放量
（orderBy=mostPopular）、发布时间等排序的视频列表。接口响应是 AES-GCM
加密的 octet-stream，密钥/IV 来自其前端公开 bundle（见下），用公开的
默认 Bearer token 即可匿名调用——不涉及任何账号凭据。

对外只暴露：
- parse_channel_url(url) -> "UC..." / "@handle" / None
- channel_videos(channel, limit=12, order_by="mostPopular", shorts="lf")
"""

import base64
import json
import re

import requests

_API = "https://api.viewstats.com"
# 前端 bundle 里的公开默认 token（没有 VS_AUTH cookie 时前端自己发的就是它）
_TOKEN = ("32ev9m0qggn227ng1rgpbv5j8qllas8uleujji3499g9had6oj7f0ltnvrgi00cq")
# 前端模块 60560：两个 base64(JSON 数字数组)，&0xFF 后分别是 16 字节 IV 与 32 字节 key
_IV_B64 = ("Wzk3LCAxMDksIC0xMDAsIC05MCwgMTIyLCAtMTI0LCAxMSwgLTY5LCAtNDIsIDExNSwgLTU4LCAtNjcs"
           "IDQzLCAtNzUsIDMxLCA3NF0=")
_KEY_B64 = ("Wy0zLCAtMTEyLCAxNSwgLTEyNCwgLTcxLCAzMywgLTg0LCAxMDksIDU3LCAtMTI3LCAxMDcsIC00Niwg"
            "MTIyLCA0OCwgODIsIC0xMjYsIDQ3LCA3NiwgLTEyNywgNjUsIDc1LCAxMTMsIC0xMjEsIDg5LCAt"
            "NzEsIDUwLCAtODMsIDg2LCA5MiwgLTQ2LCA0OSwgNTZd")

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _decode_const(s):
    raw = json.loads(base64.b64decode(s).decode("utf-8"))
    return bytes(int(v) & 0xFF for v in raw)


def _decrypt(body):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key, iv = _decode_const(_KEY_B64), _decode_const(_IV_B64)
    return AESGCM(key).decrypt(iv, body, None)


def _channel_path(channel):
    c = str(channel or "").strip().rstrip("/")
    if not c:
        return None
    if re.match(r"^UC[\w-]{10,}$", c):
        return c
    c = c.split("/")[0].lstrip("@")
    if not c:
        return None
    return "@" + c


def parse_channel_url(url):
    """从 youtube.com / viewstats.com 的频道 URL 里取频道标识（@handle 或 UC… 频道 ID）。"""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(str(url).strip())
    except Exception:
        return None
    host = parts.netloc.lower()
    if not (host.endswith("youtube.com") or host.endswith("viewstats.com")):
        return None
    path = parts.path or ""
    m = re.search(r"/channel/(UC[\w-]{10,})", path)
    if m:
        return m.group(1)
    m = re.search(r"/@([^/?#]+)", path)
    if m:
        return "@" + m.group(1)
    m = re.search(r"/(?:c|user)/([^/?#]+)", path)
    if m and host.endswith("youtube.com"):
        return "@" + m.group(1)
    return None


def _fmt_duration(sec):
    try:
        s = int(sec)
    except (TypeError, ValueError):
        return ""
    h, rem = divmod(s, 3600)
    m, ss = divmod(rem, 60)
    return ("%d:%02d:%02d" % (h, m, ss)) if h else ("%d:%02d" % (m, ss))


def _date_only(s):
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(s or ""))
    return m.group(1) if m else ""


def channel_videos(channel, limit=12, order_by="mostPopular", shorts="lf", timeout=15):
    """按 order_by（mostPopular=播放量从高到低 / newest=最新）取频道视频。

    返回 {"channel_id","channel_name","videos":[{rank,id,title,view_count,like_count,
    comment_count,upload_date,duration,url}]}；接口不可用/解密失败时抛异常。
    """
    path = _channel_path(channel)
    if not path:
        raise ValueError("无法识别的频道: %r" % (channel,))
    headers = {
        "Authorization": "Bearer " + _TOKEN,
        "Origin": "https://www.viewstats.com",
        "Referer": "https://www.viewstats.com/",
        "User-Agent": _UA,
        "Accept": "*/*",
    }
    r = requests.get(
        "%s/channels/%s/videos" % (_API, path),
        params={"orderBy": order_by, "limit": int(limit), "type": shorts, "offset": 0},
        headers=headers, timeout=timeout,
    )
    if r.status_code != 200:
        raise requests.RequestException("viewstats HTTP %s" % r.status_code)
    ctype = (r.headers.get("Content-Type") or "").lower()
    if "json" in ctype:
        data = r.json()
    else:
        data = json.loads(_decrypt(r.content).decode("utf-8"))
    items = data.get("data") or []
    videos, cid, cname = [], "", ""
    for i, it in enumerate(items, 1):
        vid = str(it.get("id") or "")
        cid = cid or str(it.get("channelId") or "")
        cname = cname or str(it.get("channelName") or "")
        if not vid:
            continue
        videos.append({
            "rank": i,
            "id": vid,
            "title": str(it.get("title") or ""),
            "view_count": it.get("viewCount"),
            "like_count": it.get("likeCount"),
            "comment_count": it.get("commentCount"),
            "upload_date": _date_only(it.get("uploadDate")),
            "duration": _fmt_duration(it.get("duration")),
            "url": "https://www.youtube.com/watch?v=" + vid,
        })
    return {"channel_id": cid, "channel_name": cname, "videos": videos}
