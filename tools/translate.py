# -*- coding: utf-8 -*-
import json
from urllib.parse import quote
import requests


def translate(text, target_lang="zh-CN", source_lang="autodetect"):
    if not text or not str(text).strip():
        return json.dumps({"ok": False, "error": "待翻译文本为空"}, ensure_ascii=False)
    text = str(text)[:1000]  # 限制长度
    if source_lang.lower() in ("auto", "autodetect", ""):
        source_lang = "autodetect"
    pair = f"{source_lang}|{target_lang}"
    try:
        url = (
            "https://api.mymemory.translated.net/get"
            f"?q={quote(text)}&langpair={quote(pair)}"
        )
        r = requests.get(url, timeout=20)
        data = r.json()
        translated = data.get("responseData", {}).get("translatedText", "")
        if not translated or "INVALID" in translated.upper():
            return json.dumps(
                {"ok": False, "error": "翻译失败，请检查语言代码"},
                ensure_ascii=False,
            )
        return json.dumps({
            "ok": True,
            "source": text,
            "target_lang": target_lang,
            "translated": translated,
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps(
            {"ok": False, "error": f"翻译失败: {type(e).__name__}: {e}"},
            ensure_ascii=False,
        )


SCHEMA = {
    "type": "function",
    "function": {
        "name": "translate",
        "description": (
            "把文本翻译成指定语言。用于用户要求翻译、或需要理解外语内容时。"
            "target_lang 常用值：zh-CN(简体中文)/en(英语)/ja(日语)/ko(韩语)/fr(法语)。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "待翻译文本"},
                "target_lang": {"type": "string", "description": "目标语言代码，默认 zh-CN"},
                "source_lang": {"type": "string", "description": "源语言代码，默认 autodetect 自动检测"}
            },
            "required": ["text"],
        },
    },
}
