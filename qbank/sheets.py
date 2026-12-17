"""sheets.py — 答题卡仓库（私有根 答题卡/<考次>/）。

    python3 qb sheet ingest --exam 周考02 --dir <文件夹> [--class 高一13班] [--template 智学网原卷截图] [--dry-run]
    python3 qb sheet check  --exam 周考02            核对清单与哈希，生成 遮挡核对.pdf（每人首页缩略图）
    python3 qb sheet crops  --exam 周考02            给识读用的拼图：选择题区放大 + 遮挡后的全卷，文件名只用匿名编号

文件名里的学号（8 位）或姓名对桌面花名册（名册映射.json）。原件原样复制到 原件/<班级>/（同名不同内容拒绝覆盖），
每人一份 学生/<学号>-<页>.png 只在本机用；遮挡/<编号>-<页>.jpg 遮住姓名栏、准考证号并裁掉页面外的列表条，
是 agent 与服务器唯一能看的版本。遮挡区按模板写在 配置.json → sheets.templates（坐标为占图宽的比例）。
对不上花名册、同一学生多张、花名册里缺卡都写进清单并报出，不静默跳过。
"""
import datetime, hashlib, json, os, shutil

from qbank import bank as Q
from qbank.envelope import CliError, OUT

IMAGE_EXT = ('.png', '.jpg', '.jpeg')
SCHEMA = 'sheet-manifest/v1'


def cfg():
    return Q.config().get('sheets', {})


def exam_root(exam):
    from qbank import exam_pool
    return os.path.join(Q.private_root(), cfg().get('root', '答题卡'), exam_pool.safe_exam(exam))


def template(name=None):
    name = name or cfg().get('default_template')
    tpl = cfg().get('templates', {}).get(name)
    if not tpl:
        raise CliError(2, '配置.json sheets.templates 里没有模板：%s' % name)
    return name, tpl


def manifest_path(exam):
    return os.path.join(exam_root(exam), '清单.json')


def load_manifest(exam):
    p = manifest_path(exam)
    if os.path.exists(p):
        return json.load(open(p, encoding='utf-8'))
    return {'schema': SCHEMA, 'exam': exam, 'sheets': [], 'unmatched': []}


def _save_manifest(exam, m):
    from qbank.exam_pool import _replace
    m['updated'] = datetime.datetime.now().isoformat(timespec='seconds')
    _replace(manifest_path(exam), (json.dumps(m, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))


def _sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def _match(stem, idx, klass):
    """文件名 → (学生条目, 匹配方式)。先找 8 位以上数字当学号，再找花名册姓名（整名或文件名里含姓名，唯一才算）。"""
    from qbank.students import SNO_RE
    for num in SNO_RE.findall(stem):
        if num in idx.by_sno:
            return idx.by_sno[num], '学号'
    hits = idx.by_name.get(stem.strip(), [])
    if not hits:
        found = [n for n in idx.by_name if len(n) >= 2 and n in stem]
        found = [n for n in found if not any(n != o and n in o for o in found)]
        hits = [s for n in found for s in idx.by_name[n]]
    if klass:
        hits = [s for s in hits if s.get('klass') == klass] or ([] if hits and all(s.get('klass') != klass for s in hits) else hits)
    return (hits[0], '姓名') if len(hits) == 1 else (None, '同名多人' if len(hits) > 1 else '花名册里找不到')


def _pil():
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        raise CliError(3, '当前 Python 没有 Pillow：答题卡命令请用 .venv/bin/python qb sheet …') from None
    return Image, ImageDraw


def mask_image(src, dst, tpl, quality=82):
    """按模板遮挡并裁切 → JPEG。遮挡块用实心灰，一眼能看出被遮住。"""
    Image, ImageDraw = _pil()
    im = Image.open(src).convert('RGB')
    w, h = im.size
    crop = tpl.get('crop_height')
    if crop:
        im = im.crop((0, 0, w, min(h, int(round(crop * w)))))
    draw = ImageDraw.Draw(im)
    for x0, y0, x1, y1 in tpl.get('mask', []):
        draw.rectangle((int(x0 * w), int(y0 * w), int(x1 * w), int(y1 * w)), fill=(128, 128, 128))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + '.tmp'
    im.save(tmp, 'JPEG', quality=quality, optimize=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, dst)
    return im.size


def _pdf_pages(src, out_prefix):
    import pymupdf as fitz  # avoid the fitz compatibility layer's stdout warning
    paths = []
    with fitz.open(src) as doc:
        for i, page in enumerate(doc, 1):
            p = '%s-p%d.png' % (out_prefix, i)
            page.get_pixmap(dpi=150).save(p)
            paths.append(p)
    return paths


def cmd_ingest(args):
    from qbank import students as S
    exam = args.exam
    tpl_name, tpl = template(args.template)
    src_dir = os.path.expanduser(args.dir)
    if not os.path.isdir(src_dir):
        raise CliError(2, '找不到答题卡文件夹：%s' % args.dir)
    S.ensure_map(write=not args.dry_run)
    idx = S.Index()
    files = sorted(f for f in os.listdir(src_dir) if os.path.splitext(f)[1].lower() in IMAGE_EXT + ('.pdf',) and not f.startswith('.'))
    if not files:
        raise CliError(2, '文件夹里没有 png/jpg/pdf 答题卡：%s' % args.dir)
    root = exam_root(exam)
    man = load_manifest(exam)
    man.update(exam=exam, template=tpl_name)
    known = {p['sha256']: s for s in man['sheets'] for p in s['pages']}
    known_unmatched = {u['sha256'] for u in man.get('unmatched', [])}
    by_pid = {s['pid']: s for s in man['sheets']}
    added, skipped, unmatched, conflicts, multi = 0, 0, [], [], []
    quality = cfg().get('jpeg_quality', 82)
    for f in files:
        src = os.path.join(src_dir, f)
        digest = _sha(src)
        stem = os.path.splitext(f)[0]
        ent, how = _match(stem, idx, args.klass)
        klass = (ent or {}).get('klass') or args.klass or '未分班'
        orig_rel = os.path.join('原件', klass, f)
        orig_abs = os.path.join(root, orig_rel)
        if os.path.exists(orig_abs) and _sha(orig_abs) != digest:
            conflicts.append(orig_rel); continue
        if digest in known or digest in known_unmatched:
            skipped += 1; continue
        if not args.dry_run and not os.path.exists(orig_abs):
            os.makedirs(os.path.dirname(orig_abs), exist_ok=True)
            shutil.copy2(src, orig_abs); os.chmod(orig_abs, 0o600)
        if ent is None:
            unmatched.append({'original': orig_rel, 'sha256': digest, 'reason': how, 'klass': klass}); continue
        sheet = by_pid.get(ent['pid'])
        if sheet is None:
            sheet = by_pid[ent['pid']] = {'pid': ent['pid'], 'sno': ent.get('sno'), 'klass': ent['klass'], 'match': how, 'status': '机器匹配', 'pages': []}
            man['sheets'].append(sheet)
        elif sheet['pages']:
            multi.append(ent['pid'])
        page_no = len(sheet['pages']) + 1
        sid = ent.get('sno') or ent['pid']
        pages = [src]
        if f.lower().endswith('.pdf') and not args.dry_run:
            pages = _pdf_pages(orig_abs, os.path.join(root, '学生', '.pdf-%s' % sid))
        for k, page_src in enumerate(pages):
            n = page_no + k
            student_rel = os.path.join('学生', '%s-%d%s' % (sid, n, '.png' if page_src.endswith('.png') else os.path.splitext(page_src)[1].lower()))
            masked_rel = os.path.join('遮挡', '%s-%d.jpg' % (ent['pid'], n))
            size = None
            if not args.dry_run:
                os.makedirs(os.path.join(root, '学生'), exist_ok=True)
                shutil.copy2(page_src, os.path.join(root, student_rel)); os.chmod(os.path.join(root, student_rel), 0o600)
                size = mask_image(page_src, os.path.join(root, masked_rel), tpl, quality)
            sheet['pages'].append({'page': n, 'original': orig_rel, 'sha256': digest, 'student': student_rel, 'masked': masked_rel, 'masked_size': size})
        added += 1
    old_unmatched = {u['sha256'] for u in man.get('unmatched', [])}
    man['unmatched'] = man.get('unmatched', []) + [u for u in unmatched if u['sha256'] not in old_unmatched]
    roster_pids = {s['pid'] for s in idx.students if s.get('in_roster', True) and (not args.klass or s.get('klass') == args.klass)}
    have = {s['pid'] for s in man['sheets']}
    missing = sorted(roster_pids - have)
    man.setdefault('missing', {})
    for s in idx.students:
        if s['pid'] in roster_pids:
            man['missing'].setdefault(s['klass'], [])
    for k in man['missing']:
        man['missing'][k] = sorted({p for p in missing if idx.by_pid[p]['klass'] == k})
    if conflicts:
        OUT.warn('%d 个原件与仓库里同名文件内容不同，未覆盖：%s' % (len(conflicts), '、'.join(os.path.basename(c) for c in conflicts[:5])))
    if unmatched:
        OUT.warn('%d 张答题卡对不上花名册，原件已保留、未进档案（%s）' % (len(unmatched), '；'.join(sorted({u['reason'] for u in unmatched}))))
    if multi:
        OUT.warn('%d 位学生有多张答题卡，按文件名顺序记为多页，请核对' % len(set(multi)))
    if missing:
        OUT.warn('%d 位花名册学生没有答题卡（缺考或漏存）' % len(missing))
    if not args.dry_run:
        _save_manifest(exam, man)
    OUT.out('%s答题卡 %s：新增 %d 份，已有跳过 %d，对不上花名册 %d，缺卡 %d，同名冲突 %d → %s' % (
        '（dry-run）' if args.dry_run else '', exam, added, skipped, len(unmatched), len(missing), len(conflicts), os.path.relpath(root, Q.private_root())))
    return {'exam': exam, 'template': tpl_name, 'added': added, 'skipped': skipped, 'unmatched': len(unmatched), 'missing': len(missing),
            'conflicts': len(conflicts), 'multi_page_students': len(set(multi)), 'total_sheets': len(man['sheets']), 'dry_run': bool(args.dry_run)}


def cmd_check(args):
    """清单与文件逐一核对（存在、哈希），并拼 遮挡核对.pdf：每页 12 张首页缩略图，只标编号。"""
    Image, ImageDraw = _pil()
    exam = args.exam
    root = exam_root(exam)
    man = load_manifest(exam)
    if not man['sheets']:
        raise CliError(2, '%s 还没有答题卡，先 qb sheet ingest' % exam)
    problems = []
    for s in man['sheets']:
        for p in s['pages']:
            for key in ('original', 'student', 'masked'):
                if not os.path.exists(os.path.join(root, p[key])):
                    problems.append('%s %s 缺 %s' % (s['pid'], p['page'], key))
            o = os.path.join(root, p['original'])
            if os.path.exists(o) and _sha(o) != p['sha256']:
                problems.append('%s 原件哈希不符' % s['pid'])
    thumbs = []
    for s in sorted(man['sheets'], key=lambda s: (s['klass'], s['pid'])):
        first = os.path.join(root, s['pages'][0]['masked'])
        if os.path.exists(first):
            im = Image.open(first).convert('RGB'); im.thumbnail((620, 520))
            canvas = Image.new('RGB', (640, 560), 'white'); canvas.paste(im, (10, 30))
            ImageDraw.Draw(canvas).text((10, 8), '%s  %s' % (s['pid'], s['klass'][-3:]), fill=(0, 0, 0))
            thumbs.append(canvas)
    pages = []
    for i in range(0, len(thumbs), 12):
        sheet = Image.new('RGB', (640 * 3, 560 * 4), 'white')
        for j, t in enumerate(thumbs[i:i + 12]):
            sheet.paste(t, ((j % 3) * 640, (j // 3) * 560))
        pages.append(sheet)
    out = os.path.join(root, '遮挡核对.pdf')
    if pages:
        pages[0].save(out + '.tmp', 'PDF', save_all=True, append_images=pages[1:], resolution=150)
        os.chmod(out + '.tmp', 0o600); os.replace(out + '.tmp', out)
    missing = sum(len(v) for v in man.get('missing', {}).values())
    OUT.out('答题卡 %s：%d 人 %d 页；对不上花名册 %d，缺卡 %d；问题 %d；遮挡核对页 %d 页 → %s' % (
        exam, len(man['sheets']), sum(len(s['pages']) for s in man['sheets']), len(man.get('unmatched', [])), missing,
        len(problems), len(pages), os.path.relpath(out, Q.private_root())))
    data = {'exam': exam, 'students': len(man['sheets']), 'pages': sum(len(s['pages']) for s in man['sheets']),
            'unmatched': len(man.get('unmatched', [])), 'missing': missing, 'problems': problems[:20], 'contact_sheet_pages': len(pages)}
    if problems:
        raise CliError(1, '答题卡清单与文件不一致：%d 处' % len(problems), data)
    return data


def cmd_crops(args):
    """识读拼图：上半是选择题区放大，下半是遮挡后的全卷缩小；文件名只用匿名编号，供 agent 逐人识读得分。"""
    Image, _ = _pil()
    exam = args.exam
    root = exam_root(exam)
    man = load_manifest(exam)
    _, tpl = template(man.get('template'))
    spec = tpl.get('read_crops')
    if not spec:
        raise CliError(2, '模板没有 read_crops，不能生成识读拼图')
    out_dir = os.path.join(Q.path('inbox'), exam, '识读', '图')
    os.makedirs(out_dir, exist_ok=True)
    n = 0
    for s in man['sheets']:
        im = Image.open(os.path.join(root, s['pages'][0]['masked'])).convert('RGB')
        w = im.width
        parts = []
        for c in spec:
            box = c.get('box')
            part = im if box == 'all' else im.crop(tuple(int(v * w) for v in box))
            scale = c.get('scale', 1)
            parts.append(part.resize((int(part.width * scale), int(part.height * scale)), Image.LANCZOS))
        width = max(p.width for p in parts)
        canvas = Image.new('RGB', (width, sum(p.height for p in parts) + 8 * (len(parts) - 1)), (255, 255, 255))
        y = 0
        for p in parts:
            canvas.paste(p, (0, y)); y += p.height + 8
        dst = os.path.join(out_dir, '%s.png' % s['pid'])
        canvas.save(dst); os.chmod(dst, 0o600); n += 1
    OUT.out('识读拼图 %d 张 → %s' % (n, os.path.relpath(out_dir, Q.private_root())))
    return {'exam': exam, 'crops': n, 'dir': os.path.relpath(out_dir, Q.private_root())}
