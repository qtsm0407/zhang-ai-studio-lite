"""教师裁决的冻结证据与反馈待办；和题池决定同文件、同锁、同次原子发布。"""
import copy
import datetime
import hashlib
import json
import os
import re
import uuid

from qbank import bank as Q
from qbank.envelope import CliError

SCHEMA = 'exam-review-feedback/v1'
STATES = ('awaiting_reason', 'pending', 'done')
FILTERS = ('open', 'all') + STATES
ID = re.compile(r'^fb-[0-9a-f]{32}$')
REVISION = re.compile(r'^[0-9a-f]{64}$')


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def records(doc):
    """旧决定缺反馈视为空；畸形记录拒绝写回，不能静默抹掉教师意见。"""
    if doc is not None and not isinstance(doc, dict):
        raise CliError(3, '审核反馈文档必须是对象，原文件保持不变')
    doc = doc or {}
    values = doc.get('feedback', {})
    if doc.get('feedback_schema', SCHEMA) != SCHEMA or not isinstance(values, dict):
        raise CliError(3, '审核反馈格式无效，原文件保持不变')
    for key, row in values.items():
        if (not isinstance(key, str) or not ID.fullmatch(key) or not isinstance(row, dict)
                or row.get('id') != key or row.get('state') not in STATES
                or type(row.get('revision')) is not int or row['revision'] < 1
                or not isinstance(row.get('teacher_reason'), str)
                or not isinstance(row.get('receipts'), list)
                or not all(isinstance(row.get(k), str) and row[k] for k in
                           ('exam', 'item', 'candidate_id', 'created_at', 'updated_at', 'review_revision'))
                or not REVISION.fullmatch(row['review_revision'])
                or row.get('teacher_status') not in ('confirmed', 'excluded')
                or row.get('teacher_before') is not None and not isinstance(row['teacher_before'], dict)
                or not all(isinstance(row.get(k), dict) for k in ('teacher_after', 'agent_review', 'paper', 'candidate'))):
            raise CliError(3, '审核反馈记录无效，原文件保持不变')
        paper, candidate = row['paper'], row['candidate']
        if (paper.get('id') != row['item'] or candidate.get('id') != row['candidate_id']
                or not isinstance(paper.get('stem_latex'), str)
                or not all(isinstance(candidate.get(k), str) for k in ('stem', 'answer', 'solution', 'base'))
                or not all(isinstance(candidate.get(k), list) for k in ('options', 'subparts', 'figures'))
                or row['state'] in ('pending', 'done') and not row['teacher_reason'].strip()
                or any(not isinstance(r, dict) or r.get('action') not in ('done', 'reopen') or r.get('by') != 'agent'
                       or not all(isinstance(r.get(k), str) for k in ('summary', 'evidence', 'at'))
                       for r in row['receipts'])):
            raise CliError(3, '审核反馈证据或状态无效，原文件保持不变')
        try:
            if any(datetime.datetime.fromisoformat(row[k]).tzinfo is None for k in ('created_at', 'updated_at')):
                raise ValueError('timezone')
        except ValueError:
            raise CliError(3, '审核反馈时间格式无效，原文件保持不变') from None
    return values


def review_revision(entry):
    """绑定双方当前意见及上次裁决，防止旧网页覆盖新的教师裁决。"""
    return digest({key: entry.get(key) for key in ('teacher', 'agent_review', 'resolution')})


def review_fields(entry):
    teacher = entry.get('teacher') or {}
    agent = entry.get('agent_review') or {}
    resolution = entry.get('resolution') or {}
    resolved = bool(resolution and resolution.get('agent_revision') == digest(agent)
                    and resolution.get('teacher_status') == teacher.get('status'))
    conflict = bool(teacher.get('status') in ('confirmed', 'excluded') and
                    agent.get('status') in ('confirmed', 'excluded') and
                    teacher['status'] != agent['status'] and not resolved)
    return {'conflict': conflict, 'resolved': resolved, 'review_revision': review_revision(entry)}


def _candidate(iid):
    from qbank.bank_cmd import item_view
    view = item_view(iid)
    item, _ = Q.get_item(iid)
    if view is None or item is None:
        raise CliError(2, '无法冻结候选题，题库 ID 已不存在')
    latex = lambda value: (value or {}).get('latex') or ''
    choices = lambda values: [[o.get('label') or '', o.get('latex') or ''] for o in values or []]
    return {'id': iid, 'type': view['type'], 'difficulty': view['difficulty'],
            'difficulty_by': view['difficulty_by'], 'topic': view['topic'], 'topic_by': view['topic_by'],
            'subs': view.get('subs') or [], 'lesson_id': Q.lesson_id_of(iid), 'source': view['source'],
            'usable': view['usable'], 'reasons': view['unusable_reasons'], 'prefix': item['_row']['prefix'],
            'kind': item['_row'].get('kind'), 'part': item['_row'].get('part'),
            'base': os.path.relpath(item['_chapter_dir'], Q.ROOT).replace(os.sep, '/'),
            'stem': latex(view['stem']), 'options': choices(view.get('options')),
            'subparts': [{'label': p.get('label'), 'latex': p.get('latex') or '', 'type': p.get('type'),
                          'options': choices(p.get('options')), 'figures': p.get('figures') or [],
                          'answer': latex(p.get('answer'))} for p in view.get('subparts') or []],
            'figures': view.get('figures') or [], 'answer': latex(view.get('answer')),
            'solution': latex(view.get('solution'))}


def prepare_resolution(exam, target, iid, entry, request, doc):
    """只在教师显式裁决时调用，所有校验/证据读取先于任何标签写入。"""
    from qbank import exam_pool as P
    expected = request.get('review_revision')
    if not isinstance(expected, str) or not REVISION.fullmatch(expected):
        raise CliError(2, '裁决需要当前 review_revision，请刷新冲突')
    choice = 'confirmed' if request['action'] == 'confirm' else 'excluded'
    agent = entry.get('agent_review') or {}
    if agent.get('status') not in ('confirmed', 'excluded'):
        raise CliError(2, 'AI 审核意见已变化，请刷新后重新裁决')
    marker = entry.get('resolution') or {}
    previous = records(doc).get(marker.get('feedback_id'))
    request_content = {k: request[k] for k in ('action', 'stars', 'relabel') if k in request}
    if (previous and previous['review_revision'] == expected and previous['teacher_status'] == choice
            and previous.get('request') == request_content
            and previous.get('teacher_after') == entry.get('teacher')
            and previous['agent_review'] == agent):
        return {'record': previous, 'replay': True}
    if expected != review_revision(entry):
        raise CliError(2, '审核意见或教师裁决已变化，请刷新后重新裁决')
    stamp = datetime.datetime.now().astimezone().isoformat(timespec='microseconds')
    paper = {key: copy.deepcopy(target[key]) for key in P.ITEM_FIELDS if key in target}
    paper['base'] = '考试/' + exam
    record = {'id': 'fb-' + uuid.uuid4().hex, 'exam': exam, 'item': target['id'], 'candidate_id': iid,
              'review_revision': expected, 'request': request_content, 'teacher_before': copy.deepcopy(entry.get('teacher')),
              'teacher_status': choice, 'teacher_after': None, 'agent_review': copy.deepcopy(agent),
              'teacher_reason': '', 'state': 'awaiting_reason', 'revision': 1,
              'created_at': stamp, 'updated_at': stamp, 'paper': paper, 'candidate': _candidate(iid),
              'receipts': []}
    return {'record': record, 'replay': False}


def finish_resolution(entry, prepared, doc):
    record = prepared['record']
    record['teacher_after'] = copy.deepcopy(entry['teacher'])
    doc.setdefault('feedback', {})[record['id']] = record
    entry['resolution'] = {'feedback_id': record['id'], 'request_revision': record['review_revision'],
                           'agent_revision': digest(record['agent_review']), 'teacher_status': record['teacher_status']}
    return record['id']


def feedback_view(doc):
    rows = sorted(records(doc).values(), key=lambda row: (row['created_at'], row['id']), reverse=True)
    return {'feedback': copy.deepcopy(rows),
            'feedback_counts': {state: sum(row['state'] == state for row in rows) for state in STATES}}


def _read_doc(exam):
    from qbank import exam_pool as P
    # 反馈只读公开根；不调用包含学生进度的 exam list/show。
    path = P._decision_path(exam)
    public = os.path.realpath(P.public_root())
    if os.path.commonpath((os.path.realpath(path), public)) != public:
        raise CliError(2, '反馈路径越过考试公开目录')
    return P._normalized_doc(P._read_decision_doc(exam), exam)


def list_feedback(exam=None, state='open', limit=20, offset=0):
    from qbank import exam_pool as P
    if state not in FILTERS:
        raise CliError(2, '反馈状态无效')
    if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
        raise CliError(2, '反馈分页需要 limit=1–200 与非负 offset')
    exams = [P.safe_exam(exam)] if exam is not None else P.public_exams()
    rows = [row for name in exams for row in records(_read_doc(name)).values()]
    counts = {s: sum(row['state'] == s for row in rows) for s in STATES}
    rows = [row for row in rows if state == 'all' or (state == 'open' and row['state'] != 'done') or row['state'] == state]
    rows.sort(key=lambda row: (row['created_at'], row['exam'], row['id']), reverse=True)
    return {'items': copy.deepcopy(rows[offset:offset + limit]), 'counts': counts,
            'total': len(rows), 'offset': offset, 'limit': limit, 'has_more': offset + limit < len(rows)}


def _text(value, name, limit, required=False):
    if (not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 and c not in '\n\t' for c in value)
            or '\x7f' in value or (required and not value.strip())):
        raise CliError(2, '%s 须为%s不超过 %d 字的文本' % (name, '非空、' if required else '', limit))
    return value.strip()


def _update_one(doc, change, writer):
    from qbank import exam_pool as P
    if not isinstance(change, dict):
        raise CliError(2, '每条反馈更新须为对象')
    allowed = {'id', 'action', 'expected_revision', 'teacher_reason'} if writer == 'teacher' else \
              {'id', 'action', 'expected_revision', 'summary', 'evidence'}
    if set(change) - allowed:
        raise CliError(2, '反馈更新含未知或无权修改的字段')
    fid = change.get('id')
    if not isinstance(fid, str) or not ID.fullmatch(fid) or fid not in doc['feedback']:
        raise CliError(2, '没有这条反馈')
    old = doc['feedback'][fid]
    if type(change.get('expected_revision')) is not int or change['expected_revision'] != old['revision']:
        raise CliError(2, '反馈已变化，请重新读取后再保存')
    action = change.get('action')
    row = copy.deepcopy(old)
    if writer == 'teacher':
        if action != 'reason':
            raise CliError(2, '教师反馈入口只填写裁决原因')
        reason = _text(change.get('teacher_reason'), '裁决原因', 2000)
        if reason == row['teacher_reason']:
            return {'id': fid, 'result': 'ok', 'detail': '原因未变化', 'revision': row['revision'], 'changed': False}
        row.update(teacher_reason=reason, state='pending' if reason else 'awaiting_reason')
    else:
        if action not in ('done', 'reopen'):
            raise CliError(2, 'agent 只能完成或重开反馈，不得修改教师理由与裁决')
        summary = _text(change.get('summary'), '处理摘要', 2000, required=True)
        evidence = _text(change.get('evidence', ''), '验证依据', 4000, required=action == 'done')
        if action == 'done' and not row['teacher_reason']:
            raise CliError(2, '教师还没有补充原因，请先询问，不能标成已处理')
        row['receipts'].append({'action': action, 'summary': summary, 'evidence': evidence, 'at': P.now(),
                                'by': 'agent', 'reason_revision': old['revision']})
        row['state'] = 'done' if action == 'done' else ('pending' if row['teacher_reason'] else 'awaiting_reason')
    row['revision'] += 1
    row['updated_at'] = P.now()
    doc['feedback'][fid] = row
    return {'id': fid, 'result': 'ok', 'detail': '已保存', 'revision': row['revision'], 'changed': True}


@Q.serialized_write
def update_feedback(exam, updates, writer='teacher', dry_run=False):
    from qbank import exam_pool as P
    exam = P.safe_exam(exam)
    if writer not in ('teacher', 'agent'):
        raise CliError(2, '反馈 writer 无效')
    if not isinstance(updates, list) or not 1 <= len(updates) <= 200:
        raise CliError(2, '反馈更新须为 1–200 条')
    path = P._decision_path(exam)
    _read_doc(exam)  # 锁文件也不能在公开根外创建。
    with P._decision_lock(path):
        doc = _read_doc(exam)
        results = []
        for change in updates:
            try:
                results.append(_update_one(doc, change, writer))
            except CliError as error:
                results.append({'id': change.get('id') if isinstance(change, dict) else None,
                                'result': 'failed', 'detail': error.message})
        applied = sum(row['result'] == 'ok' for row in results)
        changed = any(row.get('changed') for row in results)
        view = feedback_view(doc)
        written = P._atomic(path, P._serialized_doc(doc)) if changed and not dry_run else None
        return {'exam': exam, 'results': results, 'applied': applied, 'written': written,
                'dry_run': bool(dry_run), **view}
