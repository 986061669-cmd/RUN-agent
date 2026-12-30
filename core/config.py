# -*- coding: utf-8 -*-
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv():
    path = BASE_DIR / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_dotenv()

# 跑分平台把 MITM 代理的证书放在 CURL_CA_BUNDLE，而 requests 只认 REQUESTS_CA_BUNDLE
_ca = os.getenv("CURL_CA_BUNDLE") or os.getenv("SSL_CERT_FILE")
if _ca and os.path.exists(_ca) and not os.getenv("REQUESTS_CA_BUNDLE"):
    os.environ["REQUESTS_CA_BUNDLE"] = _ca

_DEFAULT_BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"

# 环境变量优先，.env 只是兜底；顺手认 OPENAI_* 这套通用名，免得跑分平台的注入变量接不上
API_BASE_URL = (os.getenv("API_BASE_URL") or os.getenv("OPENAI_BASE_URL") or _DEFAULT_BASE).rstrip("/")
API_KEY = os.getenv("API_KEY") or os.getenv("OPENAI_API_KEY") or ""
MODEL = os.getenv("MODEL") or os.getenv("OPENAI_MODEL") or "deepseek-v4.1-flash"


def set_credentials(base_url=None, api_key=None, model=None):
    """跑分平台用命令行 --baseurl / --key 下发本题凭据，运行时覆盖 .env 的值。"""
    global API_BASE_URL, API_KEY, MODEL
    if base_url:
        API_BASE_URL = base_url.rstrip("/")
        os.environ["API_BASE_URL"] = API_BASE_URL
    if api_key:
        API_KEY = api_key
        os.environ["API_KEY"] = api_key
    if model:
        MODEL = model
        os.environ["MODEL"] = model
API_TIMEOUT = int(os.getenv("API_TIMEOUT", "120"))
MAX_STEPS = int(os.getenv("MAX_STEPS", "10"))
MAX_HISTORY = int(os.getenv("MAX_HISTORY", "20"))
