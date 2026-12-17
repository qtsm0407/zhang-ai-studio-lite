"""ingest_batch.py — 一条命令入库一批学科网资料（压缩包或目录），不再临时写脚本。

    python3 qb ingest batch <压缩包或目录>                    预演（默认）：临时目录里解压、体检、分类、配对、分配代号、抽取、编译，
                                                              出质量报告、抽检教师版 PDF 与公式对照页；原件根、清单、题库都不动
    python3 qb ingest batch <压缩包或目录> --apply            写入：原件复制进原件根的批次目录（同名不同内容时拒绝，不覆盖）、
                                                              登记 题库/来源清单/学科网.json、再按 ingest zxxk 正式入库
      [--batch 2026-09-26]   批次目录名（默认从压缩包名里的 8 位日期取，没有就用今天）
      [--no-compile]         预演不编译（快，但可用数不准）

解压：GBK 文件名（zip 没有 UTF-8 标记时）、内层 zip 展开到同名目录（内层 zip 本身也保留）、跳过 __MACOSX 与隐藏文件，
防路径穿越，限制总大小与文件数（配置 ingest.batch_max_bytes / batch_max_members）。
分类（按文件名与内容）：解析版 → 入库；原卷版 → 跳过，写明对应的解析版；教学设计/教案/导学案 → 跳过（决定 D3 另做）；
课件 → 跳过（D5）；知识梳理 → 跳过（D4 另做）；.doc / .pdf → 跳过（需另存为 .docx / 走 OCR 题包）；题号是 Word 自动编号的
→ 跳过（F1 另配版式）；内容相同的重复文件 → 跳过；推断不出章节的 → 跳过，登记后补 section 再抽。
代号：题源 a、教案 b、课件 c，接着清单里已有的最大号往下编；已登记（路径或 SHA-256 相同）的沿用原代号，不重复登记。
"""
import collections, datetime, hashlib, io, json, os, random, re, shutil, sys, tempfile, zipfile

from qbank import bank as Q
from qbank import extract_quanpin as X
from qbank import extract_zxxk as Z
from qbank.envelope import CliError, OUT

SKIP_NAMES = ('__MACOSX', '.DS_Store', 'Thumbs.db')
RE_SECTION = re.compile(r'(?<![\d.．])([1-5])\s*[.．]\s*([1-9])(?![\d])')
RE_CHAPTER = re.compile(r'第\s*([一二三四五])\s*章')
RE_TITLE_TAIL = re.compile(r'\s*[-—–]\s*20\d\d\s*[-—–]\s*20\d\d学年.*$|\s*（(?:全国通用|人教A版[^）]*)）')
RE_LESSON_PLAN = re.compile(r'教学设计|教案|导学案|学案|说课')
RE_KNOWLEDGE = re.compile(r'知识点?梳理|知识清单|思维导图|知识点总结')
CN = {'一': 1, '二': 2, '三': 3, '四': 4, '五': 5}
# 人教A版必修第一册的小节名：文件名与上层目录都没有小节号时，按名称认（取最长匹配，“指数”不会误配“指数函数”）
SECTION_NAMES = {'1.1': '集合的概念', '1.2': '集合间的基本关系', '1.3': '集合的基本运算', '1.4': '充分条件与必要条件', '1.5': '全称量词与存在量词',
                 '2.1': '等式性质与不等式性质', '2.2': '基本不等式', '2.3': '二次函数与一元二次方程不等式',
                 '3.1': '函数的概念及其表示', '3.2': '函数的基本性质', '3.3': '幂函数', '3.4': '函数的应用一',
                 '4.1': '指数', '4.2': '指数函数', '4.3': '对数', '4.4': '对数函数', '4.5': '函数的应用二',
                 '5.1': '任意角和弧度制', '5.2': '三角函数的概念', '5.3': '诱导公式', '5.4': '三角函数的图象与性质', '5.5': '三角恒等变换',
                 '5.6': '函数y=Asin', '5.7': '三角函数的应用'}


# ---------------- 解压 ----------------
def _zip_name(info):
    name = info.filename
    if not info.flag_bits & 0x800:                    # 没有 UTF-8 标记：国内压缩软件多是 GBK
        try:
            name = name.encode('cp437').decode('gbk')
        except UnicodeError:
            pass
    return name


def _skipped(rel):
    parts = rel.replace('\\', '/').split('/')
    return any(p in SKIP_NAMES or (p.startswith('.') and p not in ('.', '..')) or p.startswith('~$') for p in parts)   # “..” 交给越界检查报错


def unpack(src, dest, limits, depth=0, budget=None):
    """把压缩包解到 dest（内层 zip 另展开到同名目录），返回相对 dest 的文件列表。"""
    budget = budget if budget is not None else {'bytes': 0, 'members': 0}
    out = []
    try:
        z = zipfile.ZipFile(src)
    except zipfile.BadZipFile:
        raise CliError(2, '不是有效的 zip 压缩包：%s' % (src if isinstance(src, str) else '内层压缩包'))
    root = os.path.realpath(dest)
    for info in z.infolist():
        name = _zip_name(info)
        if info.is_dir() or _skipped(name):
            continue
        budget['members'] += 1
        budget['bytes'] += info.file_size
        if budget['members'] > limits['members'] or budget['bytes'] > limits['bytes']:
            raise CliError(2, '压缩包超过上限（%d 个文件或 %d MB，配置 ingest.batch_max_members / batch_max_bytes）'
                           % (limits['members'], limits['bytes'] // (1024 * 1024)))
        target = os.path.realpath(os.path.join(dest, name))
        if not target.startswith(root + os.sep):
            raise CliError(2, '压缩包里有越出目录的路径：%s' % name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        data = z.read(info)
        with open(target, 'wb') as f:
            f.write(data)
        out.append(os.path.relpath(target, root))
        if name.lower().endswith('.zip') and depth < 2:
            inner = os.path.splitext(target)[0]
            out += [os.path.join(os.path.relpath(inner, root), r) for r in unpack(io.BytesIO(data), inner, limits, depth + 1, budget)]
    return out


def collect(src, dest, limits):
    """压缩包 → 解到 dest；目录 → 原样复制到 dest（同样展开其中的 zip）。返回相对 dest 的文件列表。"""
    if os.path.isdir(src):
        files = []
        for base, dirs, names in os.walk(src):
            dirs[:] = [d for d in dirs if not _skipped(d)]
            for n in names:
                rel = os.path.relpath(os.path.join(base, n), src)
                if _skipped(rel):
                    continue
                target = os.path.join(dest, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(os.path.join(base, n), target)
                files.append(rel)
                if n.lower().endswith('.zip'):
                    inner = os.path.splitext(target)[0]
                    files += [os.path.join(os.path.splitext(rel)[0], r) for r in unpack(target, inner, limits, 1)]
        return files
    if not zipfile.is_zipfile(src):
        raise CliError(2, '只收 zip 压缩包或目录：%s' % src)
    return unpack(src, dest, limits)


# ---------------- 体检与分类 ----------------
def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def inspect(path):
    """只读体检：公式类型、OLE、自动编号段数、答案/解析/例题/编号题标记。"""
    info = {'ext': os.path.splitext(path)[1].lower(), 'size': os.path.getsize(path)}
    if info['ext'] not in ('.docx', '.pptx'):
        return info
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        info['error'] = '文件损坏或不是 Office 文档'
        return info
    names = z.namelist()
    if info['ext'] == '.pptx':
        info['slides'] = len([n for n in names if re.match(r'ppt/slides/slide\d+\.xml$', n)])
        return info
    xml = z.read('word/document.xml').decode('utf-8', 'replace') if 'word/document.xml' in names else ''
    info['omml'] = len(re.findall(r'<m:oMath[ >]', xml))
    info['ole'] = dict(collections.Counter(re.findall(r'ProgID="([^"]+)"', xml)))
    info['numbered_paras'] = xml.count('<w:numPr>')
    text = re.sub(r'<[^>]+>', '', re.sub(r'</w:p>', '\n', xml))
    for key, pat in (('answers', r'【答案】|答案[:：]'), ('solutions', r'【(?:解析|详解|分析|解答|规范解答)】|解析[:：]|规范解答'),
                     ('examples', r'【(?:典)?例(?:题)?\s*\d|例\s*\d|【变式|变式\s*\d|【训练|【巩固练习|【易错|\[作业'), ('numbered', r'(?m)^\s*\d{1,3}[.．、]'), ('answer_section', r'参考答案|答案(?:以及|与)?解析\s*$')):
        info[key] = len(re.findall(pat, text))
    info['chars'] = len(text)
    return info


def infer_section(rel):
    """小节：先看文件名，再逐级看上层目录（内层压缩包展开的目录名常带“2.2”）；都没有小节号时按教材小节名认；最后才只认章。"""
    parts = rel.replace('\\', '/').split('/')
    for part in reversed(parts):
        m = RE_SECTION.search(part)
        if m:
            return int(m.group(1)), '%s.%s' % (m.group(1), m.group(2))
    flat = re.sub(r'[\s、，,（）()·]', '', rel)
    named = [sec for sec, name in SECTION_NAMES.items() if name in flat]
    if named:
        sec = max(named, key=lambda k: len(SECTION_NAMES[k]))
        return int(sec.split('.')[0]), sec
    for part in reversed(parts):
        m = RE_CHAPTER.search(part)
        if m:
            return CN[m.group(1)], None
    return None, None


def title_of(name):
    base = os.path.splitext(os.path.basename(name))[0]
    return RE_TITLE_TAIL.sub('', base).strip() or base


def classify(rel, info):
    """(类型, 是否入库, 跳过原因)。"""
    name = os.path.basename(rel)
    ext = info['ext']
    if ext == '.zip':
        return 'container', False, None
    if info.get('error'):
        return 'broken', False, info['error']
    if ext == '.pptx':
        return 'slides', False, '课件：不整体入库（决定 D5），以后用带题页清单勾选后再走 LaTeX 入库'
    if ext == '.doc':
        return 'doc-binary', False, 'Word 97-2003 的 .doc：先另存为 .docx 再登记'
    if ext == '.pdf':
        return 'pdf', False, 'PDF：走 OCR 题包（qb ingest zip）'
    if ext != '.docx':
        return 'other', False, '不是 Word 文档'
    if RE_LESSON_PLAN.search(name):
        return 'lesson-plan', False, '教学设计/教案/导学案：按决定 D3 另做（只收教师版例题与讲评要点）'
    if '原卷版' in name:
        return 'original', False, '原卷版：只收对应的解析版'
    marks = info.get('answers', 0) + info.get('solutions', 0)
    if RE_KNOWLEDGE.search(name):
        return 'knowledge', False, '知识梳理：按决定 D4 另做（范例与规范解答标为范例），做好之前不入库'
    if info.get('numbered_paras', 0) >= 20 and info['numbered_paras'] > info.get('numbered', 0) + info.get('examples', 0):
        return 'numbering-layout', False, '题号是 Word 自动编号（如周口课时作业）：按 F1 另配版式后再抽'
    if marks < 3 and not info.get('answer_section'):
        return 'no-answer', False, '没有答案或解析标记，不能作为题库题源'
    return 'analysis', True, None


def _partner(name):
    return re.sub(r'（?(?:原卷版|解析版)）?', '', os.path.splitext(os.path.basename(name))[0]).strip()


def plan(files, work, manifest, batch):
    """逐个文件体检、分类、配对、推断章节、分配代号；返回登记条目（按文件顺序）与重复文件对照。"""
    existing = manifest['docs']
    by_file = {d['file']: d for d in existing}
    by_sha = {d['sha256']: d for d in existing if d.get('sha256')}
    by_name = {}
    for d in existing:                                # 旧条目没有记哈希：按文件名认（同一份资料换了批次目录）
        by_name.setdefault(os.path.basename(d['file']), d)
    next_no = collections.Counter()
    for d in existing:
        m = re.fullmatch(r'([a-z])(\d+)', d['code'])
        if m:
            next_no[m.group(1)] = max(next_no[m.group(1)], int(m.group(2)))
    seen_sha, rows = {}, []
    for rel in files:
        path = os.path.join(work, rel)
        info = inspect(path)
        kind, ingest, reason = classify(rel, info)
        if kind == 'container':
            continue
        digest = sha256(path)
        manifest_file = '%s/%s' % (batch, rel.replace(os.sep, '/'))
        row = {'rel': rel, 'path': path, 'sha256': digest, 'inspect': info, 'kind': kind}
        old = by_file.get(manifest_file) or by_sha.get(digest) or (by_name.get(os.path.basename(rel)) if kind != 'container' else None)
        if old:
            row.update(entry=old, registered=True)
            rows.append(row)
            continue
        if digest in seen_sha:
            kind, ingest, reason = 'duplicate', False, '与 %s 内容相同' % seen_sha[digest]
        seen_sha.setdefault(digest, rel)
        chapter, section = infer_section(rel) if kind != 'duplicate' else (None, None)
        if ingest and section is None:
            ingest, reason = False, '从文件名推断不出小节：登记后补上 section 再抽'
            kind = 'needs-section'
        row['kind'] = kind
        prefix = 'b' if kind == 'lesson-plan' else 'c' if kind == 'slides' else 'a'
        next_no[prefix] += 1
        entry = {'code': '%s%02d' % (prefix, next_no[prefix]), 'file': manifest_file, 'title': title_of(rel), 'chapter': chapter, 'section': section,
                 'status': kind, 'skip': not ingest, 'sha256': digest, 'batch': batch}
        if section:
            entry['scope_sections'] = [section]
        if reason:
            entry['reason'] = reason
        row.update(entry=entry, registered=False)
        rows.append(row)
    # 原卷版写明对应的解析版代号
    analysis = {_partner(r['rel']): r['entry']['code'] for r in rows if r['kind'] == 'analysis'}
    for r in rows:
        if r['kind'] == 'original' and not r['registered']:
            code = analysis.get(_partner(r['rel']))
            r['entry']['reason'] = '原卷版：只收对应的解析版（%s）' % code if code else '原卷版，没有找到对应的解析版（无答案，不入库）'
    return rows


# ---------------- 预演抽取与报告 ----------------
def preview(rows, out_dir, compile_items=True):
    """对要入库的新文档在临时目录抽取（与 ingest zxxk 同一套规则）、编译，返回 {代号: 统计}。"""
    todo = [r for r in rows if not r['registered'] and not r['entry']['skip']]
    manifest_docs = Z.load_manifest()[1]['docs']
    X.scan_decorative([Z.doc_path(d) for d in manifest_docs if not d.get('skip') and os.path.exists(Z.doc_path(d))] + [r['path'] for r in todo])
    stats, paths = {}, []
    for r in todo:
        info = dict(r['entry'], _path=r['path'])
        try:
            p, data, st = Z.build_doc(info['code'], info, out_dir)
        except Exception as e:                        # 一份失败不影响其他份，报告里写明
            stats[info['code']] = {'error': '%s: %s' % (type(e).__name__, e)}
            continue
        paths.append(p)
        stats[info['code']] = {'mtef_converted': st['mtef_converted'], 'mtef_failed': st['mtef_failed'], 'media': st['media_written']}
    if compile_items and paths:
        X.compile_check(paths)
    for p in paths:
        with open(p, encoding='utf-8') as f:
            data = json.load(f)
        code = data['id'][3:]
        stats[code].update(Z._summary(data))
        warn = collections.Counter(w for it in data['items'] for w in it['checks']['warnings'])
        stats[code]['warning_samples'] = [w for w, _ in warn.most_common(3)]
    return stats, paths


def sample_pdf(paths, out_pdf, n=20, seed=0):
    """从预演结果里随机抽 n 道可用题排成教师版（题干、选项、小问、答案、解析），供教师抽检。"""
    pool = []
    for p in paths:
        with open(p, encoding='utf-8') as f:
            data = json.load(f)
        pool += [(os.path.dirname(p), it) for it in data['items'] if it['checks'].get('latex_compiles') is not False
                 and not it['checks']['warnings'] and not it.get('duplicate_of')]
    if not pool:
        return None
    chosen = random.Random(seed).sample(pool, min(n, len(pool)))
    lines = [r'\documentclass[UTF8]{ctexart}', r'\xeCJKsetup{CJKmath=true}', r'\usepackage{amsmath,amssymb,graphicx}',
             r'\usepackage[a4paper,margin=1.8cm]{geometry}', r'\setlength{\parindent}{0pt}', r'\begin{document}',
             r'{\large\bfseries 批量入库抽检（教师版，随机 %d 道可用题）}\par\medskip' % len(chosen)]
    for base, it in chosen:
        lines.append(r'\graphicspath{{%s/}}' % base.replace('\\', '/'))
        lines.append(r'\noindent\textbf{%s}\quad {\small %s}\par' % (it['id'], X.esc_text(it.get('label') or '') if hasattr(X, 'esc_text') else ''))
        lines.append(it['stem']['latex'] + r'\par')
        for o in it['options']:
            lines.append(r'%s. %s\par' % (o['label'], o['latex']))
        for sp in it['subparts']:
            lines.append(r'%s %s\par' % (sp['label'], sp['latex']))
        lines.append(Q._figs_tex(it['figures']))
        if it.get('answer'):
            lines.append(r'【答案】%s\par' % it['answer']['latex'])
        if it.get('solution'):
            lines.append(r'【解析】%s\par' % it['solution']['latex'])
        lines.append(r'\medskip\hrule\medskip')
    lines.append(r'\end{document}')
    work = tempfile.mkdtemp(prefix='qb-batch-sample-')
    try:
        with open(os.path.join(work, 's.tex'), 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
        import subprocess
        subprocess.run([Q.xelatex(), '-no-shell-escape', '-interaction=nonstopmode', 's.tex'], cwd=work,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
        pdf = os.path.join(work, 's.pdf')
        if os.path.exists(pdf) and os.path.getsize(pdf):
            shutil.copy2(pdf, out_pdf)
            return out_pdf
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def audit_pages(rows, out_dir, limit=10):
    """含 MathType 公式的新文档各出一页公式对照（每份随机 limit 个），返回 {代号: PDF 路径}。"""
    from qbank import formula_audit as F
    out = {}
    for r in rows:
        if r['registered'] or r['entry']['skip'] or not any(k.startswith('Equation.') for k in (r['inspect'].get('ole') or {})):
            continue
        try:
            res = F.audit_path(r['path'], 'zx-' + r['entry']['code'], limit=limit, seed=0, all_formulas=False, out_dir=out_dir)
            out[r['entry']['code']] = res['pdf']
        except CliError as e:
            out[r['entry']['code']] = '失败：%s' % e.message
    return out


def report_md(batch, src, rows, stats, extras):
    lines = ['# 批量入库预演：%s' % batch, '', '来源：`%s`（%d 个文件，不含内层压缩包本身）' % (os.path.basename(src), len(rows)), '',
             '| 代号 | 类型 | 小节 | 题数 | 带答案 | 编译 | 可用 | 公式转换/失败 | 标题或原因 |', '|---|---|---|---|---|---|---|---|---|']
    for r in rows:
        e = r['entry']
        st = stats.get(e['code'], {})
        if r['registered']:
            desc = '已登记（%s），不重复登记' % ('入库' if not e.get('skip') else '跳过：' + (e.get('reason') or e.get('status', '')))
        else:
            desc = e['title'] if not e['skip'] else e.get('reason', '')
        cells = [e['code'], r['kind'] if not r['registered'] else e.get('status', ''), e.get('section') or '—']
        if 'items' in st:
            cells += [str(st['items']), str(st['answered']), str(st['compiled']), str(st['usable']), '%d/%d' % (st['mtef_converted'], st['mtef_failed'])]
        elif 'error' in st:
            cells += ['—'] * 4 + ['抽取失败：' + st['error'][:40]]
        else:
            cells += ['—'] * 5
        lines.append('| %s | %s |' % (' | '.join(cells), desc.replace('|', '／')))
    total = collections.Counter()
    for st in stats.values():
        for k in ('items', 'answered', 'compiled', 'usable'):
            total[k] += st.get(k, 0)
    lines += ['', '合计：入库 %d 份，%d 题，带答案 %d，编译通过 %d，可用 %d。' % (
        sum(1 for s in stats.values() if 'items' in s), total['items'], total['answered'], total['compiled'], total['usable'])]
    for label, value in extras:
        lines.append('- %s：%s' % (label, value))
    lines += ['', '核对无误后加 `--apply` 写入；原件复制进原件根的批次目录，清单登记全部文件（跳过的写明原因），入库的走 ingest zxxk 正式写入。']
    return '\n'.join(lines) + '\n'


# ---------------- 命令 ----------------
def _batch_name(src, given):
    if given:
        if not re.fullmatch(r'[0-9A-Za-z一-鿿][0-9A-Za-z一-鿿_.\-]{0,39}', given):
            raise CliError(2, '--batch 只能含字母、数字、汉字和 _ . -，最长 40 个字符')
        return given
    m = re.search(r'(20\d\d)(\d\d)(\d\d)', os.path.basename(src))
    if m:
        return '%s-%s-%s' % m.groups()
    return datetime.date.today().isoformat()


def _limits():
    cfg = Q.config().get('ingest', {})
    return {'bytes': int(cfg.get('batch_max_bytes', 512 * 1024 * 1024)), 'members': int(cfg.get('batch_max_members', 5000))}


def run(args):
    src = os.path.abspath(os.path.expanduser(args.source))
    if not os.path.exists(src):
        raise CliError(2, '找不到：%s' % src)
    batch = _batch_name(src, args.batch)
    manifest_path, manifest = Z.load_manifest()
    os.makedirs(X.SCRATCH, exist_ok=True)
    work = tempfile.mkdtemp(prefix='qb-batch-', dir=X.SCRATCH)
    report_dir = os.path.join(Q.ROOT, 'scratch', '入库批次', batch)
    os.makedirs(report_dir, exist_ok=True)
    try:
        files = collect(src, os.path.join(work, 'files'), _limits())
        rows = plan(sorted(files), os.path.join(work, 'files'), manifest, batch)
        new = [r for r in rows if not r['registered']]
        kinds = collections.Counter(r['kind'] for r in new)
        if not args.apply:
            stats, paths = preview(rows, os.path.join(work, 'out'), compile_items=not args.no_compile)
            extras = []
            sample = sample_pdf(paths, os.path.join(report_dir, '抽检教师版.pdf')) if paths and not args.no_compile else None
            if sample:
                extras.append(('抽检教师版', os.path.relpath(sample, Q.ROOT)))
            audits = audit_pages(rows, report_dir)
            if audits:
                extras.append(('公式对照页', '、'.join('%s：%s' % (c, os.path.relpath(p, Q.ROOT) if not p.startswith('失败') else p) for c, p in audits.items())))
            report = os.path.join(report_dir, '预演报告.md')
            with open(report, 'w', encoding='utf-8') as f:
                f.write(report_md(batch, src, rows, stats, extras))
            OUT.out('预演：%d 个文件（新 %d，已登记 %d），入库 %d 份；报告 %s' % (
                len(rows), len(new), len(rows) - len(new), sum(1 for s in stats.values() if 'items' in s), os.path.relpath(report, Q.ROOT)))
            return {'batch': batch, 'dry_run': True, 'files': len(rows), 'new': len(new), 'registered': len(rows) - len(new),
                    'kinds': dict(kinds), 'docs': [_row_summary(r, stats) for r in rows], 'compiled': not args.no_compile,
                    'report': os.path.relpath(report, Q.ROOT), 'sample_pdf': os.path.relpath(sample, Q.ROOT) if sample else None,
                    'audit_pdfs': {c: (os.path.relpath(p, Q.ROOT) if not p.startswith('失败') else p) for c, p in audits.items()}}
        return _apply(args, src, batch, work, rows, manifest_path, manifest)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _row_summary(r, stats):
    e = r['entry']
    out = {'code': e['code'], 'file': e['file'], 'kind': r['kind'], 'registered': r['registered'], 'skip': e.get('skip'),
           'section': e.get('section'), 'title': e.get('title'), 'reason': e.get('reason')}
    if e['code'] in stats:
        out['preview'] = stats[e['code']]
    return out


def _apply(args, src, batch, work, rows, manifest_path, manifest):
    new = [r for r in rows if not r['registered']]
    if not new:
        OUT.out('这批文件都已登记，没有要写入的')
        return {'batch': batch, 'dry_run': False, 'files': len(rows), 'new': 0, 'registered': len(rows), 'ingested': [], 'result': None}
    base = os.path.join(Q.originals_path('zxxk_dir'), batch)
    conflicts = []
    for r in new:
        target = os.path.join(base, r['rel'])
        if os.path.exists(target) and sha256(target) != r['sha256']:
            conflicts.append(os.path.relpath(target, Q.originals_root()))
    if conflicts:
        raise CliError(1, '原件根里已有同名但内容不同的文件，未写入（原件不覆盖）：%s' % '；'.join(conflicts[:5]))
    # 原件（含内层压缩包本身）复制进原件根的批次目录
    src_root = os.path.join(work, 'files')
    copied = 0
    for dirpath, _, names in os.walk(src_root):
        for n in names:
            rel = os.path.relpath(os.path.join(dirpath, n), src_root)
            target = os.path.join(base, rel)
            if os.path.exists(target):
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(os.path.join(dirpath, n), target)
            copied += 1
    manifest = dict(manifest, docs=manifest['docs'] + [r['entry'] for r in new])
    from qbank.source import atomic_json
    atomic_json(manifest_path, manifest)
    codes = [r['entry']['code'] for r in new if not r['entry']['skip']]
    result = None
    if codes:
        result = Z.run(argparse_namespace(codes))
    OUT.out('写入：复制原件 %d 个，登记 %d 条（入库 %d 份）' % (copied, len(new), len(codes)))
    kinds = collections.Counter(r['kind'] for r in new)
    return {'batch': batch, 'dry_run': False, 'files': len(rows), 'new': len(new), 'registered': len(rows) - len(new), 'copied': copied,
            'kinds': dict(kinds), 'ingested': codes, 'result': result,
            'commit_message': '学科网 %s 批次入库：登记 %d 份（入库 %d 份，%s）' % (
                batch, len(new), len(codes), '、'.join('%s %d' % (k, v) for k, v in kinds.items()))}


def argparse_namespace(codes):
    from types import SimpleNamespace
    return SimpleNamespace(codes=codes, no_compile=False, print=False, dry_run=False, out=None, allow_id_change=False, no_dedupe=False)


def add_args(ap):
    ap.add_argument('source', help='学科网资料压缩包（.zip）或已解压的目录')
    ap.add_argument('--apply', action='store_true', help='写入：复制原件、登记清单、正式入库（默认只预演）')
    ap.add_argument('--batch', help='批次目录名（默认取压缩包名里的日期，没有就用今天）')
    ap.add_argument('--no-compile', action='store_true', help='预演不编译（快，但可用数不准）')
