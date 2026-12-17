#!/usr/bin/env python3
"""docx_math.py — 把全品 Word 文件的段落读成“原子流”：普通文字（含上下标、粗体）、OMML 公式（转 LaTeX）、图片、制表符。

只依赖标准库 + python-docx（读 zip/xml）。供 qbank_extract.py 调用，也可单独运行查看某个 docx 的转换效果：
    python3 docx_math.py <docx> [起始段落] [段落数]
"""
import re, sys, unicodedata, zipfile, posixpath
import xml.etree.ElementTree as ET

M = '{http://schemas.openxmlformats.org/officeDocument/2006/math}'
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
V = '{urn:schemas-microsoft-com:vml}'
PKG_R = '{http://schemas.openxmlformats.org/package/2006/relationships}'

# ---------- Unicode 数学符号 → LaTeX ----------
SYMBOLS = {
    '≤': r'\leqslant ', '≥': r'\geqslant ', '⩽': r'\leqslant ', '⩾': r'\geqslant ', '≠': r'\neq ', '≈': r'\approx ', '≡': r'\equiv ',
    '∈': r'\in ', '∉': r'\notin ', '∪': r'\cup ', '∩': r'\cap ', '⊆': r'\subseteq ', '⊇': r'\supseteq ', '⊂': r'\subset ', '⊃': r'\supset ',
    '⊊': r'\subsetneqq ', '⫋': r'\subsetneqq ', '⊋': r'\supsetneqq ', '⫌': r'\supsetneqq ', '⊄': r'\nsubseteq ', '⊈': r'\nsubseteq ',
    '⌀': r'\varnothing ', '∅': r'\varnothing ', '∞': r'\infty ', '±': r'\pm ', '∓': r'\mp ', '×': r'\times ', '÷': r'\div ', '·': r'\cdot ', '•': r'\cdot ',
    'π': r'\pi ', 'α': r'\alpha ', 'β': r'\beta ', 'γ': r'\gamma ', 'δ': r'\delta ', 'θ': r'\theta ', 'φ': r'\varphi ', 'ϕ': r'\phi ', 'ω': r'\omega ',
    'λ': r'\lambda ', 'μ': r'\mu ', 'ε': r'\varepsilon ', 'ρ': r'\rho ', 'σ': r'\sigma ', 'τ': r'\tau ', 'ξ': r'\xi ', 'η': r'\eta ', 'Δ': r'\Delta ', 'Ω': r'\Omega ',
    '∀': r'\forall ', '∃': r'\exists ', '∄': r'\nexists ', '¬': r'\neg ', '∧': r'\wedge ', '∨': r'\vee ',
    '→': r'\to ', '←': r'\leftarrow ', '⇒': r'\Rightarrow ', '⇐': r'\Leftarrow ', '⇔': r'\Leftrightarrow ', '↔': r'\leftrightarrow ', '↦': r'\mapsto ',
    '⇏': r'\nRightarrow ', '⇍': r'\nLeftarrow ', '⇎': r'\nLeftrightarrow ', '◆': r'\blacklozenge ', '◇': r'\lozenge ', '∣': r'\mid ',
    '∁': r'\complement ', '∵': r'\because ', '∴': r'\therefore ', '∠': r'\angle ', '△': r'\triangle ', '⊥': r'\perp ', '∥': r'\parallel ', '°': r'^{\circ}',
    '√': r'\surd ', '∑': r'\sum ', '∏': r'\prod ', '∫': r'\int ', '…': r'\cdots ', '⋯': r'\cdots ', '′': r"'", '″': r"''",
    'ℝ': r'\mathbf{R}', 'ℕ': r'\mathbf{N}', 'ℤ': r'\mathbf{Z}', 'ℚ': r'\mathbf{Q}', 'ℂ': r'\mathbf{C}',
    '−': '-', '–': '-', '—': '-', '＋': '+', '－': '-', '＝': '=', '＜': '<', '＞': '>', '（': '(', '）': ')', '，': ',', '．': '.', '：': ':', '；': ';',
    '∶': ':',                                                                  # U+2236 RATIO（原书“解∶”写法）：lmroman 无字形，归一化为冒号
    '{': r'\{', '}': r'\}', '%': r'\%', '&': r'\&', '#': r'\#', '~': r'\sim ', ' ': ' ',
    'Γ': r'\Gamma ', 'Θ': r'\Theta ', 'Λ': r'\Lambda ', 'Ξ': r'\Xi ', 'Π': r'\Pi ', 'Σ': r'\Sigma ', 'Φ': r'\Phi ', 'Ψ': r'\Psi ',
    '∽': r'\backsim ', '≌': r'\cong ', '≅': r'\cong ', '⊕': r'\oplus ', '⊗': r'\otimes ', '⊙': r'\odot ', '⋅': r'\cdot ',
    '⟹': r'\Longrightarrow ', '⟸': r'\Longleftarrow ', '⟺': r'\Longleftrightarrow ',
    **{chr(0x2080 + d): '_{%d}' % d for d in range(10)},
    # 全品 Word 原件正文里的私用区字符（宋体/Times 下无字形）：U+100C51 依题意与原书解析为否定号；
    # U+100C4B 是题目自定义的运算符号，含义由题目给出，统一显示为 ⊙。
    '\U00100C51': r'\neg ', '\U00100C4B': r'\odot ',
}


ROMAN = ['I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X', 'XI', 'XII']
SYMBOLS.update({'★': r'\bigstar ', '､': r'\text{、}', **{chr(0x2160 + n): r'\mathrm{%s}' % r for n, r in enumerate(ROMAN)},
                **{chr(0x2170 + n): r'\mathrm{%s}' % r.lower() for n, r in enumerate(ROMAN)}})

# MathType/Word 有时把圈号导出成 dingbat 变体（➀➁…/实心系列），TeX 字体没有这些字形；归一成对应 CJK 圈号（①-⑳），交给已有的 \textcircled 映射
DINGBAT_CIRCLED = {**{chr(0x2780 + n): chr(0x2460 + n) for n in range(10)},     # ➀-➉ → ①-⑩
                   **{chr(0x278A + n): chr(0x2460 + n) for n in range(10)},     # ➊-➓ → ①-⑩
                   **{chr(0x24EB + n): chr(0x246A + n) for n in range(10)}}     # ⑪-⑳ 实心 → ⑪-⑳


def merge_subscripts(s):
    """Unicode 下标数字逐字转成 _{d} 后，把相邻的合成一个下标（x₁₂ → x_{12}）。"""
    return re.sub(r'(?:_\{\d\}){2,}', lambda m: '_{%s}' % ''.join(re.findall(r'\d', m.group(0))), s)


BOLD_SETS = {'R', 'N', 'Z', 'Q', 'C'}
FW_MATH = {'＝': '=', '＋': '+', '－': '-', '＜': '<', '＞': '>', '｛': '{', '｝': '}', '｜': '|', '／': '/', '＊': '*', '＾': '^', '％': '%', '０': '0', '１': '1', '２': '2', '３': '3', '４': '4', '５': '5', '６': '6', '７': '7', '８': '8', '９': '9'}
ACCENTS = {'̂': r'\hat', '̄': r'\bar', '⃗': r'\vec', '̇': r'\dot', '̃': r'\tilde', '́': r'\acute', '⃖': r'\overleftarrow'}
NARY = {'∑': r'\sum', '∏': r'\prod', '∫': r'\int', '∬': r'\iint', '∮': r'\oint', '⋃': r'\bigcup', '⋂': r'\bigcap'}
FUNCS = {'sin', 'cos', 'tan', 'cot', 'sec', 'csc', 'log', 'lg', 'ln', 'exp', 'max', 'min', 'lim', 'arcsin', 'arccos', 'arctan'}
DELIM = {'(': ('\\left(', '\\right)'), ')': ('\\left(', '\\right)'), '[': ('\\left[', '\\right]'), ']': ('\\left[', '\\right]'),
         '{': ('\\left\\{', '\\right\\}'), '}': ('\\left\\{', '\\right\\}'), '|': ('\\left|', '\\right|'), '‖': ('\\left\\|', '\\right\\|'),
         '⟨': ('\\left\\langle', '\\right\\rangle'), '⟩': ('\\left\\langle', '\\right\\rangle'), '': ('\\left.', '\\right.')}
UNKNOWN_OMML = set()


def sym(text):
    """把 Unicode 数学符号替换为 LaTeX 命令（用于数学模式内部）。"""
    text = ''.join(DINGBAT_CIRCLED.get(ch, ch) for ch in text)
    out = []
    for run in re.findall(r'_+|[^_]+', text):
        if run[0] == '_':
            out.append(r'\underline{\qquad}' if len(run) > 1 else r'\_')   # 公式里用 __ 当填空线
            continue
        for ch in run:
            if 0x1D400 <= ord(ch) <= 0x1D7FF:
                ch = unicodedata.normalize('NFKC', ch)             # 数学斜体、粗体字母（𝑥）→ 普通字母
            out.append(SYMBOLS.get(ch, ch))
    s = merge_subscripts(''.join(out))
    s = re.sub(r'[①-⑳]', lambda m: r'\text{\textcircled{\scriptsize %d}}' % (ord(m.group(0)) - 0x2460 + 1), s)
    # 函数名
    s = re.sub(r'(?<![\\A-Za-z])(sin|cos|tan|cot|log|lg|ln|max|min|lim|arcsin|arccos|arctan)(?![A-Za-z])', r'\\\1 ', s)
    return s


TEXT_GLYPHS = {'★': r'$\bigstar$', '､': '、', '⇏': r'$\nRightarrow$', '⇍': r'$\nLeftarrow$', '⇎': r'$\nLeftrightarrow$', '◆': r'$\blacklozenge$', '◇': r'$\lozenge$', '∣': r'$\mid$',
               **{chr(0x2160 + n): r for n, r in enumerate(ROMAN)}, **{chr(0x2170 + n): r.lower() for n, r in enumerate(ROMAN)}}


def esc_text(text):
    """普通文字（数学模式外）的 LaTeX 转义；正文字体缺字的符号（★、罗马数字、半角顿号）换成可排的写法。"""
    t = ''.join(DINGBAT_CIRCLED.get(ch, ch) for ch in text)
    t = t.replace('\\', r'\textbackslash ').replace('%', r'\%').replace('&', r'\&').replace('#', r'\#').replace('$', r'\$').replace('_', r'\_').replace('^', r'\^{}')
    t = ''.join(TEXT_GLYPHS.get(ch, ch) for ch in t)
    return re.sub(r'[①-⑳]', lambda m: r'\textcircled{\scriptsize %d}' % (ord(m.group(0)) - 0x2460 + 1), t)


# ---------- OMML → LaTeX ----------
def _val(el, path, default=None):
    node = el.find(path)
    if node is None:
        return default
    return node.get(M + 'val', default)


def _children_latex(el):
    return ''.join(omml(c) for c in el)


def _rows(el):
    """m:m 或 m:eqArr 的各行 LaTeX。"""
    if el.tag == M + 'm':
        return [' & '.join(omml(e) for e in mr.findall(M + 'e')) for mr in el.findall(M + 'mr')]
    if el.tag == M + 'eqArr':
        return [omml(e) for e in el.findall(M + 'e')]
    return None


def omml(el):
    tag = el.tag
    if tag in (M + 'oMath', M + 'oMathPara', M + 'e', M + 'num', M + 'den', M + 'sub', M + 'sup', M + 'deg', M + 'lim', M + 'fName'):
        return _children_latex(el)
    if tag == M + 'r':
        txt = ''.join(t.text or '' for t in el.iter(M + 't'))
        rpr = el.find(W + 'rPr')
        bold = rpr is not None and rpr.find(W + 'b') is not None
        if bold and txt.strip() in BOLD_SETS:
            return r'\mathbf{%s}' % txt.strip()
        return sym(txt)
    if tag == M + 'f':
        typ = _val(el, M + 'fPr/' + M + 'type')
        num, den = omml(el.find(M + 'num')), omml(el.find(M + 'den'))
        if typ == 'lin':
            return '{%s}/{%s}' % (num, den)
        if typ == 'noBar':
            return r'\genfrac{}{}{0pt}{}{%s}{%s}' % (num, den)
        return r'\frac{%s}{%s}' % (num, den)
    if tag == M + 'd':
        pr = el.find(M + 'dPr')
        beg, end, sep = '(', ')', '|'
        if pr is not None:
            b = pr.find(M + 'begChr'); e_ = pr.find(M + 'endChr'); s_ = pr.find(M + 'sepChr')
            if b is not None: beg = b.get(M + 'val', '')
            if e_ is not None: end = e_.get(M + 'val', '')
            if s_ is not None: sep = s_.get(M + 'val', '|')
        beg, end = beg.strip(), end.strip()                      # 定界符为空格时按“没有”处理，否则会生成缺定界符的 \right
        es = el.findall(M + 'e')
        # 方程组 / 不等式组：左花括号、无右括号、内部是矩阵或方程阵列
        if beg == '{' and end == '' and len(es) == 1:
            inner = [c for c in es[0] if c.tag in (M + 'm', M + 'eqArr')]
            if len(inner) == 1 and len(list(es[0])) == 1:
                rows = _rows(inner[0])
                return r'\begin{cases}%s\end{cases}' % r' \\ '.join(rows)
        if beg == '|' and end == '':
            return r'\mid ' + ' '.join(omml(e) for e in es)
        if beg == '' and end == '':
            return ' '.join(omml(e) for e in es)
        left = DELIM.get(beg, ('\\left' + beg, ''))[0] if beg in DELIM else '\\left' + sym(beg)
        right = DELIM.get(end, ('', '\\right' + end))[1] if end in DELIM else '\\right' + sym(end)
        body = (' ' + sym(sep) + ' ').join(omml(e) for e in es)
        return '%s%s%s' % (left, body, right)
    if tag == M + 'm':
        return r'\begin{matrix}%s\end{matrix}' % r' \\ '.join(_rows(el))
    if tag == M + 'eqArr':
        return r'\begin{aligned}%s\end{aligned}' % r' \\ '.join(_rows(el))
    if tag == M + 'rad':
        hide = el.find(M + 'radPr/' + M + 'degHide')
        deg_el = el.find(M + 'deg')
        deg = omml(deg_el) if deg_el is not None else ''
        e = omml(el.find(M + 'e'))
        if (hide is not None and hide.get(M + 'val', 'on') not in ('0', 'off', 'false')) or not deg.strip():
            return r'\sqrt{%s}' % e
        return r'\sqrt[%s]{%s}' % (deg, e)
    if tag == M + 'sSup':
        return '{%s}^{%s}' % (omml(el.find(M + 'e')), omml(el.find(M + 'sup')))
    if tag == M + 'sSub':
        return '{%s}_{%s}' % (omml(el.find(M + 'e')), omml(el.find(M + 'sub')))
    if tag == M + 'sSubSup':
        return '{%s}_{%s}^{%s}' % (omml(el.find(M + 'e')), omml(el.find(M + 'sub')), omml(el.find(M + 'sup')))
    if tag == M + 'sPre':
        return '{}_{%s}^{%s}{%s}' % (omml(el.find(M + 'sub')), omml(el.find(M + 'sup')), omml(el.find(M + 'e')))
    if tag == M + 'bar':
        pos = _val(el, M + 'barPr/' + M + 'pos', 'bot')
        cmd = r'\overline' if pos == 'top' else r'\underline'
        return '%s{%s}' % (cmd, omml(el.find(M + 'e')))
    if tag == M + 'groupChr':
        pos = _val(el, M + 'groupChrPr/' + M + 'pos', 'bot')
        cmd = r'\overbrace' if pos == 'top' else r'\underbrace'
        return '%s{%s}' % (cmd, omml(el.find(M + 'e')))
    if tag == M + 'limLow':
        return r'\underset{%s}{%s}' % (omml(el.find(M + 'lim')), omml(el.find(M + 'e')))
    if tag == M + 'limUpp':
        return r'\overset{%s}{%s}' % (omml(el.find(M + 'lim')), omml(el.find(M + 'e')))
    if tag == M + 'acc':
        chr_ = _val(el, M + 'accPr/' + M + 'chr', '̂')
        return '%s{%s}' % (ACCENTS.get(chr_, r'\hat'), omml(el.find(M + 'e')))
    if tag == M + 'nary':
        chr_ = _val(el, M + 'naryPr/' + M + 'chr', '∫')
        op = NARY.get(chr_, r'\int')
        sub, sup = el.find(M + 'sub'), el.find(M + 'sup')
        s = op
        if sub is not None and list(sub): s += '_{%s}' % omml(sub)
        if sup is not None and list(sup): s += '^{%s}' % omml(sup)
        return s + ' ' + omml(el.find(M + 'e'))
    if tag == M + 'func':
        name = omml(el.find(M + 'fName')).strip()
        return '%s %s' % (name, omml(el.find(M + 'e')))
    if tag in (M + 'box', M + 'borderBox', M + 'phant'):
        return omml(el.find(M + 'e'))
    if tag.endswith('Pr') or tag == M + 'ctrlPr':
        return ''
    UNKNOWN_OMML.add(tag.replace(M, 'm:'))
    return _children_latex(el)


# ---------- 段落 → 原子流 ----------
class Atom(dict):
    """kind: text | math | img | tab | br ；text 原子只含一个字符。"""
    pass


def _run_props(r):
    rpr = r.find(W + 'rPr')
    sup = sub = bold = underline = False
    if rpr is not None:
        va = rpr.find(W + 'vertAlign')
        if va is not None:
            v = va.get(W + 'val')
            sup, sub = v == 'superscript', v == 'subscript'
        b = rpr.find(W + 'b')
        bold = b is not None and b.get(W + 'val', 'true') not in ('0', 'false')
        u = rpr.find(W + 'u')
        underline = u is not None and u.get(W + 'val', 'single') not in ('none', '0', 'false')
    return sup, sub, bold, underline


class DocxReader:
    """numbering=True 时把 Word 自动编号（numbering.xml，段落直接或经段落样式引用）渲染成段首文字；
    默认关闭，因为打开后旧文档会多出编号条目、题目 ID 随之改变，只对清单里标 numbering 的文档打开。"""

    def __init__(self, path, numbering=False):
        self.path = path
        self.z = zipfile.ZipFile(path)
        self.root = ET.fromstring(self.z.read('word/document.xml'))
        self.rels = {}
        try:
            rroot = ET.fromstring(self.z.read('word/_rels/document.xml.rels'))
            for rel in rroot:
                self.rels[rel.get('Id')] = rel.get('Target')
        except KeyError:
            pass
        self.body = self.root.find(W + 'body')
        self.numbering = numbering
        self.mtef_ok = self.mtef_failed = 0
        self.nums, self.abstract, self.style_num, self.counters = {}, {}, {}, {}
        if numbering:
            self._read_numbering()

    def _read_numbering(self):
        try:
            root = ET.fromstring(self.z.read('word/numbering.xml'))
        except KeyError:
            return
        for an in root.findall(W + 'abstractNum'):
            levels = {}
            for lvl in an.findall(W + 'lvl'):
                start, fmt, text = lvl.find(W + 'start'), lvl.find(W + 'numFmt'), lvl.find(W + 'lvlText')
                levels[int(lvl.get(W + 'ilvl'))] = (int(start.get(W + 'val')) if start is not None else 1,
                                                    fmt.get(W + 'val') if fmt is not None else 'decimal',
                                                    text.get(W + 'val') if text is not None else '')
            self.abstract[an.get(W + 'abstractNumId')] = levels
        for num in root.findall(W + 'num'):
            a = num.find(W + 'abstractNumId')
            overrides = {int(o.get(W + 'ilvl')): int(o.find(W + 'startOverride').get(W + 'val'))
                         for o in num.findall(W + 'lvlOverride') if o.find(W + 'startOverride') is not None}
            self.nums[num.get(W + 'numId')] = (a.get(W + 'val') if a is not None else None, overrides)
        try:
            styles = ET.fromstring(self.z.read('word/styles.xml'))
        except KeyError:
            return
        based = {}
        for st in styles.findall(W + 'style'):
            sid = st.get(W + 'styleId')
            npr = st.find(W + 'pPr/' + W + 'numPr')
            if npr is not None:
                nid, ilvl = npr.find(W + 'numId'), npr.find(W + 'ilvl')
                self.style_num[sid] = (nid.get(W + 'val') if nid is not None else None, int(ilvl.get(W + 'val')) if ilvl is not None else 0)
            b = st.find(W + 'basedOn')
            if b is not None:
                based[sid] = b.get(W + 'val')
        for sid in based:
            cur, seen = sid, set()
            while cur not in self.style_num and cur in based and cur not in seen:
                seen.add(cur); cur = based[cur]
            if cur in self.style_num:
                self.style_num.setdefault(sid, self.style_num[cur])

    def number_label(self, p):
        ppr = p.find(W + 'pPr')
        if ppr is None or not self.nums:
            return ''
        nid, ilvl = None, 0
        ps = ppr.find(W + 'pStyle')
        if ps is not None and ps.get(W + 'val') in self.style_num:
            nid, ilvl = self.style_num[ps.get(W + 'val')]
        npr = ppr.find(W + 'numPr')
        if npr is not None:
            n, l = npr.find(W + 'numId'), npr.find(W + 'ilvl')
            if n is not None: nid = n.get(W + 'val')
            if l is not None: ilvl = int(l.get(W + 'val'))
        if not nid or nid == '0' or nid not in self.nums:
            return ''
        aid, overrides = self.nums[nid]
        levels = self.abstract.get(aid, {})
        if ilvl not in levels:
            return ''
        counters = self.counters.setdefault(('num', nid) if overrides else ('abstract', aid), {})   # 实例号与定义号分开计数，免得 numId 1 与 abstractNum 1 共用计数器
        counters[ilvl] = counters.get(ilvl, overrides.get(ilvl, levels[ilvl][0]) - 1) + 1
        for deeper in [k for k in counters if k > ilvl]:
            del counters[deeper]
        if levels[ilvl][1] in ('bullet', 'none'):
            return ''

        def value(level):
            v = counters.get(level, levels.get(level, (1,))[0])
            fmt = levels.get(level, (1, 'decimal', ''))[1]
            if fmt in ('chineseCounting', 'chineseCountingThousand', 'ideographTraditional', 'taiwaneseCounting'):
                return '一二三四五六七八九十'[v - 1] if 1 <= v <= 10 else str(v)
            if fmt in ('decimalEnclosedCircle', 'decimalEnclosedCircleChinese'):
                return chr(0x2460 + v - 1) if 1 <= v <= 20 else str(v)
            if fmt in ('lowerLetter', 'upperLetter'):
                return chr((96 if fmt == 'lowerLetter' else 64) + v) if 1 <= v <= 26 else str(v)
            if fmt in ('lowerRoman', 'upperRoman'):
                r = ROMAN[v - 1] if 1 <= v <= len(ROMAN) else str(v)
                return r.lower() if fmt == 'lowerRoman' else r
            return str(v)
        return re.sub(r'%(\d)', lambda m: value(int(m.group(1)) - 1), levels[ilvl][2])

    def _is_equation(self, node):
        ole = node.find('.//{urn:schemas-microsoft-com:office:office}OLEObject')
        return ole is not None and (ole.get('ProgID') or '').startswith('Equation.')

    def ole_math(self, obj):
        """MathType（Equation.*）OLE → LaTeX；不是公式对象或含未支持的结构时返回 None（调用方保留 OLE 警告）。"""
        from qbank import mtef
        ole = obj.find('.//{urn:schemas-microsoft-com:office:office}OLEObject')
        if ole is None or not (ole.get('ProgID') or '').startswith('Equation.'):
            return None
        _, data = self.media_bytes(ole.get(R + 'id'))
        if not data:
            return None
        try:
            latex = mtef.ole_to_latex(data)
        except mtef.MTEFError:
            self.mtef_failed += 1
            return None
        self.mtef_ok += 1
        return latex

    def media_bytes(self, rid):
        target = self.rels.get(rid)
        if not target:
            return None, None
        name = posixpath.normpath(posixpath.join('word', target))
        try:
            return name, self.z.read(name)
        except KeyError:
            return name, None

    def blocks(self):
        """按文档顺序产出 ('p', element) 与 ('tbl', element)。"""
        for child in self.body:
            if child.tag == W + 'p':
                yield 'p', child
            elif child.tag == W + 'tbl':
                yield 'tbl', child

    def para_atoms(self, p):
        atoms = [Atom(kind='text', ch=ch, sup=False, sub=False, bold=False, underline=False) for ch in (self.number_label(p) if self.numbering else '')]
        self._fields = []                 # 段内域：[{'instr': [...], 'result': bool}]
        self._walk(p, atoms)
        return atoms

    def _field_char(self, node, atoms):
        """Word 域：EQ 域公式（eq \\f(4,2x-6) 之类）没有可读的结果，标成未转换公式；QUOTE 域的内容在指令区，结果区不读。"""
        kind = node.get(W + 'fldCharType')
        if kind == 'begin':
            self._fields.append({'instr': [], 'result': False})
        elif self._fields and kind in ('separate', 'end'):
            top = self._fields[-1]
            if not top['result'] and re.match(r'\s*EQ\b', ''.join(top['instr']), re.I):
                atoms.append(Atom(kind='ole', field='EQ'))
            top['result'] = True
            if kind == 'end':
                self._fields.pop()

    def _textboxes(self, node, atoms):
        """文本框（mc:Choice 里的 w:txbxContent，Fallback 是同一内容的 VML 副本）：文字不进正文，只作为 textbox 原子交给抽取器，
        由它决定是否当栏目标题用（学科网把“考点一 …”之类的栏目标题放在文本框里）。"""
        choice = node.find('{http://schemas.openxmlformats.org/markup-compatibility/2006}Choice')
        if choice is None:
            return
        for box in choice.iter(W + 'txbxContent'):
            texts = [atoms_plain(self.para_atoms_plain(p)).strip() for p in box.iter(W + 'p')]
            texts = [t for t in texts if t]
            if texts:
                atoms.append(Atom(kind='textbox', texts=texts))

    def para_atoms_plain(self, p):
        saved = getattr(self, '_fields', [])
        atoms = []
        self._fields = []
        self._walk(p, atoms)
        self._fields = saved
        return atoms

    def _hidden(self):
        """当前处在 EQ / QUOTE 域的结果区：这里的内容是域的显示缓存，不读。"""
        return any(f['result'] and re.match(r'\s*(EQ|QUOTE)\b', ''.join(f['instr']), re.I) for f in getattr(self, '_fields', ()))

    def _walk(self, el, atoms):
        for child in el:
            tag = child.tag
            if tag in (M + 'oMath', M + 'oMathPara') and self._hidden():
                continue
            if tag in (M + 'oMath',):
                atoms.append(Atom(kind='math', latex=re.sub(r'\s+', ' ', omml(child)).strip()))
            elif tag == M + 'oMathPara':
                for om in child.findall(M + 'oMath'):
                    atoms.append(Atom(kind='math', latex=re.sub(r'\s+', ' ', omml(om)).strip(), display=True))
            elif tag == W + 'r':
                sup, sub, bold, underline = _run_props(child)
                for node in child:
                    if node.tag == W + 'fldChar':
                        self._field_char(node, atoms)
                        continue
                    if node.tag == W + 'instrText':
                        if getattr(self, '_fields', None):
                            self._fields[-1]['instr'].append(node.text or '')
                        continue
                    if self._hidden():
                        continue
                    if node.tag == W + 't':
                        for ch in (node.text or ''):
                            atoms.append(Atom(kind='text', ch=ch, sup=sup, sub=sub, bold=bold, underline=underline))
                    elif node.tag == W + 'tab':
                        atoms.append(Atom(kind='tab'))
                    elif node.tag in (W + 'br', W + 'cr'):
                        atoms.append(Atom(kind='br'))
                    elif node.tag == W + 'sym':
                        ch = node.get(W + 'char')
                        atoms.append(Atom(kind='text', ch='?', sup=sup, sub=sub, bold=bold, underline=underline, sym=ch))
                    elif node.tag == '{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent':
                        self._textboxes(node, atoms)
                    elif node.tag in (W + 'object', W + 'pict') and self._is_equation(node):
                        # 公式对象在 w:object 里，也有的包在 w:pict 里（同一段落里两种都出现过）
                        latex = self.ole_math(node)           # MathType 公式转 LaTeX；转不了的只做标记
                        if latex is None:
                            atoms.append(Atom(kind='ole'))
                        elif latex:
                            atoms.append(Atom(kind='math', latex=latex, src='mtef'))
                    elif node.tag in (W + 'drawing', W + 'pict', W + 'object'):
                        found = False
                        for blip in node.iter(A + 'blip'):
                            rid = blip.get(R + 'embed')
                            atoms.append(Atom(kind='img', rid=rid)); found = True
                        for im in node.iter(V + 'imagedata'):
                            rid = im.get(R + 'id')
                            atoms.append(Atom(kind='img', rid=rid)); found = True
                        if node.tag == W + 'object' and not found:
                            atoms.append(Atom(kind='ole'))    # 其他嵌入对象（画图等）按预览图收；没有预览图的只做标记，不静默丢掉
            elif tag in (W + 'pPr', W + 'rPr', W + 'bookmarkStart', W + 'bookmarkEnd', W + 'proofErr'):
                continue
            else:
                self._walk(child, atoms)


# ---------- 原子流 → 纯文本 / LaTeX ----------
CJK_RANGES = [(0x3000, 0x303F), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0xFF00, 0xFFEF), (0x2018, 0x201F), (0x2026, 0x2026), (0x3008, 0x3011),
              (0x2460, 0x24FF), (0x2160, 0x217F), (0x25A0, 0x25B2), (0x25B4, 0x25FF), (0x2600, 0x27BF), (0x203B, 0x203B), (0x2030, 0x2030), (0x2103, 0x2103)]
PH_MATH = ''   # 公式占位（属数学类）
PH_TEXT = ''   # 文本类占位（如答题括号、填空横线、图片）


def is_cjk(ch):
    o = ord(ch)
    return any(a <= o <= b for a, b in CJK_RANGES)


def atoms_plain(atoms):
    out = []
    for a in atoms:
        k = a['kind']
        if k == 'text':
            ch = a['ch']
            if a.get('sup'): out.append('^{%s}' % ch)
            elif a.get('sub'): out.append('_{%s}' % ch)
            else: out.append(ch)
        elif k == 'math': out.append('$%s$' % a['latex'])
        elif k == 'img': out.append('[图]')
        elif k == 'ole': out.append('[公式]')
        elif k == 'tab': out.append('\t')
        elif k == 'br': out.append('\n')
    s = ''.join(out)
    s = re.sub(r'\^\{(.)\}\^\{(.)\}', r'^{\1\2}', s)
    s = re.sub(r'_\{(.)\}_\{(.)\}', r'_{\1\2}', s)
    return s


def _join_math(body, piece):
    if piece[:1].isalpha() and re.search(r'\\[A-Za-z]+$', body):
        return body + ' ' + piece
    return body + piece


def atoms_latex(atoms, img_paths=None, img_height='2.6cm', sets=('R', 'Q', 'Z', 'N')):
    """把原子流渲染成可编译的 LaTeX 行内文本：中文保持文本，数学片段自动包进 $…$。"""
    # 1) 合并连续上下标，构造字符流
    stream = []   # (char, cls, payload)  cls: 'M' 数学类 / 'T' 文本类 / 'S' 空白
    payload = []
    i = 0
    n = len(atoms)
    while i < n:
        a = atoms[i]
        k = a['kind']
        if k == 'text':
            if a.get('sup') or a.get('sub'):
                key = 'sup' if a.get('sup') else 'sub'
                j = i
                buf = ''
                while j < n and atoms[j]['kind'] == 'text' and atoms[j].get(key):
                    buf += atoms[j]['ch']; j += 1
                i = j
                mark = '^' if key == 'sup' else '_'
                stream.append((PH_MATH, 'M', '%s{%s}' % (mark, sym(buf))))
                continue
            ch = FW_MATH.get(a['ch'], a['ch'])
            if a.get('bold') and ch in BOLD_SETS:
                # 黑体 R N Z Q C → 数集
                stream.append((PH_MATH, 'M', r'\mathbf{%s}' % ch))
            elif ch.isspace() or ch == '\u3000':
                stream.append((ch, 'S', None))
            elif is_cjk(ch):
                stream.append((ch, 'T', None))
            else:
                stream.append((ch, 'M', None))
            i += 1
        elif k == 'math':
            stream.append((PH_MATH, 'M', a['latex']))
            i += 1
        elif k == 'img':
            path = (img_paths or {}).get(a.get('rid'))
            tex = r'\includegraphics[height=%s]{%s}' % (img_height, path) if path else ('' if path == '' else r'\textbf{[图]}')
            stream.append((PH_TEXT, 'T', tex))
            i += 1
        elif k == 'ole':
            stream.append((PH_TEXT, 'T', r'\textbf{[公式]}')); i += 1
        elif k == 'tab':
            stream.append((' ', 'S', None)); i += 1
        elif k == 'br':
            stream.append((PH_TEXT, 'T', r'\par ')); i += 1
        else:
            i += 1

    # 2) 行尾空白；答题括号 (　 ) 与填空横线 → 文本类占位
    while stream and stream[-1][1] == 'S':
        stream.pop()
    chars = ''.join(c for c, _, _ in stream)
    mparen = re.search(r'[(（]\s*[　 ]*\s*[)）]\s*$', chars)
    if mparen:
        stream = stream[:mparen.end()]
        chars = chars[:mparen.end()]
    replaced = list(stream)
    for m in re.finditer(r'[(（]\s*[　 ]*\s*[)）]', chars):
        replaced[m.start()] = (PH_TEXT, 'T', r'（\qquad）')
        for k2 in range(m.start() + 1, m.end()):
            replaced[k2] = None
    for m in re.finditer(r'[　]{2,}|_{2,}', chars):              # 文字里的“__”“____”都是填空线
        if replaced[m.start()] is None:
            continue
        replaced[m.start()] = (PH_TEXT, 'T', r'\underline{\hspace{1.6cm}}')
        for k2 in range(m.start() + 1, m.end()):
            replaced[k2] = None
    stream = [s for s in replaced if s is not None]

    # 3) 分段：数学类连续片段（允许中间空格）包进 $…$
    out = []
    buf = []          # 当前数学片段的 (char, payload)
    def flush():
        if not buf:
            return
        body = ''
        has_content = False
        for c, p in buf:
            if p is not None:
                body = _join_math(body, p); has_content = True
            elif c.isspace():
                body += ' '
            else:
                body = _join_math(body, r'\_' if c == '_' else SYMBOLS.get(c, c))   # 文字里单个下划线是字面的，不是下标
                if c.isalnum() or c not in ',.;:\'"()[]': has_content = True
        body = merge_subscripts(body.strip())
        if re.fullmatch(r'\d+(\.\d+)?', body) or body in ('Venn', 'cm', 'km', 'kg', 'min'):
            out.append(body); buf.clear(); return
        if not has_content:
            out.append(esc_text(''.join(c for c, _ in buf)))
        else:
            body = re.sub(r'(\\\{[^{}|]{1,28}?)(?<!\\left)(?<!\\right)\|', r'\1\\mid ', body)     # {x|…} 的竖线
            if sets:
                alt = '|'.join(sets)
                body = re.sub(r'(\\in |\\notin )(%s)(?![A-Za-z])' % alt, r'\1\\mathbf{\2}', body)      # x∈R 的数集
                body = re.sub(r'(\\complement )_\{(%s)\}' % alt, r'\\complement_{\\mathbf{\2}}', body)  # ∁_R A
                body = re.sub(r'(\\in |\\notin )\\mathbf\{N\}\^\{(\*|\+)\}', r'\1\\mathbf{N}^{\2}', body)
                if body.strip() in sets:
                    body = r'\mathbf{%s}' % body.strip()
                body = re.sub(r'(?<![A-Za-z\\{])N\^\{(\*|\+)\}', r'\\mathbf{N}^{\1}', body)
                body = re.sub(r'(\\subsetneqq |\\subseteq |\\supseteq |\\subset |\\supset )(%s)(?![A-Za-z])' % alt, r'\1\\mathbf{\2}', body)
                body = re.sub(r'(?<![A-Za-z\\{])(%s)(\\subsetneqq |\\subseteq |\\subset )' % alt, r'\\mathbf{\1}\2', body)
            suffix = ''
            prefix = ''
            while body and body[0] in ',.;:':
                prefix += body[0]; body = body[1:].lstrip()
            if re.fullmatch(r'\(\d\)', body):
                out.append(esc_text(prefix) + body); buf.clear(); return
            while body and body[-1] in ',.;:' and not re.search(r'\d\.$|\\(left|right)\.$', body):
                suffix = body[-1] + suffix; body = body[:-1].rstrip()
            if not body:
                out.append(esc_text(prefix + suffix)); buf.clear(); return
            body = re.sub(r'\s+', ' ', body)
            out.append(esc_text(prefix) + '$%s$' % body + esc_text(suffix))
        buf.clear()
    pending_space = ''
    for idx, (c, cls, p) in enumerate(stream):
        if cls == 'M':
            if pending_space and buf:
                buf.append((' ', None))
            pending_space = ''
            buf.append((c, p))
        elif cls == 'S':
            if buf:
                # 空格后若还是数学类，则留在片段内
                nxt = next((s for s in stream[idx + 1:] if s[1] != 'S'), None)
                if nxt and nxt[1] == 'M':
                    pending_space = ' '
                else:
                    flush(); out.append(' ')
            else:
                out.append(' ')
        else:
            flush(); pending_space = ''
            out.append(p if p is not None else esc_text(c))
    flush()
    s = ''.join(out)
    s = re.sub(r'[ \t]+', ' ', s).strip()
    s = s.replace('$ $', ' ')
    return s


if __name__ == '__main__':
    path = sys.argv[1]
    start = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    count = int(sys.argv[3]) if len(sys.argv) > 3 else 40
    rd = DocxReader(path)
    k = 0
    for kind, el in rd.blocks():
        if kind != 'p':
            continue
        atoms = rd.para_atoms(el)
        plain = atoms_plain(atoms).strip()
        if not plain:
            continue
        if k >= start:
            print('P:', plain)
            print('L:', atoms_latex(atoms))
            print()
        k += 1
        if k >= start + count:
            break
    if UNKNOWN_OMML:
        print('未知 OMML:', UNKNOWN_OMML)
