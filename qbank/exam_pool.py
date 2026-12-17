"""exam_pool.py — 试卷级同类题池、评分卡与公开导出（考试/<考次>/）。

    python3 qb exam list                                   考次与进度（公开根；有私有根时补充私有进度）
    python3 qb exam show --exam 周考02                      试卷题、评分卡、题池（已合并教师决定）与匿名统计
    python3 qb exam edit --exam 周考02 --item q05 --lesson-id dx-1.4.2 --topic … [--difficulty 基础] [--by teacher]
                                                        或 --unmatched：词表里没有合适的探究点，题池改用题干相似度兜底（与 --lesson-id/--topic 互斥）
    python3 qb exam edit --exam 周考02 --full-total 100     试卷级字段：总分、日期、范围
    python3 qb exam pool --exam 周考02 [--dry-run]          建同类题池并发布 试卷.json / 题池.json（保留决定与统计）
    python3 qb exam pool-all [--dry-run]                   重建所有已有考次的题池（保留决定）
    python3 qb exam decide --exam 周考02 --item q05 --id lx-… --action confirm|exclude|reset|star [--stars 4]
    python3 qb exam decide --exam 周考02 --batch 决定.json  批量决定：{"decisions":[{item,id,action,…}]}，逐条返回

私有根的 考卷/<考次>/考卷.json 是工作副本；公开根 考试/（环境变量 QB_EXAM_ROOT 可覆盖）只放按字段白名单导出的
试卷题、自动生成的题池、题池决定和匿名统计，不含姓名、学号或个人成绩。list / show / decide 只依赖公开根，
服务器上也能运行。题池只收可用题：第一层是同探究点的全部可用题；第二层是题干相似、但探究点未标或
不同的候选，教师确认后才进池，并同时写一条教师标注。不用不同探究点凑数，第一层不足 min_pool 道的题标为缺题。

决定契约 exam-pool-decisions/v0.2（docs/2026-10-01-题池人工调整与教师录入方案.md §2.1）：
每条目支持 added（手动挂载标记，独立维度）与 teacher / agent_review 双字段；v0.1 旧条目
（无 by 的扁平 {status,stars,at}）读取时视为 teacher，再次写入获得新内容时升级为双字段。
教师决定经 CLI/网页只写 teacher；AI 意见经 MCP 只写 agent_review（必填 reason 与高/中/低
confidence），教师字段不可被 agent 覆盖。生效值：teacher 优先；否则 agent_review 按 §2.3 生效
（低置信永远仅建议；第二层 AI 确认永不生效；其余受 review.agent_pool_decisions_accepted 开关）。
写入都经 apply_decisions：批量逐条校验、逐条返回、部分成功，题池决定.json.lock（fcntl）包住
“读取→逐条检查→原子写”，跨 CLI/MCP/网页共用。出卷过期指纹见 pool_fingerprint / pool_stale（§4.3）。
"""
import collections, contextlib, datetime, fcntl, glob, hashlib, json, math, os, re, shutil, stat, tempfile

from qbank import bank as Q
from qbank import exam_feedback as F
from qbank.envelope import CliError, OUT

DIFFICULTIES = ('基础', '中档', '较难', '压轴')
SAFE_EXAM = re.compile(r'^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_.-]{0,59}$')
PAPER_FIELDS = ('exam', 'date', 'scope', 'full_total', 'note', 'source', 'pool_confirmed_only')
ITEM_FIELDS = ('id', 'label', 'type', 'full', 'final', 'parent', 'container', 'children', 'part_group', 'subpart_key', 'lesson_id', 'topic', 'topic_by', 'topic_state', 'stem_latex', 'part_latex',
               'answer_latex', 'solution_latex', 'full_note', 'difficulty_est', 'difficulty_by')
LATEX_FIELDS = ('stem_latex', 'part_latex', 'answer_latex', 'solution_latex')
GRAPHICS = re.compile(r'\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}')
PAPER_SCHEMA, POOL_SCHEMA, DECISION_SCHEMA = 'exam-public/v0.1', 'exam-pool/v0.1', 'exam-pool-decisions/v0.2'
DECISION_SCHEMA_LEGACY = 'exam-pool-decisions/v0.1'
WRITER_FIELD = {'teacher': 'teacher', 'agent': 'agent_review'}
DECIDE_ACTIONS = ('confirm', 'exclude', 'star', 'reset', 'add', 'unadd')
DECIDE_FORGET = ('reset-all',)
DECIDE_DIRECTIVES = ('exclude-all', 'exclude-below')
DECIDE_FIELDS = {'item', 'id', 'action', 'stars', 'reason', 'confidence', 'relabel', 'below', 'resolve', 'review_revision'}


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def cfg():
    return Q.config().get('exam', {})


def safe_exam(value):
    if not isinstance(value, str) or not SAFE_EXAM.fullmatch(value) or value in ('.', '..'):
        raise CliError(2, '考次名须以字母、数字或汉字开头，只含字母、数字、汉字和 _ . -，最长 60 个字符：%r' % value)
    return value


# ---------------- 公开根 ----------------
def public_root():
    override = os.environ.get('QB_EXAM_ROOT')
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.normpath(os.path.join(Q.ROOT, Q.config()['paths'].get('exam_public', '考试')))


def public_dir(exam):
    return os.path.join(public_root(), safe_exam(exam))


def _inside(path, root):
    return bool(root) and os.path.commonpath((os.path.realpath(path), os.path.realpath(root))) == os.path.realpath(root)


def _atomic(path, data):
    """公开文件原子写入：只能在公开根里，不能落进私有根、原件根或 iCloud。"""
    if not _inside(path, public_root()):
        raise CliError(2, '公开导出只能写在 %s 下：%s' % (public_root(), path))
    for root in (Q.private_root(), Q.originals_root(), os.path.expanduser('~/Library/Mobile Documents')):
        if root and os.path.isdir(root) and _inside(path, root):
            raise CliError(2, '公开导出不能写进私有资料、原件或 iCloud：%s' % path)
    _replace(path, (json.dumps(data, ensure_ascii=False, indent=1) + '\n').encode('utf-8'), mode=0o644)
    return os.path.relpath(path, Q.ROOT) if _inside(path, Q.ROOT) else path


def _replace(path, blob, mode=0o600):
    """同目录临时文件 + replace。公开导出 0644；私有考卷保持 0600。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.qb-')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(blob); f.flush(); os.fsync(f.fileno())
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _read(path):
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise CliError(2, '无法读取 %s：%s' % (path, e)) from e


def load_public(exam):
    d = public_dir(exam)
    return {'paper': _read(os.path.join(d, '试卷.json')), 'pool': _read(os.path.join(d, '题池.json')),
            'decisions': _read(os.path.join(d, '题池决定.json')), 'stats': _read(os.path.join(d, '班级统计.json'))}


def public_exams():
    root = public_root()
    return sorted(n for n in os.listdir(root) if os.path.isfile(os.path.join(root, n, '试卷.json'))) if os.path.isdir(root) else []


# ---------------- 私有根（本机） ----------------
def private_ready():
    root = Q.private_root()
    return bool(root) and os.path.isdir(root)


def private_exam_path(exam):
    return os.path.join(Q.path('exams'), safe_exam(exam), '考卷.json')


def load_private(exam):
    from qbank import analysis
    return analysis.load_exam(safe_exam(exam))


def private_exams():
    if not private_ready():
        return []
    base = Q.path('exams')
    return sorted(n for n in os.listdir(base) if os.path.isfile(os.path.join(base, n, '考卷.json'))) if os.path.isdir(base) else []


def private_stages(exam):
    """本机进度：登记、成绩、选题、PDF、核对。没有私有根时返回 None。"""
    if not private_ready():
        return None
    exam_dir = os.path.join(Q.path('exams'), exam)
    prof_dir = os.path.join(Q.path('profiles'), exam)
    checked = _read(os.path.join(prof_dir, '核对结果.json'))
    return {'registered': os.path.isfile(os.path.join(exam_dir, '考卷.json')),
            'answers': any(os.path.isfile(os.path.join(exam_dir, n)) for n in ('得分表.csv', '成绩与错因.csv')),
            'selected': bool(glob.glob(os.path.join(prof_dir, '选题', '*.json'))),
            'rendered': bool(glob.glob(os.path.join(prof_dir, '输出', '*.pdf'))),
            'checked': None if checked is None else bool(checked.get('passed'))}


def archive_original(exam, paths, dry_run=False):
    """把试卷与答案原件复制到 原件根/考试/<考次>/（工作台“周考/考试”栏目可见，sync_materials 同步到服务器）。
    同名同内容跳过；同名不同内容报错，不覆盖。只接受试卷与答案，不接受成绩或答题卡。"""
    root = Q.originals_root()
    if not root or not os.path.isdir(root):
        raise CliError(3, '原件根不存在，无法归档试卷原件：%s' % (root or '未设置'))
    target = os.path.join(root, '考试', safe_exam(exam))
    archived = []
    for src in filter(None, paths):
        name = os.path.basename(src)
        if not name or name.startswith('.'):
            raise CliError(2, '原件文件名不合法：%s' % src)
        dst = os.path.join(target, name)
        rel = os.path.relpath(dst, root)
        if os.path.exists(dst):
            with open(src, 'rb') as a, open(dst, 'rb') as b:
                if a.read() == b.read():
                    archived.append(rel); continue
            raise CliError(2, '原件根已有同名但内容不同的文件：%s（改名后再归档，不覆盖）' % rel)
        if not dry_run:
            os.makedirs(target, exist_ok=True)
            shutil.copyfile(src, dst)
        archived.append(rel)
    return archived


# ---------------- 难度与评分卡 ----------------
def rate_difficulty(rate):
    th = cfg().get('difficulty_by_rate', {'基础': 0.7, '中档': 0.4})
    return '基础' if rate >= th['基础'] else '中档' if rate >= th['中档'] else '较难'


def effective_difficulty(item, measured=None):
    """压轴题固定为“压轴”；其余先看实测（全班得分率），再看预估。返回 (难度, 来源)。"""
    if item.get('final'):
        return '压轴', '压轴'
    if measured and measured.get('difficulty'):
        return measured['difficulty'], '实测'
    if item.get('difficulty_est'):
        return item['difficulty_est'], '预估'
    return None, '无'


def is_container(item):
    """总题容器：只用于整卷展示与合计，不进入小问题池或小题分。"""
    return bool(item.get('container') or (item.get('children') and not item.get('parent')))


def _label_marks(value):
    """从“第(1)(ii)问”或“（2）”提取括号层级，保留原罗马数字。"""
    return re.findall(r'[（(]\s*([^（）()]+?)\s*[）)]', value or '')


def _part_metadata(item):
    marks = _label_marks(item.get('label')) or _label_marks(item.get('part_latex'))
    if not marks:
        return item.get('part_group'), item.get('subpart_key')
    return item.get('part_group') or '(%s)' % marks[0], item.get('subpart_key') or ('(%s)' % marks[1] if len(marks) > 1 else None)


def normalize_exam_items(items):
    """补齐总题容器与顶层小问键，保留叶小问 ID 供题池/评分使用。

    旧考卷只有 child.parent 时也能派生；调用方负责原子写回，避免手改生成 JSON。
    """
    rows = [dict(i) for i in items]
    by_id = {i.get('id'): i for i in rows if i.get('id')}
    groups = collections.OrderedDict()
    for row in rows:
        parent = row.get('parent')
        if parent:
            groups.setdefault(parent, []).append(row)
    if not groups:
        return rows
    for parent, children in groups.items():
        for child in children:
            child['parent'] = parent
            child['part_group'], child['subpart_key'] = _part_metadata(child)
            child.pop('part_key', None)
        existing = by_id.get(parent)
        first = children[0]
        label = re.sub(r'\s*第\s*[（(].*?[）)]\s*问\s*$', '', first.get('label') or '')
        if not label:
            label = '第%s题' % re.sub(r'^q0*', '', parent)
        total = sum(c['full'] for c in children) if all(isinstance(c.get('full'), (int, float)) for c in children) else None
        container = dict(existing or {})
        container.pop('part_key', None)
        container.update(id=parent, label=label, type=first.get('type') or '解答题', parent=None,
                         container=True, children=[c['id'] for c in children], part_group=None, subpart_key=None,
                         lesson_id=None, topic=None, topic_by=None, topic_state='container',
                         stem_latex=(existing or {}).get('stem_latex') or first.get('stem_latex'), part_latex=None,
                         answer_latex=None, solution_latex=None, full=container.get('full', total),
                         final=bool(container.get('final', any(c.get('final') for c in children))))
        # Existing parent rows are replaced in place; missing parents are inserted before first child.
        by_id[parent] = container
    out, emitted = [], set()
    for row in rows:
        parent = row.get('parent')
        if parent and parent not in emitted:
            out.append(by_id[parent]); emitted.add(parent)
        if parent:
            out.append(row)
        elif row.get('id') not in groups:
            out.append(row)
    return out


def full_total(exam_data):
    value = exam_data.get('full_total')
    return value if isinstance(value, (int, float)) and value > 0 else None


def export_paper(exam_data, stats=None):
    """私有考卷 → 公开 试卷.json：只保留白名单字段，附评分卡（实测部分来自匿名统计）。"""
    measured = (stats or {}).get('items', {})
    items = []
    for it in exam_data['items']:
        row = {k: it.get(k) for k in ITEM_FIELDS}
        row['part_group'] = top_part(it)
        m = measured.get(it['id'])
        row['measured'] = dict(m, n=stats.get('n'), small_sample=stats.get('small_sample')) if m else None
        row['difficulty'], row['difficulty_source'] = effective_difficulty(it, m)
        items.append(row)
    paper = {k: exam_data.get(k) for k in PAPER_FIELDS}
    paper.update(schema=PAPER_SCHEMA, exam=exam_data['exam'], full_total=full_total(exam_data), published_at=now(), items=items)
    return paper


def copy_media(exam, exam_data, target_dir, dry_run=False):
    """把公开字段里引用的题图从私有考卷目录复制到公开目录（同一相对路径）。"""
    src_dir = os.path.dirname(private_exam_path(exam))
    copied = []
    for it in exam_data['items']:
        for key in LATEX_FIELDS:
            for rel in GRAPHICS.findall(it.get(key) or ''):
                src = os.path.normpath(os.path.join(src_dir, rel))
                if not _inside(src, src_dir) or not os.path.isfile(src):
                    raise CliError(2, '%s 引用的题图不在考卷目录或不存在：%s' % (it['id'], rel))
                dst = os.path.normpath(os.path.join(target_dir, rel))
                if not _inside(dst, target_dir):
                    raise CliError(2, '题图路径越界：%s' % rel)
                if not dry_run:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copyfile(src, dst)
                copied.append(rel)
    return sorted(set(copied))


# ---------------- 题池 ----------------
def _plainish(text):
    """LaTeX → 用于相似度的文字：去掉插图、命令名、花括号与美元符号，保留汉字、字母、数字与运算符。"""
    text = GRAPHICS.sub(' ', text or '')
    text = re.sub(r'\\[a-zA-Z]+\*?', ' ', text)
    text = re.sub(r'[{}$\\\[\]]', ' ', text)
    return re.sub(r'\s+', '', text).lower()


def _grams(text):
    return collections.Counter(text[i:i + 2] for i in range(len(text) - 1))


def _bank_text(item):
    parts = [item.get('stem') or {}] + list(item.get('options') or []) + list(item.get('subparts') or [])
    parts += [o for sp in item.get('subparts') or [] for o in sp.get('options') or []]
    return _plainish(' '.join(str(p.get('latex') or p.get('plain') or '') for p in parts))


def _exam_text(it):
    return _plainish(' '.join(filter(None, (it.get('stem_latex'), it.get('part_latex')))))


def _simple_type(t):
    t = t or ''
    return next((k for k in ('单选', '多选', '填空', '解答') if k in t), t)


def top_part(item):
    """顶层小问号；兼容旧考卷把 (1)(i)/(ii) 平铺成多个叶小问。"""
    if not item.get('parent'):
        return None
    value = item.get('part_group')
    if isinstance(value, str) and re.fullmatch(r'\(\d+\)', value.strip()):
        return value.strip()
    label = str(item.get('label') or '')
    match = re.search(r'第\s*\(\s*(\d+)\s*\)', label)
    return '(%s)' % match.group(1) if match else None


def _section(lesson_id):
    part = (lesson_id or '').split('-')
    nums = part[1].split('.') if len(part) > 1 else []
    return '.'.join(nums[:2]) if len(nums) >= 2 and all(n.isdigit() for n in nums[:2]) else None


class PoolBuilder:
    """全库可用题的字符二元 TF-IDF；第一层按 (lesson_id, topic) 取全部可用题，第二层按相似度取同节候选。"""

    def __init__(self):
        from qbank import classify as C
        self.C = C
        self.rows = Q.index_by_id()
        self.vocab_lessons = [t['lesson_id'] for t in Q.load_vocab()['topics']]
        self.vocab_lessons = list(dict.fromkeys(self.vocab_lessons))
        self.tags = Q.load_topic_tags()
        self.matching = dict(cfg().get('matching') or {})
        self.usable = [iid for iid in self.rows if Q.usable(iid)]
        self.grams, self.meta = {}, {}
        df = collections.Counter()
        for iid in self.usable:
            item, _ = Q.get_item(iid)
            g = _grams(_bank_text(item))
            self.grams[iid] = g
            df.update(g.keys())
            topic, by = Q.topic_of(iid)
            self.meta[iid] = {'topic': topic, 'topic_by': by, 'lesson_id': Q.lesson_id_of(iid),
                              'subs': Q.subs_of(iid), 'source_level': (item.get('source') or {}).get('level')}
        n = len(self.usable)
        self.idf = {g: 1 + math.log((n + 1) / (c + 1)) for g, c in df.items()}
        self.by_topic = collections.defaultdict(list)
        for iid in self.usable:
            m = self.meta[iid]
            if m['topic']:
                self.by_topic[(m['lesson_id'], m['topic'])].append(iid)
        self._vectors, self._scope = {}, {}

    def vector(self, grams):
        vec = {g: (1 + math.log(c)) * self.idf.get(g, 1.0) for g, c in grams.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {g: v / norm for g, v in vec.items()}

    def bank_vector(self, iid):
        if iid not in self._vectors:
            self._vectors[iid] = self.vector(self.grams[iid])
        return self._vectors[iid]

    def lessons(self, iid):
        if iid not in self._scope:
            self._scope[iid] = self.C.lessons_in_scope(self.rows[iid], self.vocab_lessons)
        return self._scope[iid]

    def candidate(self, iid, layer, sim, exam_type, exam_difficulty, keywords=None,
                  target_key=None, target_item=None, match_basis=None):
        c, row, m = cfg(), self.rows[iid], self.meta[iid]
        w = c.get('weights', {'text': 0.45, 'type': 0.15, 'difficulty': 0.15, 'label': 0.15, 'source': 0.10})
        st, et = _simple_type(row['type']), _simple_type(exam_type)
        type_match = 1.0 if st == et else 0.5 if {st, et} <= {'单选', '多选'} else 0.0
        if exam_difficulty in DIFFICULTIES and row['difficulty'] in DIFFICULTIES:
            gap = abs(DIFFICULTIES.index(min(exam_difficulty, '较难', key=DIFFICULTIES.index)) - DIFFICULTIES.index(row['difficulty']))
            diff_match = 1.0 if gap == 0 else 0.5 if gap == 1 else 0.0
        else:
            diff_match = 0.5
        confirmed = m['topic_by'] in ('source', 'teacher')
        label = 1.0 if confirmed else 0.6 if m['topic'] else 0.0
        source = {'strong': 1.0, 'document': 0.8}.get(m['source_level'] or 'strong', 0.5)
        text = min(1.0, sim / c.get('sim_scale', 0.6))
        score = 100 * (w['text'] * text + w['type'] * type_match + w['difficulty'] * diff_match + w['label'] * label + w['source'] * source)
        if layer == 2:
            score = min(score, c.get('layer2_score_cap', 60))
        # 证据字段（§2.5）：匹配分构成与题干共享关键词，供审核页与 AI 预审逐条比对。
        parts = {'text': round(text, 3), 'type': round(type_match, 3), 'difficulty': round(diff_match, 3),
                 'tag': round(label, 3), 'source': round(source, 3)}
        same_topic = bool(target_key and (m['lesson_id'], m['topic']) == tuple(target_key))
        basis = match_basis or ('same_topic_same_type' if layer == 1 and same_topic and type_match == 1.0
                                else 'same_topic_cross_type' if same_topic else
                                'same_section_text_similarity' if layer == 2 else 'legacy_topic')
        needs_review = basis in ('same_topic_cross_type', 'same_section_text_similarity', 'legacy_topic')
        if basis == 'same_topic_same_type':
            match_reason = '同探究点、同题型；解法未结构化核验，题干相似度/难度/来源仅用于排序'
        elif basis == 'same_topic_cross_type':
            match_reason = '同探究点但题型不同，解法也未结构化核验；默认不自动选用，需教师确认后再用'
        elif basis == 'same_section_text_similarity':
            match_reason = '同小节题干相似候选，探究点和解法未完全一致；只能作为扩展候选，需教师确认'
        else:
            match_reason = '历史题池未记录匹配依据；请重建题池后再判断'
        return {'id': iid, 'layer': layer, 'score': int(round(score)), 'sim': round(sim, 3), 'type': row['type'], 'difficulty': row['difficulty'],
                'prefix': row['prefix'], 'part': row['part'], 'topic_by': m['topic_by'], 'label_confirmed': confirmed,
                'label_accepted': Q.label_accepted(iid), 'subs': m['subs'],
                'label_topic': None if layer == 1 else m['topic'], 'label_lesson_id': None if layer == 1 else m['lesson_id'],
                'source_level': m['source_level'] or 'strong', 'score_parts': parts, 'keywords': keywords or [],
                'match_basis': basis, 'match_reason': match_reason, 'target_item': target_item,
                'match_levels': (['same_topic', 'same_type'] if basis == 'same_topic_same_type' else
                                 ['same_topic', 'cross_type'] if basis == 'same_topic_cross_type' else
                                 ['same_section', 'text_similarity'] if basis == 'same_section_text_similarity' else ['legacy']),
                'method_verified': False, 'needs_review': needs_review}

    def keywords(self, query_grams, iid, limit=8):
        """题干与候选共享的字符二元组，按 IDF 从高到低取前 limit 个（证据高亮用）。"""
        shared = set(query_grams) & set(self.grams[iid])
        return sorted(shared, key=lambda g: (-self.idf.get(g, 0.0), g))[:limit]

    def build(self, exam, it):
        c = cfg()
        key = (it.get('lesson_id'), it.get('topic'))
        entry = {'lesson_id': key[0], 'topic': key[1], 'reason': None, 'candidates': [], 'counts': {'layer1': 0, 'layer2': 0}}
        if not key[1]:
            if it.get('topic_state') != 'unmatched':
                entry['reason'] = '探究点未定，先用 qb exam edit 补探究点'
                return entry
            # 词表未匹配（教师/agent 显式标 unmatched）：不走同探究点第一层，以题干对全库可用题做
            # 相似度兜底（同 layer2 契约：阈值、top N、60 分压帽、AI confirm 永不生效）。
            query_grams = _grams(_exam_text(it))
            query = self.vector(query_grams)
            sim = lambda iid: sum(v * self.bank_vector(iid).get(g, 0.0) for g, v in query.items())
            own = lambda iid: iid.startswith('kj-') and exam in iid
            difficulty = effective_difficulty(it)[0]
            extra = []
            for iid in self.usable:
                if own(iid):
                    continue
                s = sim(iid)
                if s >= c.get('layer2_min_sim', 0.3):
                    extra.append((s, iid))
            extra.sort(key=lambda x: (-x[0], x[1]))
            cands = [self.candidate(i, 2, s, it.get('type'), difficulty, self.keywords(query_grams, i),
                                     target_key=None, target_item=it.get('id'), match_basis='same_section_text_similarity')
                     for s, i in extra[:c.get('layer2_max', 20)]]
            entry['candidates'] = cands
            entry['counts'] = {'layer1': 0, 'layer2': len(cands)}
            entry['reason'] = '未匹配探究点·相似度兜底：词表中没有合适的探究点，候选为全库相似题，需教师确认'
            return entry
        query_grams = _grams(_exam_text(it))
        query = self.vector(query_grams)
        sim = lambda iid: sum(v * self.bank_vector(iid).get(g, 0.0) for g, v in query.items())
        own = lambda iid: iid.startswith('kj-') and exam in iid
        difficulty = effective_difficulty(it)[0]
        target_type = _simple_type(it.get('type'))
        same_topic = [i for i in self.by_topic.get(key, []) if not own(i)]
        require_same_type = bool(self.matching.get('require_same_type', True))
        allow_cross_type = bool(self.matching.get('allow_cross_type', False))
        same_type_only = require_same_type and not allow_cross_type
        layer1 = [i for i in same_topic if not same_type_only or _simple_type(self.rows[i].get('type')) == target_type]
        cands = [self.candidate(i, 1, sim(i), it.get('type'), difficulty, self.keywords(query_grams, i),
                                target_key=key, target_item=it.get('id'),
                                match_basis='same_topic_same_type' if _simple_type(self.rows[i].get('type')) == target_type
                                else 'same_topic_cross_type')
                 for i in layer1]
        section = _section(key[0])
        taken = set(same_topic)
        extra = []
        for iid in self.usable:
            if iid in taken or own(iid):
                continue
            m = self.meta[iid]
            # 已由教师或原书确认属于别的探究点的题不作候选，免得确认时覆盖已有结论。
            if m['topic'] and m['topic_by'] in ('source', 'teacher'):
                continue
            if not section or not any(_section(l) == section for l in self.lessons(iid)):
                continue
            s = sim(iid)
            if s >= c.get('layer2_min_sim', 0.3):
                extra.append((s, iid))
        extra.sort(key=lambda x: (-x[0], x[1]))
        # 同探究点但题型不同单列为需复核候选，避免被第一层自动选用。
        # 原书/教师已确认的其他题型不能被题池审核覆盖；保留未受保护标签的跨题型建议。
        cross = [(sim(i), i) for i in same_topic if i not in layer1 and self.meta[i]['topic_by'] not in ('source', 'teacher')]
        cross.sort(key=lambda x: (-x[0], x[1]))
        max_layer2 = c.get('layer2_max', 20)
        cross_cands = [self.candidate(i, 2, s, it.get('type'), difficulty, self.keywords(query_grams, i),
                                       target_key=key, target_item=it.get('id'), match_basis='same_topic_cross_type')
                       for s, i in cross[:max_layer2]]
        remain = max(0, max_layer2 - len(cross_cands))
        extra_cands = [self.candidate(i, 2, s, it.get('type'), difficulty, self.keywords(query_grams, i),
                                       target_key=key, target_item=it.get('id'), match_basis='same_section_text_similarity')
                       for s, i in extra[:remain]]
        cands += cross_cands + extra_cands
        cands.sort(key=lambda x: (x['layer'], -x['score'], x['id']))
        entry['candidates'] = cands
        entry['counts'] = {'layer1': len(layer1), 'layer2': len(cands) - len(layer1)}
        entry['reason'] = ('默认口径：同探究点且同题型自动进入第一层；同探究点但题型不同、'
                           '或仅同小节相似的题只作需教师确认的扩展候选。')
        return entry


# ---------------- 决定契约 v0.2：归一化与生效值 ----------------
def _normalized_entry(raw):
    """v0.1 扁平 {status,stars,at}（无 by）读取时视为 teacher；v0.2 {added, teacher, agent_review} 原样归一。"""
    raw = raw if isinstance(raw, dict) else {}
    teacher = raw.get('teacher')
    if not isinstance(teacher, dict):
        flat = {k: raw[k] for k in ('status', 'stars', 'at') if raw.get(k) is not None}
        teacher = flat or None
    agent_review = raw.get('agent_review')
    return {'added': bool(raw.get('added')),
            'added_by': raw.get('added_by') if raw.get('added_by') in WRITER_FIELD else None,
            'teacher': teacher if isinstance(teacher, dict) else None,
            'agent_review': agent_review if isinstance(agent_review, dict) else None,
            'resolution': dict(raw['resolution']) if isinstance(raw.get('resolution'), dict) else None}


def _serialized_entry(entry):
    """写盘形状：只有教师字段时保持 v0.1 扁平（行为与旧文件等价）；有 added 或 AI 意见时升级双字段。"""
    teacher = {k: v for k, v in dict(entry.get('teacher') or {}).items() if v is not None}
    agent_review = {k: v for k, v in dict(entry.get('agent_review') or {}).items() if v is not None}
    if entry.get('added') or agent_review or entry.get('resolution'):
        out = {}
        if entry.get('added'):
            out['added'] = True
            if entry.get('added_by') in WRITER_FIELD:
                out['added_by'] = entry['added_by']
        if teacher:
            out['teacher'] = teacher
        if agent_review:
            out['agent_review'] = agent_review
        if entry.get('resolution'):
            out['resolution'] = dict(entry['resolution'])
        return out or None
    return teacher or None


def agent_decisions_accepted():
    """review.agent_pool_decisions_accepted（默认 true）：AI 决定是否进活动题池；false = 纯建议模式。"""
    return bool(Q.config().get('review', {}).get('agent_pool_decisions_accepted', True))


def _agent_effective(review_, layer):
    """§2.3 写死规则：开关关闭、低置信、第二层 confirm 的 AI 意见都不生效；其余在开关打开时生效。"""
    if not agent_decisions_accepted():
        return False
    if review_.get('confidence') == '低':
        return False                                        # 低置信永远仅建议
    if layer == 2 and review_.get('status') == 'confirmed':
        return False                                        # 第二层 AI 确认永不生效
    return bool(review_.get('status') or review_.get('stars'))


def _effective(entry, layer):
    """教师优先；否则 AI 意见满足生效条件才生效；都没有则该条无状态。返回 (by, status, stars)。"""
    teacher = entry.get('teacher')
    if teacher and (teacher.get('status') or teacher.get('stars')):
        return 'teacher', teacher.get('status'), teacher.get('stars')
    review_ = entry.get('agent_review')
    if review_ and _agent_effective(review_, layer):
        return 'agent', review_.get('status'), review_.get('stars')
    return None, None, None


def _candidate_rank(c):
    """生效 confirmed 与 added 同级优先，其后 stars、layer、score（§2.5）。"""
    if c['status'] == 'excluded':
        return 2
    if c['status'] == 'confirmed' or c.get('added_effective'):
        return 0
    return 1


def _added_effective(entry):
    # 来源只由通过校验的 add 写入；旧审核字段不能证明最初是谁挂载。
    return bool(entry.get('added') and (entry.get('added_by') == 'teacher' or
                (entry.get('added_by') == 'agent' and agent_decisions_accepted())))


def merge(pool_entry, decisions, target=None, strict=False):
    """合并收录决定并核对现标签；历史池不改写，已改到其他探究点的题立即退出活动视图。

    决定 v0.2：teacher 优先，agent_review 按 §2.3 生效；输出补 by（生效来源）、added、teacher 与 agent_review
    原文（供网页显示冲突与理由）。added 手动挂载条目不在 built 候选里也能进池，题删除或不可用才消失。"""
    out = []
    target = target or pool_entry or {}
    key = target.get('lesson_id'), target.get('topic')
    decisions = decisions or {}
    seen = set()
    rows = Q.index_by_id()
    for cand in (pool_entry or {}).get('candidates', []):
        if Q.is_deleted(cand['id']):
            continue
        # 题池是快照；题目后来编译失败、出现警告或被去重时，读侧立即收回资格。
        # 合成测试/旧挂载可能没有 index 行，保留它们以便决定契约继续可读。
        if cand['id'] in rows and not Q.usable(cand['id']):
            continue
        seen.add(cand['id'])
        entry = _normalized_entry(decisions.get(cand['id']))
        by, status, stars = _effective(entry, cand['layer'])
        current = dict(cand, status=status or 'auto', stars=stars, by=by, added=entry['added'], built=True,
                       added_by=entry['added_by'], added_effective=_added_effective(entry),
                       teacher=entry['teacher'], agent_review=entry['agent_review'], **F.review_fields(entry))
        # 旧公开题池没有匹配证据；保留可读的迁移提示，重建题池后才会得到精确口径。
        current.setdefault('match_basis', 'legacy_topic')
        current.setdefault('match_reason', '历史题池未记录匹配依据；请重建题池后再判断')
        current.setdefault('match_levels', ['legacy'])
        current.setdefault('method_verified', False)
        current.setdefault('target_item', None)
        current.setdefault('needs_review', True)
        current['subs'] = Q.subs_of(cand['id'])          # 与 topic_by 一样实时读取，建池时的旧词表不吃快照
        if all(key):
            topic, tag_by = Q.topic_of(cand['id'])
            matches = (Q.lesson_id_of(cand['id']), topic) == key
            if not matches and (cand['layer'] == 1 or current['status'] == 'confirmed' or tag_by in ('source', 'teacher')
                                or entry['added']):
                if not entry['added']:
                    continue
                current['target_mismatch'] = True
            current.update(topic_by=tag_by, label_confirmed=tag_by in ('source', 'teacher'),
                           label_accepted=Q.label_accepted(cand['id']))
        out.append(current)
    for iid in sorted(decisions):
        if iid in seen:
            continue
        entry = _normalized_entry(decisions.get(iid))
        if not entry['added'] or Q.is_deleted(iid) or not Q.usable(iid):
            continue
        topic, tag_by = Q.topic_of(iid)
        lid = Q.lesson_id_of(iid)
        layer = 1 if all(key) and (lid, topic) == key else 2
        added_effective = _added_effective(entry)
        by, status, stars = _effective(entry, layer if added_effective else 2)
        row = Q.index_by_id().get(iid) or {}
        out.append({'id': iid, 'layer': layer, 'score': 0, 'sim': 0, 'type': row.get('type'),
                    'difficulty': row.get('difficulty'), 'prefix': row.get('prefix'), 'part': row.get('part'),
                    'topic_by': tag_by, 'label_confirmed': tag_by in ('source', 'teacher'),
                    'label_accepted': Q.label_accepted(iid), 'subs': Q.subs_of(iid),
                    'label_topic': None if layer == 1 else topic, 'label_lesson_id': None if layer == 1 else lid,
                    'source_level': None, 'status': status or 'auto', 'stars': stars, 'by': by,
                    'added': True, 'added_by': entry['added_by'], 'added_effective': added_effective, 'built': False,
                    'target_mismatch': bool(all(key) and (lid, topic) != key),
                    'match_basis': 'added_mount',
                    'match_reason': '教师/审核挂载题；不代表自动匹配，需核对题型与考法',
                    'match_levels': ['manual_mount'], 'method_verified': False,
                    'target_item': None, 'needs_review': True,
                    'teacher': entry['teacher'], 'agent_review': entry['agent_review'], **F.review_fields(entry)})
    for c in out:
        if c.get('target_mismatch'):
            c['added_effective'] = False
        c['active'] = _active_candidate(c, strict)
    out.sort(key=lambda c: (_candidate_rank(c), -(c['stars'] or 0), c['layer'], -(c['score'] or 0), c['id']))
    return out


def _active_candidate(c, strict=False):
    if c['status'] == 'excluded' or c.get('target_mismatch'):
        return False
    if not c.get('built', True) and not (c.get('added_effective') or
                                       (c.get('by') == 'teacher' and c['status'] == 'confirmed')):
        return False
    return (c['layer'] == 1 or c['status'] == 'confirmed' or c.get('added_effective')) and \
        (not strict or c['status'] == 'confirmed' or c.get('added_effective') or c.get('label_confirmed') or Q.label_accepted(c['id']))


def pool_summary(cands, min_pool, strict=False, unmatched=False):
    """unmatched=True（试卷题 topic_state=='unmatched'）时不计入缺题：相似度兜底候选只算 informational。"""
    active = [c for c in cands if _active_candidate(c, strict)]
    return {'layer1': sum(c['layer'] == 1 for c in cands), 'layer2': sum(c['layer'] == 2 for c in cands), 'usable': len(active),
            'confirmed': sum(c['status'] == 'confirmed' for c in active), 'excluded': sum(c['status'] == 'excluded' for c in cands),
            'stars': sum(1 for c in cands if c['stars']), 'shortage': len(active) < min_pool and not unmatched,
            'added': sum(1 for c in active if c.get('added_effective')),
            'unverified_added': sum(1 for c in cands if c.get('added') and not c.get('added_by')),
            'agent': sum(1 for c in cands if c.get('by') == 'agent'),
            'unmatched': bool(unmatched)}


def active_pool(exam):
    """选题用：{试卷题号: [按优先级排好的可用候选]}；没有题池时返回 None。"""
    pub = load_public(exam)
    if not pub['pool']:
        return None
    decisions = (pub['decisions'] or {}).get('decisions', {})
    strict = bool((pub['paper'] or {}).get('pool_confirmed_only'))
    # 严格题池接受用户授权的 agent 标签；confirmed 字段仍只记录真实教师行为。
    targets = {it['id']: it for it in (pub['paper'] or {}).get('items', [])}
    return {iid: [c for c in merge(entry, decisions.get(iid, {}), targets.get(iid), strict) if c['active']]
            for iid, entry in pub['pool']['items'].items()}


# ---------------- 命令 ----------------
def show_data(exam):
    pub = load_public(safe_exam(exam))
    paper = pub['paper']
    if not paper:
        raise CliError(2, '还没有 %s 的公开导出：先在本机运行 qb exam pool --exam %s' % (exam, exam))
    pool = (pub['pool'] or {}).get('items', {})
    decisions = (pub['decisions'] or {}).get('decisions', {})
    min_pool = cfg().get('min_pool', 5)
    measured = (pub['stats'] or {}).get('items', {})
    items, shortage, unmatched, total, confirmed, excluded = [], [], [], 0, 0, 0
    for it in paper['items']:
        if is_container(it):
            items.append(dict(it, pool={'container': True, 'layer1': 0, 'layer2': 0, 'usable': 0, 'confirmed': 0, 'excluded': 0, 'stars': 0, 'shortage': False, 'added': 0, 'unverified_added': 0, 'agent': 0, 'unmatched': False}, pool_reason='总题容器；题池按小问建立', candidates=[]))
            continue
        if it['id'] in measured:
            # 班级统计可能晚于试卷导出：读取时按统计重算评分卡，列表与统计图保持一致。
            m = measured[it['id']]
            it = dict(it, measured=dict(m, n=pub['stats'].get('n'), small_sample=pub['stats'].get('small_sample')))
            it['difficulty'], it['difficulty_source'] = effective_difficulty(it, m)
        cands = merge(pool.get(it['id']), decisions.get(it['id'], {}), it, bool(paper.get('pool_confirmed_only')))
        summary = pool_summary(cands, min_pool, bool(paper.get('pool_confirmed_only')), unmatched=it.get('topic_state') == 'unmatched')
        if summary['unmatched']:
            unmatched.append({'item': it['id'], 'candidates': len(cands)})
        elif summary['shortage']:
            shortage.append(it['id'])
        total += len(cands); confirmed += summary['confirmed']; excluded += summary['excluded']
        items.append(dict(it, pool=summary, pool_reason=(pool.get(it['id']) or {}).get('reason'), candidates=cands))
    stages = private_stages(exam) or {}
    stages = dict(stages, pool=bool(pub['pool']), stats=bool(pub['stats']))
    head = {k: paper.get(k) for k in PAPER_FIELDS + ('published_at',)}
    return dict(head, items=items, stats=pub['stats'], pool_built_at=(pub['pool'] or {}).get('built_at'),
                **F.feedback_view(pub['decisions']),
                summary={'items': len({it.get('parent') or it['id'] for it in items}), 'leaf_items': sum(not is_container(it) for it in items),
                         'shortage': shortage, 'unmatched': unmatched, 'min_pool': min_pool, 'candidates': total,
                         'confirmed': confirmed, 'excluded': excluded, 'stages': stages, 'pool_stale': pool_stale(exam)})


def cmd_show(args):
    data = show_data(args.exam)
    OUT.out('%s：%d 题，候选 %d 道，缺题 %s' % (args.exam, data['summary']['items'], data['summary']['candidates'], data['summary']['shortage'] or '无'))
    if data['summary'].get('unmatched'):
        OUT.out('未匹配探究点（相似度兜底候选，需教师确认）：%s' % '、'.join('%s %d 道' % (u['item'], u['candidates'])
                                                                     for u in data['summary']['unmatched']))
    return data


def cmd_list(args):
    names = sorted(set(public_exams()) | set(private_exams()))
    exams = []
    for name in names:
        pub = load_public(name)
        paper = pub['paper']
        src = paper
        if src is None and private_ready():
            src = load_private(name)
        items = (src or {}).get('items', [])
        decisions = (pub['decisions'] or {}).get('decisions', {})
        shortage = confirmed = 0
        if pub['pool']:
            min_pool = cfg().get('min_pool', 5)
            summaries = [pool_summary(merge(pub['pool']['items'].get(it['id']), decisions.get(it['id'], {}), it),
                                      min_pool, bool((src or {}).get('pool_confirmed_only')),
                                      unmatched=it.get('topic_state') == 'unmatched') for it in items if not is_container(it)]
            shortage = sum(s['shortage'] for s in summaries)
            confirmed = sum(s['confirmed'] for s in summaries)
        stages = dict(private_stages(name) or {}, pool=bool(pub['pool']), stats=bool(pub['stats']))
        exams.append({'exam': name, 'date': (src or {}).get('date'), 'scope': (src or {}).get('scope'),
                      'items': len({it.get('parent') or it['id'] for it in items}),
                      'leaf_items': sum(not is_container(it) for it in items),
                      'full_total': full_total(src or {}), 'public': paper is not None, 'private': name in private_exams(),
                      'published_at': (paper or {}).get('published_at'), 'stages': stages, 'shortage': shortage,
                      'confirmed': confirmed})
    OUT.out('考次 %d 个：%s' % (len(exams), '、'.join(e['exam'] for e in exams) or '无'))
    return {'exams': exams}


def cmd_pool(args):
    exam = safe_exam(args.exam)
    exam_data = load_private(exam)
    pub = load_public(exam)
    builder = PoolBuilder()
    items, report = {}, []
    for it in exam_data['items']:
        if is_container(it):
            continue
        entry = builder.build(exam, it)
        items[it['id']] = entry
        report.append({'item': it['id'], 'topic': entry['topic'], 'layer1': entry['counts']['layer1'], 'layer2': entry['counts']['layer2'],
                       'reason': entry['reason'], 'unmatched': it.get('topic_state') == 'unmatched'})
    min_pool = cfg().get('min_pool', 5)
    unmatched = [{'item': r['item'], 'candidates': r['layer2']} for r in report if r['unmatched']]
    shortage = [r['item'] for r in report if r['layer1'] < min_pool and not r['unmatched']]
    pool = {'schema': POOL_SCHEMA, 'exam': exam, 'built_at': now(), 'bank_count': len(builder.rows), 'usable_count': len(builder.usable),
            'min_pool': min_pool, 'weights': cfg().get('weights'), 'matching': dict(builder.matching), 'items': items}
    paper = export_paper(exam_data, pub['stats'])
    target = public_dir(exam)
    media = copy_media(exam, exam_data, target, dry_run=args.dry_run)
    written = []
    if not args.dry_run:
        written = [_atomic(os.path.join(target, '题池.json'), pool), _atomic(os.path.join(target, '试卷.json'), paper)]
    for r in report:
        if r['unmatched']:
            OUT.out('  %s 未匹配探究点：相似度候选 %d 道（需教师确认）' % (r['item'], r['layer2']))
        else:
            OUT.out('  %s %s：同探究点 %d 道，扩展候选 %d 道%s' % (r['item'], r['topic'] or '（未定探究点）', r['layer1'], r['layer2'], '（缺题）' if r['item'] in shortage else ''))
    if shortage:
        OUT.warn('同探究点可用题不足 %d 道：%s（如实报缺，不用其他探究点凑数）' % (min_pool, '、'.join(shortage)))
    OUT.out('%s题池：%d 题 → %s' % ('（dry-run）' if args.dry_run else '', len(items), target))
    return {'exam': exam, 'items': report, 'shortage': shortage, 'unmatched': unmatched, 'media': media, 'written': written, 'dry_run': bool(args.dry_run)}


def cmd_pool_all(args):
    """重建所有已有考次的题池；决定文件不改写，失配候选由新池在读取时淘汰。"""
    dry_run = bool(getattr(args, 'dry_run', False))
    exams = sorted(set(private_exams()) | set(public_exams()))
    results, errors = [], []
    for exam in exams:
        try:
            results.append(cmd_pool(type('PoolArgs', (), {'exam': exam, 'dry_run': dry_run})()))
        except (CliError, OSError, ValueError, KeyError, TypeError) as exc:
            errors.append({'exam': exam, 'error': str(exc)[:300]})
            OUT.warn('%s 题池重建失败：%s' % (exam, str(exc)[:300]))
    return {'exams': len(exams), 'rebuilt': len(results), 'errors': errors, 'dry_run': dry_run}


def _number(value):
    try:
        v = float(value)
    except ValueError:
        raise CliError(2, '不是数字：%s' % value) from None
    return int(v) if v.is_integer() else v


def _bool(value):
    v = str(value).strip().lower()
    if v in ('yes', 'true', '1', '是', 'y'):
        return True
    if v in ('no', 'false', '0', '否', 'n'):
        return False
    raise CliError(2, '无法识别的是/否：%s' % value)


def cmd_migrate(args):
    exam = safe_exam(args.exam)
    path = private_exam_path(exam)
    if not os.path.isfile(path):
        raise CliError(2, '找不到考卷登记：%s' % path)
    raw = _read(path) or {}
    old = raw.get('items') or []
    new = normalize_exam_items(old)
    changed = new != old
    result = {'exam': exam, 'changed': changed, 'before': len(old), 'after': len(new),
              'containers': [i['id'] for i in new if is_container(i)], 'dry_run': bool(args.dry_run)}
    if changed and not args.dry_run:
        exam_data = dict(raw, items=new)
        _replace(path, (json.dumps(exam_data, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))
        if load_public(exam)['paper']:
            OUT.warn('公开导出已过期：改完后重新运行 qb exam pool --exam %s' % exam)
    OUT.out('%s考卷结构：%d → %d 条，总题容器：%s' % ('（dry-run）' if args.dry_run else '已迁移', len(old), len(new), '、'.join(result['containers']) or '无'))
    return result


def cmd_edit(args):
    exam = safe_exam(args.exam)
    path = private_exam_path(exam)
    exam_data = load_private(exam)
    exam_data.pop('_by_id', None)
    by = args.by or 'agent'
    changes = []
    if args.full_total is not None:
        if args.full_total <= 0:
            raise CliError(2, '--full-total 必须为正数')
        exam_data['full_total'] = args.full_total; changes.append('full_total')
    if args.date is not None:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', args.date):
            raise CliError(2, '--date 格式为 YYYY-MM-DD')
        exam_data['date'] = args.date; changes.append('date')
    if args.scope:
        exam_data['scope'] = list(args.scope); changes.append('scope')
    if args.confirmed_only is not None:
        exam_data['pool_confirmed_only'] = _bool(args.confirmed_only); changes.append('pool_confirmed_only')
    unmatched = bool(getattr(args, 'unmatched', False))
    item_fields = [args.lesson_id, args.topic, args.full, args.final, args.difficulty, args.answer_latex, args.solution_latex]
    if unmatched and (args.lesson_id is not None or args.topic is not None):
        raise CliError(2, '--unmatched 与 --lesson-id/--topic 不能同时给（词表里有合适探究点就直改，没有才标未匹配）')
    if unmatched or any(v is not None for v in item_fields):
        if not args.item:
            raise CliError(2, '改题目字段需要 --item')
        it = next((i for i in exam_data['items'] if i['id'] == args.item), None)
        if it is None:
            raise CliError(2, '考卷里没有题号 %s' % args.item)
        if (args.lesson_id is None) != (args.topic is None):
            raise CliError(2, '--lesson-id 与 --topic 要一起给')
        if args.topic is not None:
            match = [t for t in Q.load_vocab()['topics'] if t['lesson_id'] == args.lesson_id and t['topic'] == args.topic]
            if len(match) != 1:
                raise CliError(2, '探究点不在词表里：%s / %s（合法值见 qb exam show 或 分类/探究点.json）' % (args.lesson_id, args.topic))
            it['lesson_id'], it['topic'], it['topic_by'] = args.lesson_id, args.topic, by
            it['pitfalls'] = match[0].get('pitfalls', it.get('pitfalls', []))
            it.pop('topic_state', None)          # 改回真实探究点：退出未匹配状态
            changes.append(args.item + '.topic')
        elif unmatched:
            # 词表里没有合适的探究点：显式标未匹配，题池改用题干相似度兜底候选；pitfalls 来自旧探究点，一并清掉。
            it['lesson_id'], it['topic'], it['topic_by'] = None, None, by
            it['topic_state'], it['pitfalls'] = 'unmatched', []
            changes.append(args.item + '.topic')
        if args.full is not None:
            if args.full <= 0:
                raise CliError(2, '--full 必须为正数')
            it['full'] = args.full; it['full_note'] = None; changes.append(args.item + '.full')
        if args.final is not None:
            it['final'] = _bool(args.final); changes.append(args.item + '.final')
        if args.difficulty is not None:
            if args.difficulty not in DIFFICULTIES + ('none',):
                raise CliError(2, '--difficulty 只能是 %s 或 none' % '/'.join(DIFFICULTIES))
            it['difficulty_est'] = None if args.difficulty == 'none' else args.difficulty
            it['difficulty_by'] = None if args.difficulty == 'none' else by
            if args.difficulty == '压轴':
                it['final'] = True
            changes.append(args.item + '.difficulty')
        if args.answer_latex is not None:
            it['answer_latex'] = args.answer_latex; changes.append(args.item + '.answer')
        if args.solution_latex is not None:
            it['solution_latex'] = args.solution_latex; changes.append(args.item + '.solution')
    if not changes:
        raise CliError(2, '没有要改的字段')
    if not args.dry_run:
        _replace(path, (json.dumps(exam_data, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))
        if load_public(exam)['paper']:
            OUT.warn('公开导出已过期：改完后在本机重新运行 qb exam pool --exam %s' % exam)
    OUT.out('%s考卷 %s：%s' % ('（dry-run）' if args.dry_run else '已改', exam, '、'.join(changes)))
    return {'exam': exam, 'changes': changes, 'by': by, 'dry_run': bool(args.dry_run)}


# ---------------- 标签护栏（跨探究点挂载 / 收录，走 classify 完整 commit 链） ----------------
def _needs_label(iid, lesson_id, topic):
    return bool(topic) and not (Q.label_accepted(iid) and (Q.lesson_id_of(iid), Q.topic_of(iid)[0]) == (lesson_id, topic))


def _label_model(shared):
    if 'model' not in shared:
        from qbank import classify as C
        shared['model'] = C.Classifier()
    return shared['model']


def _teacher_label(iid, lesson_id, topic, note, model=None, dry_run=False):
    """跨探究点收录时写教师修改（完整 commit 护栏链，by=teacher）；同一探究点的已接受标签保留真实来源。"""
    from qbank import classify as C
    if not _needs_label(iid, lesson_id, topic):
        return False
    if Q.topic_of(iid)[1] in ('source', 'teacher'):
        raise CliError(2, '%s 已有其他探究点（%s），不能在题池里改；请使用修改标签' % (iid, Q.topic_of(iid)[0]))
    C.commit_label_decisions([{'id': iid, 'topic': topic, 'lesson_id': lesson_id, 'confidence': '高', 'reason': note}],
                             writer='teacher', model=model or _label_model({}), dry_run=dry_run)
    return True


def _agent_label(iid, lesson_id, topic, reason, confidence, model=None, dry_run=False):
    """跨探究点挂载（by=agent、confirmed=false，完整 commit 护栏链）；低置信按 §2.3-4 拒绝挂载。"""
    from qbank import classify as C
    if confidence == '低':
        raise CliError(2, '%s 置信度为低，拒绝挂载（AI 意见仅作建议，不落标签）' % iid)
    if not _needs_label(iid, lesson_id, topic):
        return False
    result = C.commit_label_decisions([{'id': iid, 'topic': topic, 'lesson_id': lesson_id,
                                        'reason': reason, 'confidence': confidence}],
                                      writer='agent', model=model or _label_model({}), dry_run=dry_run)
    if iid in result['protected_ids']:
        raise CliError(2, '%s 已有受保护的标签（教师/原书/金标准），不能在题池里挂载；请使用修改标签' % iid)
    return True


# ---------------- 决定读写：文件锁 + 批量契约（§2.4） ----------------
def _decision_path(exam):
    return os.path.join(public_dir(exam), '题池决定.json')


def _read_decision_doc(exam):
    return _read(_decision_path(exam))


def _normalized_doc(raw, exam):
    if raw is not None and not isinstance(raw, dict):
        raise CliError(3, '题池决定文件须为对象，原文件保持不变')
    decisions = {}
    for item, per in ((raw or {}).get('decisions') or {}).items():
        if not isinstance(per, dict):
            continue
        entries = {iid: _normalized_entry(e) for iid, e in per.items() if isinstance(e, dict)}
        if entries:
            decisions[item] = entries
    return {'schema': DECISION_SCHEMA, 'exam': exam, 'decisions': decisions,
            'feedback_schema': F.SCHEMA, 'feedback': F.records(raw)}


def _serialized_doc(doc):
    decisions = {}
    for item, per in doc['decisions'].items():
        entries = {iid: s for iid, e in per.items() if (s := _serialized_entry(e)) is not None}
        if entries:
            decisions[item] = entries
    result = {'schema': DECISION_SCHEMA, 'exam': doc['exam'], 'decisions': decisions}
    feedback = F.records(doc)
    if feedback:
        result.update(feedback_schema=F.SCHEMA, feedback=feedback)
    return result


@contextlib.contextmanager
def _decision_lock(path):
    """题池决定共用一把跨进程锁（fcntl，同 删除记录.json.lock 先例）；锁内完成读取→逐条检查→原子写。

    真实流程里决定写入要求题池已发布，目录必然存在；目录缺失只可能出现在 mock 掉公开根的
    单元测试里，那时不加锁直接放行（不做目录或文件的任何副作用）。"""
    if not os.path.isdir(os.path.dirname(path)):
        yield
        return
    try:
        fd = os.open(path + '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'r+') as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise CliError(3, '题池决定锁必须是普通文件')
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            yield
    except OSError as e:
        raise CliError(3, '无法锁定题池决定：%s' % e) from e


def _failed(entry, detail, action=None):
    return {'item': entry.get('item') if isinstance(entry, dict) else None,
            'id': entry.get('id') if isinstance(entry, dict) else None,
            'action': action if action is not None else (entry.get('action') if isinstance(entry, dict) else None),
            'result': 'failed', 'detail': detail, 'status': None, 'stars': None, 'label_written': False}


def _validate_common(entry, targets, writer):
    if not isinstance(entry, dict):
        raise CliError(2, '每条决定必须是对象')
    unknown = set(entry) - DECIDE_FIELDS
    if unknown:
        raise CliError(2, '决定有未知字段：%s' % '、'.join(sorted(unknown)))
    if writer != 'teacher' and {'resolve', 'review_revision'} & set(entry):
        raise CliError(2, '只有教师能裁决冲突和创建教师反馈')
    if 'resolve' in entry and type(entry['resolve']) is not bool:
        raise CliError(2, 'resolve 必须是布尔值')
    if entry.get('resolve') and entry.get('action') not in ('confirm', 'exclude'):
        raise CliError(2, '裁决仅支持收录或不收录')
    if 'review_revision' in entry and not entry.get('resolve'):
        raise CliError(2, 'review_revision 仅用于教师裁决')
    item_id = entry.get('item')
    if not isinstance(item_id, str) or item_id not in targets:
        raise CliError(2, '试卷里没有题号 %s' % item_id)
    stars = entry.get('stars')
    if stars is not None and (isinstance(stars, bool) or not isinstance(stars, int) or not 0 <= stars <= 5):
        raise CliError(2, '--stars 只能是 0–5（0 为清除星级）')
    if writer == 'agent' and entry.get('action') in ('confirm', 'exclude', 'star', 'add') + DECIDE_DIRECTIVES:
        reason, confidence = entry.get('reason'), entry.get('confidence')
        if not isinstance(reason, str) or not reason.strip():
            raise CliError(2, 'agent 决定必填 reason（一句话，引用题面证据）；缺省拒绝写入')
        if confidence not in ('高', '中', '低'):
            raise CliError(2, 'agent 决定必填 confidence（高/中/低）；缺省拒绝写入')
    return item_id


def _apply_one(exam, pool_items, targets, cand_ids, doc, entry, writer, shared, dry_run):
    """单条决定：校验 → 标签护栏 → 改归一化文档。输入无效抛 CliError；成功返回该条结果行。"""
    field = WRITER_FIELD[writer]
    item_id = _validate_common(entry, targets, writer)
    action = entry.get('action')
    iid = entry.get('id')
    stars, relabel = entry.get('stars'), bool(entry.get('relabel'))
    if action not in DECIDE_ACTIONS + DECIDE_FORGET:
        raise CliError(2, '未知决定动作：%r（允许 %s）' % (action, '/'.join(DECIDE_ACTIONS + DECIDE_FORGET)))
    if writer == 'agent' and action in ('unadd',) + DECIDE_FORGET:
        raise CliError(2, '只有教师可以撤挂载或清除整条决定；AI 清理自己的审核意见请使用 reset')
    if writer == 'agent' and action == 'add' and entry.get('confidence') not in ('高', '中'):
        raise CliError(2, '低置信 AI 意见仅作建议，拒绝挂载')
    if action == 'star' and stars is None:
        raise CliError(2, 'star 需要 --stars 1–5（0 为清除星级）')
    if action in ('reset', 'unadd', 'reset-all') and stars is not None:
        raise CliError(2, '%s 不带星级' % action)
    if relabel and action not in ('confirm', 'add'):
        raise CliError(2, 'relabel 只适用于 confirm/add')
    if not isinstance(iid, str) or not iid:
        raise CliError(2, '决定缺少题目 ID（id）')
    Q.require_active(iid)
    per = doc['decisions'].get(item_id) or {}
    has_entry = iid in per
    in_pool = iid in cand_ids.get(item_id, set())
    if action == 'add':
        if iid not in Q.index_by_id():
            raise CliError(2, '题库中不存在的题目：%s' % iid)
        if not Q.usable(iid):
            raise CliError(2, '%s 当前不可用，不能挂载到题池' % iid)
    elif action in ('unadd',) + DECIDE_FORGET:
        if not has_entry:
            raise CliError(2, '%s 在 %s 题池没有决定条目可删除' % (iid, item_id))
    elif not in_pool and not has_entry:
        raise CliError(2, '%s 不在 %s 的题池候选里' % (iid, item_id))
    target = targets[item_id]
    norm = _normalized_entry(per.get(iid))
    previous_side = dict(norm.get(field) or {})
    prepared = F.prepare_resolution(exam, target, iid, norm, entry, doc) if entry.get('resolve') else None
    if prepared and prepared['replay']:
        saved = prepared['record']
        return {'item': item_id, 'id': iid, 'action': action, 'result': 'ok', 'detail': '此裁决已保存',
                'status': saved['teacher_status'], 'stars': (norm.get('teacher') or {}).get('stars'),
                'label_written': False, 'feedback_id': saved['id']}
    # 标签护栏：挂载（add）恒带副作用；教师确认沿用旧行为；AI 仅显式 relabel。失败则整条不落。
    label_written = False
    needs = _needs_label(iid, target.get('lesson_id'), target.get('topic'))
    wants = action == 'add' or (action == 'confirm' and (relabel or writer == 'teacher'))
    if wants and needs and target.get('topic'):
        label_written = True
        model = _label_model(shared)
        if writer == 'agent':
            _agent_label(iid, target['lesson_id'], target['topic'], entry.get('reason', '').strip(),
                         entry.get('confidence'), model=model, dry_run=dry_run)
        else:
            _teacher_label(iid, target['lesson_id'], target['topic'],
                           '教师修改标签并收录到试卷题池（%s %s）' % (exam, target.get('label') or item_id),
                           model=model, dry_run=dry_run)
    if action in ('unadd',) + DECIDE_FORGET:
        per = {k: v for k, v in per.items() if k != iid}
        side_status, side_stars = None, None
    elif action == 'reset':
        norm[field] = None            # 只清写入方状态字段，不动 added 与对方字段
        norm['resolution'] = None
        side_status, side_stars = None, None
    else:
        side = dict(norm.get(field) or {})
        if action in ('confirm', 'exclude', 'add'):
            side['status'] = 'excluded' if action == 'exclude' else 'confirmed'
        if action == 'add':
            norm['added'] = True
            if norm.get('added_by') != 'teacher':
                norm['added_by'] = writer
        if writer == 'teacher' and action in ('confirm', 'add') and norm['added']:
            norm['added_by'] = 'teacher'
        if action == 'star' and stars == 0:
            side.pop('stars', None)
        elif stars is not None:
            side['stars'] = stars
        if writer == 'agent':
            side.update(reason=entry['reason'].strip(), confidence=entry['confidence'])
        side['at'] = now()
        norm[field] = side if side.get('status') or side.get('stars') is not None else None
        side_status, side_stars = (norm[field] or {}).get('status'), (norm[field] or {}).get('stars')
        if not prepared and (writer == 'agent' and previous_side != (norm[field] or {}) or
                             writer == 'teacher' and previous_side.get('status') != side_status):
            norm['resolution'] = None
    feedback_id = F.finish_resolution(norm, prepared, doc) if prepared else None
    if any((norm.get('added'), norm.get('teacher'), norm.get('agent_review'))) and action not in ('unadd',) + DECIDE_FORGET:
        per[iid] = norm
    else:
        per.pop(iid, None)
    if per:
        doc['decisions'][item_id] = per
    else:
        doc['decisions'].pop(item_id, None)
    _sync_cand(cand_ids, pool_items, doc, item_id)
    label_note = ''
    if label_written:
        label_note = '，已保存教师修改' if writer == 'teacher' else '，已写入 agent 侧标签'
    return {'item': item_id, 'id': iid, 'action': action, 'result': 'ok',
            'detail': '%s → %s%s' % (action, side_status or 'auto', label_note),
            'status': side_status, 'stars': side_stars, 'label_written': label_written,
            **({'feedback_id': feedback_id} if feedback_id else {})}


def _sync_cand(cand_ids, pool_items, doc, item_id):
    """候选成员 = built 候选 ∪ 当前挂载（added）条目；内置候选不因 unadd 丢失。"""
    base = {c['id'] for c in (pool_items.get(item_id) or {}).get('candidates', [])}
    base |= {i for i, e in (doc['decisions'].get(item_id) or {}).items() if e.get('added')}
    cand_ids[item_id] = base


def _expand_directive(exam, pool_items, targets, doc, entry, writer):
    """exclude-all / exclude-below 便捷指令展开成逐条 exclude，与单条走同一通道。"""
    action = entry.get('action')
    item_id = _validate_common(entry, targets, writer)
    if action == 'exclude-below':
        below = entry.get('below')
        if isinstance(below, bool) or not isinstance(below, (int, float)):
            raise CliError(2, 'exclude-below 需要数值阈值 below（匹配分 0–100）')
    per = doc['decisions'].get(item_id) or {}
    cands = merge(pool_items.get(item_id), per, targets.get(item_id))
    if action == 'exclude-all':
        rows = [c for c in cands if c['status'] != 'excluded']
    else:
        rows = [c for c in cands if c['status'] != 'excluded' and (c.get('score') or 0) < entry['below']]
    if not rows:
        raise CliError(2, '%s 没有可展开的候选（%s）' % (item_id, action))
    return [{'item': item_id, 'id': c['id'], 'action': 'exclude', 'reason': entry.get('reason'),
             'confidence': entry.get('confidence'), '_via': action} for c in rows]


@Q.serialized_write
def apply_decisions(exam, entries, writer='teacher', dry_run=False, strict=False):
    """共用写入口：锁内校验/合并；预演在请求内模拟标签，所有业务文件只读。"""
    with Q.preview_topic_tags(dry_run):
        return _apply_decisions(exam, entries, writer, dry_run, strict)


def _apply_decisions(exam, entries, writer, dry_run, strict):
    """题池决定批量契约（§2.4）：逐条独立校验、逐条返回结果，部分成功是文档化语义。

    entries: [{'item','id','action': confirm|exclude|star|reset|add|unadd|reset-all|exclude-all|exclude-below,
               'stars'?, 'reason'?, 'confidence'?, 'relabel'?, 'below'?}]
    writer='teacher' 写 teacher 字段（CLI/网页）；'agent' 只写 agent_review（必填 reason 与高/中/低
    confidence，教师字段不可被覆盖）。strict=True 时首条无效输入直接抛 CliError（单条调用语义）。
    返回 {'results': [{item,id,action,result: ok|failed,detail,status,stars,label_written}…],
          'applied': n, 'shortage_warnings': […], 'unmatched_notes': […], 'written': 路径|None, 'dry_run': bool}
    未匹配探究点（topic_state=='unmatched'）的题不进 shortage_warnings，只记 informational 的 unmatched_notes。
    """
    exam = safe_exam(exam)
    if writer not in WRITER_FIELD:
        raise CliError(2, 'writer 只能是 teacher 或 agent：%r' % writer)
    if not isinstance(entries, list) or not entries:
        raise CliError(2, 'decisions 须为非空数组')
    pub = load_public(exam)
    if not pub['paper'] or not pub['pool']:
        raise CliError(2, '%s 还没有题池：先在本机运行 qb exam pool --exam %s' % (exam, exam))
    pool_items = pub['pool']['items']
    targets = {it['id']: it for it in pub['paper']['items']}
    strict_pool = bool((pub['paper'] or {}).get('pool_confirmed_only'))
    min_pool = cfg().get('min_pool', 5)
    results, applied, touched = [], 0, set()

    def run(doc, cand_ids, shared):
        nonlocal applied
        for entry in entries:
            action = entry.get('action') if isinstance(entry, dict) else None
            if action in DECIDE_DIRECTIVES:
                try:
                    rows = _expand_directive(exam, pool_items, targets, doc, entry, writer)
                except CliError as e:
                    if strict:
                        raise
                    results.append(_failed(entry, e.message))
                    continue
                for row_in in rows:
                    via = row_in.pop('_via')
                    try:
                        row = _apply_one(exam, pool_items, targets, cand_ids, doc, row_in, writer, shared, dry_run)
                        row['detail'] = '批量指令 %s 展开；%s' % (via, row['detail'])
                    except CliError as e:
                        if strict:
                            raise
                        row = _failed(row_in, e.message)
                    if row['result'] == 'ok':
                        applied += 1
                        touched.add(row.get('item'))
                    results.append(row)
                continue
            try:
                row = _apply_one(exam, pool_items, targets, cand_ids, doc, entry, writer, shared, dry_run)
            except CliError as e:
                if strict:
                    raise
                row = _failed(entry, e.message)
            if row['result'] == 'ok':
                applied += 1
                touched.add(row.get('item'))
            results.append(row)

    path = _decision_path(exam)
    shared, written = {}, None
    if dry_run:
        doc = _normalized_doc(_read_decision_doc(exam), exam)
        run(doc, _cand_ids(pool_items, doc), shared)
    else:
        from qbank import classify as C
        with _decision_lock(path), C._restore_on_error(Q.path('topic_tags'), Q.path('classification_pending'), path):
            doc = _normalized_doc(_read_decision_doc(exam), exam)
            cand_ids = _cand_ids(pool_items, doc)
            run(doc, cand_ids, shared)
            if applied:
                written = _atomic(path, _serialized_doc(doc))
    warnings, unmatched_notes = [], []
    for item_id in sorted(t for t in touched if t):
        target = targets.get(item_id) or {}
        cands = merge(pool_items.get(item_id), doc['decisions'].get(item_id) or {}, targets.get(item_id), strict_pool)
        n = sum(1 for c in cands if _active_candidate(c, strict_pool))
        if target.get('topic_state') == 'unmatched':
            unmatched_notes.append('%s 未匹配探究点：相似度候选 %d 道（需教师确认）' % (item_id, len(cands)))
            continue
        if n < min_pool:
            warnings.append('%s 活动题池 %d 道，不足 min_pool=%d（如实报缺，不用其他探究点凑数）' % (item_id, n, min_pool))
    return {'exam': exam, 'writer': writer, 'results': results, 'applied': applied,
            'shortage_warnings': warnings, 'unmatched_notes': unmatched_notes, 'written': written, 'dry_run': bool(dry_run)}


def _cand_ids(pool_items, doc):
    """候选成员 = built 候选 ∪ 当前挂载（added）条目；决定处理过程中逐条维护。"""
    ids = {}
    for item in set(pool_items) | set(doc['decisions']):
        _sync_cand(ids, pool_items, doc, item)
    return ids


def apply_decision(exam, entry, writer='teacher'):
    """WS2 公共接口（§6.2 先行约定）：应用一条决定；无效输入抛 CliError，成功返回该条结果 dict。"""
    result = apply_decisions(exam, [entry], writer=writer, strict=True)
    return dict(result['results'][0], written=result['written'])


def cmd_decide(args):
    exam = safe_exam(args.exam)
    if getattr(args, 'batch', None):
        for flag in ('item', 'id', 'action', 'stars', 'below', 'relabel'):
            if getattr(args, flag, None):
                raise CliError(2, '--batch 与单条参数（--%s）不能混用' % flag.replace('_', '-'))
        try:
            with open(args.batch, encoding='utf-8') as f:
                spec = json.load(f)
        except (OSError, ValueError) as e:
            raise CliError(2, '无法读取批量决定文件：%s（%s）' % (args.batch, e)) from e
        entries = spec.get('decisions') if isinstance(spec, dict) else None
        if not isinstance(entries, list) or not entries:
            raise CliError(2, '批量决定文件须含非空 decisions 数组：%s' % args.batch)
        result = apply_decisions(exam, entries, writer='teacher', dry_run=args.dry_run)
        for w in result['shortage_warnings']:
            OUT.warn(w)
        for note in result['unmatched_notes']:
            OUT.out(note)
        OUT.out('%s批量决定：成功 %d 条 / 返回 %d 条' % ('（dry-run）' if result['dry_run'] else '',
                                                        result['applied'], len(result['results'])))
        return result
    if not (args.item and args.action):
        raise CliError(2, '单条决定需要 --item 与 --action；批量请用 --batch 决定.json')
    entry = {'item': args.item, 'action': args.action}
    if args.id:
        entry['id'] = args.id
    elif args.action not in DECIDE_DIRECTIVES:
        raise CliError(2, '单条决定需要 --id')
    if args.stars is not None:
        entry['stars'] = args.stars
    if getattr(args, 'below', None) is not None:
        entry['below'] = args.below
    if getattr(args, 'relabel', False):
        entry['relabel'] = True
    result = apply_decisions(exam, [entry], writer='teacher', dry_run=args.dry_run, strict=True)
    if args.action in DECIDE_DIRECTIVES:
        for w in result['shortage_warnings']:
            OUT.warn(w)
        for note in result['unmatched_notes']:
            OUT.out(note)
        OUT.out('%s%s %s：展开 %d 条（成功 %d 条）' % ('（dry-run）' if args.dry_run else '',
                                                      args.item, args.action, len(result['results']), result['applied']))
        return {'exam': exam, 'item': args.item, 'id': None, 'action': args.action, 'results': result['results'],
                'applied': result['applied'], 'shortage_warnings': result['shortage_warnings'], 'dry_run': bool(args.dry_run)}
    row = result['results'][0]
    status = row['status'] or 'auto'
    OUT.out('%s%s %s → %s%s' % ('（dry-run）' if args.dry_run else '', args.item, args.id, status,
                                '，已保存教师修改' if row['label_written'] else ''))
    for note in result['unmatched_notes']:
        OUT.out(note)
    return {'exam': exam, 'item': args.item, 'id': args.id, 'action': args.action, 'status': status,
            'stars': row['stars'], 'label_written': row['label_written'], 'dry_run': bool(args.dry_run)}


# ---------------- 出卷过期指纹（§4.3） ----------------
def pool_fingerprint(exam):
    """有效题池内容指纹：每题 (试卷题号, [(id, layer, 生效status, stars, added, 当前有效 lesson/topic)]) 规范化 sha256。
    决定、标签、删除态任一变化都会改变指纹；文件 mtime 不参与。没有题池时返回 None。"""
    exam = safe_exam(exam)
    pub = load_public(exam)
    if not pub['pool']:
        return None
    decisions = (pub['decisions'] or {}).get('decisions', {})
    targets = {it['id']: it for it in (pub['paper'] or {}).get('items', [])}
    rows = []
    for item_id in sorted(pub['pool']['items']):
        target = targets.get(item_id) or {}
        cands = []
        for c in merge(pub['pool']['items'][item_id], decisions.get(item_id) or {}, target,
                       bool((pub['paper'] or {}).get('pool_confirmed_only'))):
            cands.append([c['id'], c['layer'], c['status'], c.get('stars'), bool(c.get('added_effective')), c['active'],
                          Q.lesson_id_of(c['id']), Q.topic_of(c['id'])[0]])
        rows.append([item_id, sorted(cands)])
    blob = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()


def _selection_metadata_path(exam):
    return os.path.join(Q.path('profiles'), safe_exam(exam), '选题元数据.json')


def record_selection_metadata(exam, scope=None):
    """qb select 成功后写 学情档案/<考次>/选题元数据.json：{pool_fingerprint, scope, at}。没有题池时不写。"""
    exam = safe_exam(exam)
    fp = pool_fingerprint(exam)
    if fp is None:
        return None
    if scope is None:
        try:
            scope = (load_private(exam) or {}).get('scope')
        except CliError:
            scope = None
    at = now()
    path = _selection_metadata_path(exam)
    _replace(path, (json.dumps({'pool_fingerprint': fp, 'scope': scope, 'at': at},
                               ensure_ascii=False, indent=1) + '\n').encode('utf-8'))
    return {'path': path, 'pool_fingerprint': fp, 'scope': scope, 'at': at}


def pool_stale(exam):
    """当前题池指纹与选题元数据比对；无元数据、无私有根或无题池时返回 None（不提示）。"""
    exam = safe_exam(exam)
    try:
        meta = _read(_selection_metadata_path(exam))
    except CliError:
        return None
    if not isinstance(meta, dict) or not meta.get('pool_fingerprint'):
        return None
    fp = pool_fingerprint(exam)
    if fp is None:
        return None
    return {'stale': fp != meta['pool_fingerprint'], 'stored_at': meta.get('at'), 'scope': meta.get('scope')}


def add_args(parser, command):
    parser.add_argument('--exam', required=command != 'list')
    if command == 'edit':
        parser.add_argument('--item'); parser.add_argument('--lesson-id'); parser.add_argument('--topic')
        parser.add_argument('--full', type=_number); parser.add_argument('--final'); parser.add_argument('--difficulty')
        parser.add_argument('--answer-latex'); parser.add_argument('--solution-latex')
        parser.add_argument('--full-total', type=_number); parser.add_argument('--date'); parser.add_argument('--scope', nargs='*')
        parser.add_argument('--by', choices=['agent', 'teacher'])
        parser.add_argument('--unmatched', action='store_true', help='词表里没有合适的探究点：标为未匹配，题池改用题干相似度兜底候选（与 --lesson-id/--topic 互斥）')
        parser.add_argument('--confirmed-only', help='yes/no：出卷只用确认过的同类题')
    if command == 'decide':
        parser.add_argument('--item'); parser.add_argument('--id')
        parser.add_argument('--action', choices=['confirm', 'exclude', 'reset', 'star', 'add', 'unadd', 'reset-all',
                                                 'exclude-all', 'exclude-below'])
        parser.add_argument('--stars', type=int); parser.add_argument('--below', type=int, help='匹配分阈值（exclude-below 用）')
        parser.add_argument('--relabel', action='store_true', help='confirm/add 跨探究点时顺带经完整护栏写标签')
        parser.add_argument('--batch', help='批量决定 JSON：{"decisions":[{item,id,action,…}]}，逐条校验、逐条返回、部分成功')
