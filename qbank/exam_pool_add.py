"""exam_pool_add.py — 教师录入（pool-add）：把教师手上的题贴 LaTeX 入库并挂载到试卷题池（方案 §3）。

    python3 qb exam pool-add --exam 周考03 --item q05 --stem-latex … [--options-latex A内容 B内容 C内容 D内容] \
        --type 解答题 --difficulty 基础 [--full 4] [--answer-latex …] [--solution-latex …] [--note …] [--dry-run]

解答硬规则（§3.4）：--answer-latex / --solution-latex 只能来自参考答案或教师本人解答；留空的题在教师版
渲染“原书未给出。”（bank.py 的兜底机制不变，不编造答案、解析或出处）。

基本路径（§3.1）：单题 qitem tex 落盘 题库/教师录入/<考次>/zb-<题号>-<时间戳>.tex（ingest.source_file 的
第二个原件根例外，仿收件箱先例）；入库输出 <题库根>/教师录入/<文档id>.json 并进 index；
source={provider:'教师录入', level:'strong'}；ID 按现有规则 zb-<净化文件名>-001。标签按写入方
by=teacher / by=agent 走 qbank/classify.py 的完整 commit 护栏链，决定写
{added:true, <by>:{status:'confirmed',…}}（apply_decision action='add'，文件锁在 WS1 内部）。

事务结构（§3.2）：全量预检零写盘（生成题数据 → validate_item → 临时目录 compile_tex → dedupe 比较
→ 标签护栏预演 → 决定写入演练）→ journal 发布（原件 tex、文档 JSON、索引、主题标注、决定文件）。
中途失败按 journal 逆序回滚（撤文件 + 重算索引），并如实列出已回滚项与残留。index 是派生状态，
回滚时统一在文件撤完后重算一次。dry_run 是纯预演：跑完整个预检但零落盘。

dedupe 非破坏性分支（§3.3）：只比题干/选项/小问（dedupe.py 的 statement/fingerprint），不比答案解析。
命中重复时：旧题当前可用且新内容无新增/冲突 → 撤草稿不入库，改对旧 ID 写挂载（remount）；其余
（旧题不可用、新题补了旧题没有的答案或解析、内容冲突）→ 保留新题，元素写
duplicate_review={of:<旧id>, resolution:'keep', by, reason}（bank.usable 的逃生口），并给出与旧题的
字段差异清单。

CLI / 网页固定 writer='teacher'；MCP 固定 writer='agent'（§2.2：agent 挂载必填引用题面证据的 reason，
confidence 恒为“高”——录入动作本身确定性高；低置信本来就不该录入）。
"""
import copy
import datetime
import glob
import hashlib
import os
import re
import tempfile
from pathlib import Path

from qbank import bank as Q
from qbank import classify as C
from qbank import dedupe as D
from qbank import exam_pool as P
from qbank import ingest as I
from qbank.envelope import CliError, OUT

TEX_DIR = ('题库', '教师录入')          # 原件 tex 落点：仓库内 题库/教师录入/<考次>/（进 Git，见 §3.1）
DOC_SUBDIR = '教师录入'                 # 文档 JSON 落点：<bank_dir>/教师录入/
PROVIDER = '教师录入'
ADAPTER = 'exam_pool_add'
CHOICE_TYPES = ('选择题', '单选题', '多选题')
DIFFICULTIES = ('基础', '中档', '较难')
QUOTE_RE = re.compile(r'[“「『"\']([^”」』"\']{4,})[”」』"\']')
WS2_RESULT_KEYS = ('ok', 'id', 'exam', 'item', 'doc_json', 'source_tex', 'duplicate',
                   'label_written', 'decision_written', 'warnings', 'rolled_back', 'dry_run')


def _norm(text):
    return re.sub(r'\s+', '', text or '')


def _sanitize(value):
    return re.sub(r'[^A-Za-z0-9一-鿿_.-]', '-', value)


def _lesson_chapter(lid):
    section = (lid or '').split('-', 1)[1] if lid and '-' in lid else ''
    m = re.match(r'\d+', section)
    return int(m.group()) if m else None


def _tex_filename(exam, item):
    """题库/教师录入/<考次>/zb-<题号>-<时间戳>.tex；同一秒撞名时补 -2…-11。"""
    base = 'zb-%s-%s' % (_sanitize(item), datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
    directory = os.path.join(Q.ROOT, TEX_DIR[0], TEX_DIR[1], exam)
    for suffix in [''] + ['-%d' % n for n in range(2, 12)]:
        if not os.path.exists(os.path.join(directory, base + suffix + '.tex')):
            return base + suffix + '.tex'
    raise CliError(2, '同一秒同名录入文件过多：%s' % base)


def _clean_options(values):
    out = [re.sub(r'^\s*' + label + r'[.．]\s*', '', (value or '')).strip()
           for label, value in zip('ABCD', values)]
    if any(not v for v in out):
        raise CliError(2, '选项内容为空：四个选项都要给内容（可带可不带 “A.” 前缀）')
    return out


def _qitem_tex(iid, qtype, difficulty, section, stem, options, answer, solution, full):
    attrs = ['id=%s' % iid, 'type=%s' % qtype, 'difficulty=%s' % difficulty]
    if section:
        attrs.append('section=%s' % section)
    if full is not None:
        attrs.append('full=%g' % full)
    parts = ['\\begin{qitem}[%s]\n' % ','.join(attrs), stem.strip(), '\n']
    if options:
        parts.append('\\options{%s}{%s}{%s}{%s}\n' % tuple(options))
    if answer and answer.strip():
        parts.append('\\answer{%s}\n' % answer.strip())
    if solution and solution.strip():
        parts.append('\\solution{%s}\n' % solution.strip())
    parts.append('\\end{qitem}\n')
    return ''.join(parts)


def _agent_reason(note, stem_text):
    """agent 挂载必填的引证据 reason（§2.2）；note 优先，否则摘录题干片段（保证证据词命中）。"""
    if isinstance(note, str) and note.strip():
        return note.strip()
    fragment = _norm(stem_text)[:40]
    return '教师录入贴题补池，题干片段“%s”与目标探究点一致' % fragment


def _content_diffs(new_item, old_item):
    """与旧题的答案/解析字段差异清单（dedupe 不比这两项，新增或冲突都要展示）。"""
    rows = []
    for field in ('answer', 'solution'):
        new_value = (new_item.get(field) or {}).get('latex')
        old_value = (old_item.get(field) or {}).get('latex')
        if _norm(new_value) != _norm(old_value):
            rows.append({'field': field, 'old': old_value, 'new': new_value})
    return rows


def _existing_items():
    items = []
    for filename in glob.glob(os.path.join(Q.bank_dir(), '*', '*.json')):
        if os.path.basename(filename) == 'index.json':
            continue
        items.extend(I.read_json(filename).get('items', []))
    return items


def _label_guard(mount_id, lesson_id, topic, writer, reason_text, row, guard_text):
    """标签护栏预演（§3.2）：等价于 commit 写入链上的词表闭集、受保护与 agent 证据检查，零写盘。

    新题的 row 是合成行（前缀 zb、词表 section）；旧题用真实 index 行。发布后的真实挂载仍会走
    exam_pool 的完整 commit 链，这里是把可预见的失败前置到零写盘阶段。"""
    topic_now, by_now = Q.topic_of(mount_id)
    if writer == 'teacher':
        if by_now in ('source', 'teacher'):
            raise CliError(2, '%s 已有其他探究点（%s），不能在题池里改；请使用修改标签' % (mount_id, topic_now))
    else:
        tag = Q.load_topic_tags().get(mount_id, {})
        gold_ids = {g['id'] for g in C._read(Q.path('classification_gold'), {'items': []})['items']}
        if C._protected(tag) or row.get('topic') or mount_id in gold_ids:
            raise CliError(2, '%s 已有受保护的标签（教师/原书/金标准），不能在题池里挂载；请使用修改标签' % mount_id)
    vocab = Q.load_vocab()
    if writer == 'teacher':
        closed = any(t['lesson_id'] == lesson_id and t['topic'] == topic for t in vocab['topics'])
    else:
        lessons = list(dict.fromkeys(t['lesson_id'] for t in vocab['topics']))
        if row.get('section'):
            scope = set(C.lessons_in_scope(row, lessons))
        else:
            scope = {lid for lid in lessons if _lesson_chapter(lid) == row.get('chapter')}
        closed = any((t['lesson_id'], t['topic']) == (lesson_id, topic) for t in vocab['topics'] if t['lesson_id'] in scope)
    if not closed:
        raise CliError(2, '探究点不在该题的候选课时词表内：%s / %s' % (mount_id, (lesson_id, topic)))
    if writer == 'agent':
        evidence = {g for g in C._grams(reason_text) if re.search(r'[\w一-鿿]{2}', g)}
        quoted = QUOTE_RE.findall(reason_text)
        plain = C._normalized(guard_text).replace('$', '')
        math_evidence = any(re.search(r'[a-zA-Z0-9]', q) and re.sub(r'\s+', '', q).lower().replace('$', '') in plain
                            for q in quoted)
        if not evidence.intersection(C._grams(guard_text)) and not math_evidence:
            raise CliError(2, '%s 的 reason 没有引用题干关键词' % mount_id)


def _refresh_bank_index():
    """重算 index.json 与待修清单。extract_quanpin 的 SYS_ROOT / OUT 在导入时钉死了真实仓库根，
    测试改根时先对齐再调——与 ingest.commit_data 临时改 X.OUT 是同一先例。"""
    from qbank import extract_quanpin as X
    from qbank import source as S
    saved = (X.SYS_ROOT, X.OUT)
    X.SYS_ROOT, X.OUT = Q.ROOT, Q.bank_dir()
    try:
        return S.refresh_index()
    finally:
        X.SYS_ROOT, X.OUT = saved


def _ensure_dir(path):
    """逐级创建目录，返回由我新建的目录列表（叶子在前，回滚时按序 rmdir）。"""
    created = []
    cursor = path
    while cursor and not os.path.isdir(cursor):
        created.append(cursor)
        parent = os.path.dirname(cursor)
        if parent == cursor:
            break
        cursor = parent
    os.makedirs(path, exist_ok=True)
    return created


def _rmdirs(dirs):
    for d in dirs:
        try:
            os.rmdir(d)
        except OSError:
            pass


def _unlink(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _rollback(journal):
    """按 journal 逆序撤销；索引是派生状态，文件撤完后统一重算一次。返回 (已回滚, 残留)。"""
    rolled, residual = [], []
    reindex_needed = False
    for entry in reversed(journal):
        reindex_needed = reindex_needed or entry.get('reindex', False)
        try:
            if entry.get('undo'):
                entry['undo']()
            rolled.append(entry['step'])
        except Exception as e:  # 回滚自身失败要如实报残留，不再抛
            residual.append('%s（%r）' % (entry['step'], e))
    if reindex_needed:
        try:
            _refresh_bank_index()
            rolled.append('重算索引')
        except Exception as e:
            residual.append('重算索引（%r）' % e)
    return rolled, residual


def _publish_fail(journal, message):
    rolled, residual = _rollback(journal)
    suffix = '；已回滚：%s' % '、'.join(rolled) if rolled else ''
    if residual:
        suffix += '；回滚残留：%s' % '、'.join(residual)
    raise CliError(2, message + suffix, {'rolled_back': rolled, 'residual': residual})


@Q.serialized_write
def pool_add(exam, item, stem_latex, *, options_latex=None, qtype, difficulty,
             full=None, answer_latex=None, solution_latex=None, note=None,
             writer='teacher', dry_run=False) -> dict:
    """教师录入一题并挂载到 exam/item 的题池。成功返回契约 dict；失败抛 CliError(2)。

    返回：{ok, id, exam, item, doc_json, source_tex, duplicate: None|{of,resolution,reason,diffs},
           label_written, decision_written, warnings, rolled_back, dry_run}
    dry_run=True 纯预演零落盘；发布阶段失败抛 CliError 并在 data 里给 rolled_back / residual。
    """
    result = dict.fromkeys(WS2_RESULT_KEYS)
    warnings, journal = [], []

    def finish(**fields):
        out = dict(result, ok=True, warnings=warnings, rolled_back=[])
        out.update(fields)
        return out

    # ---------- 输入校验（零写盘） ----------
    exam = P.safe_exam(exam)
    if writer not in ('teacher', 'agent'):
        raise CliError(2, 'writer 只能是 teacher 或 agent：%r' % writer)
    if not isinstance(stem_latex, str) or not stem_latex.strip():
        raise CliError(2, '题干（--stem-latex）不能为空')
    if qtype not in I.TYPES:
        raise CliError(2, '题型必须是 %s：%r' % ('/'.join(I.TYPES), qtype))
    if difficulty not in DIFFICULTIES:
        raise CliError(2, '难度必须是 %s（题库题没有“压轴”，压轴是试卷题属性）' % '/'.join(DIFFICULTIES))
    if full is not None and (isinstance(full, bool) or not isinstance(full, (int, float)) or not 0 < full <= 150):
        raise CliError(2, '--full 分值必须在 0～150 之间')
    if note is not None and not isinstance(note, str):
        raise CliError(2, '--note 必须是字符串')
    options = None
    if qtype in CHOICE_TYPES:
        if not isinstance(options_latex, (list, tuple)) or len(options_latex) != 4:
            raise CliError(2, '选择题必须用 --options-latex 给出四个选项内容')
        options = _clean_options(options_latex)
    elif options_latex:
        raise CliError(2, '%s 不能带选项（--options-latex 只用于选择题）' % qtype)
    pub = P.load_public(exam)
    if not pub['paper'] or not pub['pool']:
        raise CliError(2, '%s 还没有题池：先在本机运行 qb exam pool --exam %s' % (exam, exam))
    target = next((i for i in pub['paper']['items'] if i['id'] == item), None)
    if target is None:
        raise CliError(2, '试卷里没有题号 %s' % item)
    lesson_id, topic = target.get('lesson_id'), target.get('topic')
    section = chapter = None
    if topic:
        vocab_entry = next((t for t in Q.load_vocab()['topics']
                            if t['lesson_id'] == lesson_id and t['topic'] == topic), None)
        if vocab_entry is None:
            raise CliError(2, '探究点不在词表里：%s / %s（合法值见 qb exam show 或 分类/探究点.json）' % (lesson_id, topic))
        section = vocab_entry.get('section')
        chapter = int(section.split('.')[0]) if section and re.fullmatch(r'\d+(?:\.\d+)*', section) else _lesson_chapter(lesson_id)
    else:
        warnings.append('试卷题 %s 未定探究点，未写标签；只挂载 added' % item)

    # ---------- 生成题数据 + validate_item（parse_tex 内含） ----------
    name = _tex_filename(exam, item)
    stem_name = _sanitize(name[:-4])
    iid = 'zb-%s-001' % stem_name
    doc_id = 'zb-%s' % stem_name
    tex_path = os.path.join(Q.ROOT, TEX_DIR[0], TEX_DIR[1], exam, name)
    rel_tex = '/'.join((TEX_DIR[0], TEX_DIR[1], exam, name))
    doc_path = os.path.join(Q.bank_dir(), DOC_SUBDIR, doc_id + '.json')
    rel_doc = os.path.relpath(doc_path, Q.ROOT)
    if iid in Q.index_by_id():
        raise CliError(2, '题目 ID 已存在：%s（同一题一秒内重复录入？换 --item 或稍候再试）' % iid)
    if os.path.exists(doc_path):
        raise CliError(2, '文档 JSON 目标已存在：%s' % rel_doc)
    text = _qitem_tex(iid, qtype, difficulty, section, stem_latex, options, answer_latex, solution_latex, full)
    items = I.parse_tex(text, stem_name)
    assert len(items) == 1 and items[0]['id'] == iid
    new_item = items[0]
    if chapter is not None:
        new_item['chapter'] = new_item.get('chapter') or chapter
    digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
    evidence = {'kind': '教师录入', 'exam': exam, 'item': item, 'note': note}
    if full is not None:
        evidence['full'] = full
    new_item['source'] = I.source_info(rel_tex, digest, PROVIDER, 'pool-add %s %s' % (exam, item), evidence, ADAPTER)
    data = I.document(doc_id, 'zb', '教师录入·%s' % exam, rel_tex, [new_item], section)
    data['tex_source'] = text

    # ---------- 临时目录编译 ----------
    with tempfile.TemporaryDirectory(prefix='qb-pooladd-') as tmp:
        I.compile_data(data, Path(tmp), {})

    # ---------- dedupe 比较（不落库） ----------
    probe = copy.deepcopy(new_item)
    D.mark_duplicates([probe], _existing_items())
    old_item = None
    duplicate = None
    if probe.get('duplicate_of'):
        old_id = probe['duplicate_of']
        old_item, _ = Q.get_item(old_id)
        diffs = _content_diffs(new_item, old_item)
        if Q.usable(old_id) and not diffs:
            duplicate = {'of': old_id, 'resolution': 'remount',
                         'reason': '与 %s 题干一致且无解答新增，撤草稿改挂旧题' % old_id, 'diffs': []}
        else:
            cause = '旧题当前不可用' if not Q.usable(old_id) else \
                ('新题补充了旧题没有的解答' if any(d['old'] is None for d in diffs) else '新题解答与旧题不一致')
            duplicate = {'of': old_id, 'resolution': 'keep',
                         'reason': '与 %s 题干一致，但%s' % (old_id, cause), 'diffs': diffs}
            new_item['duplicate_of'] = old_id
            new_item['duplicate_review'] = {'of': old_id, 'resolution': 'keep', 'by': writer,
                                            'reason': duplicate['reason']}
            warnings.append('%s；已保留新题（duplicate_review.keep）' % duplicate['reason'])

    remount = bool(duplicate and duplicate['resolution'] == 'remount')
    mount_id = duplicate['of'] if remount else iid

    # ---------- 标签护栏预演 + 决定写入演练 ----------
    reason_text = _agent_reason(note, (new_item['stem']['plain'] or new_item['stem']['latex'])) if writer == 'agent' else None
    needs_label = bool(topic) and P._needs_label(mount_id, lesson_id, topic)
    if needs_label:
        if remount:
            row = Q.index_by_id()[mount_id]
            guard_text = C._text(old_item)
        else:
            row = {'id': iid, 'prefix': 'zb', 'file': rel_doc, 'section': section, 'lesson': None,
                   'chapter': chapter, 'topic': None}
            guard_text = C._text(new_item)
        _label_guard(mount_id, lesson_id, topic, writer, reason_text, row, guard_text)
    entry = {'item': item, 'id': mount_id, 'action': 'add', 'relabel': True}
    if writer == 'agent':
        entry.update(reason=reason_text, confidence='高')
    if remount:
        # 旧题已入库，决定写入可以在副本上真演练（dry_run 不写标签、不写决定）。
        P.apply_decisions(exam, [entry], writer=writer, dry_run=True, strict=True)
    if dry_run:
        return finish(id=mount_id, exam=exam, item=item,
                      doc_json=None if remount else rel_doc, source_tex=None if remount else rel_tex,
                      duplicate=duplicate, label_written=False, decision_written=None, dry_run=True)

    # ---------- journal 发布 ----------
    if remount:
        # 撤草稿：不入库、不落 tex，只对旧 ID 写标签 + 挂载决定。
        pass
    else:
        try:
            tex_dirs = _ensure_dir(os.path.dirname(tex_path))
            P._replace(tex_path, text.encode('utf-8'), mode=0o644)
        except (OSError, CliError) as e:
            _rmdirs(locals().get('tex_dirs', []))
            _publish_fail(journal, '原件 tex 写入失败：%s（%s）' % (rel_tex, e))
        journal.append({'step': '原件 tex', 'undo': lambda: (_unlink(tex_path), _rmdirs(tex_dirs))})
        try:
            _, rel_check, digest_check = I.source_file(tex_path, allow_teacher_entry=True)
            if rel_check != rel_tex or digest_check != digest:
                raise CliError(2, '原件落盘后复核不一致：%s' % rel_tex)
        except (OSError, CliError) as e:
            _publish_fail(journal, '原件 tex 落盘复核失败：%s（%s）' % (rel_tex, e))
        try:
            doc_dirs = _ensure_dir(os.path.dirname(doc_path))
            P._replace(doc_path, I.json_bytes(data), mode=0o644)
        except (OSError, CliError) as e:
            _publish_fail(journal, '文档 JSON 写入失败：%s（%s）' % (rel_doc, e))
        journal.append({'step': '文档 JSON', 'undo': lambda: (_unlink(doc_path), _rmdirs(doc_dirs)),
                        'reindex': True})
        try:
            _refresh_bank_index()
        except (OSError, CliError) as e:
            _publish_fail(journal, '索引重算失败：%s' % e)
        journal.append({'step': '索引', 'undo': None, 'reindex': True})

    # 主题标注 + 决定文件：apply_decision 内部走完整 commit 护栏与决定文件锁；这里只记 journal。
    tag_before = copy.deepcopy(Q.load_topic_tags().get(mount_id))
    pend_before = copy.deepcopy(C._read(Q.path('classification_pending'), {'items': {}})['items'].get(mount_id))

    def _undo_label():
        tags_now = dict(Q.load_topic_tags())
        if tag_before is None:
            tags_now.pop(mount_id, None)
        else:
            tags_now[mount_id] = copy.deepcopy(tag_before)
        C._write_tags(tags_now)
        pending = dict(C._read(Q.path('classification_pending'), {'items': {}})['items'])
        if pend_before is None:
            pending.pop(mount_id, None)
        else:
            pending[mount_id] = copy.deepcopy(pend_before)
        C._atomic(Q.path('classification_pending'), {'schema': 'classify-pending/v0.1', 'items': pending})

    if needs_label:
        journal.append({'step': '主题标注', 'undo': _undo_label})
    try:
        row = P.apply_decision(exam, entry, writer=writer)
    except (OSError, CliError) as e:
        _publish_fail(journal, '%s' % getattr(e, 'message', e))
    journal.append({'step': '决定文件', 'undo': None})
    return finish(id=mount_id, exam=exam, item=item,
                  doc_json=None if remount else rel_doc, source_tex=None if remount else rel_tex,
                  duplicate=duplicate, label_written=bool(row.get('label_written')),
                  decision_written=row.get('written'), dry_run=False)


def add_args(parser):
    parser.add_argument('--exam', required=True)
    parser.add_argument('--item', required=True, help='试卷题号，如 q05')
    parser.add_argument('--stem-latex', required=True, help='题干 LaTeX（选择题不含选项，解答题含完整题干）')
    parser.add_argument('--options-latex', nargs=4, metavar=('选项A', '选项B', '选项C', '选项D'),
                        help='选择题四个选项内容（可带可不带 “A.” 前缀）')
    parser.add_argument('--type', dest='qtype', required=True, choices=list(I.TYPES), help='题型')
    parser.add_argument('--difficulty', required=True, choices=list(DIFFICULTIES),
                        help='题库题难度（压轴是试卷题属性，录入时不用）')
    parser.add_argument('--full', type=float, help='本题满分（只记入原件与来源证据）')
    parser.add_argument('--answer-latex', help='参考答案 LaTeX；不知道就留空，不得编造')
    parser.add_argument('--solution-latex', help='只能来自参考答案或教师本人解答；留空在教师版渲染“原书未给出。”')
    parser.add_argument('--note', help='录入说明（MCP 路径同时用作挂载理由）')


def cmd_pool_add(args):
    result = pool_add(args.exam, args.item, args.stem_latex,
                      options_latex=args.options_latex, qtype=args.qtype, difficulty=args.difficulty,
                      full=args.full, answer_latex=args.answer_latex, solution_latex=args.solution_latex,
                      note=args.note, writer='teacher', dry_run=getattr(args, 'dry_run', False))
    for warning in result['warnings']:
        OUT.warn(warning)
    head = '（dry-run）' if result['dry_run'] else ''
    if result['duplicate'] and result['duplicate']['resolution'] == 'remount':
        OUT.out('%s命中重复题：%s；改为挂载旧题 %s' % (head, result['duplicate']['reason'], result['id']))
    else:
        OUT.out('%s已入库 %s → %s，挂载 %s %s' % (head, result['id'], result['doc_json'], result['exam'], result['item']))
        if result['duplicate']:
            diffs = '、'.join(d['field'] for d in result['duplicate']['diffs'])
            OUT.out('  与 %s 近似但已保留，原因：%s（字段差异：%s）' % (
                result['duplicate']['of'], result['duplicate']['reason'], diffs or '无'))
    OUT.out('  标签：%s；决定：%s' % ('已写入 sidecar' if result['label_written'] else '未写（探究点未定）',
                                     result['decision_written'] or '未写'))
    return result
