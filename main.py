#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rich.panel import Panel
from rich.text import Text
from rich.live import Live

from core.config import API_KEY, MODEL, MAX_HISTORY
from core.agent import run_agent, AgentStats, RunResult
from core.llm import LLMError
from tools import TOOLS
from ui.display import console, show_banner, show_help


def stream_answer(chunks):
    full = ""
    console.print()
    console.print("[bold bright_red]AI ❯ [/bold bright_red]")
    try:
        with Live(
            Text(""), console=console, refresh_per_second=15,
            vertical_overflow="visible",
        ) as live:
            for chunk in chunks:
                full += chunk
                live.update(Text(full, style="white"))
    except Exception:
        pass
    console.print()
    return full


def main():
    show_banner()

    if not API_KEY:
        console.print(Panel(
            "[bold red]没有检测到 API_KEY！[/bold red]\n\n"
            "请在 .env 文件里写入：API_KEY=你的密钥\n然后重新启动。",
            title="配置缺失", border_style="red", padding=(1, 2),
        ))
        return 1

    history = []
    total_turns = 0
    started = time.time()

    while True:
        try:
            user_input = console.input("[bold bright_yellow]你 ❯ [/bold bright_yellow]").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]再见！[/dim]")
            break

        if not user_input:
            continue

        cmd = user_input.lower()
        if cmd in ("exit", "quit", "bye", "退出"):
            mins = (time.time() - started) / 60
            console.print(
                f"[dim]本次对话 {total_turns} 轮 · 用时 {mins:.1f} 分钟 · 再见！[/dim]"
            )
            break
        if cmd in ("help", "帮助", "?"):
            show_help()
            continue
        if cmd in ("clear", "清空"):
            history = []
            console.print("[dim]对话历史已清空。[/dim]")
            continue
        if cmd == "model":
            console.print(f"[red]当前模型：{MODEL}[/red]")
            continue
        if cmd == "tools":
            for t in TOOLS:
                fn = t["function"]
                console.print(f"  [red]·[/red] [bold]{fn['name']}[/bold] — {fn['description'][:60]}")
            continue

        console.print("[dim]💭 思考中…[/dim]")
        stats = AgentStats()
        result = RunResult()
        try:
            gen = run_agent(
                user_input, history, verbose=True,
                stats=stats, stream=True, result=result,
            )
            stream_answer(gen)
            answer = result.answer
        except LLMError as e:
            console.print(f"[bold red]出错：{e}[/bold red]")
            continue
        except Exception as e:
            console.print(f"[bold red]未预期错误：{type(e).__name__}: {e}[/bold red]")
            continue

        history = result.messages
        total_turns += 1

        console.print()
        console.print(stats.brief())
        console.print()

        if len(history) > MAX_HISTORY:
            # 必须从一条 user 消息开始裁，否则会留下孤立的 tool 消息，接口直接报错
            cut = len(history) - MAX_HISTORY
            while cut < len(history) and history[cut].get("role") != "user":
                cut += 1
            head = [m for m in history[:cut] if m.get("role") == "system"]
            history = head + history[cut:]

    return 0


if __name__ == "__main__":
    sys.exit(main())
