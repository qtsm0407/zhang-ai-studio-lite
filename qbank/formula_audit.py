"""formula_audit.py — MathType 公式对照页：Word 保存的预览图 ↔ qbank/mtef.py 转出的 LaTeX，排成 PDF 供教师抽查。

    python3 qb ingest audit-formulas --code a33 [--limit 40] [--seed 0] [--all] [--mtef 3] [--out 目录]
    python3 qb ingest audit-formulas --file 备课/外部题源/学科网/…/某资料.docx

默认随机抽 40 个转换成功的公式（种子固定，可复现），另附全部转换失败的（最多 20 个）；--all 列出全部。
只读原件；PDF 与中间文件写进 scratch/公式对照/（或 --out 指定的目录），不写题库。
WMF 预览图用 libwmf（wmf2svg）转成 SVG，按 Adobe Symbol 编码表把 Symbol 字体的字节映射回 Unicode（`qbank/wmf_svg.py`），
再用无头 Chrome 整页渲染裁切；缺 wmf2svg 或 Chrome 时在表里注明，不跳过该行。docx/.doc 转 PDF 用 WPS 命令行（wpscli）。
"""
import collections, os, random, re, shutil, subprocess, tempfile

from qbank import bank as Q
from qbank import mtef, wmf_svg
from qbank.docx_math import DocxReader, W, V, R
from qbank.envelope import CliError

O = '{urn:schemas-microsoft-com:office:office}'
RASTER = ('.png', '.jpg', '.jpeg', '.gif', '.bmp')
TEX_SPECIAL = {'\\': r'\textbackslash{}', '{': r'\{', '}': r'\}', '$': r'\$', '&': r'\&', '#': r'\#', '^': r'\^{}', '_': r'\_', '%': r'\%', '~': r'\~{}'}


def esc(text):
    return ''.join(TEX_SPECIAL.get(c, c) for c in text)


def _paragraphs(reader):
    for kind, el in reader.blocks():
        if kind == 'p':
            yield el
        else:
            for tc in el.iter(W + 'tc'):
                yield from tc.iter(W + 'p')


def objects(reader):
    """文档里的 MathType 对象（按出现顺序）：n、段落上下文、预览图 (文件名, 字节)、转出的 LaTeX 或失败原因。"""
    out, seen = [], set()
    for para in _paragraphs(reader):
        context = ''.join(t.text or '' for t in para.iter(W + 't')).strip()
        for obj in para.iter(W + 'object'):
            ole = obj.find('.//' + O + 'OLEObject')
            if id(obj) in seen or ole is None or not (ole.get('ProgID') or '').startswith('Equation.'):
                continue
            seen.add(id(obj))
            im = obj.find('.//' + V + 'imagedata')
            name, data = reader.media_bytes(im.get(R + 'id')) if im is not None else (None, None)
            shape = obj.find('.//' + V + 'shape')
            style = dict(re.findall(r'(width|height)\s*:\s*([\d.]+)pt', shape.get('style') or '')) if shape is not None else {}
            row = {'n': len(out) + 1, 'context': context[:24], 'progid': ole.get('ProgID'),
                   'preview': (name, data) if data else None, 'latex': None, 'error': None,
                   'size': (float(style['width']), float(style['height'])) if len(style) == 2 else None}   # Word 里显示的尺寸（pt）
            _, ole_data = reader.media_bytes(ole.get(R + 'id'))
            try:
                if not ole_data:
                    raise mtef.MTEFError('找不到公式对象数据')
                row['mtef'] = mtef.ole_version(ole_data)      # 公式格式版本：5 是 MathType 4.0+，3 是 Microsoft 公式 3.0
                row['latex'] = mtef.ole_to_latex(ole_data)
            except mtef.MTEFError as e:
                row['error'] = str(e)
            out.append(row)
    return out


def _convert_wmf(rows, work):
    """选中行里的 WMF/EMF 预览图先由 libwmf 转成 SVG（`qbank/wmf_svg.py` 把 Symbol 字体字节映射回 Unicode），
    无头 Chrome 整页渲染后按行裁成 PNG；返回 {n: png 路径}。libwmf / Chrome / Pillow 任一缺失时返回空，表里注明无法转换。"""
    todo = [r for r in rows if r['preview'] and os.path.splitext(r['preview'][0])[1].lower() in ('.wmf', '.emf')]
    if not todo:
        return {}
    src = os.path.join(work, 'wmf')
    os.makedirs(src, exist_ok=True)
    svgs = {}
    for r in todo:
        svg = wmf_svg.svg_of_wmf(r['preview'][1], src, 'f%04d' % r['n'])
        if svg:
            svgs[r['n']] = svg
    return wmf_svg.render_pngs(svgs, src)


def _preview_cell(row, work, converted):
    if not row['preview']:
        return r'\textcolor{gray}{（没有预览图）}'
    name, data = row['preview']
    ext = os.path.splitext(name)[1].lower()
    if ext in RASTER:
        path = os.path.join(work, 'p%04d%s' % (row['n'], ext))
        with open(path, 'wb') as f:
            f.write(data)
    elif row['n'] in converted:
        path = converted[row['n']]
    else:
        return r'\textcolor{gray}{（预览图为 %s，本机无法转换）}' % esc(ext[1:].upper())
    if row['size']:                                                   # 按 Word 里显示的尺寸排，太宽的等比缩到栏宽
        w, h = row['size']
        k = min(1.0, 200.0 / w) if w else 1.0
        return r'\includegraphics[width=%.1fpt,height=%.1fpt]{%s}' % (w * k, h * k, path.replace('\\', '/'))
    return r'\includegraphics[height=0.6cm,width=7.2cm,keepaspectratio]{%s}' % path.replace('\\', '/')


def _document(title, summary, rows, cells, bad):
    lines = [r'\documentclass[UTF8]{ctexart}', r'\xeCJKsetup{CJKmath=true}', r'\usepackage{amsmath,amssymb,graphicx,array,longtable,xcolor}',
             r'\usepackage[a4paper,margin=1.2cm]{geometry}', r'\pagestyle{plain}\setlength{\parindent}{0pt}', r'\begin{document}',
             r'{\large\bfseries MathType 公式对照：%s}\par\smallskip' % esc(title),
             r'{\small %s\par 左栏是 Word 保存的预览图，右栏是转出的 LaTeX 排版，请逐行核对；转换失败的公式在题库里带“未转换”警告，不进选题池。}\par\medskip' % esc(summary),
             r'\renewcommand{\arraystretch}{1.5}', r'\begin{longtable}{>{\raggedright\arraybackslash}m{2.6cm}|m{7.3cm}|m{7.3cm}}',
             r'\textbf{序号 / 段落} & \textbf{Word 预览图} & \textbf{转出的 LaTeX} \\ \hline\endhead']
    for row in rows:
        left = r'%d\newline{\scriptsize\textcolor{gray}{%s}}' % (row['n'], esc(row['context']) or '—')
        if row['error']:
            right = r'\textcolor{red}{未转换：%s}' % esc(row['error'])
        elif row['n'] in bad:
            right = r'\textcolor{red}{LaTeX 编译失败：}{\scriptsize\ttfamily %s}' % esc(row['latex'])
        else:
            right = r'$\displaystyle %s$' % row['latex']
        lines.append('%s & %s & %s \\\\ \\hline' % (left, cells[row['n']], right))
    lines += [r'\end{longtable}', r'\end{document}']
    return '\n'.join(lines) + '\n'


def _compile(tex, work, name):
    path = os.path.join(work, name + '.tex')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(tex)
    try:
        result = subprocess.run([Q.xelatex(), '-no-shell-escape', '-interaction=nonstopmode', '-halt-on-error', name + '.tex'], cwd=work,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
    except (subprocess.TimeoutExpired, OSError):
        return False
    pdf = os.path.join(work, name + '.pdf')
    return result.returncode == 0 and os.path.exists(pdf) and os.path.getsize(pdf) > 0


def _resolve(args):
    if bool(args.code) == bool(args.file):
        raise CliError(2, '--code 与 --file 二选一')
    if args.code:
        from qbank import extract_zxxk as Z
        _, manifest = Z.load_manifest()
        info = next((d for d in manifest['docs'] if d['code'] == args.code), None)
        if info is None:
            raise CliError(2, '清单里没有代号 %s' % args.code)
        return Z.doc_path(info), 'zx-' + args.code
    root = os.path.realpath(Q.originals_root())
    path = os.path.realpath(os.path.join(root, args.file))
    if not path.startswith(root + os.sep):
        raise CliError(2, '--file 必须是原件根下的相对路径：%s' % args.file)
    return path, os.path.splitext(os.path.basename(path))[0]


def cmd_audit(args):
    path, stem = _resolve(args)
    if not os.path.isfile(path):
        raise CliError(3, '找不到原件：%s' % path)
    return audit_path(path, stem, args.limit, args.seed, args.all, args.out, getattr(args, 'mtef', None))


def audit_path(path, stem, limit=40, seed=0, all_formulas=False, out_dir=None, mtef_version=None):
    """按原件路径出对照页（批量入库预演时原件还在临时目录里，也用这个）。"""
    rows = objects(DocxReader(path))
    if mtef_version:
        rows = [r for r in rows if r.get('mtef') == mtef_version]
    ok = [r for r in rows if r['latex']]
    failed = [r for r in rows if r['error']]
    if all_formulas:
        chosen = rows
    else:
        chosen = sorted(random.Random(seed).sample(ok, min(limit, len(ok))) + failed[:20], key=lambda r: r['n'])
    out_dir = os.path.abspath(out_dir or os.path.join(Q.ROOT, 'scratch', '公式对照'))
    if out_dir.startswith(os.path.abspath(Q.bank_dir())):
        raise CliError(2, '--out 不能指向题库目录')
    os.makedirs(out_dir, exist_ok=True)
    previews = collections.Counter(os.path.splitext(r['preview'][0])[1].lower().lstrip('.') if r['preview'] else 'none' for r in chosen)
    work = tempfile.mkdtemp(prefix='qb-formula-audit-')
    try:
        converted = _convert_wmf(chosen, work)
        cells = {r['n']: _preview_cell(r, work, converted) for r in chosen}
        summary = '共 %d 个公式对象%s，转换成功 %d、失败 %d；本页列出 %d 个（%s）。' % (
            len(rows), '（只看 MTEF v%d）' % mtef_version if mtef_version else '', len(ok), len(failed), len(chosen),
            '全部' if all_formulas else '随机抽 %d 个成功的（种子 %d），加上最多 20 个失败的' % (min(limit, len(ok)), seed))
        bad, bad_preview = set(), set()
        no_preview = r'\textcolor{gray}{（预览图无法排版）}'

        def isolate(row, tag):
            """排不出的一行：先只换掉预览图，再只换掉公式，都不行就两样都换，找出真正出错的那一栏。"""
            n, saved = row['n'], cells[row['n']]
            cells[n] = no_preview
            if _compile(_document(stem, summary, [row], cells, bad), work, 'probe-' + tag + 'p'):
                bad_preview.add(n)
                return
            cells[n] = saved
            bad.add(n)
            if not _compile(_document(stem, summary, [row], cells, bad), work, 'probe-' + tag + 'f'):
                cells[n] = no_preview
                bad_preview.add(n)

        def find_bad(subset, tag):
            if not subset or _compile(_document(stem, summary, subset, cells, bad), work, 'probe-' + tag):
                return
            if len(subset) == 1:
                isolate(subset[0], tag)
                return
            mid = len(subset) // 2
            find_bad(subset[:mid], tag + '0')
            find_bad(subset[mid:], tag + '1')

        if not _compile(_document(stem, summary, chosen, cells, bad), work, 'page'):
            find_bad(chosen, 'x')
            if not _compile(_document(stem, summary, chosen, cells, bad), work, 'page'):
                raise CliError(3, '对照页编译失败（不是个别公式的问题），中间文件在 %s' % work)
        pdf = os.path.join(out_dir, stem + '-公式对照.pdf')
        shutil.copy2(os.path.join(work, 'page.pdf'), pdf)
    except CliError:
        raise
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise
    shutil.rmtree(work, ignore_errors=True)
    reasons = collections.Counter(r['error'] for r in failed)
    try:
        rel = Q.originals_rel(path)
    except ValueError:
        rel = os.path.basename(path)
    return {'file': rel, 'objects': len(rows), 'converted': len(ok), 'failed': len(failed),
            'failure_reasons': dict(reasons.most_common()), 'listed': len(chosen), 'previews': dict(previews),
            'wmf_converted': len(converted), 'latex_compile_failed': sorted(bad), 'preview_failed': sorted(bad_preview),
            'pdf': os.path.relpath(pdf, Q.ROOT)}


def add_args(ap):
    ap.add_argument('--code', help='学科网清单里的代号，如 a33')
    ap.add_argument('--file', help='原件根下的 Word 相对路径')
    ap.add_argument('--limit', type=int, default=40, help='随机抽多少个转换成功的公式（默认 40）')
    ap.add_argument('--seed', type=int, default=0, help='抽样种子（默认 0，可复现）')
    ap.add_argument('--all', action='store_true', help='列出全部公式对象')
    ap.add_argument('--mtef', type=int, choices=[3, 5], help='只看这个 MTEF 版本的公式（3 是 Microsoft 公式 3.0，5 是 MathType 4.0+）')
    ap.add_argument('--out', help='PDF 输出目录（默认 scratch/公式对照/）')
