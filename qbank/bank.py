"""bank.py — 题库读取、出处、LaTeX 渲染的公共库（原 iCloud 工具/qbank_lib.py）。

三个根：
  ROOT            仓库根 = 数据根（题库/ 分类/ 模板/ 配置.json），由本文件位置定位，不依赖当前目录
  originals_root  原件根（全品、学科网、工作站导出的 Word/PDF/页图）；题库 source.file 相对它；环境变量 QB_ORIGINALS_ROOT 覆盖
  private_root    学情档案/ 与 考卷/ 所在目录（学生敏感数据，不进 git）；环境变量 QB_PRIVATE_ROOT 覆盖
"""
import copy, datetime, fcntl, glob, json, os, re, shutil, stat, threading
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

from qbank.envelope import CliError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, '配置.json')
PRIVATE_KEYS = ('exams', 'profiles', 'inbox')          # 配置 paths 中相对 private_root 的键；其余相对仓库根

_cfg = None
_index = None
_by_id = None
_files = {}
_tags = None
_vocab = None
_deleted_cache = None
_curriculum_lessons_cache = None
_curriculum_json_cache = {}
_cache_state = {}
_write_mutex = threading.RLock()
_write_fds = {}
_preview_tags = ContextVar('qbank_preview_topic_tags', default=None)


def _after_fork():
    global _write_mutex
    # 只关闭子进程继承的描述符；LOCK_UN 会连父进程仍持有的 flock 一起解锁。
    for fd in _write_fds.values():
        os.close(fd)
    _write_fds.clear()
    _write_mutex = threading.RLock()


os.register_at_fork(after_in_child=_after_fork)


@contextmanager
def write_lock():
    """跨入口读改写锁。固定顺序：本锁 → 考次决定锁；同线程嵌套复用 FD。"""
    # ponytail: 整个题库串行（含 pool-add 编译）；实测吞吐不足再拆锁，先保住回滚边界。
    with _write_mutex:
        filename = os.path.join(os.path.realpath(bank_dir()), '.bank-write.lock')
        if filename in _write_fds:
            yield
            return
        fd = None
        try:
            os.makedirs(os.path.dirname(filename), exist_ok=True)
            fd = os.open(filename, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise CliError(3, '题库写锁必须是普通文件')
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as e:
            if fd is not None:
                os.close(fd)
            raise CliError(3, '无法获取题库写锁：%s' % e) from e
        except BaseException:
            if fd is not None:
                os.close(fd)
            raise
        _write_fds[filename] = fd
        try:
            yield
        finally:
            del _write_fds[filename]
            os.close(fd)  # 最外层关闭才释放 flock，不重复 open 导致自锁。


def serialized_write(fn):
    @wraps(fn)
    def locked(*args, **kwargs):
        with write_lock():
            return fn(*args, **kwargs)
    return locked


def _cache_locked(fn):
    """缓存值与签名一起读取/发布；只用进程内锁，普通读取不创建文件锁。"""
    @wraps(fn)
    def locked(*args, **kwargs):
        with _write_mutex:  # 动态取锁，fork 后使用 _after_fork 重置的新 RLock。
            return fn(*args, **kwargs)
    return locked


def file_signature(filename):
    """原子替换、原地更新、删除和换根均使缓存失效。"""
    filename = os.path.abspath(filename)
    try:
        info = os.stat(filename)
    except FileNotFoundError:
        return (filename, None)
    return (filename, info.st_ino, info.st_mtime_ns, info.st_size)


def _cache_current(key, value, signature):
    cached = _cache_state.get(key)
    # 保留调用者/测试显式注入的缓存对象；随后磁盘签名变化仍会正常失效。
    if value is not None and (cached is None or cached[0] is not value):
        _cache_state[key] = (value, signature)
        return True
    return value is not None and cached[1] == signature


@_cache_locked
def config():
    global _cfg
    signature = file_signature(CONFIG_PATH)
    if not _cache_current('config', _cfg, signature):
        if not os.path.exists(CONFIG_PATH):
            raise CliError(3, '找不到配置文件：%s' % CONFIG_PATH)
        with open(CONFIG_PATH, encoding='utf-8') as f:
            _cfg = json.load(f)
        _cache_state['config'] = (_cfg, signature)
    return _cfg


def _root_from(env_key, cfg_key):
    override = os.environ.get(env_key)
    p = override or config().get(cfg_key) or ''
    if not p:
        return ''
    p = os.path.expanduser(p)
    # 配置随仓库移动；显式环境变量的相对路径仍按调用者当前目录解释。
    return os.path.abspath(p if override or os.path.isabs(p) else os.path.join(ROOT, p))


def originals_root():
    return _root_from('QB_ORIGINALS_ROOT', 'originals_root')


def private_root():
    return _root_from('QB_PRIVATE_ROOT', 'private_root')


def path(key):
    """配置 paths 中的相对路径 → 绝对路径。exams / profiles 相对 private_root，其余相对仓库根。"""
    rel = config()['paths'][key]
    if key in PRIVATE_KEYS:
        base = private_root()
        if not base or not os.path.isdir(base):
            raise CliError(3, '私有数据根不存在：%s（在 配置.json 的 private_root 或环境变量 QB_PRIVATE_ROOT 指定）' % (base or '未设置'))
        return os.path.normpath(os.path.join(base, rel))
    return os.path.normpath(os.path.join(ROOT, rel))


def originals_path(key):
    """配置 originals 中的相对路径 → 原件根下的绝对路径；原件根缺失时返回码 3。"""
    base = originals_root()
    if not base or not os.path.isdir(base):
        raise CliError(3, '原件根不存在：%s（在 配置.json 的 originals_root 或环境变量 QB_ORIGINALS_ROOT 指定）' % (base or '未设置'))
    return os.path.normpath(os.path.join(base, config()['originals'][key]))


def originals_rel(p):
    """原件绝对路径 → 相对原件根的路径（写入题库 source.file）。"""
    return os.path.relpath(p, originals_root())


def xelatex():
    p = config()['paths'].get('xelatex')
    if p and os.path.exists(p):
        return p
    found = shutil.which('xelatex')
    if found:
        return found
    raise CliError(3, '找不到 xelatex（配置 paths.xelatex=%s，PATH 中也没有）' % p)


@_cache_locked
def load_index(force=False):
    global _index, _by_id
    p = path('bank_index')
    signature = file_signature(p)
    if force or not _cache_current('index', _index, signature):
        if not os.path.exists(p):
            raise CliError(3, '题库索引不存在：%s' % p)
        with open(p, encoding='utf-8') as f:
            data = json.load(f)
        _index = data['items']
        _by_id = {r['id']: r for r in _index}
        _cache_state['index'] = (_index, signature)
    return _index


@_cache_locked
def index_by_id():
    load_index()
    return _by_id


REINDEX_HINT = '运行 python3 qb bank reindex 重建索引'


@_cache_locked
def reset_cache():
    """题库文件或索引在本进程里被改写后清掉缓存（抽取后接着去重、测试换根时用）。"""
    global _index, _by_id, _tags, _vocab, _deleted_cache, _curriculum_lessons_cache
    _index = _by_id = _tags = _vocab = _deleted_cache = None
    _curriculum_lessons_cache = None
    _curriculum_json_cache.clear()
    _files.clear()
    for key in list(_cache_state):
        if key != 'config':
            del _cache_state[key]


def deletion_path():
    return os.path.join(bank_dir(), '删除记录.json')


@_cache_locked
def deleted_records(force=False):
    """删除状态独立保存；索引、题目、来源图片及历史引用继续保留。"""
    global _deleted_cache
    path = deletion_path()
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            raise CliError(3, '题库删除记录必须是普通文件，不能使用符号链接')
        signature = (path, info.st_ino, info.st_mtime_ns, info.st_size)
        if not force and _deleted_cache and _deleted_cache[0] == signature:
            return _deleted_cache[1]
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, encoding='utf-8') as stream:
            data = json.load(stream)
        if (not isinstance(data, dict) or type(data.get('schema_version')) is not int
                or data['schema_version'] != 1 or not isinstance(data.get('items'), dict)):
            raise ValueError('需要 schema_version=1 与 items 对象')
        for iid, record in data['items'].items():
            if not isinstance(iid, str) or not iid or not isinstance(record, dict) or not isinstance(record.get('deleted_at'), str):
                raise ValueError('删除项必须含 ID 与 deleted_at')
            if datetime.datetime.fromisoformat(record['deleted_at']).tzinfo is None:
                raise ValueError('deleted_at 必须含时区')
        _deleted_cache = (signature, data['items'])
        return data['items']
    except FileNotFoundError:
        _deleted_cache = None
        return {}
    except (OSError, ValueError, UnicodeError) as e:
        raise CliError(3, '无法读取题库删除记录：%s' % e) from e


def is_deleted(iid):
    return iid in deleted_records()


def require_active(iid):
    if is_deleted(iid):
        raise CliError(2, '题目已删除：%s；请先恢复或重新选题' % iid)


@_cache_locked
def load_file(rel_or_abs):
    p = rel_or_abs if os.path.isabs(rel_or_abs) else os.path.join(ROOT, rel_or_abs)
    p = os.path.normpath(p)
    signature = file_signature(p)
    if not _cache_current(('file', p), _files.get(p), signature):
        if not os.path.exists(p):
            raise CliError(3, '题库索引与题库文件不一致：找不到 %s；%s' % (os.path.relpath(p, ROOT), REINDEX_HINT))
        with open(p, encoding='utf-8') as f:
            _files[p] = json.load(f)
        _cache_state[('file', p)] = (_files[p], signature)
    return _files[p]


@_cache_locked
def get_item(iid):
    """返回 (item, file_data)。item 附带 _file（json 绝对路径）与 _chapter_dir。找不到返回 (None, None)。"""
    row = index_by_id().get(iid)
    if not row:
        return None, None
    data = load_file(row['file'])
    for it in data['items']:
        if it['id'] == iid:
            it = dict(it)
            it['_file'] = os.path.normpath(os.path.join(ROOT, row['file']))
            it['_chapter_dir'] = os.path.dirname(it['_file'])
            it['_row'] = row
            return it, data
    return None, None


@contextmanager
def preview_topic_tags(enabled=True):
    """请求内的标签演练副本；退出（包括异常）后恢复父上下文，绝不改真实缓存。"""
    token = _preview_tags.set(copy.deepcopy(load_topic_tags()) if enabled else None)
    try:
        yield
    finally:
        _preview_tags.reset(token)


def stage_topic_tags(tags):
    """仅在预演会话中保存通过完整校验的标签；替换副本，避免继承上下文串写。"""
    if _preview_tags.get() is not None:
        _preview_tags.set(copy.deepcopy(tags))


@_cache_locked
def load_topic_tags():
    global _tags
    preview = _preview_tags.get()
    if preview is not None:
        return preview
    p = path('topic_tags')
    signature = file_signature(p)
    if not _cache_current('tags', _tags, signature):
        if os.path.exists(p):
            with open(p, encoding='utf-8') as f:
                _tags = json.load(f)['items']
        else:
            _tags = {}
        _cache_state['tags'] = (_tags, signature)
    return _tags


@_cache_locked
def load_vocab():
    global _vocab
    key = 'classification_vocab'
    p = path(key) if key in config()['paths'] else path('vocab')
    if not os.path.exists(p):
        p = path('vocab')
    signature = file_signature(p)
    if not _cache_current('vocab', _vocab, signature):
        with open(p, encoding='utf-8') as f:
            _vocab = json.load(f)
        _cache_state['vocab'] = (_vocab, signature)
    return _vocab


def topic_of(iid):
    """教师修改优先于原书；机器标注只补原书未标注的题，原题保持只读。"""
    t = load_topic_tags().get(iid)
    if t and t.get('by') == 'teacher' and t.get('topic'):
        return t['topic'], 'teacher'
    row = index_by_id().get(iid)
    if row and row.get('topic'):
        return row['topic'], 'source'
    if t and t.get('topic'):
        return t['topic'], t.get('by', 'rule')
    return None, None


def lesson_id_of(iid):
    """题目所属课时的导学案 ID（如 dx-1.3-1），用于跨来源对齐。滚动习题/测评卷返回 None。"""
    row = index_by_id().get(iid)
    if not row:
        return None
    tag = load_topic_tags().get(iid, {})
    if tag.get('by') == 'teacher' and tag.get('topic') and tag.get('lesson_id'):
        return tag['lesson_id']
    if row['prefix'] == 'dx' and row['kind'] in ('例', '变式') and row['section']:
        return row['id'].rsplit('-t', 1)[0]
    if row['prefix'] == 'dx':
        return os.path.splitext(os.path.basename(row['file']))[0]
    if tag.get('lesson_id'):
        return tag['lesson_id']
    if row['section']:
        return 'dx-' + row['section'] + ('-%d' % row['lesson'] if row['lesson'] else '')
    return None


def label_accepted(iid):
    """标签可直接使用与教师确认分开记录；低置信 agent 标签始终不接受。"""
    topic, by = topic_of(iid)
    if not topic:
        return False
    return by in ('source', 'teacher') or (
        by == 'agent' and config().get('classification', {}).get('agent_labels_accepted', False)
        and load_topic_tags().get(iid, {}).get('confidence') in ('高', '中'))


def subs_of(iid):
    """题目的二级小标签（读侧约定：无标注、记录无 subs 键或原书标签都返回空数组 []）。

    subs 只挂在标注记录（主题标注.json）上，按 topic_of 的展示口径对齐：原书标签没有标注记录；
    旧记录不回写，缺键与空数组等价。"""
    tag = load_topic_tags().get(iid) or {}
    subs = tag.get('subs')
    if not isinstance(subs, list):
        return []
    _, by = topic_of(iid)
    if by in (None, 'source'):
        return []
    return [s for s in subs if isinstance(s, str)]


@_cache_locked
def _curriculum_json(key):
    """仅缓存两个浏览旁表；文件更新后立即失效，不缓存题目的有效位置。"""
    if key not in config()['paths']:
        return {}
    filename = path(key)
    try:
        info = os.stat(filename)
        signature = (filename, info.st_ino, info.st_mtime_ns, info.st_size)
        cached = _curriculum_json_cache.get(filename)
        if cached and cached[0] == signature:
            return cached[1]
        with open(filename, encoding='utf-8') as stream:
            data = json.load(stream)
        if not isinstance(data, dict) or not isinstance(data.get('items'), dict):
            raise ValueError('需要 items 对象')
        if key == 'knowledge_chapters':
            if data.get('schema') != 'knowledge-chapters/v0.1':
                raise ValueError('需要 schema=knowledge-chapters/v0.1')
            for name, entry in data['items'].items():
                if (not isinstance(name, str) or len(name.split('::')) != 2
                        or not all(name.split('::')) or not isinstance(entry, dict)
                        or type(entry.get('chapter')) is not int or entry['chapter'] not in range(1, 6)):
                    raise ValueError('知识点映射须含 模块::知识点 与 1–5 章号')
                section = entry.get('section')
                if section is not None and (not isinstance(section, str)
                        or not re.fullmatch(str(entry['chapter']) + r'\.\d+(?:\.\d+)?', section)):
                    raise ValueError('小节必须属于映射的章节')
                if 'title' in entry and (not isinstance(entry['title'], str) or not entry['title'].strip()):
                    raise ValueError('小节标题必须是非空字符串')
        _curriculum_json_cache[filename] = (signature, data['items'])
        return data['items']
    except FileNotFoundError as e:
        if key == 'classification_pending':
            return {}
        raise CliError(3, '知识点章节映射不存在：%s' % filename) from e
    except (OSError, ValueError, UnicodeError) as e:
        raise CliError(3, '无法读取教材位置旁表：%s（%s）' % (filename, e)) from e


def _source_lesson_id(row):
    if row['prefix'] == 'dx':
        return os.path.splitext(os.path.basename(row['file']))[0]
    if row.get('section'):
        return 'dx-' + row['section'] + ('-%d' % row['lesson'] if row.get('lesson') else '')
    return None


@_cache_locked
def _curriculum_labels():
    global _curriculum_lessons_cache
    if not {'classification_vocab', 'vocab'} & config()['paths'].keys():
        return {}
    rows, vocab = load_index(), load_vocab()
    cached = _curriculum_lessons_cache
    if cached and cached[0] is rows and cached[1] is vocab:
        return cached[2]
    source = {_source_lesson_id(r): r for r in rows if r['prefix'] == 'dx'}
    positions = {}
    for topic in vocab['topics']:
        lid = topic['lesson_id']
        row = source.get(lid)
        match = re.fullmatch(r'dx-([1-5]\.\d+(?:\.\d+)?)(?:-(\d+))?', lid)
        if row and row.get('chapter') in range(1, 6):
            position = {k: row.get(k) for k in ('chapter', 'section', 'lesson', 'lesson_title')}
        elif match and topic.get('section') == match[1]:
            position = dict(chapter=int(match[1][0]), section=match[1],
                            lesson=int(match[2]) if match[2] else None, lesson_title=topic.get('lesson'))
        else:
            continue
        positions[(lid, topic['topic'])] = dict(position, lesson_id=lid)
    _curriculum_lessons_cache = (rows, vocab, positions)
    return positions


def curriculum_position(iid):
    """只读教材浏览位置；不改原始来源、探究点、可用性或评测候选范围。"""
    row = index_by_id().get(iid)
    if row is None:
        raise CliError(2, '题库 ID 不存在：%s' % iid)
    topic, by = topic_of(iid)
    if label_accepted(iid):
        lid = _source_lesson_id(row) if by == 'source' else lesson_id_of(iid)
        position = _curriculum_labels().get((lid, topic))
        if position:
            return dict(position, by=by, provisional=False)
    original = {k: row.get(k) for k in ('chapter', 'section', 'lesson', 'lesson_title')}
    original.update(lesson_id=_source_lesson_id(row), by='source' if row.get('chapter') in range(1, 6) else None,
                    provisional=False)
    if row.get('chapter') in range(1, 6) or row['prefix'] != 'gz':
        return original
    tag = load_topic_tags().get(iid, {})
    if tag.get('confidence') == '低' or iid in _curriculum_json('classification_pending'):
        return original
    item, _ = get_item(iid)
    classification = (item or {}).get('classification') or {}
    knowledge = classification.get('knowledge') or []
    if isinstance(knowledge, str):
        knowledge = [knowledge]
    mapping = _curriculum_json('knowledge_chapters')
    positions = [mapping.get('%s::%s' % (classification.get('module'), k)) for k in knowledge]
    if not positions or not all(positions) or len({p['chapter'] for p in positions}) != 1:
        return original
    sections = {p.get('section') for p in positions}
    section = next(iter(sections)) if len(sections) == 1 else None
    titles = {p.get('title') for p in positions}
    title = next(iter(titles)) if section and len(titles) == 1 else None
    return dict(chapter=positions[0]['chapter'], section=section,
                lesson=None, lesson_title=title, lesson_id=None, by='knowledge', provisional=True)


def canonical_id(iid):
    """重复题统一到保留题；损坏的引用链拒绝参与选题。"""
    seen = set()
    while iid not in seen:
        seen.add(iid)
        it, _ = get_item(iid)
        if not it:
            raise CliError(2, '重复题引用了不存在的 ID：%s' % iid)
        parent = it.get('duplicate_of')
        if not parent:
            return iid
        iid = parent
    raise CliError(2, '重复题引用形成循环：%s' % iid)


def choice_shape_warnings(item):
    """选择题的结构护栏；不判断数学真值，只拦截明显的抽取错位。"""
    kind = str(item.get('type') or '')
    if kind not in ('单选题', '多选题', '选择题'):
        return []
    warnings = []
    options = item.get('options') or []
    labels = [str(o.get('label') or '').strip() for o in options if isinstance(o, dict)]
    if labels != list('ABCD'):
        warnings.append('选择题选项必须恰有 A/B/C/D 四个且顺序正确')
    stem = str((item.get('stem') or {}).get('plain') or '')
    if kind == '单选题' and '多选' in stem:
        warnings.append('题干标明多选题但题型为单选题')
    answer = item.get('answer') or {}
    answer_text = str(answer.get('plain') or answer.get('latex') or '')
    answer_text = re.sub(r'\\(?:mathrm|text|mathbf|boxed)\{([^{}]*)\}', r'\1', answer_text)
    letters = ''.join(re.findall(r'[A-D]', answer_text.upper()))
    if letters and (len(set(letters)) != len(letters) or (kind == '单选题' and len(letters) != 1)
                    or (kind == '多选题' and len(letters) < 2)):
        warnings.append('%s答案选项字母与题型不一致' % kind)
    return warnings


def usable(iid):
    """编译通过、无警告且来源可追溯；重复题只使用保留题（教师录入 duplicate_review.resolution='keep' 除外）。"""
    row = index_by_id().get(iid)
    if not row or is_deleted(iid) or not row['latex_compiles'] or row['warnings']:
        return False
    it, _ = get_item(iid)
    return bool(it and not choice_shape_warnings(it)
                and (not it.get('duplicate_of') or (it.get('duplicate_review') or {}).get('resolution') == 'keep')
                and (it.get('source') or {}).get('level') not in ('weak', 'none'))


def source_note(item, data=None, sub=None):
    """人读的出处，如“《全品学练考》练习册 1.3 第1课时 第7题”。"""
    row = item.get('_row') or index_by_id().get(item['id'])
    src = item.get('source') or {}
    if src.get('level') in ('weak', 'none'):
        return '来源待补' + (sub or '')
    if row['prefix'] not in ('dx', 'lx', 'by', 'cp', 'cb', 'js', 'zx', 'gz'):
        return ' · '.join(str(x) for x in (src.get('provider') or row['part'],
                         src.get('label') or src.get('file') or row['lesson_title'],
                         src.get('locator')) if x) + (sub or '')
    if row['prefix'] == 'zx':
        s = '学科网 · %s · %s' % (row['lesson_title'], item.get('label') or '第%s题' % item['number'])
        return s + (sub or '')
    if row['prefix'] == 'gz':
        src = item.get('source') or {}
        s = '工作站 · %s' % (src.get('label') or src.get('file') or row['lesson_title'])
        if src.get('locator'):
            s += ' · ' + str(src['locator'])
        return s + (sub or '')
    part = row['part']
    sec = row['section'] or ''
    lesson = ('第%d课时' % row['lesson']) if row['lesson'] else ''
    if row['prefix'] == 'dx':
        if row['kind'] in ('例', '变式'):
            m = re.search(r'-t(\d+)-(e|v)(\d+)$', item['id'])
            tj = '探究点' + '一二三四五六七八九十'[int(m.group(1)) - 1] if m else ''
            where = '%s%s%d' % (tj + '·' if tj else '', row['kind'], item['number'])
        else:
            where = '%s%d' % (row['kind'], item['number'])
    elif row['prefix'] == 'js':
        where = '例%d' % item['number']
    else:
        where = '第%d题' % item['number']
    if row['prefix'] in ('cp', 'cb'):
        head = row['lesson_title']
    else:
        head = ' '.join(x for x in (sec, lesson) if x) or row['lesson_title']
    s = '《全品学练考》%s %s %s' % (part, head, where)
    if sub:
        s += sub
    return s.replace('  ', ' ')


# ---------------- LaTeX 渲染 ----------------
def list_tex(items):
    """结构化条目 → 原生列表；显式保留原编号，分组保护标签中的右方括号。"""
    entries = [r'\item[{%s}] %s' % (label, body) for label, body in items]
    return '\n' + '\n'.join([r'\begin{enumerate}', *entries, r'\end{enumerate}']) + '\n' if entries else ''


def _options_tex(options):
    return list_tex(('%s.' % option['label'], option['latex']) for option in options)


def _figs_tex(figs, height='2.4cm'):
    return ''.join(r'\par\noindent\includegraphics[height=%s]{%s}' % (height, f) for f in figs if f)


def item_body_tex(item, sub=None, options=None):
    """题干、小问、选项与题图的 LaTeX（不含题号、答案）；options 可覆盖选项渲染。"""
    options = options or _options_tex
    parts = []
    subparts = item['subparts']
    if sub:
        subparts = [sp for sp in subparts if sp['label'] == sub]
    if item['stem']['latex']:
        parts.append(item['stem']['latex'])
    parts.append(list_tex((sp['label'], sp['latex'] + options(sp['options']) + _figs_tex(sp['figures']))
                          for sp in subparts))
    parts.append(options(item['options']))
    parts.append(_figs_tex(item['figures']))
    return ''.join(parts)


def answer_latex(item, sub=None):
    """整题或某一小问的【答案】LaTeX；没有返回 None。"""
    if sub:
        sp = next((part for part in item['subparts'] if part['label'] == sub), None)
        ans = sp.get('answer') if sp else None
    else:
        ans = item.get('answer')
    return ans.get('latex') if ans and ans.get('latex') else None


def render_item(item, mode='student', number=None, label=None, sub=None, space_cm=None, note=None, keypoint=None):
    """渲染一道题为 LaTeX 段。

    mode: student（题干 + 留白）| teacher（题干 + 答案/解析）| bare（只题干）
    sub:  只取某一小问，如 '(2)'；None 表示整题
    label: 标题括注，如 “单选第 6 题 · 5分” 或出处
    """
    head = ''
    if number is not None:
        head = r'\textbf{%s.' % number + ('（%s）' % label if label else '') + '} '
    elif label:
        head = r'\textbf{【%s】} ' % label
    if note:
        head += r'{\small （%s）}' % note
    tex = r'\noindent ' + head + item_body_tex(item, sub)
    if mode == 'teacher':
        ans = answer_latex(item, sub)
        if ans:
            tex += r'\par\noindent\textbf{【答案】} %s' % ans
        if item.get('solution') and item['solution'].get('latex'):
            tex += r'\par\noindent\textbf{【规范解答】} %s' % item['solution']['latex']
        else:
            tex += r'\par\noindent\textbf{【规范解答】} 原书未给出。'
        if keypoint:
            tex += r'\par\noindent\textbf{【避坑要点】} %s' % keypoint
    elif mode == 'student' and space_cm:
        tex += r'\par\qspace{%.2fcm}' % space_cm
    return tex + '\n'


def item_type(item, sub=None):
    if sub:
        for sp in item['subparts']:
            if sp['label'] == sub and sp.get('type'):
                return sp['type']
    t = item['type']
    return '综合题' if t.startswith('综合题') else t


def default_space(item, sub=None):
    return config()['layout']['space_by_type_cm'].get(item_type(item, sub), 2.5)


def bank_dir():
    return os.path.dirname(path('bank_index'))


def chapter_dirs():
    base = bank_dir()
    return sorted(glob.glob(os.path.join(base, '第*章'))) + sorted(glob.glob(os.path.join(base, '外部')))


def graphics_path_for(out_dir):
    """生成 \\graphicspath 的 {..}{..} 内容：从输出目录到各章目录的相对路径。"""
    rels = []
    for d in chapter_dirs():
        rel = os.path.relpath(os.path.realpath(d), os.path.realpath(out_dir or '.')).replace(os.sep, '/')
        rels.append('{%s/}' % rel)
    return ''.join(rels)


def validate_ids(ids):
    """返回 (存在且可用, 存在但有警告, 不存在)。"""
    ok, warn, missing = [], [], []
    for i in ids:
        if i not in index_by_id():
            missing.append(i)
        elif usable(i):
            ok.append(i)
        else:
            warn.append(i)
    return ok, warn, missing
