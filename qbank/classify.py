"""探究点词表、规则 / kNN 标注、人工回流和可复算的金标准报告。

原题只读；所有分类写入 sidecar。教师确认的条目不会被自动流程覆盖。
"""
import collections
import copy
import csv
import datetime
import io
import json
import math
import os
import random
import re
import tempfile
from contextlib import contextmanager

from qbank import bank as Q
from qbank.envelope import CliError, OUT


def _read(path, default=None):
    if not os.path.exists(path) and default is not None:
        return default
    try:
        with open(path, encoding='utf-8-sig') as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise CliError(2, '无法读取 JSON：%s（%s）' % (path, e)) from e


def _atomic(path, value, csv_text=False):
    path = os.path.realpath(os.path.expanduser(path))
    # 分类输出不能误写原件和学生档案，即使 --out 指向这些目录。
    for root in (Q.originals_root(), Q.private_root(), os.path.expanduser('~/Library/Mobile Documents')):
        if root and os.path.commonpath((path, os.path.realpath(root))) == os.path.realpath(root):
            raise CliError(2, '分类输出不能写入原件、私有数据或 iCloud：%s' % path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', newline='', dir=os.path.dirname(path), delete=False) as f:
            name = f.name
            f.write(value if csv_text else json.dumps(value, ensure_ascii=False, indent=1) + '\n')
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)
    return os.path.relpath(path, Q.ROOT)


@contextmanager
def _restore_on_error(*paths):
    """调用者持 Q.write_lock；多文件失败时原样恢复已改文件，并报告恢复失败项。"""
    def contents(path):
        try:
            with open(path, encoding='utf-8', newline='') as stream:
                return stream.read()
        except FileNotFoundError:
            return None
    before = {path: contents(path) for path in paths if path}
    try:
        yield
    except Exception as error:
        residual = []
        for path, value in reversed(list(before.items())):
            try:
                if contents(path) == value:
                    continue
                if value is None:
                    os.unlink(path)
                else:
                    _atomic(path, value, csv_text=True)
            except Exception as restore_error:
                residual.append('%s（%s）' % (os.path.relpath(path, Q.ROOT), restore_error))
        Q.reset_cache()
        if residual:
            raise CliError(3, '分类写入失败且未能完整恢复：%s；%s' % (error, '；'.join(residual)),
                           {'residual': residual}) from error
        raise


def _cfg():
    return Q.config()['classification']


def _protected(tag):
    return tag.get('by') == 'teacher' or tag.get('confirmed') is True


def _write_tags(items):
    result = _atomic(Q.path('topic_tags'), {'schema': 'qbank-topic-tags/v0.2',
                     'note': '分类 sidecar；by 记录标注来源，confirmed 仅表示教师确认，不是使用前提', 'items': items})
    Q._tags = None
    return result


def _guard_replacements(items, model=None, agent=False):
    if agent and _cfg().get('agent_can_replace_machine', False):
        return
    pending = _read(Q.path('classification_pending'), {'items': {}})['items']
    old = {iid: tag['previous'] for iid, tag in pending.items() if tag.get('previous')}
    old.update(Q.load_topic_tags())
    changed = [iid for iid, tag in items.items() if iid in old and old[iid].get('topic') and
               (tag.get('lesson_id'), tag.get('topic')) != (old[iid].get('lesson_id'), old[iid].get('topic'))]
    if not changed:
        return
    evaluation = _gate_evaluation(model)
    if not evaluation['passed']:
        raise CliError(1, '验收集未建立或精确率未达标，不能覆盖已有探究点；原标注未改变',
                       {'replacement_ids': changed, 'gold': evaluation})


def _text(item):
    parts = [item.get('stem', {})] + item.get('subparts', []) + item.get('options', [])
    parts += [o for sp in item.get('subparts', []) for o in sp.get('options', [])]
    return ' '.join(str(p.get('plain') or p.get('latex') or '') for p in parts)


def _normalized(text):
    return re.sub(r'\s+', '', text).lower()


def _grams(text):
    text = _normalized(text)
    return collections.Counter(text[i:i + 2] for i in range(len(text) - 1))


def _key(topic):
    return topic['lesson_id'], topic['topic']


def _selected(row, chapters):
    return not chapters or row['chapter'] in chapters


def _lesson_id(row):
    return os.path.splitext(os.path.basename(row['file']))[0] if row['prefix'] == 'dx' else Q.lesson_id_of(row['id'])


# 五册课时的章区间：dx=必修第一册、b2=必修第二册、xb1/xb2/xb3=选择性必修一二三；各册章号即工作区教材目录的章号。
BOOK_CHAPTERS = {'dx': (1, 2, 3, 4, 5), 'b2': (6, 7, 8, 9, 10), 'xb1': (1, 2, 3), 'xb2': (4, 5), 'xb3': (6, 7, 8)}

_ZJ_CHAPTER = re.compile(r'zj(\d+)$')


def _lesson_chapter(lid):
    """lesson_id → 章号：数字节号取首节；章检测/章总结（<前缀>-zjN）归第 N 章；dx 滚动习题查导学案行。"""
    head = lid.split('-')[1].split('.')[0]
    if head[0].isdigit():
        return int(head)
    zj = _ZJ_CHAPTER.fullmatch(head)
    if zj:
        return int(zj[1])
    return next((r['chapter'] for r in Q.load_index() if r['prefix'] == 'dx' and _lesson_id(r) == lid), None)


def _knowledge_lessons(row, vocab_lessons):
    """工作站题只有原模块/知识点：按对照表给候选课时；表外知识点没有候选，不参与课时分类。"""
    if 'knowledge_lessons' not in Q.config()['paths']:
        return []
    path = Q.path('knowledge_lessons')
    mapping = _read(path, {'items': {}})['items']
    item, _ = Q.get_item(row['id'])
    c = (item or {}).get('classification') or {}
    wanted = {l for k in c.get('knowledge') or [] for l in mapping.get('%s::%s' % (c.get('module'), k), [])}
    return [l for l in vocab_lessons if l in wanted]


def _book_of_chapter(chapter):
    """章号 → 所属书前缀（BOOK_CHAPTERS 的反查）；不在任何书里返回 None。"""
    return next((book for book, chapters in BOOK_CHAPTERS.items() if chapter in chapters), None)


def lessons_in_scope(row, vocab_lessons):
    """候选只取课时 / 原件声明的教学范围，不能偷看题目自身的 topic。"""
    if row['prefix'] == 'dx' and _lesson_id(row) in vocab_lessons:
        return [_lesson_id(row)]
    if row['prefix'] == 'gz':
        return _knowledge_lessons(row, vocab_lessons)
    if row.get('section'):
        lid = 'dx-' + row['section'] + ('-%d' % row['lesson'] if row.get('lesson') else '')
        if lid in vocab_lessons:
            return [lid]
        base = 'dx-' + row['section']
        return [l for l in vocab_lessons if l == base or l.startswith(base + '-') or l.startswith(base + '.')]
    data = Q.load_file(row['file'])
    if data.get('scope_sections'):
        secs = data['scope_sections']
        return [l for l in vocab_lessons if any(l.split('-')[1] == s or l.split('-')[1].startswith(s + '.') for s in secs)]
    if data.get('scope_chapters'):
        return [l for l in vocab_lessons if _lesson_chapter(l) in data['scope_chapters']]
    cands = [l for l in vocab_lessons if _lesson_chapter(l) == row['chapter']]
    scope = data.get('scope')
    if isinstance(scope, list) and len(scope) == 2:
        def num(s):
            parts = s.split('.')
            return tuple(int(p) for p in parts) + (0,) * (3 - len(parts))
        lo, hi = num(scope[0]), num(scope[1])
        cands = [l for l in cands if l.split('-')[1][0].isdigit() and lo <= num(l.split('-')[1]) <= hi[:2] + (99,)]
    return cands


def validate_vocab(vocab, complete=True):
    errors, seen = [], set()
    if not isinstance(vocab, dict) or not isinstance(vocab.get('topics'), list) or not vocab['topics']:
        raise CliError(1, '词表必须包含非空 topics 数组')
    for pos, t in enumerate(vocab['topics']):
        if not isinstance(t, dict) or not all(isinstance(t.get(k), str) and t[k].strip() for k in ('lesson_id', 'topic')):
            errors.append('topics[%d] 缺少有效课时、题名或小节' % pos)
            continue
        key = _key(t)
        if key in seen:
            errors.append('课时内探究点重复：%s / %s' % key)
        seen.add(key)
        for k in ('patterns', 'methods', 'pitfalls'):
            if not isinstance(t.get(k, []), list) or not all(isinstance(v, str) for v in t.get(k, [])):
                errors.append('%s 的 %s 必须是字符串数组' % (key, k))
        if 'subs' in t:
            subs = t.get('subs')
            if not isinstance(subs, list) or not all(isinstance(s, str) and s.strip() for s in subs) or len(set(subs)) != len(subs):
                errors.append('%s 的 subs 必须是不重复的非空字符串数组' % (key,))
        if isinstance(t.get('patterns', []), list):
            for pat in t.get('patterns', []):
                try:
                    re.compile(pat)
                except (TypeError, re.error):
                    errors.append('%s 的正则无效：%r' % (key, pat))
    required = {_lesson_id(r) for r in Q.load_index() if r['prefix'] == 'dx' and r.get('topic')}
    present = {k[0] for k in seen}
    if complete:
        errors += ['课时没有探究点：%s' % lid for lid in sorted(required - present)]
    if errors:
        raise CliError(1, '词表校验未通过', {'errors': errors})
    return {'topics': len(seen), 'lessons': len(present), 'version': vocab.get('version')}


VOCAB_SCHEMA_V02 = 'qbank-tags/v0.2'
VOCAB_SCHEMA_V03 = 'qbank-tags/v0.3'      # topic 条目增 subs（二级小标签闭集，可空）


def _vocab_path():
    """与 qbank.bank.load_vocab 同一取法：classification_vocab 存在就用它，否则退回 vocab。"""
    key = 'classification_vocab'
    p = Q.path(key) if key in Q.config()['paths'] else Q.path('vocab')
    if not os.path.exists(p):
        p = Q.path('vocab')
    return p


def _vocab_for_write():
    """写入词表前升级到 v0.3：schema 提升并给所有探究点补 subs: []（已有 subs 原样保留）。"""
    vocab = _read(_vocab_path())
    if not isinstance(vocab, dict) or not isinstance(vocab.get('topics'), list):
        raise CliError(2, '探究点词表格式不对：缺少 topics 数组')
    vocab['schema'] = VOCAB_SCHEMA_V03
    for t in vocab['topics']:
        if not isinstance(t.get('subs'), list):
            t['subs'] = []
    return vocab


def _write_vocab(vocab):
    """原子写词表并更新 vocab_version；写入即确认 v0.3 形状。"""
    vocab['version'] = datetime.date.today().isoformat()
    validate_vocab(vocab, complete=False)
    result = _atomic(_vocab_path(), vocab)
    Q._vocab = None
    return result


@Q.serialized_write
def cmd_vocab_build(args):
    old = _read(Q.path('vocab'))
    current = _read(Q.path('classification_vocab'), {'topics': []})
    extras = {_key(t): t for t in old['topics']}
    extras.update({_key(t): t for t in current['topics']})
    topics = collections.OrderedDict()
    for row in Q.load_index():
        if row['prefix'] != 'dx' or not row.get('topic'):
            continue
        lid = _lesson_id(row)
        key = lid, row['topic']
        if key in topics:
            continue
        data = Q.load_file(row['file'])
        summary = next((s.get('summary', '') for s in data.get('summaries', {}).values() if s.get('title') == row['topic']), '')
        t = {'lesson_id': lid, 'section': row['section'], 'lesson': row['lesson_title'], 'topic': row['topic'],
             'methods': [], 'pitfalls': [], 'patterns': [], 'confirmed': False}
        t.update(extras.get(key, {}))
        t.update({'summary': summary, 'source': row['file']})
        topics[key] = t
    # 保留教师补充的有效探究点；构建不删除原有词表。
    topics.update({k: t for k, t in extras.items() if k not in topics})
    # 已是 v0.3（或任一条目带 subs）的词表重建保持 v0.3 并补齐全量 subs；纯 v0.2 维持原 schema。
    upgraded = any(isinstance(t.get('subs'), list) for t in extras.values()) or \
        old.get('schema') == VOCAB_SCHEMA_V03 or current.get('schema') == VOCAB_SCHEMA_V03
    if upgraded:
        for t in topics.values():
            if not isinstance(t.get('subs'), list):
                t['subs'] = []
    vocab = {'schema': VOCAB_SCHEMA_V03 if upgraded else VOCAB_SCHEMA_V02,
             'version': datetime.date.today().isoformat(),
             'source': '导学案题目与 summaries；合并旧词表及人工补充',
             'pitfall_codes': {**old.get('pitfall_codes', {}), **current.get('pitfall_codes', {})}, 'topics': list(topics.values())}
    result = validate_vocab(vocab)
    result['written'] = None
    if not getattr(args, 'dry_run', False):
        result['written'] = _atomic(Q.path('classification_vocab'), vocab)
        Q._vocab = None
    OUT.out('词表：%d 个课时，%d 个探究点' % (result['lessons'], result['topics']))
    return result


def cmd_vocab_validate(args):
    result = validate_vocab(Q.load_vocab())
    OUT.out('词表校验通过：%s' % result)
    return result


def validate_subpart_tags(data=None):
    """小问标注：整题主标签之外，明显属于别的探究点的小问另记。暂不参与选题与验收计分。"""
    if data is None:
        path = Q.path('subpart_tags')
        if not os.path.exists(path):
            return {'items': 0, 'labels': 0}
        data = _read(path)
    items = data.get('items') if isinstance(data, dict) else None
    if not isinstance(items, dict):
        raise CliError(2, '小问标注必须含 items 对象')
    valid, labels = {_key(t) for t in Q.load_vocab()['topics']}, 0
    vocab_subs = {_key(t): t.get('subs') or [] for t in Q.load_vocab()['topics']}
    for iid, parts in items.items():
        item, _ = Q.get_item(iid)
        if item is None:
            raise CliError(2, '小问标注引用了不存在的题目：%s' % iid)
        known = {sp.get('label') for sp in item.get('subparts', [])}
        if not isinstance(parts, dict) or not parts:
            raise CliError(2, '小问标注须按小问编号记录：%s' % iid)
        for label, tag in parts.items():
            if label not in known:
                raise CliError(2, '题目 %s 没有小问 %s' % (iid, label))
            if not isinstance(tag, dict) or (tag.get('lesson_id'), tag.get('topic')) not in valid:
                raise CliError(2, '小问标注的探究点不在词表内：%s %s' % (iid, label))
            if tag.get('by') not in ('teacher', 'agent') or not isinstance(tag.get('confirmed'), bool) or not str(tag.get('reason') or '').strip():
                raise CliError(2, '小问标注须写明 by、confirmed 与理由：%s %s' % (iid, label))
            if tag.get('subs') is not None:
                subs = tag['subs']
                if not isinstance(subs, list) or not all(isinstance(s, str) and s.strip() for s in subs):
                    raise CliError(2, '小问标注的 subs 必须是非空字符串数组：%s %s' % (iid, label))
                allowed = vocab_subs.get((tag.get('lesson_id'), tag.get('topic'))) or []
                if subs and not allowed:
                    raise CliError(2, '小问标注的探究点尚未维护小标签词表：%s %s（先 qb classify subs --add）' % (iid, label))
                extra = [s for s in subs if s not in allowed]
                if extra:
                    raise CliError(2, '小问标注的小标签不在词表内：%s %s（%s）' % (iid, label, '、'.join(extra)))
            labels += 1
    return {'items': len(items), 'labels': labels}


class Classifier:
    """纯 Python 字符二元 TF-IDF；每次留一验证独立拟合，不用待测题建词频。"""
    def __init__(self, vocab=None):
        self.vocab = vocab or Q.load_vocab()
        validate_vocab(self.vocab, complete=False)
        self.by_lesson = collections.OrderedDict()
        for t in self.vocab['topics']:
            self.by_lesson.setdefault(t['lesson_id'], []).append(t)
        self.texts = {}
        self.anchors = []
        tags = Q.load_topic_tags()
        allowed = {_key(t) for t in self.vocab['topics']}
        for row in Q.load_index():
            tag = tags.get(row['id'], {})
            if tag.get('by') == 'teacher':
                lid, topic = tag.get('lesson_id'), tag.get('topic')
            elif row['prefix'] == 'dx' and row.get('topic'):
                lid, topic = _lesson_id(row), row['topic']
            else:
                continue
            if (lid, topic) in allowed:
                self.anchors.append({'id': row['id'], 'lesson_id': lid, 'topic': topic,
                                     'grams': _grams(self.text(row['id'])), 'text': _normalized(self.text(row['id']))})

    def text(self, iid):
        if iid not in self.texts:
            item, _ = Q.get_item(iid)
            if item is None:
                raise CliError(2, '题库 ID 不存在：%s' % iid)
            self.texts[iid] = _text(item)
        return self.texts[iid]

    def candidates(self, row):
        return [t for lid in lessons_in_scope(row, list(self.by_lesson)) for t in self.by_lesson[lid]]

    def rule(self, row):
        text, best, best_score = self.text(row['id']), None, 0
        for t in self.candidates(row):
            score = sum(bool(re.search(pat, text, re.S)) for pat in t.get('patterns', []))
            if score > best_score:
                best, best_score = t, score
        if best:
            return {'topic': best['topic'], 'lesson_id': best['lesson_id'], 'by': 'rule', 'hits': best_score,
                    'confidence': '中', 'confirmed': False, 'vocab_version': self.vocab.get('version')}
        return None

    def neighbors(self, row, leave_out=False):
        lids = set(lessons_in_scope(row, list(self.by_lesson)))
        text = self.text(row['id'])
        # 留一也排除文字完全相同的复制题，防止跨 ID 泄漏。
        anchors = [a for a in self.anchors if a['id'] != row['id'] and
                   (not leave_out or a['text'] != _normalized(text))]
        df = collections.Counter(g for a in anchors for g in a['grams'])
        n = len(anchors)
        def vector(counts):
            vec = {g: (1 + math.log(c)) * (1 + math.log((n + 1) / (df.get(g, 0) + 1))) for g, c in counts.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1
            return {g: v / norm for g, v in vec.items()}
        query = vector(_grams(text))
        scores = []
        for a in anchors:
            if a['lesson_id'] not in lids:
                continue
            vec = vector(a['grams'])
            score = sum(v * vec.get(g, 0) for g, v in query.items())
            scores.append({k: a[k] for k in ('id', 'lesson_id', 'topic')} | {'score': round(score, 6)})
        return sorted(scores, key=lambda a: (-a['score'], a['id']))[:_cfg()['knn_neighbors']]

    def predict(self, row, leave_out=False):
        rule = self.rule(row)
        if rule:
            return rule
        near = self.neighbors(row, leave_out=leave_out)
        if not near or near[0]['score'] < _cfg()['knn_min_score']:
            return None
        first = near[0]
        second = near[1] if len(near) > 1 else None
        agrees = second is not None and _key(first) == _key(second)
        margin = first['score'] - (second['score'] if second else 0)
        if not agrees and margin < _cfg()['knn_min_margin']:
            return None
        return {'topic': first['topic'], 'lesson_id': first['lesson_id'], 'by': 'knn', 'score': first['score'],
                'confidence': '高' if agrees and first['score'] >= _cfg()['knn_high_score'] else '中',
                'neighbors': near, 'confirmed': False, 'vocab_version': self.vocab.get('version')}


def tag_all():
    model = Classifier()
    out, stats = {}, collections.Counter()
    old = Q.load_topic_tags()
    held = _read(Q.path('classification_pending'), {'items': {}})['items']
    for row in Q.load_index():
        if row['prefix'] == 'dx' and row.get('topic'):
            continue
        if _protected(old.get(row['id'], {})):
            out[row['id']] = old[row['id']]
            stats['保留人工'] += 1
            continue
        if row['id'] in held:
            stats['待人工核对'] += 1
            continue
        tag = model.rule(row)
        if tag:
            out[row['id']] = tag
            stats['已标注'] += 1
        else:
            stats['未命中' if model.candidates(row) else '无词表课时'] += 1
    return out, stats


@Q.serialized_write
def cmd_rule(args):
    out, stats = tag_all()
    # rule 只更新命中条目，不抹去 knn / agent 的已有结果。
    merged = dict(Q.load_topic_tags())
    merged.update(out)
    result = {'total': sum(stats.values()), 'stats': dict(stats),
              'per_lesson': dict(sorted(collections.Counter(v['lesson_id'] for v in out.values()).items())), 'written': None}
    if not getattr(args, 'report', False):
        _guard_replacements(merged)
    if not getattr(args, 'report', False) and not getattr(args, 'dry_run', False):
        result['written'] = _write_tags(merged)
    OUT.out('规则标注：%s' % dict(stats))
    return result


def build_gold(n):
    """按章抽导学案题（原书探究点为真值）。现仅用于开发集；验收集改由 gold --sample / --build 生成。"""
    if not isinstance(n, int) or n < 1:
        raise CliError(2, '金标准样本数必须为正整数')
    chapters = collections.defaultdict(list)
    for r in Q.load_index():
        if r['prefix'] == 'dx' and r.get('topic'):
            chapters[r['chapter']].append(r)
    rng = random.Random(0)
    for rows in chapters.values():
        rng.shuffle(rows)
    selected = []
    # 按章均衡、固定种子抽样，结果可重建；不按预测难度挑样本。
    while len(selected) < n and any(chapters.values()):
        for chapter in sorted(chapters):
            if chapters[chapter] and len(selected) < n:
                r = chapters[chapter].pop()
                topic, by = Q.topic_of(r['id'])
                selected.append({'id': r['id'], 'topic': topic, 'lesson_id': Q.lesson_id_of(r['id']),
                                 'chapter': r['chapter'], 'by': by})
    seen = {t['id'] for t in selected}
    for iid, t in Q.load_topic_tags().items():
        if t.get('by') == 'teacher' and t.get('confirmed') and iid not in seen and iid in Q.index_by_id():
            selected.append({'id': iid, 'topic': t['topic'], 'lesson_id': t['lesson_id'],
                             'chapter': Q.index_by_id()[iid]['chapter'], 'by': 'teacher'})
    return {'schema': 'classification-gold/v0.1', 'source': '按章均衡抽导学案题；附教师确认题',
            'seed': 0, 'requested_source_count': n, 'items': selected}


def _summary_lesson(lesson_id):
    """章末总结（zj）、微课（wk）等总结课时：探究点与正文课重叠且没有规则，验收时单列。"""
    seg = (lesson_id or '').split('-')
    return len(seg) > 1 and seg[1].startswith(tuple(_cfg().get('summary_lesson_markers', ['zj', 'wk'])))


def _min_precision():
    cfg = _cfg()
    return cfg.get('gold_min_precision', cfg.get('gold_min_accuracy'))


def _rates(counts):
    total, predicted, correct = counts['total'], counts['predicted'], counts['correct']
    return {'total': total, 'predicted': predicted, 'correct': correct,
            'precision': correct / predicted if predicted else None, 'coverage': predicted / total if total else None}


def _pct(value):
    return '—' if value is None else '%.1f%%' % (value * 100)


def _gate_text(evaluation):
    if evaluation.get('missing'):
        return '尚无验收集'
    gate = evaluation['gate']
    return '正文课精确率 %s（%d/%d），覆盖率 %s' % (_pct(gate['precision']), gate['correct'], gate['predicted'], _pct(gate['coverage']))


def _gate_evaluation(model=None):
    """自动写入与覆盖只认教师确认后的验收集；没有验收集就不通过，不临时抽题代替。"""
    path = Q.path('classification_gold')
    if not os.path.exists(path):
        return {'passed': False, 'missing': os.path.relpath(path, Q.ROOT), 'threshold': _min_precision(),
                'reason': '尚无经教师确认的验收集：先 qb classify gold --sample，教师逐题确认后 gold --build'}
    return evaluate_gold(_read(path), model)


def evaluate_gold(gold=None, model=None):
    """留一验证。门槛只看正文课“标出来的对不对”（精确率）：弃权交给 agent 与教师，不算错；
    覆盖率另报；总结课单列不计门槛；accuracy（弃权算错）仅作旧口径对照。"""
    gold = gold or _read(Q.path('classification_gold'))
    model = model or Classifier()
    if not isinstance(gold, dict) or not isinstance(gold.get('items'), list) or not gold['items']:
        raise CliError(2, '金标准必须包含非空 items 数组')
    details, per_chapter, seen = [], {}, set()
    groups = {'regular': collections.Counter(total=0, predicted=0, correct=0),
              'summary': collections.Counter(total=0, predicted=0, correct=0)}
    for expected in gold['items']:
        iid = expected.get('id') if isinstance(expected, dict) else None
        if not isinstance(iid, str) or iid in seen or iid not in Q.index_by_id():
            raise CliError(2, '金标准有重复或不存在的 ID：%s' % iid)
        seen.add(iid)
        row = Q.index_by_id()[iid]
        teacher = Q.load_topic_tags().get(iid, {})
        if teacher.get('by') == 'teacher' and teacher.get('confirmed'):
            actual_truth = _key(teacher)
        else:
            actual_truth = (_lesson_id(row), row['topic']) if row['prefix'] == 'dx' and row.get('topic') else None
        if actual_truth != (expected.get('lesson_id'), expected.get('topic')):
            raise CliError(2, '金标准标签无来源或与来源不一致：%s' % iid)
        predicted = model.predict(row, leave_out=True)
        correct = predicted is not None and _key(predicted) == actual_truth
        summary = _summary_lesson(actual_truth[0])
        details.append({'id': iid, 'expected': expected['topic'], 'predicted': predicted['topic'] if predicted else None,
                        'by': predicted['by'] if predicted else None, 'correct': correct, 'summary_lesson': summary})
        chapter = per_chapter.setdefault(str(row['chapter']), collections.Counter(total=0, predicted=0, correct=0))
        for counts in (chapter, groups['summary' if summary else 'regular']):
            counts['total'] += 1
            counts['predicted'] += int(predicted is not None)
            counts['correct'] += int(correct)
    everything = _rates({k: groups['regular'][k] + groups['summary'][k] for k in ('total', 'predicted', 'correct')})
    gate = _rates(groups['regular'])
    threshold = _min_precision()
    return {'total': len(details), 'correct': everything['correct'], 'predicted': everything['predicted'],
            'accuracy': everything['correct'] / len(details), 'precision': everything['precision'], 'coverage': everything['coverage'],
            'gate': dict(gate, scope='正文课'), 'summary_lessons': _rates(groups['summary']),
            'metric': 'precision', 'threshold': threshold,
            'passed': bool(gate['predicted']) and gate['precision'] >= threshold, 'leave_one_out': True,
            'exact_duplicates_excluded': True, 'per_chapter': {k: _rates(v) for k, v in per_chapter.items()}, 'details': details}


def _population_hash(ids):
    import hashlib
    return hashlib.sha256('\n'.join(ids).encode()).hexdigest()


def sample_candidates(n, chapters, seed):
    """验收集候选：指定章的可用练习题（非导学案）固定种子随机抽样，只存 ID，不带任何现有标签。"""
    if not isinstance(n, int) or n < 1:
        raise CliError(2, '验收集样本数必须为正整数')
    prefixes = set(Q.config()['selection']['practice_prefixes'])
    lessons = list(collections.OrderedDict.fromkeys(t['lesson_id'] for t in Q.load_vocab()['topics']))
    population = sorted(r['id'] for r in Q.load_index()
                        if r['chapter'] in chapters and r['prefix'] != 'dx' and r['prefix'] in prefixes
                        and Q.usable(r['id']) and lessons_in_scope(r, lessons))
    if n > len(population):
        raise CliError(2, '可抽题目只有 %d 道，少于 %d' % (len(population), n))
    return {'schema': 'classification-gold-candidates/v0.1', 'role': 'acceptance-candidates',
            'source': '第%s章可用练习题随机抽样' % '、'.join(str(c) for c in chapters), 'seed': seed,
            'chapters': list(chapters), 'n': n, 'population': len(population), 'population_sha256': _population_hash(population),
            'created': datetime.date.today().isoformat(),
            'note': '只含 ID；教师逐题确认（review --import，by=teacher）后由 gold --build 生成验收集',
            'ids': sorted(random.Random(seed).sample(population, n))}


def build_acceptance():
    """把全部经教师确认的候选题写成验收集；有一题未确认就不生成，避免挑题造成偏差。"""
    cand = _read(Q.path('classification_gold_candidates'))
    tags, rows = Q.load_topic_tags(), Q.index_by_id()
    items, unconfirmed = [], []
    for iid in cand['ids']:
        tag = tags.get(iid, {})
        if iid in rows and tag.get('by') == 'teacher' and tag.get('confirmed') and tag.get('topic'):
            items.append({'id': iid, 'topic': tag['topic'], 'lesson_id': tag['lesson_id'],
                          'chapter': rows[iid]['chapter'], 'by': 'teacher'})
        else:
            unconfirmed.append(iid)
    if unconfirmed:
        raise CliError(1, '验收集候选尚有 %d 题未经教师确认，未生成验收集' % len(unconfirmed), {'unconfirmed': unconfirmed})
    return {'schema': 'classification-gold/v0.2', 'role': 'acceptance', 'source': cand['source'] + '，教师逐题确认',
            'seed': cand['seed'], 'chapters': cand['chapters'], 'population': cand['population'],
            'population_sha256': cand['population_sha256'], 'items': items}


@Q.serialized_write
def cmd_gold(args):
    dry = getattr(args, 'dry_run', False)
    if getattr(args, 'sample', False):
        path = Q.path('classification_gold_candidates')
        if os.path.exists(path):
            raise CliError(2, '验收集候选已存在，不重抽：%s' % os.path.relpath(path, Q.ROOT))
        n = getattr(args, 'n', None)
        cand = sample_candidates(_cfg()['gold_size'] if n is None else n,
                                 getattr(args, 'chapters', None) or _cfg()['gold_sample_chapters'], _cfg()['gold_sample_seed'])
        result = {k: cand[k] for k in ('n', 'chapters', 'seed', 'population', 'ids')} | {'written': None}
        if not dry:
            result['written'] = _atomic(path, cand)
        OUT.out('验收集候选：从 %d 道可用练习题中抽 %d 道' % (cand['population'], cand['n']))
        return result
    if getattr(args, 'build', False):
        gold = build_acceptance()
        result = {'total': len(gold['items']), 'written': None}
        if not dry:
            result['written'] = _atomic(Q.path('classification_gold'), gold)
        OUT.out('验收集：%d 题（全部经教师确认）' % result['total'])
        return result
    dev = getattr(args, 'set', None) == 'dev'
    path = Q.path('classification_dev' if dev else 'classification_gold')
    if not os.path.exists(path):
        raise CliError(1, ('开发集不存在：%s' if dev else '验收集尚未建立：%s；先 gold --sample，教师逐题确认后 gold --build')
                       % os.path.relpath(path, Q.ROOT))
    result = dict(evaluate_gold(_read(path)), set='dev' if dev else 'accept')
    summary = result['summary_lessons']
    OUT.out('%s：%s；总结课单列 %d 题，给出 %d、对 %d；旧口径（弃权算错）%d/%d' % (
        '开发集' if dev else '验收集', _gate_text(result), summary['total'], summary['predicted'], summary['correct'],
        result['correct'], result['total']))
    # 开发集已逐题看过，只作对照；门槛只由验收集判定。
    if not dev and not result['passed']:
        raise CliError(1, '验收集正文课精确率低于门槛', result)
    return result


@Q.serialized_write
def cmd_auto(args):
    model = Classifier()
    evaluation = _gate_evaluation(model)
    out = dict(Q.load_topic_tags())
    stats, pending = collections.Counter(), []
    held = _read(Q.path('classification_pending'), {'items': {}})['items']
    for row in Q.load_index():
        if not _selected(row, getattr(args, 'chapters', None)) or row.get('topic'):
            continue
        if _protected(out.get(row['id'], {})):
            stats['protected'] += 1
            continue
        if row['id'] in held:
            pending.append(row['id'])
            continue
        predicted = model.predict(row)
        if predicted:
            out[row['id']] = predicted
            stats[predicted['by']] += 1
        else:
            pending.append(row['id'])
    result = {'stats': dict(stats), 'pending': pending, 'gold': evaluation, 'written': None}
    if not evaluation['passed'] and not getattr(args, 'force', False):
        raise CliError(1, '验收集未建立或精确率未达标，未写入；--force 可明确忽略门槛', result)
    if not getattr(args, 'dry_run', False):
        result['written'] = _write_tags(out)
    OUT.out('自动标注：%s，待判 %d 题；%s' % (dict(stats), len(pending), _gate_text(evaluation)))
    return result


def cmd_propose(args):
    model, tags = Classifier(), Q.load_topic_tags()
    limit = getattr(args, 'limit', None)
    limit = _cfg()['propose_limit'] if limit is None else limit
    if limit < 1:
        raise CliError(2, '--limit 必须为正整数')
    ids = set(getattr(args, 'ids', None) or [])
    unknown = ids - Q.index_by_id().keys()
    if unknown:
        raise CliError(2, '题库 ID 不存在：%s' % '、'.join(sorted(unknown)))
    items = []
    for row in Q.load_index():
        if ids and row['id'] not in ids:
            continue
        if not _selected(row, getattr(args, 'chapters', None)) or row.get('topic') or _protected(tags.get(row['id'], {})):
            continue
        if getattr(args, 'pending', False) and tags.get(row['id'], {}).get('topic'):
            continue
        near = model.neighbors(row)
        ranking = {_key(a): a['score'] for a in reversed(near)}
        # 展示全集：commit 闭集就是 model.candidates 全部，截断会把“能打但看不见”的题饿死（第 1 波约 320 题因此被跳过）
        candidates = sorted(model.candidates(row), key=lambda t: -ranking.get(_key(t), 0))
        hint = (Q.get_item(row['id'])[0].get('tags') or {}).get('topic_hint')   # 资料自带的栏目标题（学科网“题型三：…”等），判断时参考
        items.append({'id': row['id'], 'text': model.text(row['id']), 'lessons': lessons_in_scope(row, list(model.by_lesson)),
                      **({'hint': hint} if hint else {}),
                      'current': tags.get(row['id']), 'candidates': [
                          {'lesson_id': t['lesson_id'], 'topic': t['topic'], 'definition': t.get('summary', ''),
                           'subs': t.get('subs') or [],
                           'score': ranking.get(_key(t), 0), 'examples': [a['id'] for a in model.anchors if _key(a) == _key(t)][:2]}
                          for t in candidates]})
        if len(items) >= limit:
            break
    bundle = {'schema': 'classify-proposal/v0.1', 'vocab_version': model.vocab.get('version'),
              'decision_format': {'items': [{'id': '题库 ID', 'lesson_id': '候选课时', 'topic': '词表探究点',
                                            'subs': '可选：词表小标签闭集内的数组；候选 subs 为空时不得携带，低置信不得携带',
                                            'reason': '引用题干关键词的判断依据', 'confidence': '高/中/低'}]}, 'items': items}
    result = {'count': len(items), 'written': None}
    if not getattr(args, 'dry_run', False):
        result['written'] = _atomic(args.out, bundle)
    OUT.out('已打包 %d 道待判题' % len(items))
    return result


RANK_CACHE_SCHEMA = 'qbank-queue-rank-cache/v1'    # 排序候选的磁盘缓存；kNN 计分 O(题×语料) 是全列表慢的主因


def _rank_cache_path():
    return os.path.join(Q.ROOT, '分类', '.cache-标注排序.json')


def _rank_sig(row, vocab_version):
    """题文档与词表任一变化即换签名；标注改动不影响排序，不签入。"""
    try:
        st = os.stat(os.path.join(Q.ROOT, row['file']))
        return (row['file'], st.st_mtime_ns, st.st_size, vocab_version)
    except OSError:
        return None


def _rank_cache_load():
    try:
        data = json.load(open(_rank_cache_path(), encoding='utf-8'))
        if isinstance(data, dict) and data.get('schema') == RANK_CACHE_SCHEMA and isinstance(data.get('rows'), dict):
            return data['rows']
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _rank_cache_store(rows, dirty):
    if not dirty:
        return
    try:  # 缓存失败不挡队列（下次照样重算）
        _atomic(_rank_cache_path(), {'schema': RANK_CACHE_SCHEMA, 'rows': rows})
    except (OSError, ValueError, TypeError):
        pass


def _books_filter(args):
    """--books 的书章过滤（dx:1、b2:6、xb1:2、gz）→ {(前缀, 章号)} ∪ {('gz', None)}；旧 --chapters 保留为 dx 简写。"""
    books = getattr(args, 'books', None) or []
    if not books:
        chapters = getattr(args, 'chapters', None) or []
        return {('dx', chapter) for chapter in chapters} if chapters else None
    scopes, unknown = set(), []
    for raw in books:
        for token in str(raw).replace(',', ' ').split():
            if token == 'gz':
                scopes.add(('gz', None))
                continue
            match = re.fullmatch(r'([a-z]+[0-9]?)[:-](\d{1,2})', token)
            chapter = int(match[2]) if match else None
            if match and match[1] in BOOK_CHAPTERS and chapter in BOOK_CHAPTERS[match[1]]:
                scopes.add((match[1], chapter))
            else:
                unknown.append(token)
    if unknown:
        raise CliError(2, '未知书章范围：%s（形如 dx:1、b2:6、xb1:2 或 gz）' % '、'.join(unknown))
    return scopes


def _queue_bucket(row, tag, topic, by, base_scope):
    """队列书章归架：已标注题按有效标签课时（教师 > 原书 > 机器），未标注题按第一候选课时；
    候选课时都没算的题退一步按教材浏览位置的章归架（与下方仅浏览队列补章节候选同口径）；
    都定位不了的工作站题归 ('gz', None)，其余定位不了的返回 None（不进任何书章队列）。"""
    if topic:
        lid = _lesson_id(row) if by == 'source' else (tag.get('lesson_id') or _lesson_id(row))
        return (lid.split('-')[0], _lesson_chapter(lid)) if lid else None
    if base_scope:
        first = base_scope[0]
        return (first.split('-')[0], _lesson_chapter(first))
    position = Q.curriculum_position(row['id'])
    book = _book_of_chapter(position['chapter']) if position['chapter'] is not None else None
    if book:
        return (book, position['chapter'])
    return ('gz', None) if row['prefix'] == 'gz' else None


def cmd_queue(args):
    """只读标签列表；指定 ID 时提供完整词表，供教师发现错误后直接修改。"""
    model, tags = Classifier(), Q.load_topic_tags()
    vocab_version = model.vocab.get('version')
    limit = getattr(args, 'limit', None)
    if limit is not None and limit < 1:
        raise CliError(2, '--limit 必须为正整数')
    scoped = _books_filter(args)
    ids = set(getattr(args, 'ids', None) or [])
    unknown = ids - Q.index_by_id().keys()
    if unknown:
        raise CliError(2, '题库 ID 不存在：%s' % '、'.join(sorted(unknown)))
    for iid in ids:
        Q.require_active(iid)
    rank_cache, rank_dirty = _rank_cache_load(), set()
    wanted_states = {'machine', 'none'} | ({'teacher', 'source'} if getattr(args, 'include_confirmed', False) else set())
    items, lessons, counts = [], set(), collections.Counter()
    for row in Q.load_index():
        if Q.is_deleted(row['id']):
            continue
        if ids and row['id'] not in ids:
            continue
        if getattr(args, 'prefix', None) and row['prefix'] not in args.prefix:
            continue
        tag = tags.get(row['id'], {})
        topic, by = Q.topic_of(row['id'])
        if by == 'source' and not ids:
            continue
        state = by if by in ('teacher', 'source') else ('machine' if topic else 'none')
        if state not in wanted_states:
            continue
        base_scope = lessons_in_scope(row, list(model.by_lesson))
        if scoped is not None and _queue_bucket(row, tag, topic, by, base_scope) not in scoped:
            continue
        position = Q.curriculum_position(row['id'])
        scope = list(model.by_lesson) if ids else base_scope
        if position['lesson_id'] in model.by_lesson and position['lesson_id'] not in scope:
            scope.append(position['lesson_id'])
        # 仅浏览队列补章节候选；预测/金标仍使用原始教学范围，避免标签泄漏。
        if not scope and position['chapter']:
            scope = [lid for lid, topics in model.by_lesson.items()
                     if _lesson_chapter(lid) == position['chapter']
                     and (not position['section'] or topics[0].get('section') == position['section']
                          or str(topics[0].get('section') or '').startswith(position['section'] + '.'))]
        # 没有候选课时的题无法在词表内标注，不进入普通队列；gz 书章队列专门列这些难以定位的工作站题，附全词表供搜索。
        if not scope and not (scoped and ('gz', None) in scoped and row['prefix'] == 'gz'):
            continue
        counts[state] += 1
        if limit is not None and len(items) >= limit:
            continue
        sig = _rank_sig(row, vocab_version)
        hit = rank_cache.get(row['id'])
        if sig is not None and hit and hit.get('sig') == list(sig):
            ranking = {(lid, topic): score for lid, topic, score in hit['rank']}
        else:
            ranking = {}
            for near in model.neighbors(row):
                ranking.setdefault(_key(near), near['score'])
            if sig is not None:
                rank_cache[row['id']] = {'sig': list(sig),
                                         'rank': [[lid, topic, score] for (lid, topic), score in ranking.items()]}
                rank_dirty.add(row['id'])
        candidates = model.candidates(row) or [t for lid in scope for t in model.by_lesson[lid]]
        ranked = sorted(candidates, key=lambda t: (-ranking.get(_key(t), 0), scope.index(t['lesson_id'])))
        current = dict(lesson_id=Q.lesson_id_of(row['id']), topic=topic, by=by) if topic else None
        if current:
            current['subs'] = Q.subs_of(row['id'])
        if current and by != 'source' and tag.get('confidence'):
            current['confidence'] = tag['confidence']
        items.append({'id': row['id'], 'state': state, 'current': current, 'lessons': scope, 'curriculum': position,
                      'candidates': [{'lesson_id': t['lesson_id'], 'topic': t['topic'], 'subs': t.get('subs') or [],
                                     'score': ranking.get(_key(t), 0)}
                                     for t in ranked[:6]]})
        lessons.update(scope)
    # gz（难以定位的工作站题）没有候选课时，队列附全词表，网页靠搜索从全部探究点里挑。
    if scoped and ('gz', None) in scoped and not ids:
        lessons.update(model.by_lesson)
    vocab = {lid: {'section': topics[0].get('section'), 'title': topics[0].get('lesson'),
                   'topics': [{'topic': t['topic'], 'summary': t.get('summary', ''), 'subs': t.get('subs') or []} for t in topics]}
             for lid, topics in model.by_lesson.items() if lid in lessons}
    _rank_cache_store(rank_cache, rank_dirty)
    OUT.out('标签列表：%d 题（AI 标注 %d，未标注 %d，教师修改 %d，原书 %d）' %
            (len(items), counts['machine'], counts['none'], counts['teacher'], counts['source']))
    return {'vocab_version': model.vocab.get('version'), 'count': len(items), 'totals': dict(counts), 'items': items, 'lessons': vocab}


def _validate_decisions(items, model, agent=True):
    if not isinstance(items, list):
        raise CliError(2, '决定文件 items 必须是数组')
    clean, seen = [], set()
    for decision in items:
        if not isinstance(decision, dict):
            raise CliError(2, '每项决定必须是对象')
        iid = decision.get('id')
        if not isinstance(iid, str) or iid not in Q.index_by_id() or iid in seen:
            raise CliError(2, '决定有未知或重复的 ID：%s' % iid)
        Q.require_active(iid)
        seen.add(iid)
        row = Q.index_by_id()[iid]
        if not all(isinstance(decision.get(k), str) and decision[k].strip() for k in ('lesson_id', 'topic')):
            raise CliError(2, '%s 必须给出字符串 lesson_id 与 topic' % iid)
        key = decision.get('lesson_id'), decision.get('topic')
        candidate_keys = {_key(t) for t in model.candidates(row)}
        # Teacher review may explicitly correct a source worksheet's lesson
        # scope; agent decisions remain closed to the inferred source scope.
        if key not in candidate_keys and not (not agent and key in {_key(t) for t in model.by_lesson.get(key[0], [])}):
            raise CliError(2, '探究点不在该题的候选课时词表内：%s / %s' % (iid, key))
        if agent and row.get('topic') and key != (_lesson_id(row), row['topic']):
            raise CliError(2, '不能覆盖原书自带的探究点：%s' % iid)
        subs = decision.get('subs')
        if subs is None:
            decision.pop('subs', None)      # 未携带与显式 null 等价：不写小标签（保留语义见 commit）
        else:
            if not isinstance(subs, list) or not all(isinstance(s, str) and s.strip() for s in subs):
                raise CliError(2, '%s 的 subs 必须是非空字符串数组（可不携带该键）' % iid)
            subs = list(dict.fromkeys(s.strip() for s in subs))
            if subs:
                topic_entry = next((t for t in model.by_lesson.get(key[0], []) if t['topic'] == key[1]), None)
                allowed = (topic_entry or {}).get('subs') or []
                if not allowed:
                    raise CliError(2, '%s 的探究点 %s / %s 尚未维护小标签词表，先 qb classify subs --add 再挂（教师同样受限）' % (iid, key[0], key[1]))
                extra = [s for s in subs if s not in allowed]
                if extra:
                    raise CliError(2, '%s 的小标签不在 %s / %s 词表内：%s' % (iid, key[0], key[1], '、'.join(extra)))
                if agent and decision.get('confidence') == '低':
                    raise CliError(2, '%s 是低置信决定，不能携带小标签' % iid)
            decision['subs'] = subs
        if agent:
            reason, confidence = decision.get('reason'), decision.get('confidence')
            if not isinstance(reason, str) or not reason.strip() or confidence not in ('高', '中', '低'):
                raise CliError(2, '%s 必须有 reason 与 高/中/低 confidence' % iid)
            evidence = {g for g in _grams(reason) if re.search(r'[\w\u4e00-\u9fff]{2}', g)}
            text = model.text(iid)
            quoted = re.findall(r'[“「『"\']([^”」』"\']{4,})[”」』"\']', reason)
            # 单字母公式可能没有连续两个文字字符，允许显式引用真实数学片段。
            math_evidence = any(re.search(r'[a-zA-Z0-9]', q) and
                                _normalized(q).replace('$', '') in _normalized(text).replace('$', '')
                                for q in quoted)
            if not evidence.intersection(_grams(text)) and not math_evidence:
                raise CliError(2, '%s 的 reason 没有引用题干关键词' % iid)
        clean.append(dict(decision))
    return clean


@Q.serialized_write
def commit_label_decisions(items, writer='agent', model=None, dry_run=False):
    """按 writer 走完整 commit 写入护栏链；cmd_commit 与题池跨探究点挂载共用这一条实现。

    词表闭集与证据校验（_validate_decisions）→ 保护检查（教师标签/原书标签；writer='agent'
    时金标准同样受保护，命中的条目跳过并记入 protected_ids；writer='teacher' 命中教师/原书
    保护即抛错，沿用“不能在题池里改”的现状）→ by/confirmed 落定 → writer='agent' 低置信转待
    核对（撤出已有标签并保留 previous）→ 机器覆盖守卫 → 原子写 待核对.json 与 主题标注.json。
    原题只读；任何受保护结论都不会被静默覆盖。

    小标签（subs）：决定显式携带时按目标探究点词表闭集写入；不携带时当前 (lesson_id, topic)
    不变则保留旧值、变了则清空（旧 subs 不跨探究点带走）。低置信决定不能携带 subs。
    """
    if writer not in ('agent', 'teacher'):
        raise CliError(2, 'writer 只能是 teacher 或 agent：%r' % writer)
    # 兼容旧 model 参数，但保护依据必须在持锁后从最新词表、原题和教师标注重建。
    model = Classifier()
    agent = writer == 'agent'
    clean = _validate_decisions(items, model, agent=agent)
    tags = dict(Q.load_topic_tags())
    pending = dict(_read(Q.path('classification_pending'), {'items': {}})['items'])
    gold_ids = {i['id'] for i in _read(Q.path('classification_gold'), {'items': []})['items']}
    stats, protected_ids = collections.Counter(), []
    for d in clean:
        iid = d.pop('id')
        protected = _protected(tags.get(iid, {})) or Q.index_by_id()[iid].get('topic') or (agent and iid in gold_ids)
        if protected:
            if not agent:
                raise CliError(2, '%s 已有其他探究点（%s），不能在题池里改；请使用修改标签' % (iid, Q.topic_of(iid)[0]))
            stats['protected'] += 1
            protected_ids.append(iid)
            continue
        old = tags.get(iid) or {}
        if 'subs' not in d:
            kept = (old.get('lesson_id'), old.get('topic')) == (d['lesson_id'], d['topic'])
            d['subs'] = list(old.get('subs') or []) if kept else []
        d.update({'by': writer, 'confirmed': not agent, 'vocab_version': model.vocab.get('version')})
        if agent and d['confidence'] == '低':
            # 低置信自动标注退出选题，等待 agent 补充判断；保留旧值可追溯。
            previous = tags.pop(iid, None)
            if previous:
                d['previous'] = previous
                stats['withdrawn'] += 1
            pending[iid] = d
            stats['pending'] += 1
        else:
            tags[iid] = d
            pending.pop(iid, None)
            stats['accepted'] += 1
    result = {'stats': dict(stats), 'protected_ids': protected_ids, 'written': None, 'pending_written': None}
    _guard_replacements(tags, model, agent=agent)
    if not any(stats[k] for k in ('accepted', 'pending', 'withdrawn')):
        return result
    if dry_run:
        Q.stage_topic_tags(tags)
    else:
        with _restore_on_error(Q.path('classification_pending'), Q.path('topic_tags')):
            result['pending_written'] = _atomic(Q.path('classification_pending'), {'schema': 'classify-pending/v0.1', 'items': pending})
            result['written'] = _write_tags(tags)
    return result


@Q.serialized_write
def cmd_commit(args):
    decisions = _read(args.file)
    if not isinstance(decisions, dict):
        raise CliError(2, '决定文件必须是含 items 的对象')
    model = Classifier()
    if decisions.get('vocab_version') and decisions['vocab_version'] != model.vocab.get('version'):
        raise CliError(2, '决定文件词表版本已过期，请重新 propose')
    result = commit_label_decisions(decisions.get('items'), writer='agent', model=model,
                                    dry_run=getattr(args, 'dry_run', False))
    OUT.out('分类决定：%s' % result['stats'])
    return result


REVIEW_COLUMNS = ['id', '出处', '题干前60字', '现探究点', '小标签', 'by', 'confidence', '教师改为', '确认', '备注', '候选课时', '教师课时']


@Q.serialized_write
def cmd_review(args):
    model, tags = Classifier(), dict(Q.load_topic_tags())
    if getattr(args, 'export', None):
        buffer = io.StringIO(newline='')
        writer = csv.DictWriter(buffer, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        pending = _read(Q.path('classification_pending'), {'items': {}})['items']
        count = 0
        for row in Q.load_index():
            tag = tags.get(row['id'], {})
            if Q.is_deleted(row['id']) or not _selected(row, getattr(args, 'chapters', None)):
                continue
            if getattr(args, 'only_unconfirmed', False) and (row.get('topic') or _protected(tag)):
                continue
            item, data = Q.get_item(row['id'])
            topic, by = Q.topic_of(row['id'])
            writer.writerow({'id': row['id'], '出处': Q.source_note(item, data), '题干前60字': model.text(row['id'])[:60],
                             '现探究点': topic or '', '小标签': '|'.join(Q.subs_of(row['id'])), 'by': by or '',
                             'confidence': tag.get('confidence', ''), '备注': pending.get(row['id'], {}).get('reason', ''),
                             '候选课时': '|'.join(lessons_in_scope(row, list(model.by_lesson))), '教师课时': ''})
            count += 1
        result = {'count': count, 'written': None}
        if not getattr(args, 'dry_run', False):
            result['written'] = _atomic(args.export, '\ufeff' + buffer.getvalue(), csv_text=True)
        OUT.out('核对表：%d 题' % count)
        return result
    source = getattr(args, 'import_file', None)
    if not source:
        raise CliError(2, '必须指定 --export 或 --import')
    try:
        with open(source, encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            if not {'id', '教师改为', '确认'} <= set(reader.fieldnames or []):
                raise CliError(2, '核对表缺少 id、教师改为 或 确认 列')
            has_subs_column = '小标签' in set(reader.fieldnames or [])
            rows = list(reader)
    except (OSError, UnicodeError, csv.Error) as e:
        raise CliError(2, '无法读取核对表：%s' % e) from e
    decisions, seen = [], set()
    for r in rows:
        iid = r.get('id', '').strip()
        if iid in seen or iid not in Q.index_by_id():
            raise CliError(2, '核对表有重复或不存在 ID：%s' % iid)
        seen.add(iid)
        target, confirm = (r.get('教师改为') or '').strip(), (r.get('确认') or '').strip().lower()
        if confirm not in ('', '0', 'false', '否', '1', 'true', 'yes', '是', '确认', '✓'):
            raise CliError(2, '无法识别确认值：%s / %s' % (iid, confirm))
        if not target and confirm not in ('1', 'true', 'yes', '是', '确认', '✓'):
            continue
        row = Q.index_by_id()[iid]
        lid = (r.get('教师课时') or '').strip()
        if not target:
            target = Q.topic_of(iid)[0]
            lid = lid or Q.lesson_id_of(iid)
        # Teacher lesson is an explicit scope correction (for example, a source
        # worksheet may place a topic in a neighboring lesson). Once supplied,
        # resolve the topic within that lesson instead of rejecting it against
        # the source row's inferred scope.
        pool = model.by_lesson.get(lid, []) if lid else model.candidates(row)
        candidates = [t for t in pool if t['topic'] == target]
        if len(candidates) != 1:
            raise CliError(2, '教师探究点不存在或跨课时重名，请填写教师课时：%s / %s' % (iid, target))
        decision = {'id': iid, 'topic': target, 'lesson_id': candidates[0]['lesson_id'],
                    'by': 'teacher', 'confirmed': True, 'confidence': '高', 'reason': r.get('备注') or '教师修改',
                    'vocab_version': model.vocab.get('version')}
        # 教师按 | 分隔的小标签按词表闭集透传；没有“小标签”列的旧核对表不携带（保留语义同 commit）。
        if has_subs_column:
            decision['subs'] = [s.strip() for s in (r.get('小标签') or '').split('|') if s.strip()]
        decisions.append(decision)
    clean = _validate_decisions(decisions, model, agent=False)
    pending = dict(_read(Q.path('classification_pending'), {'items': {}})['items'])
    for d in clean:
        iid = d.pop('id')
        old = tags.get(iid) or {}
        if 'subs' not in d:
            kept = (old.get('lesson_id'), old.get('topic')) == (d['lesson_id'], d['topic'])
            d['subs'] = list(old.get('subs') or []) if kept else []
        tags[iid] = d
        pending.pop(iid, None)
    result = {'confirmed': len(clean), 'written': None}
    if not getattr(args, 'dry_run', False):
        with _restore_on_error(Q.path('classification_pending'), Q.path('topic_tags')):
            _atomic(Q.path('classification_pending'), {'schema': 'classify-pending/v0.1', 'items': pending})
            result['written'] = _write_tags(tags)
    OUT.out('教师修改：%d 题' % len(clean))
    return result


def _clean_subs(values, what='小标签'):
    """命令行/决定里的一串小标签：非空字符串、首尾去空白、同批去重（保序）。"""
    if not values:
        raise CliError(2, '至少给出一个%s' % what)
    subs = []
    for s in values:
        if not isinstance(s, str) or not s.strip():
            raise CliError(2, '%s必须是非空字符串：%r' % (what, s))
        s = s.strip()
        if s not in subs:
            subs.append(s)
    return subs


def _sub_references(lesson_id, topic, wanted):
    """主题标注与小问标注里引用这些小标签的条目数 {{{'tags': n, 'subparts': n}}}。"""
    tags = subparts = 0
    for tag in Q.load_topic_tags().values():
        if (tag.get('lesson_id'), tag.get('topic')) == (lesson_id, topic) and set(tag.get('subs') or []) & set(wanted):
            tags += 1
    path = Q.path('subpart_tags') if 'subpart_tags' in Q.config()['paths'] else None
    if path and os.path.exists(path):
        for parts in (_read(path, {'items': {}}).get('items') or {}).values():
            for tag in (parts or {}).values():
                if isinstance(tag, dict) and (tag.get('lesson_id'), tag.get('topic')) == (lesson_id, topic) \
                        and set(tag.get('subs') or []) & set(wanted):
                    subparts += 1
    return {'tags': tags, 'subparts': subparts}


@Q.serialized_write
def _migrate_annotation_subs(lesson_id, topic, transform):
    """对存量标注按 transform(subs) 更新；清空时移除 subs 键。返回 {{'tags': n, 'subparts': n}} 更新条数。"""
    tags = copy.deepcopy(Q.load_topic_tags())
    changed = {'tags': 0, 'subparts': 0}
    for tag in tags.values():
        if (tag.get('lesson_id'), tag.get('topic')) != (lesson_id, topic) or 'subs' not in tag:
            continue
        new = transform(tag.get('subs') or [])
        if new != (tag.get('subs') or []):
            if new:
                tag['subs'] = new
            else:
                del tag['subs']
            changed['tags'] += 1
    path = Q.path('subpart_tags') if 'subpart_tags' in Q.config()['paths'] else None
    doc = _read(path, {'items': {}}) if path and os.path.exists(path) else None
    if doc is not None:
        for parts in (doc.get('items') or {}).values():
            for tag in (parts or {}).values():
                if not isinstance(tag, dict) or (tag.get('lesson_id'), tag.get('topic')) != (lesson_id, topic) or 'subs' not in tag:
                    continue
                new = transform(tag.get('subs') or [])
                if new != (tag.get('subs') or []):
                    if new:
                        tag['subs'] = new
                    else:
                        del tag['subs']
                    changed['subparts'] += 1
    with _restore_on_error(Q.path('topic_tags'), path):
        if changed['tags']:
            _write_tags(tags)
        if changed['subparts']:
            _atomic(path, doc)
    return changed


SUBS_IMPORT_MAX_PER_TOPIC = 20   # 与网页标签本 SUB_MAX_COUNT 对齐（2026-10-02 教师决定 8→20）
SUB_IMPORT_MAX_LEN = 30          # 与网页标签本 SUB_MAX_LEN 对齐


@Q.serialized_write
def _subs_import(path, dry):
    """--import 批量新增小标签：整批校验任一不合格全拒、词表只原子写一次。

    输入 {'items': [{lesson_id, topic, subs[], ...}]}（或裸数组）；多余键（rationale、证据题号）
    不进词表，只在结果里透传给教师过目。合并语义与 --add 相同：与存量并集、保序去重；
    合并后超过网页上限（20 条/条长 30 字）整批拒。"""
    doc = _read(os.path.expanduser(path))
    items = doc.get('items') if isinstance(doc, dict) else doc
    if not isinstance(items, list) or not items:
        raise CliError(2, '导入文件需要非空的 items 数组：%s' % path)
    vocab = _vocab_for_write()
    by_key = {(t.get('lesson_id'), t.get('topic')): t for t in vocab['topics'] if isinstance(t, dict)}
    errors, rows = [], []
    for i, item in enumerate(items):
        where = '第 %d 条' % (i + 1)
        if not isinstance(item, dict):
            errors.append('%s 不是对象' % where)
            continue
        lesson_id, topic = item.get('lesson_id'), item.get('topic')
        if not isinstance(lesson_id, str) or not isinstance(topic, str):
            errors.append('%s 缺 lesson_id/topic' % where)
            continue
        where = '%s / %s' % (lesson_id, topic)
        target = by_key.get((lesson_id, topic))
        if target is None:
            errors.append('%s 不在探究点词表内' % where)
            continue
        subs = item.get('subs')
        if not isinstance(subs, list):
            errors.append('%s 的 subs 需要数组' % where)
            continue
        try:
            subs = _clean_subs(subs, what='小标签')
        except CliError as e:
            errors.append('%s：%s' % (where, e.args[0]))
            continue
        overlong = [s for s in subs if len(s) > SUB_IMPORT_MAX_LEN]
        if overlong:
            errors.append('%s 小标签超过 %d 字：%s' % (where, SUB_IMPORT_MAX_LEN, '、'.join(overlong)))
            continue
        new = [s for s in subs if s not in target['subs']]
        merged = list(target['subs']) + new
        if len(merged) > SUBS_IMPORT_MAX_PER_TOPIC:
            errors.append('%s 合并后 %d 条超过上限 %d' % (where, len(merged), SUBS_IMPORT_MAX_PER_TOPIC))
            continue
        rows.append({'lesson_id': lesson_id, 'topic': topic, 'target': target, 'new': new, 'merged': merged,
                     'note': {k: v for k, v in item.items() if k not in ('lesson_id', 'topic', 'subs')}})
    if errors:
        raise CliError(2, '导入文件 %d 条不合格，整批拒：%s' % (len(errors), '；'.join(errors)), {'errors': errors})
    total_new = sum(len(r['new']) for r in rows)
    result = {'action': 'import', 'dry_run': dry, 'topics': len(rows), 'total_new': total_new,
              'items': [{'lesson_id': r['lesson_id'], 'topic': r['topic'], 'added': r['new'],
                         'subs': r['merged'], 'note': r['note']} for r in rows]}
    for r in rows:
        if r['new']:
            OUT.out('小标签：%s / %s +%d %s' % (r['lesson_id'], r['topic'], len(r['new']), '、'.join(r['new'])))
        else:
            OUT.out('小标签：%s / %s 已全部存在，跳过' % (r['lesson_id'], r['topic']))
    if total_new == 0:
        OUT.out('小标签批量导入：无变化，词表未写')
        result['written'] = None
        return result
    if dry:
        OUT.out('小标签批量导入（演练）：%d 个探究点共新增 %d 条，--dry-run 未写入' % (len(rows), total_new))
        result['written'] = None
        return result
    for r in rows:
        r['target']['subs'] = r['merged']
    result['written'] = _write_vocab(vocab)
    result['vocab_version'] = vocab.get('version')
    OUT.out('小标签批量导入：%d 个探究点共新增 %d 条，词表已更新 %s' % (len(rows), total_new, result['vocab_version']))
    return result


@Q.serialized_write
def cmd_subs(args):
    """探究点二级小标签词表：--list 只读；--add/--remove/--rename/--import 写入（首次写升级到 v0.3）。

    remove 默认在有存量标注引用时拒绝并报告引用计数，--prune 才同步摘除；rename 改词表名并迁移
    存量标注引用；--import 从 JSON 批量新增（整批校验、词表只写一次）。全部原子写，写后更新 vocab_version。"""
    if getattr(args, 'list_mode', False):
        vocab = _read(_vocab_path())
        topics = vocab.get('topics') if isinstance(vocab, dict) else None
        if not isinstance(topics, list):
            raise CliError(2, '探究点词表格式不对：缺少 topics 数组')
        lesson_id = getattr(args, 'lesson_id', None)
        filters = list(getattr(args, 'filters') or [])
        rows = [{'lesson_id': t.get('lesson_id'), 'topic': t.get('topic'), 'subs': list(t.get('subs') or [])}
                for t in topics if isinstance(t, dict)
                and (not lesson_id or t.get('lesson_id') == lesson_id)
                and (not filters or t.get('topic') in filters)]
        if lesson_id and not rows:
            raise CliError(2, '课时不存在或没有探究点：%s' % lesson_id)
        missing = [name for name in filters if name not in {t['topic'] for t in rows}]
        if missing:
            raise CliError(2, '探究点不在%s词表内：%s' % (lesson_id or '', '、'.join(missing)))
        OUT.out('小标签词表：%d 个探究点' % len(rows))
        return {'schema': vocab.get('schema'), 'vocab_version': vocab.get('version'), 'count': len(rows), 'topics': rows}
    import_file = getattr(args, 'import_file', None)
    if import_file:
        return _subs_import(import_file, bool(getattr(args, 'dry_run', False)))
    values = getattr(args, 'add', None) or getattr(args, 'remove', None) or getattr(args, 'rename', None)
    action = 'add' if getattr(args, 'add', None) is not None else 'remove' if getattr(args, 'remove', None) is not None else 'rename'
    if not isinstance(values, list) or len(values) < (3 if action != 'rename' else 4):
        raise CliError(2, '--%s 需要 %s' % (action, '<lesson_id> <topic> <旧名> <新名>' if action == 'rename' else '<lesson_id> <topic> <sub>…'))
    lesson_id, topic = values[0], values[1]
    vocab = _vocab_for_write()
    target = next((t for t in vocab['topics'] if t.get('lesson_id') == lesson_id and t.get('topic') == topic), None)
    if target is None:
        raise CliError(2, '探究点不在词表内：%s / %s' % (lesson_id, topic))
    dry = bool(getattr(args, 'dry_run', False))
    annotation_paths = (Q.path('topic_tags'), Q.path('subpart_tags') if 'subpart_tags' in Q.config()['paths'] else None)
    result = {'action': action, 'lesson_id': lesson_id, 'topic': topic, 'dry_run': dry, 'written': None}
    if action == 'add':
        subs = _clean_subs(values[2:], what='小标签')
        added = [s for s in subs if s not in target['subs']]
        if not added:
            OUT.out('小标签已存在，无变化：%s / %s' % (lesson_id, topic))
            return dict(result, added=[], subs=list(target['subs']), vocab_version=vocab.get('version'))
        final = list(target['subs']) + added
        if not dry:
            target['subs'] = final
            result['written'] = _write_vocab(vocab)
            result['vocab_version'] = vocab.get('version')
        OUT.out('小标签：%s / %s 新增 %s' % (lesson_id, topic, '、'.join(added)))
        return dict(result, added=added, subs=final)
    if action == 'remove':
        subs = _clean_subs(values[2:], what='小标签')
        missing = [s for s in subs if s not in target['subs']]
        if missing:
            raise CliError(2, '小标签不在 %s / %s 词表内：%s' % (lesson_id, topic, '、'.join(missing)))
        referenced = _sub_references(lesson_id, topic, subs)
        if any(referenced.values()) and not getattr(args, 'prune', False):
            raise CliError(2, '小标签正被存量标注引用（主题标注 %d 条、小问标注 %d 条），不加 --prune 不移除' %
                           (referenced['tags'], referenced['subparts']),
                           {'action': action, 'lesson_id': lesson_id, 'topic': topic, 'subs': subs, 'referenced': referenced})
        removed_set = set(subs)
        final = [s for s in target['subs'] if s not in removed_set]
        if not dry:
            with _restore_on_error(_vocab_path(), *annotation_paths):
                target['subs'] = final
                result['written'] = _write_vocab(vocab)
                result['vocab_version'] = vocab.get('version')
                result['pruned'] = _migrate_annotation_subs(lesson_id, topic, lambda old: [s for s in old if s not in removed_set])
        else:
            result['pruned'] = None
        OUT.out('小标签：%s / %s 移除 %s%s' % (lesson_id, topic, '、'.join(subs), '' if any(referenced.values()) else '（无引用）'))
        return dict(result, removed=subs, referenced=referenced, subs=final)
    old_name, new_name = _clean_subs(values[2:4], what='小标签')
    if old_name not in target['subs']:
        raise CliError(2, '小标签不在 %s / %s 词表内：%s' % (lesson_id, topic, old_name))
    if new_name in target['subs']:
        raise CliError(2, '新小标签已存在：%s / %s / %s' % (lesson_id, topic, new_name))
    final = [new_name if s == old_name else s for s in target['subs']]
    if not dry:
        def renamed(old, _old=old_name, _new=new_name):
            out = []
            for s in old:
                s = _new if s == _old else s
                if s not in out:
                    out.append(s)
            return out
        with _restore_on_error(_vocab_path(), *annotation_paths):
            target['subs'] = final
            result['written'] = _write_vocab(vocab)
            result['vocab_version'] = vocab.get('version')
            result['migrated'] = _migrate_annotation_subs(lesson_id, topic, renamed)
    else:
        result['migrated'] = None
    OUT.out('小标签：%s / %s 改名 %s → %s' % (lesson_id, topic, old_name, new_name))
    return dict(result, renamed=[old_name, new_name], subs=final)


_TOPIC_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,39}$')
_TOPIC_TEXT_MAX = 60
_TOPIC_LIST_MAX = 20
_TOPIC_SUB_MAX = 30


def _topic_add_list(values, name, max_len=_TOPIC_TEXT_MAX):
    values = list(values or [])
    if len(values) > _TOPIC_LIST_MAX:
        raise CliError(2, '%s 最多 %d 项' % (name, _TOPIC_LIST_MAX))
    out = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise CliError(2, '%s 必须是非空字符串' % name)
        value = value.strip()
        if len(value) > max_len:
            raise CliError(2, '%s 单项最长 %d 个字符' % (name, max_len))
        if value not in out:
            out.append(value)
    return out


@Q.serialized_write
def cmd_topic_add(args):
    """新增探究点词表项；教师使用已有课时或综合分类，不给题目写标签。"""
    lesson_id = getattr(args, 'lesson_id', '')
    topic = getattr(args, 'topic', '')
    if not isinstance(lesson_id, str) or not isinstance(topic, str):
        raise CliError(2, 'lesson_id 与 topic 必须是字符串')
    lesson_id, topic = lesson_id.strip(), topic.strip()
    if not _TOPIC_ID_RE.fullmatch(lesson_id):
        raise CliError(2, 'lesson_id 格式不对：只允许字母、数字、.、_、:、-，最长 40 个字符')
    if not topic or topic.startswith('-') or len(topic) > _TOPIC_TEXT_MAX or any(ord(c) < 32 or ord(c) == 127 for c in topic):
        raise CliError(2, 'topic 必须是 1–%d 个不含控制字符的字符' % _TOPIC_TEXT_MAX)
    vocab = _vocab_for_write()
    by = getattr(args, 'by', 'agent')
    if by not in ('agent', 'teacher'):
        raise CliError(2, '新增来源只能是 agent 或 teacher')
    existing = next((t for t in vocab['topics'] if t.get('lesson_id') == lesson_id), None)
    if by == 'teacher' and existing is None and lesson_id != 'cx-comprehensive':
        raise CliError(2, '课时不存在，请选择已有课时或综合分类')
    key = (lesson_id, topic)
    if any((t.get('lesson_id'), t.get('topic')) == key for t in vocab['topics']):
        raise CliError(2, '探究点已存在：%s / %s' % key)
    summary = getattr(args, 'summary', '') or ''
    if not isinstance(summary, str):
        raise CliError(2, 'summary 必须是字符串')
    summary = summary.strip()
    if len(summary) > 400 or any(ord(c) < 32 or ord(c) == 127 for c in summary):
        raise CliError(2, 'summary 最长 400 个字符且不能含控制字符')
    methods = _topic_add_list(getattr(args, 'methods', None), 'methods')
    patterns = _topic_add_list(getattr(args, 'patterns', None), 'patterns')
    pitfalls = _topic_add_list(getattr(args, 'pitfalls', None), 'pitfalls')
    subs = _topic_add_list(getattr(args, 'subs', None), 'subs', _TOPIC_SUB_MAX)
    section = getattr(args, 'section', '') or ''
    if not isinstance(section, str):
        raise CliError(2, 'section 必须是字符串')
    section = section.strip()
    if section and (len(section) > 20 or not re.fullmatch(r'[0-9]{1,2}(?:\.[0-9]{1,2}){1,3}', section)):
        raise CliError(2, 'section 须为小节号，如 2.3 或留空')
    lesson = getattr(args, 'lesson', None)
    if lesson is not None and (isinstance(lesson, bool) or not isinstance(lesson, int) or not 1 <= lesson <= 99):
        raise CliError(2, 'lesson 须为 1–99 的整数或留空')
    reason = getattr(args, 'reason', '') or ''
    if not isinstance(reason, str):
        raise CliError(2, 'reason 必须是字符串')
    reason = reason.strip()
    if len(reason) > 400 or any(ord(c) < 32 or ord(c) == 127 for c in reason):
        raise CliError(2, 'reason 最长 400 个字符且不能含控制字符')
    entry = {'lesson_id': lesson_id, 'section': section or (existing or {}).get('section', ''),
             'lesson': lesson if lesson is not None else (existing or {}).get('lesson') or
                       ('综合分类' if lesson_id == 'cx-comprehensive' else None), 'topic': topic,
             'methods': methods, 'pitfalls': pitfalls, 'patterns': patterns, 'confirmed': by == 'teacher',
             'source': by, 'created_by': by, 'summary': summary, 'subs': subs}
    if reason:
        entry['reason'] = reason
    vocab['topics'].append(entry)
    validate_vocab(vocab, complete=False)
    dry = bool(getattr(args, 'dry_run', False))
    result = {'action': 'topic-add', 'lesson_id': lesson_id, 'topic': topic, 'entry': entry,
              'dry_run': dry, 'written': None}
    if not dry:
        result['written'] = _write_vocab(vocab)
        result['vocab_version'] = vocab.get('version')
    OUT.out('%s：%s / %s%s' % ('预演新增探究点' if dry else '新增探究点', lesson_id, topic,
                               '（不写题目标签）' if dry else ''))
    return result


@Q.serialized_write
def cmd_map(args):
    vocab = Q.load_vocab()
    validate_vocab(vocab)
    taxonomy = _read(Q.path('taxonomy'))
    old = _read(Q.path('topic_map'), {'items': {}})
    out = dict(old['items'])
    knowledge = []
    for module in taxonomy['modules']:
        for topic in module['topics']:
            for point in topic['knowledge_points']:
                knowledge.append((point['name'], ' / '.join((module['name'], topic['name'], point['name'])),
                                  [point['name']] + point.get('aliases', [])))
    if not knowledge:
        raise CliError(2, '分类树没有知识点')
    names = collections.Counter(t['topic'] for t in vocab['topics'])
    protected, updated = 0, 0
    for t in vocab['topics']:
        key = t['topic'] if names[t['topic']] == 1 else t['lesson_id'] + '::' + t['topic']
        prev = out.get(key)
        legacy = old['items'].get(t['topic'])
        if not prev and legacy and legacy.get('lesson_id') == t['lesson_id']:
            prev = legacy
        if prev and prev.get('confirmed') is True:
            if key not in out:
                out[key] = dict(prev)
            protected += 1
            continue
        chars = set(t['topic'])
        ranking = []
        for name, path, aliases in knowledge:
            score = max(len(chars & set(a)) / math.sqrt(len(chars) * len(set(a))) for a in aliases if a)
            ranking.append((score, name, path))
        ranking.sort(key=lambda x: (-x[0], x[1]))
        score, name, path = ranking[0]
        out[key] = {'lesson_id': t['lesson_id'], 'topic': t['topic'], 'knowledge': name, 'topic_path': path,
                    'score': round(score, 3), 'candidates': ['%s（%.2f）' % (n, s) for s, n, _ in ranking[1:4]],
                    'by': 'rule', 'confirmed': False}
        updated += 1
    result = {'updated': updated, 'protected': protected, 'count': len(out), 'written': None}
    if not getattr(args, 'dry_run', False):
        result['written'] = _atomic(Q.path('topic_map'), {'schema': 'topic-map/v0.2',
                                  'note': '名称与别名字符重合草稿；跨课时同名以 lesson_id::topic 为键', 'items': out})
    OUT.out('知识点映射：更新 %d，保留确认 %d' % (updated, protected))
    return result


def cmd_report(args):
    vocab, tags = Q.load_vocab(), Q.load_topic_tags()
    mapping = _read(Q.path('topic_map'), {'items': {}})['items']
    chapters, by, confidence = {}, collections.Counter(), collections.Counter()
    topic_counts = {_key(t): {'lesson_id': t['lesson_id'], 'topic': t['topic'], 'usable': 0, 'practice_usable': 0} for t in vocab['topics']}
    knowledge_counts = collections.Counter()
    pending, unconfirmed = [], []
    from qbank.source import describe
    for row in Q.load_index():
        if not _selected(row, getattr(args, 'chapters', None)):
            continue
        iid, tag = row['id'], tags.get(row['id'], {})
        topic, method = Q.topic_of(iid)
        chapter = chapters.setdefault(str(row['chapter']), {'total': 0, 'tagged': 0, 'usable': 0})
        chapter['total'] += 1
        chapter['tagged'] += int(bool(topic))
        chapter['usable'] += int(Q.usable(iid))
        if not topic:
            pending.append(iid)
            continue
        by[method] += 1
        confidence['原书' if method == 'source' else tag.get('confidence', '未记录')] += 1
        if method != 'source' and not _protected(tag):
            unconfirmed.append(iid)
        lid = _lesson_id(row) if method == 'source' else tag.get('lesson_id')
        key = lid, topic
        usable = Q.usable(iid)
        if key in topic_counts and usable:
            topic_counts[key]['usable'] += 1
            # weak 来源不可进入巩固选题池。
            if row['prefix'] != 'dx' and describe(iid)['level'] != 'weak':
                topic_counts[key]['practice_usable'] += 1
        mapped = mapping.get((lid or '') + '::' + topic) or mapping.get(topic)
        if mapped and usable:
            knowledge_counts[mapped['knowledge']] += 1
    for counts in chapters.values():
        counts['coverage'] = counts['tagged'] / counts['total'] if counts['total'] else 0
    topics = [c for c in topic_counts.values() if not getattr(args, 'chapters', None) or _lesson_chapter(c['lesson_id']) in args.chapters]
    result = {'chapters': chapters, 'by': dict(by), 'confidence': dict(confidence), 'topics': topics,
              'knowledge_usable': dict(knowledge_counts), 'shortages': [t for t in topics if t['practice_usable'] < _cfg()['min_practice_per_topic']],
              'practice_target': _cfg()['min_practice_per_topic'], 'pending_count': len(pending), 'pending': pending,
              'unconfirmed_count': len(unconfirmed), 'unconfirmed': unconfirmed}
    for chapter, counts in chapters.items():
        OUT.out('第 %s 章：%d/%d = %.1f%%' % (chapter, counts['tagged'], counts['total'], counts['coverage'] * 100))
    OUT.out('待判 %d 题；未经教师确认 %d 题；缺巩固题探究点 %d 个' % (len(pending), len(unconfirmed), len(result['shortages'])))
    return result
