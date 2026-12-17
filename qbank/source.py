"""source.py — 题目来源展示、统计、文件核验与保守的精确原题匹配。

来源三级（v1 计划第二节）：strong（文件 + 位置 + 证据）/ document（只有文件 + 页）/ weak（只有一句来源文字）。
全品（dx lx by cp cb js）与学科网（zx）由抽取器直接从原件切出，文件与位置齐全，一律 strong；
工作站导入（gz）按题内 source.level；其余 weak。weak 不进选题池（选题前缀白名单已排除）。

    python3 qb source show <id> [<id> ...]
    python3 qb source stats
"""
import collections
import copy
import difflib
import hashlib
import json
import os
import tempfile
from pathlib import Path

from qbank import bank as Q
from qbank.envelope import CliError, OUT
from qbank.dedupe import fingerprint, statement

QUANPIN = {'dx', 'lx', 'by', 'cp', 'cb', 'js'}
ADAPTER = {'全品学练考 高中数学 必修第一册 RJA': 'extract_quanpin', '学科网资料': 'extract_zxxk', '小张的AI工作台 question-bank': 'workstation_import'}


def describe(iid):
    it, data = Q.get_item(iid)
    if not it:
        return None
    row = it['_row']
    src = it.get('source') or {}
    fsrc = data.get('source') or {}
    if src.get('level'):
        level = src['level']
    elif row['prefix'] in QUANPIN or row['prefix'] == 'zx':
        level = 'strong'
    else:
        level = 'weak'
    return {'id': iid, 'provider': src.get('provider') or ('学科网' if row['prefix'] == 'zx' else '全品' if row['prefix'] in QUANPIN else row['part']),
            'part': row['part'], 'book': fsrc.get('book'), 'file': src.get('file') or fsrc.get('file'), 'answer_file': fsrc.get('answer_file'),
            'locator': src.get('locator') or Q.source_note(it), 'origin': it['tags'].get('origin'), 'level': level,
            'source_file_ws': src.get('source_file_ws'), 'source_pages_ws': src.get('source_pages_ws'),
            'adapter': src.get('adapter') or ADAPTER.get(fsrc.get('book'), '未知'), 'sha256': src.get('sha256'), 'evidence': src.get('evidence'),
            'duplicate_of': it.get('duplicate_of'), 'usable': Q.usable(iid)}


def file_evidence(filename):
    """只读取真实文件，记录相对原件根路径及内容哈希。"""
    base = Q.originals_root()
    if not base:
        raise CliError(3, '未设置 originals_root')
    path = Path(filename).expanduser()
    if not path.is_absolute():
        path = Path(base) / path
    path = path.resolve()
    if not path.is_relative_to(Path(base).resolve()):
        raise CliError(2, '来源文件必须位于 originals_root 内；可用 QB_ORIGINALS_ROOT 指定导出原件根')
    if not path.is_file():
        raise CliError(2, '找不到来源文件：%s' % path)
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(block)
    return {'file': os.path.relpath(path, Path(base).resolve()), 'sha256': digest.hexdigest()}


def atomic_json(path, data):
    atomic_text(path, json.dumps(data, ensure_ascii=False, indent=1) + '\n')


def atomic_text(path, text):
    """同目录临时文件，全部写成功后替换；出错保留已有文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def refresh_index():
    from qbank import extract_quanpin as X
    index = X.write_index([str(p) for p in Path(Q.bank_dir()).glob('*/*.json')])
    X.write_todo(index)
    Q._files.clear()
    Q.load_index(force=True)
    return len(index)


def _write_items(changes):
    files = {}
    for iid, updated in changes.items():
        current, data = Q.get_item(iid)
        path = current['_file']
        doc = files.setdefault(path, copy.deepcopy(data))
        doc['items'] = [updated if i['id'] == iid else i for i in doc['items']]
    for path, data in files.items():
        atomic_json(path, data)
    if files:
        refresh_index()


def _clean_item(item):
    return copy.deepcopy({k: v for k, v in item.items() if not k.startswith('_')})


def _source_warnings(item):
    item['checks']['warnings'] = [w for w in item['checks']['warnings'] if not w.startswith('来源级别 ')
                                and w not in ('来源原件未取得', '来源原件 sha256 不一致')]


def add_fix_args(parser):
    parser.add_argument('id')
    parser.add_argument('--file', required=True, help='真实原件路径，相对 originals_root 或绝对路径')
    parser.add_argument('--locator', required=True, help='原件中的题号、页码或段落位置')
    parser.add_argument('--evidence', help='额外页图等证据路径；保存哈希，不自动证明内容归属')


def cmd_fix(args):
    item, _ = Q.get_item(args.id)
    if item is None:
        raise CliError(2, '不存在的题目 ID：%s' % args.id)
    if not args.locator.strip():
        raise CliError(2, 'locator 不得为空')
    updated = _clean_item(item)
    src = updated.setdefault('source', {})
    src.update(file_evidence(args.file))
    src.update(locator=args.locator.strip(), level='document', adapter='source_fix', adapter_version='1')
    # 文件和手填位置可以复核，但本身不能证明它就是这道题。
    src['evidence'] = {'kind': 'teacher-location', 'locator': args.locator.strip()}
    if getattr(args, 'evidence', None):
        src['evidence']['attachment'] = file_evidence(args.evidence)
    _source_warnings(updated)
    dry = bool(getattr(args, 'dry_run', False))
    if not dry:
        _write_items({args.id: updated})
    OUT.out('%s%s 来源已核验为 document；内容精确匹配原题后可升 strong' % ('（dry-run）' if dry else '', args.id))
    return {'id': args.id, 'source': src, 'dry_run': dry}


def add_match_args(parser):
    parser.add_argument('ids', nargs='*', help='默认匹配工作站 gz- 题')


def cmd_match(args):
    idx = Q.load_index()
    ids = list(getattr(args, 'ids', None) or [r['id'] for r in idx if r['prefix'] == 'gz'])
    missing = [iid for iid in ids if iid not in Q.index_by_id()]
    if missing:
        raise CliError(2, '不存在的题目 ID：%s' % ' '.join(missing))
    references, exact = {}, {}
    for row in idx:
        if row['prefix'] not in QUANPIN | {'zx'} or row['id'] in ids:
            continue
        item, _ = Q.get_item(row['id'])
        key = fingerprint(item)
        if not key or item.get('duplicate_of') or describe(item['id'])['level'] != 'strong':
            continue
        references[item['id']] = item
        exact.setdefault(key, []).append(item['id'])
    matches, suggestions, unverified, changes = [], [], [], {}
    for iid in ids:
        item, _ = Q.get_item(iid)
        key = fingerprint(item)
        candidate_ids = [x for x in exact.get(key, []) if x != iid]
        verified = None
        for target in candidate_ids:
            view = describe(target)
            try:
                evidence = file_evidence(view['file']) if view['file'] else None
            except (CliError, OSError):
                evidence = None
            if not evidence or (view.get('sha256') and view['sha256'] != evidence['sha256']):
                unverified.append({'id': iid, 'candidate': target, 'reason': '原件缺失或哈希不一致'})
                continue
            verified = (target, view, evidence)
            break
        if verified:
            target, view, evidence = verified
            updated = _clean_item(item)
            updated['duplicate_of'] = target
            updated.setdefault('source', {}).update(evidence, level='strong', locator=view['locator'],
                adapter='source_match', adapter_version='1', evidence={'kind': 'exact-item', 'id': target,
                'fingerprint': key, 'reference_adapter': view['adapter']})
            _source_warnings(updated)
            changes[iid] = updated
            matches.append({'id': iid, 'duplicate_of': target, 'level': 'strong'})
        elif not candidate_ids and key:
            # ponytail: 相似度仅供人工复核；数值、条件差一点也可能是不同题。
            value = statement(item)
            cutoff = Q.config().get('source', {}).get('suggest_similarity', 0.9)
            candidates = []
            matcher = difflib.SequenceMatcher(None, value)
            for rid, ref in references.items():
                if rid == iid:
                    continue
                matcher.set_seq2(statement(ref))
                if matcher.real_quick_ratio() >= cutoff and matcher.quick_ratio() >= cutoff:
                    candidates.append((matcher.ratio(), rid))
            if candidates:
                score, target = max(candidates)
                if score >= cutoff:
                    suggestions.append({'id': iid, 'candidate': target, 'similarity': round(score, 4)})
    dry = bool(getattr(args, 'dry_run', False))
    if not dry:
        _write_items(changes)
    OUT.out('%s来源精确匹配 %d 题；待核相似题 %d；原件未核实 %d' % ('（dry-run）' if dry else '', len(matches), len(suggestions), len(unverified)))
    return {'count': len(ids), 'matches': matches, 'suggestions': suggestions, 'unverified': unverified, 'dry_run': dry}


def cmd_show(args):
    views, missing = [], []
    for iid in args.ids:
        v = describe(iid)
        if not v:
            missing.append(iid); continue
        views.append(v)
        OUT.out('== %s  级别 %s（%s）' % (iid, v['level'], v['adapter']))
        OUT.out('出处：%s' % v['locator'])
        OUT.out('原件：%s' % v['file'])
        if v['source_file_ws']: OUT.out('原文件名（工作站记录）：%s' % v['source_file_ws'])
        if v['answer_file']: OUT.out('答案：%s' % v['answer_file'])
        if v['origin']: OUT.out('原题出处：%s' % v['origin'])
    data = {'items': views, 'missing': missing}
    if missing:
        raise CliError(2, '不存在的题目 ID：%s' % ' '.join(missing), data)
    return data


def cmd_stats(args):
    idx = Q.load_index()
    by_level, by_part, usable_by_level, files = collections.Counter(), collections.Counter(), collections.Counter(), collections.Counter()
    for r in idx:
        v = describe(r['id'])
        by_level[v['level']] += 1
        by_part[v['part']] += 1
        if v['usable']: usable_by_level[v['level']] += 1
        files[v['file'] or '（无）'] += 1
    duplicates = sum(bool(Q.get_item(r['id'])[0].get('duplicate_of')) for r in idx)
    data = {'count': len(idx), 'by_level': dict(by_level), 'usable_by_level': dict(usable_by_level), 'by_part': dict(by_part),
            'source_files': len(files), 'duplicates': duplicates}
    OUT.out('题目 %d 道；来源级别 %s；可用 %s；按来源 %s；原件 %d 个' % (len(idx), dict(by_level), dict(usable_by_level), dict(by_part), len(files)))
    return data
