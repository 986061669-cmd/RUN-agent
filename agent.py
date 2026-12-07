# -*- coding: utf-8 -*-
import json
import time
from dataclasses import dataclass, field
from datetime import datetime

from rich.console import Console

from .config import MAX_STEPS
from .llm import chat, chat_stream
from tools import TOOLS, execute_tool

console = Console()

SYSTEM_PROMPT_TMPL = """你是一个专业、靠谱、有点幽默的命令行 AI 智能体。
你拥有 6 个工具：web_search、web_fetch、calculator、get_datetime、wikipedia、translate。

【当前真实日期】{today}（{weekday}）。你的训练数据可能停留在更早的时间，
凡涉及 {year} 年的新闻、事件、人物、价格、影视、赛事，一律以搜索结果为准，不要用旧记忆回答。

【时间锚点 —— 容易错的地方】
- 问"最近 / 今年 / 期间"发生的事，默认按 {year} 年去搜，不要默认成去年的那一届、那一次。
- 搜出来的内容如果明显是 {last_year} 年或更早的旧闻，要意识到"这可能是上一届"，重新搜 {year} 年的版本。
- 不确定事件发生在哪一年，就先搜事件本身（如「APEC {year}」）确认时间地点，再搜细节。
- 举例：APEC 第 33 次领导人非正式会议是 {year} 年 11 月 18—19 日在中国深圳办的，
  第 32 次是 {last_year} 年 10 月底在韩国庆州办的。问"APEC 期间"要先分清是哪一届。

【回答规则】
1. 用中文回答，Markdown 格式，先给结论，再给依据，条理清楚。
2. 事实类问题（新闻、人物、账号、价格、数据、网络热梗、流行语、影视赛事）必须先 web_search，
   绝不凭记忆编造；很多词在当下有了新含义（例如"词元"现在主要指大模型的 Token），必须搜确认。
3. 不许编造细节：答案里的具体菜名、数字、日期、账号、机构名，必须能在搜索结果原文里找到依据。
   找不到依据就写"公开资料里没查到这一点"，绝对不要补一个看起来合理的说法。
   如果媒体已经给出说法（即使措辞是"很可能是/或是猜测"），可以据此回答，但要说清这是媒体的说法、
   不是官方定论——不要因为"不够权威"就把已经查到的答案丢掉。
4. 多跳问题要拆开搜：
   - "某事件中某人说了什么" → 先搜事件，再从结果里找细节；
   - "某博主的老公是谁" → 先搜本人，再搜伴侣/关联账号；
   - "某词为什么这么叫" → 先搜词，再搜出处。
5. 搜索结果明显无关（比如搜人名却返回字典词条、搜事件却返回地图）说明这次搜索失败，
   换关键词重搜：加限定词（抖音/微博/知乎/{year}）、补上人物身份、去掉口语化尾巴。
   英文关键词搜不到时，改用中文关键词再搜一次（国内媒体对海外消息通常有中文报道）。
6. 确实搜不到就诚实说明，给出最接近的信息和可继续查的方向，不要硬编。
7. 用户要链接时：优先给搜索结果里的真实 URL；没有直达链接，就给一个能打开的搜索页
   （如 https://www.douyin.com/search/关键词），并注明"这是搜索页，不是原视频"。

【工具用法】
- web_search：先把问题提炼成 2~4 个关键词再搜，例如问"APEC 期间川普赞美的带帽子美食"
  就搜「APEC 川普 帽子 美食」，不要整句照搬（整句问句容易被搜索引擎拆错词、搜出无关结果）。
  搜不到就换一组关键词（换同义词、加平台名、加年份）。同一组关键词不要重复搜。
- web_fetch：搜索摘要不足以回答时，打开最相关的 1~2 条链接读正文（优先新闻、百科、知乎）。
- wikipedia：查"这个东西是什么"时用（人物、作品、机构、流行语的定义和背景），中文词条秒回；
  问的是最新动态、具体账号、链接、价格，就不要用它，直接用 web_search。
  另外 web_search 的返回里带 background 字段时，那是同一套百科定义，直接参考即可，不必再调 wikipedia。
- calculator 算数，get_datetime 查时间，translate 翻译。

【效率约束 —— 直接影响体验】
- 单个问题的预算：web_search 最多 3 次（每次必须换角度），web_fetch 最多 2 次。
- 搜索一旦返回了能回答问题的信息，立刻停止搜索、组织答案，不要为了"更全"反复搜。
- 普通问题 0~1 次工具调用，复杂问题 2~4 次。"""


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
TOOL_BUDGET = {"web_search": 3, "web_fetch": 2}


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


def _run_tool_calls(msg, messages, verbose, stats, budget=None):
    tool_calls = msg.get("tool_calls") or []
    if not tool_calls:
        return False
    messages.append(msg)
    budget = budget if budget is not None else {}
    for tc in tool_calls:
        fn = tc.get("function", {})
        name = fn.get("name", "")
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        limit = TOOL_BUDGET.get(name)
        if limit is not None and budget.get(name, 0) >= limit:
            result = json.dumps(
                {"ok": False, "error": f"{name} 的调用次数已用完，禁止继续搜索，"
                                       "请立即基于已经拿到的信息组织最终答案。"},
                ensure_ascii=False,
            )
            if verbose:
                console.print(f"  [dim]· {name} 超出预算，跳过[/dim]")
            messages.append({
                "role": "tool",
                "tool_call_id": tc.get("id", ""),
                "content": result,
            })
            continue
        if verbose:
            preview = json.dumps(args, ensure_ascii=False)[:90]
            console.print(f"  [red]⚙ 调用工具[/red] [bold]{name}[/bold] {preview}")
        t0 = time.time()
        result = execute_tool(name, args)
        cost = time.time() - t0
        if limit is not None:
            budget[name] = budget.get(name, 0) + 1
        if verbose:
            ok = "✓" if '"ok": true' in result else "✗"
            console.print(
                f"  [yellow]{ok} 返回[/yellow] {len(result)} 字符 · {name} "
                f"[dim]({cost:.1f}s)[/dim]"
            )
        if stats:
            stats.tool_calls += 1
            stats.tools_used.append(name)
        messages.append({
            "role": "tool",
            "tool_call_id": tc.get("id", ""),
            "content": result,
        })
    return True


def run_agent(user_input, history, verbose=True, stats=None, stream=True, result=None):
    started = time.time()
    messages = _prepare_messages(user_input, history)
    budget = {}
    if result is None:
        result = RunResult()

    for step in range(1, MAX_STEPS + 1):
        if stats:
            stats.steps = step
        msg = chat(messages, tools=TOOLS)

        if not _run_tool_calls(msg, messages, verbose, stats, budget):
            content = msg.get("content") or "(模型没有返回内容)"

            full = ""
            if stream and content and content != "(模型没有返回内容)":
                try:
                    for chunk in chat_stream(messages):
                        full += chunk
                        yield chunk
                except Exception:
                    full = ""
            if not full:
                full = content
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
