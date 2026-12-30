# -*- coding: utf-8 -*-
from rich.text import Text

# 静态像素底图：左侧怪物 / 花朵，右侧下方四个小人（每人一顶帽子）
ART = [
    '.....................KKK...................................................................',
    '.....................KKKKK.................................................................',
    '....................KnnnKKK................................................................',
    '..................KKnRRmnKKK...............................................................',
    '..................KKnRRRnKKK...............................................................',
    '.................KKnRvRRRnKKK..............................................................',
    '.................KnRRRRRRnKKK..............................................................',
    '....KKKKKK.....KKnRRRRRRRRnKKK.....KKKKKK..................................................',
    '..KKKKKKKKKK..KKKnRRvRRvRRnKKKK..KKKKKKKKKK................................................',
    '..KKKKKKKKKKKKKKnRRRRRRRRRRnnKKKKKKKKKKKKKK................................................',
    'KKnnnnnnnnnnKKKKnRRRRRRRRRRmnKKKKKnnnnnnnnnnK..............................................',
    'KKnRRRRRRRRRnnKKnRvRRvRRvRRmnKKnnnRRRRRRRRRnK..............................................',
    'KKnRRRRRRRRRRmnKnmRRRRRRRRmnnKKnRRRRRRRRRRRnK..............................................',
    '.KKnRRmRRRRRRRnKKnRRRRRRRRnKKnnRRRRRRRRRRRmmn..............................................',
    '.KKnRvRRvRRvRRRnnmRRvRRvRRmnnmmRvRRvRRvRRRnmm..............................................',
    '..KKnRRRRRRRRRRRRRRrrrrrrRRRRRRRRRRRRRRRRnK................................................',
    '..KKnRRRRRRRRRRRRRnKKKKKKnRRRRRRRRRRRRRRRnKK...............................................',
    '...KKnRRRvRRvRRvRnKKKEEEKKnrRRvRRvRRvRmRnKK................................................',
    '...KKnmRRRRRRRRRnKKEWEWEWEKKrRRRRRRRRRRmnKK................................................',
    '.....KnRRRRRRRRRrKEWEEEEEWEKrRRRRRRRRRmnK..................................................',
    '......KnRRRRRRvrREEEEEEEEEEERvRRRRRRRmnK...................................................',
    '......KKnnnnnRRrREWEEEEEEEWERRRmnnnnnnK....................................................',
    '.......KKKKKKnRrRWEEEEEEEEEWrRmnKKKKKK.....................................................',
    '.......KKKKKKnRrKEWEEEEEEEWErRmnKnKnn......................................................',
    '........KKKKnmRRKEEEEEEEEEEErRmmnKKnm......................................................',
    '........KKnnmRRRKEWEEEEEEEWERRRmmnnK.......................................................',
    '........KnmRRRvRRKEEWEEEWEERRvRRRmmnK......................................................',
    '......KKnmRRRRRRRRKEEWEWEERRRRRRRmmmnKK....................................................',
    '......KKnRRRRRRRRRRRKEEERRRRRRRRRRRmnKK....................................................',
    '.....KKKnRRRvRRvRRvmnKKnmRRvRRvRRvRRnKKK...................................................',
    '.....KKKnRRRRRRRRRRmmnKKnRRRRRRRRRRRnKKK...................................................',
    '.....KKKnRRRRRRRRRmnmmnnKnmRRRRRRRRRnKKK...................................................',
    '.....KKKnRRvRRvRRRnKnmmnKnRRRvRRvRRmnKKK...................................................',
    '.....KKnmRRRRRRRmmnKnmmnKnmmRRRRRRRmmnKK...................................................',
    '.....KKnmmRRRrrrnmmnmmmmnKnnnrrrRRRmmnKK...................................................',
    '.....KKnnnnnnKKKKnmmmmmmmnnKKKKKnnnnnnKK...................................................',
    '.....KKKKKKKKnnnnmmmmmmmmmmnnnnnKKKKKKKK...................................................',
    '......KKKKKKKnmmnmmmmmmmmmmmmnmmnKKKKKK....................................................',
    '........KKKnKnmnKnmmmmmmmmmmnKnmnKKKK......................................................',
    '..........KKnmnKKnmmmmmmmmmmnKnmmnKK.......................................................',
    '..........KKnmnKKnmmmmmmmmmnKKKnmnKK................PP.......KKKKKK.....WWWWWW.....RRRRRR..',
    '.........KKnmnKKKKnmmmmmmmnKKKKnmmnKK..............PPPP.....KHHHHHHK...WWWWWWWW...RRRRRRRR.',
    '.........KKnmnKKKKnmmmmmmmnKKKKnmmnKK.............PPPPPP....KHHHHHHK...WBBBBBBW..RRRBBBBRRR',
    '........KKnmnKK.KKKnmmmmmnKKKKKKnmmnKK...........KHFFFFHK...KHFFFFHK...KYFFFFYK...KKDDDDKK.',
    '........KKnmnKK.KKKnmmmmmmnKKKKKnnmnKK...........KFEFFEFK...KFEFFEFK...KFEFFEFK...KDEDDEDK.',
    '.......KKnmnKKK.KKnmmmmmmmnKKKKKKKnmnKK..........KFFFFFFK...KFFFFFFK...KFFFFFFK...KDDDDDDK.',
    '.......KKnmnKKK.KKnmmmmmmmnKKKKKKKnnKKK...........KFFFFK.....KFFFFK.....KFFFFK.....KDDDDK..',
    '......KKnmmnKKKKKnmmmnnnmmmnnKKKKKnmnnKK...........KKKK.......KKKK.......KKKK.......KKKK...',
    '......KKTTTTTKKKKTTTTKKKTTTTTKKKTTTTTTKK.........KPPPPPPK...KRRRRRRK...KBBBBBBK...KRRRRRRK.',
    '.....KKTTTKKTKKKTTTTTKKKKTTTTKKKTTKKTTTKK.......KPPPPPPPPK.KRRRRRRRRK.KBBBBBBBBK.KRRRRRRRRK',
    '.....KKTTTKKTKKKTTTTKKKKKTTTTKKKTTKKTTTKK.......KWWWWWWWWK.KYYYYYYYYK.KWWWWWWWWK.KBBBBBBBBK',
    '.....KKTTTKKKKKKTTTTKKKKKTTTTKKKKKKKTTTKK.......KPPPPPPPPK.KRRRRRRRRK.KBBBBBBBBK.KRRRRRRRRK',
    '.....KKTTTKKKKKKTTKKKK.KKKKTTKKKKKKKTTTKK.......KWWWWWWWWK.KYYYYYYYYK.KWWWWWWWWK.KBBBBBBBBK',
    '......KKKTTKK.KKTTTKKK.KKKTTTKKKKKKTTKKK........KPPPPPPPPK.KRRRRRRRRK.KBBBBBBBBK.KRRRRRRRRK',
    '......KKKKKK..KKKTTKKK.KKKTTTKKK.KKKKKKK.........KPPPPPPK...KRRRRRRK...KBBBBBBK...KRRRRRRK.',
    '........KKKK..KKKTTKKK.KKKTTTKKK.KKKKKK...........KKKKKK.....KBBBBK.....KBBBBK.....KBBBBK..',
    '..............KKKTTKKK.KKKTTTKKK...KK.............KKKKKK.....KBBBBK.....KBBBBK.....KBBBBK..',
    '..............KTTTTKKK.KKKTTTTTK..................KKKKKK.....KBBBBK.....KBBBBK.....KBBBBK..',
    '.............KTTTTTKK...KKTTTTTTK.................KK..KKK....KB..BBK....KB..BBK....KB..BBK.',
    '............KTTTTTTKK...KKTTTTTTTK................KK..KKK....KB..BBK....KB..BBK....KB..BBK.',
    '............KKKKKKK.......KKKKKKKK................KK..KK.....KK..KK.....KK..KK.....KK..KK..',
    '............KKKKKKK.......KKKKKKKK............2LLLLLL3LLLLLL4LLLLLL5LLLLLL6LLLLLL7LLLLLL1LL',
]

PALETTE = {
    ".": None,
    "K": '#1A0505',
    "R": '#C8102E',
    "r": '#8E0F1F',
    "q": '#E8344A',
    "T": '#5C3A3A',
    "m": '#7C5238',
    "n": '#3E2318',
    "g": '#8A8A8A',
    "h": '#BDBDBD',
    "i": '#EAEAEA',
    "v": '#F7E4E4',
    "L": '#2A2020',
    "1": '#FF3B30',
    "2": '#FF9500',
    "3": '#FFCC00',
    "4": '#34C759',
    "5": '#00C7BE',
    "6": '#3B82F6',
    "7": '#AF52DE',
    "H": '#6B3A1F',
    "O": '#D2691E',
    "F": '#F0C8A0',
    "D": '#8B5A3C',
    "W": '#F5F0E6',
    "B": '#2E5FA3',
    "Y": '#E8B830',
    "G": '#3A8C4A',
    "P": '#7B3FA0',
    "C": '#40B0C0',
    "E": '#0A0A0A',
}


# ---------------- 右侧字母墙 ----------------
# 24 个不同的字母，四排、每排 6 个，每个字母头顶挂一盏灯
# 字母墙：24 个互不重复的字母（A-Z 去掉 I、O）
# 第三排特意把 R / U / N 排在 0、2、4 位：同一行、各隔一个字母，闪烁时从左往右扫
LETTERS = "ABCDEF" "GHJKLM" "RSUVNW" "PQTXYZ"
LETTER_COUNT = len(LETTERS)
PER_ROW = 6
SLOT_COLS = (48, 55, 62, 69, 76, 83)   # 每个字母的起始列，宽 5，间隙 2
BAND_TOP = (0, 10, 20, 30)             # 灯绳所在行
LETTER_TOP = (2, 12, 22, 32)           # 字母起始行，高 7
ROPE_FROM, ROPE_TO = 45, 90            # 灯绳左右范围

# 5x7 点阵
GLYPHS = {
    "A": ("..#..", ".#.#.", "#...#", "#####", "#...#", "#...#", "#...#"),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": (".####", "#....", "#....", "#....", "#....", "#....", ".####"),
    "D": ("####.", "#...#", "#...#", "#...#", "#...#", "#...#", "####."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "F": ("#####", "#....", "#....", "####.", "#....", "#....", "#...."),
    "G": (".####", "#....", "#....", "#..##", "#...#", "#...#", ".####"),
    "H": ("#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "J": ("..###", "...#.", "...#.", "...#.", "...#.", "#..#.", ".##.."),
    "K": ("#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"),
    "L": ("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": ("#...#", "##.##", "#.#.#", "#...#", "#...#", "#...#", "#...#"),
    "N": ("#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#", "#...#"),
    "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "Q": (".###.", "#...#", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": (".####", "#....", "#....", ".###.", "....#", "....#", "####."),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "U": ("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": ("#...#", "#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "W": ("#...#", "#...#", "#...#", "#.#.#", "#.#.#", "##.##", "#...#"),
    "X": ("#...#", "#...#", ".#.#.", "..#..", ".#.#.", "#...#", "#...#"),
    "Y": ("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."),
    "Z": ("#####", "....#", "...#.", "..#..", ".#...", "#....", "#####"),
}

LETTER_ON = '#FFF8E6'
LETTER_OFF = '#3A1210'


def _dim(hex_color, factor=0.34):
    """把灯泡颜色压暗，表现「没亮」的状态。"""
    r = int(hex_color[1:3], 16)
    g = int(hex_color[3:5], 16)
    b = int(hex_color[5:7], 16)
    return '#%02X%02X%02X' % (int(r * factor) + 8, int(g * factor) + 5, int(b * factor) + 5)


LAMP_DIM = {k: _dim(v) for k, v in PALETTE.items() if k in '1234567'}

# 每个字母像素 -> 字母序号；每盏灯像素 -> 字母序号
LETTER_AT = {}
LAMP_AT = {}


def _build(art):
    rows = [list(r) for r in art]
    for band in range(len(BAND_TOP)):
        rope = BAND_TOP[band]
        for c in range(ROPE_FROM, ROPE_TO + 1):
            rows[rope][c] = 'T'
        for slot in range(PER_ROW):
            idx = band * PER_ROW + slot
            if idx >= LETTER_COUNT:
                break
            c0, r0 = SLOT_COLS[slot], LETTER_TOP[band]
            for dy, line in enumerate(GLYPHS[LETTERS[idx]]):
                for dx, ch in enumerate(line):
                    if ch == '#':
                        rows[r0 + dy][c0 + dx] = 'h'
                        LETTER_AT[(r0 + dy, c0 + dx)] = idx
            # 一盏灯：灯珠做成 3 格，卡在灯绳上，正中对着字母那一路
            cx = c0 + 2
            lamp = ((rope, cx - 1), (rope, cx), (rope, cx + 1))
            color = str((slot // 2 + band) % 7 + 1)
            for pos in lamp:
                if rows[pos[0]][pos[1]] in '.T':
                    rows[pos[0]][pos[1]] = color
                    LAMP_AT[pos] = idx
    return [''.join(r) for r in rows]


PATTERN = _build(ART)
ALL_LIT = frozenset(range(LETTER_COUNT))


def _paint(ch, row, col, lit):
    if ch == 'h':
        idx = LETTER_AT.get((row, col))
        if idx is not None:
            return LETTER_ON if idx in lit else LETTER_OFF
    elif ch in '1234567':
        idx = LAMP_AT.get((row, col))
        if idx is not None:
            return PALETTE[ch] if idx in lit else LAMP_DIM[ch]
    return PALETTE.get(ch)


def logo_art(cols=None, lit=ALL_LIT):
    width = len(PATTERN[0])
    if cols is not None and cols < width:
        width = 45
    t = Text()
    for i in range(0, len(PATTERN), 2):
        top = PATTERN[i][:width]
        bot = PATTERN[i + 1][:width] if i + 1 < len(PATTERN) else "." * width
        for c, (c1, c2) in enumerate(zip(top, bot)):
            p1 = _paint(c1, i, c, lit)
            p2 = _paint(c2, i + 1, c, lit)
            if p1 and p2:
                t.append("▀", style=f"{p1} on {p2}")
            elif p1:
                t.append("▀", style=p1)
            elif p2:
                t.append("▄", style=p2)
            else:
                t.append(" ")
        t.append("\n")
    return t
