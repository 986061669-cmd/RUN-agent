# -*- coding: utf-8 -*-
"""知乎用户数据层：登录墙站点的「公开数据接口」补充层。

知乎的个人主页、回答页对未登录请求一律 403 / need_login，普通抓取拿不到正文；
但它的公开成员接口 `/api/v4/members/<url_token>` 对普通浏览器 UA 仍然返回 JSON，
里面就有 answer_count（回答数）、follower_count（粉丝数）、headline（签名）等字段。

真正的难点是「名字 → url_token」：
  * 直接按名字拼 URL 猜会撞上同名/近似名账号（实测 zhao-ling-77 是个叫「赵灵」的号）；
  * 所以先从搜索引擎收录的 `/people/<token>` 链接里取候选，再拿成员接口核对姓名，
    姓名一致才采信。
成员接口只给实时值、没有历史快照：答案里必须把抓取时间（as_of）一起写出来。
"""
import re
import time

import requests

from .cache import SEARCH_CACHE, TTL_BAIKE
from .textutil import HEADERS, clean

MEMBER_API = "https://www.zhihu.com/api/v4/members/%s"
BAIDU = "https://www.baidu.com/s"
_MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1")

_PEOPLE_RE = re.compile(r"zhihu\.com/people/([A-Za-z0-9_%\-]+)", re.I)
_TOKEN_BAD = {"people", "org", "about", "followers", "following", "answers", "asks"}

# 命中这些词才去查知乎用户资料：避免每道题都多花一次检索
_SITE_WORDS = ("知乎", "zhihu", "知呼")
_STAT_WORDS = ("回答数", "回答", "粉丝", "关注", "获赞", "赞同", "主页", "账号", "帐号",
               "大v", "大V", "大Ｖ", "用户", "答主", "博主")

# 从句子里剥掉的噪音（站点名/统计词/疑问词/日期），剩下的连续中文/英文串当候选姓名
_NOISE = (
    "知乎大v", "知乎大V", "知乎大Ｖ", "知乎答主", "知乎用户", "知乎账号", "知乎帐号", "知乎博主",
    "知乎", "zhihu", "知呼", "大v", "大V", "大Ｖ", "答主", "博主", "用户", "账号", "帐号",
    "回答了多少个问题", "回答了多少问题", "回答了多少", "回答多少个问题", "回答多少个", "回答个数",
    "回答数", "回答总数", "回答", "答案数", "问题数", "问题", "个数", "共计", "总共", "累计", "一共",
    "粉丝数", "粉丝量", "粉丝", "关注数", "关注量", "关注", "获赞数", "获赞", "赞同数", "赞同",
    "个人主页", "主页", "资料", "截止到", "截止至", "截止", "截至", "目前为止", "目前", "现在",
    "是多少", "是多少个", "多少个", "多少", "几个", "请问", "帮我", "查一下", "查查", "这位", "这个",
    "的", "了", "吗", "呢", "啊", "呀", "吧", "和", "与",
)
_DATE_RE = re.compile(r"20\d{2}\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?)?|\d+\s*[月日号]|\d+")
_SPLIT_RE = re.compile(r"[^\w\u4e00-\u9fff]+")


def wants_profile(query):
    """判断这句话是不是在问某个知乎用户的统计数字（回答数/粉丝数/主页……）。"""
    q = query or ""
    ql = q.lower()
    site = any(w.lower() in ql for w in _SITE_WORDS)
    stat = any(w in q for w in _STAT_WORDS)
    return site and stat


def name_candidates(query, limit=3):
    """从问句里剥出可能的人名：去掉站点名、统计词、日期与标点，剩余长串按出现顺序取前几个。"""
    q = _DATE_RE.sub(" ", query or "")
    for w in sorted(_NOISE, key=len, reverse=True):
        q = q.replace(w, " ")
    out = []
    for tok in _SPLIT_RE.split(q):
        tok = tok.strip()
        if len(tok) < 2:
            continue
        if tok not in out:
            out.append(tok)
    return out[:limit]


def tokens_from_html(html_text):
    """从搜索结果页里抽知乎 /people/<token> 候选（保持原大小写，去重）。"""
    toks = []
    for m in _PEOPLE_RE.finditer(html_text or ""):
        t = m.group(1)
        if t.lower() in _TOKEN_BAD or t in toks:
            continue
        toks.append(t)
    return toks


def member_by_token(token, timeout=6):
    """查公开成员接口；token 不存在或接口变动时返回 None。"""
    if not token:
        return None
    try:
        r = requests.get(MEMBER_API % token, params={"include": "answer_count,follower_count,headline"},
                         headers=HEADERS, timeout=timeout)
        if r.status_code != 200:
            return None
        d = r.json()
    except Exception:
        return None
    if not isinstance(d, dict) or d.get("error") or not d.get("name"):
        return None
    return d


def _search_tokens(name, timeout=6):
    """用百度移动端结果找 /people/<token>（对站内页收录最全）。"""
    for q in ("site:zhihu.com/people %s" % name, "%s 知乎" % name):
        try:
            r = requests.get(BAIDU, params={"wd": q},
                             headers={"User-Agent": _MOBILE_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
                             timeout=timeout)
            toks = tokens_from_html(r.text)
        except Exception:
            toks = []
        if toks:
            return toks
    return []


def resolve(name, timeout=6):
    """姓名 → 已验证的知乎成员资料（成员接口 name 字段必须与姓名一致）。"""
    name = clean(name or "")
    if not name:
        return None
    for tok in _search_tokens(name, timeout=timeout):
        d = member_by_token(tok, timeout=timeout)
        if d and clean(str(d.get("name") or "")) == name:
            return d
    return None


def profile_payload(d, source_url=""):
    """统一格式化为可塞进 JSON 的档案对象。counts 是抓取时刻的实时值。"""
    if not d:
        return None
    token = d.get("url_token") or ""
    return {
        "name": clean(str(d.get("name") or "")),
        "url_token": token,
        "answer_count": d.get("answer_count"),
        "follower_count": d.get("follower_count"),
        "headline": clean(str(d.get("headline") or ""))[:80],
        "url": source_url or ("https://www.zhihu.com/people/%s" % token),
        "api": MEMBER_API % token,
        "as_of": time.strftime("%Y-%m-%d %H:%M"),
        "note": "来自知乎公开成员接口的实时数值；接口不提供历史快照，"
                "若题目指定了过去某一天，只能说「截至抓取时刻」并以 as_of 为准。",
    }


def lookup(query):
    """问句触发的知乎资料查询：找不到返回 None。"""
    if not wants_profile(query):
        return None
    key = "zhihu|" + query
    hit = SEARCH_CACHE.get(key)
    if hit is not None:
        return hit or None
    result = None
    for name in name_candidates(query):
        d = resolve(name)
        if d:
            result = profile_payload(d)
            break
    SEARCH_CACHE.set(key, result or {}, TTL_BAIKE)
    return result
