# -*- coding: utf-8 -*-
"""模型名兜底：平台派发的模型名在厂商官方地址上不认时，按域名换一次通用名。

老师要求"命令行先在 ds 官网跑通"：本地直连 api.deepseek.com 时，官方只认
deepseek-chat 这类名字，不认平台自己的 deepseek-v4.1-flash。这里验证换名逻辑。
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from core import config, llm


def test_provider_model_mapping():
    assert llm._fallback_model("https://api.deepseek.com", "deepseek-v4.1-flash") == "deepseek-chat"
    assert llm._fallback_model("https://api.deepseek.com/v1", "deepseek-chat") is None
    assert llm._fallback_model("https://dashscope.aliyuncs.com/compatible-mode/v1",
                              "deepseek-v4.1-flash") == "qwen-plus"
    assert llm._fallback_model("http://127.0.0.1:8000/v1", "x") is None


class _Pick(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        model = body.get("model")
        _Pick.seen.append(model)
        if model != "stub-model":
            payload = {"error": {"message": "Model Not Exist", "type": "invalid_request_error"}}
            data = json.dumps(payload).encode()
            self.send_response(400)
        else:
            data = json.dumps({"choices": [{"message": {"role": "assistant", "content": "ok"}}]}).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_chat_swaps_model_once(monkeypatch):
    _Pick.seen = []
    srv = HTTPServer(("127.0.0.1", 0), _Pick)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = "http://127.0.0.1:%d/v1" % srv.server_port
        monkeypatch.setattr(llm, "_PROVIDER_MODELS", (("127.0.0.1", ["stub-model"]),))
        monkeypatch.setattr(config, "API_TIMEOUT", 10)
        config.set_credentials(base, "sk-test", "bad-model")
        msg = llm.chat([{"role": "user", "content": "hi"}])
        assert msg["content"] == "ok"
        assert _Pick.seen == ["bad-model", "stub-model"]
        assert config.MODEL == "stub-model"     # 换过就记住，后续请求不再试错
    finally:
        srv.shutdown()
        srv.server_close()
