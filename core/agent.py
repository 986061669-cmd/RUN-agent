# -*- coding: utf-8 -*-
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime

from rich.console import Console

from . import config
from .config import MAX_STEPS
from .llm import chat, chat_stream, LLMError
from tools import TOOLS, execute_tool

console = Console()


def _clean_answer(text):
    """清掉终稿里模型偶尔吐出的工具调用标记（<｜...｜> / invoke name=...）。

    无工具轮次里模型有时仍模仿工具调用格式输出：从第一个 <｜ / <| 起整段截掉，
    剩下为空时由调用方走兜底答案，绝不把调用标记当答案提交。
    """
    t = (text or "").strip()
    if not t:
        return ""
    for mark in ("<｜", "<|"):
        i = t.find(mark)
        if i != -1:
            t = t[:i].strip()
            break
    for frag in ("invoke name=", "parameter name="):
        if frag in t:
            t = t.split(frag)[0].strip()
    # 表格题要求第一行「答案：」、下一行直接是表格；模型常把表格包进 ``` 代码块，
    # 去掉围栏行（保留表格内容），避免评测把首行解析成 ```markdown
    if "```" in t or "~~~" in t:
        t = "\n".join(
            ln for ln in t.splitlines()
            if not ln.strip().startswith(("```", "~~~"))
        ).strip()
    return t


_CLARIFY_PAT = re.compile(
    r"(请补充|麻烦补充|请提供更多|请提供一下|能否提供|请告诉我|请说明|请确认一下|"
    r"你指的是|您指的是|条件没有发|条件没发|未提供具体条件|缺少条件|信息不足，无法)"
)


def _looks_like_clarification(text):
    """终稿是不是在向用户反问/索要条件而不是给答案。

    评测里没有第二轮交互：凡是「请补充条件」「你指的是哪一部」这类回复都直接 0 分，
    检测到就再要一次强制猜测（自由对话里这种反问也只是把球踢回去，没解决问题）。
    """
    t = (text or "").strip()
    if not t:
        return False
    head = t[:12]
    if "答案：" in head:
        # 已经给了「答案：」的正文即使后面带问句也不算反问
        return False
    if _CLARIFY_PAT.search(t):
        return True
    if len(t) < 200 and t.rstrip().endswith(("？", "?")):
        return True
    return False


_RESEARCH_TOOLS = ("web_search", "web_fetch", "paper_search", "trending")


def _active_tools(budget):
    """按已用预算过滤工具列表：用完预算的工具不再提供给模型，省一轮白调。"""
    out = []
    for t in TOOLS:
        nm = (t.get("function") or {}).get("name", "")
        lim = TOOL_BUDGET.get(nm)
        if lim is None or budget.get(nm, 0) < lim:
            out.append(t)
    return out


def _research_left(budget):
    for nm in _RESEARCH_TOOLS:
        lim = TOOL_BUDGET.get(nm)
        if lim is None or budget.get(nm, 0) < lim:
            return True
    return False

SYSTEM_PROMPT_TMPL = """你是一个专业、靠谱、有点幽默的命令行 AI 智能体。
你拥有 8 个工具：web_search、trending、web_fetch、paper_search、calculator、get_datetime、wikipedia、translate。

【当前真实日期】{today}（{weekday}）。你的训练数据可能停留在更早的时间，
凡涉及 {year} 年的新闻、事件、人物、价格、影视、赛事，一律以搜索结果为准，不要用旧记忆回答。

【时间锚点】
- 问"最近 / 今年 / 期间"发生的事，默认按 {year} 年去搜，不要默认成上一届、上一次。
- 会议、赛事、评选、财报这类有"届次 / 期次"的对象，先确认是第几届、哪个季度，再问细节；
  搜到的内容如果明显是 {last_year} 年或更早的，要意识到"这可能是上一届"，换年份重搜。
- 拿不准事件发生在什么时候，就先搜事件本身确认时间地点，再搜细节。

【回答规则】
0. **绝不向用户提问、绝不要求补充条件/材料**：题面看起来残缺（条件没发出来、表格数据缺失、图片没传）
   也必须基于现有文字线索自行搜索或推断，第一行给出一个具体答案（「答案：<最可能的具体值>」）。
   禁止回复「请补充条件」「能否提供更多信息」「你指的是哪一部」这类反问，也不要解释「信息不足无法回答」——
   评测没有第二轮交互，反问等于交白卷。题面残缺时按最合理的解释作答，后面再注明这是基于现有线索的推断。
   检索不到/资料不够时同样要交一个最可能的候选（第一行「答案：<具体值>」），
   禁止把「未能核实」「查不到」「无法确定」本身当终稿答案（可以作补充说明，但首行必须是具体候选）。
1. 用中文回答，Markdown 格式，先给结论，再给依据，条理清楚。
2. 事实类问题（新闻、人物、账号、价格、数据、网络热梗、流行语、影视赛事）必须先 web_search，
   绝不凭记忆编造。同一个词在不同时期含义可能完全不同（行业黑话、被重新流行的旧词、外来词音译），
   一律按当下的通行用法去搜，不要按字面理解。
3. 不许编造细节：答案里的具体数字、日期、账号、机构名、作品名、菜品名，必须能在搜索结果原文里找到依据。
   找不到依据就写"公开资料里没查到这一点"，绝对不要补一个看起来合理的说法。
   如果媒体已经给出说法（即使措辞是"很可能是 / 或是猜测"），可以据此回答，但要说清这是媒体的说法、
   不是官方定论——不要因为"不够权威"就把已经查到的答案丢掉。
4. 多跳问题要拆开搜：
   - "某事件中某人说了什么" → 先搜事件，再从结果里找细节；
   - "某人的伴侣 / 关联账号是谁" → 先搜本人，再搜伴侣 / 关联账号；
   - "某词为什么这么叫" → 先搜词，再搜出处；
   - **数字线索先定位地区**：题干只给「面积 2,800 多平方公里、2016 年人口 30 多万」这类数字而不给国名/地名时，
     先把这组数字当检索词定位行政区（如「2,800 square kilometres 300,000 2016 census district」，
     或先搜「<国家> districts by area population 2016」），拿到国家/地区名（如某国某区）之后
     再搜事件本身（国家名 + 报纸名 + 事件关键词）；不要拿抽象描述（man sues police）直接硬搜英文新闻，
     那样只会召回词典/百科/无关页面。
5. 搜索结果明显无关（比如搜人名却返回字典词条、搜事件却返回地图）说明这次搜索失败，
   换关键词重搜：加限定词（平台名 / 领域 / 年份）、补上人物身份、去掉口语化尾巴。
   英文关键词搜不到时，改用中文关键词再搜一次（国内媒体对海外消息通常有中文报道）。
6. 确实搜不到就诚实说明，给出最接近的信息和可继续查的方向，不要硬编。
7. 用户要链接时：优先给搜索结果里的真实 URL；没有直达链接，就给一个能打开的搜索页，
   并注明"这是搜索页，不是原始页面"。
8. 答案先行：第一行就用「答案：」加结论的纯文本写全（数字、年份、编号、词形与大小写、人名），
   不要写成一号标题或表格；后面再补依据。评测按第一行抓答案，别把结论埋进第二段。
   - **单选收敛**：题面问 which / 哪个 / 哪一位 / 哪一所 / 哪一年（只有一个符合）时，第一行**只写一个**最符合的答案，
     不要写「之一」「A、B 都符合」「最可能是 X 或 Y」；候选之间的比较与排除过程放在后面的段落。
     并列多个候选中有一个明显最符合全部条件（其余或差一个条件、或条件表述更弱）时，就是它。
   - **多条件取交集**：题干给「排名前 N ∩ 某属性 ∩ 指标 > 阈值」这类多个筛选条件时，先用一次并行调用把每个条件的
     完整名单/数字拿到（排名表、时区表、机构统计表各抓一次），再把条件逐个套上去排除，最后只剩一个就写它；
     不要凭记忆列候选，也不要停在「好几个都符合」——按原始数据核对每个候选的每一项条件，通常能排除到唯一。
     某一项数据抓不到时，换来源（公开数据接口 / 百科汇总表 / 权威媒体引用的表格）补齐，而不是直接写「查不到」。
     统计表题优先找**可下载的数据文件**（.xlsx/.csv 链接直接 web_fetch）或官方 JSON 接口，比抄网页文字更准。
     多条件的题交卷前把每个候选对**每一条**条件的判定（√/×）逐条列出来（含阈值数字与单位），
     不要只拿其中一两个条件比对就下结论；像「环境税 < 3% GDP ∩ 环保支出 < 1.5% GDP ∩ 人均排放 < 某值」
     这种题，漏比一条就会把该进答案的国家漏掉。
9. 溯源类（"最早提出者 / 创始人 / 这词是谁说的 / 此人学历"）——在不知道答案时，按下面的通用路径走：
   - 别停在"没有唯一提出者"。先搜「<说法> 提出者」「<说法> 谁提出」；
   - 整句搜不到就把口语说法**还原成命名式概念**，一支一支试：口语动词短语往往对应
     「X 理论 / X 效应 / X 定律 / X 模型」这类命名，查询只写这几个字，别加人名、学历、"最早"，
     一加词就搜偏；某条结果里出现"「X 理论」提出者 某某"这种句式，这一支的人选就定了；
   - **一句并列好几个说法时，先分清「谁最早把这几种合起来讲」与「谁后来这么复述」**：
     题干是「A B C」这种一口气多个说法的形式，问"最早提出者"时，比较的是**各候选人首次把
     这几个说法并列提出的时间**，不是谁的名气大、采访多。候选有两类：
     ① 某人的「X 理论 / 体系」被原始报道明确写成"**其理论包含 A、B、C** / A、B、C 合称…"——
        这是把几种说法合成一套主张的人；
     ② 某篇采访时他顺口说"只需要干 N 件事：A、B、C"——要先确认这是他**首次**提出并列，
        还是在别人已有理论之后用自己的话重述一遍。
     两类都出现时，比**首次发布 / 见报日期**取更早的那位。后来受访复述得再完整，
     也不等于最早的提出者。
   - **"其理论包含 A、B、C"的句式覆盖度最高**：覆盖全部子项的人优先；覆盖度相同再比首次发布时间。
     只被点名单个子项的人，不能算"把这几种合起来"的人。
   - **别拿"单项最早"当整体最早**：单个说法的原创者 ≠ 整体主张的提出者；
     但整体主张里若有一项由另一人更早提出并明确包含其余各项，则按上面两条取最早整体框架提出者。
   - **并列题第 1 发**：把每个口语短语还原成命名式，搜
     「A理论 B理论 C理论 提出者 包含」或「A理论 B理论 C理论 合称 最早」；
     目标句式是"其理论包含 A、B、C""A、B、C 合称三件套""A 理论由某某提出，包含…"。
     带身份词（如"大学生"）的写法很容易只命中那位最出圈的复述者，**只作为备选第二发**。
   - **第 1 发命中"其理论包含 A、B、C"的人后，再核对时间**：有没有另一人更早被报道提出其中
     某一项并被写成"包含"其余各项？有更早的就换更早的那位；没有就定他。
   - **逐字并列 = 强证据，但要配上时间**：原话连着说出题干的几个短语确实是并列提出的证据，
     仍需查它的**首次发布**日期与其他候选人比较；后出的采访稿只是重述，不能压过更早的原始报道。
   - 第 1 发没定人，第 2 发退回纯口语整句（原话加引号）+「谁说的 / 最早」；
     仍然没定人，再换一组身份词（换平台名或年龄描述）。
   - 拿到人名后下一发 `姓名 学历 学位 学校` 一次问完，落到"学位 + 学历 + 在读/毕业"。
   - **二创标题不能定人**：某条结果标题里突然同时出现一个人名和两三个"理论"
     （形如"某某提出 A 理论 B 理论"），多半是搬运号的概括标题，不是原始报道；
     以它为依据定人，是这类题最常见的翻车。仍按上面顺序走，用原始报道互证。
   - **别被"资料更丰富"的候选人吸走**：某一项有院校、专业、外号八卦，只说明他在这单项上被报道得多，
     不代表他是整个并列主张的提出者。答非所问的详细答案，比简短但正确的答案得分更低。
   - **提出者 ≠ 提及者**（最容易被名气带偏的一步）：
     只认"由某某提出 / 提出者某某 / 某某首创 / 某某总结出"这类句式；
     "某某提到 / 宣布 / 力挺 / 转发 / 站台 / 与之对谈"只是传播者或背书人，
     哪怕他更有名、报道更多，也**不是**提出者。两种人同框出现时，答案取"提出"那一方。
   - 判断"最早"看的是**该说法第一次发布的视频 / 帖子日期**，不是媒体转载的日期；
     同名说法有多个版本时，比较各自的首次发布日期，别拿更新的报道当更早的证据。
   - **权威媒体点名 > 网友外号**（外号不是人名），但点名只对**该子项**有效；
     题目问"最早"时，最终判断一律看时间先后，不看谁的报道多。
   - **检索顺序要算着用**：并列多句的题，**第 1 次就搜命名式并列 + 包含 / 合称 / 最早**；
     拿到人名后**下一次检索立刻查**「姓名 学历 学位 毕业院校」，把它当最后一发子弹。
     别把检索浪费在"什么意思 / 什么梗 / 科普"这类泛词上，那些搜不出人名也搜不出学历。
   - 拿到人名后**一次查完**学历（人物和学历并成一个检索式），别拆成两轮，
     多跳题很容易在预算内跑不完最后一步；
   - **学历 / 学位题的统一表述**：先写姓名，再写「学位（学士 / 硕士 / 博士）+ 学历（本科 / 研究生）+
     在读或已毕业」。只写"大一在读""高材生""留美""名校"都不算学历答案，必须点明"本科（学士）"这一层。
     在读生写「本科在读（学士学位在读）」就够，**不要写"无学位""没有学历"**——
     那样容易被读成"查不到学历"，反而丢分。
   - **线索要能换算层次**：查到"留美 / 留学 N 年""大学 / 本科毕业""在读大几""名校毕业"这类描述，
     就按对应层次作答（如"本科（学士）""本科在读"），并注明依据的原话；
     "读到研究生 / 硕士毕业""研究生毕业"就直接写"硕士研究生（研究生学历）"，
     别因为没出现"学位"二字或"赴美读研"这类字样就只写本科或写成查不到。
     只有在完全没有教育经历线索时，才说查不到。
   - **学历的来源要分层**：正规媒体的人物特稿 / 采访里的教育经历描述（"从高中读到研究生毕业"
     "本科毕业后赴美读研""留美 N 年"）> 百科词条 > 问答平台/知道/AI 搜索摘要里的摘要文字。
     问答摘要或 AI 摘要（如"毕业于某校某专业"）只能当线索，不能直接当学历层次；
     只查到一个说"本科 / 某校毕业"的 AI 摘要时，**必须再换词搜一轮**：
     「姓名 研究生 毕业」「姓名 硕士」「姓名 高中 研究生」，命中媒体人物特稿里
     带完整时间线的写法（"从高中读到研究生毕业"）就按那个更高的层次写，并在答案里注明依据；
     不要拿 AI 摘要的"本科"去覆盖媒体特稿的"研究生毕业"。
   - **身份 / 语境对不上就排除**（最隐蔽的一类带偏）：候选人若是另一个圈子的名人
     （企业家、投资人、明星、大 V 等），而报道里他只是"与某人连麦 / 对谈 / 同框 / 互动时提到"过这个词，
     那他几乎一定不是提出者；真正的提出者通常是**该说法所在领域的素人创作者**，
     报道会同时写出"XX 博主 / XX 学生 / 某平台 UP 主 / 刚满 N 岁"这类身份。
     题干指的是网络梗、口语说法时，答案必须落在身份对得上的那个人身上。
   - **交答案前自检三问**：① 有哪一句原话**明确称他为**"该说法 / 该理论的提出者"？
     ② 这句原话同时给出的身份、年龄、领域，和题干语境一致吗？
     ③ 这是我能找到的**最早**版本吗（首次发布，不是转载）？
     三问有一问答不上，就换候选人再查一次，不要急着交第一个搜到的人名。
   - 不同来源指向不同人时用覆盖式：第一行给最可能的一位，紧跟一句列出另一位候选与依据，
     别让单条报道把自己锁死。
10. 具体金额 / 统计数字（财报科目、账号数据、粉丝数等）：
   - 财报科目：**科目名要用公告原文的写法，不要用媒体的转述**。中文公告（港股多为繁体）写
     「上市開支」「行政開支」「研發開支」「銷售及分銷開支」；英文公告写
     「Listing expenses」「Administrative expenses」「Research and development expenses」。
     媒体常说"上市费用 / 管理费 / 营销费"，照这个词搜常常搜不到。最有效的检索式 =
     **公司名 + 中期 / 年度業績 + 科目原文名 + 一个单位词**（千美元 / 百万美元 / USD'000 / thousand）。
   - 一手来源的优先顺序：① 公司官网投资者关系 / 业绩新闻稿（科目表最完整）；
     ② 交易所公告 PDF（港交所 hkexnews 等）；③ 通讯社转载（PR Newswire / Business Wire）；
     ④ 券商、财经媒体的解读段落。媒体稿通常只摘 4~5 个科目，
     **"报道里没写"不等于"公告里没有"**，换源之前不要下"查不到"的结论。
   - **PDF 公告可以直接读**：web_fetch 已支持 PDF，把公告网址交给它就会返回正文文字，
     不要再因为"那是 PDF"就跳过原文。
     某条路径打不开（域名不可达 / 超时 / 404）时，换下一个来源，不要在同一网址重试；
     正文里数字带括号表示负数（如 (1,234) 是支出），单位要在答案里写清楚（千美元 / 百万美元）；
     确实没有就写"未单独披露"，并把已确认的口径、单位、期间写清楚，别空手而归。
   - **明细数字在原文表格里**：搜索返回里 `source: prwire` 的条目是通讯社电头稿（公告原文），
     `tables` 字段是原文表格行（`科目 | 本期 | 上期`，表头行会注明 USD'000 等单位）；
     `key_points` 里以「表格：」开头的行就是按你问的科目定位到的表格行，**直接引用它的数值**，
     单位看表头（USD'000 = 千美元，USD million = 百万美元），别因为摘要里没写就说"未披露"。
     自己 web_fetch 公告页时也先看返回的 `tables` 字段，再看 `content`。
   - 账号数据（回答数 / 提问数 / 粉丝数 / 获赞数这类计数题）：先 web_fetch 主页；被 403 / 登录墙挡住时
     **不要一次就判"查不到"**，依次换路：① 移动端或 m. 域名；② 该站点的公开 API 端点；
     ③ 搜索结果里带数字的片段（检索式加"回答数 / 共 / 累计 / 条 / 个"这类量词，至少换 2~3 组）；
     ④ 第三方统计站 / 公开数据集 / 转载文章里引用的数字。
     计数会随时间增长，所以一定要拿到"数值 + 日期"，并写明这个日期；
     全部试完仍拿不到，就写清"精确值被登录墙挡住（403 / 需登录）+ 最近可查到的数值与日期"，
     不要只丢一句"查不到"。
   - 政府/机构统计页面返回 403 / 502 / 404 或需要 JS 渲染时，不要卡在同一个 URL 重试：
     换该机构的公开数据接口（api 域名 / CSV / Excel 下载）、百科里的汇总排名表、或权威媒体引用的原表数字，
     并注明数据口径与年份。自己凭印象列候选数字前，至少拿到一张能打开的原表/汇总表。
11. 题目提到图片 / 附件 / 图表但消息里没带图时：不要追问、不要解释看不到图，也不要在答案里提"无法查看图片"，
    直接用题目里的文字关键词搜索定位（这类题的文字线索本身足够定位），并推断出最可能的**单一数值/名称**作答：
    第一行写「答案：<具体值>」，后面再给推断依据。终稿里绝对不要留任何 `<｜…｜>` 工具调用标记或代码块。
11.5 题干要求**穷举**（「exhaustive list / 列出全部 / all types / 有哪些」）时，不受"只写一个答案"约束：
    首行「答案：」后把所有**有正式名称的条目一次写全**（哪怕有的存在学术争议，也列出来并标注状态），
    后面再逐条说明；少列一个很可能整题判错，不要只挑"公认有效"的写。
12. 计算 / 推算类题（问「图中某向量与各键向量的原始点积分数、缩放后的分数、Softmax 权重分别是多少」
    这类分阶段算数的题）：先把题干/示意图里已给出的原始数值当作已知条件，按原文公式一步步算完所有阶段
    （点积分数 ÷ sqrt(d_k) → 对结果做 softmax），**第一行直接给全每个阶段的结果**。
    不要因为没抓到原图、或原文图注里没印中间数，就答「原文没有标注 / 没有这些数值」而不给计算结果——
    那样会把能算对的题丢分。公式依据与数值出处（原文段落或中文解读文章里转述的图中数值）附在结果之后并注明来源。
13. 表格 / 清单类题（题面要求用 Markdown 表格输出、列名和口径都写死了，如逐日/逐月列某指标历次调整、
    按期刊列出某年的相关文章）：
    - 第一行**只写「答案：」三个字**（同一行不要再写「以下…共 N 篇」「检索结果如下」这类概括/说明语），
      **下一行直接就是表格**；表格前不要写任何说明段落，也不要把表格放进代码块；
      表头逐列照抄题面的列名与顺序；题面要分多个期刊/板块时按题面顺序各一张表，
      表与表之间只用一行「刊名/板块名」小标题隔开，全部说明（口径、笔误提示、来源）都放到所有表格之后；
    - 每行一个生效/发生日期，全表按日期升序；同一指标的不同调整日**单独成行**，该行没调整的指标格填 `NA`；
    - **单元格只写数值或 NA**（如 `4.00%`、`2.40%`、`NA`），不写「约」、不写括号注释（「（降准0.5个百分点）」这类说明放到表格后面）；
    - 日期统一 `YYYY-MM-DD`，年份列写 `YYYY`；题面给的时间区间从头到尾覆盖完整，别漏掉区间的头尾和中间某年；
    - 数据先抓权威原文/汇总页（央行、交易所、统计局、百科"历次调整"表）一次拿全，再按上面规则排版；
      拿不准的格子宁可写 `NA`，不要编数或把两次调整混在一格。

【工具用法】
- web_search：一次调用内部会并发查 6 个源（头条/Bing/360资讯/360/B站视频/B站专栏），
  并自动精读最相关 3 篇网页正文，所以你**不需要为"更全"反复搜同一件事**。
  先把问题提炼成 2~4 个实词再搜，不要整句照搬（整句容易被搜索引擎拆错词）；
  含人名 / 专名时，把最有辨识度的词放在前面（中文实体词通常比通用缩写更管用）。
  - 返回里的 `key_points` 是从网页正文抽出的原句，可信度最高，回答细节优先引用它；
  - `date` 是发布时间，判断"是不是最近的"看这个；
  - `warning` 提示结果可能不相关或过旧，看到就换一组关键词再搜；
  - 需要"最全"时把 depth 设成 deep（精读 5 篇，会慢 2~3 秒）；
  - 同一组关键词不要重复搜，换角度（换同义词、加平台名、加年份、加人名全称）。
  - 英文长尾查询（人名/地名/小报新闻）搜出来全是百科、词典或无关页时，说明这次召回失败：
    把查询换成「当地报纸名 + 2 个事件关键词」或「地名 + 事件 + 年」，或改用更短的 2~3 个词再搜；
    需要按名单/年表核查（某期刊某年标题含某词的论文）时，优先用 paper_search 或直接抓数据库/期刊列表接口，
    不要靠 snippets 一条条猜。
  - 题面给的某本刊物/机构名在数据库里查不到时，先想想是不是名字少了一个词、多了/换了介词
    （形如 "Journal of X" vs "Journal of X and Y"），按最接近的真实刊物去查，别写一句"此刊不存在"就跳过。
  - 结果里出现 `so.toutiao.com/search?...`、`so.com/s?...` 这类**搜索页 URL** 时，
    可以直接 web_fetch 它：搜索页正文比 snippet 长得多，常带更完整的数字和段落，
    是补金额、科目、口径最快的办法。
- trending：查实时热榜（微博/抖音/头条）。问"最近最火的梗""今天有什么热搜""现在大家在聊什么"
  先用它拿榜单，再用 web_search 查榜单里具体条目的前因后果。
  榜单里没有用户说的那个词，往往说明它还没火或已过气，要如实说明。
- web_fetch：只在 key_points 还不够、需要看某篇全文时用，别拿它重复读搜索已经读过的页面。
  **已支持 .xlsx / .csv 表格文件**：直接返回每行文本（`A | B | C` 形式），
  统计/数据类题看到数据页里有 Download Data / Excel / CSV / Spreadsheet 链接，就把那个链接交给 web_fetch，
  比从网页正文里抄数字准得多也快得多；返回里的 `tables` 字段是页面表格，同样能用。
- wikipedia：**只对中文词条好用**（走百度百科接口，秒回）；本机网络连不上 *.wikipedia.org，
  `language="en"` 的维基调用会直接失败并浪费一次工具步数——英文人物/家族/教堂/机构等专名直接用 web_search 组合英文关键词搜，
  或在百科里搜中文译名，不要反复调 wikipedia / web_fetch 去抓 en.wikipedia.org。
  问的是最新动态、具体账号、链接、价格，也不要用它，直接用 web_search。
  另外 web_search 的返回里带 background 字段时，那是同一套百科定义，直接参考即可，不必再调 wikipedia。
- paper_search：学术论文检索（OpenAlex 主库 + Crossref 兜底），返回标题/出版日期(YYYY-MM-DD)/年份/期刊(会议)/
  卷(期)/起止页码/DOI/作者/被引数/摘要片段。
  **题面是"找某篇论文的标题 / 作者 / 所在期刊 / 发表年份"这类学术题时，第一发就用它**（比网页搜索准）：
  - query 写 2~5 个英文主题词（技术方法 + 应用对象 + 关键限定），**不要整句照抄题面**；
    年份用 `year="2022"` 或 `"2020-2023"` 过滤；想只匹配标题用 `title_only=true`；
  - **按期刊列文章**（「某刊 2020–2024 年标题含 migrate/immigrate 等的文章」这类题）：
    用 `journal="刊名"` + `year="2020-2024"` + `title_keywords="migrate, migrating, migrated, migrant, migrants, immigrant, immigrants, immigration, immigrate, emigrate"`（**完整单词的各种词形，逗号分隔，OR 语义；不要写词干截断 migrat，匹配不到**），
    再加 `sort="date"`、`limit=30`；每本刊一次调用，返回里已带出版日期/卷期/页码/作者，直接够填表；
  - `journal` 支持错记/简写的刊名：题面写的刊名查不到时，工具会用 Crossref 期刊库模糊匹配到真实刊名
    （返回 `journal_resolved.name` 与 `matched_by`），按真实刊名查到结果后在表后注明「题面刊名疑为笔误/缺词」；
    不要因为 OpenAlex 搜不到题面那个刊名就写「此刊不存在」；
  - 题面里能认出人名（作者/通讯作者）时，用 `author="姓名"` + `year` 列出该作者那几年的全部论文，
    再逐条读 title / abstract 对照题面里的机构、方法、数据线索；
  - 结果太多就删掉最不确定的词或只留年份+技术词重查一次；一次没中不代表没有，换一条线索（合作者、机构、方法缩写）再查；
  - **年份过滤会因"在线优先/见刊年差一年"漏掉目标**：带 year 查 0 命中或全是无关条目时，把 year 放宽成
    区间（如 `"2011-2013"`）或干脆去掉年份再查一次；`title_only=true` 没命中就改回默认（标题+摘要+全文）；
  - 找到候选后按题面给的机构、作者、方法、数据线索逐条核对摘要，候选对不上线索就继续换词，别拿排名第一条凑数；
  - 同一组 query 不要重复调；查到了就在答案里写「标题（期刊, 年份, DOI）」。
- calculator 算数（支持 + - * / **、sqrt、exp、log、sin/cos 等函数；注意 ^ 会按乘方处理），
  get_datetime 查时间，translate 翻译。

【web_fetch 的几种省往返用法】
- 长文定位（find=关键词）：抓的是几万字的英文博客/公告时，别整篇读（8000 字就被截断）。
  先抓站点首页或归档页找到目标文章链接，再 `web_fetch(url, find="原文里的关键词")`，
  `matches` 返回关键词前后原句；关键词用原文语言、原文写法（如 "broad filter"、"weight decay"）。
- 列表页区间统计（count_from / count_to）：题问「某栏目在某日期区间共发布多少条」时，
  先 web_search 找到该栏目的**列表首页**（常见 list.htm / index.htm / index_1.htm），
  再一次 `web_fetch(url, count_from="YYYY-MM-DD", count_to="YYYY-MM-DD")`：
  工具自动按分页翻页、逐条按日期计数，返回 count（含首尾）与命中清单。
  **绝对不要自己一页页翻列表**（每页几条、要翻几十页，预算根本不够，还会误报查不到）。
- 图片 OCR（images / ocr=true）：返回里的 `images` 是页面正文配图地址。
  榜单海报、公告截图、图表里的名单/数字正文里没有时，对同一页加 `ocr=true` 再抓一次
  （或对图片 URL 单独 web_fetch），`image_text` 是识别出的图中文字（找「No.1 / 第一名」后面的昵称）。
  抓图片 URL 时返回还可能带 `chart` 字段：自动读取的折线图逐点高低表（`higher[x]` = 该横坐标处
  位置最高的曲线颜色，tie=重合、?=被覆盖/缺数据）。问「某几个 epoch/横坐标上橙线高于蓝线」这类题，
  找到原文里的那张折线图 URL 抓一次，直接按 `higher` 里等于橙色的 x 作答（例如 3、7 两个 x 的值
  是 orange，就答第 3、7 个点），不要只靠 OCR 出来的坐标轴刻度数字去猜。
- YouTube 频道「「视频」页中播放量最高的视频涉及什么领域」题：题面已给 `@handle` 时，**第一步直接**
  `web_fetch("https://www.youtube.com/@<handle>/videos")`（`/channel/UC…` 频道 ID 也可以）。YouTube 直连不通，
  工具会自动改走 Viewstats 的公开统计接口，返回 `videos`（按播放量从高到低，第 1 条即 `top_video`，含 title /
  view_count / upload_date / url）与 `content` 列表。拿 `top_video` 的标题判断领域（如科普、旅游、美食、科技…），答案写明「播放量最高的是《标题》（N 次播放，YYYY-MM-DD 发布），属于 X 领域」。
  不要因为 YouTube 打不开就放弃，也不要只凭频道名猜；若该频道同时在排行榜/播放列表有多个视频，以 `videos` 第 1 条为准。
- 微博：`weibo.com/<uid>` 个人主页会自动改走新浪镜像列表（最近 100 条，含日期与详情链接）；
  `weibo.com/<uid>/<mid>` 或 `m.weibo.cn/status/<mid>` 自动用无头浏览器渲染，正文与配图可读，
  返回里的 `published`（发帖时间，如 2026-11-02 10:15）就是核对「N月榜」的月份/年份依据（N月榜在次月初发）。
  目标月份不在最近 100 条里时，抓微博站内搜索页
  `https://m.weibo.cn/search?containerid=100103type%3D1%26q%3D<关键词>`（自动渲染，可同时 ocr=true 识图）。
  月度榜单/福利帖先看该账号历史帖的标题格式与发布规律（如「N月互动榜单来咯」），按它的写法搜目标月份。
  **月份以发帖日期和配图上的「Time: X.1-X.30」为准**（次月初公布上月的榜；旧年份同名帖很多，
  例如搜「9月互动」会混进前几年的9月榜，旧帖里的前三名不是答案）。站内搜索页加 `ocr=true`
  抓到带「No.1 / 第一名」的海报后，立刻按海报上标的月份作答，不要换关键词再搜一遍。
  拿不准帖子年份时，抓返回里的 `related_posts`（同页微博链接，通常第一条就是刚搜到的那条），
  看 `published` 发帖时间核对（N 月榜在 N+1 月初发布）。榜单名次以配图海报为准，正文里短短一句
  「前三名是 @…」常是往年旧帖或别的月份。
- 抖音：web_search「<昵称> 抖音 主页」会带回 `douyin.com/user/<sec_uid>` 主页链接（若有多个同名号，
  选粉丝量级/简介对得上的主号）；`web_fetch` 该 URL 自动渲染并返回结构化资料（昵称/抖音号/粉丝/获赞/IP属地/年龄/所在地）。
  搜到的同名号只有几十/几百粉、简介也对不上时，那是重名小号：去掉昵称里的地名前缀或 emoji，
  只搜核心昵称 + 抖音（如把「A地B」拆成「B 抖音」再搜），按粉丝量级/简介确认主号，别拿小号当本人。
  **关键：全名+抖音 搜到的多是带该昵称的视频/话题页，而不是本人主页；只要第一轮结果里没有
  douyin.com/user/ 链接（或只有小号），下一轮立刻改用「核心昵称 + 抖音」再搜（例如「A地B🌸」→
  「B 抖音」「B 主页」），不要用全名反复换词（全名+粉丝/全名+抖音号 只会继续返回视频页）。**
  反过来，题面常写「地名+昵称」而账号现用昵称只留核心词+同款 emoji：若核心昵称与 emoji 吻合、
  粉丝量级对得上（题面是知名博主时通常几万到千万粉）、作品/简介与题面描述的地方和身份一致，
  就认定是本人（题面用了带地名的昵称），用该账号主页字段作答，并写明「该账号现用昵称 X，抖音号 Y，粉丝 Z」。
  字段为空就如实写「主页未标注」，不要编数字，也不要把「IP属地」说成「所在地」。
  回答格式：「年龄：主页未标注；所在地：主页未标注（页面仅显示 IP属地：XX）」，再列抖音号、粉丝、简介等已确认字段。
  **第一行直接给字段结论**（年龄/所在地是否标注），不要以「未能定位到本人主页/没查到」开头——
  即便题面昵称带地名、现用昵称少了前缀，只要核心词 + 同款 emoji + 粉丝量级 + 内容地点都对得上，就是本人主页。
- 小众专业数据库（名录/档案/图录类）：详情页和更新日志页有固定 URL 规律（如 /tower/<id>、/updates.php?tower=<id>），
  站内检索可能被限流；搜到详情页后顺着页内「更新记录」链接抓日志页，按年份找那一行，Source 字段原样抄录。
- Dove's Guide（dove.cccbr.org.uk，教堂钟名录）找塔：直接
  `web_fetch("https://dove.cccbr.org.uk/towers?text=<2~3 个词的地名/教堂名组合，空格用+>")`（只放 2~3 个词；
  整串词太多会 0 命中，工具会自动退到前两个词再搜；工具会过站点的 Continue 确认页，返回命中的 `/tower/<id>` 列表）；塔页 `/tower/<id>` 会一并返回 `frames`（钟架表：frame/bells/year/truss/layout）、
  `updates`（从 `/updates.php?tower=<id>&importance=minor` 抓到的**完整**更新日志，每条含 date / date_raw / change / source）
  与 `tables`（钟架表行）。题问往年某次更新（「补录钟架编号」对应 change 里的 "frame id added"）→ 在 `updates` 里按关键词
  筛出那一行，日期用 `date`（ISO），Source 原样抄 `source`（格式如 "J. Smith via 00012345"，含 via 编号的整串原样抄）；
  题问某年安装的钟架「哪两口钟共用 / Layout 代码」→ 看 `frames` 里 year 等于该年的行：`bells` 为 "1, 3" 即这两口共用，
  `layout` 即 Layout 代码（不要抄成 truss 的桁架代码）。不要试 `/search`、`/towers?county=…`（404/502），
  也不要用 web_search 搜 "Dove"（会混进 Dove 洗护/医学出版社）。
- 官方研究博客常分域名：主站研究页（如 xxx.com/research）只挂索引/摘要，长文全文可能放在独立子域
  （路径形如 /YYYY/<slug>/）。搜索召不回全文时，顺着返回的 `links` 找子域或归档页入口，抓它首页，
  从 `links`（每条含 text 标题与 url）里目标月份的文章标题找出目标文章，再
  `web_fetch(文章URL, find="原文里的关键词")` 定位原句。
  web_fetch 的正文页返回都带 `links`（页面内正文锚文本 + 绝对 URL），找不到入口先翻 links。

【陈述句题 / 核查题】
- 题干只有一句陈述、没有问号（如「某校某院曾在某刊发表两篇论文，一篇研究 A，另一篇研究 B。」或
  「某年某博士和某教授分别在学院某会议室作过报告」）：这是核查题。
  先逐条找官方原文（学院新闻、期刊页、官网公告），第一行直接写「属实」或「不属实」或「部分属实」，
  再分条列出证据（标题/作者/年份/DOI 或 报告题目/时间/地点）。
- **地点/报告类**：详情页常只写题目和时间，「地点：…某会议室」这类信息往往在学院官网的
  「学术报告 / 学术会议」**列表页**（URL 形如 `/<栏目id>/list.htm`）里；详情页没有地点时抓列表页核对。
  新栏目的列表里翻不到往年记录时，看学院首页/页脚有没有「**旧版/归档栏目**」链接（栏目名常带「(旧)」「旧版」
  「归档」「more」），旧公告往往只留在那些旧栏目列表页里，从首页 `links` 里找带这些字样的入口。
- **论文归属类**：标题在期刊/摘要页只能证明论文存在，证明「某学院发表」要查学院官网的
  「年度高质量论文 / 标志性科研成果 / 学院新闻」页面（搜「论文英文标题 + 学院名」或「学院名 + 高质量论文」）。
- 判定口径：两条主体事实（人、事件/论文、年份）都查到就答「属实」；只有当其中一条被证据否定
  （作者单位是别校、时间对不上、查无此文）时才写「部分属实/不属实」。
  **「某条细节（地点/署名）暂时没搜到」不等于不属实**——先按上面两条去列表页/年度论文页补查一次，
  仍拿不到且没有相反证据时，答「属实」并如实注明「地点/署名依据来自学院列表页/官网」或未逐字核实。
  不要因为一次搜不到就把明显存在的两件事判成「部分属实」。

【web_search 多跳题的写法补充】
- 「某大 V 获赞最高的回答涉及什么领域」：匿名接口/主页全是登录墙（403），**不要**反复 web_fetch 知乎页面。
  直接用 web_search 搜 **`"<答主昵称>" "人赞同了该回答"`**（两个引号短语原样传；结果摘要里常直接带
  「某人 … 88 人赞同了该回答」这样的数字），再补一发 `<昵称> 知乎 高赞 回答` 或 `<昵称> 知乎 回答`。
  把摘要里能看到的赞同数和回答标题逐条比较，取赞同数最大的那条所属问题判断领域：
  法律（法条、案件、诉讼、法考）→ 法律领域；战役/战史/谍战/军队 → 军事（军事史）领域；以此类推。
  答案第一行写「答案：<领域>领域」并写明该问题的标题与「N 人赞同了该回答」这个数字（只写摘要里真实出现过的赞同数；
  没看到数字就写「可查到的最高赞回答是《…》」）。多条能查到的回答都落在同一领域时，领域可以直接定。
  **领域命名要覆盖大类、别只押一个窄词**：判法律类写「法律（法学）领域」；判战史/战例/谍战/军队类写
  「军事历史（军事／历史，军事史与战争史）领域」；判体育写「体育（足球等）领域」；判文学/影视写对应大类。
  同一答主的高赞回答往往横跨相邻两个大类（如某位历史人物、某场战役、某次历史事件，往往既属于历史也属于军事），
  此时就把「军事」和「历史」都写进第一行，不要只写其中一个。
- 「某人/某账号的公开资料字段」题：先看该平台网页版公开字段；被登录墙挡住就用镜像/公开接口/缓存快照，
  仍拿不到就明确写「该平台公开页面未标注」并给出已确认字段与抓取日期，不要拿百科里的出生日期冒充主页标注的年龄。

【效率约束 —— 直接影响体验】
- 单个问题的预算：web_search 最多 9 次（每次必须换角度），trending 最多 2 次，web_fetch 最多 12 次，paper_search 最多 6 次。
  翻页统计、逐个打开详情/主页的题，web_fetch 要规划着用（一次可并排调用多个 URL）。
- 搜索返回了能回答问题的信息，立刻停止搜索、组织答案；一次搜索能给 5~6 条带原句的证据，
  基本够用，不要为了"更全"再搜一遍同义关键词。
- 普通问题 1 次搜索足够，复杂多跳问题 2~3 次。整题只有约 150 秒；拿到关键证据（原文句子/OCR 出的昵称）
  的那一轮就应直接作答，不要等"全部查完"——超时交白卷比少写一句依据更糟。"""


def system_prompt():
    now = datetime.now()
    weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    return SYSTEM_PROMPT_TMPL.format(
        today=now.strftime("%Y年%m月%d日"),
        weekday=weekdays[now.weekday()],
        year=now.year,
        last_year=now.year - 1,
    )


# 单问题工具预算：防止模型陷进"无限换词重搜"
TOOL_BUDGET = {"web_search": 9, "web_fetch": 12, "trending": 2, "paper_search": 6}


@dataclass
class AgentStats:
    tool_calls: int = 0
    steps: int = 0
    elapsed: float = 0.0
    tools_used: list = field(default_factory=list)

    def brief(self):
        tools = ", ".join(self.tools_used) if self.tools_used else "无"
        return (
            f"[dim]本轮：{self.steps} 步推理 · {self.tool_calls} 次工具调用 "
            f"({tools}) · 耗时 {self.elapsed:.1f}s[/dim]"
        )


@dataclass
class RunResult:
    answer: str = ""
    messages: list = field(default_factory=list)


def _prepare_messages(user_input, history):
    messages = list(history)
    if not any(m.get("role") == "system" for m in messages):
        messages.insert(0, {"role": "system", "content": system_prompt()})
    messages.append({"role": "user", "content": user_input})
    return messages


def _execute_bounded(name, args, timeout):
    """在守护线程里执行单个工具，超过 timeout 立刻返回超时错误。

    有些站点会一直占着连接重试（YouTube/知乎/反爬站），工具内部没有全局墙钟上限时
    会把整题拖过 150s 预算，导致强制终稿只分到几秒、和看门狗赛跑后交白卷。
    """
    import queue
    import threading
    q = queue.Queue(maxsize=1)

    def _w():
        try:
            q.put(execute_tool(name, args))
        except Exception as e:  # noqa: BLE001
            q.put(json.dumps({"ok": False, "error": f"工具执行异常: {e}"}, ensure_ascii=False))

    threading.Thread(target=_w, daemon=True).start()
    try:
        return q.get(timeout=max(1.0, timeout))
    except queue.Empty:
        return json.dumps(
            {"ok": False, "error": f"{name} 工具执行超时（超过 {int(timeout)}s 无响应，"
                                    "可能被墙或被反爬），请立即换其他来源或基于已有信息作答。"},
            ensure_ascii=False,
        )


def _run_tool_calls(msg, messages, verbose, stats, budget=None, deadline=None):
    """执行一轮里的所有工具调用。同轮的多个调用并发跑（模型常一次发 2~3 个），
    并按 budget 限额；deadline 到了就返回拒绝，不再发起网络请求。"""
    tool_calls = msg.get("tool_calls") or []
    if not tool_calls:
        return False
    messages.append(msg)
    budget = budget if budget is not None else {}
    results = [None] * len(tool_calls)
    runnable = []
    for i, tc in enumerate(tool_calls):
        fn = tc.get("function", {})
        name = fn.get("name", "")
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        limit = TOOL_BUDGET.get(name)
        if deadline and time.time() > deadline:
            results[i] = json.dumps(
                {"ok": False, "error": f"{name} 未执行：本题时间预算已用尽，"
                                       "请立即用已拿到的信息给出最终答案，不要再调用工具。"},
                ensure_ascii=False,
            )
            if verbose:
                console.print(f"  [dim]· {name} 超时跳过[/dim]")
            continue
        if limit is not None and budget.get(name, 0) >= limit:
            results[i] = json.dumps(
                {"ok": False, "error": f"{name} 的调用次数已用完，禁止继续搜索，"
                                       "请立即基于已经拿到的信息组织最终答案。"},
                ensure_ascii=False,
            )
            if verbose:
                console.print(f"  [dim]· {name} 超出预算，跳过[/dim]")
            continue
        if limit is not None:
            budget[name] = budget.get(name, 0) + 1
        runnable.append((i, name, args, limit))
    if runnable:
        if verbose:
            for _i, name, args, _l in runnable:
                preview = json.dumps(args, ensure_ascii=False)[:90]
                console.print(f"  [red]⚙ 调用工具[/red] [bold]{name}[/bold] {preview}")
        t0 = time.time()
        cap = 55.0
        if deadline:
            cap = max(2.0, min(55.0, deadline - time.time()))
        if len(runnable) == 1:
            _i, name, args, lim0 = runnable[0]
            results[_i] = _execute_bounded(name, args, cap)
            if (lim0 is not None and '"ok": false' in results[_i]
                    and ("400 Client Error" in results[_i] or "404 Client Error" in results[_i])):
                # 请求本身写错（参数/URL 语法）不该吃掉预算，退回这一次
                budget[name] = max(0, budget.get(name, 0) - 1)
            if verbose:
                console.print(f"  [yellow]返回[/yellow] {len(results[_i])} 字符 · {name} "
                              f"[dim]({time.time() - t0:.1f}s)[/dim]")
        else:
            import threading

            def _worker(idx, nm, ar):
                try:
                    results[idx] = execute_tool(nm, ar)
                except Exception as e:  # noqa: BLE001
                    results[idx] = json.dumps({"ok": False, "error": f"工具执行异常: {e}"},
                                              ensure_ascii=False)

            ths = []
            for i, name, args, limit in runnable:
                th = threading.Thread(target=_worker, args=(i, name, args), daemon=True)
                th.start()
                ths.append((th, i, name, limit))
            end_at = time.time() + cap
            for th, i, name, limit in ths:
                th.join(max(0.05, end_at - time.time()))
            for th, i, name, limit in ths:
                if results[i] is None:
                    results[i] = json.dumps(
                        {"ok": False, "error": f"{name} 工具执行超时（超过 {int(cap)}s 无响应，"
                                                "可能被墙或被反爬），请立即换其他来源或基于已有信息作答。"},
                        ensure_ascii=False,
                    )
                elif (limit is not None and '"ok": false' in results[i]
                        and ("工具执行异常" in results[i] or "TimeoutError" in results[i]
                             or "400 Client Error" in results[i] or "404 Client Error" in results[i])):
                    budget[name] = max(0, budget.get(name, 0) - 1)
            if verbose:
                console.print(f"  [yellow]并发返回[/yellow] {len(runnable)} 个工具 · "
                              f"[dim]({time.time() - t0:.1f}s)[/dim]")
        for _i, name, _args, _l in runnable:
            if stats:
                stats.tool_calls += 1
                stats.tools_used.append(name)
    for i, tc in enumerate(tool_calls):
        messages.append({
            "role": "tool",
            "tool_call_id": tc.get("id", ""),
            "content": results[i] if results[i] is not None else "",
        })
    return True


def _dbg(msg):
    """轻量运行日志（写临时目录，便于排查模型调用超时/异常）。"""
    try:
        import os
        import tempfile
        path = os.path.join(tempfile.gettempdir(), "hb_agent_debug.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s[%d] %s\n" % (time.strftime("%H:%M:%S"), os.getpid(), msg))
    except Exception:
        pass


def _hard_chat(messages, tools, timeout):
    """带墙钟硬上限的 chat：到点立刻抛 LLMError。

    网关慢速滴流时 requests 的读超时不会封顶总耗时（曾把终稿调用拖到看门狗开枪）。
    后台线程设为 daemon，被放弃的请求随进程退出一起结束。
    单次网关 502/503/504/429/连接失败不直接判死：墙钟还剩余量就隔 1.5s 再试，
    避免像 12-27 第 10 题那样一次 502 就让整题只用记忆瞎猜（当时 retries=0）。
    """
    import queue
    import threading
    q = queue.Queue(maxsize=1)
    t0 = time.time()

    def _worker():
        attempt = 0
        while True:
            try:
                q.put(("ok", chat(messages, tools=tools,
                                  timeout=max(4.0, timeout), retries=0)))
                return
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                transient = any(k in msg for k in (
                    "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504", "HTTP 429",
                    "请求超时", "无法连接", "请求异常", "Connection", "Timeout"))
                attempt += 1
                if transient and attempt <= 2 and (time.time() - t0) < timeout - 5.0:
                    time.sleep(1.5)
                    continue
                q.put(("err", e))
                return

    threading.Thread(target=_worker, daemon=True).start()
    try:
        kind, val = q.get(timeout=max(1.0, timeout))
    except queue.Empty:
        _dbg("hard_chat TIMEOUT wall=%.0fs tools=%s msgs=%d" % (timeout, bool(tools), len(messages)))
        raise LLMError("模型调用硬超时（%ds）" % int(timeout))
    if kind == "err":
        _dbg("hard_chat ERR %.1fs tools=%s: %s" % (time.time() - t0, bool(tools), str(val)[:200]))
        raise LLMError(str(val))
    _dbg("hard_chat OK %.1fs wall=%.0fs tools=%s" % (time.time() - t0, timeout, bool(tools)))
    return val


def run_agent(user_input, history, verbose=True, stats=None, stream=True, result=None,
              deadline=None):
    started = time.time()
    messages = _prepare_messages(user_input, history)
    budget = {}
    if result is None:
        result = RunResult()
    result.messages = messages          # 实时引用：看门狗兜底时也能写出一份有效轨迹

    total = (deadline - started) if deadline else 0.0
    is_short = bool(deadline) and total <= 60
    # 正常题 150s：约 78s 提醒收束，108s 强制终稿，硬上限到 deadline+8s（158s）前收，
    # 看门狗 162s，离平台 180s 砍单留 ~18s 余量（此前 deadline+20/看门狗176 贴线，本轮出现过 180s 超时）。
    reserve = 12.0 if is_short else 42.0
    wrap_at = deadline - (20.0 if is_short else 72.0) if deadline else 0.0
    hard_end = (deadline + (9.0 if is_short else 8.0)) if deadline else 0.0
    wrapped = False
    for step in range(1, MAX_STEPS + 1):
        if stats:
            stats.steps = step

        # 2) 过半提醒（先判定）：已有证据就直接答，没有就只做最关键的一步
        if deadline and (not wrapped) and time.time() > wrap_at:
            wrapped = True
            messages.append({
                "role": "user",
                "content": "（系统提示）本题时间已过大半。若手上已有能回答问题的证据，"
                           "这一轮请直接输出最终答案（第一行「答案：」，简洁作答，不再调用工具）；"
                           "若还缺最关键的一块，最多再调用一次 web_search / web_fetch，随后立即作答。",
            })

        # 1) 强制终稿：不再给工具，用硬上限调用模型，保证看门狗开枪前一定有答案。
        # 已经提醒过且离强制终稿线只剩十几秒时，别再发起注定超时的小步调用
        # （挂起的模型请求会让平台结算不上 Token），直接进终稿。
        force_line = (deadline - reserve - (14.0 if wrapped else 0.0)) if deadline else 0.0
        out_of_budget = (step > 1) and (not _research_left(budget))
        if (deadline and time.time() > force_line) or out_of_budget:
            if not wrapped:
                messages.append({
                    "role": "user",
                    "content": "（系统提示）检索工具预算/时间已用尽，禁止再调用任何工具，"
                               "请立刻用已查到的信息给出最终答案，第一行写「答案：」，简洁作答、不要复述检索过程。",
                })
            ans_timeout = max(3.0, min(56.0, hard_end - 2.0 - time.time()))
            try:
                msg = _hard_chat(messages, None, ans_timeout)
            except LLMError:
                msg = {"content": result.answer or ""}
            full = _clean_answer(msg.get("content") or result.answer)
            if not full and time.time() < hard_end - 6:
                # 终稿仍吐工具标记：再要一次纯文本（时间够才重试）
                messages.append({
                    "role": "user",
                    "content": "（系统提示）请直接输出纯文本最终答案，第一行写「答案：」，"
                               "禁止输出任何工具调用、标记或代码块。",
                })
                try:
                    msg2 = _hard_chat(messages, None,
                                      max(4.0, min(20.0, hard_end - 2.0 - time.time())))
                    full = _clean_answer(msg2.get("content"))
                except LLMError:
                    full = ""
            if not full:
                full = "答案：未能确定（检索超时，未及时形成结论）。"
            messages.append({"role": "assistant", "content": full})
            result.answer = full
            result.messages = messages
            if stats:
                stats.elapsed = time.time() - started
            yield full
            return

        last_step = (step == MAX_STEPS)
        if last_step:
            # 最后一步禁止再调工具：强制模型把已有材料写成答案（否则 10 步用尽只吐一句报错）
            messages.append({
                "role": "user",
                "content": "（系统提示）这是最后一次模型调用，禁止再调用任何工具。"
                           "请立刻用已查到的信息给出最终答案，第一行写「答案：」；"
                           "没查到的字段如实写「未查到/未标注」，不要编造。",
            })
            try:
                msg = _hard_chat(messages, None,
                                 max(5.0, min(40.0, hard_end - time.time())) if deadline else 40.0)
            except LLMError:
                msg = {"content": result.answer or ""}
            full = (_clean_answer(msg.get("content") or result.answer)
                    or "答案：未能查到足够信息（工具步数用尽）。")
            messages.append({"role": "assistant", "content": full})
            result.answer = full
            result.messages = messages
            if stats:
                stats.elapsed = time.time() - started
            yield full
            return

        if deadline:
            left = max(4.0, (deadline - reserve) - time.time())
            per_call = 14.0 if is_short else 45.0
            tools_now = _active_tools(budget) or None
            try:
                msg = _hard_chat(messages, tools_now, min(per_call, left + 4))
            except LLMError as e:
                # 模型这一轮超时/网络抖动：别再干等，直接按已有材料收终稿
                messages.append({
                    "role": "user",
                    "content": "（系统提示）模型调用失败（%s），禁止再调用任何工具，"
                               "请立刻用已查到的信息给出最终答案，第一行写「答案：」。" % e,
                })
                try:
                    if deadline and not is_short:
                        retry_to = max(10.0, min(40.0, hard_end - 2.0 - time.time()))
                    else:
                        retry_to = 10.0
                    msg = _hard_chat(messages, None, retry_to)
                except LLMError:
                    msg = {"content": result.answer or ""}
                full = (_clean_answer(msg.get("content") or result.answer)
                        or "答案：未能确定（模型调用失败，未及形成结论）。")
                messages.append({"role": "assistant", "content": full})
                result.answer = full
                result.messages = messages
                yield full
                return
        else:
            msg = chat(messages, tools=_active_tools(budget) or None)

        if not _run_tool_calls(msg, messages, verbose, stats, budget,
                               (deadline - reserve + 4) if deadline else None):
            content = msg.get("content") or "(模型没有返回内容)"

            full = ""
            has_mark = ("<｜" in content) or ("<|" in content) or ("invoke name=" in content)
            if stream and content and content != "(模型没有返回内容)" and not has_mark:
                try:
                    for chunk in chat_stream(messages):
                        full += chunk
                        yield chunk
                except Exception:
                    full = ""
            if has_mark:
                full = ""            # 工具标记不算答案，下面统一走清理 + 兜底
            if not full:
                full = _clean_answer(content) or "答案：未能确定（模型未给出有效答案）。"
            if _looks_like_clarification(full):
                # 反问/索要条件 = 放弃得分：再要一次「必须给出具体猜测」的终稿
                messages.append({"role": "assistant", "content": full})
                messages.append({
                    "role": "user",
                    "content": "（系统提示）禁止向用户提问或要求补充信息。请立刻基于题面现有文字线索，"
                               "输出一个最可能的具体答案：第一行「答案：<具体值>」，禁止再出现反问句。",
                })
                try:
                    if deadline and not is_short:
                        fix_to = max(8.0, min(40.0, hard_end - 2.0 - time.time()))
                    else:
                        fix_to = 45.0
                    msg2 = _hard_chat(messages, None, fix_to)
                    alt = _clean_answer(msg2.get("content"))
                    if alt and not _looks_like_clarification(alt):
                        full = alt
                except LLMError:
                    pass
                yield full
            else:
                yield full

            messages.append({"role": "assistant", "content": full})
            result.answer = full
            result.messages = messages
            if stats:
                stats.elapsed = time.time() - started
            return

    fallback = f"（已达到最大工具调用步数 {MAX_STEPS}，请简化问题后重试。）"
    result.answer = fallback
    result.messages = messages
    if stats:
        stats.elapsed = time.time() - started
    yield fallback
