"""bank_cmd.py — `qb bank` 子命令（原 iCloud 工具/qbank.py）：stats / lessons / search / show / tex / validate / export。

    python3 qb bank stats                       题库总览
    python3 qb bank lessons [--chapter 1]       课时列表（含 ID 前缀与题数）
    python3 qb bank search --section 1.3 --type 解答题 --difficulty 中档 [--topic 关键词] [--keyword 空集] [--prefix lx by] [--usable]
    python3 qb bank search --module 集合与逻辑用语 --knowledge 元素与集合、集合与集合的关系
    python3 qb bank search --set lx-gd03 [by-gd03]     取整个题组（bank lessons 的 file_id）的题目
    python3 qb bank show <id> [<id> ...]        查看题目（题干、选项、答案、解析、出处）
    python3 qb bank tex <id>[:(2)] ... [--mode student|teacher|bare] [--numbered] [--source] [--standalone] [--out 文件.tex] [--manifest-out 清单.json]
    python3 qb bank tex <id> ... --template dailytest3 [--title 标题] [--subtitle 副标题] [--source | --strip-origin] --out 文件.tex
    python3 qb bank wrap body.tex --mode teacher --manifest 清单.json --out main.tex
    python3 qb bank themes                      LaTeX 主题（主题库/LaTeX/，选题篮导出 PDF 用）
    python3 qb bank validate <id> ...           核对 ID 是否存在、是否可用（不存在返回码 2）
    python3 qb bank export --chapters 1 2 [--external] [--pdf]     导出每课时一个 .tex 片段与分章浏览 PDF 到 题库/必修1/tex/

所有引用只认题库 ID；不存在的 ID 返回码 2。加 --json 输出信封。
"""
import collections, datetime, fcntl, hashlib, json, os, re, stat, sys
from pathlib import Path, PurePosixPath

from qbank import bank as Q
from qbank import compile as C
from qbank import source as Source
from qbank.envelope import CliError, OUT


def cmd_stats(args):
    idx = [r for r in Q.load_index() if not Q.is_deleted(r['id'])]
    C = collections.Counter
    out = {'count': len(idx), 'by_chapter': dict(sorted(C(Q.curriculum_position(r['id'])['chapter'] for r in idx).items(), key=lambda kv: (kv[0] is None, kv[0]))), 'by_part': dict(C(r['part'] for r in idx)),
           'by_type': dict(C(r['type'] for r in idx)), 'by_difficulty': dict(C(r['difficulty'] for r in idx)),
           'usable': sum(1 for r in idx if Q.usable(r['id'])), 'with_topic': sum(1 for r in idx if Q.topic_of(r['id'])[0]),
           'pairing': dict(C(r['pairing'] for r in idx)), 'deleted': len(Q.load_index()) - len(idx)}
    OUT.out(json.dumps(out, ensure_ascii=False, indent=1))
    return out


def lesson_key(r):
    """题目所属的课时 / 题组编号（bank lessons 的 file_id，如 lx-gd03、dx-2.2-1）。"""
    return r['id'].rsplit('-', 1)[0] if r['prefix'] != 'dx' else re.sub(r'-t\d+-[ev]\d+$', '', r['id'])


def cmd_lessons(args):
    idx = [r for r in Q.load_index() if not Q.is_deleted(r['id'])]
    groups = collections.OrderedDict()
    for r in idx:
        position = Q.curriculum_position(r['id'])
        if args.chapter and position['chapter'] != args.chapter:
            continue
        key = lesson_key(r)
        g = groups.setdefault(key, {'file_id': key, 'part': r['part'], 'chapters': set(), 'sections': set(),
                                   'lesson_numbers': set(), 'title': r['lesson_title'], 'count': 0, 'topics': set()})
        g['chapters'].add(position['chapter'])
        g['sections'].add(position['section'])
        g['lesson_numbers'].add(position['lesson'])
        g['count'] += 1
        topic = Q.topic_of(r['id'])[0]
        if topic: g['topics'].add(topic)
    rows = []
    for g in groups.values():
        for name in ('chapter', 'section'):
            values = g[name + 's']
            g[name] = next(iter(values)) if len(values) == 1 else None
            g[name + 's'] = sorted(values, key=lambda value: (value is None, value))
        numbers = g.pop('lesson_numbers')
        g['lesson'] = next(iter(numbers)) if len(numbers) == 1 and len(g['sections']) == 1 else None
        g['topics'] = sorted(g['topics']); rows.append(g)
    for g in rows:
        OUT.out('%-14s %-6s 第%s章 %-8s %-4s %-26s %3d 题 %s' % (g['file_id'], g['part'], g['chapter'], g['section'] or '', ('第%d课时' % g['lesson']) if g['lesson'] else '', g['title'][:26], g['count'], ('探究点: ' + ' / '.join(g['topics'])) if g['topics'] else ''))
    return {'lessons': rows, 'count': len(rows)}


def _classification_metadata(item):
    cls = item.get('classification') or {}
    knowledge = cls.get('knowledge') or item.get('tags', {}).get('knowledge') or []
    return {'module': cls.get('module'), 'knowledge': [knowledge] if isinstance(knowledge, str) else knowledge}


def public_metadata(item, position):
    """show/search 共用的只读展示契约；归册沿用标签展示口径，不等同于严格题池的标签资格。"""
    iid, row = item['id'], item['_row']
    tag = Q.load_topic_tags().get(iid) or {}
    if tag.get('by') == 'teacher' and tag.get('topic') and tag.get('lesson_id'):
        lid = tag['lesson_id']
    elif row.get('topic'):
        lid = Q._source_lesson_id(row)
    else:
        lid = tag.get('lesson_id') if tag.get('topic') else None
    prefix, chapter = None, position.get('chapter')
    if isinstance(lid, str) and '-' in lid:
        candidate, section = lid.split('-', 1)
        if candidate in ('dx', 'b2', 'xb1', 'xb2', 'xb3'):
            prefix = candidate
            head = section.split('.', 1)[0]
            summary = re.fullmatch(r'zj(\d+)', head)
            if head.isdigit() or summary:
                chapter = int(head if head.isdigit() else summary[1])
            else:
                chapter = None
                if prefix == 'dx':
                    chapter = next((r.get('chapter') for r in reversed(Q.load_index())
                                    if r['prefix'] == 'dx' and Q._source_lesson_id(r) == lid), None)
    duplicate = item.get('duplicate_of')
    kept = bool(duplicate and (item.get('duplicate_review') or {}).get('resolution') == 'keep')
    shape_warnings = Q.choice_shape_warnings(item)
    usable, reasons = Q.usable(iid), []
    if not usable:
        if Q.is_deleted(iid):
            reasons.append('已删除')
        if not row.get('latex_compiles'):
            reasons.append('编译未通过')
        reasons.extend(dict.fromkeys([*(row.get('warnings') or []), *((item.get('checks') or {}).get('warnings') or []), *shape_warnings]))
        if duplicate and not kept:
            reasons.append('重复题，保留 ' + duplicate)
        if (item.get('source') or {}).get('level') in ('weak', 'none') and not any('来源' in reason for reason in reasons):
            reasons.append('来源待补')
        if not reasons:
            reasons.append('不可用')
    return {'difficulty_by': (item.get('tags') or {}).get('difficulty_by'), 'duplicate_of': duplicate,
            'duplicate_kept': kept, 'unusable_reasons': reasons, 'usable': usable,
            'effective_lesson_id': lid, 'book_prefix': prefix, 'book_chapter': chapter, 'file_id': lesson_key(row)}


def cmd_search(args):
    idx = Q.load_index()
    res = []
    for r in idx:
        if Q.is_deleted(r['id']): continue
        position = Q.curriculum_position(r['id'])
        if args.chapter and position['chapter'] not in args.chapter: continue
        if args.section and position['section'] != args.section: continue
        if args.lesson and position['lesson'] != args.lesson: continue
        if args.type and not r['type'].startswith(args.type): continue
        if args.difficulty and r['difficulty'] != args.difficulty: continue
        if args.prefix and r['prefix'] not in args.prefix: continue
        if getattr(args, 'set', None) and lesson_key(r) not in args.set: continue
        if args.usable and not Q.usable(r['id']): continue
        topic = Q.topic_of(r['id'])[0]
        if args.topic and (not topic or args.topic not in topic): continue
        it, _ = Q.get_item(r['id'])
        metadata = _classification_metadata(it)
        if args.module and metadata['module'] != args.module: continue
        if args.knowledge and args.knowledge not in metadata['knowledge']: continue
        if args.keyword:
            text = it['stem']['plain'] + ' '.join(sp['plain'] for sp in it['subparts']) + ' '.join(o['plain'] for o in it['options'])
            if not re.search(args.keyword, text): continue
        res.append({'id': r['id'], 'type': r['type'], 'difficulty': r['difficulty'], 'topic': topic, 'lesson': position['lesson_title'] or r['lesson_title'], 'curriculum': position, **metadata, **public_metadata(it, position)})
        if len(res) >= args.limit: break
    for r in res:
        it, _ = Q.get_item(r['id'])
        stem = (it['stem']['plain'] or (it['subparts'][0]['plain'] if it['subparts'] else '')).replace('\n', ' ')
        classification = '；'.join(x for x in ('模块：' + r['module'] if r['module'] else '', '知识点：' + ' / '.join(r['knowledge']) if r['knowledge'] else '') if x)
        OUT.out('%-20s %-7s %-4s %-22s %s%s%s' % (r['id'], r['type'][:7], r['difficulty'] or '', (r['topic'] or r['lesson'])[:22], stem[:60], '' if r['usable'] else '  [有警告]', '  [' + classification + ']' if classification else ''))
    print('共 %d 条' % len(res), file=sys.stderr)
    return {'items': res, 'count': len(res)}


def item_view(iid):
    it, data = Q.get_item(iid)
    if not it:
        return None
    topic, by = Q.topic_of(iid)
    position = Q.curriculum_position(iid)
    return {'id': iid, 'source': Q.source_note(it), 'provenance': Source.describe(iid), 'file': data['source']['file'], 'answer_file': data['source'].get('answer_file'), 'type': it['type'], 'difficulty': it['tags']['difficulty'],
            'topic': topic, 'topic_by': by, 'subs': Q.subs_of(iid),
            'origin': it['tags'].get('origin'), 'deleted': Q.is_deleted(iid),
            'warnings': list(dict.fromkeys([*it['checks']['warnings'], *Q.choice_shape_warnings(it)])),
            'question_latex': Q.item_body_tex(it),
            'stem': it['stem'], 'subparts': it['subparts'], 'options': it['options'], 'figures': it['figures'], 'answer': it['answer'], 'solution': it['solution'],
            'curriculum': position, **_classification_metadata(it), **public_metadata(it, position)}


def _print_view(view):
    it = view
    OUT.out('== %s  [%s | %s | %s]' % (it['id'], it['type'], it['difficulty'], it['topic'] or '未标注探究点'))
    if it['deleted']: OUT.out('状态：已删除（保留历史记录，不可选用）')
    OUT.out('出处：%s' % it['source']); OUT.out('文件：%s' % it['file'])
    if it['module']: OUT.out('模块：%s' % it['module'])
    if it['knowledge']: OUT.out('知识点：%s' % ' / '.join(it['knowledge']))
    if it['stem']['plain']: OUT.out('题干：%s' % it['stem']['plain'])
    for sp in it['subparts']:
        OUT.out('  %s %s' % (sp['label'], sp['plain']))
        for o in sp['options']: OUT.out('     %s. %s' % (o['label'], o['plain']))
        if sp.get('answer'): OUT.out('     答：%s' % sp['answer']['plain'])
    for o in it['options']: OUT.out('  %s. %s' % (o['label'], o['plain']))
    if it['figures']: OUT.out('图：%s' % ', '.join(it['figures']))
    if it['answer']: OUT.out('答案：%s' % it['answer']['plain'])
    if it['solution']: OUT.out('解析：%s' % it['solution']['plain'][:600])
    if it['warnings']: OUT.out('警告：%s' % it['warnings'])


def cmd_show(args):
    views, missing = [], []
    for iid in args.ids:
        v = item_view(iid)
        if not v:
            missing.append(iid); continue
        views.append(v)
        _print_view(v)
    data = {'items': views, 'missing': missing}
    if missing:
        raise CliError(2, '不存在的题目 ID：%s' % ' '.join(missing), data)
    return data


def _split_ref(ref):
    m = re.match(r'^(.*?)(?::(\(\d\)))?$', ref)
    return m.group(1), m.group(2)


EXPORT_MANIFEST_SCHEMA = 'qb-export-manifest/v1'


def _export_state(ref):
    """返回一个题库引用的当前状态；正式导出必须重新取这个状态。"""
    iid, sub = _split_ref(ref)
    item, _ = Q.get_item(iid)
    if not item:
        raise CliError(2, '不存在的题目 ID：%s' % iid)
    if sub and sub not in {part.get('label') for part in item.get('subparts', [])}:
        raise CliError(2, '题目没有指定的小问：%s' % ref)
    Q.require_active(iid)
    return {'ref': ref, 'id': iid, 'sub': sub, 'active': True, 'usable': Q.usable(iid)}


def _export_manifest(refs, *, mode='student', template=None, body=None, reviewed=False):
    rows = [_export_state(ref) for ref in refs]
    if any(not row['usable'] for row in rows):
        bad = [row['id'] for row in rows if not row['usable']]
        raise CliError(2, '题目当前不可用，不能导出：%s' % ' '.join(bad))
    manifest = {'schema': EXPORT_MANIFEST_SCHEMA, 'refs': list(refs), 'items': rows,
                'mode': mode, 'template': template, 'reviewed': bool(reviewed),
                'content_review': [{'ref': row['ref'], 'source_checked': bool(reviewed),
                                    'math_checked': bool(reviewed)} for row in rows]}
    if body is not None:
        manifest['body_sha256'] = hashlib.sha256(body.encode('utf-8')).hexdigest()
    return manifest


def _read_export_manifest(path, refs=None, *, require_reviewed=True, body=None):
    try:
        with open(path, encoding='utf-8') as stream:
            manifest = json.load(stream)
    except (OSError, ValueError, UnicodeError) as exc:
        raise CliError(2, '无法读取导出清单：%s' % path) from exc
    if not isinstance(manifest, dict) or manifest.get('schema') != EXPORT_MANIFEST_SCHEMA:
        raise CliError(2, '导出清单 schema 不正确：%s' % path)
    listed = manifest.get('refs')
    rows = manifest.get('items')
    if (not isinstance(listed, list) or not listed or not isinstance(rows, list)
            or any(not isinstance(r, dict) for r in rows)
            or listed != [r.get('ref') for r in rows]):
        raise CliError(2, '导出清单必须按顺序保存 refs 与 items')
    if refs is not None and list(refs) != listed:
        raise CliError(2, '命令题目与导出清单不一致，请重新导出')
    review_rows = manifest.get('content_review')
    if not isinstance(review_rows, list):
        raise CliError(2, '导出清单缺少 content_review 核验记录')
    reviews = {r.get('ref'): r for r in review_rows if isinstance(r, dict)}
    if require_reviewed and (manifest.get('reviewed') is not True or
                             any(reviews.get(ref, {}).get(k) is not True for ref in listed for k in ('source_checked', 'math_checked'))):
        raise CliError(2, '导出清单尚未完成 source_checked/math_checked 核验；核验后将 reviewed 设为 true')
    if body is not None:
        if not isinstance(manifest.get('body_sha256'), str) or len(manifest['body_sha256']) != 64:
            raise CliError(2, '导出清单缺少正文哈希，不能复用旧正文')
        digest = hashlib.sha256(body.encode('utf-8')).hexdigest()
        if digest != manifest['body_sha256']:
            raise CliError(2, '正文与导出清单不一致，不能复用旧正文')
    current = [_export_state(ref) for ref in listed]
    for expected, actual in zip(rows, current):
        if expected.get('id') != actual['id'] or expected.get('sub') != actual['sub']:
            raise CliError(2, '导出清单引用格式不一致：%s' % expected.get('ref'))
        if (expected.get('active') is not actual['active']
                or expected.get('usable') is not actual['usable']
                or not actual['active'] or not actual['usable']):
            raise CliError(2, '题目状态已变化，请重新导出：%s' % expected.get('ref'))
    if body is not None:
        _check_export_body(listed, body)
    return manifest


def _check_export_body(refs, body):
    """正式封装只接受标准题块中的完整题面片段；不解释任意自定义 TeX。"""
    from qbank.ingest import group, without_comments
    from qbank.latex_theme import without_origin

    def normalized(text):
        tokens = re.findall(r'\\[A-Za-z]+|\\.|[^\s]', without_comments(text))
        return '\0' + '\0'.join(tokens) + '\0' if tokens else ''

    # ponytail: 只识别公开题框与答案接口；自定义主题先映射接口，不引入通用 TeX 解析器。
    text = without_comments(body)
    token = re.compile(r'\\(?:(begin|end)\s*\{(question|simquestion|answerblock|answer|solution)\}|(qanswer|qsolution|answer|solution)\b|.)')
    blocks, parts, answers = [], [], []
    question, cursor = None, 0
    for match in token.finditer(text):
        if match.start() < cursor or not any(match.groups()):
            continue
        if question and not answers:
            parts.append(text[cursor:match.start()])
        cursor = match.end()
        action, environment, command = match.groups()
        if environment in ('answerblock', 'answer', 'solution'):
            if action == 'begin':
                answers.append(environment)
            elif not answers or answers.pop() != environment:
                raise CliError(2, '题面核验失败：答案环境未正确配对')
        elif answers:
            continue
        elif command:
            _, cursor = group(text, cursor)
        elif action == 'begin':
            if question:
                raise CliError(2, '题面核验失败：question/simquestion 不能嵌套')
            question, parts = environment, []
            _, cursor = group(text, cursor)  # 阅读编号不是题面。
        elif question == environment:
            blocks.append(normalized(''.join(parts)))
            question, parts = None, []
        else:
            raise CliError(2, '题面核验失败：question/simquestion 未正确配对')
    if question or answers:
        raise CliError(2, '题面核验失败：题目或答案环境未闭合')
    if not blocks:
        raise CliError(2, '题面核验失败：没有 question/simquestion 题块；自定义题框须先映射为标准环境')
    required = []
    for ref in refs:
        iid, sub = _split_ref(ref)
        item, _ = Q.get_item(iid)
        variants = sorted({normalized(Q.item_body_tex(shown, sub=sub)) for shown in (item, without_origin(item))},
                          key=len, reverse=True)
        required.append((ref, variants))
    # 较长题面先占块，避免短题干抢占包含它的另一道完整题。
    for ref, variants in sorted(required, key=lambda row: max(map(len, row[1])), reverse=True):
        found = next((n for v in variants for n, block in enumerate(blocks) if v and v == block), None)
        if found is None:
            found = next((n for v in variants for n, block in enumerate(blocks) if v and v in block), None)
        if found is None:
            raise CliError(2, '题面不完整或题块缺失：%s；须在独立 question/simquestion 中完整保留题干、小问、选项与题图片段；答案中的重述不计入' % ref)
        blocks.pop(found)  # 重复引用也必须各占一个题块。


def _write_manifest(path, manifest):
    try:
        Path(path).write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    except OSError as exc:
        raise CliError(3, '无法写入导出清单：%s' % path) from exc


def _tex_media(refs, mode, strip):
    """只收本次实际渲染的题图，按题目所在目录定位；同名不同图拒绝混装。"""
    from qbank import latex_theme
    root, bank = Path(Q.ROOT).resolve(), Path(Q.bank_dir()).resolve()
    private = Path(Q.private_root()).resolve() if Q.private_root() else None
    media = {}
    for requested in refs:
        iid, sub = _split_ref(requested)
        item, _ = Q.get_item(iid)
        shown = latex_theme.without_origin(item) if strip else item
        # 复用渲染器，学生版不读取未输出的答案图，指定小问不带其他小问的图。
        rendered = Q.render_item(shown, mode=mode, sub=sub)
        for ref in re.findall(r'\\includegraphics\*?\s*(?:\[[^\]]*\]\s*)?\{([^{}]+)\}', rendered):
            rel = PurePosixPath(ref)
            if (rel.parent != PurePosixPath('media') or '\\' in ref or ':' in ref
                    or any(p.startswith('.') or not p for p in ref.split('/'))
                    or any(ord(c) < 32 or ord(c) == 127 for c in ref)
                    or rel.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp'}):
                raise CliError(2, '题图必须是 media/ 下的图片：%s' % ref)
            chapter = Path(item['_chapter_dir']).resolve()
            target = (chapter / ref).resolve()
            if (not bank.is_relative_to(root) or not chapter.is_relative_to(bank)
                    or not target.is_relative_to(chapter) or (private is not None and target.is_relative_to(private))
                    or '私有资料' in target.relative_to(root).parts or not target.is_file()):
                raise CliError(2, '%s 缺失或越界题图：%s' % (iid, ref))
            path = target.relative_to(root).as_posix()
            if ref in media and media[ref] != path:
                raise CliError(2, '同名题图来自不同文件，无法合并导出：%s；请分别导出' % ref)
            media[ref] = path
    return [{'ref': ref, 'path': path} for ref, path in media.items()]


def cmd_tex(args):
    from qbank import latex_theme
    template, strip = getattr(args, 'template', None), bool(getattr(args, 'strip_origin', False))
    if not template and args.standalone:
        template = 'dailytest3'
    manifest_path = getattr(args, 'manifest', None)
    if getattr(args, 'out', None) and getattr(args, 'manifest_out', None) and os.path.realpath(args.out) == os.path.realpath(args.manifest_out):
        raise CliError(2, '--out 与 --manifest-out 不能是同一个文件')
    manifest = None
    if manifest_path:
        manifest = _read_export_manifest(manifest_path, args.refs, body=None)
    # Recheck active/usable immediately before rendering, even when a stale
    # manifest was supplied.  The manifest is evidence, not a cache.
    export_manifest = _export_manifest(args.refs, mode=args.mode, template=template,
                                       reviewed=bool(manifest and manifest.get('reviewed')))
    if args.source and strip:
        raise CliError(2, '--source（题后括注出处）与 --strip-origin（去掉出处）不能同时用')
    out_dir = os.path.realpath(os.path.dirname(os.path.abspath(args.out)) if args.out else os.getcwd())
    assets = []
    if template:
        theme = latex_theme.load(template)
        assets = latex_theme.assets(template, theme=theme)
        # LaTeX 主题（主题库/LaTeX/<id>）：完整文档，题号、按题型分大题、作答留白与答案版式都由主题决定
        body = latex_theme.render(args.refs, mode=args.mode, theme_id=template, title=getattr(args, 'title', None),
                                  subtitle=getattr(args, 'subtitle', None), source=args.source, strip=strip, out_dir=out_dir, split_ref=_split_ref, theme=theme)
    else:
        if getattr(args, 'title', None) or getattr(args, 'subtitle', None):
            raise CliError(2, '--title / --subtitle 要和 --template 一起用')
        blocks = []
        for n, ref in enumerate(args.refs, 1):
            iid, sub = _split_ref(ref)
            it, _ = Q.get_item(iid)
            if not it:
                raise CliError(2, '不存在的题目 ID：%s' % iid)
            Q.require_active(iid)
            shown = latex_theme.without_origin(it) if strip else it
            blocks.append(Q.render_item(shown, mode=args.mode, number=n if args.numbered else None, sub=sub, space_cm=Q.default_space(it, sub) if args.mode == 'student' else None,
                                        note=Q.source_note(it, sub=sub) if args.source else None))
        body = '\n'.join(blocks)
    media = _tex_media(args.refs, args.mode, strip)
    if media and (template or args.standalone):
        directories = dict.fromkeys(str((Path(Q.ROOT) / entry['path']).resolve().parent.parent) for entry in media)
        for entry in media:
            target = (Path(Q.ROOT) / entry['path']).resolve()
            local = Path(out_dir).resolve() / entry['ref']
            if (local.resolve() != local or (local.exists()
                    and (not local.is_file() or local.read_bytes() != target.read_bytes()))):
                raise CliError(2, '输出目录已有不同内容或越界的同名题图：%s；请清理旧图后重试' % entry['ref'])
            if any((Path(directory) / entry['ref']).is_file()
                   and (Path(directory) / entry['ref']).resolve() != target for directory in directories):
                raise CliError(2, '题图搜索目录存在不同的同名文件，无法合并导出：%s；请分别导出' % entry['ref'])
        graphics = ''.join('{%s/}' % os.path.relpath(directory, out_dir).replace(os.sep, '/') for directory in directories)
        body = re.sub(r'^\\graphicspath\{.*\}$', lambda _: r'\graphicspath{%s}' % graphics, body, count=1, flags=re.M)
    _copy_theme_assets(assets, args.out, getattr(args, 'manifest_out', None))
    if args.out:
        Path(args.out).write_text(body, encoding='utf-8')
        print('已写入 %s' % args.out, file=sys.stderr)
    else:
        OUT.out(body)
    export_manifest['assets'] = assets
    if getattr(args, 'manifest_out', None):
        export_manifest['media'] = media
        export_manifest['body_sha256'] = hashlib.sha256(body.encode('utf-8')).hexdigest()
        _write_manifest(args.manifest_out, export_manifest)
    return {'refs': args.refs, 'mode': args.mode, 'template': template, 'strip_origin': strip, 'out': args.out,
            'tex': body, 'media': media, 'assets': assets, 'manifest': export_manifest, 'manifest_out': getattr(args, 'manifest_out', None)}


def _copy_theme_assets(assets, out, manifest_out=None):
    from qbank import latex_theme
    output = Path(out).resolve() if out else None
    for entry in assets:
        protected = ((Path(Q.ROOT) / entry['path']).resolve(),)
        if output:
            protected += (output.parent / entry['ref'],)
        if any(path and (Path(path).resolve() == target or
                         (Path(path).exists() and target.exists() and Path(path).samefile(target)))
               for path in (out, manifest_out) for target in protected):
            raise CliError(2, '--out / --manifest-out 不能覆盖主题依赖：%s' % entry['ref'])
    if output:
        latex_theme.copy_assets(assets, output.parent)


def cmd_wrap(args):
    """给编排好的原题／同类题正文套主题；引用、答案、图依赖由调用方先核实。"""
    from qbank import latex_theme
    try:
        if args.body == '-':
            body = sys.stdin.read()
        else:
            source = Path(args.body)
            if args.out:
                target = Path(args.out)
                if source.resolve() == target.resolve() or (source.exists() and target.exists() and source.samefile(target)):
                    raise CliError(2, '--out 不能覆盖正文源文件；请另存为 main.tex')
            body = source.read_text(encoding='utf-8')
    except (OSError, UnicodeError) as exc:
        raise CliError(2, '无法读取正文片段：%s' % exc) from None
    manifest = None
    if getattr(args, 'out', None) and getattr(args, 'manifest_out', None) and os.path.realpath(args.out) == os.path.realpath(args.manifest_out):
        raise CliError(2, '--out 与 --manifest-out 不能是同一个文件')
    if getattr(args, 'manifest', None):
        manifest = _read_export_manifest(args.manifest, body=body)
    if getattr(args, 'manifest_out', None) and manifest is None:
        raise CliError(2, '--manifest-out 需要同时提供 --manifest，以保留题目清单与状态核验')
    template = getattr(args, 'template', None) or 'dailytest3'
    theme = latex_theme.load(template)
    assets = latex_theme.assets(template, theme=theme)
    tex = latex_theme.render_document(body, mode=args.mode, theme_id=template,
                                      title=args.title, subtitle=args.subtitle, theme=theme)
    _copy_theme_assets(assets, args.out, getattr(args, 'manifest_out', None))
    if args.out:
        try:
            Path(args.out).write_text(tex, encoding='utf-8')
        except OSError as exc:
            raise CliError(3, '无法写入主题文档：%s' % exc) from None
        print('已写入 %s' % args.out, file=sys.stderr)
    else:
        OUT.out(tex)
    manifest_out = getattr(args, 'manifest_out', None)
    if manifest_out:
        refs = manifest['refs'] if manifest else []
        wrapped = _export_manifest(refs, mode=args.mode, template=template, body=body,
                                   reviewed=bool(manifest and manifest.get('reviewed')))
        wrapped['wrapped_sha256'] = hashlib.sha256(tex.encode('utf-8')).hexdigest()
        wrapped['body_sha256'] = hashlib.sha256(body.encode('utf-8')).hexdigest()
        wrapped['assets'] = assets
        _write_manifest(manifest_out, wrapped)
    return {'body': args.body, 'mode': args.mode, 'template': template, 'out': args.out, 'tex': tex,
            'assets': assets, 'manifest': manifest, 'manifest_out': manifest_out}


def cmd_themes(args):
    """LaTeX 主题（主题库/LaTeX/<id>/）：选题篮导出 PDF 与 bank tex --template 用。"""
    from qbank import latex_theme
    rows = latex_theme.list_themes()
    for row in rows:
        OUT.out('%s\t%s\t%s' % (row['id'], row['name'], row.get('summary') or ''))
    return {'themes': rows, 'count': len(rows)}


def cmd_deleted(args):
    """单题可恢复删除；独立锁文件保护多个 CLI 进程的读改写。"""
    from qbank.source import atomic_json
    if not Q.get_item(args.id)[0]:
        raise CliError(2, '不存在的题目 ID：%s' % args.id)
    deleted, dry_run = args.cmd == 'delete', bool(args.dry_run)
    path = Q.deletion_path()

    def change():
        records = dict(Q.deleted_records(force=True))
        changed = (args.id in records) != deleted
        if changed and not dry_run:
            if deleted:
                records[args.id] = {'deleted_at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')}
            else:
                records.pop(args.id)
            atomic_json(path, {'schema_version': 1, 'items': records})
        return {'id': args.id, 'deleted': deleted, 'changed': changed, 'dry_run': dry_run}

    try:
        if dry_run:
            result = change()
        else:
            # ponytail: 题库删除共用一把跨进程锁；频繁并发写入时再拆分存储。
            fd = os.open(path + '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'r+') as lock:
                if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                    raise CliError(3, '题库删除锁必须是普通文件')
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                result = change()
    except OSError as e:
        raise CliError(3, '无法保存题库删除状态：%s' % e) from e
    OUT.out('%s%s：%s' % ('（dry-run）' if dry_run else '', '已删除' if deleted else '已恢复', args.id))
    return result


def cmd_trash(args):
    rows = Q.index_by_id()
    items = [{'id': iid, 'title': rows.get(iid, {}).get('lesson_title') or iid,
              'deleted': True, 'deleted_at': record['deleted_at']}
             for iid, record in Q.deleted_records().items()]
    items.sort(key=lambda row: (row['deleted_at'], row['id']), reverse=True)
    for row in items:
        OUT.out('%s %s %s' % (row['id'], row['title'], row['deleted_at']))
    return {'items': items, 'count': len(items)}


def cmd_reindex(args):
    """按题库目录下的全部题目文件重建 index.json 与 待修清单.md（题库文件被删、改名后索引失效时用）。"""
    import glob
    from qbank import extract_quanpin as X
    paths = sorted(glob.glob(os.path.join(Q.bank_dir(), '*', '*.json')))
    before = None
    try:
        before = len(Q.load_index(force=True))
    except CliError:
        pass
    if getattr(args, 'dry_run', False):
        count = sum(len(json.load(open(p, encoding='utf-8'))['items']) for p in paths)
        return {'files': len(paths), 'items': count, 'index_before': before, 'dry_run': True}
    index = X.write_index(paths)
    X.write_todo(index)
    Q.reset_cache()
    OUT.out('索引 %s → %d 题（%d 个文件）' % (before, len(index), len(paths)))
    return {'files': len(paths), 'items': len(index), 'index_before': before, 'dry_run': False}


def cmd_validate(args):
    ok, warn, missing = Q.validate_ids([_split_ref(r)[0] for r in args.ids])
    data = {'ok': ok, 'warning': warn, 'missing': missing}
    OUT.out(json.dumps(data, ensure_ascii=False, indent=1))
    if missing:
        raise CliError(2, '不存在的题目 ID：%s' % ' '.join(missing), data)
    return data


def cmd_export(args):
    from qbank import latex_theme
    theme = latex_theme.load('dailytest3') if args.pdf else None
    assets = latex_theme.assets('dailytest3', theme=theme) if args.pdf else []
    idx = [r for r in Q.load_index() if not Q.is_deleted(r['id'])]
    bank_dir = Q.bank_dir()
    tex_root = os.path.join(bank_dir, 'tex')
    chapters = args.chapters or sorted({r['chapter'] for r in idx if r['prefix'] != 'zx' and r['chapter']})
    groups = [(ch, '第%s章' % '一二三四五'[ch - 1]) for ch in chapters]
    if args.external or not args.chapters:
        groups.append(('外部', '外部题源'))
    report = []
    for ch, ch_name in groups:
        out_dir = os.path.join(tex_root, ch_name); os.makedirs(out_dir, exist_ok=True)
        files = collections.OrderedDict()
        for r in idx:
            if (r['prefix'] in ('zx', 'gz')) != (ch == '外部'): continue
            if ch != '外部' and r['chapter'] != ch: continue
            files.setdefault(r['file'], []).append(r['id'])
        book = []
        for rel, ids in files.items():
            data = Q.load_file(rel)
            lines = ['%% %s ｜ %s ｜ 来源 %s' % (data['id'], data['title'], data['source']['file']), '%% 由 qb bank export 生成，请勿手改；用法：\\input 本文件前需定义 \\qspace 或使用 --standalone 模板', '']
            for iid in ids:
                it, _ = Q.get_item(iid)
                topic = Q.topic_of(iid)[0]
                lines.append(r'\par\medskip\noindent\textbf{%s}\quad{\small %s ｜ %s ｜ %s%s}\par' % (iid, it['type'], it['tags']['difficulty'] or '难度未定', topic or data['title'], '' if Q.usable(iid) else ' ｜ 有警告'))
                lines.append(Q.render_item(it, mode='teacher'))
            open(os.path.join(out_dir, data['id'] + '.tex'), 'w', encoding='utf-8').write('\n'.join(lines))
            book.append((data, ids))
        entry = {'chapter': ch_name, 'files': len(files), 'dir': os.path.relpath(out_dir, Q.ROOT), 'pdf': None}
        print('%s：%d 个课时文件已导出到 %s' % (ch_name, len(files), entry['dir']), file=sys.stderr)
        if args.pdf:
            master = [r'\setcounter{tocdepth}{1}', r'\tableofcontents']
            for data, ids in book:
                master.append(r'\section{%s ｜ %s（%d 题）}' % (data['id'], data['title'], len(ids)))
                master.append(r'\input{%s}' % (data['id'] + '.tex'))
            mp = os.path.join(out_dir, '题库分册_%s.tex' % ch_name)
            tex = latex_theme.render_document('\n'.join(master), mode='teacher', title='题库分册 · %s' % ch_name,
                                               graphics_path=Q.graphics_path_for(out_dir), theme=theme)
            _copy_theme_assets(assets, mp)
            Path(mp).write_text(tex, encoding='utf-8')
            entry['assets'] = assets
            for _ in range(2):
                pages, errors = C.compile_tex(mp, timeout=600)
                if pages is None:
                    break
            pdf = mp[:-4] + '.pdf'
            for ext in ('.aux', '.log', '.out', '.toc'):
                try: os.remove(mp[:-4] + ext)
                except OSError: pass
            entry['pdf'] = os.path.relpath(pdf, Q.ROOT) if os.path.exists(pdf) else None
            print('  分册 PDF：%s（%s）' % (os.path.relpath(pdf, Q.ROOT), '已生成' if os.path.exists(pdf) else '编译失败'), file=sys.stderr)
            if not entry['pdf']:
                OUT.warn('%s 分册 PDF 编译失败：%s' % (ch_name, '；'.join(errors)))
        report.append(entry)
    return {'chapters': report}
