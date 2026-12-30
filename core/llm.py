# -*- coding: utf-8 -*-
import json
import time
from urllib.parse import urlparse

import requests

from . import config


class LLMError(Exception):
    pass


# 平台会派发它自己的模型名；本地直连厂商官方地址时，官方并不认这些平台模型名
# （例如官方只认 deepseek-chat）。这里只按"域名 -> 厂商通用模型名"兜底，
# 仅当前模型名被判"不存在"时换一次，跟题目无关。
_PROVIDER_MODELS = (
    ("deepseek", ["deepseek-chat"]),
    ("dashscope", ["qwen-plus"]),
    ("aliyuncs", ["qwen-plus"]),
    ("bigmodel", ["glm-4-flash"]),
    ("moonshot", ["moonshot-v1-8k"]),
    ("openai", ["gpt-4o-mini"]),
)


def _fallback_model(base_url, current):
    """厂商官方地址不认平台模型名时，给一个该厂商的通用模型名。"""
    host = (urlparse(base_url or "").hostname or "").lower()
    for key, models in _PROVIDER_MODELS:
        if key and key in host:
            for m in models:
                if m != current:
                    return m
    return None


def chat(messages, tools=None, retries=2, timeout=None):
    if not config.API_KEY:
        raise LLMError("没有配置 API_KEY，请在 .env 文件中填写。")

    payload = {
        "model": config.MODEL,
        "messages": messages,
        "temperature": 0.3,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    headers = {
        "Authorization": f"Bearer {config.API_KEY}",
        "Content-Type": "application/json",
    }

    last_err = None
    model_swapped = False
    for attempt in range(retries + 1):
        try:
            resp = requests.post(
                f"{config.API_BASE_URL}/chat/completions",
                headers=headers, json=payload,
                timeout=timeout or config.API_TIMEOUT,
            )
            if resp.status_code == 200:
                return resp.json()["choices"][0]["message"]
            try:
                err = resp.json().get("error", {})
                msg = err.get("message", "") or resp.text[:300]
            except Exception:
                msg = resp.text[:300]
            # 网关/官方不认这个模型名：换成该厂商的通用模型名再来一次（只换一次）
            if (resp.status_code in (400, 404) and not model_swapped
                    and "model" in msg.lower()):
                alt = _fallback_model(config.API_BASE_URL, config.MODEL)
                if alt:
                    config.set_credentials(model=alt)
                    payload["model"] = alt
                    model_swapped = True
                    last_err = LLMError(f"模型名 {config.MODEL} 不被接受，已换 {alt} 重试")
                    continue
            last_err = LLMError(f"API 返回 HTTP {resp.status_code}: {msg}")
            if resp.status_code in (401, 403, 404):
                break  # 这类错误重试无意义
        except requests.exceptions.Timeout:
            last_err = LLMError("请求超时")
        except requests.exceptions.ConnectionError:
            last_err = LLMError(f"无法连接到 {config.API_BASE_URL}")
        except Exception as e:
            last_err = LLMError(f"请求异常: {e}")
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))

    raise last_err or LLMError("未知错误")


def chat_stream(messages, tools=None):
    if not config.API_KEY:
        raise LLMError("没有配置 API_KEY，请在 .env 文件中填写。")

    payload = {
        "model": config.MODEL,
        "messages": messages,
        "temperature": 0.3,
        "stream": True,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    headers = {
        "Authorization": f"Bearer {config.API_KEY}",
        "Content-Type": "application/json",
    }

    try:
        resp = requests.post(
            f"{config.API_BASE_URL}/chat/completions",
            headers=headers, json=payload, timeout=config.API_TIMEOUT, stream=True,
        )
        if resp.status_code != 200:
            err_text = resp.text[:300]
            raise LLMError(f"API 返回 HTTP {resp.status_code}: {err_text}")

        for line in resp.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
                delta = chunk["choices"][0].get("delta", {})
                content = delta.get("content")
                if content:
                    yield content
            except (json.JSONDecodeError, KeyError, IndexError):
                continue
    except LLMError:
        raise
    except Exception as e:
        raise LLMError(f"流式请求异常: {type(e).__name__}: {e}")
