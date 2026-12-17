"""archive.py — 学生成长档案：原卷识读导入、按考次算能力难度与进步、写本机档案、生成去标识导出。

    python3 qb student sheet-scores --exam 周考02 [--dry-run]   收件箱/<考次>/识读/*.jsonl → 考卷/<考次>/原卷识读.json（机器识读，待核对）
    python3 qb student build [--dry-run]                         各考次算 L、误差与进步 → 学情档案/学生/*.json 的 growth 段，并生成 档案导出/
    python3 qb student progress [--class 高一13班]               本机查看进步表（含姓名，只在本机）

分数来源：考卷/<考次>/得分表.csv（qb student scores 导入的小题分）优先；没有时用 原卷识读.json（按整题/小题识读，标“待核对”）。
本机档案带姓名、学号，只在私有根；档案导出/ 只有匿名编号（学生/<编号>.json、考试/<考次>.json、索引.json、遮挡版答题卡），
写出前逐文件扫描花名册姓名与 8 位以上数字；仅 received[].id 的公开索引题号豁免数字扫描，有一处就整份不生成。
deploy/sync_private.py 把它同步到服务器私有区，MCP 学生工具只读它。
"""
import collections, csv, datetime, glob, json, os, re, shutil, statistics

from qbank import bank as Q
from qbank import growth as G
from qbank.envelope import CliError, OUT

READ_SOURCE = '原卷识读（机器识读，待核对）'
TABLE_SOURCE = '得分表（小题分）'
METHOD = ('难度值 d = 1 − 全体得分率（越大越难）。能力难度 L：该生预期拿一半分的那个难度值，比 L 容易的题大多能拿分，比 L 难的大多拿不到；'
          '按 s ≈ σ(k(L − d)) 拟合，k 为全体共用陡度，按满分加权。误差 se 由奇偶分半信度估计。进步率 = (近 m 次平均 L − 之前 m 次平均 L) ÷ 之前平均（m 默认 3，'
          '次数不够取一半；分母 < 0.2 只给 ΔL）；ΔL ≥ 2 倍误差“明显进步”、≥ 1 倍“可能进步”，负向为“可能退步 / 需要关注”，其余“持平”。'
          '尺子来自这次的全体考生：只和自己的过去比，但全体一起进步的部分不计入个人。easy_loss = 难度值低于 L − 0.1 的题上丢的分。')


def gcfg():
    return Q.config().get('growth', {})


def export_root():
    return os.path.join(Q.private_root(), Q.config().get('archive', {}).get('export', '档案导出'))


def _exam_items(exam):
    from qbank import analysis
    return analysis.load_exam(exam)


def _answer_key(item):
    m = re.search(r'【答案】\s*\$?\s*([A-D]{1,4})\s*\$?', item.get('answer_latex') or '')
    return set(m.group(1)) if m else None


# ---------------- 原卷识读 → 考卷/<考次>/原卷识读.json ----------------
def _units_from_reading(rec, exam):
    """一名学生的识读记录 → ({单元: 得分}, {单元: 满分}, [问题])。
    单选按绿/红框逐题给分；多选按答案与计分规则逐题算；填空逐题；解答按整题（小问合并为父题）。逐题与合计对不上时退回大题合计。"""
    from qbank import exam_pool
    items = [it for it in exam['items'] if not exam_pool.is_container(it)]
    by_type = collections.defaultdict(list)
    for it in items:
        by_type[it['type']].append(it)
    scores, fulls, issues = {}, {}, []
    singles = [it for it in by_type['单选题'] if not it.get('parent')]
    marks = rec.get('single') or []
    if len(marks) == len(singles) and all(m in ('G', 'R', '-') for m in marks) and rec.get('single_score') is not None \
            and sum(it['full'] for it, m in zip(singles, marks) if m == 'G') == rec['single_score']:
        for it, m in zip(singles, marks):
            scores[it['id']], fulls[it['id']] = (it['full'] if m == 'G' else 0), it['full']
    elif singles and rec.get('single_score') is not None:
        scores['单选'], fulls['单选'] = rec['single_score'], sum(it['full'] for it in singles)
        issues.append('单选逐题与合计不符，按大题计')
    multis = by_type['多选题']
    mm = rec.get('multi') or []
    got = []
    if len(mm) == len(multis):
        for it, m in zip(multis, mm):
            key = _answer_key(it)
            green, red = set((m or {}).get('green') or ''), set((m or {}).get('red') or '')
            if key is None or not green <= key:
                got = None; break
            got.append(0 if red else it['full'] if green == key else (it['full'] // len(key)) * len(green))
    if got is not None and len(got) == len(multis) and multis and sum(got) == rec.get('multi_score'):
        for it, v in zip(multis, got):
            scores[it['id']], fulls[it['id']] = v, it['full']
    elif multis and rec.get('multi_score') is not None:
        scores['多选'], fulls['多选'] = rec['multi_score'], sum(it['full'] for it in multis)
        issues.append('多选逐题与合计不符，按大题计')
    fills = by_type['填空题']
    vals = [rec.get('f%d' % int(re.sub(r'\D', '', it['id']))) for it in fills]
    if fills and all(v is not None for v in vals) and (rec.get('fill_score') is None or sum(vals) == rec['fill_score']):
        for it, v in zip(fills, vals):
            scores[it['id']], fulls[it['id']] = v, it['full']
    elif fills and rec.get('fill_score') is not None:
        scores['填空'], fulls['填空'] = rec['fill_score'], sum(it['full'] for it in fills)
        issues.append('填空逐题缺失或与合计不符，按大题计')
    parents = collections.OrderedDict()
    for it in items:
        if it['type'] in ('解答题', '综合题'):
            pid = it.get('parent') or re.sub(r'-\d+$', '', it['id'])
            parents.setdefault(pid, []).append(it)
    for pid, subs in parents.items():
        v = rec.get(pid)
        if v is None:
            issues.append('%s 未读出' % pid); continue
        scores[pid], fulls[pid] = v, sum(it['full'] for it in subs)
    over = [u for u in scores if scores[u] is not None and scores[u] > fulls[u]]
    if over:
        issues.append('得分超过满分：%s' % '、'.join(over))
    if rec.get('total') is not None and abs(sum(scores.values()) - rec['total']) > 1e-9:
        issues.append('各题之和 %s ≠ 总分 %s' % (sum(scores.values()), rec['total']))
    return scores, fulls, issues


def cmd_sheet_scores(args):
    from qbank import exam_pool, sheets
    exam_name = exam_pool.safe_exam(args.exam)
    exam = _exam_items(exam_name)
    folder = os.path.join(Q.path('inbox'), exam_name, '识读')
    files = sorted(glob.glob(os.path.join(folder, '*.jsonl')))
    if not files:
        raise CliError(2, '没有识读结果：%s/*.jsonl' % os.path.relpath(folder, Q.private_root()))
    manifest = {s['pid']: s for s in sheets.load_manifest(exam_name)['sheets']}
    records, problems = {}, []
    for f in files:
        for n, line in enumerate(open(f, encoding='utf-8'), 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                problems.append('%s 第 %d 行不是 JSON' % (os.path.basename(f), n)); continue
            pid = rec.get('pid')
            if pid not in manifest:
                problems.append('%s 第 %d 行：编号不在答题卡清单里' % (os.path.basename(f), n)); continue
            if pid in records:
                problems.append('编号 %s 重复识读' % pid); continue
            records[pid] = rec
    missing = sorted(set(manifest) - set(records))
    out = {'schema': 'sheet-scores/v1', 'exam': exam_name, 'source': READ_SOURCE, 'generated': datetime.datetime.now().isoformat(timespec='seconds'),
           'students': []}
    flagged = 0
    for pid, rec in sorted(records.items()):
        scores, fulls, issues = _units_from_reading(rec, exam)
        if rec.get('checks_ok') is False:
            issues.append('识读自检未通过')
        absent = rec.get('total') == 0 and not any(scores.values())
        flagged += bool(issues)
        out['students'].append({'pid': pid, 'sno': manifest[pid].get('sno'), 'klass': manifest[pid].get('klass'), 'total': rec.get('total'),
                                'scores': scores, 'fulls': fulls, 'issues': issues, 'notes': str(rec.get('notes') or '')[:300],
                                'absent_suspected': absent, 'status': '待核对'})
    if problems:
        raise CliError(2, '；'.join(problems[:10]), {'problems': len(problems)})
    if missing:
        OUT.warn('%d 份答题卡还没有识读结果' % len(missing))
    if flagged:
        OUT.warn('%d 人的识读有问题标记（写在 issues，待核对）' % flagged)
    target = os.path.join(Q.path('exams'), exam_name, '原卷识读.json')
    if not args.dry_run:
        from qbank.exam_pool import _replace
        _replace(target, (json.dumps(out, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))
    OUT.out('%s原卷识读 %s：%d 人，有问题标记 %d，缺识读 %d → %s' % ('（dry-run）' if args.dry_run else '', exam_name, len(out['students']), flagged,
                                                            len(missing), os.path.relpath(target, Q.private_root())))
    return {'exam': exam_name, 'students': len(out['students']), 'flagged': flagged, 'missing': len(missing), 'dry_run': bool(args.dry_run)}


# ---------------- 各考次的分数 ----------------
def _unit_meta(exam):
    """单元 → 题号标签、题型、探究点（合并单元带全部小问的探究点）。"""
    meta, groups = {}, collections.defaultdict(list)
    from qbank import exam_pool
    for it in (i for i in exam['items'] if not exam_pool.is_container(i)):
        topics = [(it.get('lesson_id'), it['topic'])] if it.get('topic') else []
        meta[it['id']] = {'label': it.get('label') or it['id'], 'type': it['type'], 'topics': topics, 'topic_by': it.get('topic_by')}
        parent = it.get('parent') or (re.sub(r'-\d+$', '', it['id']) if re.search(r'-\d+$', it['id']) else None)
        groups[parent or it['id']].append(it)
        groups[it['type'][:2]].append(it)
    for key, subs in groups.items():
        if key in meta:
            continue
        # 合并单元的标签：小问标签去掉“第(n)问”，如 解答第 15 题第(1)问 → 解答第 15 题；大题合计单元如 单选 → 单选（合计）
        first = meta[subs[0]['id']]['label']
        label = re.sub(r'\s*第?[（(]\d+[)）]问?$', '', first) if key.startswith('q') else key + '（合计）'
        topics = list(dict.fromkeys(t for s in subs for t in meta[s['id']]['topics']))
        meta[key] = {'label': label, 'type': subs[0]['type'], 'topics': topics,
                     'topic_by': '、'.join(sorted({meta[s['id']].get('topic_by') or '未知' for s in subs}))}
    return meta


def exam_scores(exam_name, idx):
    """→ (来源, {pid: {单元: 得分}}, {单元: 满分}, {pid: 附加信息}) 或 None。"""
    from qbank import analysis
    d = analysis.exam_dir(exam_name)
    table = os.path.join(d, '得分表.csv')
    if os.path.exists(table):
        scores, fulls, extra = collections.defaultdict(dict), {}, {}
        for r in csv.DictReader(open(table, encoding='utf-8')):
            pid = idx.pid(sno=(r.get('学号') or '').strip() or None, name=(r.get('姓名') or '').strip(), klass=(r.get('班级') or '').strip())
            if not pid:
                continue
            scores[pid][r['题号']] = float(r['得分']); fulls[r['题号']] = float(r['满分'])
            extra[pid] = {'total': float(r['总分']) if r.get('总分') else None, 'issues': []}
        return TABLE_SOURCE, dict(scores), fulls, extra
    read = os.path.join(d, '原卷识读.json')
    if os.path.exists(read):
        data = json.load(open(read, encoding='utf-8'))
        scores, fulls, extra = {}, {}, {}
        for s in data['students']:
            if s.get('absent_suspected') or s['pid'] not in idx.by_pid:
                continue
            scores[s['pid']] = s['scores']; fulls.update(s['fulls'])
            extra[s['pid']] = {'total': s.get('total'), 'issues': s.get('issues', [])}
        return READ_SOURCE, scores, fulls, extra
    return None


def _losses(prof, exam_name):
    """本机档案里已录的错因与依据（成绩与错因.csv 来的失分记录）。"""
    rec = next((e for e in prof.get('exams', []) if e['exam'] == exam_name), None) if prof else None
    return {l['item']: l for l in (rec or {}).get('losses', [])}


def _exam_order(names):
    from qbank import analysis
    def key(n):
        try:
            date = analysis.load_exam(n).get('date') or ''
        except CliError:
            date = ''
        return (date or '9999', n)
    return sorted(names, key=key)


# ---------------- build ----------------
def cmd_build(args):
    from qbank import analysis, students as S
    S.ensure_map(write=not args.dry_run)
    idx = S.Index()
    c = gcfg()
    exam_names = [os.path.basename(os.path.dirname(p)) for p in glob.glob(os.path.join(Q.path('exams'), '*', '考卷.json'))]
    if args.exams:
        exam_names = [e for e in exam_names if e in args.exams]
    exam_names = _exam_order(exam_names)
    profiles = analysis.load_profiles()
    by_pid_prof = {}
    for key, prof in profiles.items():
        pid = idx.pid(sno=prof.get('sno'), name=prof.get('name'), klass=prof.get('klass'))
        if pid:
            by_pid_prof[pid] = prof
    per_student = collections.defaultdict(list)
    exam_info = []
    for name in exam_names:
        got = exam_scores(name, idx)
        if not got:
            continue
        source, scores, fulls, extra = got
        exam = analysis.load_exam(name)
        meta = _unit_meta(exam)
        fit = G.fit_exam(scores, fulls, threshold=c.get('threshold', 0.5), min_units=c.get('min_units', 6))
        total_full = analysis.exam_total(exam) or sum(it['full'] for it in exam['items'] if not it.get('container'))
        valid = [v[0] for v in fit['levels'].values() if v[0] is not None and not v[1]]
        info = {'exam': name, 'date': exam.get('date'), 'full_total': total_full, 'n': fit['n'], 'units': len(fulls), 'k': fit['k'],
                'sem': None if fit['sem'] is None else round(fit['sem'], 3), 'reliability': None if fit['reliability'] is None else round(fit['reliability'], 3),
                'source': source,
                'unit_list': [{'id': u, 'label': meta.get(u, {}).get('label', u), 'type': meta.get(u, {}).get('type'), 'full': fulls[u],
                               'rate': None if fit['rate'].get(u) is None else round(fit['rate'][u], 3),
                               'd': None if u not in fit['d'] else round(fit['d'][u], 3),
                               'topics': [list(t) for t in meta.get(u, {}).get('topics', [])], 'topic_by': meta.get(u, {}).get('topic_by')} for u in fulls],
                'levels': {'mean': round(statistics.mean(valid), 3), 'p25': round(statistics.quantiles(valid, n=4)[0], 3),
                           'p75': round(statistics.quantiles(valid, n=4)[2], 3)} if len(valid) >= 4 else None}
        exam_info.append(info)
        for pid, sc in scores.items():
            L, flag = fit['levels'][pid]
            losses = _losses(by_pid_prof.get(pid), name)
            units = []
            for u in fulls:
                if sc.get(u) is None:
                    continue
                dval = fit['d'].get(u)
                exp = G.expected(L, dval, fit['k']) if (L is not None and dval is not None) else None
                loss = losses.get(u) or {}
                units.append({'id': u, 'label': meta.get(u, {}).get('label', u), 'type': meta.get(u, {}).get('type'), 'full': fulls[u], 'score': sc[u],
                              'd': None if dval is None else round(dval, 3), 'expected': None if exp is None else round(exp, 3),
                              'topics': [list(t) for t in meta.get(u, {}).get('topics', [])], 'topic_by': meta.get(u, {}).get('topic_by'),
                              'code': loss.get('code'), 'evidence': loss.get('evidence')})
            total = sum(u['score'] for u in units)
            easy = [u for u in units if u['d'] is not None and L is not None and u['d'] < L - c.get('easy_margin', 0.1) and u['score'] < u['full']]
            codes = collections.Counter(u['code'] or '?' for u in easy)
            per_student[pid].append({'exam': name, 'date': exam.get('date'), 'source': source, 'total': total, 'total_read': extra.get(pid, {}).get('total'),
                                     'full_total': total_full, 'band': analysis.band_of(total, analysis.exam_total(exam))['name'],
                                     'level': {'L': None if L is None else round(L, 3), 'se': info['sem'], 'k': fit['k'], 'units': len(units), 'flag': flag},
                                     'units': units, 'issues': extra.get(pid, {}).get('issues', []),
                                     'easy_loss': {'points': sum(u['full'] - u['score'] for u in easy), 'units': [u['id'] for u in easy], 'codes': dict(codes)}})
    if not exam_info:
        raise CliError(2, '还没有任何考次的分数（考卷/<考次>/得分表.csv 或 原卷识读.json）')
    records = {}
    for pid, exams in per_student.items():
        ent = idx.by_pid[pid]
        history = [{'exam': e['exam'], 'L': e['level']['L'], 'se': e['level']['se'], 'total': e['total']} for e in exams
                   if e['level']['L'] is not None and not e['level']['flag']]
        prog = G.progress(history, window=c.get('window', 3), rate_floor=c.get('rate_floor', 0.2), verdict_se=c.get('verdict_se'))
        prog['history'] = [{'exam': e['exam'], 'L': e['level']['L'], 'se': e['level']['se'], 'total': e['total'], 'flag': e['level']['flag']} for e in exams]
        all_units = [dict(u, ratio=u['score'] / u['full']) for e in exams for u in e['units'] if u['full']]
        topics = G.topic_stats(all_units, c.get('topic_min_units', 3), c.get('topic_residual', 0.15))
        records[pid] = {'pid': pid, 'klass': ent['klass'], 'exams': exams, 'progress': prog, 'topics': topics}
    written = {'profiles': 0}
    if not args.dry_run:
        for pid, rec in records.items():
            ent = idx.by_pid[pid]
            prof = by_pid_prof.get(pid)
            if prof is None:
                path = os.path.join(analysis.profile_dir(), '%s_%s.json' % (ent.get('sno') or 'nosno', ent['name']))
                prof = dict(schema='student-profile/v0.2', sno=ent.get('sno'), name=ent['name'], klass=ent['klass'], exams=[], received=[], mastery={}, notes=[], _path=path)
            prof['schema'] = 'student-profile/v0.2'
            prof['pid'] = pid
            prof['growth'] = {'algorithm': G.ALGORITHM, 'updated': datetime.date.today().isoformat(), 'exams': rec['exams'],
                              'progress': rec['progress'], 'topics': rec['topics']}
            analysis.compute_mastery(prof)
            analysis.save_profile(prof)
            written['profiles'] += 1
            by_pid_prof[pid] = prof
        written['export'] = export(records, exam_info, by_pid_prof, idx)
    counts = collections.Counter(r['progress']['verdict'] for r in records.values())
    OUT.out('%s成长档案：%d 次考试（%s），%d 人；判定：%s%s' % (
        '（dry-run）' if args.dry_run else '', len(exam_info), '、'.join('%s %s' % (e['exam'], e['source'][:4]) for e in exam_info), len(records),
        '、'.join('%s %d' % kv for kv in counts.most_common()),
        '' if args.dry_run else '；去标识导出 %d 份 → %s' % (written['export']['students'], os.path.relpath(export_root(), Q.private_root()))))
    return {'exams': [{k: e[k] for k in ('exam', 'n', 'units', 'k', 'sem', 'reliability', 'source')} for e in exam_info], 'students': len(records),
            'verdicts': dict(counts), 'written': written, 'dry_run': bool(args.dry_run)}


# ---------------- 去标识导出 ----------------
def export(records, exam_info, by_pid_prof, idx):
    from qbank import sheets, students as S
    root = export_root()
    tmp = root + '.tmp'
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    os.makedirs(os.path.join(tmp, '学生')); os.makedirs(os.path.join(tmp, '考试'))
    now = datetime.datetime.now().isoformat(timespec='seconds')
    texts = []

    def put(rel, data):
        text = json.dumps(data, ensure_ascii=False, indent=1) + '\n'
        texts.append((rel, text))
        p = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as f:
            f.write(text)
        os.chmod(p, 0o600)

    sheet_count = 0
    manifests = {e['exam']: {s['pid']: s for s in sheets.load_manifest(e['exam'])['sheets']} for e in exam_info}
    index_rows = []
    for pid, rec in sorted(records.items(), key=lambda kv: (kv[1]['klass'], kv[0])):
        exams = []
        for e in rec['exams']:
            sheet_files = []
            s = manifests.get(e['exam'], {}).get(pid)
            for page in (s or {}).get('pages', []):
                src = os.path.join(sheets.exam_root(e['exam']), page['masked'])
                if os.path.exists(src):
                    rel = os.path.join('答题卡', e['exam'], os.path.basename(page['masked']))
                    os.makedirs(os.path.join(tmp, os.path.dirname(rel)), exist_ok=True)
                    shutil.copy2(src, os.path.join(tmp, rel)); os.chmod(os.path.join(tmp, rel), 0o600)
                    sheet_files.append(rel); sheet_count += 1
            exams.append({k: e[k] for k in ('exam', 'date', 'total', 'full_total', 'band', 'source', 'level', 'units', 'easy_loss', 'issues')}
                         | {'sheets': sheet_files})
        prof = by_pid_prof.get(pid) or {}
        received = [{'exam': r.get('exam'), 'id': r.get('id'), 'role': r.get('role'), 'redo': r.get('redo')} for r in prof.get('received', []) if r.get('id')]
        put(os.path.join('学生', '%s.json' % pid), {'schema': 'student-archive/v1', 'pid': pid, 'klass': rec['klass'], 'generated_at': now,
                                                   'algorithm': G.ALGORITHM, 'exams': exams, 'progress': rec['progress'], 'topics': rec['topics'],
                                                   'received': received, 'notes': []})
        last = rec['exams'][-1]
        index_rows.append({'pid': pid, 'klass': rec['klass'], 'exams': len(rec['exams']),
                           'latest': {'exam': last['exam'], 'total': last['total'], 'L': last['level']['L'], 'se': last['level']['se'], 'flag': last['level']['flag']},
                           'progress': {k: rec['progress'].get(k) for k in ('verdict', 'delta', 'rate', 'se')}})
    for e in exam_info:
        put(os.path.join('考试', '%s.json' % e['exam']), {'schema': 'student-archive-exam/v1', 'generated_at': now,
                                                        **{k: v for k, v in e.items() if k != 'unit_list'}, 'units': e['unit_list']})
    classes = collections.Counter(r['klass'] for r in index_rows)
    put('索引.json', {'schema': 'student-archive-index/v1', 'generated_at': now, 'algorithm': G.ALGORITHM, 'method': METHOD,
                     'exams': [{k: v for k, v in e.items() if k not in ('unit_list', 'levels')} for e in exam_info],
                     'classes': dict(sorted(classes.items())), 'students': index_rows})
    leaks = [rel for rel, text in texts if idx.leaks(text)['names'] or S.archive_digits(text)]
    if leaks:
        shutil.rmtree(tmp)
        raise CliError(1, '去标识导出扫描到姓名或疑似学号，已放弃生成：%d 个文件' % len(leaks), {'files': leaks[:10]})
    old = root + '.old'
    if os.path.exists(old):
        shutil.rmtree(old)
    if os.path.exists(root):
        os.replace(root, old)
    os.replace(tmp, root)
    for dirpath, _, _ in os.walk(root):
        os.chmod(dirpath, 0o700)
    if os.path.exists(old):
        shutil.rmtree(old)
    return {'students': len(index_rows), 'exams': len(exam_info), 'sheets': sheet_count, 'files': len(texts) + sheet_count}


# ---------------- 本机查看 ----------------
def cmd_progress(args):
    from qbank import analysis, students as S
    idx = S.Index()
    rows = []
    for prof in analysis.load_profiles().values():
        g = prof.get('growth')
        if not g or (args.klass and prof.get('klass') != args.klass):
            continue
        p = g['progress']
        hist = '；'.join('%s %s' % (h['exam'], '—' if h['L'] is None else '%.2f±%.2f' % (h['L'], h['se'] or 0)) for h in p.get('history', []))
        rows.append({'pid': prof.get('pid'), 'klass': prof.get('klass'), 'name': prof.get('name'), 'history': hist, 'delta': p.get('delta'),
                     'rate': p.get('rate'), 'verdict': p.get('verdict')})
    rows.sort(key=lambda r: (r['klass'] or '', r['pid'] or ''))
    for r in rows:
        OUT.out('%s %s %s  L：%s  ΔL %s  进步率 %s  %s' % (r['klass'], r['pid'], r['name'], r['history'], r['delta'], r['rate'], r['verdict']))
    return {'students': len(rows), 'rows': rows}
