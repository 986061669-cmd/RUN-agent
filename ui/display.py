# -*- coding: utf-8 -*-
import io
import os
import sys
import time
from rich.console import Console
from rich.text import Text
from rich.markdown import Markdown
from rich.live import Live

from .banner import logo_art, LETTER_COUNT, LETTERS
from core.config import MODEL, API_BASE_URL

console = Console()

RAINBOW = ["bright_red", "orange1", "bright_yellow", "bright_green",
           "bright_cyan", "bright_blue", "bright_magenta"]
LAMP_GAP = 7
LAMP_CHAR = "●"
LINE_CHAR = "─"


def _lamp_style(k):
    return "bold " + RAINBOW[k % len(RAINBOW)]


def _wire(t, length, start=0):
    for i in range(length):
        pos = start + i
        if pos % LAMP_GAP == 0:
            t.append(LAMP_CHAR, style=_lamp_style(pos // LAMP_GAP))
        else:
            t.append(LINE_CHAR, style="dim")


def rainbow_word(s, start=0):
    t = Text()
    for i, ch in enumerate(s):
        t.append(ch, style=_lamp_style(i + start))
    return t


def _border(left, right, inner, title=None, start=0):
    t = Text()
    t.append(left, style="dim")
    if title:
        s = " " + title + " "
        half = (inner - len(s)) // 2
        _wire(t, half, start)
        t.append(s, style="bold white")
        _wire(t, inner - len(s) - half, start + half + len(s))
    else:
        _wire(t, inner, start)
    t.append(right, style="dim")
    return t


def rainbow_panel(lines, title=None, pad=2, min_width=0):
    rows = [ln if hasattr(ln, "cell_len") else Text(str(ln)) for ln in lines]
    inner = max(max((r.cell_len for r in rows), default=0), min_width)
    box_w = inner + pad * 2
    out = Text()
    out.append(_border("╭", "╮", box_w, title, 0))
    out.append("\n")
    for idx, ln in enumerate(rows):
        is_lamp = idx % LAMP_GAP == 0
        style = _lamp_style(idx // LAMP_GAP) if is_lamp else "dim"
        ch = "┃" if is_lamp else "│"
        out.append(ch, style=style)
        out.append(" " * pad)
        out.append(ln)
        out.append(" " * max(0, box_w - pad - ln.cell_len))
        out.append(ch, style=style)
        out.append("\n")
    out.append(_border("╰", "╯", box_w, None, 0))
    return out


BLINK_STEP = 0.07      # 每个字母灯亮起的间隔
BLINK_HOLD = 0.5       # 24 个全亮后停留
BLINK_RUN = 0.28       # 单独闪 R / U / N 的间隔
BLINK_WORD = 0.45      # 三个字母一起亮
BLINK_DARK = 0.25      # 暗场停顿
BLINK_MAX = float(os.environ.get("BANNER_SECONDS", "10"))   # 只有 0 有意义：关掉动画，直接静态出图

RUN_IDX = tuple(LETTERS.index(c) for c in "RUN")


def _pressed():
    """有没有按键在等着（不读走，留给后面的输入）。"""
    try:
        import msvcrt
        return msvcrt.kbhit()
    except Exception:
        try:
            import select
            return bool(select.select([sys.stdin], [], [], 0)[0])
        except Exception:
            return False


def _cycle():
    """一遍表演：24 个字母挨个点亮 → 只闪一轮 R U N → 三个一起亮。"""
    frames = [(frozenset(range(i)), BLINK_STEP) for i in range(1, LETTER_COUNT + 1)]
    frames.append((frozenset(range(LETTER_COUNT)), BLINK_HOLD))
    for idx in RUN_IDX:
        frames.append((frozenset({idx}), BLINK_RUN))
    frames.append((frozenset(RUN_IDX), BLINK_WORD))
    frames.append((frozenset(), BLINK_DARK))
    return frames


_PLAYED = False     # 整个进程只播一次，任何情况下都不重播


def _blink_run():
    """逐个点亮 24 个字母，再让 R U N 闪一轮，播完就定格（绝不重播）；按任意键停。
    返回 True 表示已经画过 banner；False 表示需要调用方自己静态打印。"""
    global _PLAYED
    if _PLAYED:
        return True
    _PLAYED = True
    if (os.environ.get("NO_BLINK") or BLINK_MAX <= 0
            or not console.is_terminal or console.legacy_windows):
        return False
    all_on = frozenset(range(LETTER_COUNT))
    try:
        with Live(logo_art(console.width, frozenset()), console=console,
                  auto_refresh=False, transient=False) as live:
            for lit, wait in _cycle():
                live.update(logo_art(console.width, lit), refresh=True)
                time.sleep(wait)
                if _pressed():
                    break
            live.update(logo_art(console.width, all_on), refresh=True)
        return True
    except Exception:
        return False


def show_banner():
    console.print()
    if not _blink_run():
        console.print(logo_art(console.width), end="")
    console.print()
    eng = "A I   A G E N T"
    lead = (45 - len(eng)) // 2
    t = Text(" " * max(0, lead))
    t.append(rainbow_word(eng, 2))
    console.print(t)
    console.print()
    lines = [
        Text.assemble(
            ("  AI Agent", "bold bright_red"),
            ("  ·  搜索 / 抓取 / 计算 / 百科 / 翻译 / 对话", "white"),
        ),
        Text.assemble(("  模型  ", "dim"), (MODEL, "bold red")),
        Text.assemble(("  接口  ", "dim"), (API_BASE_URL, "red")),
        Text.assemble(("  工具  ", "dim"), ("7 个 · 输入 tools 查看", "bold yellow")),
    ]
    console.print(rainbow_panel(lines, title="AGENT", pad=2,
                                min_width=max(0, min(console.width, 91) - 4)))
    console.print("[dim]输入问题开始对话 · help 查看命令 · exit 退出[/dim]")
    bar = Text()
    _wire(bar, min(console.width, 91))
    console.print(bar)


def show_help():
    body = (
        "[bold]命令行用法[/bold]\n"
        "  直接输入问题      向助手提问（自动判断并调用工具）\n"
        "  help / ?          显示帮助\n"
        "  tools             列出全部 7 个工具\n"
        "  clear             清空对话历史\n"
        "  model             显示当前模型\n"
        "  exit / quit       退出程序\n\n"
        "[bold]编辑与历史[/bold]\n"
        "  ← →  Home  End    行内移动光标，可在任意位置插入\n"
        "  Backspace  Del    删掉光标前 / 后的一个字\n"
        "  ↑  ↓              翻看历史输入（存于 ~/.run_agent_history）\n"
        "  Ctrl+A / E        跳到行首 / 行尾\n"
        "  Ctrl+U / K        删到行首 / 删到行尾\n"
        "  Ctrl+W  Ctrl+L    删除前一个词 / 清屏\n\n"
        "[bold]可用工具（7 个）[/bold]\n"
        "  🔍 web_search     多源实时搜索（头条 / Bing / 360 / B 站）\n"
        "  🔥 trending       各平台实时热榜（微博 / 抖音 / 头条）\n"
        "  📄 web_fetch      打开网页并精读正文\n"
        "  🧮 calculator     安全的数学计算\n"
        "  🕐 get_datetime   查询日期时间星期（多时区）\n"
        "  📚 wikipedia      维基百科权威词条简介\n"
        "  🌐 translate      多语言翻译\n\n"
        "[bold]能力[/bold]\n"
        "  · 多轮对话，记住上下文和工具结果\n"
        "  · 逐字流式输出，回答更流畅\n"
        "  · 基于真实搜索结果回答，不编造\n"
        "  · 自动识别网络流行语 / 热梗并搜索确认"
    )
    lines = [Text.from_markup(x) for x in body.split("\n")]
    console.print(rainbow_panel(lines, title="HELP", pad=2))


def show_answer(answer):
    console.print()
    tmp = Console(file=io.StringIO(), record=True, width=max(40, console.width - 8))
    tmp.print(Markdown(answer))
    raw = tmp.export_text(clear=False)
    text = raw if hasattr(raw, "plain") else Text(raw)
    lines = [ln for ln in text.split("\n")]
    while lines and not lines[-1].plain.strip():
        lines.pop()
    console.print(rainbow_panel(lines or [Text("")], title="AI", pad=2))
    console.print()
