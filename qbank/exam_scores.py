"""exam_scores.py — 小题分表 → 私有得分表与 成绩与错因.csv，并生成匿名班级统计。

    python3 qb student scores --exam 周考03 --file 收件箱/周考03/小题分.xlsx [--dry-run]

小题分表可以是长表（学号,题号,得分[,错因,依据,作答]），也可以是阅卷系统导出的宽表（学号或姓名、班级、总分，
其余每列一道题，列名如 5、第5题、15(1)、15-1）。学号与姓名对桌面官方花名册；全空的行按缺考跳过。
写入：私有 考卷/<考次>/得分表.csv（每人每题一行）与 成绩与错因.csv（只录失分题；已有的错因、依据、目标分保留；
新的失分题没有错因时，0 分且作答为“空白”记 F，其余记 ?＝待确认）；公开 考试/<考次>/班级统计.json（只有人数、
比率与分布，没有任何个人行），并把得分率、实测难度、区分度写进 试卷.json 的评分卡。之后运行 qb student ingest。
"""
import collections, csv, io, json, math, os, re, statistics, zipfile
import xml.etree.ElementTree as ET

from qbank import bank as Q
from qbank.envelope import CliError, OUT

ID_COLUMNS = ('学号', '考号')
META_COLUMNS = re.compile(r'^(序号|姓名|班级|班别|总分|总成绩|成绩|得分合计|合计|排名|班排|级排|校排|班级排名|年级排名|客观题|主观题|选择题|填空题|解答题|客观分|主观分|考场|座号|备注)$')
LOSS_COLUMNS = ['学号', '姓名', '班级', '总分', '目标分', '题号', '得分', '满分', '错因', '依据']
BLANK = ('空白', '未作答', '未答', '空', '未做')
SUMMARY_NAMES = ('平均分', '得分率', '合计', '总计', '汇总')


def _cell(value):
    return ('' if value is None else str(value)).strip()


def _number(value, where):
    text = _cell(value)
    if text == '':
        return None
    try:
        v = float(text)
    except ValueError:
        raise CliError(2, '%s 不是数字：%s' % (where, text)) from None
    if not math.isfinite(v):
        raise CliError(2, '%s 必须是有限数字：%s' % (where, text))
    if v < 0:
        raise CliError(2, '%s 不能为负：%s' % (where, text))
    return int(v) if v.is_integer() else v


def read_table(path):
    """.csv（UTF-8 或 GB18030）或 .xlsx（第一张含表头的工作表）→ 行列表。"""
    if not os.path.isfile(path):
        raise CliError(2, '找不到小题分表：%s' % path)
    ext = os.path.splitext(path)[1].lower()
    if ext == '.csv':
        raw = open(path, 'rb').read()
        for enc in ('utf-8-sig', 'gb18030'):
            try:
                return [list(r) for r in csv.reader(io.StringIO(raw.decode(enc)))]
            except UnicodeDecodeError:
                continue
        raise CliError(2, '无法识别 CSV 编码（请另存为 UTF-8）：%s' % path)
    if ext == '.xlsx':
        from qbank.roster import NS, RNS, _sheet_rows
        with zipfile.ZipFile(path) as z:
            shared = []
            if 'xl/sharedStrings.xml' in z.namelist():
                shared = [''.join(t.text or '' for t in si.iter('{%s}t' % NS['m'])) for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('m:si', NS)]
            wb = ET.fromstring(z.read('xl/workbook.xml'))
            rels = {r.get('Id'): r.get('Target') for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
            for s in wb.iter('{%s}sheet' % NS['m']):
                target = rels[s.get(RNS + 'id')]
                target = target if target.startswith('xl/') else 'xl/' + target.lstrip('/')
                rows = _sheet_rows(z, target, shared)
                if any(any(_cell(c) in ID_COLUMNS + ('姓名',) for c in r) for r in rows[:10]):
                    return rows
        raise CliError(2, '工作簿里没有含 学号/姓名 表头的工作表：%s' % path)
    raise CliError(2, '小题分表只支持 .csv 或 .xlsx：%s' % path)


def _score_items(exam):
    from qbank import exam_pool
    return [it for it in exam['items'] if not exam_pool.is_container(it)]


def item_keys(exam):
    """列名/题号 → 考卷题号：q05 ← 5、第5题、q5；q15-1 ← 15(1)、15（1）、15-1、15.1。"""
    keys = {}
    for it in _score_items(exam):
        m = re.fullmatch(r'q(\d+)(?:-(\d+))?', it['id'])
        if not m:
            keys[it['id'].lower()] = it['id']; continue
        n, sub = int(m.group(1)), m.group(2)
        forms = ['%d' % n] if not sub else ['%d(%s)' % (n, sub), '%d-%s' % (n, sub), '%d.%s' % (n, sub)]
        for f in forms + ['q' + f for f in forms] + [it['id'].lower()]:
            keys[f] = it['id']
    return keys


def normalize_header(h):
    h = _cell(h).lower().replace('（', '(').replace('）', ')').replace(' ', '')
    h = re.sub(r'^第', '', h)
    h = re.sub(r'(小题|题)$', '', h)
    return re.sub(r'^(\d+)(?:小题|题)?\((\d+)\)$', r'\1(\2)', h)


def parse(rows, exam):
    """→ 学生列表 [{sno,name,klass,total,scores{题号:分},extra{题号:{错因,依据,作答}}}] 与跳过的缺考行数。"""
    head_at = next((i for i, r in enumerate(rows[:10]) if any(_cell(c) in ID_COLUMNS + ('姓名',) for c in r)), None)
    if head_at is None:
        raise CliError(2, '小题分表前 10 行找不到 学号 或 姓名 表头')
    header = [_cell(c) for c in rows[head_at]]
    dup = [h for h, n in collections.Counter(header).items() if h and n > 1]
    if dup:
        raise CliError(2, '小题分表存在重复表头：%s' % '、'.join(dup))
    col = {h: i for i, h in enumerate(header) if h}
    if '姓名' in col:
        for n, r in enumerate(rows[head_at + 1:], head_at + 2):
            if col['姓名'] < len(r) and _cell(r[col['姓名']]) in SUMMARY_NAMES:
                raise CliError(2, '第 %d 行是统计汇总行，不能作为学生成绩导入' % n)
    keys = item_keys(exam)
    students = collections.OrderedDict()

    def student(r, where):
        sid = next((_cell(r[col[k]]) for k in ID_COLUMNS if k in col and col[k] < len(r) and _cell(r[col[k]])), '')
        name = _cell(r[col['姓名']]) if '姓名' in col and col['姓名'] < len(r) else ''
        klass = next((_cell(r[col[k]]) for k in ('班级', '班别') if k in col and col[k] < len(r) and _cell(r[col[k]])), '')
        if not sid and not name:
            raise CliError(2, '%s 没有学号也没有姓名' % where)
        st = students.setdefault(sid or ('name:' + name), dict(sno=sid or None, name=name, klass=klass, total=None, scores={}, extra={}))
        for key, value, label in (('name', name, '姓名'), ('klass', klass, '班级')):
            if value:
                if st[key] and st[key] != value:
                    raise CliError(2, '%s 同一学生的%s与前行不一致' % (where, label))
                st[key] = value
        return st

    def total_of(r, where):
        for k in ('总分', '总成绩', '得分合计', '合计', '成绩'):
            if k in col and col[k] < len(r):
                return _number(r[col[k]], where + ' 总分')
        return None

    skipped = 0
    if '题号' in col and '得分' in col:
        for n, r in enumerate(rows[head_at + 1:], head_at + 2):
            if not any(_cell(c) for c in r):
                continue
            where = '第 %d 行' % n
            iid = keys.get(normalize_header(r[col['题号']]))
            if not iid:
                raise CliError(2, '%s 题号 %s 未在考卷登记' % (where, _cell(r[col['题号']])))
            st = student(r, where)
            if iid in st['scores']:
                raise CliError(2, '%s 同一学生重复录入 %s' % (where, iid))
            st['scores'][iid] = _number(r[col['得分']], where + ' 得分')
            total = total_of(r, where)
            if total is not None:
                if st['total'] is not None and st['total'] != total:
                    raise CliError(2, '%s 同一学生的总分与前行不一致' % where)
                st['total'] = total
            st['extra'][iid] = {k: _cell(r[col[k]]) for k in ('错因', '依据', '作答') if k in col and col[k] < len(r)}
    else:
        items_at = {}
        for i, h in enumerate(header):
            if not h or h in ID_COLUMNS or META_COLUMNS.match(h):
                continue
            iid = keys.get(normalize_header(h))
            if not iid:
                parent = keys.get(normalize_header(h) + '(1)')
                raise CliError(2, '列“%s”对应不到考卷题号%s' % (h, '（考卷按小问登记，请给每个小问一列）' if parent else ''))
            if iid in items_at.values():
                raise CliError(2, '列“%s”与另一列都对应 %s' % (h, iid))
            items_at[i] = iid
        if not items_at:
            raise CliError(2, '宽表里没有题目列')
        for n, r in enumerate(rows[head_at + 1:], head_at + 2):
            if not any(_cell(c) for c in r):
                continue
            where = '第 %d 行' % n
            values = {iid: (r[i] if i < len(r) else '') for i, iid in items_at.items()}
            if all(_cell(v) == '' for v in values.values()):
                skipped += 1; continue
            st = student(r, where)
            if st['scores']:
                raise CliError(2, '%s 学生重复出现' % where)
            st['scores'] = {iid: _number(v, '%s %s' % (where, iid)) for iid, v in values.items()}
            st['total'] = total_of(r, where)
    return list(students.values()), skipped


def match_roster(students):
    """学号或姓名对桌面花名册；找不到花名册时要求表里自带学号、姓名、班级。"""
    from qbank import roster as R
    by_name, path = R.load_roster()
    if not by_name:
        missing = [s for s in students if not (s['sno'] and s['name'] and s['klass'])]
        if missing:
            raise CliError(3, '没有找到桌面花名册（配置.json roster.glob），且 %d 行缺学号、姓名或班级' % len(missing))
        OUT.warn('没有找到桌面花名册，学号、姓名、班级按小题分表')
        return None
    by_sno = {v['sno']: (name, v['class']) for name, v in by_name.items() if v.get('sno')}
    problems, unknown = [], 0
    for s in students:
        if s['sno'] and s['sno'] in by_sno:
            name, klass = by_sno[s['sno']]
            if s['name'] and s['name'] != name:
                problems.append('学号 %s 在花名册里是另一位学生' % s['sno'])
            s['name'], s['klass'] = name, klass
        elif s['name'] and s['name'] in by_name:
            if s['sno'] and s['sno'] != by_name[s['name']].get('sno'):
                problems.append('学号 %s 与花名册不符' % s['sno'])
            s['sno'], s['klass'] = by_name[s['name']].get('sno'), by_name[s['name']]['class']
        elif s['name'] and s['klass']:
            unknown += 1
        else:
            problems.append('花名册里找不到，且表中没有姓名和班级：%s' % (s['sno'] or '（无学号的一行）'))
    if unknown:
        OUT.warn('%d 位学生不在桌面花名册里，按小题分表的姓名、班级录入' % unknown)
    if problems:
        raise CliError(2, '；'.join(problems[:10]) + ('……共 %d 条' % len(problems) if len(problems) > 10 else ''), {'problems': len(problems)})
    return path


def validate(students, exam):
    items = _score_items(exam)
    fulls = {it['id']: it.get('full') for it in items}
    unset = [iid for iid, f in fulls.items() if not isinstance(f, (int, float))]
    if unset:
        raise CliError(2, '考卷里这些题还没有分值，先 qb exam edit --full：%s' % '、'.join(unset))
    from qbank import exam_pool
    total_full = exam_pool.full_total(exam)
    registered_full = sum(fulls.values())
    for s in students:
        who = s['sno'] or s['name']
        missing = [iid for iid in fulls if s['scores'].get(iid) is None]
        if missing:
            raise CliError(2, '%s 缺少这些题的得分：%s' % (who, '、'.join(missing)))
        over = [iid for iid, v in s['scores'].items() if v > fulls[iid]]
        if over:
            raise CliError(2, '%s 这些题得分超过满分：%s' % (who, '、'.join(over)))
        got = sum(s['scores'].values())
        if s['total'] is None:
            if total_full is not None and abs(total_full - registered_full) > 1e-9:
                raise CliError(2, '小题分表没有总分列，而考卷只登记了部分题目，无法得到 %s 的总分' % who)
            s['total'] = got
        elif s['total'] + 1e-9 < got:
            raise CliError(2, '%s 的总分 %s 小于已登记题目得分合计 %s' % (who, s['total'], got))
        elif total_full is not None and abs(total_full - registered_full) <= 1e-9 and abs(s['total'] - got) > 1e-9:
            raise CliError(2, '%s 的总分 %s 与全部题目得分合计 %s 不一致' % (who, s['total'], got))
        if total_full is not None and s['total'] > total_full + 1e-9:
            raise CliError(2, '%s 的总分 %s 超过试卷总分 %s' % (who, s['total'], total_full))
    return fulls


def loss_rows(students, exam, fulls, old_rows):
    """失分题 → 成绩与错因.csv 行；保留已有的错因、依据与目标分。"""
    codes = Q.config()['error_codes']
    keep = {((r.get('学号') or '').strip() or (r.get('姓名') or '').strip(), (r.get('题号') or '').strip()): r for r in old_rows}
    target = {}
    for r in old_rows:
        target.setdefault((r.get('学号') or '').strip() or (r.get('姓名') or '').strip(), (r.get('目标分') or '').strip())
    rows, pending = [], 0
    for s in students:
        key = s['sno'] or s['name']
        for it in _score_items(exam):
            got, full = s['scores'][it['id']], fulls[it['id']]
            if got >= full:
                continue
            old = keep.get((key, it['id']), {})
            extra = s['extra'].get(it['id'], {})
            code = (extra.get('错因') or old.get('错因') or '').strip().upper()
            if not code:
                code = 'F' if got == 0 and extra.get('作答') in BLANK else '?'
            if code not in codes:
                raise CliError(2, '%s %s 的错因代码 %s 未在 配置.json error_codes 登记' % (key, it['id'], code))
            if code == '?':
                pending += 1
            rows.append({'学号': s['sno'] or '', '姓名': s['name'], '班级': s['klass'], '总分': s['total'], '目标分': target.get(key, ''),
                         '题号': it['id'], '得分': got, '满分': full, '错因': code, '依据': extra.get('依据') or old.get('依据') or ''})
    return rows, pending


def compute_stats(students, exam, fulls):
    """匿名统计：只有人数、比率、分布；人数少于阈值时区分度标“样本过小”。"""
    from qbank import analysis, exam_pool
    c = exam_pool.cfg()
    n = len(students)
    total_full = exam_pool.full_total(exam)
    totals = [s['total'] for s in students]
    ranked = sorted(students, key=lambda s: s['total'])
    k = max(1, int(round(c.get('discrimination_share', 0.27) * n)))
    low, high = ranked[:k], ranked[-k:]
    items = {}
    for it in _score_items(exam):
        full = fulls[it['id']]
        rate = sum(s['scores'][it['id']] for s in students) / (full * n)
        disc = (sum(s['scores'][it['id']] for s in high) - sum(s['scores'][it['id']] for s in low)) / (full * k)
        items[it['id']] = {'rate': round(rate, 3), 'difficulty': exam_pool.rate_difficulty(rate), 'discrimination': round(disc, 3)}
    bins = c.get('histogram_bins', 10)
    if total_full:
        hist = [{'from': round(i / bins, 3), 'to': round((i + 1) / bins, 3), 'count': 0} for i in range(bins)]
        for t in totals:
            hist[min(bins - 1, int(t / total_full * bins))]['count'] += 1
    else:
        step = 10
        top = int(max(totals) // step + 1) * step if totals else step
        hist = [{'from': a, 'to': a + step, 'count': sum(a <= t < a + step for t in totals)} for a in range(0, top, step)]
    bands = collections.Counter(analysis.band_of(t, total_full)['name'] for t in totals)
    lost = collections.Counter()
    for it in _score_items(exam):
        if it.get('topic'):
            lost[(it.get('lesson_id'), it['topic'])] += sum(fulls[it['id']] - s['scores'][it['id']] for s in students)
    all_lost = sum(lost.values()) or 1
    return {'schema': 'exam-stats/v0.1', 'exam': exam['exam'], 'n': n, 'small_sample': n < c.get('discrimination_min_n', 20),
            'full_total': total_full, 'histogram_unit': 'ratio' if total_full else 'score',
            'mean': round(statistics.mean(totals), 2) if totals else None, 'median': statistics.median(totals) if totals else None,
            'bands': {b['name']: bands.get(b['name'], 0) for b in Q.config()['score_bands']}, 'histogram': hist, 'items': items,
            'topics_lost': [{'lesson_id': lid, 'topic': t, 'lost': round(v, 2), 'share': round(v / all_lost, 3)} for (lid, t), v in lost.most_common()]}


def cmd_scores(args):
    from qbank import analysis, exam_pool
    exam_name = exam_pool.safe_exam(args.exam)
    exam = analysis.load_exam(exam_name)
    students, skipped = parse(read_table(analysis.resolve_private_file(args.file)), exam)
    if not students:
        raise CliError(2, '小题分表里没有学生成绩')
    roster = match_roster(students)
    dup = [k for k, v in collections.Counter(s['sno'] or s['name'] for s in students).items() if v > 1]
    if dup:
        raise CliError(2, '同一学生出现多次：%d 人' % len(dup))
    fulls = validate(students, exam)
    exam_dir = analysis.exam_dir(exam_name)
    loss_path = os.path.join(exam_dir, '成绩与错因.csv')
    old = list(csv.DictReader(open(loss_path, encoding='utf-8'))) if os.path.exists(loss_path) else []
    rows, pending = loss_rows(students, exam, fulls, old)
    stats = compute_stats(students, exam, fulls)
    if exam_pool.full_total(exam) is None:
        OUT.warn('考卷未登记试卷总分（qb exam edit --full-total），分数段按原始分划分')
    if stats['small_sample']:
        OUT.warn('本次只有 %d 人，区分度只显示、不参与排序' % stats['n'])
    if pending:
        OUT.warn('%d 条失分没有错因，已记为“?”（待确认）；出卷前请补错因' % pending)
    written = []
    if not args.dry_run:
        score_path = os.path.join(exam_dir, '得分表.csv')
        buf = io.StringIO()
        w = csv.writer(buf); w.writerow(['学号', '姓名', '班级', '总分', '题号', '得分', '满分'])
        for s in students:
            for it in _score_items(exam):
                w.writerow([s['sno'] or '', s['name'], s['klass'], s['total'], it['id'], s['scores'][it['id']], fulls[it['id']]])
        exam_pool._replace(score_path, buf.getvalue().encode('utf-8'))
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=LOSS_COLUMNS); w.writeheader(); w.writerows(rows)
        exam_pool._replace(loss_path, buf.getvalue().encode('utf-8'))
        target = exam_pool.public_dir(exam_name)
        written = [exam_pool._atomic(os.path.join(target, '班级统计.json'), stats)]
        if exam_pool.load_public(exam_name)['paper']:
            clean = {k: v for k, v in exam.items() if k != '_by_id'}
            written.append(exam_pool._atomic(os.path.join(target, '试卷.json'), exam_pool.export_paper(clean, stats)))
    OUT.out('%s小题分：%d 人（缺考跳过 %d 行），失分 %d 条（错因待确认 %d）；班级统计 %s' % ('（dry-run）' if args.dry_run else '', len(students), skipped, len(rows), pending, '已发布' if written else '未写入'))
    return {'exam': exam_name, 'students': len(students), 'skipped_blank_rows': skipped, 'losses': len(rows), 'pending_codes': pending,
            'roster': bool(roster), 'stats': {k: stats[k] for k in ('n', 'small_sample', 'full_total', 'mean', 'median', 'bands')},
            'written': written, 'dry_run': bool(args.dry_run)}
