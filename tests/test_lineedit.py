# -*- coding: utf-8 -*-
"""行编辑器的逻辑测试：用假键盘喂按键，检查文本、光标落点和重绘。

不依赖真实终端：Screen 是个迷你终端模拟器，把编辑器吐出来的
ANSI 序列画到字符网格上，于是“重绘有没有残留、折行对不对”都能断言。
"""
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ui import lineedit as le

PROMPT = "你 ❯ "


class FakeKeys:
    def __init__(self, keys):
        self.q = list(keys)

    def pending(self):
        return False

    def get(self):
        if not self.q:
            raise AssertionError("按键用完了，编辑器还在等输入")
        return self.q.pop(0)

    def close(self):
        pass


class Screen:
    """够用的迷你终端：实现编辑器会用到的几种控制序列。"""

    def __init__(self, width=60, rows=40):
        self.w = width
        self.grid = [[" "] * width for _ in range(rows)]
        self.r = 0
        self.c = 0

    def _put(self, ch, w):
        while self.r >= len(self.grid):
            self.grid.append([" "] * self.w)
        self.grid[self.r][self.c] = ch
        if w == 2 and self.c + 1 < self.w:
            self.grid[self.r][self.c + 1] = ""      # 宽字符占的第二格
        self.c += w
        if self.c >= self.w:
            self.r += 1
            self.c = 0

    def feed(self, s):
        i = 0
        while i < len(s):
            ch = s[i]
            if ch == "\x1b" and s[i + 1:i + 2] == "[":
                j = i + 2
                while j < len(s) and not ("@" <= s[j] <= "~"):
                    j += 1
                body, final = s[i + 2:j], s[j:j + 1]
                n = int(body) if body.isdigit() else 0
                if final == "A":
                    self.r = max(0, self.r - n)
                elif final == "B":
                    self.r += n
                elif final == "C":
                    self.c = min(self.w - 1, self.c + n)
                elif final == "J":
                    self._clear_down()
                i = j + 1
                continue
            if ch == "\r":
                self.c = 0
            elif ch == "\n":
                self.r += 1
            else:
                w = le._cw(ch)
                if w:
                    if self.c + w > self.w:
                        self.r += 1
                        self.c = 0
                    self._put(ch, w)
            i += 1

    def _clear_down(self):
        for c in range(self.c, self.w):
            self.grid[self.r][c] = " "
        for r in range(self.r + 1, len(self.grid)):
            self.grid[r] = [" "] * self.w

    def lines(self):
        out = ["".join(ch for ch in row if ch != "").rstrip() for row in self.grid]
        while out and not out[-1]:
            out.pop()
        return out


def run(keys, prompt=PROMPT, width=60):
    """跑一遍输入，返回 (提交的文本, 编辑器, 原始输出, 模拟终端画面)。"""
    ed = le.LineEditor(prompt=prompt, hist_file=Path("/tmp/.never_history"))
    ed.history = []
    backup = le._width
    le._width = lambda: width
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        text = ed._read(FakeKeys(keys))
    finally:
        sys.stdout = old
        le._width = backup
    raw = buf.getvalue()
    screen = Screen(width)
    screen.feed(raw)
    return text, ed, raw, screen


def test_type_plain():
    text, ed, _, screen = run(["h", "e", "l", "l", "o", "\r"])
    assert text == "hello", text
    assert ed.cur == 5
    assert screen.lines()[-1] == PROMPT + "hello", screen.lines()


def test_move_and_edit_middle():
    # 打 hello → 左移两格 → 退格删掉第二个 l → 插入 X
    keys = ["h", "e", "l", "l", "o", "left", "left", "\x7f", "X", "\r"]
    text, _, _, screen = run(keys)
    assert text == "heXlo", text
    assert screen.lines()[-1] == PROMPT + "heXlo", screen.lines()


def test_delete_forward():
    text, _, _, screen = run(["a", "b", "c", "home", "delete", "\r"])
    assert text == "bc", text
    assert screen.lines()[-1] == PROMPT + "bc", screen.lines()


def test_home_end_ctrl():
    text, _, _, _ = run(["a", "b", "c", "home", "Z", "end", "W", "\r"])
    assert text == "ZabcW", text


def test_ctrl_u_k_w():
    text, _, _, _ = run(["a", "b", " ", "c", "d", "left", "left", "\x15", "\r"])
    assert text == "cd", text

    text, _, _, _ = run(["a", "b", " ", "c", "home", "\x0b", "\r"])
    assert text == "", text

    text, _, _, _ = run(["a", "b", " ", "c", "\x17", "\r"])
    assert text == "ab ", text


def test_backspace_mid_wide_chars():
    # 光标移到「引」前面再退格，删的是「索」
    text, _, _, _ = run(["搜", "索", "引", "擎", "left", "left", "\x7f", "\r"])
    assert text == "搜引擎", text

    # 同一个位置插入，插在「索」和「引」之间
    text, _, _, _ = run(["搜", "索", "引", "擎", "left", "left", "问", "\r"])
    assert text == "搜索问引擎", text


def test_wrap_layout():
    # 宽 20：提示符占 5 格，汉字双宽，一行放不下就自己折行
    text = "一" * 20
    out, _, _, screen = run(list(text) + ["\r"], width=20)
    lines = screen.lines()
    assert out == text
    assert len(lines) == 3, lines
    assert "".join(lines) == PROMPT + text, lines
    assert all(le._sw(ln) <= 19 for ln in lines), lines


def test_wrap_cursor_after_edits():
    # 折行状态下在中间改字，屏幕上不能留下旧字符的残影
    text = "一" * 12
    keys = list(text) + ["left"] * 3 + ["X"] + ["\x7f"] + ["Y"] * 2 + ["\r"]
    out, _, _, screen = run(keys, width=20)
    assert out == text[:9] + "YY" + text[9:], out
    joined = "".join(screen.lines()).replace(PROMPT, "")
    assert joined == out, (joined, out)
    assert screen.lines()[0].startswith(PROMPT)


def test_no_duplicate_lines_on_redraw():
    # 反复移动光标重绘后，画面上只应有一行输入
    keys = list("abc") + ["left"] * 5 + ["right"] * 3 + ["\r"]
    _, _, _, screen = run(keys)
    assert screen.lines() == [PROMPT + "abc"], screen.lines()


def test_history_navigation():
    ed = le.LineEditor(prompt=PROMPT, hist_file=Path("/tmp/.never_history"))
    ed.history = ["第一条", "第二条"]
    ed.hist_pos = 2
    backup = le._width
    le._width = lambda: 60
    try:
        ed._history_step(-1)
        assert "".join(ed.buf) == "第二条", ed.buf
        ed._history_step(-1)
        assert "".join(ed.buf) == "第一条", ed.buf
        ed._history_step(1)
        assert "".join(ed.buf) == "第二条", ed.buf
        ed._history_step(1)
        assert "".join(ed.buf) == "", ed.buf
    finally:
        le._width = backup


def test_ctrl_c_clears_line():
    ed = le.LineEditor(prompt=PROMPT, hist_file=Path("/tmp/.never_history"))
    backup = le._width
    le._width = lambda: 60
    old = sys.stdout
    sys.stdout = io.StringIO()
    try:
        assert ed._read(FakeKeys(["a", "b", "\x03"])) == ""
    finally:
        sys.stdout = old
        le._width = backup


def test_history_persist(tmp=None):
    import tempfile
    path = Path(tempfile.mkdtemp()) / "hist"
    ed = le.LineEditor(prompt=PROMPT, hist_file=path)
    ed._save_history("第一条问题")
    ed._save_history("第二条问题")
    ed._save_history("第二条问题")          # 重复的不再记
    again = le.LineEditor(prompt=PROMPT, hist_file=path)
    assert again.history == ["第一条问题", "第二条问题"], again.history


def test_no_hist_file_is_fine():
    ed = le.LineEditor(prompt=PROMPT, hist_file=None)
    ed._save_history("x")                  # 不落盘也不能报错
    assert ed.history == ["x"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
