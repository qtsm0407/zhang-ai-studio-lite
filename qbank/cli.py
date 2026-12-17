"""cli.py — qb 唯一入口的参数解析、分发、信封与操作日志。

    python3 qb <组> <命令> [参数] [--json] [--dry-run]

组：bank / ingest / source / classify / exam / student / sheet / select / render / check / report / doctor / log
--json 输出信封 {"ok","data","warnings","errors","log_id"}；返回码 0 成功 / 1 校验未通过 / 2 输入错误 / 3 环境问题。
每次调用追加一行到 日志/操作日志.jsonl（log 命令除外）。
"""
import argparse, datetime, json, os, sys, time, traceback

from qbank import envelope as E
from qbank.envelope import CliError, OUT


def _leaf(sub, name, f, help=None, dry_run=False):
    p = sub.add_parser(name, help=help, description=help)
    p.set_defaults(f=f, cmd=name)
    if dry_run:
        p.add_argument('--dry-run', action='store_true', help='只校验/统计，不写文件')
    return p


def cmd_select_with_metadata(args):
    """qb select 成功后记录题池指纹到 选题元数据.json（§4.3 出卷过期提示的数据源；缺题池不写）。"""
    from qbank import analysis, exam_pool
    result = analysis.cmd_select(args)
    try:
        exam_pool.record_selection_metadata(args.exam)
    except CliError as e:
        OUT.warn('选题元数据未写入：%s' % e.message)
    return result


def cmd_exam_feedback(args):
    """公开反馈读取；批量写入只允许教师理由，身份不从输入文件取。"""
    from qbank import exam_feedback as F
    if not args.batch:
        result = F.list_feedback(exam=args.exam, state=args.state, limit=args.limit, offset=args.offset)
    else:
        if not args.exam:
            raise CliError(2, '--batch 需要 --exam')
        try:
            with open(args.batch, encoding='utf-8') as stream:
                spec = json.load(stream)
        except (OSError, ValueError) as exc:
            raise CliError(2, '无法读取反馈批量文件：%s' % exc) from None
        updates = spec.get('updates') if isinstance(spec, dict) else None
        fields = {'id', 'action', 'expected_revision', 'teacher_reason'}
        if (not isinstance(spec, dict) or set(spec) != {'updates'} or not isinstance(updates, list)
                or not 1 <= len(updates) <= 200 or any(not isinstance(row, dict) or set(row) != fields
                                                     or row.get('action') != 'reason' for row in updates)):
            raise CliError(2, '反馈批量文件须含 1–200 条 updates，只能写 id/action=reason/expected_revision/teacher_reason')
        result = F.update_feedback(args.exam, updates, writer='teacher', dry_run=args.dry_run)
    OUT.out(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def build_parser():
    from qbank import analysis, bank_cmd, classify, dedupe, doctor, exam_docx, exam_pool, exam_pool_add, exam_scores, extract_quanpin, extract_zxxk, formula_audit, ingest, ingest_batch, log, pptx_list, archive, render, sheets, source, students, workstation_import
    ap = argparse.ArgumentParser(prog='qb', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--json', action='store_true', help='输出 JSON 信封')
    top = ap.add_subparsers(dest='group', required=True, metavar='<组>')

    # bank
    g = top.add_parser('bank', help='题库查询与导出'); gs = g.add_subparsers(dest='cmd', required=True, metavar='<命令>')
    _leaf(gs, 'stats', bank_cmd.cmd_stats, '题库总览')
    p = _leaf(gs, 'lessons', bank_cmd.cmd_lessons, '课时列表'); p.add_argument('--chapter', type=int)
    p = _leaf(gs, 'search', bank_cmd.cmd_search, '按条件检索题目')
    p.add_argument('--chapter', type=int, nargs='*'); p.add_argument('--section'); p.add_argument('--lesson', type=int); p.add_argument('--type'); p.add_argument('--difficulty')
    p.add_argument('--module', help='精确匹配工作站分类模块'); p.add_argument('--knowledge', help='精确匹配一个已有知识点')
    p.add_argument('--topic'); p.add_argument('--keyword'); p.add_argument('--prefix', nargs='*'); p.add_argument('--set', nargs='+', help='只看这些题组（bank lessons 的 file_id，如 lx-gd03）')
    p.add_argument('--usable', action='store_true'); p.add_argument('--limit', type=int, default=200)
    p = _leaf(gs, 'show', bank_cmd.cmd_show, '查看题目'); p.add_argument('ids', nargs='+')
    for name, help_text in (('delete', '可恢复删除单题（保留原件及历史）'), ('restore', '恢复已删除题目')):
        p = _leaf(gs, name, bank_cmd.cmd_deleted, help_text, dry_run=True); p.add_argument('id')
    _leaf(gs, 'trash', bank_cmd.cmd_trash, '查看已删除题目')
    p = _leaf(gs, 'tex', bank_cmd.cmd_tex, '批量输出题目 LaTeX；--json 附题图 media 与主题依赖 assets 清单'); p.add_argument('refs', nargs='+', help='一个或多个题号，可用 <id>:(2) 只取指定小问'); p.add_argument('--mode', default='student', choices=['student', 'teacher', 'bare'])
    p.add_argument('--numbered', action='store_true'); p.add_argument('--source', action='store_true', help='题后括注出处'); p.add_argument('--standalone', action='store_true', help='输出可直接编译的完整文档'); p.add_argument('--out')
    p.add_argument('--template', help='LaTeX 主题 id（主题库/LaTeX/<id>）：输出完整文档；--standalone 默认 dailytest3')
    p.add_argument('--title', help='文档标题（与 --template 或 --standalone 一起用，不超过 40 字）'); p.add_argument('--subtitle', help='副标题，如考试范围与时间（不超过 60 字）')
    p.add_argument('--strip-origin', action='store_true', help='去掉题干与小问里的原题出处（如“（2026·高一·北京·期中）”），与 --source 互斥')
    p.add_argument('--manifest', help='正式重导前读取并重核导出清单（active/usable 与正文哈希）')
    p.add_argument('--manifest-out', help='把本次题目、状态、题图与正文哈希写入导出清单')
    p = _leaf(gs, 'wrap', bank_cmd.cmd_wrap, '为已编排的正文套 LaTeX 主题；提供 --manifest 时重核题目状态')
    p.add_argument('body', help='UTF-8 正文片段文件，不能含导言区或 document 环境；- 表示标准输入')
    p.add_argument('--template', default='dailytest3', help='LaTeX 主题 id，默认 dailytest3；试卷分析集中总集用 exam-analysis')
    p.add_argument('--mode', default='student', choices=['student', 'teacher', 'bare'], help='仅控制主题版式与版本标识，不增删正文答案')
    p.add_argument('--title', help='文档标题（不超过 40 字）'); p.add_argument('--subtitle', help='副标题（不超过 60 字）')
    p.add_argument('--out', help='完整文档输出文件；须与正文源文件不同，题图相对该文件所在目录')
    p.add_argument('--manifest', help='正式重导必填：含 refs、内容核验和状态快照的导出清单')
    p.add_argument('--manifest-out', help='写入本次封装正文的导出清单（含正文哈希）')
    _leaf(gs, 'themes', bank_cmd.cmd_themes, '列出 LaTeX 主题（选题篮导出用）')
    p = _leaf(gs, 'validate', bank_cmd.cmd_validate, '核对 ID 是否存在、是否可用'); p.add_argument('ids', nargs='+')
    p = _leaf(gs, 'export', bank_cmd.cmd_export, '导出课时 .tex 片段与分章 PDF'); p.add_argument('--chapters', type=int, nargs='*'); p.add_argument('--external', action='store_true', help='同时导出外部题源分册'); p.add_argument('--pdf', action='store_true')
    p = _leaf(gs, 'dedupe', dedupe.cmd_dedupe, '报告重复题；--apply 仅标记精确同题', dry_run=True); dedupe.add_args(p)
    _leaf(gs, 'reindex', bank_cmd.cmd_reindex, '按题库文件重建 index.json 与待修清单', dry_run=True)

    # ingest
    g = top.add_parser('ingest', help='题目入库（原件在 originals_root）'); gs = g.add_subparsers(dest='cmd', required=True, metavar='<命令>')
    p = _leaf(gs, 'quanpin', extract_quanpin.run, '从全品 Word 抽取'); extract_quanpin.add_args(p)
    p = _leaf(gs, 'zxxk', extract_zxxk.run, '从学科网 Word 抽取（--dry-run 只预演）'); extract_zxxk.add_args(p)
    p = _leaf(gs, 'remove', extract_zxxk.cmd_remove, '退回一份学科网文档（删题库文件与题图、清单标记跳过）', dry_run=True)
    p.add_argument('--code', required=True); p.add_argument('--force', action='store_true', help='题目被引用时仍退回（先看预演）')
    p = _leaf(gs, 'pptx', pptx_list.cmd_list, 'PPT 课件：--list 列出带题的页供勾选（只读，不入库）'); pptx_list.add_args(p)
    p = _leaf(gs, 'batch', ingest_batch.run, '学科网资料批量入库：解压、体检、分类、登记、预演（默认）或 --apply 写入'); ingest_batch.add_args(p)
    p = _leaf(gs, 'audit-formulas', formula_audit.cmd_audit, 'MathType 公式对照页：Word 预览图 ↔ 转出的 LaTeX（PDF，只写 scratch）'); formula_audit.add_args(p)
    p = _leaf(gs, 'workstation', workstation_import.run, '从工作站 SQLite 导入 gz- 题', dry_run=True); workstation_import.add_args(p)
    for name, handler, description in (
            ('tex', ingest.cmd_tex, 'LaTeX qitem 直通入库'),
            ('zip', ingest.cmd_zip, '导入 question-bank-agent/v1 ZIP'),
            ('draft', ingest.cmd_draft, 'Word 转段落台账'),
            ('commit', ingest.cmd_commit, '校验段落归属决定后入库'),
            ('export-tex', ingest.cmd_export_tex, '导出 qitem LaTeX 原文')):
        p = _leaf(gs, name, handler, description, dry_run=True); ingest.add_args(p, name)

    # source
    g = top.add_parser('source', help='题目来源'); gs = g.add_subparsers(dest='cmd', required=True, metavar='<命令>')
    p = _leaf(gs, 'show', source.cmd_show, '查看来源与级别'); p.add_argument('ids', nargs='+')
    _leaf(gs, 'stats', source.cmd_stats, '来源级别统计')
    p = _leaf(gs, 'fix', source.cmd_fix, '核验并补充原件及位置', dry_run=True); source.add_fix_args(p)
    p = _leaf(gs, 'match', source.cmd_match, '匹配工作站题与原书题并报告重复', dry_run=True); source.add_match_args(p)

    # classify
    g = top.add_parser('classify', help='分类标注'); gs = g.add_subparsers(dest='cmd', required=True, metavar='<命令>')
    p = _leaf(gs, 'rule', classify.cmd_rule, '词表正则标注探究点 → 主题标注.json', dry_run=True); p.add_argument('--report', action='store_true', help='只打印覆盖率，不写文件')
    vocab = gs.add_parser('vocab', help='五章探究点词表').add_subparsers(dest='vocab_cmd', required=True)
    _leaf(vocab, 'build', classify.cmd_vocab_build, '从导学案生成词表并保留已有人工补充', dry_run=True)
    _leaf(vocab, 'validate', classify.cmd_vocab_validate, '核对词表与正则')
    p = _leaf(gs, 'auto', classify.cmd_auto, '规则与相似度标注，金标准通过后写入', dry_run=True)
    p.add_argument('--chapters', type=int, nargs='+'); p.add_argument('--force', action='store_true', help='明确忽略金标准门槛（仍报告真实分数）')
    p = _leaf(gs, 'propose', classify.cmd_propose, '打包待判题与候选探究点', dry_run=True)
    p.add_argument('--pending', action='store_true'); p.add_argument('--limit', type=int); p.add_argument('--out', required=True); p.add_argument('--chapters', type=int, nargs='+')
    p.add_argument('--ids', nargs='+', help='只打包指定题库 ID（重评估/分片用）')
    p = _leaf(gs, 'queue', classify.cmd_queue, '只读标签列表：AI 标注、未标注题及候选探究点')
    p.add_argument('--chapters', type=int, nargs='+', help='只看这些章，等同 --books dx:N 简写')
    p.add_argument('--books', nargs='+', help='按书与章过滤标签，如 dx:1 b2:6 xb1:2 gz（gz=无任何候选课时的工作站题）')
    p.add_argument('--prefix', nargs='+', help='只看这些来源前缀，如 gz')
    p.add_argument('--ids', nargs='+', help='精确读取题库 ID，附完整词表供修改标签')
    p.add_argument('--include-confirmed', action='store_true', help='同时列出教师修改与指定 ID 的原书标签'); p.add_argument('--limit', type=int)
    p = _leaf(gs, 'commit', classify.cmd_commit, '校验 agent 分类决定后写入', dry_run=True); p.add_argument('file')
    p = _leaf(gs, 'review', classify.cmd_review, '导出标签表或导入教师修改', dry_run=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--export'); mode.add_argument('--import', dest='import_file')
    p.add_argument('--chapters', type=int, nargs='+'); p.add_argument('--only-unconfirmed', action='store_true')
    p = _leaf(gs, 'subs', classify.cmd_subs, '探究点二级小标签词表：--list 查看，--add/--remove 增删，--rename 改名并迁移存量标注，--import JSON 批量新增（首次写升级词表到 v0.3）', dry_run=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--list', dest='list_mode', action='store_true', help='列出小标签词表（配合 --lesson-id 与位置参数 topic 过滤）')
    mode.add_argument('--add', nargs='+', metavar=('LESSON_ID', 'TOPIC'), help='<lesson_id> <topic> <sub>…：新增小标签（已存在幂等跳过）')
    mode.add_argument('--remove', nargs='+', metavar=('LESSON_ID', 'TOPIC'), help='<lesson_id> <topic> <sub>…：移除小标签（有存量引用默认拒绝，--prune 同步摘除）')
    mode.add_argument('--rename', nargs=4, metavar=('LESSON_ID', 'TOPIC'), help='<lesson_id> <topic> <旧名> <新名>：改名并迁移存量标注引用')
    mode.add_argument('--import', dest='import_file', metavar='FILE', help='{"items":[{lesson_id, topic, subs[]}]} 批量新增：整批校验、原子写，--dry-run 先看 diff 不落盘')
    p.add_argument('--lesson-id', help='--list 时按课时过滤，如 dx-2.2-1')
    p.add_argument('filters', nargs='*', help='--list 时按探究点名过滤')
    p.add_argument('--prune', action='store_true', help='--remove 时同步从存量标注摘除这些小标签')
    p = _leaf(gs, 'topic-add', classify.cmd_topic_add, '新增探究点词表项（只改词表，不给题目打标签）', dry_run=True)
    p.add_argument('lesson_id', help='课时或自定义分类 ID；综合分类固定使用 cx-comprehensive')
    p.add_argument('topic', help='新探究点名称')
    p.add_argument('--by', choices=['agent', 'teacher'], default='agent', help='创建来源；教师可在已有课时或综合分类下新增')
    p.add_argument('--summary', default='')
    p.add_argument('--section', default='')
    p.add_argument('--lesson', type=int)
    p.add_argument('--method', dest='methods', action='append', default=[])
    p.add_argument('--pattern', dest='patterns', action='append', default=[])
    p.add_argument('--pitfall', dest='pitfalls', action='append', default=[])
    p.add_argument('--sub', dest='subs', action='append', default=[])
    p.add_argument('--reason', default='')
    p = _leaf(gs, 'gold', classify.cmd_gold, '验收集抽样、生成与留一验证（门槛看正文课精确率）', dry_run=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--sample', action='store_true', help='随机抽练习题作验收集候选（只存 ID）')
    mode.add_argument('--build', action='store_true', help='候选全部经教师确认后生成验收集')
    mode.add_argument('--eval', action='store_true')
    p.add_argument('--n', type=int); p.add_argument('--chapters', type=int, nargs='+')
    p.add_argument('--set', choices=['accept', 'dev'], default='accept', help='评测验收集（默认）或开发集')
    _leaf(gs, 'map', classify.cmd_map, '补全探究点到知识点的映射草稿', dry_run=True)
    p = _leaf(gs, 'report', classify.cmd_report, '覆盖率、置信度与缺题报告'); p.add_argument('--chapters', type=int, nargs='+')

    # exam
    g = top.add_parser('exam', help='考卷登记'); gs = g.add_subparsers(dest='cmd', required=True, metavar='<命令>')
    p = _leaf(gs, 'from-docx', exam_docx.run, '考卷 Word → 考卷.json 草稿', dry_run=True); exam_docx.add_args(p)
    p = _leaf(gs, 'from-tex', ingest.cmd_exam_tex, 'qitem LaTeX → 考卷.json', dry_run=True); ingest.add_args(p, 'from-tex')
    p = _leaf(gs, 'from-zip', ingest.cmd_exam_zip, 'OCR 题包 ZIP → 考卷.json 草稿', dry_run=True); ingest.add_args(p, 'from-zip')
    p = _leaf(gs, 'migrate', exam_pool.cmd_migrate, '补齐总题容器与顶层小问键（旧考卷兼容迁移）', dry_run=True); p.add_argument('--exam', required=True)
    p = _leaf(gs, 'list', exam_pool.cmd_list, '考次与进度'); exam_pool.add_args(p, 'list')
    p = _leaf(gs, 'show', exam_pool.cmd_show, '试卷题、评分卡、题池与匿名统计'); exam_pool.add_args(p, 'show')
    p = _leaf(gs, 'edit', exam_pool.cmd_edit, '逐题改探究点、分值、压轴、预估难度、答案', dry_run=True); exam_pool.add_args(p, 'edit')
    p = _leaf(gs, 'pool', exam_pool.cmd_pool, '建同类题池并发布公开导出', dry_run=True); exam_pool.add_args(p, 'pool')
    _leaf(gs, 'pool-all', exam_pool.cmd_pool_all, '重建所有已有考次的同类题池', dry_run=True)
    p = _leaf(gs, 'decide', exam_pool.cmd_decide, '题池确认 / 排除 / 打星 / 挂载；--batch 批量契约（网页调用）', dry_run=True); exam_pool.add_args(p, 'decide')
    p = _leaf(gs, 'feedback', cmd_exam_feedback, '读取公开反馈；--batch 批量保存教师理由', dry_run=True)
    p.add_argument('--exam'); p.add_argument('--state', choices=['open', 'all', 'awaiting_reason', 'pending', 'done'], default='open')
    p.add_argument('--limit', type=int, default=20); p.add_argument('--offset', type=int, default=0); p.add_argument('--batch')
    p = _leaf(gs, 'pool-add', exam_pool_add.cmd_pool_add, '教师录入新题入库并挂载题池；解答只能来自参考答案或本人解答，留空渲染“原书未给出。”', dry_run=True); exam_pool_add.add_args(p)

    # student
    g = top.add_parser('student', help='学生档案'); gs = g.add_subparsers(dest='cmd', required=True, metavar='<命令>')
    p = _leaf(gs, 'ingest', analysis.cmd_ingest, '成绩与错因.csv → 学生档案', dry_run=True); p.add_argument('--exam', required=True)
    p = _leaf(gs, 'redo', analysis.cmd_redo, '录入重做结果', dry_run=True); p.add_argument('--exam', required=True); p.add_argument('--file', required=True)
    p = _leaf(gs, 'scores', exam_scores.cmd_scores, '小题分表 → 得分表、成绩与错因.csv 与匿名班级统计', dry_run=True); p.add_argument('--exam', required=True); p.add_argument('--file', required=True)
    _leaf(gs, 'ids', students.cmd_ids, '按桌面花名册生成/更新匿名编号（名册映射.json，只在本机）', dry_run=True)
    p = _leaf(gs, 'sheet-scores', archive.cmd_sheet_scores, '原卷识读结果 → 考卷/<考次>/原卷识读.json（机器识读，待核对）', dry_run=True); p.add_argument('--exam', required=True)
    p = _leaf(gs, 'build', archive.cmd_build, '各考次算能力难度 L、误差与进步 → 本机档案 growth 段与去标识导出', dry_run=True); p.add_argument('--exams', nargs='*')
    p = _leaf(gs, 'progress', archive.cmd_progress, '本机查看进步表（含姓名，只在本机）'); p.add_argument('--class', dest='klass')

    # sheet（答题卡仓库）
    g = top.add_parser('sheet', help='答题卡仓库'); gs = g.add_subparsers(dest='cmd', required=True, metavar='<命令>')
    p = _leaf(gs, 'ingest', sheets.cmd_ingest, '答题卡图片/PDF → 原件、每人一份、遮挡版与清单', dry_run=True); p.add_argument('--exam', required=True); p.add_argument('--dir', required=True)
    p.add_argument('--class', dest='klass', help='文件夹对应的班级（姓名同名时用来区分）'); p.add_argument('--template', help='遮挡模板名，默认 配置.json sheets.default_template')
    p = _leaf(gs, 'check', sheets.cmd_check, '核对清单与哈希，生成遮挡核对页'); p.add_argument('--exam', required=True)
    p = _leaf(gs, 'crops', sheets.cmd_crops, '识读拼图（选择题区放大 + 遮挡全卷，只用匿名编号）'); p.add_argument('--exam', required=True)

    # 单命令组
    p = _leaf(top, 'select', cmd_select_with_metadata, '为每位学生选题'); p.add_argument('--exam', required=True); p.add_argument('--class', dest='klass'); p.add_argument('--students', nargs='*')
    p = _leaf(top, 'render', render.cmd_render, '生成学生练习版 / 教师解析版 PDF', dry_run=True); p.add_argument('--exam', required=True)
    p.add_argument('--version', default='student', choices=['student', 'teacher', 'both'], help='默认只生成学生版；教师版仅在明确指定时生成'); p.add_argument('--students', nargs='*'); p.add_argument('--register', action='store_true', help='渲染通过后把选中的题写入档案 received')
    p = _leaf(top, 'check', analysis.cmd_check, '核对选题与 PDF；不通过返回码 1'); p.add_argument('--exam', required=True)
    p = _leaf(top, 'report', analysis.cmd_report, '班级学情总览 + 学生成长表'); p.add_argument('--exam', required=True)
    _leaf(top, 'doctor', doctor.cmd_doctor, '环境与数据检查')
    p = _leaf(top, 'log', log.cmd_log, '查看操作日志'); p.add_argument('--n', type=int, default=20); p.add_argument('--only', dest='only', help='只看某个组/命令，如 select')
    return ap


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = '--json' in argv
    argv = [a for a in argv if a != '--json']
    OUT.json = as_json
    OUT.warnings.clear()
    ap = build_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        code = 0 if e.code in (0, None) else 2
        if as_json and code:
            E.dump(E.envelope(False, None, [], ['参数错误，见 stderr'], None))
        return code
    from qbank import log
    log_id = log.new_id()
    t0 = time.time()
    code, errors, data = 0, [], None
    try:
        data = args.f(args)
    except CliError as e:
        code, errors, data = e.code, [e.message], e.data
    except KeyboardInterrupt:
        code, errors = 130, ['已中断']
    except Exception as e:
        code, errors = 1, ['内部错误：%r' % e]
        traceback.print_exc(file=sys.stderr)
    if args.group != 'log':
        try:
            log.append({'log_id': log_id, 'time': datetime.datetime.now().isoformat(timespec='seconds'), 'group': args.group, 'cmd': getattr(args, 'cmd', None),
                        'argv': argv, 'ok': code == 0, 'code': code, 'ms': int((time.time() - t0) * 1000), 'warnings': len(OUT.warnings), 'errors': errors})
        except Exception as e:
            OUT.warn('操作日志写入失败：%r；可用 QB_LOG_DIR 指定可写日志目录' % e)
    if as_json:
        E.dump(E.envelope(code == 0, data, OUT.warnings, errors, log_id))
    else:
        for msg in errors:
            print('错误：%s' % msg, file=sys.stderr)
    return code
