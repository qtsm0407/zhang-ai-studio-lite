"""exam_docx.py — 把一份考卷 Word（题目按“1．2．…”编号，栏目“一、选择题…每小题 5 分”）转成 private_root/考卷/<考次>/考卷.json 草稿（原 iCloud 工具/exam_from_docx.py）。

    python3 qb exam from-docx --exam 周考03 --paper 试卷.docx [--answers 答案.docx] [--date 2026-09-26] [--scope 1.1 3.2] [--force]

每题给出 stem_latex、part_latex（小问）、type、full（栏目分值）、topic（按标签词表正则猜测，topic_by=rule），
答案/解答来自 --answers（按题号配对）或题目后的“【答案】/解析”。AI 必须逐题核对 topic / full / final，再 qb student ingest。
公式为 MathType 对象的试卷无法转换：会报出含 [公式] 的题号，这些题干需人工用 LaTeX 转录。
"""
import collections, json, os, re, tempfile

from qbank import bank as Q
from qbank import extract_quanpin as X
from qbank.docx_math import DocxReader
from qbank.envelope import CliError, OUT


def guess_topic(text, scope_sections):
    vocab = Q.load_vocab()
    best, score = None, 0
    for t in vocab['topics']:
        # 词表里有的探究点没有 section 字段，按 lesson_id（dx-1.4.2、dx-2.2-1）推出小节。
        sec = t.get('section') or (re.match(r'dx-(\d+\.\d+)', t.get('lesson_id') or '') or [None, None])[1]
        if scope_sections and (not sec or not any(sec == s or sec.startswith(s + '.') or s.startswith(sec) for s in scope_sections)):
            continue
        hits = sum(1 for pat in t.get('patterns', []) if re.search(pat, text, flags=re.S))
        if hits > score:
            best, score = t, hits
    return best


def part_group(label, fallback):
    match = re.search(r'\(\s*(\d+)\s*\)', str(label or ''))
    return '(%s)' % match.group(1) if match else '(%s)' % fallback


def add_args(ap):
    ap.add_argument('--exam', required=True); ap.add_argument('--paper', required=True, help='考卷 Word 文件'); ap.add_argument('--answers', help='参考答案 Word 文件')
    ap.add_argument('--date'); ap.add_argument('--scope', nargs='*', default=[], help='考查范围小节，如 1.1 3.2'); ap.add_argument('--force', action='store_true', help='覆盖已存在的 考卷.json')
    ap.add_argument('--archive-original', action='store_true', help='写入后把试卷与答案原件复制到 原件根/考试/<考次>/')


def run(args):
    if not os.path.exists(args.paper):
        raise CliError(2, '找不到试卷文件：%s' % args.paper)
    if args.answers and not os.path.exists(args.answers):
        raise CliError(2, '找不到答案文件：%s' % args.answers)
    from qbank import exam_pool
    dry_run = bool(getattr(args, 'dry_run', False))
    out_dir = os.path.join(Q.path('exams'), exam_pool.safe_exam(args.exam))
    out = os.path.join(out_dir, '考卷.json')
    if os.path.exists(out) and not args.force:
        raise CliError(2, '已存在 %s，如需覆盖加 --force' % out)
    if not dry_run:
        os.makedirs(out_dir, exist_ok=True)
    temp = tempfile.TemporaryDirectory(prefix='qb-exam-docx-') if dry_run else None
    reader = DocxReader(args.paper)
    media = X.export_media(reader, temp.name if temp else out_dir, 'paper')
    paras = X.read_paras(reader)
    raw = X.segment_numbered(paras)
    answers = {}
    if args.answers:
        ar = DocxReader(args.answers)
        answers = X.answers_numbered(X.read_paras(ar))
    items, ole_items = [], []
    for it in raw:
        body = X.build_item(it['paras'])
        ans = X.parse_answer(answers[it['num']]) if it['num'] in answers else dict(answer=None, sub_answers={}, solution=None)
        # 题目段落内自带答案/解析
        if ans['answer'] is None and ans['solution'] is None:
            keep, tail = [], []
            for p in it['paras']:
                if tail or re.match(r'^\s*(【答案】|答案[:：]|【解析】|【详解】|解析[:：])', p.key):
                    tail.append(p)
                else:
                    keep.append(p)
            if tail:
                body = X.build_item(keep); ans = X.parse_answer(tail)
        sets = X.decide_sets([p.plain() for p in it['paras']])
        stem = X.render_paras(body['text'], media, sets) or {'plain': '', 'latex': ''}
        subparts = [dict(label=sp['label'], latex=(X.render_paras(sp['text'], media, sets) or {'latex': ''})['latex'], plain=(X.render_paras(sp['text'], media, sets) or {'plain': ''})['plain']) for sp in body['subparts']]
        options = [dict(label=l, **p.render(media, sets)) for l, p in body['options']]
        section = it.get('section') or {}
        itype = X.infer_type(stem['plain'], options, subparts, section)
        text_all = stem['plain'] + ' '.join(sp['plain'] for sp in subparts)
        topic = guess_topic(text_all, args.scope)
        has_ole = any(p.has_ole() for p in it['paras'])
        stem_tex = stem['latex']
        if options:
            stem_tex += r'\par\noindent ' + r'\quad '.join('%s. %s' % (o['label'], o['latex']) for o in options)
        for fig in body['figures']:
            path = media.get(fig.get('rid'))
            if path: stem_tex += r'\par\noindent\includegraphics[height=2.4cm]{%s}' % path
        qid = 'q%02d' % it['num']
        base_label = {'单选题': '单选', '多选题': '多选', '填空题': '填空', '解答题': '解答'}.get(itype, '') + '第 %d 题' % it['num']
        if subparts and itype == '解答题':
            for k, sp in enumerate(subparts, 1):
                n = re.sub(r'\D', '', sp['label']) or str(k)
                items.append(dict(id='%s-%s' % (qid, k), label=base_label + '第%s问' % sp['label'], type=itype, full=None, final=False, parent=qid, part_group=part_group(sp['label'], k), topic=topic['topic'] if topic else None, lesson_id=topic['lesson_id'] if topic else None,
                                  pitfalls=topic['pitfalls'] if topic else [], stem_latex=stem_tex, part_latex=sp['latex'],
                                  answer_latex=(ans['sub_answers'].get(sp['label']).render(media, sets)['latex'] if ans['sub_answers'].get(sp['label']) else None),
                                  solution_latex=ans['solution'].render(media, sets)['latex'] if ans['solution'] is not None else None, topic_by='rule' if topic else None, full_note='分值待填（栏目未给小问分值）'))
        else:
            items.append(dict(id=qid, label=base_label, type=itype, full=section.get('score'), final=False, topic=topic['topic'] if topic else None, lesson_id=topic['lesson_id'] if topic else None,
                              pitfalls=topic['pitfalls'] if topic else [], stem_latex=stem_tex, part_latex=None, parent=None,
                              answer_latex=ans['answer'].render(media, sets)['latex'] if ans['answer'] is not None else None,
                              solution_latex=ans['solution'].render(media, sets)['latex'] if ans['solution'] is not None else None, topic_by='rule' if topic else None,
                              full_note=None if section.get('score') else '分值待填'))
        if has_ole: ole_items.append(qid)
    items = exam_pool.normalize_exam_items(items)
    no_topic = [i['id'] for i in items if not i.get('topic') and not exam_pool.is_container(i)]
    todo = ['逐题核对 topic，或经 qb exam edit --unmatched 标未匹配；full、final（压轴）', '含 [公式] 的题需人工转录：%s' % ole_items if ole_items else '无 MathType 公式']
    tops = [i for i in items if not i.get('parent')]
    fulls = [i['full'] for i in tops]
    total = sum(fulls) if fulls and all(isinstance(f, (int, float)) for f in fulls) else None
    data = dict(schema='exam/v0.1', exam=args.exam, date=args.date, scope=args.scope, full_total=total, source='qb exam from-docx 由 %s 生成（草稿，待核对）' % os.path.basename(args.paper), items=items, todo=todo)
    archived = []
    if getattr(args, 'archive_original', False):
        # 先查原件根里有没有同名不同内容的文件，预演就报出来，免得写完考卷才发现归档失败。
        archived = exam_pool.archive_original(args.exam, [args.paper, args.answers], dry_run=True)
    if dry_run:
        temp.cleanup()
    else:
        json.dump(data, open(out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        if getattr(args, 'archive_original', False):
            archived = exam_pool.archive_original(args.exam, [args.paper, args.answers])
    OUT.out('%s考卷草稿：%d 条（含小问）→ %s；含 MathType 公式的题：%s；无探究点猜测的题：%s' % ('（dry-run）' if dry_run else '', len(items), out, ole_items or '无', no_topic or '无'))
    return {'exam': args.exam, 'out': out, 'items': len(items), 'full_total': total, 'ole_items': ole_items, 'no_topic': no_topic, 'todo': todo,
            'archived': archived, 'dry_run': dry_run,
            'preview': [{k: i.get(k) for k in ('id', 'label', 'type', 'full', 'lesson_id', 'topic', 'topic_by', 'stem_latex', 'part_latex', 'answer_latex', 'solution_latex')} for i in items]}
