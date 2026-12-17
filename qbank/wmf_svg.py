"""wmf_svg.py — WMF/EMF 预览图渲染：libwmf（wmf2svg）→ SVG，Symbol 字体字节按 Adobe Symbol 编码表映射回 Unicode，
无头 Chrome 整页渲染后按行裁成表示“Q”这类 Euclid 字体字形，映射表没覆盖时保持原样并在 SVG 注释里留记号。"""
import os, re, shutil, struct, subprocess

# Adobe Symbol 编码 → Unicode（unicode.org/Public/MAPPINGS/VENDORS/ADOBE/symbol.txt；未含 CUS 私有区）
SYMBOL = {
    0x20: 0x20, 0x21: 0x21, 0x22: 0x2200, 0x23: 0x23, 0x24: 0x2203, 0x25: 0x25, 0x26: 0x26, 0x27: 0x220B,
    0x28: 0x28, 0x29: 0x29, 0x2A: 0x2217, 0x2B: 0x2B, 0x2C: 0x2C, 0x2D: 0x2212, 0x2E: 0x2E, 0x2F: 0x2F,
    0x3A: 0x3A, 0x3B: 0x3B, 0x3C: 0x3C, 0x3D: 0x3D, 0x3E: 0x3E, 0x3F: 0x3F, 0x40: 0x2245, 0x44: 0x2206,
    0x4A: 0x03D1, 0x56: 0x03C2, 0x5B: 0x5B, 0x5C: 0x2234, 0x5D: 0x5D, 0x5E: 0x22A5, 0x5F: 0x5F,
    0x6A: 0x03D5, 0x6D: 0x03BC, 0x76: 0x03D6,
    0x7B: 0x7B, 0x7C: 0x7C, 0x7D: 0x7D, 0x7E: 0x223C,
    0xA0: 0x20AC, 0xA1: 0x03D2, 0xA2: 0x2032, 0xA3: 0x2264, 0xA4: 0x2215, 0xA5: 0x221E, 0xA6: 0x0192,
    0xA7: 0x2663, 0xA8: 0x2666, 0xA9: 0x2665, 0xAA: 0x2660, 0xAB: 0x2194, 0xAC: 0x2190, 0xAD: 0x2191,
    0xAE: 0x2192, 0xAF: 0x2193,
    0xB0: 0xB0, 0xB1: 0xB1, 0xB2: 0x2033, 0xB3: 0x2265, 0xB4: 0xD7, 0xB5: 0x221D, 0xB6: 0x2202,
    0xB7: 0x2022, 0xB8: 0xF7, 0xB9: 0x2260, 0xBA: 0x2261, 0xBB: 0x2248, 0xBC: 0x2026, 0xBF: 0x21B5,
    0xC0: 0x2135, 0xC1: 0x2111, 0xC2: 0x211C, 0xC3: 0x2118, 0xC4: 0x2297, 0xC5: 0x2295, 0xC6: 0x2205,
    0xC7: 0x2229, 0xC8: 0x222A, 0xC9: 0x2283, 0xCA: 0x2287, 0xCB: 0x2284, 0xCC: 0x2282, 0xCD: 0x2286,
    0xCE: 0x2208, 0xCF: 0x2209,
    0xD0: 0x2220, 0xD1: 0x2207, 0xD5: 0x220F, 0xD6: 0x221A, 0xD7: 0x22C5, 0xD8: 0xAC, 0xD9: 0x2227,
    0xDA: 0x2228, 0xDB: 0x21D4, 0xDC: 0x21D0, 0xDD: 0x21D1, 0xDE: 0x21D2, 0xDF: 0x21D3,
    0xE0: 0x25CA, 0xE1: 0x2329, 0xE5: 0x2211, 0xF1: 0x232A, 0xF2: 0x222B, 0xF3: 0x2320, 0xF5: 0x2321,
}
for _i in range(0x41, 0x5B):
    SYMBOL.setdefault(_i, 0x0391 + _i - 0x41)
for _i in range(0x61, 0x7B):
    SYMBOL.setdefault(_i, 0x03B1 + _i - 0x61)

# MathType 的 MT Extra（libwmf 把字体名抹成 Times）：看到的字形 → Unicode（在学科网 MathType 预览上对照过）
MT_EXTRA = {'Q': 0x2234}

_TEXT_RE = re.compile(r'(<text[^>]*font-family:Symbol[^>]*>)(.*?)(</text>)', re.S)


def placeable_size(data):
    """placeable WMF 的显示尺寸（点）；非 placeable 返回 None。"""
    if len(data) >= 16 and data[:4] == b'\xd7\xcd\xc6\x9a':
        _, _, left, top, right, bottom, inch = struct.unpack('<IHhhhhH', data[:16])
        if inch > 0 and right > left and bottom > top:
            return (right - left) * 72.0 / inch, (bottom - top) * 72.0 / inch
    return None


def svg_of_wmf(wmf_bytes, work_dir, name):
    """WMF/EMF 字节 → libwmf 的 SVG 文本；失败返回 None。"""
    wmf2svg = shutil.which('wmf2svg')
    if not wmf2svg:
        return None
    src = os.path.join(work_dir, name + '.wmf')
    with open(src, 'wb') as f:
        f.write(wmf_bytes)
    dst = os.path.join(work_dir, name + '.svg')
    res = subprocess.run([wmf2svg, src, '-o', dst], capture_output=True, timeout=30)
    if res.returncode != 0 or not os.path.exists(dst) or os.path.getsize(dst) == 0:
        for f in (src, dst):
            try:
                os.remove(f)
            except OSError:
                pass
        return None
    with open(dst, 'rb') as f:
        svg = f.read().decode('latin1')
    return fix_symbol(svg)


def fix_symbol(svg):
    """libwmf 把 Symbol 字体的字节原样吐进 <text>：按 Adobe Symbol 编码表映射成 Unicode。
    含疑似 Euclid/MT Extra 字形（如 Q 表示 ∴）时映射并在 SVG 开头注释，方便人工复核。"""
    notes = []

    def repl(m):
        body = m.group(2)
        out = []
        for ch in body:
            o = ord(ch)
            if 0x20 <= o <= 0xFF:
                mapped = SYMBOL.get(o, o)
                if mapped != o:
                    notes.append('U+%04X→U+%04X' % (o, mapped))
                out.append(chr(mapped))
            else:
                out.append(ch)
        return m.group(1) + ''.join(out) + m.group(3)

    svg = _TEXT_RE.sub(repl, svg)
    for ch, uni in MT_EXTRA.items():
        if '>' + ch + '</text>' in svg:
            svg = svg.replace('>' + ch + '</text>', '>' + chr(uni) + '</text>')
            notes.append('%s→U+%04X（Euclid/MT Extra 字形，待复核）' % (ch, uni))
    if notes:
        if '<svg' in svg:
            svg = svg.replace('<svg', '<!-- wmf_svg 字形映射：' + '、'.join(sorted(set(notes))) + ' -->\n<svg', 1)
    return svg.replace('font-family:Symbol', "'Times New Roman', Symbol, serif")


def _svg_box(svg):
    m = re.search(r'width="(\d+)" height="(\d+)"', svg)
    return (int(m.group(1)), int(m.group(2))) if m else (300, 100)


def render_pngs(svgs, work_dir, width=560, chunk_px=12000):
    """{编号: SVG 文本} → {编号: PNG 路径}。所有 SVG 缩放到版宽后排进一整页 HTML，无头 Chrome 一次截图，
    再按排版时记下的行高裁开；超高的分块截图。Chrome 只能读用户目录下的文件，work_dir 要在仓库内。"""
    chrome = (os.environ.get('QB_CHROME') or shutil.which('google-chrome')
              or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    if not (chrome and os.path.isfile(chrome)):
        return {}
    try:
        from PIL import Image
    except ImportError:
        return {}
    cells, spans, total_h = [], {}, 0
    for n in sorted(svgs):
        svg_ = svgs[n]
        body = svg_[svg_.index('<svg'):svg_.rindex('</svg>') + 6]
        wd, ht = _svg_box(body)
        k = min(1.0, (width - 12) / wd)
        hh = int(ht * k) + 4
        cells.append('<div style="position:absolute;left:0;top:%dpx;width:%dpx;height:%dpx">'
                     '<div style="position:absolute;left:6px;top:2px;transform:scale(%.4f);transform-origin:top left">%s</div></div>'
                     % (total_h, width, hh, k, body))
        spans[n] = (total_h, hh)
        total_h += hh
    out = {}
    for ci, (y0, y1) in enumerate(_chunks(total_h, chunk_px)):
        page = ['<!doctype html><meta charset="utf-8"><body style="margin:0;position:relative">'
                '<div style="position:relative;height:%dpx">' % (y1 - y0)]
        for c in cells:
            m = re.match(r'(<div style="position:absolute;left:0;top:)(\d+)(px.*)', c, re.S)
            top = int(m.group(2)) - y0
            if y0 <= int(m.group(2)) < y1:
                page.append(m.group(1) + str(top) + m.group(3))
        page.append('</div></body>')
        html = os.path.join(work_dir, 'wmf-page-%d.html' % ci)
        with open(html, 'w', encoding='utf-8') as f:
            f.write(''.join(page))
        png = os.path.join(work_dir, 'wmf-page-%d.png' % ci)
        try:
            subprocess.run([chrome, '--headless=new', '--disable-gpu', '--hide-scrollbars',
                            '--screenshot=' + os.path.abspath(png), '--window-size=%d,%d' % (width, y1 - y0),
                            'file://' + os.path.abspath(html)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        except (subprocess.TimeoutExpired, OSError):
            continue
        if not os.path.exists(png):
            continue
        with Image.open(png) as img:
            for n, (top, hh) in spans.items():
                if y0 <= top < y1:
                    piece = img.crop((0, top - y0, width, top - y0 + hh))
                    dst = os.path.join(work_dir, 'f%04d.png' % n)
                    piece.save(dst)
                    out[n] = dst
        os.remove(png)
    return out


def _chunks(total, cap):
    y = 0
    while y < total:
        yield (y, min(total, y + cap))
        y += cap
