# -*- coding: utf-8 -*-
"""图片文字识别（OCR）。

榜单海报、公告截图、图表里的数字只有图片里有，纯文本抓取拿不到。
优先用 rapidocr-onnxruntime（快，约 2s/张），没有则退回 easyocr；都没装时
web_fetch 照常工作（只是没有 ocr 能力）。模型只在进程内初始化一次，结果按图片字节缓存。
"""
import hashlib
import io
import threading

_lock = threading.Lock()
_engine = None
_engine_tried = False
_reader = None
_cache = {}
_rapid_ok = None


def _has_rapid():
    global _rapid_ok
    if _rapid_ok is None:
        try:
            import rapidocr_onnxruntime  # noqa: F401
            _rapid_ok = True
        except Exception:
            _rapid_ok = False
    return _rapid_ok


def available():
    if _has_rapid():
        return True
    try:
        import easyocr  # noqa: F401
        return True
    except Exception:
        return False


def _get_engine():
    global _engine, _engine_tried
    if _engine is None and not _engine_tried:
        _engine_tried = True
        try:
            from rapidocr_onnxruntime import RapidOCR
            _engine = RapidOCR()
        except Exception:
            _engine = None
    return _engine


def _get_reader():
    global _reader
    if _reader is None:
        import easyocr
        _reader = easyocr.Reader(["ch_sim", "en"], gpu=False, verbose=False)
    return _reader


def _ocr_rapid(data):
    engine = _get_engine()
    if engine is None:
        return None
    res, _ = engine(data)
    lines = []
    for row in (res or []):
        try:
            lines.append(str(row[1]).strip())
        except Exception:
            continue
    return "\n".join(s for s in lines if s)


def _ocr_easyocr(data):
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im = im.convert("RGB")
    w, h = im.size
    if w < 10 or h < 10:
        return ""
    # 榜单长图缩得比较小：整体放大到宽 1100 左右，小字才认得出
    if w < 1100:
        scale = min(3.0, 1100.0 / w)
        im = im.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
    arr = np.array(im)
    with _lock:
        reader = _get_reader()
        lines = reader.readtext(arr, detail=0, paragraph=False)
    return "\n".join(str(s).strip() for s in lines if s and str(s).strip())


def ocr_bytes(data):
    """识别图片字节里的文字，按行返回；失败/没装 OCR 返回空字符串。"""
    if not data:
        return ""
    key = hashlib.md5(data).hexdigest()
    if key in _cache:
        return _cache[key]
    text = ""
    try:
        if _has_rapid():
            try:
                text = _ocr_rapid(data) or ""
            except Exception:
                text = ""
        if not text and not _has_rapid():
            text = _ocr_easyocr(data)
    except Exception:
        text = ""
    _cache[key] = text
    return text
