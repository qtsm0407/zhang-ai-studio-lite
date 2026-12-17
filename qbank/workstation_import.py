"""workstation_import.py — 把《小张的AI工作台》question-bank 的 SQLite 导出（questions / tags / question_tags / documents）
转成题库 JSON（ID 前缀 gz），逐题记录来源级别与工作站标签（原 iCloud 工具/workstation_import.py）。

    python3 qb ingest workstation --db <app.db 或其只读副本> [--out 题库/必修1/外部/gz-server.json] [--batch server] [--compile] [--status published|all] [--dry-run]

只读连接通过 SQLite backup 取一致快照。来源级别：真实原件且哈希一致 → document；只有来源记录 → weak；都没有 → none。
Markdown → LaTeX 只做保守转换（保留 $…$；粗体、行首编号、图片占位、段落），转换后逐题编译检查。写入后重建 index.json 与 待修清单.md。
"""
import glob, hashlib, json, os, re, shutil, sqlite3, tempfile, unicodedata
from contextlib import closing
from pathlib import Path

from qbank import bank as Q
from qbank import extract_quanpin as X
from qbank.envelope import CliError, OUT
from qbank.dedupe import mark_duplicates
from qbank.docx_math import SYMBOLS, sym
from qbank.source import atomic_json, file_evidence

DIFF = {1: '基础', 2: '基础', 3: '中档', 4: '较难', 5: '较难'}
QTYPE = {'选择题': '单选题', '单选题': '单选题', '多选题': '多选题', '填空题': '填空题', '解答题': '解答题'}
# 仅数学符号及希腊/集合字母；不改 ASCII TeX、中文标点、破折号或省略号。
UNICODE_MATH = {ch: tex for ch, tex in SYMBOLS.items()
                if not ch.isascii() and unicodedata.category(ch)[0] in ('S', 'L')}
UNICODE_MATH.update({chr(cp): r'\mathrm{%s}' % unicodedata.normalize('NFKC', chr(cp))
                     for cp in range(0x2160, 0x2180)})
UNICODE_MATH.update({chr(cp): sym(chr(cp)) for cp in range(0x2460, 0x2474)})
UNICODE_MATH.update({'▶': r'\blacktriangleright ', '⊙': r'\odot ',
                     '′': SYMBOLS['′'], '″': SYMBOLS['″']})


def md_to_latex(md, images=None):
    """保守转换；公式仅统一定界符和空行，不修补残缺公式。"""
    if not md:
        return '', []
    warnings = []
    if re.search(r'</?(?:table|img|div|tr|td|th)\b', md, re.I):
        warnings.append('含 HTML 表格或图片，尚未转换')
    parts = re.split(r'((?<!\\)\$\$.*?(?<!\\)\$\$|(?<!\\)\$.*?(?<!\\)\$|\\\(.*?\\\)|\\\[.*?\\\]|!\[[^\]]*\]\([^)]*\))', md, flags=re.S)
    out = []
    command_depth = 0
    escapes = {'\\': r'\textbackslash{}', '&': r'\&', '%': r'\%', '#': r'\#', '_': r'\_',
               '^': r'\^{}', '$': r'\$', '{': r'\{', '}': r'\}'}

    def escape_text(match):
        nonlocal command_depth
        token = match[0]
        if token.startswith(('\\textbf', '\\textcircled', '\\underline')):
            command_depth += 1
            return token
        if token == r'\par':
            return token
        if token in ('{', '}') and command_depth:
            command_depth += 1 if token == '{' else -1
            return token
        return escapes[token]

    for n, p in enumerate(parts):
        if n % 2 and not p.startswith('!['):
            width = 2 if p.startswith(('$$', r'\(', r'\[')) else 1
            # Markdown 公式块常带空行；TeX 会把空行解释为段落并退出数学模式。
            body = re.sub(r'\r?\n(?:[ \t]*\r?\n)+', '\n', p[width:-width])
            # ponytail: 不解析任意 TeX 参数；混有路径/引用的下标片段保留并隔离，待原件核对。
            if re.search(r'\\(?:label|ref|eqref|includegraphics|url|href)\b', body) and re.search(r'[₀-₉]', body):
                warnings.append('公式含引用或路径命令及 Unicode 下标，需核对原文')
                out.append(p)
                continue
            body = body.replace('，', ',')
            body = re.sub(r'\\(?:text|mbox|hbox)\{[^{}]*\}',
                          lambda m: ''.join(r'\ensuremath{%s}' % UNICODE_MATH[ch].rstrip()
                                            if ch in UNICODE_MATH else ch for ch in m[0]), body)
            body = ''.join(UNICODE_MATH.get(ch, ch) for ch in body)
            body = re.sub(r'[₀-₉]+', lambda m: r'\textsubscript{' + unicodedata.normalize('NFKC', m[0]) + '}', body)
            if p.startswith(('$$', r'\[')):
                # align 等环境自带数学模式，不能再次包在 $ 或 \[ 中。
                standalone = re.fullmatch(r'\s*\\begin\{(align\*?|gather\*?|equation\*?|multline\*?)\}.*\\end\{\1\}\s*', body, re.S)
                out.append(body if standalone else r'\[' + body + r'\]')
            else:
                out.append('$' + body + '$')
            continue
        image = re.fullmatch(r'!\[[^\]]*\]\(([^)]*)\)', p)
        if image:
            found = (images or {}).get(image[1])
            if found:
                out.append(r'\includegraphics[height=2.6cm]{%s}' % found)
            else:
                warnings.append('含图片，导入时未取得题图')
                out.append(r'\textbf{[图]}')
            continue
        t = p
        if re.search(r'(?<!\\)\$|\\[()[\]]', t):
            warnings.append('公式定界符未配对，需核对原文')
        if re.search(r'(?<!\\)\^|(?<![\\_])_(?!_)', t):
            warnings.append('数学模式外含上下标结构，需核对原文')
        other_commands = re.sub(r'\\(?:par\b|textbf\b|textcircled\b|underline\b)', '', t)
        if re.search(r'\\[A-Za-z]+', other_commands):
            warnings.append('数学模式外含 LaTeX 命令，需核对原文')
        t = re.sub(r'\\(?:par\b|(?:textbf|textcircled|underline)\s*\{)|[\\&%#_^${}]', escape_text, t)
        t = ''.join(r'\ensuremath{%s}' % UNICODE_MATH[ch].rstrip() if ch in UNICODE_MATH else ch for ch in t)
        t = re.sub(r'[₀-₉]+', lambda m: r'\textsubscript{' + unicodedata.normalize('NFKC', m[0]) + '}', t)
        t = re.sub(r'\*\*(.+?)\*\*', r'\\textbf{\1}', t)
        t = re.sub(r'(?m)^\s*(\d{1,2})[.．]\s+', lambda m: '(%s) ' % m.group(1), t)
        t = re.sub(r'(?m)^\s*[-*]\s+', '', t)
        t = re.sub(r'\n\s*\n', r'\\par ', t).replace('\n', r'\par ')
        out.append(t)
    s = ''.join(out).strip()
    s = re.sub(r'(\\par\s*)+$', '', s)
    return s, warnings


def md_plain(md):
    return re.sub(r'!\[[^\]]*\]\([^)]*\)', '[图]', md or '').strip()


def _read_database(db_path, status):
    """SQLite 自身的 backup 在只读连接上取得一致快照（包括 WAL）。"""
    path = Path(db_path).resolve()
    if not path.is_file():
        raise CliError(2, '找不到数据库：%s' % path)
    try:
        with tempfile.TemporaryDirectory(prefix='qb-ws-read-') as tmp:
            snapshot = Path(tmp) / 'app.db'
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as src:
                with closing(sqlite3.connect(snapshot)) as dst:
                    src.backup(dst)
            with closing(sqlite3.connect(snapshot.as_uri() + '?mode=ro', uri=True)) as con:
                con.row_factory = sqlite3.Row
                required = {'questions': {'id', 'code', 'document_id', 'status', 'stem_md', 'answer_md', 'solution_md', 'options', 'source',
                    'difficulty', 'question_type', 'module', 'grade', 'textbook_version', 'source_year', 'source_region', 'fingerprint'},
                    'documents': {'id', 'filename', 'sha256', 'storage_path', 'raw_result_path'},
                    'tags': {'id', 'category', 'name'}, 'question_tags': {'question_id', 'tag_id'}}
                for table, columns in required.items():
                    present = {r['name'] for r in con.execute('pragma table_info(%s)' % table)}
                    if columns - present:
                        raise CliError(2, '数据库 %s 缺少字段：%s' % (table, ', '.join(sorted(columns - present))))
                docs = {r['id']: dict(r) for r in con.execute('select * from documents')}
                tags = {r['id']: dict(r) for r in con.execute('select * from tags')}
                qt = {}
                for r in con.execute('select question_id, tag_id from question_tags'):
                    qt.setdefault(r['question_id'], []).append(tags.get(r['tag_id']))
                sql = 'select * from questions' + ('' if status == 'all' else ' where status = ?') + ' order by code'
                rows = [dict(r) for r in con.execute(sql, () if status == 'all' else (status,))]
                return docs, qt, rows
    except sqlite3.Error as exc:
        raise CliError(2, '无效的工作站数据库：%s' % exc) from exc


def local_source(value, source_root):
    """只映射导出根内的文件，保留 /app/data 和 /files 旧路径兼容。"""
    if not isinstance(value, str) or not value:
        return None
    root = Path(source_root).resolve()
    rel = value
    for prefix in ('/app/data/question-bank/', '/app/data/', '/files/'):
        if rel.startswith(prefix):
            rel = rel[len(prefix):]
            break
    candidate = Path(rel)
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve()
    return candidate if candidate.is_relative_to(root) and candidate.is_file() else None


def _json_value(value, expected, name, code):
    try:
        result = json.loads(value or ('{}' if expected is dict else '[]'))
    except (ValueError, TypeError) as exc:
        raise CliError(2, '%s 的 %s 不是有效 JSON' % (code, name)) from exc
    if not isinstance(result, expected):
        raise CliError(2, '%s 的 %s 类型错误' % (code, name))
    return result


def _assets(markdowns, source, document_id, source_root):
    refs = re.findall(r'!\[[^\]]*\]\(([^)]*)\)', '\n'.join(markdowns))
    assets = source.get('assets') or []
    if not isinstance(assets, list) or not all(isinstance(x, str) for x in assets):
        raise CliError(2, '来源 assets 必须是文件路径列表')
    images, attachments, warnings = {}, [], []
    for value in dict.fromkeys(refs + assets):
        local = local_source(value, source_root)
        if not local and document_id:
            relative = value.removeprefix('assets/')
            local = local_source('assets/%s/%s' % (document_id, relative), source_root)
        if not local:
            if value in assets:
                warnings.append('附件未取得：%s' % value)
            continue
        record = file_evidence(local)
        record['workstation_path'] = value
        if local.suffix.lower() in ('.png', '.jpg', '.jpeg', '.pdf'):
            record['media'] = 'media/gz-%s%s' % (record['sha256'], local.suffix.lower())
            images[value] = record['media']
        elif value in refs:
            warnings.append('题图格式暂不支持：%s' % value)
        attachments.append(record)
    return images, attachments, warnings


def build(db_path, batch, status, source_root=None):
    """读取一致只读快照，不改数据库或原件；只核验可找到的本地来源。"""
    if not re.fullmatch(r'[A-Za-z0-9_-]+', batch or ''):
        raise CliError(2, 'batch 只能包含字母、数字、下划线和连字符')
    if source_root is not None:
        root = Path(source_root).resolve()
        if not root.is_dir() or not Q.originals_root() or not root.is_relative_to(Path(Q.originals_root()).resolve()):
            raise CliError(2, '--source-root 必须是 originals_root 内的目录；可通过 QB_ORIGINALS_ROOT 指定导出根')
    docs, qt, rows = _read_database(db_path, status)
    source_root = source_root or os.path.dirname(os.path.abspath(db_path))
    codes = set()
    items, levels = [], {'document': 0, 'weak': 0, 'none': 0}
    for r in rows:
        code = r.get('code')
        if not isinstance(code, str) or not re.fullmatch(r'Q[0-9]+', code):
            raise CliError(2, '无效的工作站题号：%s' % code)
        if code in codes:
            raise CliError(2, '数据库含重复题号：%s' % code)
        codes.add(code)
        src = _json_value(r.get('source'), dict, 'source', code)
        pages = src.get('source_pages')
        if pages is not None and (not isinstance(pages, list) or any(type(p) is not int or p < 1 for p in pages)):
            raise CliError(2, '%s 的 source_pages 必须为正整数列表' % code)
        if src.get('source_file') is not None and not isinstance(src['source_file'], str):
            raise CliError(2, '%s 的 source_file 必须为文本' % code)
        locator = 'p%s' % src['page'] if src.get('page') else ('p' + ','.join(map(str, pages)) if pages else None)
        for name in ('stem_md', 'answer_md', 'solution_md'):
            if not isinstance(r.get(name), str):
                raise CliError(2, '%s 的 %s 必须是文本' % (code, name))
        doc = docs.get(r.get('document_id') or '')
        evidence = None
        raw_evidence = None
        source_warnings = []
        if doc:
            local = local_source(doc.get('storage_path'), source_root)
            if local:
                evidence = file_evidence(local)
                recorded = doc.get('sha256')
                if recorded and evidence['sha256'] != recorded:
                    evidence = None
                    source_warnings.append('来源原件 sha256 不一致')
            else:
                source_warnings.append('来源原件未取得')
            raw = local_source(doc.get('raw_result_path'), source_root)
            if raw:
                raw_evidence = file_evidence(raw)
        level = 'document' if evidence else 'weak' if doc or src.get('label') else 'none'
        levels[level] += 1
        opts = _json_value(r.get('options'), list, 'options', code)
        if not all(isinstance(o, dict) and isinstance(o.get('content_md', ''), str) for o in opts):
            raise CliError(2, '%s 的选项格式错误' % code)
        images, attachments, asset_warnings = _assets([r['stem_md'], r['answer_md'], r['solution_md']] +
            [o.get('content_md', '') for o in opts], src, r.get('document_id'), source_root)
        stem_tex, w1 = md_to_latex(r['stem_md'], images)
        ans_tex, w2 = md_to_latex(r['answer_md'], images)
        sol_tex, w3 = md_to_latex(r['solution_md'], images)
        options, option_warnings = [], []
        for o in opts:
            if not isinstance(o, dict) or not isinstance(o.get('content_md', ''), str):
                raise CliError(2, '%s 的选项格式错误' % code)
            latex, warnings = md_to_latex(o.get('content_md', ''), images)
            options.append(dict(label=o.get('key', ''), plain=md_plain(o.get('content_md', '')), latex=latex))
            option_warnings.extend(warnings)
        labels = [str(o['label']).strip() for o in options if str(o['label'] or '').strip()]
        if len(set(labels)) != len(labels):
            option_warnings.append('选择题选项标签重复，需核对原文切题')
        # 工作站资料绕过 ingest.validate_item；复用题库可用性护栏，避免明显错抽题进入题池。
        option_warnings.extend(Q.choice_shape_warnings({
            'type': QTYPE.get(r['question_type'], r['question_type']),
            'stem': {'plain': md_plain(r['stem_md'])}, 'options': options,
            'answer': {'plain': md_plain(r['answer_md'])} if r['answer_md'] else None,
        }))
        tg = [t for t in qt.get(r['id'], []) if t]
        if r['difficulty'] not in (1, 2, 3, 4, 5):
            raise CliError(2, '%s 难度必须为 1–5' % code)
        cls = {'knowledge': [t['name'] for t in tg if t['category'] == '知识点'], 'module': r['module'], 'topic_ws': [t['name'] for t in tg if t['category'] == '专题'],
               'specialties': [t['name'] for t in tg if t['category'] == '专项'], 'methods': [t['name'] for t in tg if t['category'] == '方法'], 'abilities': [t['name'] for t in tg if t['category'] == '能力'],
               'difficulty': DIFF.get(int(r['difficulty'] or 3), '中档'), 'difficulty_ws': r['difficulty'], 'by': 'workstation', 'confidence': '中'}
        warnings = w1 + w2 + w3 + option_warnings + source_warnings + asset_warnings
        if level != 'document': warnings.append('来源级别 %s' % level)
        item = {
            'id': 'gz-%s' % r['code'], 'kind': '题', 'number': int(r['code'].lstrip('Q') or 0), 'type': QTYPE.get(r['question_type'], r['question_type']), 'score': None,
            'stem': {'plain': md_plain(r['stem_md']), 'latex': stem_tex}, 'options': options, 'subparts': [], 'figures': [],
            'answer': {'plain': md_plain(r['answer_md']), 'latex': ans_tex} if r['answer_md'] else None,
            'solution': {'plain': md_plain(r['solution_md']), 'latex': sol_tex} if r['solution_md'] else None,
            'pairing': 'inline' if r['answer_md'] or r['solution_md'] else 'source-absent',
            'tags': {'knowledge': cls['knowledge'], 'topic': None, 'origin': src.get('label'), 'method': cls['methods'], 'pitfalls': [], 'difficulty': cls['difficulty'], 'difficulty_by': 'workstation'},
            'classification': cls,
            'source': {'provider': '工作站', 'code': r['code'], 'workstation_id': r['id'], 'status': r['status'], 'level': level,
                       'file': evidence['file'] if evidence else None, 'sha256': evidence['sha256'] if evidence else None,
                       'filename_ws': doc.get('filename') if doc else None, 'sha256_ws': doc.get('sha256') if doc else None,
                       'storage_path': doc.get('storage_path') if doc else None, 'raw_result_path': doc.get('raw_result_path') if doc else None,
                       'adapter': 'workstation_import', 'adapter_version': '8',
                       'evidence': {'kind': 'document-file', **evidence} if evidence else None,
                       'raw_result': raw_evidence,
                       'locator': locator, 'source_file_ws': src.get('source_file'), 'source_pages_ws': pages,
                       'bbox': src.get('bbox'), 'label': src.get('label'), 'ws_provider': src.get('provider'),
                       'assets': src.get('assets', []), 'duplicate_of_ws': src.get('duplicate_of'), 'grade': r['grade'], 'textbook_version': r['textbook_version'],
                       'attachments': attachments,
                       'source_year': r['source_year'], 'source_region': r['source_region'], 'fingerprint_ws': r['fingerprint']},
            'checks': {'latex_compiles': None, 'warnings': warnings},
        }
        items.append(item)
    data = {'schema': 'qbank/v0.1', 'id': 'gz-' + batch, 'prefix': 'gz', 'part': '工作站',
            'source': {'book': '小张的AI工作台 question-bank', 'file': None, 'database': os.path.abspath(db_path), 'answer_file': None}, 'chapter': None, 'section': None, 'lesson': None,
            'title': '工作站题库导入（%s）' % batch, 'kind': 'external', 'summaries': {}, 'items': items,
            'import_stats': {'rows': len(rows), 'levels': levels, 'with_knowledge': sum(1 for i in items if i['classification']['knowledge']), 'with_solution': sum(1 for i in items if i['solution'])}}
    data['import_stats']['duplicates'] = mark_duplicates(items)
    return data


def add_args(ap):
    ap.add_argument('--db', required=True, help='工作站 question-bank 的 app.db（或只读副本）')
    ap.add_argument('--out', help='输出 JSON，默认 题库/必修1/外部/gz-<batch>.json（相对仓库根）')
    ap.add_argument('--batch', default='server')
    ap.add_argument('--compile', action='store_true', help='转换后逐题 XeLaTeX 编译检查')
    ap.add_argument('--status', default='published', help='只导入该状态（all=全部）')
    ap.add_argument('--source-root', help='导出的 sources/assets/raw 所在根目录，默认数据库所在目录；须在 originals_root 内')
    ap.add_argument('--replace', action='store_true', help='明确允许替换同一输出；不允许与其他题库文件重复 ID')


def run(args):
    out = args.out or os.path.join('题库', '必修1', '外部', 'gz-%s.json' % args.batch)
    out = Path(out if os.path.isabs(out) else os.path.join(Q.ROOT, out)).resolve()
    if not out.is_relative_to(Path(Q.ROOT).resolve()) or out.suffix != '.json':
        raise CliError(2, '--out 必须是仓库内的 .json 文件（可放 scratch）')
    for protected in (Q.originals_root(), Q.private_root()):
        if protected and out.is_relative_to(Path(protected).resolve()):
            raise CliError(2, '导入不得写入原件或学生私有目录')
    if out.exists() and not getattr(args, 'replace', False):
        raise CliError(2, '输出已存在；核对后使用 --replace：%s' % out)
    data = build(args.db, args.batch, args.status, getattr(args, 'source_root', None))
    if not data['items']:
        raise CliError(2, '当前状态没有可导入题目，未改写输出')
    existing = []
    for path in sorted(Path(Q.bank_dir()).glob('*/*.json')):
        if path.resolve() != out:
            existing.extend(json.loads(path.read_text(encoding='utf-8'))['items'])
    existing_ids = [i['id'] for i in existing]
    if len(set(existing_ids)) != len(existing_ids):
        raise CliError(2, '现有题库含重复 ID，请先修复，未写入')
    collisions = {i['id'] for i in existing} & {i['id'] for i in data['items']}
    if collisions:
        raise CliError(2, '题目 ID 已存在于其他文件，未写入：%s' % ', '.join(sorted(collisions)))
    for item in data['items']:
        item.pop('duplicate_of', None)
    duplicates = mark_duplicates(data['items'], existing)
    data['import_stats']['duplicates'] = duplicates
    stats = data['import_stats']
    result = {'items': len(data['items']), 'levels': stats['levels'], 'with_knowledge': stats['with_knowledge'], 'with_solution': stats['with_solution'],
              'duplicates': duplicates, 'out': os.path.relpath(out, Path(Q.ROOT).resolve()), 'compile_failed': None, 'index_count': None, 'dry_run': bool(getattr(args, 'dry_run', False))}
    OUT.out('%s导入 %d 题 → %s；来源级别 %s；有知识点 %d；有解析 %d' % ('（dry-run）' if result['dry_run'] else '', len(data['items']), result['out'], stats['levels'], stats['with_knowledge'], stats['with_solution']))
    if result['dry_run']:
        return result
    out.parent.mkdir(parents=True, exist_ok=True)
    for item in data['items']:
        for attachment in item['source']['attachments']:
            if not attachment.get('media'):
                continue
            original = Path(Q.originals_root()) / attachment['file']
            target = out.parent / attachment['media']
            if not target.resolve().is_relative_to(out.parent):
                raise CliError(2, '题图输出路径越界：%s' % target)
            if file_evidence(original)['sha256'] != attachment['sha256']:
                raise CliError(2, '附件在导入时发生变化：%s' % original)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != attachment['sha256']:
                raise CliError(2, '同名题图内容已变化，未覆盖：%s' % target)
            if not target.exists():
                fd, temporary = tempfile.mkstemp(prefix='.gz-asset-', dir=target.parent)
                os.close(fd)
                try:
                    shutil.copyfile(original, temporary)
                    os.replace(temporary, target)
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
    fd, temporary = tempfile.mkstemp(prefix='.gz-import-', suffix='.json', dir=out.parent)
    os.close(fd)
    try:
        atomic_json(temporary, data)
        if args.compile:
            result['compile_failed'] = X.compile_check([temporary])
            data = json.loads(Path(temporary).read_text(encoding='utf-8'))
            for item in data['items']:
                item.pop('duplicate_of', None)
            result['duplicates'] = data['import_stats']['duplicates'] = mark_duplicates(data['items'], existing)
            OUT.out('编译失败 %d 题' % result['compile_failed'])
        atomic_json(out, data)
    finally:
        os.unlink(temporary)
    if out.parent.parent == Path(Q.bank_dir()).resolve():
        index = X.write_index(glob.glob(os.path.join(Q.bank_dir(), '*', '*.json')))
        X.write_todo(index)
        result['index_count'] = len(index)
        Q._files.clear()
        Q.load_index(force=True)
        OUT.out('索引 %d 题' % len(index))
    return result
