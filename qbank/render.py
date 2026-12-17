"""render.py — 学生练习版 / 教师解析版的 LaTeX 拼装与编译（原 iCloud 工具/analysis.py 的 render 部分）。

    python3 qb render --exam 周考02 [--version student|teacher|both] [--students 学号...] [--register] [--dry-run]

学生版必须整整 pages_required 页：先缩留白，仍不行再去掉优先级最低的同类题；教师版不删内容，逐级紧缩，超过 teacher_pages_max 判失败。
渲染通过后 --register 把选中的题写入档案 received。任何一份失败返回码 1；--dry-run 仅预检范围与引用，不编译或写业务文件。
"""
import collections, glob, json, os, re, shutil

from qbank import bank as Q
from qbank.analysis import esc, exam_dir, load_exam, register_received, selection_scope, text_math, vocab_topic
from qbank.compile import compile_tex
from qbank.envelope import CliError, OUT
from qbank.source import atomic_json


def _require_current(iid):
    """Recheck the bank state on every render; selection JSON is not a cache."""
    Q.require_active(iid)
    item, _ = Q.get_item(iid)
    if item is None:
        raise CliError(2, '选题结果引用了不存在的题目 ID：%s' % iid)
    if not Q.usable(iid):
        raise CliError(2, '选题结果引用了当前不可用的题目 ID：%s；请重新 qb select' % iid)


def exam_item_tex(exam, ids, mode, number, scale, improvement=None, compact=0):
    """渲染同一原卷大题下的若干小问（或单题）。"""
    first = exam['_by_id'][ids[0]]
    parent_label = re.sub(r'第\(\d\)问$', '', first['label'])
    subs = [exam['_by_id'][i] for i in ids]
    if len(ids) > 1:
        label = parent_label + '第' + ''.join('(%s)' % i.split('-')[1] for i in ids) + '问'
    else:
        label = first['label']
    label += ' · %d分' % sum(s['full'] or 0 for s in subs)
    tex = r'\noindent\textbf{%d.（%s）} %s' % (number, label, first['stem_latex'])
    tex += Q.list_tex(('(%s)' % s['id'].rsplit('-', 1)[-1], re.sub(r'^\s*[（(]%s[)）]\s*' % re.escape(s['id'].rsplit('-', 1)[-1]), '', s['part_latex']))
                      for s in subs if s.get('part_latex'))
    if mode == 'student':
        space = sum(Q.config()['layout']['space_by_type_cm'].get(s['type'] or '解答题', 2.5) for s in subs) * scale
        tex += r'\par\qspace{%.2fcm}' % space
    else:
        for field, title in [('answer_latex', '答案'), ('solution_latex', '规范解答')]:
            groups = collections.OrderedDict()
            for s in subs:
                value = s.get(field) or ('原书未给出。' if field == 'solution_latex' else '')
                if value:
                    groups.setdefault(value, []).append(s)
            pieces = []
            for value, parts in groups.items():
                prefix = '、'.join('(%s)' % s['id'].rsplit('-', 1)[-1] for s in parts) if len(subs) > 1 and (len(groups) > 1 or len(parts) < len(subs)) else ''
                pieces.append((prefix, value))
            if pieces:
                body = Q.list_tex(pieces) if any(prefix for prefix, _ in pieces) else pieces[0][1]
                tex += r'\par\noindent\textbf{【%s】} ' % title + (r'{\small %s}' % body if compact and field == 'solution_latex' else body)
        if improvement:
            tex += r'\par\noindent\textbf{【如何改进】} %s' % improvement
    return tex + '\n'


def _improvement(target):
    v = vocab_topic(target['topic'], target.get('lesson_id')) if target['topic'] else None
    methods = '；'.join(v['methods'][:2]) if v and v.get('methods') else ''
    return text_math(methods.rstrip('。；') + '。' if methods else
                     '先列出已知条件与所求，再写出关键推理，最后检查条件与结论。')


def build_sheet(sel, exam, version, scale=1.0, compact=0, drop=0, out_dir=None):
    cfg = Q.config()
    tpl = open(os.path.join(Q.path('templates'), '学生练习版.tex' if version == 'student' else '教师解析版.tex'), encoding='utf-8').read()
    mode = version
    rows, improvement_by_item = [], {}
    for t in sel['targets']:
        improvement = _improvement(t)
        labels = '、'.join(dict.fromkeys(re.sub(r'第\(\d\)问$', '', exam['_by_id'][i]['label']) + ('(%s)' % i.split('-')[1] if '-' in i else '') for i in t['items']))
        rows.append(r'%s & %s & %s \\' % (esc(t['topic'] or '综合'), labels, improvement))
        for i in t['items']:
            improvement_by_item[i] = improvement
    note = '共 %d 项改进建议。先独立重做原题，再完成第三部分同类题，并检查关键步骤。' % len(sel['targets'])
    # 原卷题：同一大题的小问合并
    groups = collections.OrderedDict()
    for f in sel['front']:
        e = exam['_by_id'][f['item']]
        groups.setdefault(e.get('parent') or e['id'], []).append(f['item'])
    front_tex, n = [], 0
    for key, ids in groups.items():
        n += 1
        advice = ' '.join(dict.fromkeys(improvement_by_item[i] for i in ids)) if version == 'teacher' else None
        front_tex.append(exam_item_tex(exam, ids, mode, n, scale, advice, compact))
    back = sel['back'][:len(sel['back']) - drop] if drop else sel['back']
    back_tex = []
    for k, b in enumerate(back, 1):
        it, _ = Q.get_item(b['id'])
        if not it:
            raise CliError(2, '选题结果引用了不存在的题目 ID：%s' % b['id'])
        _require_current(b['id'])
        label = '同类题 %d · 对应第 %d 点 · %s' % (k, b['target'], '母题' if b['role'] == 'mother' else '巩固题')
        tex = Q.render_item(it, mode=mode, label=label, sub=b.get('sub'), space_cm=Q.default_space(it) * scale if mode == 'student' else None)
        if version == 'teacher' and compact:
            tex = re.sub(r'\\textbf\{【规范解答】\} (.*)$', lambda m: r'\textbf{【规范解答】} {\small %s}' % m.group(1), tex, flags=re.S)
        back_tex.append(tex)
    graphics = Q.graphics_path_for(out_dir) + '{%s/}' % os.path.relpath(os.path.realpath(exam_dir(exam['exam'])), os.path.realpath(out_dir or '.')).replace(os.sep, '/')
    body = tpl.replace('__GRAPHICS_PATH__', graphics).replace('__GRADE__', cfg['grade_label']).replace('__EXAM_NAME__', exam['exam']) \
        .replace('__NAME__', sel['name']).replace('__CLASS__', sel['klass']).replace('__SCORE__', str(sel['score'])) \
        .replace('__DIAGNOSTIC_ROWS__', '\n\\midrule\n'.join(rows)).replace('__DIAGNOSTIC_NOTE__', note) \
        .replace('__EXAM_PROBLEMS__', '\n\\vspace{0.3em}\n'.join(front_tex)).replace('__PRACTICE_PROBLEMS__', '\n\\vspace{0.4em}\n'.join(back_tex))
    if compact >= 2:
        body = body.replace(r'\linespread{1.13}', r'\linespread{1.02}').replace(r'\begin{document}', r'\begin{document}\zihao{-5}')
    if compact >= 3:
        body = body.replace(r'\begin{document}\zihao{-5}', r'\begin{document}\zihao{6}').replace('top=1.6cm,bottom=1.6cm', 'top=1.2cm,bottom=1.2cm').replace(r'\vspace{0.3em}', '').replace(r'\vspace{0.4em}', '')
    from qbank.docx_math import sym
    return re.sub(r'[①-⑳]', lambda m: sym(m.group()), body)


def cmd_render(args):
    if getattr(args, 'register', False) and args.version == 'teacher':
        raise CliError(2, '--register 必须同时生成学生版 PDF')
    exam = load_exam(args.exam)
    sel_dir = os.path.join(Q.path('profiles'), args.exam, '选题')
    paths = sorted(glob.glob(os.path.join(sel_dir, '*.json')))
    if not paths:
        raise CliError(2, '没有选题结果：%s（先 qb select）' % sel_dir)
    versions = ['student', 'teacher'] if args.version == 'both' else [args.version]
    scope = selection_scope(args.exam)
    selections = []
    for sp in paths:
        sel = json.load(open(sp, encoding='utf-8'))
        if scope is not None and (sel['sno'] or sel['name']) not in scope:
            continue
        if args.students and sel['sno'] not in args.students and sel['name'] not in args.students:
            continue
        selections.append((sp, sel))
    if not selections:
        raise CliError(2, '没有匹配的学生选题结果：%s' % (args.students or args.exam))
    selected = {s['sno'] or s['name'] for _, s in selections}
    if args.students:
        matched = {value for _, s in selections for value in (s['sno'], s['name'])}
        missing = sorted(set(args.students) - matched)
    else:
        missing = sorted(scope - selected) if scope is not None else []
    if missing:
        raise CliError(2, '%s：%s' % ('显式指定的学生没有匹配选题结果' if args.students else '选题范围内缺少学生选题结果', missing))
    if len(selected) != len(selections):
        raise CliError(2, '同一学生存在重复选题结果')
    if len({s['name'] for _, s in selections}) != len(selections):
        raise CliError(2, '选题学生姓名重复，无法逐人生成按姓名命名的 PDF')
    refs = [b['id'] for _, sel in selections for b in sel['back']]
    for iid in dict.fromkeys(refs):
        _require_current(iid)
    if getattr(args, 'dry_run', False):
        OUT.out('（dry-run）渲染预检通过：%d 人；版本 %s；题库引用 %d 条均当前可用' % (len(selections), versions, len(refs)))
        OUT.warn('dry-run 未编译 PDF，题面、规范解答与实际样稿仍需核验')
        return {'exam': args.exam, 'dry_run': True, 'count': len(selections), 'versions': versions,
                'refs': {'count': len(refs), 'unique': len(set(refs)), 'ready': True}, 'registered': None}
    Q.xelatex()   # 环境缺失时尽早返回码 3
    out_dir = os.path.join(Q.path('profiles'), args.exam, '输出'); os.makedirs(out_dir, exist_ok=True)
    arch = os.path.join(out_dir, '归档'); os.makedirs(arch, exist_ok=True)
    vname = {'student': '学生练习版', 'teacher': '教师解析版'}
    steps = Q.config()['layout']['shrink_steps']
    results = []
    for sp, sel in selections:
        attempt_log, need = [], Q.config()['layout']['pages_required']
        tex_of = lambda v: os.path.join(out_dir, '%s试卷分析_%s_%s.tex' % (args.exam, sel['name'], vname[v]))
        # 学生版：必须整整 2 页——先缩留白，仍不行再去掉优先级最低的同类题
        student_fit, drop = None, 0
        if 'student' in versions:
            sel.pop('back_rendered', None)
            sel.pop('layout_note', None)
            atomic_json(sp, sel)
            for drop in range(0, len(sel['back']) + 1):
                for scale in steps:
                    open(tex_of('student'), 'w', encoding='utf-8').write(build_sheet(sel, exam, 'student', scale, 0, drop, out_dir))
                    pages, errs = compile_tex(tex_of('student'))
                    attempt_log.append('学生版 drop=%d scale=%.2f → %s页 %s' % (drop, scale, pages, errs or ''))
                    if pages == need:
                        student_fit = (scale, 0); break
                if student_fit:
                    break
        # 教师版：不删内容，逐级紧缩；2 页为佳，最多接受 teacher_pages_max 页并标记
        teacher_fit, teacher_pages = None, None
        if 'teacher' in versions:
            best = None
            for compact in (0, 1, 2, 3):
                open(tex_of('teacher'), 'w', encoding='utf-8').write(build_sheet(sel, exam, 'teacher', 1.0, compact, 0, out_dir))
                pages, errs = compile_tex(tex_of('teacher'))
                attempt_log.append('教师版 compact=%d → %s页 %s' % (compact, pages, errs or ''))
                if pages and (best is None or pages < best[0]):
                    best = (pages, compact)
                if pages == need:
                    break
            if best:
                teacher_pages, teacher_fit = best[0], (1.0, best[1])
        ok_all = (bool(student_fit) if 'student' in versions else True) and (teacher_fit is not None and teacher_pages <= Q.config()['layout'].get('teacher_pages_max', 4) if 'teacher' in versions else True)
        for v in versions:
            fit = student_fit if v == 'student' else teacher_fit
            if ok_all and fit:
                open(tex_of(v), 'w', encoding='utf-8').write(build_sheet(sel, exam, v, fit[0], fit[1], drop if v == 'student' else 0, out_dir))
                pages, errs = compile_tex(tex_of(v))
                valid = pages == need if v == 'student' else pages is not None and pages <= Q.config()['layout'].get('teacher_pages_max', 4)
                if not valid:
                    ok_all = False
                    if v == 'student':
                        student_fit = None
                    else:
                        teacher_fit, teacher_pages = None, pages
                    attempt_log.append('%s 最终编译失败：%s页 %s' % (vname[v], pages, errs or ''))
                else:
                    shutil.move(tex_of(v), os.path.join(arch, os.path.basename(tex_of(v))))
            for ext in ('.aux', '.log', '.out'):
                try: os.remove(tex_of(v)[:-4] + ext)
                except OSError: pass
        results.append(dict(name=sel['name'], sno=sel['sno'], ok=ok_all, dropped=drop if ok_all else None, student_fit=student_fit, teacher_fit=teacher_fit, teacher_pages=teacher_pages, back_kept=len(sel['back']) - (drop if ok_all else 0), errors=attempt_log[-6:] if not ok_all else []))
        if ok_all and 'student' in versions:
            sel['back_rendered'] = sel['back'][:len(sel['back']) - drop]
            sel['layout_note'] = ('版面不足，去掉了优先级最低的 %d 道同类题；' % drop if drop else '') + ('教师版 %d 页' % teacher_pages if teacher_pages else '')
            atomic_json(sp, sel)
        flag = '✅' if ok_all and (teacher_pages in (None, need)) else '⚠️' if ok_all else '❌'
        OUT.out('%s %s：学生版 %s%s；教师版 %s' % (flag, sel['name'], ('2 页' if student_fit else '未能压到 2 页') if 'student' in versions else '未生成', '（去掉 %d 道同类题）' % drop if drop else '', ('%d 页' % teacher_pages) if teacher_pages else ('编译失败' if 'teacher' in versions else '未生成')))
        if not ok_all:
            OUT.out('\n'.join('   ' + l for l in attempt_log[-6:]))
    json.dump(results, open(os.path.join(out_dir, '渲染结果.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    bad = [r['name'] for r in results if not r['ok']]
    over = [r['name'] for r in results if r['ok'] and r.get('teacher_pages') and r['teacher_pages'] != Q.config()['layout']['pages_required']]
    OUT.out('渲染完成：%d 份；学生版全部 2 页 %s；教师版超过 2 页 %d 份 %s；失败 %d 份 %s' % (len(results), ('是' if not bad else '否') if 'student' in versions else '未生成', len(over), over or '', len(bad), bad or ''))
    data = {'exam': args.exam, 'count': len(results), 'results': results, 'bad': bad, 'over': over, 'out_dir': out_dir, 'registered': None}
    if bad:
        raise CliError(1, '渲染失败：%s' % bad, data)
    if getattr(args, 'register', False):
        data['registered'] = register_received(args.exam, {r['sno'] or r['name'] for r in results})
        OUT.out('已登记为已发题：%d 条' % data['registered'])
    return data
