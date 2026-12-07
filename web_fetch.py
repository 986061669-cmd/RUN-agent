# -*- coding: utf-8 -*-
import json
import requests
from bs4 import BeautifulSoup
from .web_search import HEADERS


def web_fetch(url, max_chars=8000):
    if not url.startswith(("http://", "https://")):
        return json.dumps(
            {"ok": False, "error": "URL 必须以 http:// 或 https:// 开头"},
            ensure_ascii=False,
        )
    try:
        r = requests.get(url, headers=HEADERS, timeout=25)
        r.raise_for_status()
        if not r.encoding or r.encoding.lower() == "iso-8859-1":
            r.encoding = r.apparent_encoding
        soup = BeautifulSoup(r.text, "lxml")
        for tag in soup(
            ["script", "style", "noscript", "nav", "footer", "aside", "form", "svg"]
        ):
            tag.decompose()
        content = soup.find("article") or soup.find("main") or soup.body or soup
        lines = [ln.strip() for ln in content.get_text("\n", strip=True).splitlines() if ln.strip()]
        text = "\n".join(lines)
        title = soup.title.get_text(strip=True) if soup.title else ""
        truncated = len(text) > max_chars
        if truncated:
            text = text[:max_chars] + "\n...[内容已截断]"
        return json.dumps(
            {"ok": True, "url": url, "title": title,
             "content": text, "truncated": truncated},
            ensure_ascii=False,
        )
    except Exception as e:
        return json.dumps(
            {"ok": False, "error": f"抓取失败: {type(e).__name__}: {e}"},
            ensure_ascii=False,
        )


SCHEMA = {
    "type": "function",
    "function": {
        "name": "web_fetch",
        "description": (
            "打开指定网页并提取正文文字。"
            "当已有 URL 想读取内容，或搜索摘要不够详细时使用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "完整网址，以 http:// 或 https:// 开头"}
            },
            "required": ["url"],
        },
    },
}
