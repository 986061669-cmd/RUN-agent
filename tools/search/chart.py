"""折线图曲线读取：给「哪几个 x 点上橙线高于蓝线」这类题提供像素级的曲线高低表。

纯文本链路读不了图，OCR 只能认出坐标轴刻度数字。这里对典型的 matplotlib 折线图做启发式解析：
找坐标边框 → 按颜色分出曲线（取最大连通域，丢弃图例短线）→ 检测 x 轴刻度 → 用 OCR 里的整数刻度
推断刻度值 → 在每个整数 x 上比较各颜色曲线的上下位置。

只在能稳定识别出「白底 + 坐标框 + ≥2 条彩色曲线 + ≥3 个等距刻度」时返回结果，
其余图片返回 None（不影响原来的 OCR 文本）。
"""
from __future__ import annotations


def _components(mask):
    """8 连通域标记，返回 [(像素数, [(y,x)...]), ...]，按大小降序。"""
    h, w = mask.shape
    seen = set()
    comps = []
    import numpy as np  # noqa: F401
    ys, xs = np.where(mask)
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if (y0, x0) in seen:
            continue
        stack = [(y0, x0)]
        seen.add((y0, x0))
        pts = []
        while stack:
            y, x = stack.pop()
            pts.append((y, x))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and (ny, nx) not in seen:
                        seen.add((ny, nx))
                        stack.append((ny, nx))
        comps.append(pts)
    comps.sort(key=len, reverse=True)
    return comps


def _color_name(r, g, b):
    if r > 180 and g < 140 and b < 120:
        return "red"
    if r > g + 20 and g > b + 20:
        return "orange"
    if b > r + 25 and b >= g:
        return "blue"
    if g > r + 20 and g > b + 10:
        return "green"
    if r > g + 30 and b > g + 30:
        return "purple"
    if g > r + 20 and b > r + 20:
        return "cyan"
    return ""


def _infer_ticks(ints, n):
    """由 OCR 到的整数（如 10,15,20,25,30）和刻度个数 n 推出完整刻度序列。"""
    ints = sorted(set(ints))
    if not ints:
        return None
    if len(ints) == 1:
        step = ints[0] if ints[0] > 0 else None
        return [i * step for i in range(n)] if step else None
    diffs = sorted({abs(b - a) for i, a in enumerate(ints) for b in ints[i + 1:]})
    from math import gcd
    step = 0
    for d in diffs:
        step = gcd(step, d)
        if step == 1:
            break
    if step <= 0:
        return None
    # 所有整数应落在同一 mod step 的等差数列上，且序列长度能覆盖 n 个刻度
    residue = ints[0] % step
    if any(v % step != residue for v in ints):
        # 尝试非整除间距：直接取最小差作 step，检查能否覆盖
        step = diffs[0]
        residue = ints[0] % step
        if any(v % step != residue for v in ints):
            return None
    start = residue
    while start + (n - 1) * step < ints[-1]:
        start += step
    # 向前延伸，使序列恰好 n 个且包含所有已识别值
    while start >= step and start + (n - 1) * step >= ints[-1] and start - step >= 0:
        if start + (n - 1) * step - step >= ints[-1]:
            start -= step
        else:
            break
    vals = [start + i * step for i in range(n)]
    if not all(v in vals for v in ints):
        return None
    return vals


def analyze_chart(data, ocr_text=""):
    """返回 {'x_ticks': [...], 'colors': [...], 'higher': {'x': 'orange'|'blue'|'tie'|'?'}} 或 None。"""
    try:
        import io
        import re
        import numpy as np
        from PIL import Image

        im = Image.open(io.BytesIO(data)).convert("RGB")
        a = np.asarray(im).astype(int)
        h, w, _ = a.shape
        if h < 120 or w < 160 or h > 2000 or w > 2500:
            return None
        R, G, B = a[:, :, 0], a[:, :, 1], a[:, :, 2]
        mx = a.max(2)
        mn = a.min(2)
        sat = mx - mn
        if (mx > 240).mean() < 0.55:
            return None

        dark = mx < 130
        rowsum = dark.sum(1)
        colsum = dark.sum(0)
        rows = [i for i in range(h) if rowsum[i] > 0.5 * w]
        cols = [i for i in range(w) if colsum[i] > 0.4 * h]
        if len(rows) < 1 or len(cols) < 1:
            return None
        bottom = max(rows)
        left = min(cols)
        right = max(cols)
        top = min(rows)
        if bottom - top < 80 or right - left < 120:
            return None

        inner = np.zeros((h, w), dtype=bool)
        inner[max(0, top + 2):bottom - 1, left + 2:right - 1] = True
        color_mask = (sat > 38) & (mx > 90) & inner
        if color_mask.sum() < 120:
            return None

        # 像素分色
        masks = {}
        ys, xs = np.where(color_mask)
        for y, x in zip(ys.tolist(), xs.tolist()):
            nm = _color_name(int(R[y, x]), int(G[y, x]), int(B[y, x]))
            if nm:
                masks.setdefault(nm, []).append((y, x))
        series = {}
        for nm, pts in masks.items():
            if len(pts) < 80:
                continue
            m = np.zeros((h, w), dtype=bool)
            for y, x in pts:
                m[y, x] = True
            comps = _components(m)
            if not comps:
                continue
            # 曲线常被数据点/交叉断成几段：除「细短水平线」（图例色块）外都合并
            keep = []
            for c in comps:
                ys_c = [p[0] for p in c]
                xs_c = [p[1] for p in c]
                span_x = max(xs_c) - min(xs_c)
                span_y = max(ys_c) - min(ys_c)
                if span_x < 0.1 * (right - left) and span_y <= 6:
                    continue
                keep.extend(c)
            curve = {}
            for y, x in keep:
                curve.setdefault(x, []).append(y)
            ys_by_x = {x: float(np.mean(v)) for x, v in curve.items()}
            if len(ys_by_x) >= 0.25 * (right - left):
                series[nm] = ys_by_x
        if len(series) < 2:
            return None

        # x 轴刻度：底部边框下方 1..8 像素处的短竖线
        tick_cols = []
        band = dark[bottom + 1:min(h, bottom + 9), :]
        if band.size:
            cols_any = np.where(band.any(axis=0))[0]
            if len(cols_any):
                groups = []
                cur = [int(cols_any[0])]
                for c in cols_any[1:]:
                    c = int(c)
                    if c - cur[-1] <= 1:
                        cur.append(c)
                    else:
                        groups.append(cur)
                        cur = [c]
                groups.append(cur)
                for g in groups:
                    if len(g) <= 4 and left <= g[0] and g[-1] <= right + 2:
                        tick_cols.append(sum(g) / len(g))
        tick_cols.sort()
        if len(tick_cols) < 3:
            return None
        # 等距校验
        gaps = [tick_cols[i + 1] - tick_cols[i] for i in range(len(tick_cols) - 1)]
        avg = sum(gaps) / len(gaps)
        if avg < 5 or any(abs(g - avg) > max(2.0, 0.12 * avg) for g in gaps):
            return None

        # 刻度值：OCR 文本里的整数
        ints = []
        for tok in re.findall(r"(?<![A-Za-z\d.])\d+(?:\.\d+)?(?![A-Za-z\d])", ocr_text or ""):
            if "." not in tok:
                v = int(tok)
                if 0 <= v <= 500:
                    ints.append(v)
        # 去掉明显是 y 轴量级的重复大数：优先取 ≤ max(10, 3*n) 的值
        n = len(tick_cols)
        cand = [v for v in ints if v <= max(12, 6 * n)]
        vals = _infer_ticks(cand, n) if cand else None
        x0, x1 = tick_cols[0], tick_cols[-1]
        if vals and len(vals) == n:
            v0, v1 = vals[0], vals[-1]
        else:
            v0, v1 = 0, n - 1

        def y_at(curve, xp):
            for r in (0, 1, -1, 2, -2):
                xx = int(round(xp)) + r
                if xx in curve:
                    return curve[xx]
            return None

        colors = sorted(series.keys())
        higher = {}
        yvals = {}
        for v in range(v0, v1 + 1):
            xp = x0 + (v - v0) * (x1 - x0) / float(max(1, v1 - v0))
            cur = {}
            for c in colors:
                y = y_at(series[c], xp)
                if y is not None:
                    cur[c] = y
            if len(cur) < 2:
                higher[str(v)] = "?"
                continue
            items = sorted(cur.items(), key=lambda kv: kv[1])
            top_c, top_y = items[0]
            second_c, second_y = items[1]
            if abs(second_y - top_y) < 1.0:
                higher[str(v)] = "tie"
            else:
                higher[str(v)] = top_c
            yvals[str(v)] = {k: round(vv, 1) for k, vv in cur.items()}
        if not higher:
            return None
        return {
            "note": "按像素读取的折线图：higher[x]=该整数横坐标处位置最高的曲线颜色（y 像素越小越高）；"
                    "问「A 曲线高于 B 曲线」时，取 higher[x]==A 的 x 即 A 高于其他曲线。tie=几乎重合；"
                    "?=该点某条线被另一条覆盖/缺失（常见于两条线起点重合），不要当成严格高于。",
            "x_ticks": [round(t, 1) for t in tick_cols],
            "tick_values": vals,
            "colors": colors,
            "higher": higher,
            "y_pixels": yvals,
        }
    except Exception:
        return None
