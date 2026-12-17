"""doctor.py — `qb doctor`：检查仓库数据、三个根、外部工具。任一 fail 返回码 3；warn 不影响返回码。"""
import importlib, json, os, shutil, subprocess, sys

from qbank import bank as Q
from qbank.envelope import CliError, OUT


def _check(checks, name, status, detail=''):
    checks.append({'name': name, 'status': status, 'detail': detail})


def run_checks():
    checks = []
    _check(checks, 'python', 'ok' if sys.version_info >= (3, 9) else 'fail', sys.version.split()[0])
    try:
        cfg = Q.config()
        _check(checks, '配置.json', 'ok', '%s（%s）' % (os.path.relpath(Q.CONFIG_PATH, Q.ROOT), cfg.get('schema')))
    except Exception as e:
        _check(checks, '配置.json', 'fail', repr(e)); return checks
    # 题库
    try:
        idx = Q.load_index()
        missing = sorted({r['file'] for r in idx if not os.path.exists(os.path.join(Q.ROOT, r['file']))})
        if missing:
            _check(checks, '题库索引', 'fail', '%d 题，索引引用的文件缺失 %s；%s' % (len(idx), missing, Q.REINDEX_HINT))
        else:
            usable = sum(1 for r in idx if Q.usable(r['id']))
            _check(checks, '题库索引', 'ok', '%d 题，可用 %d，%d 个文件' % (len(idx), usable, len({r['file'] for r in idx})))
    except Exception as e:
        _check(checks, '题库索引', 'fail', repr(e))
    vocab_key = 'classification_vocab' if 'classification_vocab' in cfg['paths'] and os.path.exists(Q.path('classification_vocab')) else 'vocab'
    for key, label in (('topic_tags', '主题标注'), (vocab_key, '探究点词表'), ('taxonomy', '分类树'), ('topic_map', '探究点→知识点映射')):
        try:
            p = Q.path(key)
            if os.path.exists(p):
                d = json.load(open(p, encoding='utf-8'))
                n = len(d.get('items', d.get('topics', d.get('modules', d))))
                _check(checks, label, 'ok', '%s（%d 条）' % (os.path.relpath(p, Q.ROOT), n))
            else:
                _check(checks, label, 'fail', '不存在：%s' % os.path.relpath(p, Q.ROOT))
        except Exception as e:
            _check(checks, label, 'fail', repr(e))
    if vocab_key == 'classification_vocab':
        try:
            from qbank.classify import validate_vocab
            vocab = Q.load_vocab()
            info = validate_vocab(vocab)
            valid = {(t['lesson_id'], t['topic']) for t in vocab['topics']}
            invalid = [iid for iid, tag in Q.load_topic_tags().items()
                       if iid not in Q.index_by_id() or (tag.get('lesson_id'), tag.get('topic')) not in valid]
            _check(checks, '分类引用与正则', 'fail' if invalid else 'ok',
                   '%d 个探究点；无效标注 %d 条' % (info['topics'], len(invalid)))
        except CliError as e:
            _check(checks, '分类引用与正则', 'fail', e.message)
        if 'subpart_tags' in cfg['paths']:
            try:
                from qbank.classify import validate_subpart_tags
                info = validate_subpart_tags()
                _check(checks, '小问标注', 'ok', '%d 题 %d 个小问' % (info['items'], info['labels']))
            except CliError as e:
                _check(checks, '小问标注', 'fail', e.message)
        if 'knowledge_lessons' in cfg['paths'] and os.path.exists(Q.path('knowledge_lessons')):
            try:
                items = json.load(open(Q.path('knowledge_lessons'), encoding='utf-8'))['items']
                lessons = {t['lesson_id'] for t in Q.load_vocab()['topics']}
                bad = sorted({l for ls in items.values() for l in ls if l not in lessons})
                _check(checks, '知识点→课时对照', 'fail' if bad else 'ok',
                       '%d 条知识点%s' % (len(items), ('；课时不在词表：%s' % bad) if bad else ''))
            except (OSError, ValueError, KeyError) as e:
                _check(checks, '知识点→课时对照', 'fail', repr(e))
    try:
        tdir = Q.path('templates')
        miss = [t for t in ('学生练习版.tex', '教师解析版.tex') if not os.path.exists(os.path.join(tdir, t))]
        _check(checks, '模板', 'ok' if not miss else 'fail', os.path.relpath(tdir, Q.ROOT) + (('，缺 %s' % miss) if miss else ''))
    except Exception as e:
        _check(checks, '模板', 'fail', repr(e))
    res = os.path.join(Q.ROOT, 'qbank', 'resources')
    miss = [f for f in ('taxonomy.json', 'specialties.json') if not os.path.exists(os.path.join(res, f))]
    _check(checks, '工作站分类资源', 'ok' if not miss else 'warn', 'qbank/resources' + (('，缺 %s' % miss) if miss else ''))
    # 外部工具
    try:
        _check(checks, 'xelatex', 'ok', Q.xelatex())
    except CliError as e:
        _check(checks, 'xelatex', 'fail', e.message)
    for mod, label, level in (('pymupdf', 'PyMuPDF（PDF 页数）', 'fail'), ('docx', 'python-docx（可选）', 'warn')):
        try:
            m = importlib.import_module(mod)
            _check(checks, label, 'ok', getattr(m, '__version__', None) or getattr(m, 'VersionBind', '') or '已安装')
        except Exception as e:
            _check(checks, label, level, '未安装（%s）' % e.__class__.__name__)
    # 三个根
    _check(checks, '仓库根', 'ok', Q.ROOT)
    o = Q.originals_root()
    if o and os.path.isdir(o):
        try:
            from qbank.extract_zxxk import manifest_path
            book = Q.originals_path('quanpin_book'); man = manifest_path()
            det = '%s；全品原件 %s；学科网清单 %s' % (o, '在' if os.path.isdir(book) else '缺', '在' if os.path.exists(man) else '缺')
            _check(checks, '原件根 originals_root', 'ok' if os.path.isdir(book) else 'warn', det)
        except CliError as e:
            _check(checks, '原件根 originals_root', 'warn', e.message)
    else:
        _check(checks, '原件根 originals_root', 'warn', '%s 不存在：抽取类命令（qb ingest quanpin/zxxk）返回码 3，其它命令照常' % (o or '未设置'))
    p = Q.private_root()
    if p and os.path.isdir(p):
        sub = {k: os.path.isdir(os.path.join(p, cfg['paths'][k])) for k in Q.PRIVATE_KEYS}
        _check(checks, '私有根 private_root', 'ok' if all(sub.values()) else 'warn', '%s；%s' % (p, '，'.join('%s %s' % (cfg['paths'][k], '在' if v else '缺') for k, v in sub.items())))
    else:
        _check(checks, '私有根 private_root', 'warn', '%s 不存在：student/select/render/check/report 返回码 3' % (p or '未设置'))
    # 成长档案：答题卡遮挡要 Pillow；匿名编号表只在本机私有根
    try:
        importlib.import_module('PIL')
        _check(checks, 'Pillow（答题卡）', 'ok', '可用')
    except ImportError:
        _check(checks, 'Pillow（答题卡）', 'warn', '当前解释器没有 Pillow：qb sheet 命令请用 .venv/bin/python 运行')
    if p and os.path.isdir(p):
        from qbank import students
        mp = students.map_path()
        n = len(students.load_map()['students']) if os.path.exists(mp) else 0
        _check(checks, '匿名编号 名册映射', 'ok' if n else 'warn', '%d 人' % n if n else '还没有：python3 qb student ids')
    if os.environ.get('QB_PRIVATE_ROOT') or os.environ.get('QB_ORIGINALS_ROOT'):
        _check(checks, '环境变量覆盖', 'ok', ' '.join('%s=%s' % (k, os.environ[k]) for k in ('QB_ORIGINALS_ROOT', 'QB_PRIVATE_ROOT') if os.environ.get(k)))
    # 可写目录
    for key, label in (('log', '日志'),):
        try:
            d = os.path.dirname(Q.path(key)); os.makedirs(d, exist_ok=True)
            _check(checks, label, 'ok' if os.access(d, os.W_OK) else 'fail', os.path.relpath(d, Q.ROOT))
        except Exception as e:
            _check(checks, label, 'fail', repr(e))
    # git
    try:
        r = subprocess.run(['git', 'config', '--get', 'core.quotepath'], cwd=Q.ROOT, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        _check(checks, 'git core.quotepath', 'ok' if r.stdout.strip() == 'false' else 'warn', r.stdout.strip() or '未设置（中文路径会显示为转义，建议 git config core.quotepath false）')
    except Exception:
        _check(checks, 'git core.quotepath', 'warn', 'git 不可用')
    return checks


def cmd_doctor(args):
    checks = run_checks()
    icon = {'ok': '✅', 'warn': '⚠️', 'fail': '❌'}
    for c in checks:
        OUT.out('%s %-22s %s' % (icon[c['status']], c['name'], c['detail']))
    fails = [c for c in checks if c['status'] == 'fail']
    warns = [c for c in checks if c['status'] == 'warn']
    OUT.out('doctor：%d 项，失败 %d，警告 %d' % (len(checks), len(fails), len(warns)))
    data = {'checks': checks, 'ok': not fails, 'fails': [c['name'] for c in fails], 'warns': [c['name'] for c in warns]}
    if fails:
        raise CliError(3, '环境检查失败：%s' % ', '.join(c['name'] for c in fails), data)
    return data
