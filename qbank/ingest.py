"""L 档 qitem LaTeX、B 档段落决定与 question-bank-agent/v1 ZIP 入库。

原件只读；先在临时目录完成验证和编译，再发布 JSON、题图与索引。
tex_source 保留原始 UTF-8 文本（包括 CRLF），export-tex 可逐字节往返。
"""
import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import random
import stat
import tempfile
import zipfile

from qbank import bank as Q
from qbank import compile as C
from qbank import extract_quanpin as X
from qbank.docx_math import DocxReader, UNKNOWN_OMML, esc_text
from qbank.envelope import CliError, OUT
from qbank.workstation_import import DIFF, md_to_latex

VERSION = '1'
TYPES = ('选择题', '单选题', '多选题', '填空题', '解答题', '综合题')
SAFE_ID = re.compile(r'^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_.-]*$')
IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.pdf', '.webp'}


def fail(message, code=1):
    raise CliError(code, message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def strict_json(text):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result: fail('JSON 存在重复字段：%s' % key, 2)
            result[key] = value
        return result
    return json.loads(text, object_pairs_hook=object_pairs)


def read_json(path):
    try:
        return strict_json(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError) as e:
        fail('无法读取 JSON %s：%s' % (path, e), 2)


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=1) + '\n').encode('utf-8')


def safe_rel(value):
    if not isinstance(value, str) or not value or '\\' in value or '\x00' in value:
        fail('非法相对路径：%r' % value, 2)
    p = PurePosixPath(value)
    if p.is_absolute() or any(x in ('', '.', '..') for x in value.split('/')) or ':' in value:
        fail('非法相对路径：%s' % value, 2)
    return value


def safe_id(value):
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value) or value in ('.', '..'):
        fail('非法 ID/code：%r' % value, 2)
    return value


def source_file(path, allow_inbox=False, allow_teacher_entry=False):
    """入库原件必须在原件根下；考卷登记与 tex/zip 直传入库（allow_inbox）另外接受私有收件箱里的暂存件；
    教师录入（allow_teacher_entry，qb exam pool-add）另外接受仓库内 题库/教师录入/ 下的 qitem tex，
    rel 记仓库相对路径（非原件根相对）。"""
    p = Path(path).expanduser().resolve()
    if not Q.originals_root(): fail('未配置 originals_root', 3)
    root = Path(Q.originals_root()).resolve()
    if not root.is_dir():
        fail('原件根不存在：%s' % root, 3)
    if not p.is_file():
        fail('找不到原件：%s' % p, 2)
    if not p.is_relative_to(root):
        inbox = Path(Q.path('inbox')).resolve() if allow_inbox and Q.private_root() and os.path.isdir(Q.private_root()) else None
        entry = (Path(Q.ROOT) / '题库' / '教师录入').resolve() if allow_teacher_entry else None
        for base, prefix in ((inbox, '私有收件箱/'), (entry, '')):
            if base is not None and p.is_relative_to(base):
                with p.open('rb') as stream:
                    digest = hashlib.sha256(stream.read()).hexdigest()
                return p, prefix + p.relative_to(base).as_posix() if prefix \
                    else p.relative_to(Path(Q.ROOT).resolve()).as_posix(), digest
        fail('原件必须位于 originals_root 下%s%s；可用 QB_ORIGINALS_ROOT 指向只读原件目录'
             % ('或私有收件箱' if allow_inbox else '', '或 题库/教师录入/' if allow_teacher_entry else ''), 2)
    with p.open('rb') as stream:
        hasher = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            hasher.update(block)
        digest = hasher.hexdigest()
    return p, p.relative_to(root).as_posix(), digest


def output_path(path, private=False):
    p = Path(path).expanduser()
    p = (p if p.is_absolute() else Path(Q.ROOT) / p).resolve()
    allowed_roots = [Path(Q.ROOT).resolve()]
    if private and Q.private_root(): allowed_roots.append(Path(Q.private_root()).resolve())
    if not any(p.is_relative_to(root) for root in allowed_roots):
        fail('输出必须位于仓库根%s下（试跑用 scratch/）' % ('或 private_root' if private else ''), 2)
    original_root = Q.originals_root()
    if original_root and p.is_relative_to(Path(original_root).resolve()):
        fail('原件根只读，输出请放在原件根以外的 scratch/ 子目录', 2)
    if 'com~apple~CloudDocs' in p.parts:
        fail('禁止写入 iCloud 原件目录', 2)
    return p


def source_info(rel, digest, provider, locator, evidence, adapter, level='strong'):
    return dict(provider=provider, file=rel, sha256=digest, locator=locator,
                adapter=adapter, adapter_version=VERSION, evidence=evidence, level=level,
                ingested_at=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'))


def without_comments(text):
    # TeX comments consume the newline too; escaped \% stays literal.
    out, i = [], 0
    while i < len(text):
        if text[i] == '\\':
            out.append(text[i:i + 2]); i += 2
        elif text[i] == '%':
            while i < len(text) and text[i] not in '\r\n': i += 1
            if i < len(text) and text[i] == '\r': i += 1
            if i < len(text) and text[i] == '\n': i += 1
        else:
            out.append(text[i]); i += 1
    return ''.join(out)


def pair(tex):
    # qitem.sty is an input convention; bank renderers only need ordinary LaTeX.
    normalized = re.sub(r'\\blank(?![A-Za-z])', lambda _: r'\underline{\hspace{1.6cm}}', without_comments(tex).strip())
    return {'plain': tex, 'latex': normalized}


def skeleton(iid, number, stem, kind='解答题', topic=None, difficulty=None):
    return dict(id=safe_id(iid), kind='题', number=number, type=kind, score=None,
                stem=pair(stem), options=[], subparts=[], figures=[], answer=None, solution=None,
                pairing='source-absent', tags=dict(knowledge=[], topic=topic, origin=None,
                    method=[], pitfalls=[], difficulty=difficulty or Q.config().get('ingest', {}).get('default_difficulty', '中档'), difficulty_by='source'),
                checks=dict(latex_compiles=None, warnings=[]))


def document(slug, prefix, title, rel, items, section=None):
    return dict(schema='qbank/v0.1', id=slug, prefix=prefix, part={'zb': '自编', 'kj': '校本考卷', 'bd': '外部资料', 'zi': '识别'}[prefix],
                source=dict(book=title, file=rel, answer_file=None), chapter=int(section.split('.')[0]) if section and re.fullmatch(r'\d+(?:\.\d+)*', section) else None,
                section=section, lesson=None, title=title, kind='external', summaries={}, items=items)


def validate_item(item, require_answer=False):
    if item['type'] not in TYPES:
        fail('%s：不支持的题型 %s' % (item['id'], item['type']))
    if not item['stem']['latex'].strip() and not item['subparts']:
        fail('%s：题干为空' % item['id'])
    if item['type'] in ('选择题', '单选题', '多选题') and [o['label'] for o in item['options']] != list('ABCD'):
        fail('%s：选择题必须恰有 A/B/C/D 四个选项' % item['id'])
    if any(not o['latex'].strip() for o in item['options']):
        fail('%s：选项内容为空' % item['id'])
    if require_answer and not (item['answer'] and item['answer']['latex'].strip()):
        fail('%s：答案段不得为空' % item['id'])
    if item['tags']['difficulty'] not in ('基础', '中档', '较难'):
        fail('%s：难度必须是基础/中档/较难' % item['id'])
    fragments = [item['stem']['latex']] + [o['latex'] for o in item['options']] + [p['latex'] for p in item['subparts']]
    fragments += [item[key]['latex'] for key in ('answer', 'solution') if item[key]]
    if any(re.search(r'\\(?:answer|solution|subq|options|qfig)\b', masked_comments(value)) for value in fragments):
        fail('%s：qitem 结构命令只能放在题目正文顶层，不得嵌入字段或小问内' % item['id'], 2)
    topic = item['tags'].get('topic')
    if topic and topic not in {t['topic'] for t in Q.load_vocab()['topics']}:
        fail('%s：探究点不在标签词表中：%s' % (item['id'], topic))
    text = item['stem']['latex'] + ''.join(s['latex'] for s in item['subparts'])
    if '如图' in text and not (item['figures'] or any(s['figures'] for s in item['subparts']) or r'\includegraphics' in text):
        fail('%s：题干含“如图”但没有题图' % item['id'])
    if item['checks']['warnings']:
        fail('%s：%s' % (item['id'], '；'.join(item['checks']['warnings'])))


# qitem 的字段命令只在正文顶层切分，嵌套公式花括号、转义和注释不改写。
def masked_comments(text):
    chars = list(text)
    i = 0
    while i < len(text):
        if text[i] == '\\':
            i += 2
        elif text[i] == '%':
            while i < len(text) and text[i] not in '\r\n':
                chars[i] = ' '; i += 1
        else:
            i += 1
    return ''.join(chars)


def group(text, start, opening='{', closing='}'):
    while start < len(text) and text[start].isspace():
        start += 1
    if start >= len(text) or text[start] != opening:
        fail('LaTeX 字段缺少 %s' % opening, 2)
    mask = masked_comments(text)
    depth, brace, i = 1, 0, start + 1
    while i < len(text):
        if mask[i] == '\\':
            i += 2; continue
        ch = mask[i]
        if opening == '[':
            if ch == '{': brace += 1
            elif ch == '}': brace -= 1
        if not brace:
            if ch == opening: depth += 1
            elif ch == closing:
                depth -= 1
                if not depth: return text[start + 1:i], i + 1
        i += 1
    fail('LaTeX 字段括号未闭合', 2)


def metadata(text):
    fields, start, depth = {}, 0, 0
    for i, ch in enumerate(text + ','):
        if ch == '{' and (i == 0 or text[i - 1] != '\\'): depth += 1
        elif ch == '}' and (i == 0 or text[i - 1] != '\\'): depth -= 1
        elif ch == ',' and not depth:
            part = text[start:i].strip(); start = i + 1
            if not part: continue
            if '=' not in part: fail('qitem 元数据应为 key=value：%s' % part, 2)
            key, value = (s.strip() for s in part.split('=', 1))
            if key in fields: fail('qitem 重复元数据：%s' % key, 2)
            if value.startswith('{'):
                value, end = group(value, 0)
                if end != len(part.split('=', 1)[1].strip()): fail('qitem 元数据括号后有额外内容', 2)
            fields[key] = value
    if depth: fail('qitem 元数据括号未闭合', 2)
    allowed = {'id', 'type', 'section', 'topic', 'difficulty', 'source', 'exam', 'number', 'part', 'full', 'final', 'lesson_id'}
    if set(fields) - allowed: fail('未知 qitem 元数据：%s' % sorted(set(fields) - allowed), 2)
    return fields


def body_fields(body):
    mask, i, depth, last = masked_comments(body), 0, 0, 0
    stem, commands, after_subq = [], [], False
    arity = {'options': 4, 'answer': 1, 'solution': 1, 'subq': 2, 'qfig': 1}
    while i < len(body):
        if mask[i] == '\\':
            m = re.match(r'\\([A-Za-z]+)', mask[i:])
            if m and m[1] in arity and depth == 0:
                between = body[last:i]
                if after_subq and masked_comments(between).strip():
                    fail('subq 后的正文必须放入对应 subq 中，避免改变小问条件归属', 2)
                stem.append(between); pos = i + len(m[0]); values = []
                for _ in range(arity[m[1]]):
                    value, pos = group(body, pos); values.append(value)
                commands.append((m[1], values)); after_subq |= m[1] == 'subq'; i = last = pos; continue
            i += len(m[0]) if m else 2; continue
        if mask[i] == '{': depth += 1
        elif mask[i] == '}':
            depth -= 1
            if depth < 0: fail('qitem 正文括号不匹配', 2)
        i += 1
    if depth: fail('qitem 正文括号未闭合', 2)
    if after_subq and masked_comments(body[last:]).strip():
        fail('subq 后的正文必须放入对应 subq 中，避免改变小问条件归属', 2)
    stem.append(body[last:])
    return ''.join(stem).strip(), commands


def parse_tex(text, name='source'):
    mask, items, pos = masked_comments(text), [], 0
    begin = re.compile(r'\\begin\s*\{qitem\}')
    end = re.compile(r'\\end\s*\{qitem\}')
    while (m := begin.search(mask, pos)):
        j = m.end()
        while j < len(text) and text[j].isspace(): j += 1
        attrs = {}
        if j < len(text) and text[j] == '[':
            raw, j = group(text, j, '[', ']'); attrs = metadata(raw)
        finish = end.search(mask, j)
        if not finish: fail('qitem 缺少 end', 2)
        nested = begin.search(mask, j)
        if nested and nested.start() < finish.start(): fail('qitem 不能嵌套', 2)
        stem, commands = body_fields(text[j:finish.start()])
        number = len(items) + 1
        iid = attrs.get('id') or 'zb-%s-%03d' % (safe_id(name), number)
        item = skeleton(iid, number, stem, attrs.get('type', '解答题'), attrs.get('topic'), attrs.get('difficulty'))
        seen = set()
        for command, values in commands:
            if command in ('options', 'answer', 'solution') and command in seen:
                fail('%s：%s 重复' % (iid, command), 2)
            seen.add(command)
            if command == 'options':
                item['options'] = [dict(label=lab, **pair(re.sub(r'^\s*' + lab + r'[.．]\s*', '', value))) for lab, value in zip('ABCD', values)]
            elif command in ('answer', 'solution'):
                item[command] = pair(values[0]) if values[0].strip() else None
            elif command == 'qfig': item['figures'].append(safe_rel(values[0].strip()))
            elif command == 'subq':
                item['subparts'].append(dict(label=values[0], **pair(values[1]), options=[], figures=[], answer=None, type='解答题'))
        item['pairing'] = 'inline' if item['answer'] or item['solution'] else 'source-absent'
        if attrs.get('section'):
            item['section'] = attrs['section']
            item['chapter'] = int(attrs['section'].split('.')[0]) if re.fullmatch(r'\d+(?:\.\d+)*', attrs['section']) else None
        item['qitem'] = attrs
        item['qitem_raw'] = text[m.start():finish.end()]
        if 'source' in attrs: item['tags']['origin'] = attrs['source']
        validate_item(item)
        items.append(item); pos = finish.end()
    if not items: fail('没有找到 qitem 环境', 2)
    if len({i['id'] for i in items}) != len(items): fail('同一文件中有重复题目 ID')
    return items


def tex_assets(items, source):
    assets, mapping = {}, {}
    for item in items:
        for rel in item['figures']:
            p = (source.parent / rel).resolve()
            if not p.is_relative_to(source.parent) or not p.is_file(): fail('缺失或越界题图：%s' % rel, 2)
            if p.suffix.lower() not in IMAGE_EXTS: fail('不支持的题图格式：%s' % rel, 2)
            content = p.read_bytes()
            target = 'media/tex-%s%s' % (sha(content), p.suffix.lower())
            assets[target] = content; mapping[rel] = target
        item['figures'] = [mapping[rel] for rel in item['figures']]
    return assets, mapping


def build_tex(path, allow_inbox=False):
    source, rel, digest = source_file(path, allow_inbox)
    try: text = source.read_bytes().decode('utf-8')
    except UnicodeError: fail('LaTeX 原件必须为 UTF-8', 2)
    name = re.sub(r'[^A-Za-z0-9\u4e00-\u9fff_.-]', '-', source.stem)
    items = parse_tex(text, name)
    for item in items:
        item['source'] = source_info(rel, digest, '校本考卷' if item['id'].startswith('kj-') else '自编',
            item['qitem'].get('source') or 'qitem %d' % item['number'], {'qitem': item['number']}, 'qitem')
    prefix = 'kj' if all(i['id'].startswith('kj-') for i in items) else 'zb'
    sections = {i['qitem'].get('section') for i in items}
    data = document(prefix + '-' + name, prefix, source.stem, rel, items, next(iter(sections)) if len(sections) == 1 else None)
    data['tex_source'] = text
    assets, mapping = tex_assets(items, source)
    data['tex_asset_map'] = mapping
    return data, assets


# B 档重新读取原件，决定文件只能选择段落编号，不能替换台账正文。
def read_docx(path, code, stage):
    source, rel, digest = source_file(path)
    try:
        reader = DocxReader(source)
        UNKNOWN_OMML.clear()
        paras = X.read_paras(reader)
        images = X.export_media(reader, str(stage), 'bd-' + digest[:16])
        unknown = sorted(UNKNOWN_OMML)
        reader.z.close()
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
        fail('无法解析 Word：%s' % e, 2)
    ledger = dict(schema='qbank-ledger/v1', code=safe_id(code), source_file=rel, source_sha256=digest,
        unknown_omml=unknown, paragraphs=[dict(number=n, **p.render(images), preview=p.plain()[:40],
            has_image=bool(p.images()), has_formula=any(a['kind'] in ('math', 'ole') for a in p.atoms), has_ole=p.has_ole()) for n, p in enumerate(paras, 1)])
    return ledger, paras, images


def draft_base(args):
    default = Q.config().get('ingest', {}).get('draft_dir', 'scratch/入库草稿')
    return output_path(getattr(args, 'draft_dir', None) or default)


def cmd_draft(args):
    base = draft_base(args); code = safe_id(args.code)
    with tempfile.TemporaryDirectory(prefix='qb-ledger-') as temp:
        stage = Path(temp)
        ledger, _, _ = read_docx(args.file, code, stage)
        writes = {base / (code + '.ledger.json'): json_bytes(ledger)}
        for p in (stage / 'media').glob('*'): writes[base / 'media' / p.name] = p.read_bytes()
        if not args.dry_run: publish(writes)
    result = dict(ledger=str(base / (code + '.ledger.json')), paragraphs=len(ledger['paragraphs']),
                  source_sha256=ledger['source_sha256'], dry_run=args.dry_run)
    OUT.out('段落台账 %d 段 → %s' % (result['paragraphs'], result['ledger']))
    return result


def build_decision(ledger_path, decision_path, stage):
    ledger = read_json(ledger_path); decision = read_json(decision_path)
    if not isinstance(ledger, dict) or ledger.get('schema') != 'qbank-ledger/v1' or not {'code', 'source_file', 'source_sha256', 'paragraphs', 'unknown_omml'} <= set(ledger): fail('不是有效的段落台账', 2)
    original = Path(Q.originals_root()) / safe_rel(ledger['source_file'])
    fresh, paras, images = read_docx(original, ledger['code'], stage)
    if fresh != ledger: fail('原件或段落台账已改变，请重新 draft 并核对决定文件')
    if fresh['unknown_omml']: fail('含未识别 Word 公式，不能提交：%s' % fresh['unknown_omml'])
    if not isinstance(decision, dict) or set(decision) - {'items', 'excluded', 'source_sha256'}: fail('决定文件只允许 items/excluded/source_sha256', 2)
    if decision.get('source_sha256', ledger['source_sha256']) != ledger['source_sha256']: fail('决定文件引用的源哈希已过期')
    if not isinstance(decision.get('items'), list) or not decision['items']: fail('决定文件没有题目', 2)
    owned, items, keys = set(), [], set()
    def claim(numbers):
        if not isinstance(numbers, list): fail('段落归属必须是编号数组', 2)
        for n in numbers:
            if type(n) is not int or not 1 <= n <= len(paras): fail('段落编号越界：%r' % n)
            if n in owned: fail('段落 %s 重复归属' % n)
            owned.add(n)
        return [paras[n - 1] for n in numbers]
    for n, row in enumerate(decision['items'], 1):
        if not isinstance(row, dict) or set(row) - {'key', 'paras', 'type', 'difficulty_hint', 'topic', 'section', 'reason'}:
            fail('归属决定含未知字段；不得重打正文', 2)
        key = row.get('key')
        if not isinstance(key, str) or not key.strip() or key in keys: fail('每题 key 必须非空且唯一')
        keys.add(key)
        roles = row.get('paras')
        if not isinstance(roles, dict) or set(roles) - {'stem', 'options', 'answer', 'solution', 'figures'}: fail('非法段落角色', 2)
        picked = {role: claim(roles.get(role, [])) for role in ('stem', 'options', 'answer', 'solution', 'figures')}
        if not picked['stem']: fail('%s：必须指定题干段落' % key)
        if any(p.has_ole() for ps in picked.values() for p in ps): fail('%s：含 OLE 公式，不能提交' % key)
        for ps in picked.values():
            for para in ps:
                for image in para.images():
                    rel = images.get(image.get('rid'))
                    if not rel or not (stage / safe_rel(rel)).is_file():
                        fail('%s：引用的题图缺失（%s）' % (key, image.get('rid')))
        raw = dict(kind='题', num=n, paras=picked['stem'] + picked['options'] + picked['figures'], section={'type': row.get('type', '解答题'), 'score': None})
        ans = dict(answer=X.join_paras(picked['answer']) if picked['answer'] else None, sub_answers={},
                   solution=X.join_paras(picked['solution']) if picked['solution'] else None)
        item = X.finish_item('bd-' + ledger['source_sha256'][:16], 'p%04d' % min(roles['stem']), raw, ans, 'inline', {}, 'bd', '外部资料', images, [], topic=row.get('topic'))
        item['tags']['difficulty'] = row.get('difficulty_hint') or Q.config().get('ingest', {}).get('default_difficulty', '中档')
        item['source'] = source_info(ledger['source_file'], ledger['source_sha256'], '外部资料', key,
            {'paras': roles, 'reason': row.get('reason', '按原件段落归属决定')}, 'paragraph-decision')
        if row.get('section'):
            item['section'] = row['section']
            item['chapter'] = int(row['section'].split('.')[0]) if re.fullmatch(r'\d+(?:\.\d+)*', row['section']) else None
        item['label'] = key
        validate_item(item, require_answer=True)
        items.append(item)
    if not isinstance(decision.get('excluded', []), list): fail('excluded 必须是数组', 2)
    for row in decision.get('excluded', []):
        if not isinstance(row, dict) or set(row) != {'para', 'reason'} or not isinstance(row['reason'], str) or not row['reason'].strip():
            fail('每个排除段落必须有 para 与具体 reason')
        claim([row['para']])
    missing = sorted(set(range(1, len(paras) + 1)) - owned)
    if missing: fail('段落覆盖率不足 100%%，未归属：%s' % missing)
    sections = {row.get('section') for row in decision['items']}
    data = document('bd-' + ledger['source_sha256'][:16], 'bd', ledger['code'], ledger['source_file'], items,
                    next(iter(sections)) if len(sections) == 1 else None)
    return data, {'media/' + p.name: p.read_bytes() for p in (stage / 'media').glob('*')}


# ZIP 契约没有原始 PDF 页码字段，来源只能记作 document，不能提升为 strong。
def zip_json(z, name):
    try: return strict_json(z.read(name).decode('utf-8'))
    except (KeyError, UnicodeError, ValueError) as e: fail('%s 无法解析：%s' % (name, e), 2)


def taxonomy_allowed():
    tree = read_json(Q.path('taxonomy'))
    paths = {m['name'] + '/' + t['name'] + '/' + k['name'] for m in tree['modules'] for t in m['topics'] for k in t['knowledge_points']}
    return dict(knowledge_paths=paths, **{key: {v['name'] if isinstance(v, dict) else v for v in tree[key]} for key in ('specialties', 'methods', 'abilities')})


def md_latex(text, assets):
    parts, warnings = [], []
    cursor = 0
    for m in re.finditer(r'!\[[^\]]*\]\(([^)]+)\)', text):
        tex, warn = md_to_latex(text[cursor:m.start()]); parts.append(tex); warnings.extend(warn)
        if m[1] not in assets: fail('图片引用不在 assets 中：%s' % m[1])
        parts.append(r'\includegraphics[height=2.6cm]{%s}' % assets[m[1]])
        cursor = m.end()
    tex, warn = md_to_latex(text[cursor:]); parts.append(tex); warnings.extend(warn)
    if warnings: fail('Markdown 转换不完整：%s' % warnings)
    return ''.join(parts)


def build_zip(path, allow_inbox=False):
    source, rel, digest = source_file(path, allow_inbox)
    cfg = Q.config().get('ingest', {})
    max_bytes, max_members = cfg.get('max_zip_bytes', 64 * 1024 * 1024), cfg.get('max_zip_members', 2000)
    try:
        with zipfile.ZipFile(source) as z:
            members = z.infolist()
            if 'manifest.json' not in {i.filename for i in members}:
                fail('这不是 question-bank-agent/v1 题包（压缩包里没有 manifest.json）；学科网等 Word 资料的压缩包请用 qb ingest batch（MCP 工具 ingest_batch）', 2)
            if len(members) > max_members or source.stat().st_size > max_bytes or sum(i.file_size for i in members) > max_bytes: fail('ZIP 超过配置的大小或文件数上限', 2)
            names = set()
            for info in members:
                name = info.filename.rstrip('/') if info.is_dir() else info.filename
                safe_rel(name)
                if name in names: fail('ZIP 含重复路径：%s' % name, 2)
                names.add(name)
                if stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1: fail('ZIP 不允许符号链接或加密文件', 2)
                if name not in ('manifest.json', 'questions.json', 'assets') and not re.fullmatch(r'assets/[^/]+', name): fail('ZIP 含协议外文件：%s' % name, 2)
                if info.is_dir() and name != 'assets': fail('ZIP 只允许 assets/ 目录', 2)
            manifest, raw = zip_json(z, 'manifest.json'), zip_json(z, 'questions.json')
            if not isinstance(manifest, dict) or set(manifest) - {'protocol_version', 'title', 'defaults'} or manifest.get('protocol_version') != 'question-bank-agent/v1': fail('ZIP 协议不是 question-bank-agent/v1', 2)
            if not isinstance(manifest.get('title'), str) or not manifest['title'].strip(): fail('manifest.title 必须非空', 2)
            defaults = manifest.get('defaults', {})
            if not isinstance(defaults, dict) or set(defaults) - {'grade', 'textbook_version'} or any(v is not None and not isinstance(v, str) for v in defaults.values()): fail('非法 defaults', 2)
            if not isinstance(raw, dict) or set(raw) != {'questions'} or not isinstance(raw['questions'], list) or not raw['questions']: fail('questions.json 必须包含非空 questions 数组', 2)
            allowed = taxonomy_allowed()
            items, assets, used = [], {}, set()
            fields = {'stem_md', 'options', 'answer_md', 'solution_md', 'grade', 'textbook_version', 'question_type', 'difficulty', 'knowledge_paths', 'specialties', 'methods', 'abilities', 'assets'}
            for n, row in enumerate(raw['questions'], 1):
                if not isinstance(row, dict) or set(row) != fields: fail('第 %d 题字段不符合 ZIP 契约' % n, 2)
                for field in ('stem_md', 'answer_md', 'solution_md'):
                    if not isinstance(row[field], str): fail('%s 必须是字符串' % field, 2)
                if re.search(r'【(?:答案|分析|解析|详解)】|(?m:^\s*(?:参考答案|答案|解析|详解)\s*[:：])', row['stem_md']):
                    fail('第 %d 题题干混入答案或解析标记' % n)
                if re.search(r'(?m)^\s*[A-D][.．]\s', row['stem_md']):
                    fail('第 %d 题题干混入选项列表' % n)
                if not row['stem_md'].strip() or not re.sub(r'!\[[^\]]*\]\([^)]*\)|[\s\d.．、]+', '', row['stem_md']): fail('第 %d 题题干为空或只有图片/题号' % n)
                for field in ('grade', 'textbook_version'):
                    if row[field] is not None and not isinstance(row[field], str): fail('%s 类型错误' % field, 2)
                if type(row['difficulty']) is not int or row['difficulty'] not in range(1, 6): fail('difficulty 必须为 1～5 整数', 2)
                if row['question_type'] not in ('选择题', '填空题', '解答题'): fail('非法 question_type', 2)
                for field, values in allowed.items():
                    if not isinstance(row[field], list) or any(not isinstance(x, str) or x not in values for x in row[field]): fail('第 %d 题 %s 含白名单外标签' % (n, field))
                if len({x.split('/')[0] for x in row['knowledge_paths']}) > 1: fail('同题 knowledge_paths 不得跨主要模块')
                if not isinstance(row['assets'], list) or any(not isinstance(a, str) for a in row['assets']) or len(set(row['assets'])) != len(row['assets']): fail('assets 必须是不重复的文件名数组', 2)
                asset_map = {}
                for name in row['assets']:
                    safe_rel(name)
                    if '/' in name or Path(name).suffix.lower() not in IMAGE_EXTS: fail('非法 assets 文件名：%s' % name, 2)
                    path_in_zip = 'assets/' + name
                    if path_in_zip not in names: fail('题图缺失：%s' % name)
                    content = z.read(path_in_zip)
                    extension = Path(name).suffix.lower()
                    if extension == '.webp':
                        try:
                            from PIL import Image
                            import io
                            converted = io.BytesIO()
                            with Image.open(io.BytesIO(content)) as img:
                                img.save(converted, format='PNG')
                            content, extension = converted.getvalue(), '.png'
                        except ImportError:
                            fail('WebP 题图需要已安装的 Pillow 才能转换供 XeLaTeX 使用', 3)
                        except (OSError, ValueError):
                            fail('WebP 题图无法解码：%s' % name, 2)
                    target = 'media/zi-%s%s' % (sha(content), extension)
                    assets[target] = content; asset_map[path_in_zip] = target; used.add(path_in_zip)
                if not isinstance(row['options'], list): fail('options 必须是数组', 2)
                for option in row['options']:
                    if not isinstance(option, dict) or set(option) != {'key', 'content_md'} or not all(isinstance(v, str) for v in option.values()): fail('非法选项结构', 2)
                    if re.match(r'^\s*[A-D][.．]\s*', option['content_md']): fail('选项正文不得重复 A/B/C/D 标记')
                all_text = '\n'.join([row['stem_md'], row['answer_md'], row['solution_md']] + [o['content_md'] for o in row['options']])
                references = set(re.findall(r'!\[[^\]]*\]\(([^)]+)\)', all_text))
                if references != set(asset_map): fail('第 %d 题图片引用与 assets 不一致' % n)
                kind = row['question_type']
                if kind == '选择题':
                    answer = row['answer_md'].strip().strip('$').strip()
                    answer = re.sub(r'^\\(?:mathrm|text|boxed)\{([^{}]+)\}$', r'\1', answer)
                    answer = re.sub(r'[\s,，、;；]+', '', answer)
                    if answer and (not re.fullmatch(r'[A-D]{1,4}', answer) or len(set(answer)) != len(answer)):
                        fail('第 %d 题选择题答案无法唯一解析为选项字母' % n)
                    kind = ('多选题' if len(answer) > 1 else '单选题') if answer else ('多选题' if '多选' in row['stem_md'] else '选择题')
                elif row['options']: fail('非选择题不能有 options')
                item = skeleton('zi-%s-q%04d' % (digest[:16], n), n, md_latex(row['stem_md'], asset_map), kind, difficulty=DIFF[row['difficulty']])
                item['options'] = [dict(label=o['key'], **pair(md_latex(o['content_md'], asset_map))) for o in row['options']]
                for field in ('answer', 'solution'):
                    item[field] = pair(md_latex(row[field + '_md'], asset_map)) if row[field + '_md'].strip() else None
                item['pairing'] = 'inline' if item['answer'] or item['solution'] else 'source-absent'
                item['tags']['knowledge'] = [p.split('/')[-1] for p in row['knowledge_paths']]
                item['classification'] = dict(knowledge=item['tags']['knowledge'], knowledge_paths=row['knowledge_paths'], specialties=row['specialties'], methods=row['methods'], abilities=row['abilities'], by='agent', confidence='中', difficulty=item['tags']['difficulty'])
                item['source'] = source_info(rel, digest, '识别', 'ZIP 第%d题' % n, {'question_index': n, 'protocol': manifest['protocol_version']}, 'question-bank-agent/v1', 'document')
                item['source'].update(grade=row['grade'] or defaults.get('grade'), textbook_version=row['textbook_version'] or defaults.get('textbook_version'))
                item['zip_record'] = row
                validate_item(item)
                items.append(item)
            actual_assets = {n for n in names if n.startswith('assets/')}
            if actual_assets != used: fail('ZIP 有未引用的多余图片：%s' % sorted(actual_assets - used))
            if 'assets' in names and not used: fail('无题图时不得创建空 assets/ 目录')
            return document('zi-' + digest[:16], 'zi', manifest['title'], rel, items), assets
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError) as e:
        fail('无法读取 ZIP：%s' % e, 2)


def compile_data(data, stage, assets):
    for rel, content in assets.items():
        p = stage / safe_rel(rel); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(content)
    for original, stored in data.get('tex_asset_map', {}).items():
        p = stage / safe_rel(original); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(assets[stored])
    (stage / 'qitem.sty').write_bytes((Path(Q.ROOT) / '模板/qitem.sty').read_bytes())
    body = '\n'.join(Q.render_item(item, mode='teacher', number=item['number'],
        label=esc_text(item['source']['locator'])) for item in data['items'])
    texts = ([data['tex_source']] if 'tex_source' in data else []) + [body]
    # Also compile normalized bank fields: a private macro in the source must not
    # silently become a broken question when later selected into a student paper.
    for n, text in enumerate(texts):
        if r'\documentclass' not in masked_comments(text):
            packages = 'amsmath,amssymb,graphicx' + (',qitem' if n == 0 and 'tex_source' in data else '')
            text = '\n'.join([r'\documentclass[UTF8]{ctexart}', r'\xeCJKsetup{CJKmath=true}', r'\usepackage{%s}' % packages, r'\begin{document}', text, r'\end{document}'])
        basename = 'check-%d' % n
        (stage / (basename + '.tex')).write_text(text, encoding='utf-8')
        pages, errors = C.compile_tex(str(stage / (basename + '.tex')),
                                      env={**os.environ, 'openin_any': 'p', 'openout_any': 'p'})
        if pages is None:
            fail('LaTeX 编译失败：%s' % '；'.join(errors),
                 3 if any(e.startswith('XeLaTeX 编译超时') for e in errors) else 1)
    for item in data['items']: item['checks']['latex_compiles'] = True
    data['compile'] = dict(pdf=True, file_level_errors=[], items_failed=0)
    return (stage / (basename + '.pdf')).read_bytes()


def publish(writes, private=False):
    """同目录临时文件 + replace；异常回滚已替换文件。索引最后发布。"""
    previous, installed = {}, []
    try:
        for destination, content in writes.items():
            destination = output_path(destination, private=private)
            previous[destination] = destination.read_bytes() if destination.exists() else None
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as f:
                temp = Path(f.name); f.write(content); f.flush(); os.fsync(f.fileno())
            try: os.replace(temp, destination)
            finally: temp.unlink(missing_ok=True)
            installed.append(destination)
    except BaseException:
        for destination in reversed(installed):
            if previous[destination] is None: destination.unlink(missing_ok=True)
            else: destination.write_bytes(previous[destination])
        raise


def commit_data(data, assets, args):
    out = output_path(getattr(args, 'out', None) or str(Path(Q.bank_dir()) / '外部' / (data['id'] + '.json')))
    if out.suffix != '.json': fail('入库输出扩展名必须是 .json', 2)
    ids = {i['id'] for i in data['items']}
    if len(ids) != len(data['items']): fail('重复题目 ID')
    bankdir = Path(Q.bank_dir()).resolve()
    indexed = out.parent.parent == bankdir and out.suffix == '.json'
    existing = sorted(p for p in bankdir.glob('*/*.json') if p.resolve() != out)
    existing_items = []
    for path in existing:
        old = read_json(path)
        existing_items.extend(old.get('items', []))
        collisions = ids.intersection(i['id'] for i in old.get('items', []))
        if collisions: fail('题目 ID 已属于另一文件：%s' % sorted(collisions))
    if out.exists():
        old = read_json(out)
        if old.get('id') != data['id'] or old.get('source', {}).get('file') != data['source']['file']:
            fail('目标文件属于另一批来源，拒绝覆盖：%s' % out)
        old_items = {i['id']: i for i in old.get('items', [])}
        for item in data['items']:
            previous = old_items.get(item['id'], {}).get('source', {})
            if previous.get('sha256') == item['source']['sha256'] and previous.get('ingested_at'):
                item['source']['ingested_at'] = previous['ingested_at']
    from qbank.dedupe import mark_duplicates
    with tempfile.TemporaryDirectory(prefix='qb-ingest-') as tmp:
        stage = Path(tmp)
        pdf = compile_data(data, stage, assets) if args.compile else None
        duplicate_count = mark_duplicates(data['items'], existing_items)
        sample_items = data['items']
        sample_size = Q.config().get('ingest', {}).get('sample_size', 20)
        if pdf and len(sample_items) > sample_size:
            sample_items = random.Random(data['items'][0]['source']['sha256']).sample(sample_items, sample_size)
            sample_data = {k: v for k, v in data.items() if k != 'tex_source'}
            sample_data['items'] = sample_items
            sample_stage = stage / 'sample'; sample_stage.mkdir()
            pdf = compile_data(sample_data, sample_stage, assets)
        writes = {}
        for rel, blob in assets.items():
            dest = out.parent / safe_rel(rel)
            if dest.exists() and dest.read_bytes() != blob: fail('题图同名但内容不同：%s' % dest)
            writes[dest] = blob
        writes[out] = json_bytes(data)
        if pdf:
            sample = out.parent / 'tex' / ('抽检_' + data['id'] + '.pdf')
            writes[sample] = pdf
        if indexed:
            staged = stage / out.name; staged.write_bytes(json_bytes(data))
            original_out = X.OUT
            try:
                X.OUT = str(stage)
                index = X.write_index([str(p) for p in existing] + [str(staged)])
                for row in index:
                    if row['id'] in ids: row['file'] = os.path.relpath(out, Q.ROOT)
                X.write_todo(index)
                writes[bankdir / '待修清单.md'] = (stage / '待修清单.md').read_bytes()
                writes[bankdir / 'index.json'] = json_bytes(dict(schema='qbank-index/v0.1', count=len(index), items=index))
            finally: X.OUT = original_out
        if not args.dry_run:
            publish(writes)
            Q._index = Q._by_id = None; Q._files.clear()
    result = dict(items=len(data['items']), ids=sorted(ids), out=str(out), indexed=indexed, dry_run=args.dry_run,
                  compile_failed=0 if args.compile else None, duplicates=duplicate_count, source_sha256=data['items'][0]['source']['sha256'],
                  sample_pdf=str(sample) if pdf else None, sample_ids=[i['id'] for i in sample_items] if pdf else [])
    OUT.out('%s %d 题 → %s' % ('预演' if args.dry_run else '已入库', len(ids), out))
    return result


def cmd_tex(args):
    return commit_data(*build_tex(args.file, allow_inbox=True), args)   # MCP 直传件暂存在私有收件箱（与 exam from-tex 同例）


def cmd_zip(args):
    return commit_data(*build_zip(args.file, allow_inbox=True), args)   # MCP 直传包落在 收件箱/批量入库/（与 exam from-zip 同例）


def cmd_commit(args):
    base = draft_base(args); code = safe_id(args.code)
    with tempfile.TemporaryDirectory(prefix='qb-decision-') as temp:
        data, assets = build_decision(base / (code + '.ledger.json'), getattr(args, 'decision', None) or base / (code + '.decision.json'), Path(temp))
        return commit_data(data, assets, args)


def cmd_export_tex(args):
    data = read_json(args.file)
    if not isinstance(data.get('tex_source'), str): fail('该 JSON 没有可无损还原的 tex_source', 2)
    out = output_path(args.out)
    raw = data['tex_source'].encode('utf-8')
    writes = {out: raw}
    for original, stored in data.get('tex_asset_map', {}).items():
        asset = Path(args.file).resolve().parent / safe_rel(stored)
        if not asset.is_file(): fail('导出时缺少题图：%s' % stored)
        writes[out.parent / safe_rel(original)] = asset.read_bytes()
    if not args.dry_run: publish(writes)
    return dict(out=str(out), sha256=sha(raw), dry_run=args.dry_run)


def cmd_exam_tex(args):
    data, assets = build_tex(args.file, allow_inbox=True)
    exams = {i['qitem'].get('exam') for i in data['items'] if i['qitem'].get('exam')}
    if exams and exams != {args.exam}: fail('qitem.exam 与 --exam 不一致')
    items, ids = [], set()
    for item in data['items']:
        meta = item['qitem']; number = meta.get('number', str(item['number']))
        if not re.fullmatch(r'\d+', number): fail('考卷题号 number 必须是整数')
        part = meta.get('part', '')
        if part and not re.fullmatch(r'\(\d+\)', part): fail('part 必须形如 (2)')
        iid = 'q%02d' % int(number) + ('-' + part.strip('()') if part else '')
        if iid in ids: fail('考卷重复题号：%s' % iid)
        ids.add(iid)
        try: full = float(meta['full'])
        except (KeyError, ValueError): fail('%s：必须明确 full 分值' % iid)
        if not 0 < full <= 150: fail('%s：full 分值无效' % iid)
        section = meta.get('section')
        topic = meta.get('topic') or None     # topic 缺失不再硬拒：留空待补标（同 from-docx），可经 qb exam edit --unmatched 标未匹配
        items.append(dict(id=iid, label='第%s题%s' % (number, ('第%s问' % part) if part else ''), type=item['type'], full=full,
            final=meta.get('final', 'false').lower() in ('true', '1'), topic=topic,
            lesson_id=(meta.get('lesson_id') or ('dx-' + section if section else None)) if topic else None, pitfalls=[],
            stem_latex='' if part else Q.render_item(item, mode='bare').strip(),
            part_latex=Q.render_item(item, mode='bare').strip() if part else '', parent='q%02d' % int(number) if part else None,
            part_group=part if part else None,
            answer_latex=item['answer']['latex'] if item['answer'] else '', solution_latex=item['solution']['latex'] if item['solution'] else '', full_note=''))
    from qbank import exam_pool
    items = exam_pool.normalize_exam_items(items)
    exam = dict(schema='exam/v0.1', exam=args.exam, source=data['source'], items=items,
                todo=['逐题核对 topic，或经 qb exam edit --unmatched 标未匹配'])
    out = output_path(args.out, private=True) if args.out else Path(Q.path('exams')) / safe_id(args.exam) / '考卷.json'
    out = output_path(out, private=True)
    if out.exists() and read_json(out) != exam and not getattr(args, 'force', False):
        fail('考卷已存在且内容不同；如需覆盖请加 --force', 2)
    if 'com~apple~CloudDocs' in out.resolve().parts: fail('iCloud 只读；试跑请设置 QB_PRIVATE_ROOT 指向 scratch 副本', 2)
    if getattr(args, 'archive_original', False):
        from qbank import exam_pool
        exam_pool.archive_original(args.exam, [args.file], dry_run=True)     # 同名冲突在写考卷前报出
    with tempfile.TemporaryDirectory(prefix='qb-exam-tex-') as temp:
        if args.compile: compile_data(data, Path(temp), assets)
        if not args.dry_run:
            writes = {out: json_bytes(exam)}
            for rel, blob in assets.items(): writes[out.parent / rel] = blob
            publish(writes, private=True)
    archived = []
    if not args.dry_run and getattr(args, 'archive_original', False):
        from qbank import exam_pool
        archived = exam_pool.archive_original(args.exam, [args.file])
    return dict(items=len(items), out=str(out), dry_run=args.dry_run, compile_failed=0 if args.compile else None, archived=archived)


def cmd_exam_zip(args):
    """question-bank-agent/v1 ZIP（PDF/照片经 OCR 技能生成）→ 考卷.json 草稿：分值待填，探究点按词表规则猜，
    解答题按小问拆开；交给 agent 用 qb exam edit 逐题核对。"""
    from qbank import exam_docx, exam_pool
    exam_name = exam_pool.safe_exam(args.exam)
    data, assets = build_zip(args.file, allow_inbox=True)
    items, ids, no_topic = [], set(), []
    for n, item in enumerate(data['items'], 1):
        number = str(item.get('number') or n)
        number = number if number.isdigit() else str(n)
        qid = 'q%02d' % int(number)
        if qid in ids: fail('ZIP 里题号重复：%s' % qid, 2)
        ids.add(qid)
        text = ' '.join([(item.get('stem') or {}).get('plain') or ''] + [sp.get('plain') or '' for sp in item.get('subparts') or []])
        topic = exam_docx.guess_topic(text, getattr(args, 'scope', None) or [])
        if not topic: no_topic.append(qid)
        base = dict(type=item['type'], full=None, final=False, topic=topic['topic'] if topic else None, lesson_id=topic['lesson_id'] if topic else None,
                    topic_by='rule' if topic else None, pitfalls=topic['pitfalls'] if topic else [], full_note='分值待填',
                    solution_latex=(item.get('solution') or {}).get('latex') or '')
        subparts = item.get('subparts') or []
        if subparts and '解答' in item['type']:
            stem = ((item.get('stem') or {}).get('latex') or '') + Q._figs_tex(item.get('figures') or [])
            for k, sp in enumerate(subparts, 1):
                items.append(dict(base, id='%s-%d' % (qid, k), label='第%s题第(%d)问' % (number, k), stem_latex=stem, part_latex=sp.get('latex') or '',
                                  parent=qid, part_group='(%d)' % k, answer_latex=(sp.get('answer') or {}).get('latex') or ''))
        else:
            items.append(dict(base, id=qid, label='第%s题' % number, stem_latex=Q.render_item(item, mode='bare').strip(), part_latex=None, parent=None,
                              answer_latex=(item.get('answer') or {}).get('latex') or ''))
    items = exam_pool.normalize_exam_items(items)
    exam = dict(schema='exam/v0.1', exam=exam_name, source=data['source'], scope=getattr(args, 'scope', None) or None, items=items,
                todo=['逐题补分值 full（qb exam edit --full）、核对探究点与压轴、登记试卷总分 --full-total'])
    out = Path(Q.path('exams')) / exam_name / '考卷.json'
    out = output_path(out, private=True)
    if out.exists() and read_json(out) != exam and not getattr(args, 'force', False):
        fail('考卷已存在且内容不同；如需覆盖请加 --force', 2)
    archived = exam_pool.archive_original(exam_name, [args.file], dry_run=True) if getattr(args, 'archive_original', False) else []
    if not args.dry_run:
        writes = {out: json_bytes(exam)}
        for rel, blob in assets.items(): writes[out.parent / rel] = blob
        publish(writes, private=True)
        if getattr(args, 'archive_original', False):
            archived = exam_pool.archive_original(exam_name, [args.file])
    return dict(items=len(items), out=str(out), dry_run=args.dry_run, no_topic=no_topic, archived=archived,
                preview=[{k: i.get(k) for k in ('id', 'label', 'type', 'full', 'lesson_id', 'topic', 'topic_by', 'stem_latex', 'part_latex', 'answer_latex')} for i in items])


def add_args(parser, command):
    if command in ('tex', 'zip', 'draft', 'export-tex', 'from-tex', 'from-zip'):
        parser.add_argument('file')
    if command in ('tex', 'zip', 'commit', 'from-tex'):
        parser.add_argument('--out')
        parser.add_argument('--compile', action='store_true', default=Q.config().get('ingest', {}).get('compile_default', True), help='临时编译通过后才发布（默认由配置决定）')
    if command == 'export-tex': parser.add_argument('--out', required=True)
    if command in ('draft', 'commit'):
        parser.add_argument('--code', required=True)
        parser.add_argument('--draft-dir')
    if command == 'commit': parser.add_argument('--decision')
    if command in ('from-tex', 'from-zip'):
        parser.add_argument('--exam', required=True)
        parser.add_argument('--force', action='store_true')
        parser.add_argument('--archive-original', action='store_true', help='写入后把原件复制到 原件根/考试/<考次>/')
    if command == 'from-zip':
        parser.add_argument('--scope', nargs='*', default=[], help='考查范围小节，用于猜探究点')
