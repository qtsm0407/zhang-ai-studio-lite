"""idguard.py — 重抽已入库文档时保持题目 ID 不变。

学科网等来源的 ID 按条目在文档里出现的顺序编号（zx-a22-q06 = 第 6 个条目），抽取规则一变，后面的题会整体换号，
而旧 ID 已被教师标注、验收集、题池和学生已发题引用。这里按内容把新条目对回旧 ID：
  1. 完整文字指纹（题干、选项、小问）按文档顺序对齐；
  2. 剩下的在两段对齐之间，改用去掉公式后的文字骨架对齐（旧版把 MathType 公式记作“[公式]”，新版补成了公式）；
  3. 仍对不上的，同一空档里按顺序、相似度 ≥ 0.9 配对。
对上的沿用旧 ID 与旧的 duplicate_of；新认出的条目用从没用过的新序号；旧 ID 消失时检查引用，被引用就拒绝写入。
"""
import difflib, glob, json, os, re

from qbank import bank as Q

ID_TOKEN = re.compile(r'"(zx-[A-Za-z0-9.]+-[A-Za-z0-9]+)"')


def _norm(text):
    return re.sub(r'\s+', '', text or '')


def _texts(item):
    parts = [item['stem'].get('plain')]
    parts += [o.get('plain') for o in item.get('options', [])]
    for sp in item.get('subparts', []):
        parts.append(sp.get('plain'))
        parts += [o.get('plain') for o in sp.get('options', [])]
    text = ''.join(p or '' for p in parts)
    if not _norm(text):                                 # 题干为空（题目只剩在解析里等）时按答案与解析认题，否则每次重抽都换新号
        extra = ''.join((item.get(k) or {}).get('plain') or '' for k in ('answer', 'solution'))
        text = '解析：' + extra if _norm(extra) else ''
    return text


def fingerprint(item):
    return _norm(_texts(item))


def skeleton(item):
    """去掉公式、[公式]、[图] 后的文字骨架。"""
    return _norm(re.sub(r'\$[^$]*\$|\[公式\]|\[图\]', '', _texts(item)))


def align(old, new):
    """返回 {新下标: 旧下标}，保持文档顺序。"""
    pairs = {}

    def match(keys_old, keys_new, io, jn):
        sm = difflib.SequenceMatcher(None, [keys_old[i] for i in io], [keys_new[j] for j in jn], autojunk=False)
        for block in sm.get_matching_blocks():
            for k in range(block.size):
                a, b = io[block.a + k], jn[block.b + k]
                if keys_old[a]:                         # 空指纹（题干为空等）不据此配对
                    pairs[b] = a

    def gaps():
        used_old = sorted(pairs.values())
        used_new = sorted(pairs)
        bounds = [(-1, -1)] + sorted((pairs[j], j) for j in used_new) + [(len(old), len(new))]
        for (a0, b0), (a1, b1) in zip(bounds, bounds[1:]):
            yield [i for i in range(a0 + 1, a1) if i not in used_old], [j for j in range(b0 + 1, b1) if j not in pairs]

    full_old, full_new = [fingerprint(i) for i in old], [fingerprint(i) for i in new]
    match(full_old, full_new, list(range(len(old))), list(range(len(new))))
    skel_old, skel_new = [skeleton(i) for i in old], [skeleton(i) for i in new]
    for io, jn in list(gaps()):
        if io and jn:
            match(skel_old, skel_new, io, jn)
    for io, jn in list(gaps()):
        start = 0
        for a in io:
            for k in range(start, len(jn)):
                b = jn[k]
                if skel_old[a] and difflib.SequenceMatcher(None, skel_old[a], skel_new[b], autojunk=False).ratio() >= 0.9:
                    pairs[b] = a
                    start = k + 1
                    break
    return pairs


def _number(iid):
    m = re.search(r'(\d+)$', iid)
    return int(m.group(1)) if m else 0


def stabilize(items, old_items):
    """按内容把 items（新抽取、带自然编号 ID）对回 old_items 的 ID。原地改写 items，返回报告。"""
    if not old_items:
        return {'matched': 0, 'new': [], 'vanished': []}
    pairs = align(old_items, items)
    old_ids = {it['id'] for it in old_items}
    kept = {items[j]['id']: old_items[a] for j, a in pairs.items()}
    taken = set(old_ids)
    next_no = max([_number(i) for i in old_ids] + [_number(it['id']) for it in items] + [0]) + 1
    renamed, fresh = {}, []
    for j, it in enumerate(items):
        if j in pairs:
            renamed[it['id']] = old_items[pairs[j]]['id']
            continue
        natural = it['id']
        if natural in taken or natural in renamed.values():
            natural = re.sub(r'\d+$', '%02d' % next_no, natural)
            next_no += 1
        renamed[it['id']] = natural
        taken.add(natural)
        fresh.append(natural)
    for it in items:
        old = kept.get(it['id'])
        it['id'] = renamed[it['id']]
        if old and old.get('duplicate_of'):
            it['duplicate_of'] = old['duplicate_of']
    new_ids = {it['id'] for it in items}
    for it in items:                                    # 重复题指向同文档里已消失的题时去掉，交给去重重新判断
        if it.get('duplicate_of') and it['duplicate_of'] in old_ids and it['duplicate_of'] not in new_ids:
            it.pop('duplicate_of')
    vanished = sorted(old_ids - new_ids)
    return {'matched': len(pairs), 'new': fresh, 'vanished': vanished}


def reference_sources():
    """(类别, 路径) —— 可能引用题库 ID 的文件；私有根下的只报类别、不报文件名。"""
    out = [('主题标注', Q.path('topic_tags'))]
    out += [('分类/' + os.path.basename(p), p) for p in sorted(glob.glob(os.path.join(Q.ROOT, '分类', '*.json')))]
    out += [('考试/' + os.path.relpath(p, os.path.join(Q.ROOT, '考试')), p)
            for p in sorted(glob.glob(os.path.join(Q.ROOT, '考试', '**', '*.json'), recursive=True))]
    private = Q.private_root()
    if private and os.path.isdir(private):
        out += [('私有学情档案', p) for p in glob.glob(os.path.join(private, '**', '*.json'), recursive=True)]
    out += [('题库重复题指向', p) for p in glob.glob(os.path.join(Q.bank_dir(), '*', '*.json'))]
    return out


def references(ids, exclude=()):
    """{ID: [引用类别...]}；exclude 为不算引用的文件（被重抽的文档自身）。"""
    ids = set(ids)
    exclude = {os.path.abspath(p) for p in exclude}
    # 已删除题仍须可恢复；重抽或退回原件不能静默丢掉它们。
    found = {iid: ['题库删除记录'] for iid in ids if iid in Q.deleted_records()}
    for kind, path in reference_sources():
        if os.path.abspath(path) in exclude or not os.path.isfile(path):
            continue
        try:
            with open(path, encoding='utf-8') as f:
                text = f.read()
        except (OSError, UnicodeDecodeError):
            continue
        if kind == '题库重复题指向':
            hits = set(re.findall(r'"duplicate_of":\s*"([^"]+)"', text)) & ids
        else:
            hits = set(ID_TOKEN.findall(text)) & ids
        for iid in hits:
            found.setdefault(iid, [])
            if kind not in found[iid]:
                found[iid].append(kind)
    return found
