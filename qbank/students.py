"""students.py — 学生匿名编号与去标识工具（本机私有根）。

    python3 qb student ids [--dry-run]     按桌面花名册生成/更新 名册映射.json（学号 → 匿名编号）

编号形如 S4K7Q：随机生成、一经分配不再改变，与学号无关。对照表 private_root/名册映射.json（权限 0600）
只在本机：agent、MCP 与服务器上的成长档案只用编号，本机 PDF 仍显示姓名。花名册只读。
"""
import datetime, json, os, re, secrets

from qbank import bank as Q
from qbank.envelope import CliError, OUT

ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'
PID_RE = re.compile(r'^S[%s]{4}$' % ALPHABET)
SNO_RE = re.compile(r'\d{8,}')
BANK_ID_RE = re.compile(r'[a-z][a-z0-9]*-[A-Za-z0-9_.-]+')
SCHEMA = 'roster-map/v1'


def map_path():
    return os.path.join(Q.private_root(), Q.config().get('growth', {}).get('roster_map', '名册映射.json'))


def load_map():
    p = map_path()
    if not os.path.exists(p):
        return {'schema': SCHEMA, 'students': []}
    return json.load(open(p, encoding='utf-8'))


def _save(m):
    from qbank.exam_pool import _replace
    _replace(map_path(), (json.dumps(m, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))


def _new_pid(taken):
    while True:
        pid = 'S' + ''.join(secrets.choice(ALPHABET) for _ in range(4))
        if pid not in taken:
            return pid


def ensure_map(write=True):
    """花名册 → 对照表：新学生追加编号；已有编号不变；不在花名册里的旧条目保留并标 in_roster=false。"""
    from qbank import roster as R
    roster, path = R.load_roster()
    if not roster:
        raise CliError(3, '没有找到桌面花名册（配置.json roster.glob）')
    m = load_map()
    by_sno = {s['sno']: s for s in m['students'] if s.get('sno')}
    taken = {s['pid'] for s in m['students']}
    today = datetime.date.today().isoformat()
    added = changed = 0
    seen = set()
    for name, v in roster.items():
        sno = v.get('sno')
        ent = by_sno.get(sno) if sno else next((s for s in m['students'] if not s.get('sno') and s.get('name') == name), None)
        if ent is None:
            ent = {'pid': _new_pid(taken), 'sno': sno, 'name': name, 'klass': v['class'], 'first_seen': today, 'in_roster': True}
            taken.add(ent['pid']); m['students'].append(ent); added += 1
            if sno:
                by_sno[sno] = ent
        else:
            before = (ent.get('name'), ent.get('klass'), ent.get('in_roster'))
            ent.update(name=name, klass=v['class'], in_roster=True)
            changed += before != (name, v['class'], True)
        seen.add(ent['pid'])
    for s in m['students']:
        if s['pid'] not in seen and s.get('in_roster', True):
            s['in_roster'] = False; changed += 1
    m['schema'] = SCHEMA
    if write and (added or changed or not os.path.exists(map_path())):
        m['updated'] = today
        _save(m)
    return m, added, changed


def archive_digits(text):
    """JSON 长数字次数；只豁免 received[].id 中精确存在公开索引的 ASCII 带前缀题号，不改变原文。

    姓名须另扫完整原文。解析或索引不可用时按原文保守扫描；数字保持原始写法，重复键不豁免。
    """
    if not SNO_RE.search(text):
        return 0

    def unique_object(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError('duplicate JSON key')
            obj[key] = value
        return obj

    try:
        data = json.loads(text, object_pairs_hook=unique_object, parse_int=str, parse_float=str)
        ids = Q.index_by_id()
    except (ValueError, OSError, CliError, KeyError, TypeError):
        return len(SNO_RE.findall(text))

    def mask(value):
        if isinstance(value, dict):
            rows = value.get('received')
            for row in rows if isinstance(rows, list) else []:
                iid = row.get('id') if isinstance(row, dict) else None
                if isinstance(iid, str) and BANK_ID_RE.fullmatch(iid) and iid in ids:
                    row['id'] = 'public-bank-id'
            for child in value.values():
                mask(child)
        elif isinstance(value, list):
            for child in value:
                mask(child)

    mask(data)
    return len(SNO_RE.findall(json.dumps(data, ensure_ascii=False)))


class Index:
    """对照表的查询与去标识：学号 / 姓名 → 编号；文本里的姓名、学号换成编号。"""

    def __init__(self, m=None):
        m = m or load_map()
        self.students = m['students']
        self.by_pid = {s['pid']: s for s in self.students}
        self.by_sno = {s['sno']: s for s in self.students if s.get('sno')}
        self.by_name = {}
        for s in self.students:
            if s.get('name'):
                self.by_name.setdefault(s['name'], []).append(s)
        # 长名优先，避免“张三丰”被“张三”先替换
        self._names = sorted(self.by_name, key=len, reverse=True)

    def pid(self, sno=None, name=None, klass=None):
        if sno and sno in self.by_sno:
            return self.by_sno[sno]['pid']
        hits = self.by_name.get(name or '', [])
        if klass:
            hits = [s for s in hits if s.get('klass') == klass] or hits
        return hits[0]['pid'] if len(hits) == 1 else None

    def scrub(self, text):
        if not isinstance(text, str) or not text:
            return text
        for n in self._names:
            if len(n) >= 2 and n in text:
                ents = self.by_name[n]
                text = text.replace(n, ents[0]['pid'] if len(ents) == 1 else '某学生')
        return SNO_RE.sub(lambda mo: self.by_sno[mo.group(0)]['pid'] if mo.group(0) in self.by_sno else '＊', text)

    def leaks(self, text):
        """文本里残留的姓名或学号（隐私扫描用）；返回命中类别与次数，不返回命中的内容本身。"""
        names = sum(1 for n in self._names if len(n) >= 2 and n in text)
        snos = len(SNO_RE.findall(text))
        return {'names': names, 'digits8': snos}


def cmd_ids(args):
    m, added, changed = ensure_map(write=not args.dry_run)
    counts = {}
    for s in m['students']:
        if s.get('in_roster', True):
            counts[s['klass']] = counts.get(s['klass'], 0) + 1
    OUT.out('%s匿名编号：%d 人（新增 %d，更新 %d）%s' % ('（dry-run）' if args.dry_run else '', sum(counts.values()), added, changed,
                                                   '；' + '、'.join('%s %d 人' % kv for kv in sorted(counts.items()))))
    return {'students': sum(counts.values()), 'added': added, 'changed': changed, 'classes': counts,
            'map': os.path.relpath(map_path(), Q.private_root()), 'dry_run': bool(args.dry_run)}
