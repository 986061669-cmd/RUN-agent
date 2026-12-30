# -*- coding: utf-8 -*-
"""通讯社原文层：公司业绩 / 财报类问题，直接查通讯社（PR Newswire）的电头稿。

为什么需要这一层：
  新闻摘要和二手报道通常只写营收、净利这几个大数；"上市开支 / 行政开支 /
  股份支付 / 研发费用"这类明细科目只出现在业绩公告原文的表格里。通用搜索
  引擎对通讯社英文电头稿收录很差，中文站又多是删节改写，模型搜半天只能得到
  "报道里没写" → 误判成"未披露"。
  这里按「公司名 + 报告类型（中期 / 年度 / 季度）」直接查通讯社的站内检索，
  把原文页作为独立候选交给精读层（正文表格行会被抽成 `科目 | 本期 | 上期`）。

只在两类线索同时出现时启用：
  1) 问句里有拉丁字母的公司 / 产品专名（MiniMax、TSMC、NVIDIA…）；
  2) 问句带财报类词（业绩 / 财报 / 年报 / interim / results…）或科目类词
     （营收 / 净利 / 开支 / 费用 / 毛利…）。
泛问题、人物题、热梗题不会触发，不增加它们的耗时。
"""
import re
from datetime import datetime

import requests

from .textutil import HEADERS, clean, make_soup

# 财报 / 公告类意图
REPORT_WORDS = (
    "业绩", "業績", "财报", "財報", "年报", "年報", "中报", "中報", "半年报", "半年報",
    "季报", "季報", "季度", "中期", "全年", "年度", "业绩会", "業績會", "业绩公告",
    "公告", "招股", "盈利预告", "盈利預告",
    "earnings", "financial results", "interim results", "annual results",
    "quarterly results", "results announcement", "half-year", "full year",
)

# 报表科目 / 指标类意图
METRIC_WORDS = (
    "营收", "營收", "收入", "净利", "淨利", "净利润", "淨利潤", "利润", "利潤", "毛利",
    "毛利率", "开支", "開支", "费用", "費用", "成本", "亏损", "虧損", "现金", "現金",
    "现金流", "資產", "资产", "负债", "負債", "每股", "分红", "派息", "股息", "募资",
    "募資", "市值", "增速", "同比",
    "revenue", "profit", "expenses", "expense", "listing expenses", "gross margin",
    "net loss", "net profit", "cash flow", "dividend",
)

# 报告类型 -> 通讯社标题里常用的英文写法
_PHRASES = (
    (("中期", "半年", "中报", "中報", "interim", "half", "h1", "1h"), "interim results"),
    (("年度", "年报", "年報", "全年", "annual", "full year", "fy", "fiscal year"), "annual results"),
    (("季度", "季报", "季報", "quarter", "q1", "q2", "q3", "q4"), "quarterly results"),
)
_DEFAULT_PHRASE = "financial results"

# 标题里出现这些词才算"业绩发布稿"（而不是公司其他新闻）
_RESULTY = ("result", "financial", "interim", "half", "annual", "quarter", "earning",
            "业绩", "業績", "财报", "財報", "年报", "年報", "中报", "中報")

# 业绩预告 / 电话会通知：标题带这些词但没有数字，不是我们要的原文
_NOTICE = ("to report", "to announce", "will report", "will announce", "to release",
           "schedules", "conference call", "to host", "预告", "將於", "将于")

# 太常见、不作为公司名的英文 token
_GENERIC = {
    "the", "and", "for", "with", "from", "that", "this", "what", "when", "where",
    "which", "who", "how", "why", "are", "was", "were", "has", "have", "had", "not",
    "but", "all", "can", "will", "its", "their", "about", "after", "before", "into",
    "over", "under", "more", "than", "then", "best", "top", "new", "review", "vs",
    "pro", "max", "mini", "plus", "app", "api", "ai", "ceo", "cfo", "ipo", "hkex",
    "ltd", "inc", "corp", "group", "company", "co", "plc", "llc", "sa", "ag",
    "annual", "interim", "quarterly", "results", "result", "financial", "report",
    "revenue", "profit", "loss", "expenses", "expense", "listing", "share", "shares",
    "market", "stock", "price", "quarter", "half", "year", "full", "first", "second",
    "third", "fourth", "h1", "h2", "q1", "q2", "q3", "q4", "fy",
    "gross", "margin", "net", "operating", "income", "sales", "cost", "assets",
    "liabilities", "equity", "cash", "dividend", "tax", "payment", "fair", "value",
    "per", "usd", "rmb", "cny", "hkd", "china", "hong", "kong", "etf", "data",
}

_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9&\-\.]{1,}")
_RELEASE_HREF = re.compile(r"(/news-releases/[A-Za-z0-9\-_%]+-\d{6,}\.html)")
_MONTHS = {m: i + 1 for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"))}


def latin_tokens(raw):
    """问句里的拉丁专名候选（去掉年份、通用词、单字母）。按出现顺序去重。"""
    out = []
    for m in _LATIN.finditer(raw or ""):
        t = m.group(0).strip(".-")
        if len(t) < 3 or re.fullmatch(r"(19|20)\d{2}", t):
            continue
        if t.lower() in _GENERIC:
            continue
        if t not in out:
            out.append(t)
    return out


def wants_wire(raw):
    """问句是否像"某公司的财报 / 某个科目金额"。"""
    q = raw or ""
    if not latin_tokens(q):
        return False
    low = q.lower()
    if any(w in low for w in REPORT_WORDS):
        return True
    return any(w in low for w in METRIC_WORDS)


def _phrase(raw):
    low = (raw or "").lower()
    for keys, phrase in _PHRASES:
        if any(k in low for k in keys):
            return phrase
    return _DEFAULT_PHRASE


def _parse_date(text):
    m = re.search(r"([A-Z][a-z]{2})\s+(\d{1,2}),\s*(20\d{2})", text or "")
    if not m:
        return ""
    mo = _MONTHS.get(m.group(1))
    if not mo:
        return ""
    try:
        return datetime(int(m.group(3)), mo, int(m.group(2))).strftime("%Y-%m-%d")
    except ValueError:
        return ""


# 常见财报科目中英对照：港股 / 中概公司公告常用英文表格，问句却是中文科目名。
# 只用来在原文表格里"定位"对应行（不是答案来源，数值仍取自原文）。
GLOSSARY = {
    # 简体 + 繁体（港台公告常用繁体 / 英文）
    "上市开支": ("listing expense",),
    "上市開支": ("listing expense",),
    "上市费用": ("listing expense",),
    "上市費用": ("listing expense",),
    "行政开支": ("administrative expense",),
    "行政開支": ("administrative expense",),
    "管理费用": ("administrative expense",),
    "管理費用": ("administrative expense",),
    "研发开支": ("research and development",),
    "研發開支": ("research and development",),
    "研发费用": ("research and development",),
    "研發費用": ("research and development",),
    "研发投入": ("research and development",),
    "销售及分销开支": ("selling and distribution",),
    "銷售及分銷開支": ("selling and distribution",),
    "销售开支": ("selling",),
    "銷售開支": ("selling",),
    "销售费用": ("selling",),
    "销售費用": ("selling",),
    "营业成本": ("cost of sales",),
    "營業成本": ("cost of sales",),
    "销售成本": ("cost of sales",),
    "銷售成本": ("cost of sales",),
    "毛利": ("gross profit", "gross margin"),
    "毛利率": ("gross margin", "gross profit"),
    "营业收入": ("revenue",),
    "營業收入": ("revenue",),
    "营收": ("revenue",),
    "營收": ("revenue",),
    "收入": ("revenue",),
    "净利润": ("net profit", "profit for the period"),
    "淨利潤": ("net profit", "profit for the period"),
    "净亏损": ("net loss", "loss for the period"),
    "淨虧損": ("net loss", "loss for the period"),
    "净利": ("net profit", "profit for the period"),
    "淨利": ("net profit", "profit for the period"),
    "亏损": ("loss for the period", "net loss"),
    "虧損": ("loss for the period", "net loss"),
    "股份支付": ("share-based payment",),
    "以股份为基础的付款": ("share-based payment",),
    "以股份為基礎的付款": ("share-based payment",),
    "股权激励": ("share-based payment",),
    "公允价值": ("fair value",),
    "公允價值": ("fair value",),
    "财务成本": ("finance cost",),
    "財務成本": ("finance cost",),
    "融资成本": ("finance cost",),
    "融資成本": ("finance cost",),
    "所得税": ("income tax",),
    "所得稅": ("income tax",),
    "现金及现金等价物": ("cash and cash equivalents",),
    "現金及現金等價物": ("cash and cash equivalents",),
    "现金": ("cash",),
    "現金": ("cash",),
    "资产": ("assets",),
    "資產": ("assets",),
    "负债": ("liabilities",),
    "負債": ("liabilities",),
    "权益": ("equity",),
    "權益": ("equity",),
    "每股": ("per share",),
    "股息": ("dividend",),
    "分红": ("dividend",),
    "分紅": ("dividend",),
    "派息": ("dividend",),
    "资本开支": ("capital expenditure",),
    "資本開支": ("capital expenditure",),
    "经营现金流": ("operating activities", "operating cash flow"),
    "經營現金流": ("operating activities", "operating cash flow"),
}


def highlight(query, rows, limit=6):
    """按问句里的科目词，在原文表格行里找出对应的那一行（中英科目对照）。"""
    q = query or ""
    keys = []
    for zh, ens in GLOSSARY.items():
        if zh in q:
            keys.extend(ens)
    if not keys or not rows:
        return []
    low = [(r or "").lower() for r in rows]
    out = []
    for k in keys:
        for i, line in enumerate(low):
            if k in line and rows[i] not in out:
                out.append(rows[i])
                if len(out) >= limit:
                    return out
    return out


def _parse_list(html, limit=8):
    """通讯社搜索结果页 -> 统一候选结构。"""
    soup = make_soup(html)
    out, seen = [], set()
    for a in soup.select("a[href]"):
        href = str(a.get("href") or "")
        m = _RELEASE_HREF.search(href)
        if not m:
            continue
        url = "https://www.prnewswire.com" + m.group(1)
        if url in seen:
            continue
        title = clean(a.get_text(" ", strip=True))
        if len(title) < 8:
            continue
        seen.add(url)
        card = a.find_parent(["div", "li"]) or a
        ct = clean(card.get_text(" ", strip=True))
        date = _parse_date(ct)
        snip = ct
        if "ET " in ct:
            snip = ct.split("ET ", 1)[1]
        if snip.startswith(title):
            snip = snip[len(title):].strip()
        out.append({
            "title": title[:120],
            "url": url,
            "snippet": snip[:300],
            "source": "prwire",
            "date": date,
            "primary": True,
        })
        if len(out) >= limit:
            break
    return out


def _relevant(items, company):
    """只要"这家公司自己的业绩稿"：标题里既要有公司名，又要有业绩字样；
    "将于某日发布业绩 / 召开电话会"这类预告不算（没有数字）。"""
    co = (company or "").lower()
    keep = []
    for it in items:
        title = (it.get("title") or "").lower()
        if co and co not in title:
            continue
        if any(w in title for w in _NOTICE):
            continue
        if any(w in title for w in _RESULTY):
            keep.append(it)
    return keep


def lookup(raw, limit=2, timeout=8):
    """按公司名 + 报告类型查通讯社原文，返回最多 limit 条候选（失败返回 []）。"""
    tokens = latin_tokens(raw)
    if not tokens:
        return []
    company = tokens[0]
    phrase = _phrase(raw)
    queries = ["%s %s" % (company, phrase)]
    if phrase != "financial results":
        queries.append("%s financial results" % company)
    items = []
    for kw in queries:
        try:
            r = requests.get(
                "https://www.prnewswire.com/search/news/",
                params={"keyword": kw, "sort": "relevance"},
                headers=HEADERS, timeout=timeout,
            )
            if r.status_code != 200:
                continue
            got = _parse_list(r.text, limit=8)
        except Exception:
            got = []
        if got:
            items = got
            break
    picked = _relevant(items, company)
    return picked[:limit] if picked else []
