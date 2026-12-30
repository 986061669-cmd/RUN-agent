# -*- coding: utf-8 -*-
"""微博公开内容的匿名入口。

weibo.com 主站与 m.weibo.cn 接口都要登录，但还有两条匿名可走的路：
1. 新浪「媒体主页」镜像 http://www.sina.cn/media/<uid>：静态 HTML，列出该账号最近 100 条
   微博（正文摘要 + 时间 + /news/detail/<id>.html 详情链接），不需要 cookie；
2. m.weibo.cn 的 status 页与搜索页由访客流程在浏览器里自动完成——交给无头浏览器渲染
   就能读到正文与配图地址（`/status/<mid>`、`/search?containerid=100103type=1&q=关键词`）。
"""
import re
from urllib.parse import quote, urlsplit

import requests

from .textutil import HEADERS, clean, make_soup

MOBILE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                   "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"),
    "Accept-Language": "zh-CN,zh;q=0.9",
}

MEDIA_URL = "http://www.sina.cn/media/%s"

_PROFILE_PATTERNS = (
    re.compile(r"^https?://(?:www\.)?weibo\.com/u/(\d+)"),
    re.compile(r"^https?://(?:www\.)?weibo\.com/p/100505(\d+)/"),
    re.compile(r"^https?://(?:www\.)?weibo\.com/(\d+)(?:/home)?/?$"),
    re.compile(r"^https?://m\.weibo\.cn/u/(\d+)"),
    re.compile(r"^https?://(?:www\.)?weibo\.cn/u/(\d+)"),
)

_STATUS_PATTERNS = (
    re.compile(r"^https?://m\.weibo\.cn/(?:status|detail)/([A-Za-z0-9]+)"),
    re.compile(r"^https?://(?:www\.)?weibo\.com/\d+/([A-Za-z0-9]{6,})(?:\?|$)"),
    re.compile(r"^https?://(?:www\.)?weibo\.com/detail/([A-Za-z0-9]+)"),
)


def profile_uid(url):
    """微博个人主页 URL → uid；不是个人主页返回 None。"""
    u = str(url or "").split("#")[0]
    for pat in _PROFILE_PATTERNS:
        m = pat.match(u)
        if m:
            uid = m.group(1)
            # weibo.com/<uid>/<mid> 是单条微博，不是主页
            rest = u[m.end():].strip("/")
            if rest and not rest.startswith(("home", "?")):
                return None
            return uid
    return None


def status_mid(url):
    """微博单条微博 URL → mid（给 m.weibo.cn/status/<mid> 用）；不是返回 None。"""
    u = str(url or "").strip()
    for pat in _STATUS_PATTERNS:
        m = pat.match(u)
        if m:
            mid = m.group(1)
            if mid in ("home", "profile", "u"):
                return None
            return mid
    return None


def status_url(mid):
    return "https://m.weibo.cn/status/%s" % mid


def search_url(keyword):
    """微博移动端站内搜索页（浏览器渲染后可读）。"""
    return "https://m.weibo.cn/search?containerid=100103type%3D1%26q%3D" + quote(str(keyword))


def upgrade_img(url):
    """微博图片把 orj360 / mw690 / thumbnail 这类缩略尺寸换成 large，OCR 才看得清。"""
    u = str(url or "")
    if "sinaimg.cn" not in u:
        return u
    u = re.sub(r"/(orj360|orj480|mw690|mw1024|mw2000|thumbnail|small|bmiddle|square|thumb\d*|crop\.[^/]+)/",
               "/large/", u)
    return u


def media_posts(uid, timeout=12, limit=100):
    """抓新浪媒体镜像页，返回 (posts, error)。posts: [{date, text, link}]，时间倒序。"""
    url = MEDIA_URL % uid
    try:
        r = requests.get(url, headers={**HEADERS, **{"User-Agent": MOBILE_HEADERS["User-Agent"]}},
                         timeout=timeout)
        if r.status_code >= 400:
            return None, "镜像页返回 HTTP %s" % r.status_code
        r.encoding = r.encoding or "utf-8"
        soup = make_soup(r.text)
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, e)
    posts, seen = [], set()
    for a in soup.select("a.post-link"):
        href = a.get("href") or ""
        if href in seen:
            continue
        art = a.find("article") or a
        uname = art.select_one(".uname")
        tm = art.select_one(".time")
        txt = art.select_one(".post-text")
        if not tm:
            continue
        raw_time = clean(tm.get_text(" ", strip=True))
        m = re.match(r"(20\d{2}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?)", raw_time)
        date = m.group(1) if m else raw_time[:16]
        link = ("http://www.sina.cn" + href) if href.startswith("/") else href
        seen.add(href)
        posts.append({
            "date": date,
            "author": clean(uname.get_text(" ", strip=True)) if uname else "",
            "text": clean(txt.get_text(" ", strip=True))[:240] if txt else "",
            "link": link,
        })
        if len(posts) >= limit:
            break
    if not posts:
        return None, "镜像页里没有解析到微博列表"
    return posts, ""


def host_of(url):
    try:
        return urlsplit(str(url)).netloc.lower()
    except Exception:
        return ""
