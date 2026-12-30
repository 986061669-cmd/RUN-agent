# -*- coding: utf-8 -*-
"""跑分协议自检：不联网、不花 token，验证 headless 输出是否符合平台要求。

平台要求（老师给的 Runner 文档）：
  1. 调用形式 `<agent> --baseurl <模型地址> --key <临时凭据> prompt "<题目>"`
  2. stdout 只输出一组 <hb_result>...</hb_result>，中间一个 JSON 对象
  3. 字段 answer（非空字符串）/ outputs（数组）/ trace（绝对路径 .jsonl）
  4. trace 每行一个对象：seq 从 0 连续、time 毫秒、role、content；工具行加 name/arguments/result
  5. 退出码 0；凭据不许出现在 stdout / trace 里

跑法：python -m pytest tests -q
"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
KEY = "sk-selftest-should-not-leak"


class _Stub(BaseHTTPRequestHandler):
    """假网关：第一次返回一次工具调用，第二次返回终稿。"""

    calls = 0

    def log_message(self, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        _Stub.calls += 1
        if _Stub.calls == 1:
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "get_datetime",
                                 "arguments": "{\"timezone\": \"Asia/Shanghai\"}"},
                }],
            }
        else:
            message = {"role": "assistant", "content": "答案：2\n\n依据：1+1=2。"}
        body = json.dumps({"choices": [{"index": 0, "message": message}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def stub_base():
    _Stub.calls = 0
    srv = HTTPServer(("127.0.0.1", 0), _Stub)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield "http://127.0.0.1:%d/v1" % srv.server_port
    finally:
        srv.shutdown()
        srv.server_close()


def _run(base, question, cwd):
    env = dict(os.environ)
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    env.pop("API_KEY", None)
    return subprocess.run(
        [sys.executable, str(ROOT / "main.py"), "--headless",
         "--baseurl", base, "--key", KEY, "prompt", question],
        cwd=str(cwd), capture_output=True, env=env, timeout=180,
    )


def test_headless_protocol(stub_base, tmp_path):
    p = _run(stub_base, "1+1 等于几？第一行写「答案：」", tmp_path)
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")

    out = p.stdout.decode("utf-8")          # 必须是合法 UTF-8
    assert out.count("<hb_result>") == 1
    assert out.count("</hb_result>") == 1
    assert out.lstrip().startswith("<hb_result>"), "标记前不该有日志：%r" % out[:80]

    payload = json.loads(out.split("<hb_result>", 1)[1].split("</hb_result>", 1)[0])
    assert sorted(payload) == ["answer", "outputs", "trace"]
    assert isinstance(payload["answer"], str) and payload["answer"].strip()
    assert isinstance(payload["outputs"], list)
    assert KEY not in out

    trace = Path(payload["trace"])
    assert trace.is_absolute() and trace.suffix == ".jsonl" and trace.is_file()
    text = trace.read_text(encoding="utf-8")
    assert KEY not in text
    lines = text.rstrip("\n").split("\n")
    assert lines and all(ln.strip() for ln in lines), "轨迹里不能有空行"

    allow_msg = {"seq", "turn", "time", "role", "content"}
    allow_tool = {"seq", "turn", "time", "role", "name", "arguments", "result"}
    roles = []
    for i, ln in enumerate(lines):
        rec = json.loads(ln)
        assert rec["seq"] == i, "seq 必须从 0 连续"
        assert isinstance(rec["time"], int), "time 必须是毫秒整数"
        roles.append(rec["role"])
        if rec["role"] == "tool":
            assert set(rec) <= allow_tool
            assert isinstance(rec["arguments"], dict)
        else:
            assert set(rec) <= allow_msg
    assert "user" in roles and "assistant" in roles


def test_headless_empty_question():
    """没题目 + stdin 是管道且立刻 EOF → 退出码 2，不吐标记。"""
    env = dict(os.environ)
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    p = subprocess.run(
        [sys.executable, str(ROOT / "main.py"), "--headless"],
        input=b"", capture_output=True, env=env, timeout=60,
    )
    assert p.returncode == 2
    assert b"<hb_result>" not in p.stdout
