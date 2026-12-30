# -*- coding: utf-8 -*-
"""无头浏览器渲染（Edge / Chrome 系统自带即可）。

微博的 m 站（status / 搜索页）与抖音主页都是 JS 挑战 + 访客 cookie 流程，
requests 拿到的只有「Sina Visitor System」或一段 JS。
用系统自带浏览器的 --headless=new --dump-dom 执行完 JS 后导出最终 DOM，
就能拿到正文、配图地址，后续照常走正文抽取 / 图片 OCR。

只在必要时（站点明确是 JS 墙，或直连得到的是验证页）才调用：
一次渲染 5~12 秒，不能当成常规抓取路径。
"""
import os
import shutil
import subprocess
import tempfile
import uuid

DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
             "Mobile/15E148 Safari/604.1")

_CANDIDATES = (
    os.environ.get("HB_BROWSER", ""),
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/microsoft-edge",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)


def _browser():
    for p in _CANDIDATES:
        if p and os.path.exists(p):
            return p
    for name in ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    return None


def available():
    return bool(_browser())


def render(url, wait_ms=8000, timeout=32, mobile=False):
    """用无头浏览器打开 url，返回渲染后的 HTML 字符串；失败返回 None。"""
    exe = _browser()
    if not exe:
        return None
    prof = os.path.join(tempfile.gettempdir(), "wb_browser_%s" % uuid.uuid4().hex[:8])
    try:
        os.makedirs(prof, exist_ok=True)
    except Exception:
        prof = tempfile.gettempdir()
    cmd = [
        exe, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
        "--disable-extensions", "--disable-background-networking", "--mute-audio",
        "--disable-logging", "--log-level=3", "--hide-scrollbars",
        "--user-data-dir=" + prof,
        "--virtual-time-budget=%d" % int(wait_ms),
        "--user-agent=" + (MOBILE_UA if mobile else DESKTOP_UA),
        "--dump-dom", url,
    ]
    kwargs = {"capture_output": True, "timeout": timeout}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.run(cmd, **kwargs)
        html = (out.stdout or b"").decode("utf-8", "ignore")
        return html if len(html) > 500 else None
    except Exception:
        return None
    finally:
        shutil.rmtree(prof, ignore_errors=True)
