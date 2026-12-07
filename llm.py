# -*- coding: utf-8 -*-
import json
import time
import requests
from .config import API_BASE_URL, API_KEY, MODEL, API_TIMEOUT


class LLMError(Exception):
    pass


def chat(messages, tools=None, retries=2):
    if not API_KEY:
        raise LLMError("没有配置 API_KEY，请在 .env 文件中填写。")

    payload = {
        "model": MODEL,
        "messages": messages,
        "temperature": 0.3,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }

    last_err = None
    for attempt in range(retries + 1):
        try:
            resp = requests.post(
                f"{API_BASE_URL}/chat/completions",
                headers=headers, json=payload, timeout=API_TIMEOUT,
            )
            if resp.status_code == 200:
                return resp.json()["choices"][0]["message"]
            try:
                err = resp.json().get("error", {})
                msg = err.get("message", "") or resp.text[:300]
            except Exception:
                msg = resp.text[:300]
            last_err = LLMError(f"API 返回 HTTP {resp.status_code}: {msg}")
            if resp.status_code in (401, 403, 404):
                break  # 这类错误重试无意义
        except requests.exceptions.Timeout:
            last_err = LLMError("请求超时")
        except requests.exceptions.ConnectionError:
            last_err = LLMError(f"无法连接到 {API_BASE_URL}")
        except Exception as e:
            last_err = LLMError(f"请求异常: {e}")
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))

    raise last_err or LLMError("未知错误")


def chat_stream(messages, tools=None):
    if not API_KEY:
        raise LLMError("没有配置 API_KEY，请在 .env 文件中填写。")

    payload = {
        "model": MODEL,
        "messages": messages,
        "temperature": 0.3,
        "stream": True,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }

    try:
        resp = requests.post(
            f"{API_BASE_URL}/chat/completions",
            headers=headers, json=payload, timeout=API_TIMEOUT, stream=True,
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
