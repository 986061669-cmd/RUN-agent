# -*- coding: utf-8 -*-
"""检索层通用工具：HTML 解析、中文切分、相关度、日期抽取、URL 规范化。

单独成模块的原因：这些函数被引擎、排序、精读三层反复用到，
放在一起才不会出现"两处各写一份、阈值不一致"的问题。
"""
import html
import re
from datetime import datetime, timedelta
from urllib.parse import urlparse

from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# 有的机器装不了 lxml（Windows 上需要编译好的 wheel），
# 这里统一走"能装就用、装不上退回标准库"，避免整个引擎因为解析器缺失而静默失效。
_PARSERS = ("lxml", "html.parser")


def make_soup(html, features=None):
    """解析 HTML，兼容 lxml 缺失的环境。"""
    if features:
        try:
            return BeautifulSoup(html, features)
        except Exception:
            pass
    for f in _PARSERS:
        try:
            return BeautifulSoup(html, f)
        except Exception:
            continue
    return BeautifulSoup(html or "", "html.parser")


def clean(text):
    if not text:
        return ""
    text = html.unescape(str(text))            # &quot; &amp; 这类实体先还原，否则摘要没法读
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def strip_tags(html):
    return clean(re.sub(r"<[^>]+>", " ", html or ""))


# 虚词：切 2-gram 时会把"美的""的带"这类跨词噪音切出来，含这些字的 gram 直接丢掉
FUNC_CHARS = set("的了是在和与及就都也被把给让对从到而并等这那么吗呢吧啊呀啥我你他她它们有会能要个还又很太")


def grams(text):
    """中文按 2-gram、英文/数字按整词切分，用于相关度打分。

    数字必须先单独切出来：否则"2026年最新的热梗"会被切成 20/02/26 这类碎片，
    任何带 2026 的无关标题都能命中，评测里就出现过"佛山电梯供应商"混进热梗结果。
    """
    norm = re.sub(r"[^\w\u4e00-\u9fff]+", " ", (text or "").lower())
    norm = re.sub(r"(\d+)", r" \1 ", norm)
    out = set()
    for seg in norm.split():
        if re.fullmatch(r"\d+", seg):
            if len(seg) >= 2:
                out.add(seg)
            continue
        if re.search(r"[\u4e00-\u9fff]", seg):
            if len(seg) == 1:
                out.add(seg)
            for i in range(len(seg) - 1):
                g = seg[i:i + 2]
                if not (set(g) & FUNC_CHARS):
                    out.add(g)
        elif len(seg) > 1:
            out.add(seg)
    return out


def overlap(query_grams, text_grams):
    """查询词被覆盖的比例（召回导向）。"""
    if not query_grams:
        return 1.0
    return len(query_grams & text_grams) / len(query_grams)


def han_count(text):
    return len(re.findall(r"[\u4e00-\u9fff]", text or ""))


def is_chinese(query):
    """中英混排（"workbuddy 1000 积分 等于多少"）本质还是中文题。

    只按比例判会把它推给 Bing，而 Bing 对这种问题基本没有中文结果。
    """
    han = han_count(query)
    return han >= 3 and han >= len(query) * 0.15


def norm_url(url):
    """URL 规范化：去掉追踪参数、片段、末尾斜杠，用于跨引擎去重。"""
    if not url:
        return ""
    try:
        p = urlparse(url)
    except Exception:
        return url
    keep = []
    for kv in p.query.split("&"):
        if not kv:
            continue
        k = kv.split("=", 1)[0].lower()
        if k.startswith(("utm_", "spm", "from", "share", "ref", "scene", "click")):
            continue
        keep.append(kv)
    host = p.netloc.lower().replace("www.", "").replace("m.", "")
    path = p.path.rstrip("/") or "/"
    # 只作为去重用的"规范键"，协议无关：同一条新闻在不同源经常是 http/https 混用
    return (host + path + ("?" + "&".join(keep) if keep else "")).lower()


_CN_NUM = {"一": 1, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
           "八": 8, "九": 9, "十": 10, "半": 0.5}

_REL_DATE = re.compile(
    r"(\d+)\s*(秒|分钟|分|小时|天|周|个月|月)前|(昨天|前天|今天|刚刚|今日|本周|上周|本月|今年|去年)"
)
_ABS_DATE = re.compile(
    r"(20\d{2})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})"
)


def extract_date(text, now=None):
    """从标题/摘要里抽日期，返回 (显示字符串, 距今天数)；抽不到返回 ("", None)。

    搜索引擎结果里日期形式很杂：'3小时前'、'昨天'、'2026-12-01'、'2026年12月1日'。
    统一换算成"距今天数"，排序时才能把新内容顶上来。
    """
    now = now or datetime.now()
    text = text or ""

    m = _REL_DATE.search(text)
    if m:
        if m.group(1):
            n = int(m.group(1))
            unit = m.group(2)
            if unit in ("秒", "分钟", "分"):
                days = 0.0
            elif unit == "小时":
                days = n / 24.0
            elif unit == "天":
                days = float(n)
            elif unit == "周":
                days = n * 7.0
            else:
                days = n * 30.0
            return m.group(0), days
        word = m.group(3)
        table = {"刚刚": 0, "今天": 0, "今日": 0, "昨天": 1, "前天": 2,
                 "本周": 3, "上周": 7, "本月": 15, "今年": 180, "去年": 400}
        return word, float(table.get(word, 30))

    m = _ABS_DATE.search(text)
    if m:
        try:
            d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            days = (now - d).total_seconds() / 86400.0
            if -1 <= days <= 4000:
                return d.strftime("%Y-%m-%d"), max(days, 0.0)
        except ValueError:
            pass
    return "", None


def freshness(days):
    """距今天数 -> 0~1 的新鲜度权重（半衰期 7 天）。"""
    if days is None:
        return 0.5
    if days <= 0:
        return 1.0
    return 0.5 ** (days / 7.0)


def title_similar(a, b):
    """两条结果是否在讲同一件事（标题 2-gram Jaccard）。"""
    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def truncate(text, n):
    text = clean(text)
    return text if len(text) <= n else text[:n] + "…"
