#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import contextlib
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rich.panel import Panel
from rich.text import Text
from rich.live import Live

from core import config
from core.config import MAX_HISTORY
from core.agent import run_agent, AgentStats, RunResult
from core.llm import LLMError
from tools import TOOLS
from ui.display import console, show_banner, show_help
from ui.lineedit import ask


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

    if not config.API_KEY:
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
            user_input = ask().strip()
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
            console.print(f"[red]当前模型：{config.MODEL}[/red]")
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


def _read_piped(timeout=3.0):
    """把管道里的输入读干净；对方不关流时最多等 timeout 秒。"""
    buf = []

    def pump():
        try:
            buf.append(sys.stdin.read())
        except Exception:
            pass

    th = threading.Thread(target=pump, daemon=True)
    th.start()
    th.join(timeout)
    return "".join(buf).strip()


def _parse_args(argv):
    """解析跑分平台/脚本传的参数。

    平台的实际调用样子：
        <agent> --baseurl https://.../model/v1 --key pf_xxx prompt <题目文本>
    返回 (baseurl, key, question)；question 为空表示题目要走 stdin。
    """
    base = key = None
    question = None
    loose = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--headless":
            i += 1
            continue
        if a in ("--baseurl", "--base-url") and i + 1 < len(argv):
            base = argv[i + 1]
            i += 2
            continue
        if a in ("--key", "--api-key", "--apikey") and i + 1 < len(argv):
            key = argv[i + 1]
            i += 2
            continue
        if a == "prompt":
            question = " ".join(argv[i + 1:]).strip()
            break
        loose.append(a)
        i += 1
    if question is None and loose:
        question = " ".join(loose).strip()
    return base, key, question


_TRACE_CLIP = 20000      # 单条工具结果截断，避免轨迹超 4 MiB


def _clip(text, limit=_TRACE_CLIP):
    text = text if isinstance(text, str) else str(text)
    if not text:
        return "(空结果)"
    if len(text) <= limit:
        return text
    return text[:limit] + "...[已截断]"


def _trace_rows(messages, t0_ms):
    """把对话消息转成平台要求的轨迹行。

    只允许这些字段：seq / turn / time / role / content，工具行加 name / arguments / result。
    多一个字段都会被判 output_error，所以这里显式构造，不直接 dump 原消息。
    """
    calls = {}
    for m in messages:
        for tc in (m.get("tool_calls") or []):
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            if not isinstance(args, dict):
                args = {}
            calls[tc.get("id", "")] = (fn.get("name") or "unknown", args)

    rows = []
    now = t0_ms
    for m in messages:
        role = m.get("role")
        if role == "tool":
            name, args = calls.get(m.get("tool_call_id", ""), ("unknown", {}))
            rows.append({
                "seq": len(rows),
                "turn": 1,
                "time": now,
                "role": "tool",
                "name": name,
                "arguments": args,
                "result": _clip(m.get("content") or ""),
            })
        elif role in ("system", "user", "assistant"):
            rows.append({
                "seq": len(rows),
                "turn": 0 if role == "system" else 1,
                "time": now,
                "role": role,
                "content": m.get("content") or "",
            })
    if not rows:
        rows.append({"seq": 0, "turn": 1, "time": now, "role": "user", "content": ""})
    return rows


def _write_trace(rows, path, limit=3_500_000):
    """写 jsonl；总长逼近上限时从工具结果开始砍。"""
    while True:
        body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
        if len(body.encode("utf-8")) <= limit:
            break
        longest = max((r for r in rows if r["role"] == "tool"),
                      key=lambda r: len(r["result"]), default=None)
        if not longest or len(longest["result"]) <= 500:
            break
        longest["result"] = longest["result"][: len(longest["result"]) // 2] + "...[已截断]"
    # 不用 Path.write_text(newline=...)：3.10 以下没这个参数，会直接抛异常把整题搞挂
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)


def _pick_trace_path():
    """给一个绝对、可写、退出后仍可读的 .jsonl 路径（先临时目录，再启动目录）。"""
    name = "hb_trace_%d.jsonl" % os.getpid()
    for base in (tempfile.gettempdir(), os.getcwd()):
        try:
            f = (Path(base) / name).resolve()
            f.write_text("", encoding="utf-8")
            return f
        except Exception:
            continue
    return (Path.cwd() / name).resolve()


def _scrub(obj, secret):
    """凭据不许出现在输出/轨迹里；顺手过一遍字符串字段。"""
    if not secret:
        return obj
    if isinstance(obj, str):
        return obj.replace(secret, "[REDACTED]")
    if isinstance(obj, dict):
        return {k: _scrub(v, secret) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v, secret) for v in obj]
    return obj


_EMIT_LOCK = threading.Lock()
_EMITTED = []


def _emit_result(result, key, started_ms, trace_path, fallback, stream=None):
    """输出唯一一份 <hb_result>（主流程与超时看门狗共用，先到先得）。"""
    with _EMIT_LOCK:
        if _EMITTED:
            return False
        _EMITTED.append(True)
        answer = (result.answer or "").strip() or fallback
        if "<｜" in answer or "<|" in answer:
            # 无工具调用轮次里模型偶尔把工具调用标记当正文吐出来：从第一个标记起整段截掉
            import re as _re
            for _m in ("<｜", "<|"):
                _i = answer.find(_m)
                if _i != -1:
                    answer = answer[:_i].strip()
                    break
            answer = _re.sub(r"\s{2,}", " ", answer).strip() or fallback
        if key:
            answer = answer.replace(key, "[REDACTED]")
        try:
            rows = _scrub(_trace_rows(result.messages or [], started_ms), key)
            _write_trace(rows, trace_path)
        except Exception:
            pass
        payload = {"answer": answer, "outputs": [], "trace": str(trace_path)}
        out = "<hb_result>" + json.dumps(payload, ensure_ascii=False) + "</hb_result>\n"
        stream = stream or sys.stdout
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
        stream.write(out)
        stream.flush()
        return True


def _start_watchdog(result, key, started_ms, trace_path, budget, stream=None):
    """兜底：到点还没答完就直接交当前草稿。模型网关/抓取卡死时不会耗到平台 180s 限时。"""
    done = threading.Event()

    def _run():
        # 预检限 60s：42s 预算 + 11s 缓冲；正式题限 180s：150s 预算 + 12s 缓冲给终稿模型调用，
        # 加 Python 启动开销仍离 180s 有 ~15s 余量（12-27 第一轮曾因 176s 看门狗贴线被平台判 180s 超时）
        grace = 11.0 if budget <= 60 else 12.0
        time.sleep(max(1.0, budget + grace))
        if done.is_set():
            return
        _emit_result(result, key, started_ms, trace_path,
                     "答案：未能确定（本题检索/推理超时，未及时形成结论）。", stream)
        os._exit(0)

    t = threading.Thread(target=_run, name="hb-watchdog", daemon=True)
    t.start()
    return done


def headless():
    """跑分模式：一道题进，按平台协议吐 <hb_result>，退出码 0。

    平台调用形式：<agent> --baseurl <模型地址> --key <临时凭据> prompt "<题目>"
    题目也可能走 stdin。答案写 stdout 的 <hb_result> 标记里，轨迹写 jsonl。
    """
    started_ms = int(time.time() * 1000)
    base, key, text = _parse_args(sys.argv[1:])
    if base or key:
        config.set_credentials(base, key)

    if not text:
        try:
            if not sys.stdin.isatty():
                text = _read_piped()
        except Exception:
            text = ""
    if not text:
        sys.stderr.write("empty question\n")
        return 2
    if not config.API_KEY:
        sys.stderr.write("API_KEY missing\n")
        return 1

    result = RunResult()
    # 平台预检（"1+1 等于几？"）限时 60s，必须用短预算；正式题单题限 180s，
    # 给到 150s 让翻页统计/多入口核对这类题跑得完（看门狗 161s < 180s）。
    q = text.strip()
    probe = ("1+1" in q or "1＋1" in q) and len(q) < 40
    budget = float(os.environ.get("HB_BUDGET", "42" if probe else "150"))
    trace_path = _pick_trace_path()
    real_stdout = sys.stdout   # redirect_stdout 是全局的，看门狗必须写回原始 stdout
    done = _start_watchdog(result, key, started_ms, trace_path, budget, real_stdout)
    # stdout 只留一组 <hb_result>：库/工具万一有 print，一律赶到 stderr
    sink = sys.stderr or open(os.devnull, "w", encoding="utf-8")
    try:
        # 平台网关只返回完整 JSON，这里必须走非流式
        with contextlib.redirect_stdout(sink):
            for _ in run_agent(text, [], verbose=False, stream=False, result=result,
                               deadline=time.time() + budget):
                pass
    except LLMError as e:
        sys.stderr.write("LLMError: %s\n" % e)
    except Exception as e:
        sys.stderr.write("%s: %s\n" % (type(e).__name__, e))
    finally:
        done.set()
    _emit_result(result, key, started_ms, trace_path,
                 "答案：未能确定（本题未能在预算内形成结论）。", real_stdout)
    return 0


if __name__ == "__main__":
    _argv = sys.argv[1:]
    if ("--headless" in _argv or "--baseurl" in _argv or "prompt" in _argv
            or os.environ.get("AGENT_HEADLESS")):
        sys.exit(headless())
    sys.exit(main())
