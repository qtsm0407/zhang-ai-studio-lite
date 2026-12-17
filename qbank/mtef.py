"""mtef.py — MathType 公式（Word 里的 Equation.DSMT4 等 OLE 对象）→ LaTeX。

OLE 对象的 Equation Native 流是 MTEF 二进制；格式依据 Design Science《MTEF v.5 (MathType 4.0 and later)》。
只转换在学科网资料上与 Word 预览图逐个对照过的结构（2026-09-27：见 docs/2026-09-27-学科网批次入库实测与改进建议.md）：
字符与字体、各种括号与区间、方程组、根号、分式、上下标、撇号。其余模板、修饰符、MathType 私用区字符和 U+FFFD
一律抛 MTEFError，调用方保留“OLE 未转换”警告，不猜测公式内容。
MTEF v3（Microsoft 公式 3.0，Equation.3）：记录类型与 v5 相同，但标记字节的高 4 位是选项、没有应用键与公式选项，
模板编号也不同；字符已是 Unicode、字体号同 v5。只收 2026-09-28 在学科网资料里见到并与预览图对照过的结构（read_record3）。
    python3 -m qbank.mtef <docx> ...     逐个公式打印 LaTeX 或失败原因
"""
import io, re, sys, zipfile

END, LINE, CHAR, TMPL, PILE, MATRIX, EMBELL, RULER, FONT_STYLE_DEF, SIZE = range(10)
FULL, SUBSYM, COLOR, COLOR_DEF, FONT_DEF, EQN_PREFS, ENCODING_DEF = 10, 14, 15, 16, 17, 18, 19
O_NUDGE = 0x08
O_EMBELL, O_FUNC, O_CHAR8, O_CHAR16, O_NOMT = 0x01, 0x02, 0x04, 0x10, 0x20
O_NULL, O_RULER, O_LSPACE = 0x01, 0x02, 0x04
FN_TEXT, FN_FUNCTION, FN_VECTOR, FN_SPACE = 1, 2, 7, 24


class MTEFError(ValueError):
    pass


class Reader:
    def __init__(self, b):
        self.b, self.p = b, 0

    def eof(self):
        return self.p >= len(self.b)

    def u8(self):
        if self.p >= len(self.b):
            raise MTEFError('数据提前结束')
        v = self.b[self.p]
        self.p += 1
        return v

    def u16(self):
        return self.u8() | (self.u8() << 8)

    def cstr(self):
        try:
            end = self.b.index(0, self.p)
        except ValueError:
            raise MTEFError('字符串未结束')
        self.p = end + 1

    def unsigned(self):
        v = self.u8()
        return self.u16() if v == 255 else v

    def signed(self):
        v = self.u8()
        return self.u16() - 32768 if v == 255 else v - 128

    def nudge(self):
        if self.u8() == 128 and self.u8() == 128:
            self.u16(), self.u16()

    def ruler(self):
        for _ in range(self.u8()):
            self.u8(), self.u16()

    def dims(self, n):
        nibbles = []

        def nxt():
            if not nibbles:
                b = self.u8()
                nibbles.extend((b >> 4, b & 0xF))
            return nibbles.pop(0)
        for _ in range(n):
            nxt()                                   # 单位
            while nxt() != 0xF:
                pass


def read_list(r):
    out = []
    while not r.eof():
        t = r.u8()
        if t == END:
            return out
        node = read_record(r, t)
        if node is not None:
            out.append(node)
    return out


def read_record(r, t):
    """节点：('line', 子节点) ('char', 字体, 码位, 修饰, 函数起始) ('tmpl', 选择子, 变体, 子节点) ('pile', 行) ('matrix', 行, 列, 格)。"""
    if t == LINE:
        o = r.u8()
        if o & O_NUDGE: r.nudge()
        if o & O_LSPACE: r.u16()
        if o & O_RULER: r.ruler()
        return ('line', [] if o & O_NULL else read_list(r))
    if t == CHAR:
        o = r.u8()
        if o & O_NUDGE: r.nudge()
        typeface = r.signed()
        code = None if o & O_NOMT else r.u16()
        if o & O_CHAR8: r.u8()
        if o & O_CHAR16: r.u16()
        embell = [x[1] for x in read_list(r) if x[0] == 'embell'] if o & O_EMBELL else []
        return ('char', typeface, code, embell, bool(o & O_FUNC))
    if t == TMPL:
        o = r.u8()
        if o & O_NUDGE: r.nudge()
        selector = r.u8()
        variation = r.u8()
        if variation & 0x80:
            variation = (variation & 0x7F) | (r.u8() << 8)
        r.u8()                                      # 模板专属选项
        return ('tmpl', selector, variation, read_list(r))
    if t == PILE:
        o = r.u8()
        if o & O_NUDGE: r.nudge()
        r.u8(), r.u8()
        if o & O_RULER: r.ruler()
        return ('pile', read_list(r))
    if t == MATRIX:
        o = r.u8()
        if o & O_NUDGE: r.nudge()
        r.u8(), r.u8(), r.u8()
        rows, cols = r.u8(), r.u8()
        r.p += ((rows + 1) * 2 + 7) // 8 + ((cols + 1) * 2 + 7) // 8
        return ('matrix', rows, cols, read_list(r))
    if t == EMBELL:
        o = r.u8()
        if o & O_NUDGE: r.nudge()
        return ('embell', r.u8())
    if t == RULER:
        r.ruler(); return None
    if t == FONT_STYLE_DEF:
        r.unsigned(); r.u8(); return None
    if t == SIZE:
        lsize = r.u8()
        if lsize == 101: r.u16()
        elif lsize == 100: r.u8(); r.u16()
        else: r.u8()
        return None
    if FULL <= t <= SUBSYM:
        return None
    if t == COLOR:
        r.unsigned(); return None
    if t == COLOR_DEF:
        o = r.u8()
        for _ in range(4 if o & 1 else 3): r.u16()
        if o & 4: r.cstr()
        return None
    if t == FONT_DEF:
        r.unsigned(); r.cstr(); return None
    if t == EQN_PREFS:
        r.u8()
        r.dims(r.u8())
        r.dims(r.u8())
        for _ in range(r.u8()):
            if r.unsigned(): r.u8()
        return None
    if t == ENCODING_DEF:
        r.cstr(); return None
    if t >= 100:                                    # 扩展记录（如 TeX 输入注记）：先读长度再跳过；写成 r.p += r.unsigned() 会少跳一个字节
        n = r.unsigned()
        r.p += n
        return None
    raise MTEFError('未知记录类型 %d' % t)


# MTEF v3 模板（选择子, 变体）→ v5 的（选择子, 变体），tmpl_tex 按 v5 输出。子节点顺序两版相同：括号是内容行后跟左右括号字符，
# 根号是被开方式、根指数，分式是分子、分母，上下标是下标行、上标行（空的那个是空行）。只收与预览图对照过的组合。
V3_TEMPLATES = {(1, 0): (1, 0), (2, 0): (2, 0), (2, 1): (2, 1), (4, 1): (4, 1), (4, 2): (4, 2),   # 圆括号、花括号（含左花括号）、竖线
                (13, 0): (10, 0), (14, 0): (11, 0),                                                # 平方根、分式
                (15, 0): (28, 0), (15, 1): (27, 0), (44, 1): (27, 0)}                              # 上标、下标
V3_OPTIONS = {LINE: 0x01, CHAR: 0x01, TMPL: 0, PILE: 0}   # 见过的选项位：空行、字符“自动”样式（只影响斜体，不影响转换）


def read_list3(r):
    out = []
    while not r.eof():
        t = r.u8()
        if t & 0x0F == END:
            return out
        node = read_record3(r, t & 0x0F, t >> 4)
        if node is not None:
            out.append(node)
    return out


def read_record3(r, t, o):
    """MTEF v3 的一条记录：标记字节低 4 位是类型、高 4 位是选项，节点格式同 read_record。"""
    if t in V3_OPTIONS and o & ~V3_OPTIONS[t]:
        raise MTEFError('MTEF v3 记录 %d 的选项 0x%X 暂不支持' % (t, o))
    if t == LINE:
        return ('line', [] if o & 0x01 else read_list3(r))
    if t == CHAR:
        typeface = r.u8() - 128
        return ('char', typeface, r.u16(), [], False)
    if t == TMPL:
        selector, variation = r.u8(), r.u8()
        r.u8()                                      # 模板专属选项
        mapped = V3_TEMPLATES.get((selector, variation))
        if mapped is None:
            raise MTEFError('未支持的 MTEF v3 模板（选择子 %d，变体 %d）' % (selector, variation))
        return ('tmpl', mapped[0], mapped[1], read_list3(r))
    if t == PILE:
        r.u8(), r.u8()                              # 水平、垂直对齐
        return ('pile', read_list3(r))
    if FULL <= t <= SUBSYM:                         # 字号记录：只有标记字节
        return None
    raise MTEFError('MTEF v3 记录类型 %d 暂不支持' % t)


def mtef_version(data):
    """Equation Native 流里的 MTEF 版本号；流太短时返回 None。"""
    if len(data) < 2:
        return None
    header = data[0] | (data[1] << 8)
    return data[header] if len(data) > header else None


def parse_equation_native(data):
    """Equation Native 流（28 字节 OLE 头 + MTEF）→ 节点列表。"""
    if len(data) < 2:
        raise MTEFError('Equation Native 流为空')
    header = data[0] | (data[1] << 8)
    r = Reader(data[header:])
    version = r.u8()
    if version == 3:
        r.u8(), r.u8(), r.u8(), r.u8()              # 平台、产品、版本、子版本；v3 没有应用键与公式选项
        return read_list3(r)
    if version != 5:
        raise MTEFError('MTEF v%d 暂不支持' % version)
    r.u8(), r.u8(), r.u8(), r.u8()                  # 平台、产品、版本、子版本
    r.cstr()                                        # 应用键，如 DSMT7
    r.u8()                                          # 公式选项（行内 / 独立）
    return read_list(r)


# ---------------- 节点 → LaTeX ----------------
def _symbols():
    from qbank.docx_math import SYMBOLS
    return SYMBOLS


SPACES = {0x0020: r'\ ', 0x00A0: '~', 0x2002: r'\;', 0x2003: r'\quad ', 0x2009: r'\,', 0x200A: '', 0x200B: '',
          0x2061: '', 0x2062: '', 0x2063: '', 0x0009: r'\quad ',
          0xEF01: r'\,', 0xEF02: r'\;', 0xEF03: r'\quad ', 0xEF04: r'\qquad ', 0xEF05: r'\,', 0xEF06: r'\,',
          **{c: '' for c in range(0xEF00, 0xEF10) if c not in (0xEF01, 0xEF02, 0xEF03, 0xEF04, 0xEF05, 0xEF06)}}
EXTRA = {0x2026: r'\cdots ', 0x22EF: r'\cdots ', 0x22EE: r'\vdots ', 0x2032: "'", 0x2033: "''", 0x2212: '-', 0x2215: '/',
         0x2223: r'\mid ', 0x2225: r'\parallel ', 0x2016: r'\|', 0x27E8: r'\langle ', 0x27E9: r'\rangle ',
         0x3008: r'\langle ', 0x3009: r'\rangle ', 0x2329: r'\langle ', 0x232A: r'\rangle ',
         0x2A7D: r'\leqslant ', 0x2A7E: r'\geqslant ', 0x2264: r'\leqslant ', 0x2265: r'\geqslant ', 0x2266: r'\leqq ', 0x2267: r'\geqq ',
         0x226E: r'\nless ', 0x226F: r'\ngtr ', 0x2286: r'\subseteq ', 0x2287: r'\supseteq ', 0x228A: r'\subsetneqq ',
         0x228B: r'\supsetneqq ', 0x2AC5: r'\subseteqq ', 0x2AC6: r'\supseteqq ', 0x2ACB: r'\subsetneqq ', 0x2ACC: r'\supsetneqq ',
         0x2218: r'\circ ', 0x0025: r'\%', 0x0026: r'\&', 0x0023: r'\#', 0x007B: r'\{', 0x007D: r'\}', 0x005C: r'\backslash ',
         0xFF64: r'\text{、}', **{0x2460 + n: r'\text{\textcircled{\scriptsize %d}}' % (n + 1) for n in range(20)}}
# MathType 常把圈号导出成 dingbat 变体（➀➁…，TeX 字体无字形）：共用 CJK 圈号的 \textcircled 映射，数学语义不变
EXTRA.update({**{0x2780 + n: EXTRA[0x2460 + n] for n in range(10)},      # ➀-➉ → ①-⑩
              **{0x278A + n: EXTRA[0x2460 + n] for n in range(10)},      # ➊-➓ → ①-⑩
              **{0x24EB + n: EXTRA[0x246A + n] for n in range(10)}})     # 实心 ⑪-⑳ → ⑪-⑳
# U+EC07/EC08：MathType 的可伸缩竖线（集合描述法里的“|”），只在括号模板里出现。
FENCE = {'(': ('(', ')'), ')': ('(', ')'), '[': ('[', ']'), ']': ('[', ']'), '{': (r'\{', r'\}'), '}': (r'\{', r'\}'),
         '|': ('|', '|'), '': ('|', '|'), '': ('|', '|'), '‖': (r'\|', r'\|'),
         '⟨': (r'\langle', r'\rangle'), '⟩': (r'\langle', r'\rangle'), '〈': (r'\langle', r'\rangle'), '〉': (r'\langle', r'\rangle'),
         '〈': (r'\langle', r'\rangle'), '〉': (r'\langle', r'\rangle'),
         '⌊': (r'\lfloor', r'\rfloor'), '⌋': (r'\lfloor', r'\rfloor'), '⌈': (r'\lceil', r'\rceil'), '⌉': (r'\lceil', r'\rceil')}
PRIMES = {5: "'", 6: "''", 18: "'''"}
FUNCS = {'sin', 'cos', 'tan', 'cot', 'sec', 'csc', 'log', 'lg', 'ln', 'exp', 'max', 'min', 'lim', 'arcsin', 'arccos', 'arctan', 'sup', 'inf', 'det', 'mod'}


def is_cjk(c):
    o = ord(c)
    return 0x2E80 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF or 0x3000 <= o <= 0x303F


def char_tex(code):
    if code is None:
        return ''
    if code in SPACES:
        return SPACES[code]
    if code in EXTRA:
        return EXTRA[code]
    if 0xE000 <= code <= 0xF8FF or code == 0xFFFD:
        raise MTEFError('未识别的字符 U+%04X' % code)
    c = chr(code)
    if c.isascii() and (c.isalnum() or c in '+-=<>()[]/|!,.;:\'*?'):
        return c
    s = _symbols().get(c)
    if s is not None and not is_cjk(c):
        return s
    return c


def _escape_text(t):
    for a, b in (('\\', r'\textbackslash{}'), ('{', r'\{'), ('}', r'\}'), ('%', r'\%'), ('#', r'\#'), ('&', r'\&'), ('_', r'\_'), ('$', r'\$')):
        t = t.replace(a, b)
    return t.replace('､', '、')


class _Line:
    """一行里的节点依次转 LaTeX：文本字体的连续字符合成 \\text{}，函数字体合成函数名。"""

    def __init__(self):
        self.parts, self.text, self.func = [], [], []

    def flush(self):
        if self.text:
            self.parts.append(r'\text{%s}' % _escape_text(''.join(self.text)))
            self.text = []
        if self.func:
            f = ''.join(self.func)
            self.parts.append(('\\%s ' % f) if f in FUNCS else r'\mathrm{%s}' % f)
            self.func = []

    def add(self, s):
        self.flush()
        self.parts.append(s)

    def value(self):
        self.flush()
        return ''.join(self.parts)


def _slots(children):
    return [c for c in children if c[0] in ('line', 'pile', 'matrix')], [c for c in children if c[0] == 'char']


def _fence(ch, left):
    if ch is None:
        return '.'
    pair = FENCE.get(chr(ch[2]) if ch[2] else '')
    if not pair:
        raise MTEFError('未识别的括号字符 U+%04X' % (ch[2] or 0))
    return pair[0] if left else pair[1]


def _rows(node):
    if node[0] == 'pile':
        return [tex(x) for x in node[1] if x[0] == 'line']
    if node[0] == 'line' and len(node[1]) == 1 and node[1][0][0] == 'pile':
        return _rows(node[1][0])
    return None


def tmpl_tex(selector, variation, children):
    slots, chars = _slots(children)
    parts = [tex(x) for x in slots]
    slot = lambda i: parts[i] if i < len(parts) else ''
    if selector <= 9:                               # 括号（0–8）与区间（9）
        if selector == 9 or variation & 3 in (0, 3):
            left, right = (chars + [None, None])[:2]
        elif variation & 1:
            left, right = (chars[0] if chars else None), None
        else:
            left, right = None, (chars[0] if chars else None)
        body = slots[0] if slots else ('line', [])
        if selector == 2 and left is not None and right is None:     # 左花括号：方程组、不等式组、分段
            rows = _rows(body)
            if rows:
                return r'\begin{cases}%s\end{cases}' % r' \\ '.join(rows)
        if selector == 4 and left is not None and right is None:     # 集合描述法 {x | …} 的竖线
            return r'\mid %s' % slot(0)
        return r'\left%s %s \right%s' % (_fence(left, True), slot(0), _fence(right, False))
    if selector == 10:
        return r'\sqrt[%s]{%s}' % (slot(1), slot(0)) if variation == 1 and slot(1) else r'\sqrt{%s}' % slot(0)
    if selector == 11:
        return '{%s}/{%s}' % (slot(0), slot(1)) if variation & 2 else r'\frac{%s}{%s}' % (slot(0), slot(1))
    if selector in (27, 28, 29) and not variation & 1:
        sub, sup = slot(0), slot(1)
        return ('_{%s}' % sub if sub else '') + ('^{%s}' % sup if sup else '')
    if selector in (19, 20):                            # 大并 ⋃、大交 ⋂（集合运算；变体 0x01 有下限、0x02 有上限）
        op = r'\bigcup ' if selector == 19 else r'\bigcap '
        if variation & 1 and slot(2):
            op += '_{%s}' % slot(2)
        if variation & 2 and slot(1):
            op += '^{%s}' % slot(1)
        return op + slot(0)
    if selector == 30:                                  # bra-ket：变体是位掩码（0x01 左 ⟨x|、0x02 右 |x⟩、3 全 ⟨x|y⟩）
        left, right = slot(0), slot(1)
        if variation & 1 and variation & 2:
            return r'\left\langle %s \middle| %s \right\rangle' % (left, right)
        if variation & 2:
            return r'\left| %s \right\rangle' % right
        return r'\left\langle %s \right|' % left
    raise MTEFError('未支持的 MathType 模板（选择子 %d，变体 %d）' % (selector, variation))


def tex(node):
    kind = node[0]
    if kind == 'line':
        out = _Line()
        for ch in node[1]:
            if ch[0] == 'char':
                _, typeface, code, embell, func = ch
                c = chr(code) if code else ''
                if typeface == FN_TEXT and c and not embell and (is_cjk(c) or (c.isascii() and c.isalpha()) or c in ' ,.;:!?'):
                    if out.func: out.flush()
                    out.text.append(c)
                    continue
                if (typeface == FN_FUNCTION or func) and c.isascii() and c.isalpha() and not embell:
                    if out.text or (func and out.func): out.flush()
                    out.func.append(c)
                    continue
                if c and is_cjk(c) and not embell:
                    out.text.append(c)
                    continue
                t = char_tex(code)
                if typeface == FN_VECTOR and c.isascii() and c.isalpha():
                    t = r'\mathbf{%s}' % c
                for e in embell:
                    if e not in PRIMES:
                        raise MTEFError('未支持的 MathType 修饰符 %d' % e)
                    t += PRIMES[e]
                out.add(t)
            elif ch[0] == 'tmpl':
                s = tmpl_tex(ch[1], ch[2], ch[3])
                if ch[1] in (27, 28, 29) and not out.parts and not out.text and not out.func:
                    s = '{}' + s
                out.add(s)
            elif ch[0] in ('pile', 'matrix'):
                out.add(tex(ch))
        return out.value()
    if kind == 'pile':
        rows = [tex(x) for x in node[1] if x[0] == 'line']
        return rows[0] if len(rows) == 1 else r'\begin{array}{l}%s\end{array}' % r' \\ '.join(rows)
    if kind == 'matrix':
        _, rows, cols, cells = node
        cells = [tex(x) for x in cells if x[0] == 'line']
        return r'\begin{matrix}%s\end{matrix}' % r' \\ '.join(' & '.join(cells[i * cols:(i + 1) * cols]) for i in range(rows))
    if kind == 'tmpl':
        return tmpl_tex(node[1], node[2], node[3])
    if kind == 'char':
        return char_tex(node[2])
    return ''


def equation_native_to_latex(data):
    nodes = parse_equation_native(data)
    s = ''.join(tex(n) for n in nodes if n[0] in ('line', 'pile', 'matrix', 'tmpl', 'char'))
    s = re.sub(r'\s+', ' ', s).replace(r'\text{}', '').strip()
    if not s:
        raise MTEFError('公式转出来是空的')              # 学科网资料里几乎没有真正的空公式，按未识别处理，不静默丢内容
    return s


def ole_version(ole_bytes):
    """oleObject*.bin 里公式的 MTEF 版本号；不是 OLE 复合文件或没有 Equation Native 流时返回 None。"""
    import olefile
    try:
        ole = olefile.OleFileIO(io.BytesIO(ole_bytes))
    except Exception:
        return None
    try:
        return mtef_version(ole.openstream('Equation Native').read()) if ole.exists('Equation Native') else None
    finally:
        ole.close()


def ole_to_latex(ole_bytes):
    """oleObject*.bin（OLE 复合文件）→ LaTeX；不是 MathType 公式、含未支持的结构或转出来是空的时抛 MTEFError。"""
    import olefile
    try:
        ole = olefile.OleFileIO(io.BytesIO(ole_bytes))
    except Exception as e:
        raise MTEFError('不是 OLE 复合文件：%r' % e)
    try:
        if not ole.exists('Equation Native'):
            raise MTEFError('没有 Equation Native 流')
        return equation_native_to_latex(ole.openstream('Equation Native').read())
    finally:
        ole.close()


def main(argv=None):
    for path in (argv if argv is not None else sys.argv[1:]):
        with zipfile.ZipFile(path) as z:
            for name in sorted(n for n in z.namelist() if '/embeddings/' in n):
                try:
                    print(name, ole_to_latex(z.read(name)), sep='\t')
                except MTEFError as e:
                    print(name, '失败：%s' % e, sep='\t')


if __name__ == '__main__':
    main()
