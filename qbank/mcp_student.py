"""mcp_student.py — 学生成长档案的只读 MCP 工具（档案去标识：只有匿名编号 pid，没有姓名、学号；姓名只在名单工具里）。

档案目录由环境变量 QB_ARCHIVE_ROOT 指定（服务器私有目录或本机副本），由另外的生成代码写入，本模块只读：
    索引.json                      student-archive-index/v1：算法说明 method、各次考试、各班人数、每人一行（pid、班级、最近一次 L、进步判定）
    学生/<pid>.json                student-archive/v1：该生各次考试（逐题 units、level、easy_loss、sheets）、progress、topics、received、notes
    考试/<考次>.json               student-archive-exam/v1：一次考试的单元难度与全体 L 分布（本模块不读）
    答题卡/<考次>/<pid>-<页>.jpg   遮挡了姓名栏的答题卡
字段可能比约定多，一律原样返回（参数要求筛选的除外），不依赖字段顺序。

5 个工具在进程内直接读文件（与 mcp_server 的 topics 一样，不起 qb 子进程），返回信封 {ok, data, warnings, errors, log_id}
（log_id 为空）；student_sheet 另返回 MCP 图片内容（SDK 的 Image，image/jpeg）。register(server) 只在 QB_ARCHIVE_ROOT 非空、
且目录下有 索引.json 时注册（与写入开关、私有根无关），否则什么都不加，工具清单与原来完全一样。
参数先校验（编号、考次名、班级、页码），拼出的路径再用 realpath 确认仍在档案目录内。隐私兜底（fail closed）：返回前检查
要输出的 JSON 文本，出现连续 8 位及以上数字（疑似学号）就整次拒绝；仅 received[].id 的公开索引题号豁免，
错误里不回显那串数字。用法见 docs/qb-MCP服务.md 1.4 节。

名单工具 student_roster（姓名 ↔ 匿名编号 ↔ 班级）：2026-09-28 老师说明服务器是私人服务器，桌面花名册与 名册映射.json 也同步到
服务器私有区（与档案目录分开）。只在档案工具注册、且环境变量 QB_ROSTER_FILE 指向存在的 名册映射.json 时再注册这一个；
学号只用于查找，不在结果里返回（兜底照常拦 8 位以上数字）。
"""
import functools, inspect, json, os, re
from typing import Annotated, Any

from pydantic import BaseModel, Field
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from qbank import analysis_gate, students as S
from qbank.exam_pool import SAFE_EXAM

ARCHIVE_ENV = 'QB_ARCHIVE_ROOT'
ROSTER_ENV, ROSTER_SCHEMA = 'QB_ROSTER_FILE', 'roster-map/v1'
INDEX_NAME, STUDENT_DIR, SHEET_DIR = '索引.json', '学生', '答题卡'
INDEX_SCHEMA, STUDENT_SCHEMA = 'student-archive-index/v1', 'student-archive/v1'
PID_PATTERN = r'^S[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}$'       # S 加 4 位，不用易混的 0 1 I O
PID_RE = re.compile(PID_PATTERN)
SHEET_RE = re.compile(r'(S[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4})-([1-9][0-9]?)\.jpg')
EXAM_PATTERN = SAFE_EXAM.pattern                                # 考次名：与 qbank.exam_pool 同一条规则
KLASS_PATTERN = r'^[A-Za-z0-9一-鿿]{1,20}$'             # 班级：只收汉字、字母、数字，如 高一13班
KLASS_RE = re.compile(KLASS_PATTERN)
MAX_PAGE, DEFAULT_LIMIT, MAX_LIMIT, MAX_VERDICT, MAX_PIDS = 20, 100, 500, 40, 100
QUERY_PATTERN = r'^[A-Za-z0-9一-鿿·•]{1,20}$'           # 名单查询：姓名（全名或其中几个字）、匿名编号或学号
QUERY_RE = re.compile(QUERY_PATTERN)
MAX_JSON_BYTES = 20 * 1024 * 1024
MAX_SHEET_BYTES = 5 * 1024 * 1024 * 3 // 4       # 3.75 MiB：base64 后不超过 5 MiB（模型接口单张图片的上限）
JPEG_MAGIC = b'\xff\xd8\xff'
LONG_DIGITS = re.compile(r'\d{8,}')               # 连续 8 位及以上数字（\d 含全角数字）：疑似学号
DIGITS_HIDDEN = '（数字已隐藏）'
REFUSED = ('输出里出现连续 8 位及以上的数字（疑似学号），已整次拒绝返回（fail closed），数字不回显。去标识档案里不应有学号；'
           '若是未取整的小数、哈希或时间戳，请在生成档案时取整或去掉。')
PRIVACY_NOTE = '只有匿名编号 pid，没有姓名、学号；要把编号换成姓名用 student_roster（服务器上有名单时才有这个工具）。'

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


class ArchiveEnvelope(BaseModel):
    """与 mcp_server.QbEnvelope 同一形状的信封；学生档案工具在进程内读文件，log_id 恒为空。"""
    ok: bool = Field(description='是否成功；工具只在成功时返回信封，失败时报工具错误')
    data: Any = Field(default=None, description='结果，结构见各工具说明；档案里比约定多出的字段原样保留')
    warnings: list[str] = Field(default_factory=list, description='警告，如档案 schema 与本工具读取的版本不同、结果被 limit 截断')
    errors: list[str] = Field(default_factory=list, description='错误（成功时为空）')
    log_id: str | None = Field(default=None, description='学生档案工具不经 qb 子进程，没有操作日志编号，恒为 null')


Result = Annotated[CallToolResult, ArchiveEnvelope]


# ---------------- 输出与隐私兜底 ----------------
def hide_digits(text):
    return LONG_DIGITS.sub(DIGITS_HIDDEN, str(text))


def fail(message):
    """工具错误：文字里回显的参数或档案内容若含连续 8 位以上数字，一律换掉。"""
    return ToolError(hide_digits(message))


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'))


def envelope(data, warnings=()):
    return {'ok': True, 'data': data, 'warnings': list(dict.fromkeys(warnings)), 'errors': [], 'log_id': None}


def guarded(env):
    """整个信封扫描长数字，仅 received[].id 的精确公开题号豁免；通过时返回未改写的原文。"""
    text = compact(env)
    if S.archive_digits(text):
        raise ToolError(REFUSED)
    return text


def result(data, warnings=()):
    """结构化结果为信封，文本内容是同一信封的紧凑 JSON（与 mcp_server 的工具一致），返回前经过兜底检查。"""
    env = envelope(data, warnings)
    return CallToolResult(content=[TextContent(type='text', text=guarded(env))], structured_content=env)


# ---------------- 档案目录与文件 ----------------
def archive_root():
    """QB_ARCHIVE_ROOT 的真实路径；未设置或只有空白时为 None。相对路径按当前目录解释（与 QB_PRIVATE_ROOT 一致）。"""
    value = os.environ.get(ARCHIVE_ENV, '').strip()
    return os.path.realpath(os.path.expanduser(value)) if value else None


def archive_enabled():
    """注册条件：QB_ARCHIVE_ROOT 非空，且该目录下有 索引.json。"""
    root = archive_root()
    return bool(root) and os.path.isfile(os.path.join(root, INDEX_NAME))


def require_root():
    root = archive_root()
    if not root or not os.path.isdir(root):
        raise ToolError('学生档案目录不可用：没有设置环境变量 %s，或目录不存在' % ARCHIVE_ENV)
    return root


def archive_path(root, *parts):
    """档案目录下的路径：拼接后用 realpath 确认仍在档案目录内（挡住 ..、绝对路径与指向目录外的符号链接）。"""
    path = os.path.realpath(os.path.join(root, *parts))
    if os.path.commonpath((root, path)) != root:
        raise fail('%s 指向学生档案目录以外，拒绝读取' % '/'.join(parts))
    return path


def read_json(root, parts, missing):
    path, rel = archive_path(root, *parts), '/'.join(parts)
    if not os.path.isfile(path):
        raise fail(missing)
    try:
        if os.path.getsize(path) > MAX_JSON_BYTES:
            raise fail('%s 超过 %d MB，拒绝读取' % (rel, MAX_JSON_BYTES >> 20))
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError) as e:            # ValueError 含 UnicodeDecodeError 与 JSONDecodeError
        raise fail('无法读取 %s（%s）' % (rel, type(e).__name__)) from None


def schema_warnings(doc, expected, rel):
    return [] if doc.get('schema') == expected else ['%s 的 schema 为 %s，本工具按 %s 读取' % (rel, compact(doc.get('schema')), expected)]


def load_index(root):
    index = read_json(root, [INDEX_NAME], '学生档案目录下没有 %s' % INDEX_NAME)
    students = index.get('students', []) if isinstance(index, dict) else None
    if not isinstance(students, list) or not all(isinstance(r, dict) for r in students):
        raise ToolError('%s 格式不对：须为对象，students 须为对象列表' % INDEX_NAME)
    return index, schema_warnings(index, INDEX_SCHEMA, INDEX_NAME)


def load_profile(root, pid):
    rel = '%s/%s.json' % (STUDENT_DIR, pid)
    profile = read_json(root, [STUDENT_DIR, pid + '.json'], '没有这个学生的档案：%s（编号见 student_list）' % pid)
    if not isinstance(profile, dict) or not isinstance(profile.get('exams', []), list):
        raise ToolError('%s 格式不对：须为对象，exams 须为列表' % rel)
    if profile.get('pid', pid) != pid:
        raise ToolError('%s 里的编号与文件名不符，拒绝返回' % rel)
    return profile, schema_warnings(profile, STUDENT_SCHEMA, rel)


def class_names(index):
    classes = index.get('classes')
    names = list(classes) if isinstance(classes, (dict, list)) else []       # dict 取班级名（键）
    names += [r.get('klass') for r in index.get('students') or []]
    return sorted({n for n in names if isinstance(n, str)})


def verdict_of(row):
    progress = row.get('progress')
    verdict = progress.get('verdict') if isinstance(progress, dict) else None
    return verdict if isinstance(verdict, str) else ''


def sheet_pages(folder, pid):
    """答题卡/<考次>/ 里该生已有的页码（<pid>-<页>.jpg，页码 1–20）。"""
    try:
        names = os.listdir(folder) if os.path.isdir(folder) else []
    except OSError as e:
        raise ToolError('无法读取答题卡目录（%s）' % type(e).__name__) from None
    found = (SHEET_RE.fullmatch(n) for n in names)
    return sorted({int(m.group(2)) for m in found if m and m.group(1) == pid and int(m.group(2)) <= MAX_PAGE})


def roster_file():
    """QB_ROSTER_FILE 的真实路径（服务器上的 名册映射.json）；未设置或只有空白时为 None。"""
    value = os.environ.get(ROSTER_ENV, '').strip()
    return os.path.realpath(os.path.expanduser(value)) if value else None


def roster_enabled():
    path = roster_file()
    return bool(path) and os.path.isfile(path)


def load_roster():
    """→ (名单文档, 编号合法的学生行, 警告)。"""
    path = roster_file()
    if not path or not os.path.isfile(path):
        raise ToolError('名单不可用：没有设置环境变量 %s，或文件不存在（在本机运行 deploy/sync_private.py 上传名单）' % ROSTER_ENV)
    try:
        if os.path.getsize(path) > MAX_JSON_BYTES:
            raise ToolError('名单文件超过 %d MB，拒绝读取' % (MAX_JSON_BYTES >> 20))
        with open(path, encoding='utf-8') as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        raise fail('无法读取名单（%s）' % type(e).__name__) from None
    students = doc.get('students') if isinstance(doc, dict) else None
    if not isinstance(students, list):
        raise ToolError('名单格式不对：须为对象，students 须为列表')
    rows = [r for r in students if isinstance(r, dict) and isinstance(r.get('pid'), str) and PID_RE.fullmatch(r['pid'])]
    warnings = schema_warnings(doc, ROSTER_SCHEMA, '名单')
    if len(rows) < len(students):
        warnings.append('名单里有 %d 行的编号格式不对，未列入' % (len(students) - len(rows)))
    return doc, rows, warnings


# ---------------- 参数校验（MCP 客户端传参先经 schema 校验；这里兜住直接调用） ----------------
def check_pid(value, name='pid'):
    if not isinstance(value, str) or not PID_RE.fullmatch(value):          # 不回显：填错的多半是姓名或学号
        raise ToolError('%s 须为学生匿名编号：S 加 4 位（数字 2–9 或大写字母，不含 I、O），如 S4K7Q；编号见 student_list' % name)
    return value


def check_exam(value):
    if not isinstance(value, str) or not SAFE_EXAM.fullmatch(value):
        raise fail('exam 须为考次名，如 周考02（字母、数字或汉字开头，只含字母、数字、汉字和 _ . -，最长 60 个字符）：%r' % (value,))
    return value


def check_klass(value):
    if not isinstance(value, str) or not KLASS_RE.fullmatch(value):
        raise fail('klass 须为班级名，只含汉字、字母、数字，最长 20 个字符，如 高一13班：%r' % (value,))
    return value


def check_int(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise fail('%s 须为 %d–%d 的整数，收到 %r' % (name, low, high, value))
    return value


def check_verdict(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_VERDICT or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ToolError('verdict 须为不超过 %d 个字符、不含控制字符的文字，如 进步、持平、暂无' % MAX_VERDICT)
    return value.strip() or None


# ---------------- 工具（文档字符串即工具说明） ----------------
Pid = Annotated[str, Field(pattern=PID_PATTERN, description='学生匿名编号：S 加 4 位，如 S4K7Q（见 student_list）')]
OptionalPid = Annotated[str | None, Field(pattern=PID_PATTERN, description='学生匿名编号，如 S4K7Q；与 klass 二选一')]
Exam = Annotated[str, Field(pattern=EXAM_PATTERN, max_length=60, description='考次，如 周考02（见 archive_status 的 exams）')]
OptionalExam = Annotated[str | None, Field(pattern=EXAM_PATTERN, max_length=60, description='只留这一次考试，如 周考02；不给返回全部考试')]
Klass = Annotated[str | None, Field(pattern=KLASS_PATTERN, max_length=20, description='班级，精确匹配，如 高一13班（只含汉字、字母、数字）')]
Verdict = Annotated[str | None, Field(max_length=MAX_VERDICT, description='进步判定，子串匹配，如 进步、持平、退步、需要关注、暂无')]
Limit = Annotated[int, Field(ge=1, le=MAX_LIMIT, description='最多返回行数，默认 100，最大 500')]
IncludeUnits = Annotated[bool, Field(description='为 false 时去掉每次考试的逐题 units（总分、level、easy_loss 等照留），档案较长时先这样看')]
Page = Annotated[int, Field(ge=1, le=MAX_PAGE, description='第几页，1–20，默认 1；页数见返回的 pages 或档案 exams[].sheets')]


def archive_status() -> Result:
    """学生成长档案概况（读 索引.json，进程内只读，log_id 为空）。

    data：schema、generated_at 生成时间、algorithm 算法版本、method 算法说明（能力难度 L、误差、进步率怎么算）、
    exams[]（exam、date、full_total、n 人数、units 计分单元数、k 陡度、sem 测量误差、reliability 分半信度、source 数据来源）、
    classes 各班人数、student_count 学生人数，以及索引里的其他字段；逐人的行不在这里，用 student_list。
    档案只有匿名编号 pid，没有姓名、学号；要把编号换成姓名，用 student_roster（服务器上有名单时才有这个工具）。
    """
    index, warnings = load_index(require_root())
    data = {k: v for k, v in index.items() if k != 'students'}
    data['student_count'] = len(index.get('students') or [])
    return result(data, warnings)


def student_list(klass: Klass = None, verdict: Verdict = None, limit: Limit = DEFAULT_LIMIT) -> Result:
    """学生列表（读 索引.json 的 students 行，进程内只读）。

    每行原样返回：pid 匿名编号、klass 班级、exams 考试次数、latest 最近一次（exam、total 总分、L 能力难度、se 误差、flag 标记）、
    progress（verdict 判定、delta ΔL、rate 进步率、se）。klass 精确匹配班级，verdict 对进步判定做子串匹配，按索引顺序取前
    limit 行。data：total 符合条件的人数、count 返回行数、students[]。只有匿名编号 pid，没有姓名、学号。
    """
    klass = None if klass is None else check_klass(klass)
    verdict, limit = check_verdict(verdict), check_int(limit, 'limit', 1, MAX_LIMIT)
    index, warnings = load_index(require_root())
    if klass is not None and klass not in class_names(index):
        warnings.append(hide_digits('档案里没有班级 %s（现有：%s）' % (klass, '、'.join(class_names(index)) or '无')))
    rows = [r for r in index.get('students') or []
            if (klass is None or r.get('klass') == klass) and (verdict is None or verdict in verdict_of(r))]
    if len(rows) > limit:
        warnings.append('共 %d 行，只返回前 %d 行；可用 klass、verdict 收窄，或调大 limit（最大 %d）' % (len(rows), limit, MAX_LIMIT))
    return result({'total': len(rows), 'count': min(len(rows), limit), 'students': rows[:limit]}, warnings)


def student_profile(pid: Pid, exam: OptionalExam = None, include_units: IncludeUnits = True) -> Result:
    """一个学生的去标识成长档案（读 学生/<pid>.json，进程内只读）。

    data 为档案原样：pid、klass、generated_at；exams[]（exam、date、total、full_total、band 分数段、source、level（L 能力难度、
    se、k、units、flag）、units[] 逐题（id、label、type、full、score、d 难度值、expected 按 L 预期的得分率、lesson_id、topic、
    code 错因、evidence 依据）、easy_loss 该拿没拿的分、sheets 答题卡页）；progress（window、history、recent、previous、delta、
    rate、se、verdict、cumulative）；topics[] 探究点强弱（rate、residual 相对自己水平的偏差、state）；received[] 发过的同类题与
    重做；notes[]。exam 只留这一次考试（其余字段不变）；include_units=false 去掉逐题 units。答题卡图片用 student_sheet 看。
    只有匿名编号 pid，没有姓名、学号。
    评估时：单次考试的 L 误差约 ±0.08（见 level.se），相邻两次的差在误差内就说“持平”，不要说成进步或退步，以 verdict 为准；
    source 为“原卷识读（机器识读，待核对）”的分数还没经教师核对，引用时注明。
    """
    pid = check_pid(pid)
    exam = None if exam is None else check_exam(exam)
    if not isinstance(include_units, bool):
        raise ToolError('include_units 须为 true 或 false')
    profile, warnings = load_profile(require_root(), pid)
    exams = list(profile.get('exams') or [])
    if exam is not None:
        kept = [e for e in exams if isinstance(e, dict) and e.get('exam') == exam]
        if not kept:
            have = [e.get('exam') for e in exams if isinstance(e, dict) and isinstance(e.get('exam'), str)]
            raise fail('学生 %s 没有 %s 的记录（档案里有：%s）' % (pid, exam, '、'.join(have) or '无'))
        exams = kept
    if not include_units:
        exams = [{k: v for k, v in e.items() if k != 'units'} if isinstance(e, dict) else e for e in exams]
    return result(dict(profile, exams=exams), warnings)


def student_progress(pid: OptionalPid = None, klass: Klass = None) -> Result:
    """进步表（进程内只读）：给 pid 看一个学生，给 klass 看一个班，二选一。

    进步只和学生自己的过去比：能力难度 L（该生预期得一半分的那个难度值）近期平均减之前平均为 delta，rate = delta ÷ 之前平均，
    se 为合成误差，verdict 按 delta 与误差之比判定。给 pid：data 为 pid、klass、progress（window、n_exams、history[] 各次
    exam/L/se/total、recent、previous、delta、rate、se、verdict、cumulative）；给 klass：data 为 klass、count、students[]
    （pid、history、delta、rate、se、verdict），档案读不出的学生不列入并写进 warnings。都附 algorithm 与 method（索引里的算法
    说明）。只有匿名编号 pid，没有姓名、学号。
    评估时：单次考试的 L 误差约 ±0.08（见 level.se），相邻两次的差在误差内就说“持平”，不要说成进步或退步，以 verdict 为准；
    source 为“原卷识读（机器识读，待核对）”的分数还没经教师核对，引用时注明。
    """
    if (pid is None) == (klass is None):
        raise ToolError('pid 与 klass 二选一：给 pid 看一个学生（含 history），给 klass 看一个班每人的进步')
    pid = None if pid is None else check_pid(pid)
    klass = None if klass is None else check_klass(klass)
    root = require_root()
    index, warnings = load_index(root)
    meta = {'algorithm': index.get('algorithm'), 'method': index.get('method')}
    if pid is not None:
        profile, more = load_profile(root, pid)
        return result(dict({'pid': pid, 'klass': profile.get('klass'), 'progress': profile.get('progress')}, **meta), warnings + more)
    rows = [r for r in index.get('students') or [] if r.get('klass') == klass]
    if not rows:
        raise fail('档案里没有班级 %s（现有：%s）' % (klass, '、'.join(class_names(index)) or '无'))
    students, unreadable, bad, other_schema = [], [], 0, 0
    for row in rows:
        p = row.get('pid')
        if not isinstance(p, str) or not PID_RE.fullmatch(p):
            bad += 1
            continue
        try:
            profile, more = load_profile(root, p)
        except ToolError:
            unreadable.append(p)
            continue
        other_schema += bool(more)
        progress = profile.get('progress') if isinstance(profile.get('progress'), dict) else {}
        students.append(dict({'pid': p}, **{k: progress.get(k) for k in ('history', 'delta', 'rate', 'se', 'verdict')}))
    if unreadable:
        warnings.append('%d 名学生的档案读不出，未列入：%s' % (len(unreadable), '、'.join(unreadable)))
    if bad:
        warnings.append('索引里有 %d 行的编号格式不对，未列入' % bad)
    if other_schema:
        warnings.append('%d 份学生档案的 schema 不是 %s，按 %s 读取' % (other_schema, STUDENT_SCHEMA, STUDENT_SCHEMA))
    return result(dict({'klass': klass, 'count': len(students), 'students': students}, **meta), warnings)


def student_sheet(pid: Pid, exam: Exam, page: Page = 1) -> list[Image | str]:
    """一页遮挡了姓名栏的答题卡（读 答题卡/<考次>/<pid>-<页>.jpg，进程内只读）。

    返回两段内容：MCP 图片内容（image/jpeg，能看图的 agent 直接看卷面，找失分依据）；一段 JSON 文字，是与其他工具相同的信封，
    data 为 pid、exam、page、pages（该生这次考试的答题卡页数）、file（档案目录里的相对路径）。本工具没有结构化结果（SDK 对
    返回图片的工具不发布 output schema），信封只在文字里。该生这次考试没有答题卡时报错；单张图片不超过 3.75 MB。
    图片会经过 agent 所用的模型服务。只有匿名编号 pid，没有姓名、学号。
    """
    pid, exam, page = check_pid(pid), check_exam(exam), check_int(page, 'page', 1, MAX_PAGE)
    root = require_root()
    pages = sheet_pages(archive_path(root, SHEET_DIR, exam), pid)
    if not pages:
        raise ToolError('这次考试没有该生的答题卡')
    if page not in pages:
        raise ToolError('这次考试该生的答题卡只有第 %s 页，没有第 %d 页' % ('、'.join(map(str, pages)), page))
    name = '%s-%d.jpg' % (pid, page)
    path = archive_path(root, SHEET_DIR, exam, name)
    text = guarded(envelope({'pid': pid, 'exam': exam, 'page': page, 'pages': len(pages), 'file': '/'.join((SHEET_DIR, exam, name))}))
    try:
        if not os.path.isfile(path):
            raise ToolError('这次考试没有该生的答题卡')
        with open(path, 'rb') as f:
            blob = f.read(MAX_SHEET_BYTES + 1)
    except OSError as e:
        raise ToolError('无法读取答题卡图片（%s）' % type(e).__name__) from None
    if len(blob) > MAX_SHEET_BYTES:
        raise ToolError('答题卡图片超过 %g MB（base64 后会超出模型接口单张图片的上限），请在生成端压缩后再放进档案目录' % (MAX_SHEET_BYTES / 1048576))
    if not blob.startswith(JPEG_MAGIC):
        raise ToolError('答题卡文件不是 JPEG 图片，拒绝返回')
    return [Image(data=blob, format='jpeg'), text]


Query = Annotated[str | None, Field(pattern=QUERY_PATTERN, max_length=20,
                                   description='姓名（全名或其中几个字）、匿名编号或学号；不给则按 klass、pids 列出')]
Pids = Annotated[list[Annotated[str, Field(pattern=PID_PATTERN)]] | None,
                 Field(max_length=MAX_PIDS, description='一组匿名编号（如 student_list 返回的 pid），换成姓名；最多 100 个')]


def student_roster(query: Query = None, klass: Klass = None, pids: Pids = None, limit: Limit = DEFAULT_LIMIT) -> Result:
    """名单：姓名 ↔ 匿名编号 ↔ 班级（读服务器上的 名册映射.json，进程内只读）。

    老师说到学生姓名时，先用 query 查出 pid，再用 student_profile、student_progress、student_sheet；给 pids 把 student_list
    等返回的编号换成姓名；给 klass 列出全班。条件之间为“且”；query 先按全名精确匹配，没有再按其中几个字匹配，同名多人都列出。
    data：total 符合条件的人数、count 返回行数、students[]（pid、name 姓名、klass 班级、in_roster 是否仍在桌面花名册上）、
    updated 名单更新日期。学号只用于查找，不在结果里返回。
    这是真实姓名：老师 2026-09-28 说明服务器是私人服务器，同意把名单放上来；姓名会经过 agent 所用的模型服务。
    """
    if query is not None and (not isinstance(query, str) or not QUERY_RE.fullmatch(query.strip())):
        raise ToolError('query 须为姓名（全名或其中几个字）、匿名编号或学号：只含汉字、字母、数字或 ·，最长 20 个字符')
    klass = None if klass is None else check_klass(klass)
    if pids is not None:
        if not isinstance(pids, list) or len(pids) > MAX_PIDS:
            raise ToolError('pids 须为不超过 %d 个匿名编号的列表' % MAX_PIDS)
        pids = [check_pid(p, 'pids 里的编号') for p in pids]
    limit = check_int(limit, 'limit', 1, MAX_LIMIT)
    doc, rows, warnings = load_roster()
    if klass is not None:
        classes = sorted({r.get('klass') for r in rows if isinstance(r.get('klass'), str)})
        rows = [r for r in rows if r.get('klass') == klass]
        if not rows:
            warnings.append(hide_digits('名单里没有班级 %s（现有：%s）' % (klass, '、'.join(classes) or '无')))
    if pids is not None:
        want = dict.fromkeys(pids)
        rows = [r for r in rows if r['pid'] in want]
        missing = [p for p in want if p not in {r['pid'] for r in rows}]
        if missing:
            warnings.append('名单里没有这些编号：%s' % '、'.join(missing))
    if query is not None:
        q = query.strip()
        if PID_RE.fullmatch(q):
            rows = [r for r in rows if r['pid'] == q]
        elif q.isdigit():
            rows = [r for r in rows if str(r.get('sno') or '') == q]
        else:
            exact = [r for r in rows if r.get('name') == q]
            rows = exact or [r for r in rows if isinstance(r.get('name'), str) and q in r['name']]
        if not rows:
            warnings.append(hide_digits('名单里没有找到：%s' % q))
    out = [{'pid': r['pid'], 'name': r.get('name'), 'klass': r.get('klass'), 'in_roster': r.get('in_roster', True)} for r in rows]
    if len(out) > limit:
        warnings.append('共 %d 行，只返回前 %d 行；可用 klass、query 收窄，或调大 limit（最大 %d）' % (len(out), limit, MAX_LIMIT))
    return result({'total': len(out), 'count': min(len(out), limit), 'students': out[:limit], 'updated': doc.get('updated')}, warnings)


TOOLS = (
    (archive_status, '学生档案概况', READ_ONLY), (student_list, '学生列表', READ_ONLY),
    (student_profile, '学生成长档案', READ_ONLY), (student_progress, '学生进步表', READ_ONLY),
    (student_sheet, '答题卡图片', READ_ONLY),
)


ROSTER_TOOL = (student_roster, '学生名单（姓名 ↔ 编号）', READ_ONLY)


def gated(fn):
    """学生私有资料工具：设了 QB_ANALYSIS_FLAG 的机器上，试卷分析开关关着时拒绝调用（qbank/analysis_gate.py）；
    签名、说明、返回照原函数（functools.wraps，MCP 按原函数的参数生成 schema）。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        reason = analysis_gate.closed_reason()
        if reason:
            raise ToolError(reason)
        return fn(*args, **kwargs)
    return wrapper


def register(server, names=None):
    """mcp_server.build_server 的挂钩：QB_ARCHIVE_ROOT 非空且目录下有 索引.json 时注册 5 个只读工具；此时 QB_ROSTER_FILE 指向存在的
    名单文件就再注册 student_roster。返回注册的工具数；档案不可用时不动 server、返回 0（有名单也不注册）。
    工具都套上试卷分析开关（gated）：服务器上只有老师开了“试卷分析”才能读学生资料。"""
    if not archive_enabled():
        return 0
    tools = TOOLS + ((ROSTER_TOOL,) if roster_enabled() else ())
    if names is not None:
        tools = tuple(t for t in tools if t[0].__name__ in names)
    for fn, title, annotations in tools:
        server.add_tool(gated(fn), title=title, description=inspect.cleandoc(fn.__doc__), annotations=annotations)
    return len(tools)
