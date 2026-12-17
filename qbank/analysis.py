"""analysis.py — 周考个性化学情分析流水线（原 iCloud 工具/analysis.py）：录入 → 选题 → 重做回收 → 班级总览 → 核对。渲染见 render.py。

    python3 qb student ingest --exam 周考02              读 考卷/<考次>/成绩与错因.csv，更新 学情档案/学生/*.json（失分记录、掌握状态）
    python3 qb select --exam 周考02 [--class 高一14班] [--students 学号...]
                                                       为每位学生选题，写 学情档案/<考次>/选题/<学号>.json 与 选题日志.md、重做记录_模板.csv
    python3 qb render --exam 周考02 [--version student|teacher|both] [--register]
                                                       生成学生练习版 / 教师解析版 PDF（学生版严格 2 页），源码归档到 输出/归档/
    python3 qb student redo --exam 周考02 --file 学情档案/周考02/重做记录.csv
                                                       录入重做结果（对/错/未做），更新档案
    python3 qb report --exam 周考02                     班级学情总览 PDF + 学生成长表 PDF
    python3 qb check  --exam 周考02                     核对：选题 ID 全部存在、同班分散度、PDF 页数、与历史已发题重复；不通过返回码 1

考卷/ 与 学情档案/ 在 private_root 下（含学生姓名与成绩，不进 git）。所有题目引用只认题库 ID；找不到的 ID 直接报错。
select 排除历史已发题但允许同一考次重跑；选题范围.json 记录本轮学生，check 按该范围逐人验证交付。
"""
import collections, csv, datetime, glob, json, math, os, random, re, sys

from qbank import bank as Q
from qbank.envelope import CliError, OUT

TODAY = datetime.date.today().isoformat()
CN_NUM = '一二三四五六七八九十'


def _simple_type(t):
    """题型匹配只比较稳定的大类；缺失题型时不强行排除旧数据。"""
    t = t or ''
    return next((k for k in ('单选', '多选', '填空', '解答') if k in t), t)


# ---------------- 公共 ----------------
def exam_dir(exam):
    return os.path.join(Q.path('exams'), exam)


def load_exam(exam):
    p = os.path.join(exam_dir(exam), '考卷.json')
    if not os.path.exists(p):
        raise CliError(2, '找不到考卷登记：考卷/%s/考卷.json' % exam)
    with open(p, encoding='utf-8') as f:
        d = json.load(f)
    from qbank import exam_pool
    d['items'] = exam_pool.normalize_exam_items(d.get('items') or [])
    d['_by_id'] = {it['id']: it for it in d['items']}
    return d


def profile_dir():
    d = os.path.join(Q.path('profiles'), '学生'); os.makedirs(d, exist_ok=True); return d


def load_profiles():
    out = {}
    for p in sorted(glob.glob(os.path.join(profile_dir(), '*.json'))):
        prof = json.load(open(p, encoding='utf-8')); prof['_path'] = p; out[prof['sno'] or prof['name']] = prof
    return out


def save_profile(prof):
    from qbank.source import atomic_json
    atomic_json(prof['_path'], {k: v for k, v in prof.items() if k != '_path'})


def resolve_private_file(p):
    """命令行给的文件路径：绝对路径或相对当前目录存在则直接用，否则相对 private_root。"""
    if os.path.isabs(p) or os.path.exists(p):
        return p
    alt = os.path.join(Q.private_root(), p)
    return alt if os.path.exists(alt) else p


def band_of(score, total=None):
    """分数段：配置有 min_ratio/max_ratio 且试卷登记了总分时按占总分的比例，否则按原始分 min/max。"""
    bands = Q.config()['score_bands']
    if total and all('min_ratio' in b for b in bands):
        ratio = score / total
        return next((b for b in bands if b['min_ratio'] <= ratio < b['max_ratio']), bands[-1])
    for b in bands:
        if b['min'] <= score < b['max']:
            return b
    return bands[-1]


def exam_total(exam):
    from qbank import exam_pool
    return exam_pool.full_total(exam)


def item_difficulty(exam, iid, measured=None):
    """试卷题的有效难度：压轴 > 实测（班级统计） > 预估；都没有时按配置 exam.unknown_difficulty。"""
    from qbank import exam_pool
    d, src = exam_pool.effective_difficulty(exam['_by_id'].get(iid, {}), (measured or {}).get(iid))
    return (d, src) if d else (exam_pool.cfg().get('unknown_difficulty', '中档'), '未知')


def exam_measured(exam_name):
    from qbank import exam_pool
    return (exam_pool.load_public(exam_name)['stats'] or {}).get('items', {})


def vocab_topic(topic, lesson_id=None):
    matches = [t for t in Q.load_vocab()['topics'] if t['topic'] == topic and
               (lesson_id is None or t['lesson_id'] == lesson_id)]
    return matches[0] if len(matches) == 1 else None


def topic_label(topic, lesson_id=None):
    if sum(t['topic'] == topic for t in Q.load_vocab()['topics']) > 1:
        return '%s（%s）' % (topic, lesson_id or '课时待确认')
    return topic


def esc(s):
    return s.replace('&', r'\&').replace('%', r'\%').replace('#', r'\#') if s else ''


def text_math(s):
    """把含 Unicode 数学符号的纯文本（如“A∪B=A ⇔ B⊆A”）转成可编译 LaTeX；已含 $ 或反斜杠的字符串原样返回。"""
    if not s:
        return ''
    if '$' in s or '\\' in s:
        return s
    from qbank.docx_math import Atom, atoms_latex
    return atoms_latex([Atom(kind='text', ch=c, sup=False, sub=False, bold=False) for c in s])


# ---------------- ingest ----------------
def compute_mastery(prof):
    """探究点掌握状态。有成长档案逐题得分（growth.exams[].units，含答对的题）的考次用全部题目；
    只有 成绩与错因.csv 失分记录的考次仍只能看失分题。"""
    hist = collections.defaultdict(list)
    grown = {g['exam']: g for g in (prof.get('growth') or {}).get('exams', []) if g.get('units')}
    for g in grown.values():
        per_topic = collections.defaultdict(lambda: [0.0, 0.0])     # 同一考次同一探究点的几道题合成一条：得分合计 ÷ 满分合计
        for u in g['units']:
            if not u.get('full'):
                continue
            for lesson_id, topic in u.get('topics') or []:
                acc = per_topic[(lesson_id, topic)]; acc[0] += u['score']; acc[1] += u['full']
        for key, (got, full) in per_topic.items():
            hist[key].append(dict(src=g['exam'], ratio=round(got / full, 2), weight=1.0))
    for ex in prof['exams']:
        if ex['exam'] in grown:
            continue
        for l in ex['losses']:
            if not l.get('topic'):
                continue
            ratio = (l['score'] or 0) / l['full'] if l.get('full') else 0.0
            lesson_id = l.get('lesson_id') or (vocab_topic(l['topic']) or {}).get('lesson_id')
            hist[(lesson_id, l['topic'])].append(dict(src=ex['exam'], ratio=round(ratio, 2), weight=1.0))
    for r in prof['received']:
        if r.get('redo') in ('对', '错') and r.get('id'):
            topic = Q.topic_of(r['id'])[0]
            if topic:
                hist[(Q.lesson_id_of(r['id']), topic)].append(dict(src=r['exam'] + '重做', ratio=1.0 if r['redo'] == '对' else 0.0, weight=0.6))
    mastery = {}
    for (lesson_id, topic), h in hist.items():
        h = h[-3:]
        score = sum(x['ratio'] * x['weight'] for x in h) / sum(x['weight'] for x in h)
        state = '未掌握' if score < 0.4 else '待巩固' if score < 0.7 else '基本掌握' if score < 0.9 else '掌握'
        mastery[topic_label(topic, lesson_id)] = dict(topic=topic, lesson_id=lesson_id, state=state, score=round(score, 2), history=h)
    prof['mastery'] = mastery


def cmd_ingest(args):
    exam = load_exam(args.exam)
    csv_path = os.path.join(exam_dir(args.exam), '成绩与错因.csv')
    if not os.path.exists(csv_path):
        raise CliError(2, '找不到成绩表：%s' % csv_path)
    rows = list(csv.DictReader(open(csv_path, encoding='utf-8')))
    codes = Q.config()['error_codes']
    total = exam_total(exam)
    if total is None:
        OUT.warn('考卷未登记试卷总分（qb exam edit --full-total），分数段按原始分划分')
    pending = 0
    profiles = load_profiles()
    by_student = collections.OrderedDict()
    problems = []
    for i, r in enumerate(rows, 2):
        key = r['学号'].strip() or r['姓名'].strip()
        st = by_student.setdefault(key, dict(sno=r['学号'].strip() or None, name=r['姓名'].strip(), klass=r['班级'].strip(), score=int(r['总分']), target=int(r['目标分']) if r.get('目标分') else None, losses=[]))
        iid = r['题号'].strip()
        if iid not in exam['_by_id']:
            problems.append('第 %d 行：题号 %s 未在考卷.json 登记' % (i, iid)); continue
        code = (r['错因'] or '').strip().upper() or '?'
        if code not in codes:
            problems.append('第 %d 行：错因代码 %s 不在 A–F（待确认写 ?）' % (i, code)); code = '?'
        pending += code == '?'
        e = exam['_by_id'][iid]
        st['losses'].append(dict(item=iid, label=e['label'], topic=e['topic'], lesson_id=e['lesson_id'], score=int(r['得分']) if r['得分'].strip() else None,
                                 full=int(r['满分']) if r['满分'].strip() else e.get('full'), code=code, evidence=(r.get('依据') or '').strip()))
    if problems:
        raise CliError(2, '\n'.join(problems), {'problems': problems})
    if pending:
        OUT.warn('%d 条失分错因待确认（?），出卷前请补齐' % pending)
    data = {'exam': args.exam, 'students': len(by_student), 'rows': len(rows), 'pending_codes': pending, 'full_total': total,
            'profiles_dir': os.path.relpath(profile_dir(), Q.private_root()), 'dry_run': bool(getattr(args, 'dry_run', False))}
    if getattr(args, 'dry_run', False):
        OUT.out('（dry-run）%s：%d 位学生，%d 条失分记录，校验通过，未写入档案' % (args.exam, len(by_student), len(rows)))
        return data
    for key, st in by_student.items():
        prof = profiles.get(key)
        if not prof:
            path = os.path.join(profile_dir(), '%s_%s.json' % (st['sno'] or 'nosno', st['name']))
            prof = dict(schema='student-profile/v0.1', sno=st['sno'], name=st['name'], klass=st['klass'], exams=[], received=[], mastery={}, notes=[], _path=path)
            profiles[key] = prof
        prof['klass'] = st['klass'] or prof.get('klass')
        old = next((e for e in prof['exams'] if e['exam'] == args.exam), None)
        rec = dict(exam=args.exam, date=exam.get('date'), score=st['score'], target=st['target'], band=band_of(st['score'], total)['name'], losses=st['losses'], source='成绩与错因.csv', ingested=TODAY)
        if old and old.get('source', '').startswith('旧分析稿'):
            rec['source'] += '（原为旧分析稿反推）'
        prof['exams'] = [e for e in prof['exams'] if e['exam'] != args.exam] + [rec]
        compute_mastery(prof)
        save_profile(prof)
    OUT.out('已录入 %s：%d 位学生，%d 条失分记录 → %s' % (args.exam, len(by_student), len(rows), profile_dir()))
    return data


# ---------------- select ----------------
def class_cap(size):
    return math.floor(Q.config()['selection']['class_share_cap'] * size)


def selection_scope(exam):
    p = os.path.join(Q.path('profiles'), exam, '选题范围.json')
    if not os.path.exists(p):
        return None
    with open(p, encoding='utf-8') as f:
        return set(json.load(f)['students'])


class Selector:
    def __init__(self, exam):
        self.exam = exam
        self.cfg = Q.config()
        self.sel = self.cfg['selection']
        self.idx = Q.load_index()
        self.usage = collections.Counter()      # 本轮各班各题被选次数
        self.class_size = collections.Counter()
        self.pools = self._build_pools()
        from qbank import exam_pool
        self.exam_pool = exam_pool.active_pool(exam)
        self.matching = dict(exam_pool.cfg().get('matching') or {})
        if self.exam_pool is None and self.sel.get('require_exam_pool'):
            raise CliError(2, '没有 %s 的试卷题池：同类题只从题池里选，先在本机运行 qb exam pool --exam %s' % (exam, exam))
        self.priority_stars = self.sel.get('pool_priority_stars', 4)

    def _build_pools(self):
        by_topic, by_lesson = collections.defaultdict(list), collections.defaultdict(list)
        for r in self.idx:
            if not Q.usable(r['id']):
                continue
            topic = Q.topic_of(r['id'])[0]
            lid = Q.lesson_id_of(r['id'])
            if topic: by_topic[(lid, topic)].append(r['id'])
            if lid: by_lesson[lid].append(r['id'])
        return dict(topic=by_topic, lesson=by_lesson)

    def difficulty_order(self, band, code):
        order = ['基础', '中档', '较难']
        allowed = list(band['difficulties'])
        shift = self.cfg['error_codes'][code]['practice_difficulty_shift']
        if shift < 0:
            lo = order.index(allowed[0])
            if lo > 0 and order[lo - 1] not in allowed: allowed.insert(0, order[lo - 1])
            return allowed
        return allowed[::-1] if band['name'] == '拔尖段' and len(allowed) > 1 and False else allowed if band['name'] != '中档段' else ['中档', '基础']

    def received_ids(self, prof):
        """该生历次已发题：排除本考次上一轮 select/render 登记的 选题（重跑可复现），旧稿与其他考次的照旧排除。"""
        return {Q.canonical_id(r['id']) for r in prof['received'] if r.get('id') and not (r.get('exam') == self.exam and r.get('source') == '选题')}

    def pick(self, kind, target, prof, rng, cap, taken, log):
        """kind: mother | practice。返回 (id, reason) 或 (None, reason)。"""
        received = self.received_ids(prof) | taken
        usage = lambda iid: self.usage[(prof['klass'], iid)]
        prefixes = self.sel['mother_prefixes'] if kind == 'mother' else self.sel['practice_prefixes']
        topic, lid = target['topic'], target['lesson_id']
        rows = Q.index_by_id()
        stages, meta = [], {}
        exam_pool, priority_stars = getattr(self, 'exam_pool', None), getattr(self, 'priority_stars', 4)
        matching = getattr(self, 'matching', {})
        require_same_type = bool(matching.get('require_same_type', True))
        allow_cross_type = bool(matching.get('allow_cross_type', False))
        target_types = {_simple_type(t) for t in (target.get('types') or []) if t}
        target_items = list(target.get('items') or [])
        self.last_match = {}
        if exam_pool is not None:
            # 只从本次试卷题池里选：教师确认或高星的题优先，其余按匹配分；排除项已在 active_pool 里去掉。
            for item in target['items']:
                for c in exam_pool.get(item, []):
                    row = meta.setdefault(c['id'], dict(c, target_items=[]))
                    row.setdefault('target_items', []).append(item)
            # 建池后题库可能重抽或去重：只取现在仍可用的题。
            ordered = [i for i in meta if rows.get(i) and rows[i]['prefix'] in prefixes and Q.usable(i)]
            if require_same_type and not allow_cross_type and target_types:
                ordered = [i for i in ordered if _simple_type(meta[i].get('type') or rows[i].get('type')) in target_types]
            if matching.get('require_explicit_basis', True):
                ordered = [i for i in ordered if not meta[i].get('needs_review')
                           or meta[i].get('status') == 'confirmed' or meta[i].get('added_effective')]
            stages.append(('题池', ordered))
        else:
            if topic:
                same_topic = [i for i in self.pools['topic'].get((lid, topic), []) if rows[i]['prefix'] in prefixes]
                if require_same_type and not allow_cross_type and target_types:
                    same_topic = [i for i in same_topic if _simple_type(rows[i].get('type')) in target_types]
                stages.append(('同探究点', same_topic))
            if lid and (not topic or self.sel.get('allow_lesson_fallback', False)):
                same_lesson = [i for i in self.pools['lesson'].get(lid, []) if rows[i]['prefix'] in prefixes]
                if require_same_type and not allow_cross_type and target_types:
                    same_lesson = [i for i in same_lesson if _simple_type(rows[i].get('type')) in target_types]
                stages.append(('同课时', same_lesson))
        preferred = lambda i: meta.get(i, {}).get('status') == 'confirmed' or meta.get(i, {}).get('added_effective') or (meta.get(i, {}).get('stars') or 0) >= priority_stars
        bucket = lambda i: -(meta.get(i, {}).get('score') or 0) // 10
        diff_order = self.difficulty_order(target['band'], target['code']) if kind == 'practice' else None
        excluded = []
        for stage_name, cands in stages:
            cands = [i for i in cands if i not in received]
            if kind == 'practice' and self.sel.get('require_solution_for_teacher_version'):
                cands = [i for i in cands if rows[i]['has_answer'] or rows[i]['has_solution']]
            if not cands:
                continue
            tiers = [[i for i in cands if rows[i]['difficulty'] == d] for d in diff_order] if diff_order else [cands]
            tiers = [t for t in tiers if t] or [cands]
            for tier in tiers:
                tier = list(tier); rng.shuffle(tier)
                tier.sort(key=lambda i: (not preferred(i), usage(i), bucket(i)))
                for i in tier:
                    if usage(i) >= cap:
                        excluded.append((i, '同班已有 %d 人选中（上限 %d）' % (usage(i), cap))); continue
                    extra = ('，匹配分 %s%s' % (meta[i].get('score'), '，题池优先项' if preferred(i) else '')) if i in meta else ''
                    if i in meta:
                        origins = [x for x in meta[i].get('target_items', []) if x in target_items]
                        target_item = origins[0] if origins else (target_items[0] if target_items else None)
                        basis = meta[i].get('match_basis', 'legacy_topic')
                        match_reason = meta[i].get('match_reason', '历史题池未记录匹配依据；请重建题池后再判断')
                    else:
                        target_item = target_items[0] if target_items else None
                        basis = 'same_topic_same_type' if stage_name == '同探究点' else 'same_lesson'
                        match_reason = ('同探究点且同题型' if stage_name == '同探究点' else '同课时兜底')
                    self.last_match = {'target_item': target_item, 'match_basis': basis, 'match_reason': match_reason}
                    extra += '；' + match_reason
                    return i, '%s%s%s；本轮同班使用 %d 人' % (stage_name, ('，难度' + rows[i]['difficulty']) if diff_order else '', extra, usage(i))
        log.extend('  排除 %s：%s' % (i, why) for i, why in excluded[:6])
        return None, '匹配范围内无可用%s（已发过、无答案或已达同班人数上限）' % ('母题' if kind == 'mother' else '巩固题')

    def targets_for(self, prof, rec, exam):
        """梯度：按分数段只分析该段该看的难度（analyze 全计、half_weight 折半，其余不分析、不印进学生版）；
        失分点不足 min_targets 时才补 fallback_analyze 里的难度。配置没有 analyze 时沿用旧规则（只看压轴）。"""
        band = band_of(rec['score'], exam_total(exam))
        if getattr(self, 'measured', None) is None:
            self.measured = exam_measured(self.exam)
        analyze, half, fallback = band.get('analyze'), band.get('half_weight', []), band.get('fallback_analyze', [])
        groups = collections.OrderedDict()
        for l in rec['losses']:
            e = exam['_by_id'].get(l['item'], {})
            key = (l.get('lesson_id'), l['topic']) if l.get('topic') else ('item:' + l['item'])
            g = groups.setdefault(key, dict(topic=l.get('topic'), lesson_id=l.get('lesson_id'), items=[], types=[], difficulties=[], value=0.0, raw_value=0,
                                            codes=[], evidence=[], band=band, skipped=None, skipped_items=[], fallback=[]))
            lost = (l['full'] or 0) - (l['score'] or 0)
            difficulty, _ = item_difficulty(exam, l['item'], self.measured)
            if analyze is not None:
                factor = 1.0 if difficulty in analyze else 0.5 if difficulty in half else 0.0
                reason = '%s暂不分析%s题' % (band['name'], difficulty)
            else:
                factor, reason = 1.0, None
                if e.get('final') and band['skip_final_problems']:
                    factor, reason = 0.0, '基础段暂不攻压轴题'
                elif e.get('final') and band['name'] == '中档段':
                    factor = 0.5
            entry = dict(item=l['item'], difficulty=difficulty, lost=lost, code=l['code'], evidence=l.get('evidence', ''))
            if e.get('type') and e['type'] not in g['types']:
                g['types'].append(e['type'])
            if factor > 0:
                g['items'].append(l['item']); g['difficulties'].append(difficulty)
                g['raw_value'] += lost; g['value'] += lost * factor; g['codes'].append(l['code']); g['evidence'].append(entry['evidence'])
            else:
                g['skipped'] = reason; g['skipped_items'].append(entry)
                if difficulty in fallback:
                    g['fallback'].append(entry)
        order = {it['id']: n for n, it in enumerate(exam['items'])}
        first = lambda g: min(order.get(i, 99) for i in (g['items'] or [x['item'] for x in g['skipped_items']]))
        targets = sorted(groups.values(), key=lambda g: (-g['value'], first(g)))
        chosen = [g for g in targets if g['value'] > 0][:self.sel['max_targets']]
        need = min(band.get('min_targets', 0), self.sel['max_targets']) - len(chosen)
        if need > 0:
            extra = [g for g in targets if g['value'] <= 0 and g['fallback']]
            extra.sort(key=lambda g: (-sum(x['lost'] for x in g['fallback']), first(g)))
            for g in extra[:need]:
                for x in g['fallback']:
                    g['items'].append(x['item']); g['difficulties'].append(x['difficulty'])
                    e = exam['_by_id'].get(x['item'], {})
                    if e.get('type') and e['type'] not in g['types']:
                        g['types'].append(e['type'])
                    g['raw_value'] += x['lost']; g['value'] += x['lost']; g['codes'].append(x['code']); g['evidence'].append(x['evidence'])
                g['skipped_items'] = [x for x in g['skipped_items'] if x not in g['fallback']]
                g['note'] = '失分点不足 %d 个，补%s题' % (band['min_targets'], '/'.join(fallback))
                g['skipped'] = None
                chosen.append(g)
        for g in chosen:
            g['code'] = collections.Counter(g['codes']).most_common(1)[0][0]
        return chosen, [g for g in targets if g not in chosen]

    def run_student(self, prof, rec, exam, cap):
        rng = random.Random('%s-%s' % (self.exam, prof['sno'] or prof['name']))
        band = band_of(rec['score'], exam_total(exam))
        log = ['## %s（%s，%d 分，%s）' % (prof['name'], prof['klass'], rec['score'], band['name'])]
        targets, dropped = self.targets_for(prof, rec, exam)
        for g in dropped:
            names = g['topic'] or '/'.join(g['items'] or [x['item'] for x in g['skipped_items']])
            log.append('- 不列为目标：%s（%s）' % (names, g['skipped'] or ('超过 %d 个失分点' % self.sel['max_targets'] if g['value'] > 0 else '无失分')))
        for g in targets:
            if g.get('note'):
                log.append('- %s：%s' % (g['topic'] or '/'.join(g['items']), g['note']))
        codes = self.cfg['error_codes']
        back, taken = [], set()
        slots = self.cfg['layout']['back_items_max']
        plan = []
        for n, g in enumerate(targets, 1):
            need_mother = codes[g['code']]['mother'] and (g['band']['mother_first'] or g['code'] in ('A', 'F'))
            plan.append((n, g, 'mother' if need_mother else 'practice'))
        for n, g, first in plan:
            g['mother'], g['practice'] = None, []
        rounds = [[(n, g, first) for n, g, first in plan], [(n, g, 'practice' if first == 'mother' else 'mother') for n, g, first in plan]]
        for rnd in rounds:
            for n, g, kind in rnd:
                if len(back) >= slots:
                    break
                if kind == 'mother' and g['mother']:
                    continue
                if kind == 'practice' and len(g['practice']) >= self.sel.get('problems_per_target_practice', 1):
                    continue
                iid, why = self.pick(kind, g, prof, rng, cap, taken, log)
                if not iid and kind == 'mother':
                    if len(g['practice']) >= self.sel.get('problems_per_target_practice', 1):
                        continue
                    kind = 'practice'
                    iid, why2 = self.pick(kind, g, prof, rng, cap, taken, log)
                    why = '母题已被同班 %d 人以上选中或已发过，改配巩固题；%s' % (cap, why2)
                if not iid:
                    log.append('- 第 %d 点 %s：%s' % (n, kind, why)); continue
                taken.add(iid); self.usage[(prof['klass'], iid)] += 1
                match = dict(getattr(self, 'last_match', {}) or {})
                target_item = match.get('target_item')
                if target_item and target_item not in g['items']:
                    target_item = None
                if target_item is None and g['items']:
                    # 旧题池没有来源小问时保留明确的 legacy 映射，供 check 报覆盖缺口。
                    target_item = g['items'][0]
                if kind == 'mother': g['mother'] = iid
                else: g['practice'].append(iid)
                back.append(dict(id=iid, role=kind, target=n, item=target_item,
                                 subparts=[target_item] if target_item else [],
                                 match_basis=match.get('match_basis', 'legacy_topic'),
                                 match_reason=match.get('match_reason', '历史题池未记录匹配依据；请重建题池后再判断'),
                                 reason=why, source=Q.source_note(Q.get_item(iid)[0])))
                log.append('- 第 %d 点「%s」→ %s %s：%s' % (n, g['topic'] or '/'.join(g['items']), '母题' if kind == 'mother' else '巩固题', iid, why))
        front = []
        for n, g in enumerate(targets, 1):
            for i in g['items']:
                front.append(dict(item=i, target=n))
        front.sort(key=lambda f: [it['id'] for it in exam['items']].index(f['item']))
        covered = collections.defaultdict(set)
        for b in back:
            if b.get('item'):
                covered[b['target']].add(b['item'])
        for n, g in enumerate(targets, 1):
            missing = sorted(set(g['items']) - covered[n])
            if missing:
                log.append('- 第 %d 点未覆盖小问：%s（本轮没有对应练习题）' % (n, '、'.join(missing)))
        out = dict(schema='selection/v0.2', exam=self.exam, sno=prof['sno'], name=prof['name'], klass=prof['klass'], score=rec['score'], target_score=rec.get('target'), band=band['name'],
                   targets=[dict(n=n, topic=g['topic'], lesson_id=g['lesson_id'], items=g['items'], subparts=g['items'],
                                 covered_subparts=sorted(covered[n]), uncovered_subparts=sorted(set(g['items']) - covered[n]),
                                 types=g.get('types', []), difficulties=g.get('difficulties', []), value=round(g['value'], 1), raw_value=g['raw_value'], code=g['code'], evidence=[e for e in g['evidence'] if e], mother=g['mother'], practice=g['practice']) for n, g in enumerate(targets, 1)],
                   front=front, back=back, generated=TODAY)
        return out, log


def cmd_select(args):
    exam = load_exam(args.exam)
    profiles = [p for p in load_profiles().values() if any(e['exam'] == args.exam for e in p['exams'])]
    class_n = collections.Counter(p['klass'] for p in profiles)
    if args.klass:
        profiles = [p for p in profiles if p['klass'] == args.klass]
    if args.students:
        profiles = [p for p in profiles if p['sno'] in args.students or p['name'] in args.students]
    if not profiles:
        raise CliError(2, '没有含 %s 记录的学生档案；请先 qb student ingest' % args.exam)
    selector = Selector(args.exam)
    pending = sum(1 for p in profiles for e in p['exams'] if e['exam'] == args.exam for l in e['losses'] if l.get('code') == '?')
    if pending:
        OUT.warn('%d 条失分错因待确认（?）：选题按“没有思路”处理，教师版注明待确认' % pending)
    out_dir = os.path.join(Q.path('profiles'), args.exam, '选题'); os.makedirs(out_dir, exist_ok=True)
    logs = ['# %s 选题日志（%s）' % (args.exam, TODAY), '', '规则：按分数段（%s）只分析该段该看的失分题，失分点按可回收分值排序取前 %d 个；%s；母题来自导学案，巩固题来自练习册/备用题库/教师备用习题/测评卷等，难度按分数段；排除该生历次已发题；同班同一题不超过 %.0f%% 的学生。' % (
        '按占试卷总分比例' if exam_total(exam) else '试卷总分未登记，按原始分', selector.sel['max_targets'],
        '同类题只从本次试卷题池里选，教师确认或高星的题优先' if selector.exam_pool is not None else '同类题按同探究点从全库选', selector.sel['class_share_cap'] * 100),
        '匹配口径：默认同探究点且同题型；跨题型或仅同小节相似的候选只作需复核建议。每道练习记录对应小问、match_basis 与 match_reason。', '']
    # 分数低的先选（他们可选范围最窄）
    profiles.sort(key=lambda p: next(e['score'] for e in p['exams'] if e['exam'] == args.exam))
    redo_rows, names = [], []
    for prof in profiles:
        rec = next(e for e in prof['exams'] if e['exam'] == args.exam)
        cap = class_cap(class_n[prof['klass']])
        sel, log = selector.run_student(prof, rec, exam, cap)
        json.dump(sel, open(os.path.join(out_dir, '%s_%s.json' % (prof['sno'] or 'nosno', prof['name'])), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        logs += log + ['']
        names.append(prof['name'])
        for b in sel['back']:
            redo_rows.append([prof['sno'] or '', prof['name'], b['id'], '', ''])
    log_path = os.path.join(Q.path('profiles'), args.exam, '选题日志.md')
    open(log_path, 'w', encoding='utf-8').write('\n'.join(logs) + '\n')
    # Keep one auditable, machine-readable list beside the per-student files.
    # The per-target items are the original exam subquestions; `reason` is the
    # exact selection explanation used in the markdown log.
    selection_manifest = {'schema': 'selection-manifest/v1', 'exam': args.exam, 'generated': TODAY,
                          'selections': [], 'verification': None}
    for sp in sorted(glob.glob(os.path.join(out_dir, '*.json'))):
        sel = json.load(open(sp, encoding='utf-8'))
        targets = {t['n']: t for t in sel.get('targets', [])}
        refs = []
        for b in sel.get('back', []):
            ref = b['id'] + (':' + b['sub'] if b.get('sub') else '')
            target_items = b.get('subparts') or (targets.get(b.get('target')) or {}).get('items', [])
            pool_candidates = [c for item in target_items for c in (selector.exam_pool or {}).get(item, []) if c.get('id') == b['id']]
            state = {'active': bool(pool_candidates) if selector.exam_pool is not None else not Q.is_deleted(b['id']),
                     'usable': Q.usable(b['id'])}
            if pool_candidates:
                state.update({k: pool_candidates[0].get(k) for k in ('layer', 'status', 'match_basis', 'match_reason')})
            refs.append({'ref': ref, 'id': b['id'], 'sub': b.get('sub'), 'role': b.get('role'),
                         'target': b.get('target'), 'target_items': target_items,
                         'match_basis': b.get('match_basis', 'legacy_topic'),
                         'match_reason': b.get('match_reason', '历史题池未记录匹配依据；请重建题池后再判断'),
                         'reason': b.get('reason', ''), 'source': b.get('source'),
                         'content_review': {'source_checked': False, 'math_checked': False}, **state})
        selection_manifest['selections'].append({'sno': sel.get('sno'), 'name': sel.get('name'),
                                                 'klass': sel.get('klass'), 'targets': sel.get('targets', []),
                                                 'front': sel.get('front', []), 'refs': refs})
    manifest_path = os.path.join(Q.path('profiles'), args.exam, '选题清单.json')
    with open(manifest_path, 'w', encoding='utf-8') as f:
        json.dump(selection_manifest, f, ensure_ascii=False, indent=1)
    redo_path = os.path.join(Q.path('profiles'), args.exam, '重做记录_模板.csv')
    with open(redo_path, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f); w.writerow(['学号', '姓名', '题目ID', '结果(对/错/未做)', '备注']); w.writerows(redo_rows)
    scope_path = os.path.join(Q.path('profiles'), args.exam, '选题范围.json')
    with open(scope_path, 'w', encoding='utf-8') as f:
        json.dump({'exam': args.exam, 'students': sorted(p['sno'] or p['name'] for p in profiles)}, f, ensure_ascii=False, indent=1)
    OUT.out('已为 %d 位学生选题 → %s；日志 选题日志.md；重做记录_模板.csv' % (len(profiles), out_dir))
    return {'exam': args.exam, 'count': len(profiles), 'students': names, 'out_dir': out_dir, 'log': log_path,
            'manifest': manifest_path, 'redo_template': redo_path, 'scope': scope_path}


# ---------------- redo ----------------
def cmd_redo(args):
    profiles = load_profiles()
    path = resolve_private_file(args.file)
    if not os.path.exists(path):
        raise CliError(2, '找不到重做记录：%s' % args.file)
    rows = list(csv.DictReader(open(path, encoding='utf-8')))
    n, missing = 0, []
    for r in rows:
        res = (r.get('结果(对/错/未做)') or r.get('结果') or '').strip()
        if res not in ('对', '错', '未做'):
            continue
        key = r['学号'].strip() or r['姓名'].strip()
        prof = profiles.get(key)
        if not prof:
            missing.append(key); OUT.warn('找不到档案：%s' % key); continue
        iid = r['题目ID'].strip()
        hit = next((x for x in prof['received'] if x['exam'] == args.exam and x.get('id') == iid), None)
        if not hit:
            hit = dict(exam=args.exam, id=iid, sub=None, role='practice', source='重做记录', verified=True, redo=None)
            prof['received'].append(hit)
        hit['redo'] = res; hit['redo_date'] = TODAY; hit['redo_note'] = (r.get('备注') or '').strip() or None
        compute_mastery(prof); n += 1
    if not getattr(args, 'dry_run', False):
        for prof in profiles.values():
            save_profile(prof)
    OUT.out('%s已录入重做结果 %d 条' % ('（dry-run）' if getattr(args, 'dry_run', False) else '', n))
    return {'exam': args.exam, 'recorded': n, 'missing_profiles': missing, 'dry_run': bool(getattr(args, 'dry_run', False))}


def register_received(exam_name, students):
    """render 成功后调用：仅登记指定学生实际印出的题。"""
    profiles = load_profiles()
    sel_dir = os.path.join(Q.path('profiles'), exam_name, '选题')
    n = 0
    for sp in glob.glob(os.path.join(sel_dir, '*.json')):
        sel = json.load(open(sp, encoding='utf-8'))
        if (sel['sno'] or sel['name']) not in students:
            continue
        prof = profiles.get(sel['sno'] or sel['name'])
        if not prof:
            continue
        printed = sel.get('back_rendered', sel['back'])
        printed_keys = {(b['id'], b.get('sub')) for b in printed}
        previous = {}
        for r in prof['received']:
            if r['exam'] == exam_name and r.get('source') in ('选题', '重做记录'):
                key = r['id'], r.get('sub')
                old = previous.get(key)
                fields = ('redo', 'redo_date', 'redo_note')
                if old is None or (any(r.get(f) for f in fields) and
                    (not any(old.get(f) for f in fields) or (r.get('redo_date') or '') >= (old.get('redo_date') or ''))):
                    previous[key] = r
        keep = []
        for r in prof['received']:
            if r['exam'] == exam_name and r.get('source') in ('选题', '重做记录'):
                if (r['id'], r.get('sub')) in printed_keys:
                    continue
                if r.get('source') == '选题':
                    if r.get('redo') is not None or r.get('redo_date') or r.get('redo_note'):
                        keep.append(dict(r, source='重做记录'))
                    continue
            keep.append(r)
        for b in printed:
            record = dict(previous.get((b['id'], b.get('sub'))) or dict(redo=None, date=TODAY))
            record.update(exam=exam_name, id=b['id'], sub=b.get('sub'), role=b['role'], source='选题', verified=True)
            keep.append(record); n += 1
        prof['received'] = keep
        save_profile(prof)
    return n


# ---------------- report ----------------
def cmd_report(args):
    from qbank.compile import compile_tex
    exam = load_exam(args.exam)
    scope = selection_scope(args.exam)
    all_profiles = [p for p in load_profiles().values() if scope is None or (p['sno'] or p['name']) in scope]
    profiles = [p for p in all_profiles if any(e['exam'] == args.exam for e in p['exams'])]
    if scope is not None and scope - {p['sno'] or p['name'] for p in profiles}:
        raise CliError(2, '本轮选题范围内有学生缺少该考次档案，请先核对档案与范围')
    if not profiles:
        raise CliError(2, '没有含 %s 记录的学生档案；请先 qb student ingest' % args.exam)
    out_dir = os.path.join(Q.path('profiles'), args.exam); os.makedirs(out_dir, exist_ok=True)
    codes = Q.config()['error_codes']
    from qbank import exam_pool
    per_item = collections.OrderedDict((it['id'], dict(label=it['label'], topic=it['topic'], n=0, lost=0, codes=collections.Counter()))
                                       for it in exam['items'] if not exam_pool.is_container(it))
    per_topic = collections.defaultdict(lambda: dict(n=set(), lost=0))
    bands = collections.Counter()
    for p in profiles:
        rec = next(e for e in p['exams'] if e['exam'] == args.exam); bands[band_of(rec['score'], exam_total(exam))['name']] += 1
        for l in rec['losses']:
            d = per_item[l['item']]; d['n'] += 1; lost = (l['full'] or 0) - (l['score'] or 0); d['lost'] += lost; d['codes'][l['code']] += 1
            if l.get('topic'):
                key = l.get('lesson_id'), l['topic']
                per_topic[key]['n'].add(p['sno'] or p['name']); per_topic[key]['lost'] += lost
    L = [r'\documentclass[UTF8,a4paper,zihao=5]{ctexart}', r'\xeCJKsetup{CJKmath=true}', r'\usepackage[margin=1.6cm]{geometry}', r'\usepackage{amsmath,amssymb,booktabs,tabularx}', r'\setlength{\parindent}{0pt}', r'\begin{document}',
         r'\begin{center}{\Large\heiti\bfseries %s 班级学情总览}\\[0.3em]{\small 数据范围：已录入失分记录的 %d 位学生（%s）；不是全班成绩统计。生成日期 %s}\end{center}' % (exam['exam'], len(profiles), '、'.join('%s %d 人' % kv for kv in sorted(collections.Counter(p['klass'] for p in profiles).items())), TODAY),
         r'\section*{一、原卷题目失分情况}', r'\begin{tabularx}{\textwidth}{l X c c l}\toprule 题号 & 探究点 & 失分人数 & 合计失分 & 错因分布 \\ \midrule']
    for iid, d in per_item.items():
        L.append(r'%s & %s & %d & %d & %s \\' % (d['label'], esc(d['topic'] or ''), d['n'], d['lost'], ' '.join('%s%d' % kv for kv in d['codes'].most_common())))
    L += [r'\bottomrule\end{tabularx}', r'\medskip 错因代码：' + '；'.join('%s %s' % (k, v['label']) for k, v in codes.items()) + '。',
          r'\section*{二、建议讲评顺序（按合计失分）}', r'\begin{enumerate}']
    for (lesson_id, topic), d in sorted(per_topic.items(), key=lambda kv: -kv[1]['lost']):
        v = vocab_topic(topic, lesson_id)
        L.append(r'\item %s：%d 人失分，合计 %d 分。%s' % (esc(topic_label(topic, lesson_id)), len(d['n']), d['lost'], ('通法：' + text_math('；'.join(v['methods'][:2]))) if v and v.get('methods') else ''))
    L += [r'\end{enumerate}', r'\section*{三、分数段}', '、'.join('%s %d 人' % kv for kv in sorted(bands.items())) + '。',
          r'\section*{四、各学生失分点}', r'\begin{tabularx}{\textwidth}{l c c X}\toprule 姓名 & 班级 & 得分 & 失分点（探究点） \\ \midrule']
    for p in sorted(profiles, key=lambda p: (p['klass'], -next(e['score'] for e in p['exams'] if e['exam'] == args.exam))):
        rec = next(e for e in p['exams'] if e['exam'] == args.exam)
        topics = list(dict.fromkeys(topic_label(l['topic'], l.get('lesson_id')) if l.get('topic') else l['item'] for l in rec['losses']))
        L.append(r'%s & %s & %d & %s \\' % (p['name'], p['klass'], rec['score'], esc('；'.join(topics))))
    L += [r'\bottomrule\end{tabularx}', r'\end{document}']
    tex = os.path.join(out_dir, '班级学情总览_%s.tex' % args.exam); open(tex, 'w', encoding='utf-8').write('\n'.join(L))
    pages, errs = compile_tex(tex)
    OUT.out('班级学情总览：%s 页 %s' % (pages, errs or ''))
    # 学生成长表：有成长档案（qb student build）的学生全部列出；能力难度 L 与进步判定见 growth 段
    grown = [p for p in all_profiles if p.get('growth')]
    table_profiles = profiles if scope is not None else grown or profiles
    note = ('能力难度 L：该生预期拿一半分的难度值（难度值 = 1 − 全体得分率，越大越难），± 为分半误差；进步 = 近几次平均 L 对之前几次，'
            '误差 2 倍以上才判“明显”。掌握状态由最近三次考试/重做加权（考试 1.0、重做 0.6），有逐题得分的考次含答对的题。') if grown else \
        '掌握状态由最近三次考试/重做加权得到（考试 1.0、重做 0.6）；目前只记录失分过的探究点。'
    G = [r'\documentclass[UTF8,a4paper,zihao=5]{ctexart}', r'\xeCJKsetup{CJKmath=true}', r'\usepackage[margin=1.5cm]{geometry}', r'\usepackage{booktabs,tabularx,longtable}', r'\setlength{\parindent}{0pt}', r'\begin{document}\zihao{-5}',
         r'\begin{center}{\Large\heiti\bfseries 学生成长表（截至 %s）}\\[0.2em]{\small %s生成日期 %s}\end{center}' % (exam['exam'], esc(note), TODAY),
         r'\begin{longtable}{l l l c l}\toprule 姓名 & 探究点 & 状态 & 分值 & 历史 \\ \midrule \endhead']
    for p in sorted(table_profiles, key=lambda p: (p.get('klass') or '', p.get('name') or '')):
        g = p.get('growth')
        if g:
            pr = g['progress']
            hist = '；'.join('%s %s' % (h['exam'], '超出量程' if h['L'] is None or h.get('flag') else '%.2f±%.2f' % (h['L'], h['se'] or 0)) for h in pr.get('history', []))
            last = g['exams'][-1]
            prog = pr['verdict'] if pr.get('delta') is None else '%s（ΔL %+.2f%s）' % (pr['verdict'], pr['delta'], '' if pr.get('rate') is None else '，进步率 %+.0f%%' % (100 * pr['rate']))
            G.append(r'\multicolumn{5}{p{17.4cm}}{\textbf{%s}（%s）\quad L：%s\quad %s\quad 该拿没拿 %s 分} \\' % (
                esc(p['name']), esc(p.get('klass') or ''), esc(hist), esc(prog), ('%g' % last['easy_loss']['points'])))
        first = not g
        if first and not p['mastery']:
            G.append(r'%s & 暂无探究点记录 & & & \\' % esc(p['name']))
        for topic, m in sorted(p['mastery'].items(), key=lambda kv: kv[1]['score']):
            G.append(r'%s & %s & %s & %.2f & %s \\' % (p['name'] if first else '', esc(topic), m['state'], m['score'], esc(' → '.join('%s %.2f' % (h['src'], h['ratio']) for h in m['history'][-3:]))))
            first = False
        G.append(r'\midrule')
    G += [r'\bottomrule\end{longtable}', r'\end{document}']
    tex2 = os.path.join(out_dir, '学生成长表_%s.tex' % args.exam); open(tex2, 'w', encoding='utf-8').write('\n'.join(G))
    pages2, errs2 = compile_tex(tex2)
    OUT.out('学生成长表：%s 页 %s' % (pages2, errs2 or ''))
    for t in (tex, tex2):
        for ext in ('.aux', '.log', '.out'):
            try: os.remove(t[:-4] + ext)
            except OSError: pass
    data = {'exam': args.exam, 'students': len(profiles), 'overview': {'tex': tex, 'pages': pages, 'errors': errs}, 'growth': {'tex': tex2, 'pages': pages2, 'errors': errs2}}
    if pages is None or pages2 is None:
        raise CliError(1, '报表编译失败：%s' % (errs or errs2), data)
    return data


# ---------------- check ----------------
def cmd_check(args):
    cfg = Q.config()
    sel_dir = os.path.join(Q.path('profiles'), args.exam, '选题')
    sels = [json.load(open(p, encoding='utf-8')) for p in sorted(glob.glob(os.path.join(sel_dir, '*.json')))]
    if not sels:
        raise CliError(2, '没有选题结果：%s（先 qb select）' % sel_dir)
    failures = []
    manifest_path = os.path.join(Q.path('profiles'), args.exam, '选题清单.json')
    selection_manifest = None
    if not os.path.exists(manifest_path):
        OUT.warn('缺少选题清单.json；旧选题仍按逐人结果核验，重跑 qb select 可补齐导出清单')
    else:
        try:
            with open(manifest_path, encoding='utf-8') as f:
                selection_manifest = json.load(f)
            if selection_manifest.get('schema') != 'selection-manifest/v1':
                raise ValueError('schema')
        except (OSError, ValueError, AttributeError, TypeError):
            OUT.warn('选题清单.json 无法读取或 schema 不正确；旧选题仍按逐人结果核验')
            selection_manifest = None
    profiles = load_profiles()
    enrolled = {k: p for k, p in profiles.items() if any(e['exam'] == args.exam for e in p['exams'])}
    scope = selection_scope(args.exam)
    if scope is not None:
        sels = [s for s in sels if (s['sno'] or s['name']) in scope]
    selected = collections.Counter(s['sno'] or s['name'] for s in sels)
    expected_students = set(enrolled) if scope is None else scope
    if not expected_students:
        failures.append('选题范围为空，无法验收')
    missing_selections = [enrolled[k]['name'] if k in enrolled else k for k in sorted(expected_students - set(selected))]
    missing_profiles = [s['name'] for s in sels if (s['sno'] or s['name']) not in enrolled]
    if missing_selections:
        failures.append('本考次学生缺少选题结果：%s' % missing_selections)
    if missing_profiles:
        failures.append('选题结果没有对应的本考次学生档案：%s' % missing_profiles)
    if any(n > 1 for n in selected.values()):
        failures.append('同一学生存在重复选题结果')
    # PDF 目前按姓名命名，同名会覆盖；不能把一份文件算作两位学生的交付。
    if len({s['name'] for s in sels}) != len(sels):
        failures.append('选题学生姓名重复，无法逐人核对按姓名命名的 PDF')
    ids = [i for s in sels for i in dict.fromkeys(b['id'] for b in s['back'] + s.get('back_rendered', []))]
    ok, warn, missing = Q.validate_ids(ids)
    OUT.out('选题引用 %d 条：存在且可用 %d，有警告 %d，不存在 %d %s' % (len(ids), len(ok), len(warn), len(missing), missing or ''))
    if missing:
        failures.append('选题引用了不存在的题目 ID：%s' % missing)
    if warn:
        failures.append('选题引用了不可用的题目 ID：%s' % warn)
    from qbank import exam_pool
    try:
        active_candidates = exam_pool.active_pool(args.exam)
    except CliError:
        active_candidates = None
    manifest_state = {'present': selection_manifest is not None, 'mismatches': [], 'stale': [], 'content_unreviewed': []}
    if selection_manifest is not None:
        by_student = {(r.get('sno') or r.get('name')): r for r in selection_manifest.get('selections', [])}
        for sel in sels:
            key = sel.get('sno') or sel.get('name')
            row = by_student.get(key)
            refs = [b['id'] + (':' + b['sub'] if b.get('sub') else '') for b in sel.get('back', [])]
            if row is None or refs != [r.get('ref') for r in row.get('refs', [])]:
                manifest_state['mismatches'].append(key)
                continue
            for ref in row.get('refs', []):
                review = ref.get('content_review') or {}
                if review.get('source_checked') is not True or review.get('math_checked') is not True:
                    manifest_state['content_unreviewed'].append(ref.get('ref'))
                try:
                    current = {'active': not Q.is_deleted(ref['id']), 'usable': Q.usable(ref['id'])}
                    if active_candidates is not None:
                        target_items = ref.get('target_items') or []
                        current['active'] = any(any(c.get('id') == ref['id'] for c in active_candidates.get(item, []))
                                                for item in target_items)
                except CliError:
                    current = {'active': False, 'usable': False}
                if ref.get('active') is not current['active'] or ref.get('usable') is not current['usable'] or not all(current.values()):
                    manifest_state['stale'].append(ref.get('ref'))
        if manifest_state['mismatches']:
            failures.append('选题清单与逐人选题结果不一致：%d 份' % len(manifest_state['mismatches']))
        if manifest_state['stale']:
            failures.append('选题清单中的题目状态已变化，请重新选题并重导：%d 条' % len(manifest_state['stale']))
        if manifest_state['content_unreviewed']:
            OUT.warn('选题清单仍有 %d 条题目未完成来源/数学核验；正式套主题时需 reviewed=true' % len(manifest_state['content_unreviewed']))
    topic_mismatches = []
    coverage_gaps = []
    for s in sels:
        if 'back_rendered' not in s:
            failures.append('%s 缺少本轮学生版渲染记录（先 qb render）' % s['name'])
        if not {b['id'] for b in s.get('back_rendered', [])} <= {b['id'] for b in s['back']}:
            failures.append('%s 实际印出的同类题不属于选题结果' % s['name'])
        if not s.get('back_rendered', s['back']):
            failures.append('%s 没有印出的同类题，请核对题池和班级人数门槛' % s['name'])
        if not cfg['selection'].get('allow_lesson_fallback', False):
            targets = {t['n']: t for t in s.get('targets', [])}
            for b in s['back']:
                target = targets.get(b.get('target'))
                if target is None or (target.get('topic') and
                        (Q.lesson_id_of(b['id']), Q.topic_of(b['id'])[0]) !=
                        (target.get('lesson_id'), target['topic'])):
                    topic_mismatches.append({'student': s['name'], 'id': b['id'], 'target': b.get('target')})
        if s.get('schema') == 'selection/v0.2':
            for t in s.get('targets', []):
                for part in t.get('uncovered_subparts', []):
                    coverage_gaps.append({'student': s['name'], 'target': t.get('n'), 'subpart': part,
                                          'reason': '本轮没有对应的练习题'})
            for b in s.get('back', []):
                target = next((t for t in s.get('targets', []) if t.get('n') == b.get('target')), None)
                if target and b.get('item') not in set(target.get('subparts') or target.get('items') or []):
                    coverage_gaps.append({'student': s['name'], 'target': b.get('target'), 'subpart': b.get('item'),
                                          'reason': '选题记录的小问不属于该失分点'})
    if topic_mismatches:
        failures.append('同类题与失分点探究点不一致或缺少目标：%d 条' % len(topic_mismatches))
    # 同类题必须来自本次试卷题池；按分数段不该分析的难度（如基础段的较难、压轴题）不能成为失分点。
    pool = active_candidates
    pool_violations, gradient_violations = [], []
    if pool is not None:
        for s in sels:
            targets = {t['n']: t for t in s.get('targets', [])}
            for b in s['back']:
                allowed = {c['id'] for item in (targets.get(b.get('target')) or {}).get('items', []) for c in pool.get(item, [])}
                if b['id'] not in allowed:
                    pool_violations.append({'student': s['name'], 'id': b['id'], 'target': b.get('target')})
    if pool_violations:
        failures.append('同类题不在本次试卷题池里：%d 条' % len(pool_violations))
    if coverage_gaps:
        OUT.warn('小问覆盖缺口 %d 条（已写入核对结果，需按小问补题或如实交付）' % len(coverage_gaps))
    try:
        exam = load_exam(args.exam)
    except CliError:
        exam = None
    if exam is not None:
        measured, total = exam_measured(args.exam), exam_total(exam)
        for s in sels:
            if s.get('score') is None:
                continue
            band = band_of(s['score'], total)
            if band.get('analyze') is None:
                continue
            allowed = set(band['analyze']) | set(band.get('half_weight', [])) | set(band.get('fallback_analyze', []))
            for t in s.get('targets', []):
                for i in t.get('items', []):
                    difficulty = item_difficulty(exam, i, measured)[0]
                    if difficulty not in allowed:
                        gradient_violations.append({'student': s['name'], 'band': band['name'], 'item': i, 'difficulty': difficulty})
    if gradient_violations:
        failures.append('失分点超出分数段该分析的难度：%d 条' % len(gradient_violations))
    min_avg = cfg.get('check', {}).get('min_pair_distinct_avg', 0.75)
    by_class = collections.defaultdict(list)
    for s in sels:
        by_class[s['klass']].append(set(b['id'] for b in s.get('back_rendered', s['back'])))
    classes = {}
    for k, sets in by_class.items():
        pairs, distinct = 0, []
        for i in range(len(sets)):
            for j in range(i + 1, len(sets)):
                a, b = sets[i], sets[j]
                if not a or not b: continue
                pairs += 1; distinct.append(1 - len(a & b) / max(len(a), len(b)))
        usage = collections.Counter(i for s in sets for i in s)
        d_min = min(distinct) if distinct else 1
        d_avg = sum(distinct) / len(distinct) if distinct else 1
        max_usage = max(usage.values()) if usage else 0
        class_size = sum(p['klass'] == k for p in enrolled.values())
        cap = class_cap(class_size)
        OUT.out('%s：%d 人，两两不同题占比 最低 %.2f / 平均 %.2f；单题最多被 %d 人选中（上限 %d）；同类题总数 %d，不同题 %d' % (k, len(sets), d_min, d_avg, max_usage, cap, sum(usage.values()), len(usage)))
        classes[k] = dict(students=len(sets), class_students=class_size, pairs=pairs, distinct_min=round(d_min, 3), distinct_avg=round(d_avg, 3), max_usage=max_usage, cap=cap, total=sum(usage.values()), distinct_items=len(usage))
        if cap < 1:
            failures.append('%s 仅录入 %d 人，按 %.0f%% 单题人数上限为 0，无法完成同类题分配' % (k, class_size, cfg['selection']['class_share_cap'] * 100))
        if d_avg < min_avg:
            failures.append('%s 两两不同题占比平均 %.2f 低于 %.2f' % (k, d_avg, min_avg))
        if max_usage > cap:
            failures.append('%s 单题被 %d 人选中，超过上限 %d' % (k, max_usage, cap))
    out_dir = os.path.join(Q.path('profiles'), args.exam, '输出')
    pdfs = glob.glob(os.path.join(out_dir, '*.pdf'))
    need = cfg['layout']['pages_required']
    from qbank.compile import page_count
    expected = {'%s试卷分析_%s_学生练习版.pdf' % (args.exam, s['name']) for s in sels}
    expected_teacher = {'%s试卷分析_%s_教师解析版.pdf' % (args.exam, s['name']) for s in sels}
    st = [p for p in pdfs if os.path.basename(p) in expected]
    te = [p for p in pdfs if os.path.basename(p) in expected_teacher]
    absent = sorted(expected - {os.path.basename(p) for p in st})
    bad, unreadable, tp = [], [], collections.Counter()
    for p in st + te:
        try:
            pages = page_count(p)
        except (OSError, ValueError, RuntimeError):
            unreadable.append(os.path.basename(p))
            continue
        if p in st and pages != need:
            bad.append(os.path.basename(p))
        if p in te:
            tp[pages] += 1
    OUT.out('学生版 PDF %d/%d 份，缺失 %d，非 %d 页 %d；教师版 PDF %d 份，页数分布 %s' % (len(st), len(sels), len(absent), need, len(bad), len(te), dict(tp)))
    pdf_info = {'student': len(st), 'student_expected': len(sels), 'student_missing': absent, 'student_bad': bad, 'unreadable': unreadable, 'teacher': len(te), 'teacher_pages': {str(k): v for k, v in sorted(tp.items())}}
    if absent:
        failures.append('缺少学生版 PDF（先 qb render）：%s' % absent)
    if bad:
        failures.append('学生版 PDF 非 %d 页：%s' % (need, bad))
    if unreadable:
        failures.append('PDF 无法读取：%s' % unreadable)
    # 重复：与该生历史已发题
    rep = 0
    for s in sels:
        prof = profiles.get(s['sno'] or s['name'])
        if not prof:
            continue
        old = {Q.canonical_id(r['id']) for r in prof['received'] if r.get('id') and not (r.get('exam') == args.exam and r.get('source') == '选题')}
        rep += len(old & {Q.canonical_id(b['id']) for b in s.get('back_rendered', s['back'])})
    OUT.out('与历史已发题重复：%d 处' % rep)
    if rep:
        failures.append('与历史已发题重复 %d 处' % rep)
    data = {'exam': args.exam, 'selections': len(sels), 'missing_selections': missing_selections, 'missing_profiles': missing_profiles, 'refs': {'total': len(ids), 'ok': len(ok), 'warning': warn, 'missing': missing}, 'selection_manifest': manifest_state, 'topic_mismatches': topic_mismatches, 'coverage_gaps': coverage_gaps,
            'pool_checked': pool is not None, 'pool_violations': pool_violations, 'gradient_violations': gradient_violations,
            'classes': classes, 'pdfs': pdf_info, 'repeats': rep, 'passed': not failures, 'failures': failures, 'checked_at': datetime.datetime.now().isoformat(timespec='seconds')}
    OUT.out('核对%s' % ('通过' if not failures else '未通过：' + '；'.join(failures)))
    result = os.path.join(Q.path('profiles'), args.exam, '核对结果.json')
    if os.path.isdir(os.path.dirname(result)):
        with open(result, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        if selection_manifest is not None:
            selection_manifest['verification'] = {'passed': not failures, 'checked_at': data['checked_at'],
                                                  'refs': data['refs'], 'selection_manifest': manifest_state,
                                                  'failures': failures}
            with open(manifest_path, 'w', encoding='utf-8') as f:
                json.dump(selection_manifest, f, ensure_ascii=False, indent=1)
    if failures:
        raise CliError(1, '核对未通过：' + '；'.join(failures), data)
    return data
