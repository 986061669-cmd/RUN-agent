# -*- coding: utf-8 -*-
"""查询理解：把一个口语问句拆成"可交给搜索引擎的检索式组"。

为什么需要这一层：
搜索引擎（尤其头条）对"名词 + 空格"的召回远好于整句问句，但不同引擎吃的写法不一样：
头条吃"长词前置"，B 站吃完整短语，Bing 吃自然语言。所以这里同时产出多条检索式，
由上层并发去试，再按融合分数取最好的那批。
"""
import re
from dataclasses import dataclass, field

from .textutil import FUNC_CHARS, clean, han_count, is_chinese

# 港台/大陆译名差异会让召回直接掉一半，统一成大陆媒体常用写法
SYNONYMS = {
    "川普": "特朗普",
    "泽伦斯基": "泽连斯基",
    "普丁": "普京",
    "贺锦丽": "哈里斯",
    "辉达": "英伟达",
    "义大利": "意大利",
    "盖达": "基地组织",
    "北韩": "朝鲜",
}

# 口语疑问尾巴，去掉后关键词更集中
STOP_PATTERNS = (
    r"是多少", r"是什么", r"是啥", r"为什么", r"为啥", r"怎么样", r"怎么",
    r"给我(一个)?链接", r"给我", r"请问", r"帮我", r"查一下", r"搜一下",
    r"是不是", r"有哪些", r"多少", r"吗", r"呢", r"吧", r"啊", r"呀",
)

# 评价性动词，对检索没有区分度，反而会把词序打乱
MODIFIER_WORDS = (
    "赞美", "称赞", "夸奖", "表扬", "喜欢", "爱吃", "提到", "表示", "认为",
    "称为", "号称", "吐槽", "爆料", "觉得", "感觉",
)

_PUNCT = "，。？！、,.?!;；:：（）()“”\"'‘’《》【】"

# 压缩关键词时一并去掉的时间/场景填充词：它们对召回没有帮助，还会打乱词序
_KEYWORD_FILLER = ("期间", "当天", "现场", "时候", "之前", "之后", "目前", "现在", "一下")

# 时间意图：命中这些词说明用户要"最新"，排序必须偏向新内容，并且要放宽到热榜
TIME_WORDS = (
    "最新", "最近", "近期", "现在", "目前", "今天", "今日", "昨天", "昨天",
    "刚刚", "本周", "这周", "上周", "本月", "今年", "去年", "今年",
    "热搜", "热榜", "排行", "排名", "销量", "股价", "比分", "赛程", "赛果",
    "新出", "新上线", "上线", "发布", "官宣", "开播", "定档", "价格", "多少钱",
    "新闻", "消息", "进展", "回应", "风波", "事件", "刚刚", "近期",
)

# 定义类意图：命中则优先翻百科/维基，并把"梗 / 出处 / 意思"作为补充检索式
DEF_WORDS = (
    "是什么", "是啥", "啥意思", "什么意思", "意思是", "为什么叫", "为啥叫",
    "由来", "出处", "来源", "起源", "定义", "介绍", "是谁", "哪个", "什么梗",
    "梗", "什么意思啊", "代表什么",
)

# 网络梗相关：这类词最容易被"旧语料"答错，必须走 B 站 + 热榜
MEME_WORDS = ("梗", "热梗", "名场面", "表情包", "玩梗", "出圈", "整活", "抽象", "缝合")

_ENTITY_SKIP = set("叫做为是有和与及的了在吗呢吧啊什么怎多少哪谁我你他她它们请问帮查")
# 这些词是"要找的东西"，不是"要解释的实体"，拿去查百科只会拿到无关定义
_ENTITY_GENERIC = {
    "表情包", "视频", "链接", "账号", "图片", "资料", "信息", "学历", "任职",
    "地址", "官网", "价格", "多少", "几号", "时间", "来源", "出处", "原版",
    "热搜", "热榜", "新闻", "最新",
}

# 切词前先清掉的疑问/语气成分，避免"为什么叫"把实体名一起带走
_QUESTION_WORDS = (
    "为什么叫", "为啥叫", "为什么", "为啥", "是什么", "是啥", "什么意思",
    "意思是", "什么梗", "怎么叫", "怎么样", "怎么办", "怎么样", "多久",
    "什么时候", "在哪里", "是哪个", "有哪些", "是不是", "能不能", "请问",
    "帮我查", "帮我", "查一下", "介绍一下", "什么", "怎么", "多少", "哪个",
    "哪里", "是谁", "叫做", "叫", "的", "了吗", "呢", "吧", "啊", "呀", "？", "?",
    "期间", "当天", "现场", "上面", "下面", "里面",
)

# 前缀试探容易切出这种"看着像词、其实没意义"的片段
_PREFIX_BLOCK = {
    "期间", "目前", "现在", "今天", "昨天", "明天", "最近", "最新", "去年", "今年",
    "关注", "最新", "关于", "以及", "之后", "之前", "同时", "这款", "这个", "那个",
}


@dataclass
class QueryPlan:
    raw: str
    clean: str
    keywords: str
    natural: str = ""
    variants: list = field(default_factory=list)
    lang: str = "zh"
    time_sensitive: bool = False
    wants_definition: bool = False
    is_meme: bool = False
    entities: list = field(default_factory=list)

    def primary(self):
        return self.variants[0] if self.variants else self.keywords


def _apply_synonyms(q):
    out = q
    for src, dst in SYNONYMS.items():
        out = out.replace(src, dst)
    return out


def _simplify(query):
    q = _apply_synonyms(query)
    for pat in STOP_PATTERNS:
        q = re.sub(pat, " ", q)
    q = clean(q)
    return q if len(q) >= 2 else clean(query)


def _keyword_variant(query):
    """把长问句压成关键词串。

    "<事件> 期间 <人物> 夸的那种 <具体东西>" -> "<人物> <具体东西> <事件>"
    搜索源对这种写法的召回率明显高于整句。虚词必须一起去掉，
    否则会留下"的那种…"这种碎片——实测里它让 Bing 直接返回了单字字典页。
    """
    t = query
    for w in MODIFIER_WORDS:
        t = t.replace(w, " ")
    for w in _KEYWORD_FILLER:
        t = t.replace(w, " ")
    t = re.sub("[" + "".join(FUNC_CHARS) + "]", " ", t)
    t = re.sub(r"[" + _PUNCT + r"]", " ", t)
    parts = [p for p in t.split() if len(p) >= 2 or re.search(r"[A-Za-z0-9]", p)]
    return " ".join(parts) if parts else clean(query)


def _reorder(query):
    """把最有辨识度的词前置。

    头条的召回对词序极敏感：以通用缩写/大词开头会召回一堆通稿，
    以具体人名/专名开头才容易命中那条细节新闻。中文词比英文缩写更有辨识度，
    所以按汉字个数排，而不是字符数。
    """
    toks = query.split()
    if len(toks) < 2:
        return query
    return " ".join(sorted(toks, key=lambda t: (han_count(t), len(t)), reverse=True))


def entity_terms(query, limit=3):
    """猜可能的词条名：先切掉疑问词/虚词，再按 2~4 字专名前缀试探。

    修过一个坑：整句没有标点时（"御坂美琴为什么叫炮姐"）会被当成一个 token，
    只要含一个虚词就整串丢弃，结果百科永远查不到。现在先按疑问词切段再判断。
    """
    # 先把疑问/语气/评价词切掉，剩下的往往是实体名
    q = query
    for w in _QUESTION_WORDS:
        q = q.replace(w, " ")
    for w in MODIFIER_WORDS:
        q = q.replace(w, " ")

    out = []
    for tok in re.split(r"[^\w\u4e00-\u9fff]+", q):
        tok = tok.strip()
        if not tok:
            continue
        han = han_count(tok)
        has_latin = bool(re.search(r"[A-Za-z]", tok))
        # 纯数字/年份不可能是词条名（"2026" 会命中一堆日期词条）；
        # "2026年最新" 这种"数字 + 一两个汉字"的混合串同理，汉字占比不够就丢掉
        if re.fullmatch(r"[\d\W]+", tok):
            continue
        if han and han / max(len(tok), 1) < 0.5:
            continue
        if han < 2:
            # 英文只认带大写的专名/缩写（GTA6、APEC、WorkBuddy）；
            # 全小写的普通词（token、gif）去查只会撞上一堆无关词条
            if not (has_latin and 2 <= len(tok) <= 12 and tok != tok.lower()):
                continue
        if len(tok) > 16:
            continue
        if han and sum(ch in _ENTITY_SKIP for ch in tok) / max(len(tok), 1) > 0.34:
            continue
        if tok in _ENTITY_GENERIC:
            continue
        cands = [tok]
        # 只有中文长串才值得试前缀；英文拆前缀会把 WorkBuddy 拆成 Work，撞"联通沃"
        if han >= 2 and len(tok) >= 4:
            cands += [tok[:4], tok[:3], tok[:2]]
        for c in cands:
            if len(c) >= 2 and c not in _PREFIX_BLOCK and c not in out:
                out.append(c)
    return out[:limit]


def analyze(query, year=None):
    from datetime import datetime
    year = year or datetime.now().year
    raw = clean(query) or ""
    simp = _simplify(raw)
    kw = _keyword_variant(simp)

    has_time = any(w in raw for w in TIME_WORDS) or bool(re.search(r"20\d{2}\s*年", raw))
    has_def = any(w in raw for w in DEF_WORDS)
    is_meme = any(w in raw for w in MEME_WORDS)

    plan = QueryPlan(
        raw=raw,
        clean=simp,
        keywords=kw,
        lang="zh" if is_chinese(simp) else ("en" if not re.search(r"[\u4e00-\u9fff]", simp) else "mixed"),
        time_sensitive=has_time,
        wants_definition=has_def,
        is_meme=is_meme,
        entities=entity_terms(simp),
    )

    variants = []
    # 关键词串排第一（六个源都更吃这个写法），自然短语作为兜底检索式放在后面。
    # 英文查询不重排：_reorder 按汉字数排序，对英文等于"按长度降序"，
    # 会把 "best practices" 拆成 "practices best"，Bing 召回直接崩掉。
    first = simp if plan.lang == "en" else _reorder(kw)
    for v in (first, kw, simp):
        if v and v not in variants:
            variants.append(v)
    # 时间意图明确但用户没写年份：补一条带年份的，避免搜到上一届/去年的旧闻
    if has_time and not re.search(r"20\d{2}", simp):
        variants.append("%s %d" % (_reorder(kw) or simp, year))
    # 定义/梗类：补"是什么意思 / 出处"，这两条对网络新词的召回最好
    if has_def or is_meme:
        base = kw.split()[0] if kw.split() else kw
        for suffix in ("什么意思", "梗 出处"):
            v = "%s %s" % (base, suffix)
            if v not in variants:
                variants.append(v)

    plan.natural = simp
    plan.variants = variants[:6]
    return plan
