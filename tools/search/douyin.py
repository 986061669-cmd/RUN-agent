# -*- coding: utf-8 -*-
"""抖音个人主页的结构化字段提取。

抖音网页版是 JS 挑战 + 渲染后才有的 __pace_f / ROUTER_DATA，但渲染后的 DOM 里
内嵌了用户对象的 JSON（nickname / uniqueId / followerCount / totalFavorited /
ipLocation / age / province / city 等）。直接正则抽出来比让模型读 2000 字导航文本可靠。
"""
import re

from .textutil import clean

_STR_KEYS = ("nickname", "uniqueId", "ipLocation")
_NUM_KEYS = ("followerCount", "mplatformFollowersCount", "totalFavorited",
             "followingCount", "awemeCount", "age")


def _unesc(html):
    return (html or "").replace('\\"', '"')


def parse_profile(html):
    """从渲染后的抖音主页 HTML 里抽资料字段；抽不到 nickname 返回 None。"""
    raw = html or ""
    t = _unesc(raw)
    out = {}
    for k in _STR_KEYS:
        m = re.search(r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)"' % k, t)
        if m:
            out[k] = clean(m.group(1))
    if not out.get("nickname"):
        m = re.search(r'\\"nickname\\":\\"(.*?)\\"', raw)
        if not m:
            return None
        out["nickname"] = clean(m.group(1))
    if "ipLocation" not in out:
        m = re.search(r'\\"ipLocation\\":\\"(.*?)\\"', raw)
        if m:
            out["ipLocation"] = clean(m.group(1))
    for k in _NUM_KEYS:
        m = re.search(r'"%s"\s*:\s*(-?\d+)' % k, t)
        if m:
            out[k] = int(m.group(1))
    if "signature" not in out:
        m = re.search(r'\\"signature\\":\\"(.*?)\\",\\"', raw, re.S)
        if not m:
            m = re.search(r'"signature"\s*:\s*"((?:[^"\\]|\\.)*)"', t)
        if m:
            out["signature"] = clean(m.group(1).replace("\\n", " "))
    for k in ("province", "city", "district"):
        m = re.search(r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)"' % k, t)
        if m:
            out[k] = clean(m.group(1))
    return out


def _clean_ip(v):
    s = re.sub(r"^IP属地\s*[:：]\s*", "", str(v or "")).strip()
    if not s or "$" in s or s.lower() in ("undefined", "null", "none"):
        return ""
    return s


def profile_payload(url, html):
    p = parse_profile(html)
    if not p:
        return None
    lines = [
        "抖音用户：%s" % p.get("nickname", ""),
        "抖音号：%s" % (p.get("uniqueId") or "（未显示）"),
        "粉丝：%s" % (p.get("mplatformFollowersCount") or p.get("followerCount") or "未显示"),
        "获赞：%s" % p.get("totalFavorited", "未显示"),
        "IP属地：%s" % (_clean_ip(p.get("ipLocation")) or "未显示"),
    ]
    age = p.get("age")
    if isinstance(age, int) and age > 0:
        lines.append("年龄：%s岁" % age)
    else:
        lines.append("年龄：主页未标注/未填写（接口返回 age=%s）" % age)
    prov, city = p.get("province") or "", p.get("city") or ""
    loc = " ".join(x for x in (prov, city) if x)
    if loc:
        lines.append("所在地：%s" % loc)
    else:
        lines.append("所在地：主页未标注/未填写（接口返回 province='' city=''）")
    if p.get("signature"):
        lines.append("简介：%s" % p["signature"])
    return {
        "ok": True, "type": "douyin_profile", "url": url,
        "title": "抖音用户 %s 的主页资料" % p.get("nickname", ""),
        "content": "\n".join(lines),
        "truncated": False,
        "profile": p,
    }
