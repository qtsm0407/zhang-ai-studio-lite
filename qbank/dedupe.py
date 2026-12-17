"""保守的同题判断：完整题干、选项和小问一致才自动标记；题图待核对。"""
import hashlib
import json
import re
import difflib
from bisect import bisect_left
from pathlib import Path

from qbank import bank as Q
from qbank.envelope import CliError, OUT


def statement(item):
    def text(value):
        return re.sub(r'\s+', ' ', value or '').strip()

    def options(values):
        return [(text(o.get('label')), text(o.get('latex') or o.get('plain'))) for o in values]

    parts = item.get('subparts', [])
    # ponytail: 不猜测不同路径题图是否相同；需要图题去重时再加入图片内容哈希。
    if item.get('figures') or any(p.get('figures') for p in parts):
        return None
    stem = item.get('stem', {})
    body = text(stem.get('latex') or stem.get('plain'))
    if '\\includegraphics' in json.dumps([body, parts, item.get('options', [])]):
        return None
    if not body and not parts:
        return None
    return json.dumps([body, options(item.get('options', [])),
                       [(text(p.get('label')), text(p.get('latex') or p.get('plain')),
                         options(p.get('options', []))) for p in parts]], ensure_ascii=False)


def fingerprint(item):
    value = statement(item)
    return hashlib.sha256(value.encode()).hexdigest() if value else None


def mark_duplicates(items, existing=()):
    """保留所有原题，只指向已存在的规范题；不信任工作站的旧 duplicate_of。"""
    seen = {}
    for item in existing:
        checks = item.get('checks', {})
        if not checks.get('latex_compiles') or checks.get('warnings') or (item.get('source') or {}).get('level') in ('weak', 'none'):
            continue
        key = fingerprint(item)
        if key and not item.get('duplicate_of'):
            seen.setdefault(key, item['id'])
    count = 0
    for item in sorted(items, key=lambda i: ((i.get('source') or {}).get('level') in ('weak', 'none'),
                                           bool(i.get('checks', {}).get('warnings')),
                                           not bool(i.get('checks', {}).get('latex_compiles')))):
        key = fingerprint(item)
        if key and key in seen and seen[key] != item['id']:
            item['duplicate_of'] = seen[key]
            count += 1
        elif key:
            seen.setdefault(key, item['id'])
    return count


def add_args(parser):
    parser.add_argument('--threshold', type=float, help='近似候选阈值，默认配置 dedupe.similarity_threshold')
    parser.add_argument('--exact-only', action='store_true', help='只检查完整内容完全一致的题目')
    parser.add_argument('--apply', action='store_true', help='仅为精确相同题写 duplicate_of；默认只报告')


def _similar_candidates(records, threshold):
    """去符号题干相似度只供复核；长度上界先排除不可能达到阈值的配对。"""
    values = []
    for item, key in records:
        stem = item.get('stem', {})
        text = stem.get('plain') or stem.get('latex') or ''
        text += ''.join(p.get('plain') or p.get('latex') or '' for p in item.get('subparts', []))
        normalized = re.sub(r'[\W_]', '', text)
        if normalized:
            values.append((len(normalized), item['id'], normalized, key))
    values.sort()
    lengths = [v[0] for v in values]
    candidates = []
    # ponytail: 当前约 3000 题用长度剪枝的两两比较；数量级增长后再换候选索引。
    for end, (length, iid, value, key) in enumerate(values):
        start = bisect_left(lengths, length * threshold / (2 - threshold), 0, end)
        matcher = difflib.SequenceMatcher(None, '', value, autojunk=False)
        for _, other, text, other_key in values[start:end]:
            if key == other_key:
                continue
            matcher.set_seq1(text)
            if matcher.quick_ratio() < threshold:
                continue
            score = matcher.ratio()
            if score >= threshold:
                candidates.append({'ids': sorted([other, iid]), 'similarity': round(score, 4)})
    return sorted(candidates, key=lambda p: (-p['similarity'], p['ids']))


def cmd_dedupe(args):
    """报告全库同题；显式 --apply 才标记精确重复，原题与来源保持不变。"""
    threshold = getattr(args, 'threshold', None)
    if threshold is None:
        threshold = Q.config().get('dedupe', {}).get('similarity_threshold', 0.85)
    if type(threshold) not in (int, float) or not 0 < threshold <= 1:
        raise CliError(2, '近似阈值必须在 0～1 之间（不含 0）')
    rows = Q.load_index()
    if len({r['id'] for r in rows}) != len(rows):
        raise CliError(2, '索引含重复 ID，需先修复')
    records, groups, skipped = [], {}, []
    for row in rows:
        item, _ = Q.get_item(row['id'])
        if not item:
            raise CliError(3, '索引引用的题目不存在：%s；%s' % (row['id'], Q.REINDEX_HINT))
        key = fingerprint(item)
        if not key:
            skipped.append(item['id'])
            continue
        records.append((item, key))
        groups.setdefault(key, []).append(item)
    exact, changes = [], {}
    for group in groups.values():
        if len(group) < 2:
            continue
        canonical = next((i for i in group if not i.get('duplicate_of') and Q.usable(i['id'])), None)
        pending = []
        if canonical:
            for item in group:
                if item['id'] == canonical['id'] or item.get('duplicate_of'):
                    continue
                updated = {k: v for k, v in item.items() if not k.startswith('_')}
                updated['duplicate_of'] = canonical['id']
                changes[item['id']] = updated
                pending.append(item['id'])
        exact.append({'ids': [i['id'] for i in group], 'canonical': canonical['id'] if canonical else None,
                      'pending': pending, 'reason': None if canonical else '暂无可用的保留题，仅报告'})
    candidates = [] if getattr(args, 'exact_only', False) else _similar_candidates(records, threshold)
    apply = bool(getattr(args, 'apply', False) and not getattr(args, 'dry_run', False))
    if apply and changes:
        destinations = {Path(Q.get_item(iid)[0]['_file']).resolve() for iid in changes}
        destinations.update((Path(Q.path('bank_index')).resolve(), Path(Q.bank_dir()).resolve() / '待修清单.md'))
        protected = [Path(root).resolve() for root in (Q.originals_root(), Q.private_root()) if root]
        for path in destinations:
            if not path.is_relative_to(Path(Q.ROOT).resolve()) or 'com~apple~CloudDocs' in path.parts or any(path.is_relative_to(root) for root in protected):
                raise CliError(2, '去重只能写仓库题库，禁止修改 iCloud、原件或学生私有目录：%s' % path)
        from qbank.source import _write_items
        _write_items(changes)
    result = {'count': len(rows), 'exact': exact, 'candidates': candidates, 'threshold': threshold,
              'skipped': skipped, 'pending': len(changes), 'applied': len(changes) if apply else 0,
              'dry_run': bool(getattr(args, 'dry_run', False)), 'read_only': not apply}
    OUT.out('精确重复 %d 组；近似待核 %d 对；%s %d 题；含图或空题干暂跳过 %d 题' %
            (len(exact), len(candidates), '已标记' if apply else '可标记', len(changes), len(skipped)))
    return result
