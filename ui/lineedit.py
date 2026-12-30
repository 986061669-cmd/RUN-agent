# -*- coding: utf-8 -*-
"""可编辑的命令行输入。

系统的 input() 和 rich 的 Prompt 都是“整行读完再交给程序”，
一旦打错一个字，只能从行尾一路退格删到底。
这里自己读原始按键、自己画这一行，于是：

    ← / →          光标左右移动（行内任意位置插入、删除）
    Home / End     跳到行首 / 行尾（Ctrl+A / Ctrl+E 同效）
    Backspace      删除光标前一个字
    Delete         删除光标后一个字
    ↑ / ↓          翻历史输入
    Ctrl+W / U / K 删除前一个词 / 删到行首 / 删到行尾
    Ctrl+L         清屏

中文按双宽计算，换行位置由代码自己排布，所以长句折行后光标也不会错位。
"""
import os
import sys
import unicodedata

from pathlib import Path

DEFAULT_PROMPT = "你 ❯ "
DEFAULT_COLOR = "\x1b[1;93m"          # 粗体亮黄，和界面其他地方一致
RESET = "\x1b[0m"

# 方向键、功能键在 Windows 下是 \x00 / \xe0 前缀 + 一个字母
_WIN_SPECIAL = {
    "H": "up", "P": "down", "K": "left", "M": "right",
    "G": "home", "O": "end", "S": "delete", "R": "insert",
}

_HIST_MAX = 200
_UNSET = object()          # 区分“没传”和“明确不要历史文件”


def _default_hist_file():
    """历史文件放在用户目录；取不到就退化成“不落盘”，不影响输入。"""
    try:
        return Path.home() / ".run_agent_history"
    except Exception:
        return None


# ---------------------------------------------------------------- 宽度计算

def _cw(ch):
    """一个字符在终端里占几格。"""
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _sw(s):
    return sum(_cw(c) for c in s)


def _width():
    try:
        return max(20, os.get_terminal_size().columns)
    except Exception:
        return 80


# ---------------------------------------------------------------- 按键读取

class _WinKeys:
    def __init__(self):
        import msvcrt
        self._m = msvcrt

    def pending(self):
        return self._m.kbhit()

    def get(self):
        ch = self._m.getwch()
        if ch in ("\x00", "\xe0"):
            return _WIN_SPECIAL.get(self._m.getwch(), "")
        return ch

    def close(self):
        pass


class _UnixKeys:
    def __init__(self):
        import select
        import termios
        import tty
        self._select = select
        self._termios = termios
        self._fd = sys.stdin.fileno()
        self._old = termios.tcgetattr(self._fd)
        self._queue = []
        tty.setraw(self._fd)

    def close(self):
        try:
            self._termios.tcsetattr(self._fd, self._termios.TCSADRAIN, self._old)
        except Exception:
            pass

    def pending(self):
        if self._queue:
            return True
        try:
            return bool(self._select.select([self._fd], [], [], 0)[0])
        except Exception:
            return False

    def _byte(self):
        return os.read(self._fd, 1)

    def get(self):
        if self._queue:
            return self._queue.pop(0)
        b = self._byte()
        if not b:
            return "\x04"
        if b == b"\x1b":
            return self._escape()
        if b[0] < 0x80:
            return b.decode("latin-1")
        # UTF-8 多字节：按首字节推出长度后补齐
        need = 1
        if b[0] & 0xE0 == 0xC0:
            need = 2
        elif b[0] & 0xF0 == 0xE0:
            need = 3
        elif b[0] & 0xF8 == 0xF0:
            need = 4
        buf = b
        while len(buf) < need:
            nxt = self._byte()
            if not nxt:
                break
            buf += nxt
        return buf.decode("utf-8", "replace")

    def _escape(self):
        """解析 ESC 序列（方向键 / Home / End / Delete 等）。"""
        seq = b""
        while True:
            if not self._select.select([self._fd], [], [], 0.02)[0]:
                break
            seq += self._byte()
            if seq[-1:] and seq[-1:].decode("latin-1") in "~ABCDHFmnopqrstuvwxyz":
                break
        s = seq.decode("latin-1")
        table = {
            "[A": "up", "[B": "down", "[C": "right", "[D": "left",
            "[H": "home", "[F": "end", "OH": "home", "OF": "end",
            "[1~": "home", "[4~": "end", "[7~": "home", "[8~": "end",
            "[3~": "delete", "[2~": "insert",
        }
        if s in table:
            return table[s]
        if s.startswith("[200~"):        # 终端自己的粘贴标记，丢掉
            return ""
        return "esc" if not s else ""


def _make_reader():
    """拿不到终端（管道、重定向、没有 msvcrt）就返回 None，调用方回退到 input()。"""
    try:
        if os.name == "nt":
            if not sys.stdin or not sys.stdin.isatty():
                return None
            return _WinKeys()
        if not sys.stdin or not sys.stdin.isatty():
            return None
        return _UnixKeys()
    except Exception:
        return None


def _enable_ansi():
    """Windows 控制台打开 VT 转义支持（光标移动要用）。"""
    if os.name != "nt":
        return True
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if not k.GetConsoleMode(h, ctypes.byref(mode)):
            return False
        if mode.value & 0x0004:
            return True
        return bool(k.SetConsoleMode(h, mode.value | 0x0004))
    except Exception:
        return False


# ---------------------------------------------------------------- 行编辑器

class LineEditor:
    def __init__(self, prompt=DEFAULT_PROMPT, color=DEFAULT_COLOR, hist_file=_UNSET):
        self.prompt = prompt
        self.color = color
        self.hist_file = _default_hist_file() if hist_file is _UNSET else hist_file
        self.history = self._load_history()
        self._started = False
        self._row = 0            # 光标在第几行（相对这一行的起点）
        self.buf = []
        self.cur = 0
        self.hist_pos = 0
        self.draft = ""

    # ---------------------------------------------------------- 历史记录

    def _load_history(self):
        if not self.hist_file:
            return []
        try:
            lines = self.hist_file.read_text(encoding="utf-8").splitlines()
            return [ln for ln in lines if ln.strip()][-_HIST_MAX:]
        except Exception:
            return []

    def _save_history(self, text):
        if not text.strip():
            return
        if self.history and self.history[-1] == text:
            return
        self.history.append(text)
        del self.history[:-_HIST_MAX]
        if not self.hist_file:
            return
        try:
            self.hist_file.write_text("\n".join(self.history) + "\n", encoding="utf-8")
        except Exception:
            pass

    # ---------------------------------------------------------- 排版

    def _wrap(self, text):
        """自己排折行：返回 (提示符之后的显示串, 每个字符之前的光标位置)。

        不交给终端自动折行，折到第几行、光标在第几列都是代码算出来的，
        所以长句子、中文双宽字符混排时光标也不会偏。
        """
        w = _width()
        prompt = self.prompt
        n = len(prompt)
        after = []                 # 提示符之后要打印的内容（含折行）
        pos = []                   # 第 i 个字符写入前，光标在 (row, col)
        row = col = 0
        for i, ch in enumerate(prompt + text):
            cw = _cw(ch)
            pos.append((row, col))
            # 留最后一格不写：终端自动折行是“延迟”的，写满边界会让
            # 光标位置变得不确定，索性提前一格换行。
            if cw and col + cw >= w and col:
                if i >= n:
                    after.append("\r\n")
                row += 1
                col = 0
            if i >= n:
                after.append(ch)
            col += cw
        pos.append((row, col))
        return "".join(after), pos

    def _render(self):
        text = "".join(self.buf)
        body, pos = self._wrap(text)
        cur_row, cur_col = pos[len(self.prompt) + self.cur]

        seq = []
        if self._started and self._row:
            seq.append("\x1b[%dA" % self._row)
        seq.append("\r\x1b[0J")
        seq.append(self.color + self.prompt + RESET)
        seq.append(body)

        last_row, _ = pos[-1]
        up = last_row - cur_row
        if up > 0:
            seq.append("\x1b[%dA" % up)
        seq.append("\r")
        if cur_col:
            seq.append("\x1b[%dC" % cur_col)
        self._row = cur_row
        self._started = True
        self._write("".join(seq))

    def _move_to(self, index):
        """把光标挪到文本第 index 个字符前（用于回车后换行）。"""
        _, pos = self._wrap("".join(self.buf))
        row, col = pos[len(self.prompt) + index]
        seq = []
        if row > self._row:
            seq.append("\x1b[%dB" % (row - self._row))
        elif row < self._row:
            seq.append("\x1b[%dA" % (self._row - row))
        seq.append("\r")
        if col:
            seq.append("\x1b[%dC" % col)
        self._row = row
        return "".join(seq)

    def _write(self, s):
        try:
            sys.stdout.write(s)
            sys.stdout.flush()
        except Exception:
            pass

    # ---------------------------------------------------------- 读一行

    def read(self):
        reader = _make_reader()
        if reader is None or not _enable_ansi():
            try:
                return input(self.prompt)
            except (EOFError, KeyboardInterrupt):
                raise
        try:
            return self._read(reader)
        finally:
            reader.close()

    def _read(self, reader):
        self.buf, self.cur = [], 0
        self.hist_pos = len(self.history)
        self.draft = ""
        self._started = False
        self._row = 0

        dirty = True
        while True:
            if dirty and not reader.pending():
                self._render()
                dirty = False

            key = reader.get()
            if not key:
                continue

            if key in ("\r", "\n"):
                self._write(self._move_to(len(self.buf)) + "\r\n")
                text = "".join(self.buf)
                self._save_history(text)
                return text

            if key == "\x03":                     # Ctrl+C
                self._write(self._move_to(len(self.buf)) + "\r\n")
                if self.buf:
                    return ""                      # 有内容：丢掉这一行，不退出
                raise KeyboardInterrupt            # 空行：退出程序

            if key in ("\x04", "\x1a"):           # Ctrl+D / Ctrl+Z
                if not self.buf:
                    self._write("\r\n")
                    raise EOFError
                if self.cur < len(self.buf):
                    del self.buf[self.cur]
                dirty = True
                continue

            if key in ("\x7f", "\x08"):           # Backspace
                if self.cur:
                    del self.buf[self.cur - 1]
                    self.cur -= 1
                dirty = True
                continue

            if key == "delete":
                if self.cur < len(self.buf):
                    del self.buf[self.cur]
                dirty = True
                continue

            if key == "left":
                self.cur = max(0, self.cur - 1)
                dirty = True
                continue
            if key == "right":
                self.cur = min(len(self.buf), self.cur + 1)
                dirty = True
                continue
            if key in ("home",) or key == "\x01":
                self.cur = 0
                dirty = True
                continue
            if key in ("end",) or key == "\x05":
                self.cur = len(self.buf)
                dirty = True
                continue

            if key == "\x0b":                     # Ctrl+K 删到行尾
                del self.buf[self.cur:]
                dirty = True
                continue
            if key == "\x15":                     # Ctrl+U 删到行首
                del self.buf[:self.cur]
                self.cur = 0
                dirty = True
                continue
            if key == "\x17":                     # Ctrl+W 删前一个词
                i = self.cur
                while i and self.buf[i - 1].isspace():
                    i -= 1
                while i and not self.buf[i - 1].isspace():
                    i -= 1
                del self.buf[i:self.cur]
                self.cur = i
                dirty = True
                continue

            if key == "\x0c":                     # Ctrl+L 清屏
                self._write("\x1b[2J\x1b[H")
                self._started = False
                self._row = 0
                dirty = True
                continue

            if key in ("up", "down"):
                self._history_step(-1 if key == "up" else 1)
                dirty = True
                continue

            if key == "esc":
                continue

            if key < " ":
                continue                          # 其他控制键忽略

            self.buf.insert(self.cur, key)
            self.cur += 1
            dirty = True

    def _history_step(self, step):
        if not self.history:
            return
        if self.hist_pos == len(self.history):
            self.draft = "".join(self.buf)
        pos = self.hist_pos + step
        if pos < 0:
            return
        if pos >= len(self.history):
            self.hist_pos = len(self.history)
            self.buf = list(self.draft)
        else:
            self.hist_pos = pos
            self.buf = list(self.history[pos])
        self.cur = len(self.buf)


_editor = None


def ask(prompt=DEFAULT_PROMPT):
    """读一行用户输入（带光标编辑和历史记录）。"""
    global _editor
    if _editor is None or _editor.prompt != prompt:
        _editor = LineEditor(prompt=prompt)
    return _editor.read()
