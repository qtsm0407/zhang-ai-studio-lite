"""mcp_server.py — qb 题库的 MCP 服务（官方 MCP Python SDK v2 的 MCPServer，即原 FastMCP）。

默认精简档 QB_MCP_PROFILE=core：基础 6 个，有考试私有根且写入开启时 7 个；加必要学生读取最多 10 个。
QB_MCP_PROFILE=full 显式恢复兼容清单（19 / 32 / 43，加档案与名单最多 49 个）。
课件制作走现有 skill；统计、诊断及旧入库维护走 qb-cli，不常驻 MCP。两档共用原有写入与隐私护栏。

    python3 -m qbank.mcp_server                                   stdio（默认）
    QB_MCP_TOKEN=<令牌> python3 -m qbank.mcp_server --transport http [--host 127.0.0.1] [--port 8081] [--allowed-host 主机:端口]

每个工具在子进程里运行一条白名单内的 qb 命令：[sys.executable, <仓库>/qb, …, --json]，cwd 为仓库根，
stdin 为空，超时 120 秒（考试命令 300 秒，render 1800 秒）；解析 qb 信封 {"ok","data","warnings","errors","log_id"}
作为结构化结果返回。返回码非 0 或 ok=false 时报工具错误（is_error），文字里带 qb 的 errors 与完整信封。用子进程而不在进程内
调用：qb 的 print 不会进入 stdio 协议流，每次调用照常写 日志/操作日志.jsonl。stdio 模式下 stdout 只有 MCP
消息，本模块的日志只写 stderr。

白名单分三类：
- 只读：bank stats/lessons/search/show/validate、source show/stats、classify report、doctor，以及在
  进程内读取 分类/探究点.json 的 topics。MCP 返回题目内容字段；LaTeX 导出由本机 CLI 或工作台选题篮完成。
- 入库：ingest tex/zip（LaTeX qitem / question-bank-agent ZIP 直通入库）、ingest draft/commit（Word 先转
  段落台账、核对归属决定后入库）；file 只接受原件根（originals_root）下的相对路径，由 qb 侧 resolve 后再次校验。
- 考试：exam list/show/from-docx/from-tex/from-zip/edit/pool、student scores/ingest、select、render、check、report。上传件只来自
  私有收件箱（<private_root>/收件箱/）或 base64（解码后 ≤ 20 MB，存进收件箱）；exam edit 固定 --by=agent。
  题池三工具（exam_pool_review / exam_pool_decide / exam_pool_add）不走 qb 子进程：在进程内调 qbank.exam_pool 的
  show_data、apply_decisions 与 qbank.exam_pool_add.pool_add（后两个固定 writer='agent'，只写 agent_review），
  确认码、写锁与 dry_run/confirm 两段式同一套机制。
写入工具一律两步：dry_run=true（默认）带 --dry-run 预演并返回确认码；dry_run=false 必须带有效确认码，否则不启动 qb。
确认码是进程随机密钥的 HMAC，绑定工具名、正式写入要执行的 argv、输入文件的 SHA-256、题库索引与考试文件的 size:mtime_ns，
30 分钟内有效、只能用一次，服务重启即全部作废。写入命令（含多步流程）串行。考试工具的返回把学生姓名换成学号，
summary 级（小题分、分析、核对）另去掉逐人明细。
不开放 ingest quanpin/workstation、ingest export-tex、classify 除 report/propose/commit 外的命令、student redo、log、
source fix/match、bank export/dedupe；qb exam decide 命令本身也不开放（网页/CLI 的教师路径）：MCP 的题池决定经
exam_pool_decide 在进程内调 apply_decisions(writer='agent')。

HTTP 用 SDK 的 Streamable HTTP（端点 /mcp，无状态，JSON 响应）。必须设置 QB_MCP_TOKEN（至少 16 个可见
ASCII 字符），否则拒绝启动；每个请求须带 Authorization: Bearer <令牌>，用 hmac.compare_digest 比对，
不符返回 401。Host/Origin 由 SDK 的 DNS 重绑定防护校验：监听本机地址时只放行 localhost，监听其他地址
须用 --allowed-host 列出客户端使用的 Host。依赖 requirements-mcp.txt（mcp==2.2.0，Python ≥ 3.10），
用法见 docs/qb-MCP服务.md。
"""
import argparse, base64, binascii, collections, contextlib, csv, datetime, functools, glob, hashlib, hmac, inspect, io, json, logging, math, os, re
import secrets, shutil, subprocess, sys, tempfile, threading, time, unicodedata, zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from qbank import bank as Q
from qbank import exam_pool as P
from qbank import exam_feedback as F
from qbank.envelope import CliError

log = logging.getLogger('qbank.mcp_server')

ROOT = Q.ROOT
QB_SCRIPT = os.path.join(ROOT, 'qb')
WORKSPACE_SCRIPT = os.path.join(ROOT, 'workspace.py')    # 资料目录查找（find / catalog_overview）经它的 search 子命令
FIND_TIMEOUT = 60                     # 秒；索引过期时查询前要先重建（约 0.5 秒），留足余量
FIND_KINDS = ('资料', '题组', '考次')
FIND_TYPES = ('备课稿', '课件', '学案', '习题', '试卷', '讲义', '教材')
THEME_ID = re.compile(r'^[a-z][a-z0-9-]{1,30}$')     # 课件主题 id（主题库/主题/<id>.json），与 workspace_themes 一致
COURSE_SEGMENT = re.compile(r'^[\w\u4e00-\u9fff（）()·、，. +-]+$')   # 课程/ 下每一层的名字
MAX_COURSE_SOURCE = 600 * 1024                       # 源课件上限（字节），与 workspace_themes.MAX_SOURCE_BYTES 一致
MATERIAL_MAX_BYTES = 11 << 20                       # material_upload 解码后的上限：base64 正文要过公网反代（每个请求 16 MB）
MATERIAL_MAX_B64 = (MATERIAL_MAX_BYTES // 3 + 1) * 4
UPLOAD_TIMEOUT = 90                                 # 秒；Word/PPT 预览在后台转，这次调用只写文件与目录
SET_PATTERN = r'^[a-z]{2,8}(-[0-9A-Za-z.]{1,20}){0,3}$'              # 题组编号（bank lessons 的 file_id），如 lx-gd03、dx-2.2-1、zx-a03
SET_RE = re.compile(SET_PATTERN)
QB_TIMEOUT = 120                      # 秒；超时即终止 qb 子进程
EXAM_TIMEOUT = 300                    # 考试与分析命令（摘题编译、建池、录入、选题、核对、报表）
INGEST_TIMEOUT = 900                  # 学科网抽取加逐题编译（一次最多 MAX_ZXXK_CODES 份）、公式对照页
MAX_ZXXK_CODES = 8
RENDER_TIMEOUT = 1800                 # render 逐人编译学生版与教师版 PDF
MAX_PARALLEL = 4                      # 同时运行的 qb 子进程上限（兼作限流）
TOKEN_ENV = 'QB_MCP_TOKEN'
WRITE_ENV = 'QB_MCP_ENABLE_WRITE'
PROFILE_ENV = 'QB_MCP_PROFILE'
EXAM_ROOT_ENV = 'QB_EXAM_ROOT'        # 公开根 考试/ 的覆盖（与 qbank.exam_pool 一致，测试用）
DEFAULT_PORT = 8081                   # 8080 已给 workspace.py serve
SERVER_VERSION = '1.2'
ID_PATTERN = r'^[A-Za-z0-9][A-Za-z0-9._:()\-]{0,80}$'
ID_RE = re.compile(ID_PATTERN)
SECTION_RE = re.compile(r'[0-9]{1,2}(\.[0-9]{1,2}){1,3}')
SECTION_PATTERN = r'^[0-9]{1,2}(\.[0-9]{1,2}){1,3}$'
PREFIX_PATTERN = r'^[a-z]{2,8}$'
PREFIX_RE = re.compile(PREFIX_PATTERN)
TOKEN_RE = re.compile(r'[\x21-\x7e]{16,}')
CODE_PATTERN = r'^[A-Za-z0-9一-鿿][A-Za-z0-9一-鿿_.\-]{0,59}$'     # 与 ingest.SAFE_ID 一致，限长 60
CODE_RE = re.compile(CODE_PATTERN)
EXAM_PATTERN, EXAM_RE = CODE_PATTERN, CODE_RE                      # 考次名：与 exam_pool.SAFE_EXAM 一致
ITEM_PATTERN = r'^[A-Za-z0-9][A-Za-z0-9_.\-]{0,39}$'               # 试卷题号，如 q05、q17-2
ITEM_RE = re.compile(ITEM_PATTERN)
SNO_PATTERN = r'^[A-Za-z0-9][A-Za-z0-9_\-]{0,31}$'                  # 学号
SNO_RE = re.compile(SNO_PATTERN)
CLASS_PATTERN = r'^[A-Za-z0-9一-鿿][A-Za-z0-9一-鿿()（）_\-]{0,19}$'  # 班级，如 高一13班
CLASS_RE = re.compile(CLASS_PATTERN)
DATE_PATTERN = r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
DIFFICULTIES = ('基础', '中档', '较难')
EXAM_DIFFICULTIES = ('基础', '中档', '较难', '压轴')
DEFAULT_SEARCH_LIMIT, MAX_SEARCH_LIMIT = 50, 500
MAX_SHOW_IDS, MAX_VALIDATE_IDS = 50, 200
ENVELOPE_KEYS = frozenset({'ok', 'data', 'warnings', 'errors', 'log_id'})
EXIT_MEANING = {1: '校验未通过', 2: '输入错误', 3: '环境问题', 130: '已中断'}
MAX_ERROR_DETAIL = 6000
LOOPBACK_HOSTS = ('127.0.0.1', 'localhost', '::1')
CN_NUMERALS = {c: i for i, c in enumerate('一二三四五六七八九十', 1)}
PAPER_EXTS, ANSWER_EXTS, SCORE_EXTS = ('.docx', '.tex', '.zip'), ('.docx',), ('.csv', '.xlsx')
PRIVATE_SCORE_FILES = ('考卷.json', '得分表.csv', '成绩与错因.csv')    # 录入与分析要盯的私有考卷文件
SHOW_LATEX_FIELDS = ('stem_latex', 'part_latex', 'answer_latex', 'solution_latex')
TEX_UPLOAD_LIMIT = 'LaTeX 试卷走 exam from-tex：分值、探究点与答案写在 qitem 里，不接受答案文件、date、scope；登记后用 exam_edit 补 date、scope'
CONFIRM_TTL = 1800                    # 秒；确认码有效期
MAX_ISSUED = 256                      # 进程内记住的已签发确认码（只用来说明哪一项变了）
CONFIRM_RE = re.compile(r'([0-9a-f]{1,12})-([0-9a-f]{32})')
MAX_UPLOAD_BYTES = 20 * 1024 * 1024   # base64 上传解码后的上限
MAX_BASE64_CHARS = 30_000_000         # 参数层的粗上限（允许换行）；精确上限按解码后字节数
MAX_UPLOAD_SUFFIX = 99                # 收件箱同名不同内容时最多试到 名称-99
MAX_TABLE_MEMBER = 100 * 1024 * 1024  # 读 XLSX 找姓名时，单个成员解压后的上限
MAX_TEX_TEXT_BYTES = 200 * 1024       # ingest_tex 的 content_text 上限（UTF-8 编码后的字节数）

# 白名单：命令 → 允许的选项名。值一律写成 --选项=值；位置参数（ID、章号、前缀、文件路径、小节号、学号）已校验，不会以 - 开头。
ALLOWED_COMMANDS = {
    ('bank', 'stats'): frozenset(),
    ('bank', 'lessons'): frozenset({'--chapter'}),
    ('bank', 'search'): frozenset({'--chapter', '--section', '--lesson', '--type', '--difficulty', '--module', '--knowledge',
                                   '--topic', '--keyword', '--prefix', '--set', '--usable', '--limit'}),
    ('bank', 'show'): frozenset(),
    ('bank', 'tex'): frozenset({'--mode', '--numbered', '--source', '--standalone', '--template', '--title', '--subtitle', '--strip-origin'}),
    ('bank', 'validate'): frozenset(),
    ('source', 'show'): frozenset(),
    ('source', 'stats'): frozenset(),
    ('classify', 'report'): frozenset({'--chapters'}),
    ('classify', 'propose'): frozenset({'--pending', '--limit', '--out', '--chapters'}),   # 只写 scratch/分类决定/ 的临时包
    ('classify', 'commit'): frozenset({'--dry-run'}),                                     # 决定文件由 classify_commit 写在 scratch/分类决定/
    ('classify', 'topic-add'): frozenset({'--dry-run', '--summary', '--section', '--lesson', '--method', '--pattern', '--pitfall', '--sub', '--reason'}),
    ('doctor',): frozenset(),
    ('ingest', 'tex'): frozenset({'--dry-run'}),
    ('ingest', 'zip'): frozenset({'--dry-run'}),
    ('ingest', 'draft'): frozenset({'--code', '--dry-run'}),
    ('ingest', 'commit'): frozenset({'--code', '--dry-run'}),
    ('ingest', 'batch'): frozenset({'--apply', '--batch'}),                  # 不开放 --no-compile：可用题数要准
    ('ingest', 'zxxk'): frozenset({'--codes', '--dry-run'}),                 # 不开放 --allow-id-change：旧 ID 消失要教师决定，走命令行
    ('ingest', 'remove'): frozenset({'--code', '--dry-run'}),                # 不开放 --force：题目被引用时只能走命令行
    ('ingest', 'audit-formulas'): frozenset({'--code', '--limit', '--seed', '--all'}),
    ('bank', 'reindex'): frozenset({'--dry-run'}),
    ('exam', 'list'): frozenset(),
    ('exam', 'show'): frozenset({'--exam'}),
    ('exam', 'from-docx'): frozenset({'--exam', '--paper', '--answers', '--date', '--scope', '--force', '--archive-original', '--dry-run'}),
    ('exam', 'from-tex'): frozenset({'--exam', '--force', '--archive-original', '--dry-run'}),
    ('exam', 'from-zip'): frozenset({'--exam', '--scope', '--force', '--archive-original', '--dry-run'}),
    ('exam', 'edit'): frozenset({'--exam', '--item', '--lesson-id', '--topic', '--full', '--final', '--difficulty', '--answer-latex',
                                 '--solution-latex', '--full-total', '--date', '--scope', '--by', '--unmatched', '--dry-run'}),
    ('exam', 'pool'): frozenset({'--exam', '--dry-run'}),
    ('student', 'scores'): frozenset({'--exam', '--file', '--dry-run'}),
    ('student', 'ingest'): frozenset({'--exam', '--dry-run'}),
    ('select',): frozenset({'--exam', '--class', '--students'}),
    ('render',): frozenset({'--exam', '--register', '--dry-run'}),
    ('check',): frozenset({'--exam'}),
    ('report',): frozenset({'--exam'}),
}
PINNED_VALUES = {('exam', 'edit'): {'--by': 'agent'}}       # MCP 的修改只能记为 agent，不能冒充教师确认
SINGLE_COMMANDS = ('doctor', 'select', 'render', 'check', 'report')     # 没有子命令的组
INGEST_COMMANDS = (frozenset(k for k in ALLOWED_COMMANDS if k[0] == 'ingest')
                   | {('bank', 'reindex'), ('classify', 'propose'), ('classify', 'commit'), ('classify', 'topic-add')})   # 需要写入开关、串行执行
EXAM_COMMANDS = frozenset(k for k in ALLOWED_COMMANDS if k[0] in ('exam', 'student') or k[0] in SINGLE_COMMANDS[1:])
WRITE_COMMANDS = INGEST_COMMANDS | (EXAM_COMMANDS - {('exam', 'list'), ('exam', 'show')})     # 会写文件的命令，串行执行

READ_ONLY_INSTRUCTIONS = """qb 高中数学题库（全品学练考必修第一册 RJA、学科网、工作站导入题）与教学资料目录的查询服务。
- 先查再答：用户提到任何资料、试卷、题组或考次的名字、简称或编号（如“滚动3”“周考02”“第三章测评卷”“正切导学案”），
  或说“那份”“上次那张卷子”，先调用 find；find 没找到才能说“没有”，并报出它给的相近结果。不要凭记忆猜资料名。
  想知道“有哪些资料”时用 catalog_overview（只给数量、书架、系列名），不要试图列出全部资料。
- 分工：find 定位资料（教学资料目录）、题组（题库里的一份练习/课时，set 编号）与考次；拿到题组 set 后用
  bank_search(set=[...]) 取整组题目；按知识点、题型、探究点、题干文字找题用 bank_search；考试相关用 exam_*（有时才有）。
  同名的题组常有两份（练习册 lx- 与备用题库 by-），都列给用户或问清要哪一份。
- 只读工具：查找资料、检索、查看题目内容、核对 ID、来源与分类覆盖报告、环境检查、探究点词表；不接触学生资料。
- 引用题目只用题库 ID；选题或出卷只能用可用题（usable=true），交付前用 bank_validate 确认全部 ID 都在 ok 中。
- 探究点用 (lesson_id, topic) 唯一定位，合法取值见 topics；topic_by 为 rule/knn/agent 时注明机器来源。
  用户授权的高/中置信度 agent 标签按配置直接使用，无需逐题教师确认；仍保留 by=agent、confirmed=false，低置信度待处理。
  教师发现错误时在网页“修改标签”。开了写入的连接（服务器上的 qb-remote、qb-server）另有分类标注工具 classify_propose /
  classify_commit（见写入说明）；只能从候选里选，不能冒充教师或覆盖教师、原书与金标。
- 难度为规则推断；不得编造答案或解析，没有 solution 的题写“原书未给出”。
- 反馈待办：exam_feedback 默认跨考次分页读取 open 记录（每页 20 条）。先读冻结的 teacher_reason、paper 与 candidate，
  再与教师讨论原因和后续优化；没有理由的记录先等教师填写。反馈不自动授权修改代码、技能、标签或题池。
- 课件默认同时交付可编辑 PPTX 与 LaTeX/Beamer 静态 PDF（16:9）及完整源码包；theme_list 返回当前素材与样张清单，数量以结果为准。
  PPT 必须由 agent 先独立规划教学内容，再从空白演示文稿逐页自主设计，不套现有主题、POTX、母版、固定卡片，不强制固定 JSON 页型。
  PPT 公式必须为和 Word 同类、可编辑的原生 OMML（真实 m:oMath）；普通文本、LaTeX 字符串、公式图片或 text+tex 配对均不能替代。
  本机可用 python3 工具/pptx_omml.py source.pptx formulas.json --out output.pptx 写入公式，再检查原生公式与逐页视觉结果。
  theme_components(format="pptx") 取自主设计和公式规范；theme_show 的 PPT 下载是设计参考/历史模板，不是新课件的必套版式。
  theme pptx / theme slides 仅用于用户明确要求的历史复现，不是默认生成流程；LaTeX 可继续用 theme beamer 复用现有主题包，默认与 PPT 内容一致。
  只有用户明确只要 PPT/PPTX 或只要 LaTeX/PDF 时，才生成对应单格式。theme_components/show 的 format=beamer 默认值仅用于兼容旧资料查询，
  不表示默认只生成 PDF；formats 列支持的查询格式，default_outputs 列默认交付 PPTX、TeX、PDF。
  先讲方法和例题，再放涉及这些方法的汇总、对照表或小结（总结后置，按内容性质判断，不因标题叫“方法”而提前）。
  题目与解析静态分页，保留主题角色与配色、自然留白供课堂批注；不做动态揭示，不把多页内容缩成一页。
  “做课件/PPT/课堂演示/生动一点”均不表示要动画；不主动附送 generative_ui HTML 小组件、动画网页、GIF 或视频。
  只有用户本次明确要求动画时才制作指定部分；指定 HTML 格式本身不等于要求动画。
  明确只要 LaTeX/PDF 时用 python3 workspace.py theme beamer [source.tex] --theme ID --out DIR；无仓库时下载固定可信源码包，
  在本机用 XeLaTeX 编译。源码包 GET /api/theme/sample?id=<id>&format=zip，样张同一路径 format=pdf，均沿用工作台登录认证。
  PPT 设计示例/历史 POTX 固定下载使用同一路径 format=pptx / format=potx；没有 POTX 时不要求补做模板。
  MCP 不接受任意 TeX 在服务器编译，也不远程编译 PPTX；本机逐页验收后，仅在用户已明确授权上传服务器时用 material_upload 上传 PDF/PPTX。
  只有用户明确要 HTML 时才用 theme_components(format="html")、theme_show(id, format="html")、theme_source 和 theme_build：
  旧 HTML 保留单文件离线构建与互动能力，theme_build 只生成 HTML，不生成 PDF；连接远程 MCP 构建同样须已有上传授权。
- 试卷、练习、讲义的 LaTeX：工作台选题篮可以导出；MCP 不提供 LaTeX 导出工具。本机有仓库时用 CLI（bank-tex 技能）：
  python3 qb bank tex <题号…> --template dailytest3 [--title 标题 --subtitle 副标题 --strip-origin] --out 文件.tex，
  给学生的卷子加 --strip-origin（不括注出处，并去掉题干里的“（2026·高一·北京·期中）”之类原题出处）；主题清单 python3 qb bank themes。
  显式 HTML 中按用户要求保留的互动脚本由浏览器沙盒隔离；这不改变静态课件默认值（课件里别用 fetch 读工作台的文件）。
- PDF 编排：内部题库 ID 只用于引用、导出清单与核验，保留 JSON 的 id；PDF 只显示阅读编号，如 18(1)-3，
  不把题库题号、内部 ID 或 active/usable 等技术状态拼进标题、题干或 qsource。题目框只放题干、小问、选项、题图，答案框单独放答案与解析。
  优先使用 bank_show 的 question_latex 完整题面（含小问、选项、题图），不手拼 stem；subparts[].latex 是字符串，不是含 latex 的对象。
  bank tex --standalone 与 bank wrap 默认 dailytest3，--out 会复制所需主题依赖；JSON 的 assets 与题图 media 分开。
  试卷分析集中题目总集显式用 --template exam-analysis。题图文件仍通过 CLI bank tex 返回的 media 清单定位和复制。正式 bank wrap --manifest 会逐题检查完整题面，
  每个引用须占独立 question/simquestion 块并保留标准题面片段（允许空白、注释与 --strip-origin 差异）；答案重述不计入题面。
  此检查不解释任意自定义 TeX；自定义题框须先映射为标准环境，无清单的 wrap 只做封装，不代表内容验收。
  qb 内置模板的内部接口：教师版先结束 question/simquestion，再用同层 answerblock{显示编号} 包住 qanswer/qsolution。
  用户自带主题/.cls：先读主题提供的能力文档和示例，工作台按公开命令与环境映射生成正文，必要时在项目侧加薄适配层；
  不要求主题改名或新增 answerblock。主题缺少的能力如实说明，不假定支持。
  答案和解析保持现有字段分离，不回填进题干；同类题的显示编号与对应原卷小问一起保存在清单中。
- 上传资料：本机做好的 PDF、Word、PPT、HTML、Markdown 用 material_upload(name, type, book, chapter, content_base64 或
  content_text) 放进工作台资料库（上传/<教材>/<第N章>/<类型>/，按参数归类）；只能新增或替换（同名要 replace=true，先问老师），
  不能删除，删除只在网页上做。经 MCP 单个文件不超过 11 MB（更大的在网页上传，或用本机「上传到服务器」）；Word/PPT 的预览在后台转。
- 结果是 qb 信封 {ok,data,warnings,errors,log_id}；qb 返回码非 0 时工具报错并附信封。"""
WRITE_INSTRUCTIONS = """\n- 入库工具：ingest_tex / ingest_zip 把 qitem LaTeX 或 question-bank-agent ZIP 直接入库；file 收原件根（originals_root）下的相对路径，
  也能直传（免 scp）：ingest_tex 收 content_text（qitem LaTeX 纯文本，≤200 KB；带题图的题必须走 ZIP）或 content_base64 + filename（.tex），
  ingest_zip 收 zip_base64 + zip_filename（≤20 MB）；直传件先落 收件箱/批量入库/（同名同内容复用，同名不同内容另存 -2），确认码绑定落盘副本。
  ingest_draft 把 Word 转成段落台账，人工核对归属决定后用 ingest_commit 入库（这两个只收 file）。学科网资料先在
  题库/来源清单/学科网.json 登记，再用 ingest_zxxk 按代号预演、写入（被引用的旧 ID 对不上时拒绝，需教师在命令行决定）；
  整个压缩包用 ingest_batch（收件箱或 ~/Downloads 里的 zip，或直接 zip_base64 + zip_filename 上传（≤20 MB），免 scp；预演后凭确认码写入），
  audit_formulas 出 MathType 公式对照页供教师抽查，ingest_remove 退回一份，bank_reindex 在索引与题库文件不一致时重建。
  不能选题、出卷（考试工具另有）。
- 分类标注：classify_propose 取一批待判题与候选探究点，逐题读题干后用 classify_commit 提交；只能从该题 candidates 里选，
  reason 用“”引用题干原文，拿不准给 confidence=低（留待处理）；教师改过、原书自带、金标准里的题会被跳过。
- 新建标签：classify_topic_add 允许 agent 新增词表探究点（综合分类固定 lesson_id=cx-comprehensive，可带 subs 小分类），
  只写词表，不自动给题目打标；新标签为 source=agent、confirmed=false，先预演再确认写入。
- 反馈处理：exam_feedback_update 固定 agent，只写 done/reopen 回执，不能改教师理由。先读冻结证据并完成核验，
  再带 expected_revision、summary 和 evidence 标 done；不能验证时保持待办，不以计划或口头承诺冒充完成。
- 写入一律两步：先预演（dry_run=true，默认，只校验、不写文件）拿到 confirm 确认码，核对预演结果后用相同参数加 dry_run=false
  与 confirm 正式写入。确认码 30 分钟内有效、只能用一次；服务重启、参数不同，或输入文件、题库索引（考试工具还有考试文件）
  在预演后变化，确认码都会作废，需要重新预演。正式写入失败后也要重新预演。"""
EXAM_INSTRUCTIONS = """\n- 考试工具（本机有私有资料时才出现）：exam_list / exam_show 看考次、评分卡、题池与匿名统计；exam_upload 上传试卷（Word 或
  qitem LaTeX）摘题登记；exam_edit 逐题核对探究点（取 topics 里的 (lesson_id, topic)；词表确实没有合适项时用 unmatched=true
  标「未匹配探究点」，题池按题干相似度兜底）、分值、压轴、预估难度、答案（只来自
  参考答案，没有就写“原书未给出”），修改记为 by=agent、待教师确认；exam_pool_build 建同类题池并发布公开部分（题池的确认、
  排除、星级由教师在网页上做）；answers_upload 上传小题分表；analysis_run 选题、出 PDF、核对、班级报告；analysis_status
  看进度与核对结果。上传件放私有收件箱（<private_root>/收件箱/），或用 content_base64 + filename（解码后不超过 20 MB）。
  返回里学生只以学号出现，逐人成绩与明细不返回；个人分析 PDF 只在本机私有目录。
- 同类题导出：先筛 exam_show 候选 active=true，再以 bank_validate 核对 usable；逐题核实对应小问和解题方法，
  不能只取标签相同或排序前 N 道。清单保留匹配理由、对应小问与缺口；重导重新检查 active/usable。
- 题池人工调整三件套（AI 语义预审，固定 by=agent 只写 agent_review，教师字段不可伪造）：exam_pool_review 按题读原卷题干与
  候选全部证据（score_parts、keywords、生效值 status/by/stars、agent_review 与 teacher 双字段、pool_stale）；
  exam_pool_decide 批量落审核意见（必填 reason 与 confidence；低置信永远仅建议、第二层 AI 确认不生效、题池不足如实报缺）；
  题不够时 exam_pool_add 把手上的题贴成 LaTeX 录入题库并挂池（只收文本，Word/图片先转录；解答只能来自参考答案或本人解答，
  留空渲染“原书未给出。”）。网页与 CLI 的单条决定仍走教师字段。"""
INSTRUCTIONS = READ_ONLY_INSTRUCTIONS + WRITE_INSTRUCTIONS + EXAM_INSTRUCTIONS

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
OVERWRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)  # 会改写私有考卷、题池或学情文件
# 课件构建：只写 课程/ 下主题库生成的课件（已有同名要 overwrite=true），不碰题库、考试与学生资料；同样的输入得到同样的文件。
COURSEWARE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)


class QbEnvelope(BaseModel):
    """qb --json 信封（与 qbank/envelope.py 一致）。"""
    ok: bool = Field(description='qb 是否成功；工具只在成功时返回信封，失败时报工具错误')
    data: Any = Field(default=None, description='命令结果，结构见各工具说明')
    warnings: list[str] = Field(default_factory=list, description='qb 警告')
    errors: list[str] = Field(default_factory=list, description='qb 错误（成功时为空）')
    log_id: str | None = Field(default=None, description='qb 操作日志编号（日志/操作日志.jsonl）；topics 在进程内读取，没有编号')


class QbWriteEnvelope(QbEnvelope):
    """写入工具的返回：qb 信封（多步工具为汇总信封）加预演确认码。"""
    dry_run: bool = Field(description='本次是否只是预演（true 时没有写题库、考卷、题池或学情文件）')
    confirm: str | None = Field(default=None, description='预演通过后的确认码：用相同参数加 dry_run=false 原样传回才正式写入；30 分钟内有效、只能用一次')
    confirm_expires_at: str | None = Field(default=None, description='确认码过期时间（本机时区 ISO 8601）')
    inbox: dict[str, str] | None = Field(default=None, description='上传类工具：本次文件在私有收件箱里的相对路径（参数名 → 路径）；正式写入可改传 file=该路径，不必重传 base64')


Result = Annotated[CallToolResult, QbEnvelope]
WriteResult = Annotated[CallToolResult, QbWriteEnvelope]


# ---------------- 参数校验与 argv 构造（纯函数，不启动进程） ----------------
def check_ids(ids, limit, name='ids'):
    if isinstance(ids, (str, bytes)) or not isinstance(ids, (list, tuple)):
        raise ToolError(f'{name} 须为题目 ID 列表')
    ids = list(ids)
    if not ids:
        raise ToolError(f'{name} 不能为空')
    if len(ids) > limit:
        raise ToolError(f'{name} 一次最多 {limit} 个，收到 {len(ids)} 个')
    bad = [i for i in ids if not isinstance(i, str) or not ID_RE.fullmatch(i)]
    if bad:
        raise ToolError('题目 ID 格式不对（字母或数字开头，只含字母、数字和 . _ : ( ) -，最长 81 个字符）：%s'
                        % '、'.join(repr(b) for b in bad[:5]))
    return ids


def check_int(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ToolError(f'{name} 须为 {low}–{high} 的整数，收到 {value!r}')
    return value


def check_text(value, name, max_len):
    """可选自由文本：空串视为未给；限长、禁控制字符。它作为单独的 argv 项传给 qb，不经过 shell。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ToolError(f'{name} 须为字符串')
    value = value.strip()
    if not value:
        return None
    if len(value) > max_len:
        raise ToolError(f'{name} 最长 {max_len} 个字符')
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ToolError(f'{name} 不能含控制字符')
    return value


def check_list(values, name, limit):
    if values is None:
        return []
    if isinstance(values, (str, bytes)) or not isinstance(values, (list, tuple)):
        raise ToolError(f'{name} 须为列表')
    if len(values) > limit:
        raise ToolError(f'{name} 最多 {limit} 项')
    return list(values)


def chapter_values(values, name):
    return [str(check_int(c, name, 1, 20)) for c in check_list(values, name, 10)]


def lessons_args(chapter=None):
    args = ['bank', 'lessons']
    if chapter is not None:
        args.append('--chapter=%d' % check_int(chapter, 'chapter', 1, 20))
    return args


def search_args(chapter=None, section=None, lesson=None, type=None, difficulty=None, module=None, knowledge=None,
                topic=None, keyword=None, keyword_regex=False, prefix=None, usable=False, limit=DEFAULT_SEARCH_LIMIT, set=None):
    args = ['bank', 'search']
    chapters = chapter_values(chapter, 'chapter')
    if chapters:
        args += ['--chapter', *chapters]
    section = check_text(section, 'section', 20)
    if section:
        if not SECTION_RE.fullmatch(section):
            raise ToolError('section 须为小节号，如 2.2、1.4.1')
        args.append('--section=' + section)
    if lesson is not None:
        args.append('--lesson=%d' % check_int(lesson, 'lesson', 1, 9))
    for name, value, max_len in (('type', type, 20), ('module', module, 60), ('knowledge', knowledge, 100), ('topic', topic, 60)):
        value = check_text(value, name, max_len)
        if value:
            args.append('--%s=%s' % (name, value))
    if difficulty is not None:
        if difficulty not in DIFFICULTIES:
            raise ToolError('difficulty 只能是 %s' % '、'.join(DIFFICULTIES))
        args.append('--difficulty=' + difficulty)
    keyword = check_text(keyword, 'keyword', 100)
    if keyword:
        pattern = keyword if keyword_regex else re.escape(keyword)   # qb 用 re.search；默认按字面匹配
        try:
            re.compile(pattern)
        except re.error as e:
            raise ToolError(f'keyword 不是合法的正则表达式：{e}') from None
        args.append('--keyword=' + pattern)
    prefixes = check_list(prefix, 'prefix', 10)
    bad = [p for p in prefixes if not isinstance(p, str) or not PREFIX_RE.fullmatch(p)]
    if bad:
        raise ToolError('prefix 须为 2–8 个小写字母，如 lx、by：%s' % '、'.join(repr(b) for b in bad[:5]))
    if prefixes:
        args += ['--prefix', *prefixes]
    sets = check_list(set, 'set', 10)
    bad = [v for v in sets if not isinstance(v, str) or not SET_RE.fullmatch(v)]
    if bad:
        raise ToolError('set 须为题组编号（find 或 bank_lessons 给出的 set / file_id），如 lx-gd03、dx-2.2-1：%s' % '、'.join(repr(b) for b in bad[:5]))
    if sets:
        args += ['--set', *sets]
    if usable:
        args.append('--usable')
    args.append('--limit=%d' % check_int(limit, 'limit', 1, MAX_SEARCH_LIMIT))
    return args


def show_args(ids):
    return ['bank', 'show', *check_ids(ids, MAX_SHOW_IDS)]


def validate_args(ids):
    return ['bank', 'validate', *check_ids(ids, MAX_VALIDATE_IDS)]


def source_show_args(ids):
    return ['source', 'show', *check_ids(ids, MAX_SHOW_IDS)]


def report_args(chapters=None):
    values = chapter_values(chapters, 'chapters')
    return ['classify', 'report'] + (['--chapters', *values] if values else [])


def originals_file(value):
    """入库原件：相对 originals_root 的相对路径 → 绝对路径。qb 侧 resolve 后还会再校验必须位于原件根下。"""
    value = check_text(value, 'file', 400)
    if not value:
        raise ToolError('file 不能为空')
    if value.startswith('/') or '\\' in value or ':' in value:
        raise ToolError('file 须为相对原件根（originals_root）的相对路径，如 备课/xx/xxx.docx')
    if any(p in ('', '.', '..') for p in value.split('/')):
        raise ToolError('file 含非法路径段（空段、. 或 ..）')
    root = Q.originals_root()
    if not root:
        raise ToolError('未配置 originals_root，无法入库')
    return os.path.join(root, value)


def check_code(value):
    value = check_text(value, 'code', 60)
    if not value or not CODE_RE.fullmatch(value) or value in ('.', '..'):
        raise ToolError('code 须以字母、数字或汉字开头，只含字母、数字、汉字和 _ . -，最长 60 个字符：%r' % value)
    return value


def _write_flag(args, dry_run):
    if dry_run:
        args.append('--dry-run')
    return args


def ingest_tex_args(file, dry_run=True):
    return _write_flag(['ingest', 'tex', originals_file(file)], dry_run)


def ingest_zip_args(file, dry_run=True):
    return _write_flag(['ingest', 'zip', originals_file(file)], dry_run)


def ingest_draft_args(file, code, dry_run=True):
    return _write_flag(['ingest', 'draft', originals_file(file), '--code=' + check_code(code)], dry_run)


def ingest_commit_args(code, dry_run=True):
    return _write_flag(['ingest', 'commit', '--code=' + check_code(code)], dry_run)


ZXXK_CODE_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.\-]{0,19}')


def zxxk_code(value):
    value = check_text(value, 'code', 20)
    if not value or not ZXXK_CODE_RE.fullmatch(value):
        raise ToolError('学科网清单代号须为字母或数字开头、只含字母、数字和 _ . -，最长 20 个字符，如 a33：%r' % value)
    return value


def zxxk_codes(values):
    codes = [zxxk_code(v) for v in check_list(values, 'codes', MAX_ZXXK_CODES)]
    if not codes:
        raise ToolError('codes 不能为空：一次处理 1–%d 份学科网清单里的文档' % MAX_ZXXK_CODES)
    if len(set(codes)) != len(codes):
        raise ToolError('codes 有重复')
    return codes


def ingest_zxxk_args(codes, dry_run=True):
    return _write_flag(['ingest', 'zxxk', '--codes', *zxxk_codes(codes)], dry_run)


def ingest_remove_args(code, dry_run=True):
    return _write_flag(['ingest', 'remove', '--code=' + zxxk_code(code)], dry_run)


def audit_formulas_args(code, limit=40, seed=0, all_formulas=False):
    args = ['ingest', 'audit-formulas', '--code=' + zxxk_code(code)]
    if all_formulas:
        return args + ['--all']
    return args + ['--limit=%d' % check_int(limit, 'limit', 1, 500), '--seed=%d' % check_int(seed, 'seed', 0, 1_000_000)]


BATCH_NAME_RE = re.compile(r'[0-9A-Za-z一-鿿][0-9A-Za-z一-鿿_.\-]{0,39}')


def import_dirs():
    """批量入库的导入目录（只读，默认 ~/Downloads；配置 ingest.import_dirs）。"""
    dirs = (Q.config().get('ingest') or {}).get('import_dirs') or ['~/Downloads']
    return [os.path.abspath(os.path.expanduser(d)) for d in dirs]


def _batch_dedup_save(dest_dir, name, digest, write_fn):
    """收件箱/批量入库 唯一落盘：同名同内容复用，同名不同内容另存 名称-2。"""
    os.makedirs(dest_dir, exist_ok=True)
    stem, ext = os.path.splitext(name)
    for n in range(1, MAX_UPLOAD_SUFFIX + 1):
        dest = os.path.join(dest_dir, name if n == 1 else '%s-%d%s' % (stem, n, ext))
        if not os.path.exists(dest):
            write_fn(dest)
            return dest
        if file_sha256(dest) == digest:
            return dest
    raise ToolError('收件箱里同名文件过多：%s' % name)


def upload_zip_blob(zip_base64, zip_filename):
    """base64 直传的压缩包落 收件箱/批量入库/：同名同内容复用，同名不同内容另存 名称-2。
    ingest_batch 与 ingest_zip 共用这一条通道（2026-10-02 按用户要求的免 scp 直传）。"""
    name = safe_filename(zip_filename, ('.zip',), 'zip_filename')
    blob = decode_upload(zip_base64, 'zip_base64')
    dest_dir = os.path.join(inbox_root(), '批量入库')
    return _batch_dedup_save(dest_dir, name, hashlib.sha256(blob).hexdigest(),
                             lambda dest: Path(dest).write_bytes(blob))


def batch_source(file=None, download=None, zip_base64=None, zip_filename=None):
    """批量入库的压缩包：私有收件箱里的相对路径、导入目录里的文件名（先复制进 收件箱/批量入库/），
    或 base64 直传（agent 在别的机器上，不必先 scp；2026-10-02 按用户要求补这条通道）。三选一。"""
    given_blob = zip_base64 is not None
    if (given(file) + given(download) + given_blob) != 1:
        raise ToolError('file（收件箱里的压缩包）、download（导入目录里的压缩包文件名）、zip_base64 + zip_filename（base64 直传）三选一')
    if given(file):
        rel = inbox_rel(file, 'file', ('.zip',))
        path = os.path.join(inbox_root(), rel)
        if not os.path.isfile(path):
            raise ToolError('私有收件箱里没有：%s' % rel)
        return path
    if given_blob:
        return upload_zip_blob(zip_base64, zip_filename)
    dest_dir = os.path.join(inbox_root(), '批量入库')
    name = safe_filename(download, ('.zip',), 'download')
    src = next((os.path.join(d, name) for d in import_dirs() if os.path.isfile(os.path.join(d, name))), None)
    if not src:
        raise ToolError('导入目录（%s）里没有 %s' % ('、'.join(import_dirs()), name))
    return _batch_dedup_save(dest_dir, name, file_sha256(src), lambda dest: shutil.copy2(src, dest))


def zip_source(file=None, zip_base64=None, zip_filename=None):
    """ingest_zip 的题包二选一：原件根下的 .zip 相对路径，或 zip_base64 + zip_filename 直传。返回原件或落盘件的绝对路径。"""
    given_blob = zip_base64 is not None
    if (given(file) + given_blob) != 1:
        raise ToolError('file（原件根下的相对路径）与 zip_base64 + zip_filename（base64 直传）二选一')
    if given(file):
        return originals_file(file)
    return upload_zip_blob(zip_base64, zip_filename)


def tex_text(value):
    """content_text：qitem LaTeX 纯文本，UTF-8 编码后不超过 200 KB；换行、制表符以外的控制字符拒绝。返回编码后的字节串。"""
    text = check_latex(value, 'content_text', MAX_TEX_TEXT_BYTES)
    if text is None:
        raise ToolError('content_text 不能为空')
    blob = text.encode('utf-8')
    if len(blob) > MAX_TEX_TEXT_BYTES:
        raise ToolError('content_text 编码后超过 %d KB 的上限' % (MAX_TEX_TEXT_BYTES // 1024))
    return blob


def tex_source(file=None, content_text=None, content_base64=None, filename=None):
    """ingest_tex 的题源三选一：原件根下的 .tex 相对路径、content_text 纯文本、content_base64 + filename 直传。
    直传内容落 收件箱/批量入库/（同名同内容复用，同名不同内容另存 -2；content_text 取内容哈希命名），
    返回原件或落盘件的绝对路径；路径稳定，预演后的确认码才能对上正式写入。"""
    routes = given(file) + given(content_text) + (content_base64 is not None)
    if routes != 1:
        raise ToolError('file（原件根下的相对路径）、content_text（qitem LaTeX 纯文本）、content_base64 + filename（base64 直传）三选一')
    if given(filename) and content_base64 is None:
        raise ToolError('filename 只搭配 content_base64 使用')
    if given(file):
        return originals_file(file)
    dest_dir = os.path.join(inbox_root(), '批量入库')
    if given(content_text):
        blob = tex_text(content_text)
        name = '直传-%s.tex' % hashlib.sha256(blob).hexdigest()[:12]
    else:
        if not given(filename):
            raise ToolError('用 content_base64 上传时必须给 filename（原文件名，用来判断格式）')
        name = safe_filename(filename, ('.tex',), 'filename')
        blob = decode_upload(content_base64)
    return _batch_dedup_save(dest_dir, name, hashlib.sha256(blob).hexdigest(),
                             lambda dest: Path(dest).write_bytes(blob))


def zxxk_manifest_path():
    from qbank import extract_zxxk
    return extract_zxxk.manifest_path()


def zxxk_files(codes):
    """确认码绑定的输入：学科网清单与这些文档的原件（清单里找不到的留给 qb 报错）。"""
    from qbank import extract_zxxk
    manifest = zxxk_manifest_path()
    files = [manifest]
    try:
        with open(manifest, encoding='utf-8') as f:
            docs = {d['code']: d for d in json.load(f).get('docs', [])}
        files += [extract_zxxk.doc_path(docs[c]) for c in codes if c in docs and os.path.exists(extract_zxxk.doc_path(docs[c]))]
    except (OSError, ValueError, KeyError, CliError):
        pass
    return files


def given(value):
    """上传参数给了没有：非空字符串才算。"""
    return isinstance(value, str) and bool(value.strip())


def check_exam(value):
    value = check_text(value, 'exam', 60)
    if not value or not EXAM_RE.fullmatch(value):
        raise ToolError('exam 须为考次名，如 周考03（字母、数字或汉字开头，只含字母、数字、汉字和 _ . -，最长 60 个字符）：%r' % value)
    return value


def check_item(value):
    value = check_text(value, 'item', 40)
    if value and not ITEM_RE.fullmatch(value):
        raise ToolError('item 须为试卷题号，如 q05、q17-2：%r' % value)
    return value


def check_date(value):
    value = check_text(value, 'date', 10)
    if value:
        try:
            if not re.fullmatch(DATE_PATTERN, value):
                raise ValueError(value)
            datetime.date.fromisoformat(value)
        except ValueError:
            raise ToolError('date 须为 YYYY-MM-DD 格式的真实日期：%r' % value) from None
    return value


def check_scope(values):
    values = check_list(values, 'scope', 30)
    bad = [v for v in values if not isinstance(v, str) or not SECTION_RE.fullmatch(v)]
    if bad:
        raise ToolError('scope 须为小节号列表，如 ["1.1", "2.3"]：%s' % '、'.join(repr(b) for b in bad[:5]))
    return list(dict.fromkeys(values))


def check_number(value, name, high):
    """分值：大于 0、不超过 high 的数；整数写成 5，小数写成 2.5。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= high:
        raise ToolError(f'{name} 须为大于 0、不超过 {high} 的数，收到 {value!r}')
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def check_latex(value, name, max_len):
    """答案、解答的 LaTeX：允许换行与制表符，禁止其他控制字符；空串视为未给。作为单独的 argv 项传给 qb。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ToolError(f'{name} 须为字符串')
    value = value.replace('\r\n', '\n').strip()
    if not value:
        return None
    if len(value) > max_len:
        raise ToolError(f'{name} 最长 {max_len} 个字符')
    if any((ord(c) < 32 and c not in '\n\t') or ord(c) == 127 for c in value):
        raise ToolError(f'{name} 不能含换行、制表符以外的控制字符')
    return value


def check_class(value):
    value = check_text(value, 'class_name', 20)
    if value and not CLASS_RE.fullmatch(value):
        raise ToolError('class_name 须为班级名，如 高一13班：%r' % value)
    return value


def check_students(values):
    values = check_list(values, 'students', 200)
    bad = [v for v in values if not isinstance(v, str) or not SNO_RE.fullmatch(v)]
    if bad:       # 不回显：不合格的多半是姓名
        raise ToolError('students 只收学号（字母或数字开头，只含字母、数字、_ 和 -），不收姓名：%d 项不合格' % len(bad))
    return list(dict.fromkeys(values))


def exam_upload_args(exam, paper, answers=None, date=None, scope=None, force=False):
    """exam_upload 正式写入的 argv（预演再加 --dry-run）：.docx → exam from-docx，.tex → exam from-tex，都带 --archive-original。
    paper / answers 为收件箱里的绝对路径。"""
    exam, date, scope = check_exam(exam), check_date(date), check_scope(scope)
    ext = os.path.splitext(paper or '')[1].lower()
    if ext == '.docx':
        args = ['exam', 'from-docx', '--exam=' + exam, '--paper=' + paper]
        args += (['--answers=' + answers] if answers else []) + (['--date=' + date] if date else []) + (['--scope', *scope] if scope else [])
    elif ext == '.tex':
        if answers or date or scope:
            raise ToolError(TEX_UPLOAD_LIMIT)
        args = ['exam', 'from-tex', paper, '--exam=' + exam]
    elif ext == '.zip':
        if answers or date:
            raise ToolError('OCR 题包 ZIP 走 exam from-zip：不接受答案文件和 date（答案在题包里；date 登记后用 exam_edit 补）')
        args = ['exam', 'from-zip', paper, '--exam=' + exam] + (['--scope', *scope] if scope else [])
    else:
        raise ToolError('试卷只接受 .docx（exam from-docx）、.tex（qitem，exam from-tex）或 question-bank-agent ZIP（exam from-zip）；PDF、照片先用 OCR 技能出题包或逐题转成 qitem LaTeX')
    return args + (['--force'] if force else []) + ['--archive-original']


def exam_edit_args(exam, item=None, lesson_id=None, topic=None, full=None, final=None, difficulty=None, answer_latex=None,
                   solution_latex=None, full_total=None, date=None, scope=None, unmatched=False):
    """exam_edit 正式写入的 argv（预演再加 --dry-run）；固定 --by=agent：MCP 的修改都记为 agent，不能冒充教师确认。"""
    args = ['exam', 'edit', '--exam=' + check_exam(exam)]
    item = check_item(item)
    if not isinstance(unmatched, bool):
        raise ToolError('unmatched 须为 true 或 false')
    lesson_id, topic = check_text(lesson_id, 'lesson_id', 40), check_text(topic, 'topic', 60)
    if unmatched and (lesson_id is not None or topic is not None):
        raise ToolError('unmatched 与 lesson_id/topic 互斥：词表里有合适探究点就直改，没有才标未匹配')
    if (lesson_id is None) != (topic is None):
        raise ToolError('lesson_id 与 topic 要一起给（合法取值见 topics 工具）')
    if lesson_id and not ID_RE.fullmatch(lesson_id):
        raise ToolError('lesson_id 格式不对，如 dx-1.4-2、dx-zj1')
    fields = ['--lesson-id=' + lesson_id, '--topic=' + topic] if lesson_id else []
    if unmatched:
        fields.append('--unmatched')
    if full is not None:
        fields.append('--full=' + check_number(full, 'full', 150))
    if final is not None:
        if not isinstance(final, bool):
            raise ToolError('final 须为 true 或 false')
        fields.append('--final=' + ('yes' if final else 'no'))
    if difficulty is not None:
        if difficulty not in EXAM_DIFFICULTIES + ('none',):
            raise ToolError('difficulty 只能是 %s 或 none' % '、'.join(EXAM_DIFFICULTIES))
        fields.append('--difficulty=' + difficulty)
    for option, value, max_len in (('answer-latex', answer_latex, 4000), ('solution-latex', solution_latex, 20000)):
        value = check_latex(value, option.replace('-', '_'), max_len)
        if value:
            fields.append('--%s=%s' % (option, value))
    if fields and not item:
        raise ToolError('改题目字段（lesson_id/topic、unmatched、full、final、difficulty、answer_latex、solution_latex）需要 item')
    if item and not fields:
        raise ToolError('给了 item %s 却没有要改的题目字段' % item)
    args += (['--item=' + item] if item else []) + fields
    if full_total is not None:
        args.append('--full-total=' + check_number(full_total, 'full_total', 1000))
    date, scope = check_date(date), check_scope(scope)
    if date:
        args.append('--date=' + date)
    if not fields and full_total is None and not date and not scope:
        raise ToolError('没有要修改的字段')
    return args + ['--by=agent'] + (['--scope', *scope] if scope else [])


def exam_pool_args(exam):
    return ['exam', 'pool', '--exam=' + check_exam(exam)]


def answers_steps(exam, path):
    """answers_upload 正式写入：student scores 写 得分表.csv、成绩与错因.csv 与匿名统计，再 student ingest 更新学生档案。"""
    exam = check_exam(exam)
    return [(['student', 'scores', '--exam=' + exam, '--file=' + path], EXAM_TIMEOUT), (['student', 'ingest', '--exam=' + exam], EXAM_TIMEOUT)]


def analysis_steps(exam, class_name=None, students=None, mode='full'):
    """完整流程，或沿用当前选题范围仅重渲染并核对。"""
    exam, class_name, students = check_exam(exam), check_class(class_name), check_students(students)
    if mode not in ('full', 'render'):
        raise ToolError('mode 只能是 full 或 render')
    if mode == 'render':
        if class_name or students:
            raise ToolError('仅重导沿用已保存的选题范围，不能同时指定 class_name 或 students')
        return [(['render', '--exam=' + exam, '--register'], RENDER_TIMEOUT), (['check', '--exam=' + exam], EXAM_TIMEOUT)]
    select = ['select', '--exam=' + exam] + (['--class=' + class_name] if class_name else []) + (['--students', *students] if students else [])
    return [(select, EXAM_TIMEOUT), (['render', '--exam=' + exam, '--register'], RENDER_TIMEOUT),
            (['check', '--exam=' + exam], EXAM_TIMEOUT), (['report', '--exam=' + exam], EXAM_TIMEOUT)]


def analysis_dry_steps(exam, mode='full'):
    """完整流程预演核对失分录入；仅重导预演检查已有选题且不编译。"""
    exam = check_exam(exam)
    if mode == 'render':
        return [(['exam', 'show', '--exam=' + exam], QB_TIMEOUT), (['render', '--exam=' + exam, '--dry-run'], EXAM_TIMEOUT)]
    return [(['exam', 'show', '--exam=' + exam], QB_TIMEOUT), (['student', 'ingest', '--exam=' + exam, '--dry-run'], EXAM_TIMEOUT)]


def command_key(args):
    return tuple(args[:1]) if args[:1] and args[0] in SINGLE_COMMANDS else tuple(args[:2])


def check_whitelist(args):
    """最后一道闸：只放行白名单命令及其列出的选项（个别选项的值固定），参数里不得有 NUL；入库、考试命令还要对应开关已开。"""
    key = command_key(args)
    allowed = ALLOWED_COMMANDS.get(key)
    if allowed is None:
        raise ToolError('不在 MCP 白名单内的 qb 命令：%s' % ' '.join(map(str, args[:2])))
    if key in INGEST_COMMANDS and not write_enabled():
        raise ToolError('未开启写入（%s），不能运行 qb %s' % (WRITE_ENV, ' '.join(key)))
    if key in EXAM_COMMANDS and not exam_enabled():
        raise ToolError('考试工具未开放（需要 %s 且本机私有根存在），不能运行 qb %s' % (WRITE_ENV, ' '.join(key)))
    pinned = PINNED_VALUES.get(key, {})
    for a in args[len(key):]:
        if not isinstance(a, str) or '\x00' in a:
            raise ToolError('qb 参数含非法字符')
        if a.startswith('-'):
            name, _, value = a.partition('=')
            if name not in allowed:
                raise ToolError('qb %s 不允许的选项：%s' % (' '.join(key), name))
            if name in pinned and value != pinned[name]:
                raise ToolError('qb %s 的 %s 只能是 %s' % (' '.join(key), name, pinned[name]))
    return key


# ---------------- qb 子进程与信封 ----------------
_slots = threading.BoundedSemaphore(MAX_PARALLEL)
_write_lock = threading.RLock()     # 写入串行（入库与考试共用）；可重入：同一线程持锁时校验确认码、再依次运行多步命令


@contextlib.contextmanager
def write_guard(label):
    """持写锁；另一个写入流程占着锁超过 120 秒就报错（出 PDF 可能要 30 分钟），不无限等待。"""
    if not _write_lock.acquire(timeout=QB_TIMEOUT):
        raise ToolError(f'{label}：另一个写入命令仍在运行（出 PDF 最长 30 分钟），请稍后重试')
    try:
        yield
    finally:
        _write_lock.release()


def child_env():
    """继承当前环境（QB_ORIGINALS_ROOT 等照常生效），但不把 HTTP 令牌交给 qb。"""
    env = {k: v for k, v in os.environ.items() if k != TOKEN_ENV}
    env['PYTHONIOENCODING'] = 'utf-8'
    return env


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'))


def _tail(raw, limit=800):
    text = (raw or b'').decode('utf-8', 'replace').strip()
    return ('…' + text[-limit:]) if len(text) > limit else (text or '（空）')


def _head(raw, limit=800):
    text = (raw or b'').decode('utf-8', 'replace').strip()
    return (text[:limit] + '…') if len(text) > limit else (text or '（空）')


def failure_message(label, code, env):
    errors = '；'.join(str(e) for e in env.get('errors') or []) or '（qb 未给出错误信息）'
    meaning = EXIT_MEANING.get(code, 'ok=false' if code == 0 else '未知')
    detail = compact(env)
    if len(detail) > MAX_ERROR_DETAIL:
        detail = detail[:MAX_ERROR_DETAIL] + '…（已截断）'
    return f'{label} 失败（返回码 {code}，{meaning}）：{errors}\n完整信封：{detail}'


def parse_envelope(label, code, stdout, stderr=b'', privacy=None):
    """qb stdout → 信封 dict；允许第三方库在信封前写少量 stdout 噪音。"""
    text = (stdout or b'').decode('utf-8', 'replace')
    env = None
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char != '{':
            continue
        try:
            candidate, _ = decoder.raw_decode(text[start:])
        except ValueError:
            continue
        if isinstance(candidate, dict) and ENVELOPE_KEYS <= candidate.keys():
            env = candidate
            break
    if not isinstance(env, dict) or not ENVELOPE_KEYS <= env.keys():
        head, tail = _head(stdout), _tail(stderr)
        if privacy:
            head, tail = privacy.scrub(head), privacy.scrub(tail)
        raise ToolError('%s 没有输出 JSON 信封（返回码 %s）；stdout 头部：%s；stderr 末尾：%s' % (label, code, head, tail))
    if privacy:
        env = privacy.envelope(env)
    if code != 0 or env.get('ok') is not True:
        raise ToolError(failure_message(label, code, env))
    return env


def run_qb(args, timeout=QB_TIMEOUT, privacy=None):
    """运行 python3 qb <args> --json（白名单内），返回成功的信封。写入命令先取写锁再占并发名额（串行，且不会占着名额等锁）。"""
    key = check_whitelist(args)
    label = 'qb ' + ' '.join(key)
    with (write_guard(label) if key in WRITE_COMMANDS else contextlib.nullcontext()):
        if not _slots.acquire(timeout=min(timeout, QB_TIMEOUT)):
            raise ToolError(f'{label}：已有 {MAX_PARALLEL} 个 qb 命令在运行，请稍后重试')
        t0 = time.monotonic()
        try:
            proc = subprocess.run([sys.executable, QB_SCRIPT, *args, '--json'], cwd=ROOT, env=child_env(), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            log.warning('%s 超时（%s 秒），已终止', label, timeout)
            raise ToolError(f'{label} 超过 {timeout} 秒未完成，已终止') from None
        except OSError as e:
            raise ToolError(f'{label} 无法启动：{e}') from None
        finally:
            _slots.release()
    elapsed = (time.monotonic() - t0) * 1000
    try:
        env = parse_envelope(label, proc.returncode, proc.stdout, proc.stderr, privacy)
    except ToolError:
        log.warning('%s → 返回码 %s，%d ms；stdout 头部：%s；stderr 末尾：%s', label, proc.returncode, elapsed,
                    _head(proc.stdout), _tail(proc.stderr))
        raise
    log.info('%s → 返回码 %s，%d ms', label, proc.returncode, elapsed)
    return env


def envelope_result(env, texts=None):
    """结构化结果为信封；文本内容默认是信封的紧凑 JSON（给只读文本的客户端）。"""
    texts = [compact(env)] if texts is None else texts
    return CallToolResult(content=[TextContent(type='text', text=t) for t in texts], structured_content=env)


# ---------------- 确认码：预演 → 正式写入 ----------------
_confirm_key = secrets.token_bytes(32)      # 每个进程随机：服务重启后旧确认码全部作废
_issued = collections.OrderedDict()         # mac → (签发时间, 绑定状态)：只用来说明哪一项变了，最多 MAX_ISSUED 条
_used = {}                                  # mac → 签发时间：已用过的确认码（有效期内）；三者都只在写锁内读写
_clock = time.time
STATE_LABELS = {'tool': '工具', 'commands': '参数', 'files': '输入文件', 'index': '题库索引', 'deleted': '题库删除状态', 'exam': '考试文件', 'profiles': '学生档案', 'labels': '标签、词表或保护规则'}


def bank_index_path():
    return Q.path('bank_index')


def fingerprint(path):
    """包含 inode 的文件版本；文件不存在为 None。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return '%d:%d:%d:%d' % (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def file_sha256(path):
    try:
        h = hashlib.sha256()
        with open(path, 'rb') as f:
            for block in iter(lambda: f.read(1 << 20), b''):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return None


def binding_state(tool, commands, files=(), watch=None):
    """确认码绑定参数、输入 SHA-256，以及索引、删除记录、考试文件（可含学生档案）的 size:mtime_ns。"""
    state = {'tool': tool, 'commands': [list(a) for a in commands], 'index': fingerprint(bank_index_path()),
             'deleted': fingerprint(Q.deletion_path()), 'files': {p: file_sha256(p) for p in files if p}}
    for key, paths in (watch or {}).items():
        state[key] = {p: fingerprint(p) for p in paths}
    return state


def label_watch():
    """分类及题池标签副作用共同依赖；词表 fallback 的两条路径都绑定。"""
    keys = ('topic_tags', 'classification_pending', 'classification_vocab', 'vocab',
            'classification_gold', 'knowledge_lessons')
    return {'labels': [Q.CONFIG_PATH] + [Q.path(key) for key in keys if key in Q.config()['paths']]}


def _mac(ts, state):
    blob = b'%d\n' % ts + json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hmac.new(_confirm_key, blob, hashlib.sha256).hexdigest()[:32]


def issue_confirm(state):
    """签发确认码 <签发时间（16 进制秒）>-<HMAC 前 32 位>，返回 (确认码, 过期时间戳)。"""
    ts = int(_clock())
    mac = _mac(ts, state)
    _issued[mac] = (ts, state)
    while len(_issued) > MAX_ISSUED:
        _issued.popitem(last=False)
    return '%x-%s' % (ts, mac), ts + CONFIRM_TTL


def mismatch_reason(mac, state):
    old = _issued.get(mac)
    changed = [label for key, label in STATE_LABELS.items() if old and old[1].get(key) != state.get(key)]
    if not changed:
        return '确认码无效：不是本服务这次运行中预演给出的（服务重启后旧确认码全部作废），请重新预演'
    if changed[0] == '工具':
        return '确认码属于 %s 的预演，不能用于 %s' % (old[1]['tool'], state['tool'])
    return '确认码作废：预演后%s已变化，请重新预演并核对结果' % '、'.join(changed)


def verify_confirm(code, state):
    """正式写入前校验确认码，通过后立即记为已用；任何一项不符都抛 ToolError，不启动 qb。"""
    if not given(code):
        raise ToolError('正式写入（dry_run=false）必须带 confirm：先用相同参数预演（dry_run=true），核对结果后把返回的 confirm 原样传回')
    m = CONFIRM_RE.fullmatch(code.strip())
    if not m:
        raise ToolError('confirm 格式不对：应为预演返回的确认码（形如 66f6c1a2-0123456789abcdef0123456789abcdef）')
    ts, mac, now = int(m.group(1), 16), m.group(2), _clock()
    for k in [k for k, t in _used.items() if now - t > CONFIRM_TTL]:
        del _used[k]
    if mac in _used:
        raise ToolError('确认码已用过（每个确认码只能正式写入一次），请重新预演')
    if not hmac.compare_digest(mac, _mac(ts, state)):
        raise ToolError(mismatch_reason(mac, state))
    if not 0 <= now - ts <= CONFIRM_TTL:
        raise ToolError('确认码已过期（有效期 %d 分钟），请重新预演' % (CONFIRM_TTL // 60))
    _used[mac] = ts


def run_steps(steps, privacy=None):
    """依次运行 [(argv, 超时秒)]，返回各步信封；某步失败即停止，错误里写明已完成的步骤。"""
    envs = []
    for args, timeout in steps:
        try:
            envs.append(run_qb(args, timeout, privacy))
        except ToolError as e:
            if not envs:
                raise
            done = '、'.join('qb ' + ' '.join(command_key(a)) for a, _ in steps[:len(envs)])
            raise ToolError('已完成：%s；随后 %s' % (done, e)) from None
    return envs


def write_flow(tool, real, dry, dry_run, confirm, files=(), watch=None, privacy=None):
    """写入工具的共同流程，全程持写锁。real / dry 为 [(argv, 超时秒)]；watch 为返回 {类别: [路径]} 的函数（锁内求值）。
    预演：先记下绑定 real 的状态，再运行 dry 并签发确认码；正式写入：校验确认码（不符不启动 qb）后依次运行 real。
    返回 (信封列表, (确认码, 过期时间戳) 或 None)。"""
    with write_guard(tool):
        state = binding_state(tool, [a for a, _ in real], files, watch() if watch else None)
        if dry_run:
            envs = run_steps(dry, privacy)
            return envs, issue_confirm(state)
        verify_confirm(confirm, state)
        return run_steps(real, privacy), None


def write_result(env, confirm=None, inbox=None, dry_run=True):
    """写入工具的结构化结果：信封 + dry_run / confirm / confirm_expires_at / inbox；预演时文字里另起一行说明确认码用法。"""
    out = dict(env, dry_run=bool(dry_run), confirm=None, confirm_expires_at=None, inbox=inbox or None)
    texts = None
    if confirm:
        code, expires = confirm
        when = datetime.datetime.fromtimestamp(expires).astimezone().isoformat(timespec='seconds')
        out.update(confirm=code, confirm_expires_at=when)
        texts = [compact(out), '预演通过。确认码 confirm=%s（%s 前有效，只能用一次）：核对上面的预演结果后，用相同参数加 dry_run=false、'
                 'confirm=%s 正式写入；参数、输入文件、题库索引或考试文件在此之后变化，确认码即作废。' % (code, when, code)]
    return envelope_result(out, texts)


def single_write(tool, real, dry_run, confirm, files=(), watch=None, privacy=None, timeout=QB_TIMEOUT, inbox=None):
    """单条 qb 命令的写入工具：预演就是同一 argv 加 --dry-run。"""
    envs, code = write_flow(tool, [(real, timeout)], [(real + ['--dry-run'], timeout)], dry_run, confirm, files, watch, privacy)
    return write_result(envs[0], code, inbox, dry_run)


def local_envelope(data, warnings=()):
    """进程内工具的信封：不经 qb 子进程，没有操作日志编号（log_id 为空），与 mcp_student 的档案工具同例。"""
    return {'ok': True, 'data': data, 'warnings': list(dict.fromkeys(warnings or ())), 'errors': [], 'log_id': None}


def direct_write(tool, params, call, dry_run, confirm, watch=None):
    """不经 qb 子进程的写入工具（题池决定/录入在进程内调 qbank 引擎）的两段式：与 single_write 共用写锁、绑定状态与确认码。
    params 为绑定确认码的规范化入参（JSON 可序列化）；call(dry: bool) 调引擎并返回 (data, warnings)；引擎的 CliError 由
    call 内转成 ToolError。预演先记绑定状态再执行 call(True) 并签发确认码；正式写入先校验确认码（不符不执行 call）。"""
    with write_guard(tool), Q.write_lock():
        watched = label_watch()
        watched.update(watch() if watch else {})
        state = binding_state(tool, [[tool, params]], (), watched)
        if dry_run:
            data, warnings = call(True)
            return write_result(local_envelope(data, warnings), issue_confirm(state), None, True)
        verify_confirm(confirm, state)
        data, warnings = call(False)
        return write_result(local_envelope(data, warnings), None, None, False)


def combine(envs, data):
    """多步工具的汇总信封：warnings 合并去重，log_id 取最后一步（各步的 log_id 在 data.steps 里）。"""
    warnings = list(dict.fromkeys(w for e in envs for w in e.get('warnings') or []))
    return {'ok': True, 'data': data, 'warnings': warnings, 'errors': [], 'log_id': envs[-1].get('log_id') if envs else None}


def step_rows(steps, envs):
    return [{'step': 'qb ' + ' '.join(command_key(a)), 'log_id': e.get('log_id'), 'data': e.get('data')} for (a, _), e in zip(steps, envs)]


# ---------------- 私有根、公开根与收件箱 ----------------
def private_root_ready():
    try:
        root = Q.private_root()
    except CliError:
        return False
    return bool(root) and os.path.isdir(root)


def private_path(key):
    """配置 paths 中相对私有根的路径（考卷/、学情档案/、收件箱/）；私有根缺失时报工具错误。"""
    try:
        return Q.path(key)
    except (CliError, KeyError) as e:
        raise ToolError(getattr(e, 'message', None) or '配置.json 缺少 paths.%s' % key) from None


def inbox_root():
    """私有收件箱：配置 paths.inbox（默认 收件箱），一律相对私有根解析，绝不落到仓库里。"""
    if not private_root_ready():
        raise ToolError('私有根不存在（配置.json 的 private_root 或环境变量 QB_PRIVATE_ROOT），不能上传')
    rel = (Q.config().get('paths') or {}).get('inbox') or '收件箱'
    return os.path.normpath(os.path.join(Q.private_root(), os.path.expanduser(rel)))


def exam_public_root():
    """公开根 考试/：环境变量 QB_EXAM_ROOT 覆盖，否则 配置.json paths.exam_public（相对仓库根，默认 考试），与 qbank.exam_pool 同一取法。"""
    override = os.environ.get(EXAM_ROOT_ENV)
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.normpath(os.path.join(ROOT, (Q.config().get('paths') or {}).get('exam_public') or '考试'))


def exam_watch(exam, private=('考卷.json',), profiles=False, selections=False):
    """绑定私有考卷、公开考试文件，可选学生档案及本考次选题输入（含缺失文件）。"""
    public = os.path.join(exam_public_root(), exam)
    files = [os.path.join(private_path('exams'), exam, n) for n in private]
    watch = {'exam': files + sorted(glob.glob(os.path.join(glob.escape(public), '*.json')))}
    if profiles:
        folder = os.path.join(private_path('profiles'), '学生')
        watch['profiles'] = sorted(glob.glob(os.path.join(glob.escape(folder), '*.json')))
    if selections:
        folder = os.path.join(private_path('profiles'), exam)
        watch['exam'] += [os.path.join(folder, name) for name in ('选题范围.json', '选题清单.json', '选题元数据.json')]
        watch['exam'] += sorted(glob.glob(os.path.join(glob.escape(folder), '选题', '*.json')))
    return watch


def draft_dir():
    """入库草稿目录（配置 ingest.draft_dir，相对仓库根）。"""
    rel = (Q.config().get('ingest') or {}).get('draft_dir') or 'scratch/入库草稿'
    return os.path.normpath(os.path.join(ROOT, os.path.expanduser(rel)))


def draft_files(code):
    """ingest_commit 的输入：<code>.ledger.json、<code>.decision.json 与台账记录的 Word 原件（读不出来时 qb 自己会报错）。"""
    base = draft_dir()
    files = [os.path.join(base, code + '.ledger.json'), os.path.join(base, code + '.decision.json')]
    try:
        with open(files[0], encoding='utf-8') as f:
            source = json.load(f).get('source_file')
        root = Q.originals_root()
        if root and isinstance(source, str) and source and not source.startswith('/') and '..' not in source.split('/'):
            files.append(os.path.join(root, source))
    except (OSError, ValueError, AttributeError):
        pass
    return files


def inbox_rel(value, name, exts):
    """收件箱相对路径的纯校验：不能是绝对路径，不能含反斜杠、冒号、空段、. 或 ..，扩展名须在 exts 里。"""
    value = check_text(value, name, 200)
    if not value:
        raise ToolError(f'{name} 不能为空')
    if value.startswith('/') or '\\' in value or ':' in value:
        raise ToolError(f'{name} 须为相对私有收件箱（<private_root>/收件箱/）的路径，如 周考03/周考03.docx')
    if any(p in ('', '.', '..') for p in value.split('/')):
        raise ToolError(f'{name} 含非法路径段（空段、. 或 ..）')
    if not value.lower().endswith(exts):
        raise ToolError('%s 只接受 %s 文件' % (name, '、'.join(exts)))
    return value


def safe_filename(value, exts, name='filename'):
    """base64 上传的文件名：只留最后一段，去掉控制字符与 <>:"|?*、开头的点，空白合并，扩展名转小写并须在 exts 里，主名限 80 字。"""
    if not isinstance(value, str):
        raise ToolError(f'{name} 须为字符串')
    value = re.split(r'[/\\]', unicodedata.normalize('NFC', value))[-1]
    value = re.sub(r'[\x00-\x1f\x7f<>:"|?*]', '', value)
    value = re.sub(r'\s+', ' ', value).strip().lstrip('.').strip()
    stem, ext = os.path.splitext(value)
    stem = stem[:80].strip().rstrip('.').strip()
    if ext.lower() not in exts:
        raise ToolError('%s 的扩展名须为 %s：%r' % (name, '、'.join(exts), value))
    if not stem:
        raise ToolError(f'{name} 去掉非法字符后为空')
    return stem + ext.lower()


def decode_upload(value, name='content_base64'):
    """标准 base64 → bytes：忽略空白，解码后须非空且不超过 20 MB。"""
    if not isinstance(value, str):
        raise ToolError(f'{name} 须为 base64 字符串')
    value = re.sub(r'\s+', '', value)
    if not value:
        raise ToolError(f'{name} 为空')
    limit = '%s 解码后超过 %g MB 的上限' % (name, MAX_UPLOAD_BYTES / 1048576)
    if len(value) > 4 * ((MAX_UPLOAD_BYTES + 2) // 3):
        raise ToolError(limit)
    try:
        blob = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ToolError(f'{name} 不是合法的标准 base64') from None
    if not blob:
        raise ToolError(f'{name} 为空')
    if len(blob) > MAX_UPLOAD_BYTES:
        raise ToolError(limit)
    return blob


def upload_spec(file, content_base64, filename, exts, names=('file', 'content_base64', 'filename'), required=True):
    """上传件二选一，只校验不落盘：('file', 收件箱相对路径)、('blob', (文件名, 内容)) 或 None（可选且未给）。"""
    fname, cname, nname = names
    has_file, has_blob, has_name = given(file), content_base64 is not None, given(filename)
    if has_file and (has_blob or has_name):
        raise ToolError(f'{fname} 与 {cname} / {nname} 只能二选一')
    if has_file:
        return 'file', inbox_rel(file, fname, exts)
    if has_blob:
        if not has_name:
            raise ToolError(f'用 {cname} 上传时必须给 {nname}（原文件名，用来判断格式）')
        return 'blob', (safe_filename(filename, exts, nname), decode_upload(content_base64, cname))
    if has_name:
        raise ToolError(f'给了 {nname} 却没有 {cname}')
    if required:
        raise ToolError(f'缺少上传件：{fname}（私有收件箱里的相对路径）或 {cname} + {nname}，二选一')
    return None


def spec_ext(spec):
    return os.path.splitext(spec[1] if spec[0] == 'file' else spec[1][0])[1].lower() if spec else ''


def save_blob(folder, name, blob):
    """把上传内容存进 收件箱/<考次>/：同名同内容直接复用；同名不同内容改存 名称-2.扩展名、-3 …，从不覆盖已有文件。"""
    digest = hashlib.sha256(blob).hexdigest()
    stem, ext = os.path.splitext(name)
    try:
        os.makedirs(folder, exist_ok=True)
        for n in range(1, MAX_UPLOAD_SUFFIX + 1):
            path = os.path.join(folder, name if n == 1 else '%s-%d%s' % (stem, n, ext))
            if os.path.lexists(path):
                if os.path.isfile(path) and not os.path.islink(path) and file_sha256(path) == digest:
                    return path
                continue
            fd, temp = tempfile.mkstemp(dir=folder, prefix='.upload-')
            try:
                with os.fdopen(fd, 'wb') as f:
                    f.write(blob)
                    f.flush()
                    os.fsync(f.fileno())
                os.link(temp, path)                  # 目标已存在时失败，绝不覆盖
            except FileExistsError:
                continue
            finally:
                os.unlink(temp)
            return path
    except OSError as e:
        raise ToolError('无法把上传文件存进收件箱：%s' % (e.strerror or e)) from None
    raise ToolError('收件箱里同名文件太多：%s，请换个文件名' % name)


def inbox_existing(base, rel, exts):
    """收件箱里已有的文件 → 真实绝对路径；符号链接指向收件箱以外、不是普通文件或实际扩展名不对都拒绝。"""
    real_base = os.path.realpath(base)
    path = os.path.realpath(os.path.join(base, rel))
    if os.path.commonpath((path, real_base)) != real_base:
        raise ToolError('%s 指向私有收件箱以外（符号链接），拒绝读取' % rel)
    if not os.path.isfile(path):
        raise ToolError('私有收件箱里没有这个文件：%s' % rel)
    if not path.lower().endswith(exts):
        raise ToolError('%s 实际指向的文件扩展名不对（只接受 %s）' % (rel, '、'.join(exts)))
    return path


def upload_path(exam, spec, exts):
    """在写锁内落实上传件：返回 (真实绝对路径, 收件箱相对路径)；spec 为 None 时返回 (None, None)。"""
    if spec is None:
        return None, None
    base = inbox_root()
    kind, value = spec
    path = os.path.realpath(inbox_existing(base, value, exts) if kind == 'file' else save_blob(os.path.join(base, exam), *value))
    return path, os.path.relpath(path, os.path.realpath(base))


# ---------------- 隐私：姓名 → 学号，summary 级去掉逐人明细 ----------------
HIDDEN_TEXT = '（姓名→学号映射不完整，文字已隐藏）'
STUDENT_NO_RE = re.compile(r'[0-9]{5,}')          # 形如学号的键：summary 级按个人明细整体省略
SAFE_KEY_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_\-]*')
MAX_SUMMARY_ITEMS, MAX_SUMMARY_TEXT, MAX_SCRUB_DEPTH = 100, 2000, 12
XLSX_NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


def roster_entries():
    """桌面官方花名册（只读，qbank.roster）：{姓名: {'sno', 'class'}}。测试里替换成假数据，不读真实花名册。"""
    from qbank.roster import load_roster
    return load_roster()[0] or {}


def roster_names():
    for name, row in roster_entries().items():
        yield name, (row or {}).get('sno')


def profile_names():
    folder = os.path.join(private_path('profiles'), '学生')
    for p in sorted(glob.glob(os.path.join(glob.escape(folder), '*.json'))):
        with open(p, encoding='utf-8') as f:
            prof = json.load(f)
        yield prof.get('name'), prof.get('sno')


def column_index(letters):
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def xlsx_sheets(path):
    """XLSX 各工作表的行（按单元格引用对齐列，缺省单元格为 None）；单个成员解压后超过 100 MB 拒绝。"""
    with zipfile.ZipFile(path) as z:
        def read(member):
            if z.getinfo(member).file_size > MAX_TABLE_MEMBER:
                raise ValueError('XLSX 成员过大：%s' % member)
            return ET.fromstring(z.read(member))
        names = z.namelist()
        shared = ([''.join(t.text or '' for t in si.iter(XLSX_NS + 't')) for si in read('xl/sharedStrings.xml').iter(XLSX_NS + 'si')]
                  if 'xl/sharedStrings.xml' in names else [])
        sheets = []
        for member in sorted(n for n in names if re.fullmatch(r'xl/worksheets/[^/]+\.xml', n)):
            rows = []
            for row in read(member).iter(XLSX_NS + 'row'):
                cells = {}
                for k, c in enumerate(row.findall(XLSX_NS + 'c')):
                    ref, v, kind = re.match(r'[A-Z]+', c.get('r') or ''), c.find(XLSX_NS + 'v'), c.get('t')
                    if kind == 'inlineStr':
                        value = ''.join(t.text or '' for t in c.iter(XLSX_NS + 't'))
                    elif v is not None and v.text is not None:
                        value = shared[int(v.text)] if kind == 's' else v.text
                    else:
                        value = None
                    cells[column_index(ref.group(0)) if ref else k] = value
                rows.append([cells.get(i) for i in range(max(cells) + 1)] if cells else [])
            sheets.append(rows)
        return sheets


def read_table(path):
    """小题分表 → 各表的行：.xlsx 读全部工作表；.csv 先按 UTF-8（可带 BOM）再按 GB18030 解码。"""
    if os.path.getsize(path) > MAX_UPLOAD_BYTES:
        raise ValueError('表格超过 20 MB，无法核对其中的姓名')
    if path.lower().endswith('.xlsx'):
        return xlsx_sheets(path)
    with open(path, 'rb') as f:
        raw = f.read()
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            return [list(csv.reader(io.StringIO(raw.decode(encoding))))]
        except UnicodeDecodeError:
            continue
    raise ValueError('无法识别 CSV 编码')


def table_names(path):
    """上传的小题分表里“姓名”列的值与同行“学号”（表头在前 10 行内）。"""
    for rows in read_table(path):
        for i, row in enumerate(rows[:10]):
            head = [str(c or '').strip() for c in row]
            if '姓名' not in head:
                continue
            ni = head.index('姓名')
            si = head.index('学号') if '学号' in head else None
            for r in rows[i + 1:]:
                if ni < len(r) and r[ni]:
                    yield r[ni], (r[si] if si is not None and si < len(r) else None)
            break


class Privacy:
    """考试/分析工具返回前的脱敏（fail closed）。
    - 姓名 → 学号：私有根 学情档案/学生/*.json 的 name/sno、桌面官方花名册、本次上传的小题分表；查不到学号、或同名对应多个
      学号时换成 学生#n。字符串与对象键里出现的姓名都替换。
    - summary 级（小题分、分析、核对）：再去掉逐人/逐行明细——对象数组、嵌套数组只留条数 {"omitted_rows": n}，以学号或姓名
      为键的对象整体省略，长列表、长文字截断；任一姓名来源读取失败时，summary 级的文字一律隐藏。"""

    def __init__(self, level='public', tables=()):
        self.level, self.notes, self.failed, self._rx, self._strict = level, [], False, None, False
        found = collections.defaultdict(set)
        sources = [('学生档案', profile_names), ('花名册', roster_names)] + [('上传的表格', functools.partial(table_names, t)) for t in tables if t]
        for label, source in sources:
            try:
                for name, sno in source():
                    name = str(name or '').strip()
                    if name:
                        found[name].add('' if sno in (None, '') else str(sno).strip())
            except Exception as e:            # 任何读取失败都按映射不完整处理（fail closed），说明里不带文件名
                self.failed = True
                self.notes.append('%s读取失败（%s）：汇总类结果的文字已隐藏，其余已尽量把姓名换成学号' % (label, type(e).__name__))
        self.map, unknown = {}, []
        for name, values in found.items():
            snos = {v for v in values if v}
            if len(snos) == 1:
                self.map[name] = snos.pop()
            else:
                unknown.append(name)
        for n, name in enumerate(sorted(unknown), 1):
            self.map[name] = '学生#%d' % n
        self.ids = set(self.map.values())

    def scrub(self, obj, summary=None):
        """任意 JSON 值 → 脱敏后的副本。"""
        summary = self.level == 'summary' if summary is None else summary
        self._strict = self.failed and summary
        blob = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, default=str)
        present = sorted((n for n in self.map if len(n) > 1 and n in blob), key=len, reverse=True)   # 花名册可能有上千人，先过滤
        self._rx = re.compile('|'.join(map(re.escape, present))) if present else None
        return self._value(obj, summary, 0)

    def envelope(self, env):
        out = self.scrub({'data': env.get('data'), 'warnings': list(env.get('warnings') or []), 'errors': list(env.get('errors') or [])})
        return dict(env, data=out['data'], warnings=list(dict.fromkeys(out['warnings'] + self.notes)), errors=out['errors'])

    def _person(self, key):
        key = str(key).strip()
        return key in self.map or key in self.ids or bool(STUDENT_NO_RE.fullmatch(key))

    def _text(self, s, summary, key=False):
        if self._strict:
            return s if key and SAFE_KEY_RE.fullmatch(s) else HIDDEN_TEXT
        if s.strip() in self.map:                 # 整串就是姓名（含单字名）
            return self.map[s.strip()]
        if self._rx:
            s = self._rx.sub(lambda m: self.map[m.group(0)], s)
        return s[:MAX_SUMMARY_TEXT] + '…' if summary and len(s) > MAX_SUMMARY_TEXT else s

    def _value(self, obj, summary, depth):
        if isinstance(obj, str):
            return self._text(obj, summary)
        if obj is None or isinstance(obj, (bool, int, float)):
            return obj
        if depth > MAX_SCRUB_DEPTH:
            return '（层级过深，已省略）'
        if isinstance(obj, dict):
            if summary and any(self._person(k) for k in obj):
                return {'omitted_rows': len(obj)}
            return {self._text(str(k), False, key=True): self._value(v, summary, depth + 1) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            if summary and any(isinstance(v, (dict, list, tuple)) for v in obj):
                return {'omitted_rows': len(obj)}
            items = [self._value(v, summary, depth + 1) for v in (obj[:MAX_SUMMARY_ITEMS] if summary else obj)]
            return items + (['…（共 %d 项）' % len(obj)] if summary and len(obj) > MAX_SUMMARY_ITEMS else [])
        return self._text(str(obj), summary)


# ---------------- 探究点词表（进程内只读，每次重读文件） ----------------
def read_vocab():
    """与 qbank.bank.load_vocab 同一取法：配置了 classification_vocab 且文件存在就用它，否则用 vocab。"""
    try:
        with open(Q.CONFIG_PATH, encoding='utf-8') as f:
            paths = json.load(f).get('paths') or {}
        for key in ('classification_vocab', 'vocab'):
            rel = paths.get(key)
            p = os.path.normpath(os.path.join(ROOT, rel)) if rel else None
            if p and os.path.isfile(p):
                with open(p, encoding='utf-8') as f:
                    return p, json.load(f)
    except (OSError, ValueError, AttributeError) as e:
        raise ToolError(f'读取探究点词表失败：{e!r}') from None
    raise ToolError('配置.json 指定的探究点词表不存在')


def topic_chapter(entry):
    m = re.search(r'第([一二三四五六七八九十])章', str(entry.get('source') or ''))
    if m:
        return CN_NUMERALS[m.group(1)]
    m = re.match(r'dx-([0-9]+)\.', str(entry.get('lesson_id') or ''))
    return int(m.group(1)) if m else None


def topics_envelope(chapter=None, lesson_id=None, include_summary=False):
    if chapter is not None:
        check_int(chapter, 'chapter', 1, 20)
    lesson_id = check_text(lesson_id, 'lesson_id', 40)
    if lesson_id and not ID_RE.fullmatch(lesson_id):
        raise ToolError('lesson_id 格式不对，如 dx-2.2-1、dx-zj1')
    path, vocab = read_vocab()
    if not isinstance(vocab, dict) or not isinstance(vocab.get('topics'), list):
        raise ToolError('探究点词表格式不对：缺少 topics 列表')
    rows = []
    for t in vocab['topics']:
        ch = topic_chapter(t)
        if (chapter is not None and ch != chapter) or (lesson_id and t.get('lesson_id') != lesson_id):
            continue
        row = {'lesson_id': t.get('lesson_id'), 'chapter': ch, 'section': t.get('section'), 'lesson': t.get('lesson'),
               'topic': t.get('topic'), 'methods': t.get('methods') or [], 'confirmed': t.get('confirmed'),
               'subs': [s for s in t.get('subs') or [] if isinstance(s, str)]}
        if include_summary:
            row['summary'] = t.get('summary') or ''
        rows.append(row)
    data = {'path': os.path.relpath(path, ROOT), 'version': vocab.get('version'), 'count': len(rows), 'topics': rows}
    return {'ok': True, 'data': data, 'warnings': [], 'errors': [], 'log_id': None}


# ---------------- 工具（文档字符串即工具说明） ----------------
def _ids_param(limit, extra=''):
    return Annotated[list[Annotated[str, Field(pattern=ID_PATTERN)]],
                     Field(min_length=1, max_length=limit, description=f'题目 ID 列表（最多 {limit} 个），如 dx-1.3-1-t3-e3、lx-1.3-1-q07{extra}')]


ChapterList = Annotated[list[Annotated[int, Field(ge=1, le=20)]] | None, Field(max_length=10, description='章号列表，如 [1, 2]；不给表示全部章')]


def bank_stats() -> Result:
    """题库总览（qb bank stats）。

    data：count 题目总数；by_chapter（键 "null" 为没有章节的工作站题）、by_part 来源部分、by_type 题型、
    by_difficulty 难度（规则推断）的计数；usable 可用题数；with_topic 有探究点的题数；pairing 答案配对方式计数。
    """
    return envelope_result(run_qb(['bank', 'stats']))


def bank_lessons(chapter: Annotated[int | None, Field(ge=1, le=20, description='章号；不给返回全部课时（输出较长）')] = None) -> Result:
    """课时列表（qb bank lessons）。

    data.lessons[]：file_id（ID 前缀，如 dx-2.2-1、lx-2.2-1）、part 来源部分、chapter、section、lesson 第几课时、
    title 课时标题、count 题数、topics 导学案自带的探究点；data.count 课时数。建议按章查询。
    """
    return envelope_result(run_qb(lessons_args(chapter)))


def bank_search(
    chapter: ChapterList = None,
    section: Annotated[str | None, Field(max_length=20, description='小节号，精确匹配，如 2.2、1.4.1')] = None,
    lesson: Annotated[int | None, Field(ge=1, le=9, description='第几课时（与 section 一起用）')] = None,
    type: Annotated[str | None, Field(max_length=20, description='题型，前缀匹配：单选题、多选题、填空题、解答题、综合题')] = None,
    difficulty: Annotated[Literal['基础', '中档', '较难'] | None, Field(description='难度，精确匹配（规则推断，未经教师确认）')] = None,
    module: Annotated[str | None, Field(max_length=60, description='工作站分类模块，精确匹配，如 集合与逻辑用语')] = None,
    knowledge: Annotated[str | None, Field(max_length=100, description='工作站知识点，精确匹配其中一个')] = None,
    topic: Annotated[str | None, Field(max_length=60, description='探究点名称，子串匹配；合法名称见 topics 工具')] = None,
    keyword: Annotated[str | None, Field(max_length=100, description='在题干、小问、选项的纯文本里查找，默认按字面匹配')] = None,
    keyword_regex: Annotated[bool, Field(description='为 true 时把 keyword 当作 Python 正则表达式')] = False,
    prefix: Annotated[list[Annotated[str, Field(pattern=PREFIX_PATTERN)]] | None,
                      Field(max_length=10, description='来源前缀：dx 导学案、lx 练习册、by 备用题库、js 教师备用习题、cp 测评卷、zx 学科网、gz 工作站')] = None,
    usable: Annotated[bool, Field(description='只返回可用题（编译通过、无警告、来源非 weak/none、非重复别名）')] = False,
    limit: Annotated[int, Field(ge=1, le=MAX_SEARCH_LIMIT, description='最多返回条数，默认 50，最大 500')] = DEFAULT_SEARCH_LIMIT,
    set: Annotated[list[Annotated[str, Field(pattern=SET_PATTERN)]] | None,
                   Field(max_length=10, description='只取这些题组的题（find 或 bank_lessons 给出的编号，如 lx-gd03、by-gd03）')] = None,
) -> Result:
    """按条件检索题目（qb bank search），各条件之间为“且”。

    data.items[]：id、type、difficulty（规则推断）、topic、lesson（课时标题）、usable、module、knowledge；data.count 为
    返回条数，等于 limit 时可能还有更多结果，请收窄条件或调大 limit。选题、出卷只能用 usable=true 的题；
    机器给的探究点（bank_show 里 topic_by 为 rule/knn/agent）引用时注明来源；高/中置信度 agent 标签按配置直接使用，
    无需逐题教师确认，仍不记为教师确认。
    """
    return envelope_result(run_qb(search_args(chapter, section, lesson, type, difficulty, module, knowledge, topic,
                                              keyword, keyword_regex, prefix, usable, limit, set)))


def bank_show(ids: _ids_param(MAX_SHOW_IDS)) -> Result:
    """查看题目详情（qb bank show）。内容较长，建议每次不超过 10 个。

    data.items[]：id、source 出处、file 题库文件对应的原件、type、difficulty（规则推断）、topic 与 topic_by
    （source 原书自带，teacher 教师修改或确认，rule/knn/agent 为机器标注）、subs 二级小标签数组（旧标注无记录时为空数组）、
    origin、usable、warnings、
    question_latex 完整题面（题干、小问、选项与题图，不含答案）、stem、subparts、options、figures、
    answer、solution（原书解析，可能为空）、module、knowledge。
    优先使用 question_latex，不手拼 stem；stem.latex、subparts[].latex、options[].latex 都是字符串，
    尤其 subparts[].latex 不是含 latex 的对象；原结构字段保留供阅读核验。题图文件仍通过 CLI bank tex 的 media 清单定位和复制。
    内部题库 ID 只用于引用、导出清单与核验，保留 JSON 的 id；PDF 只显示阅读编号，如 18(1)-3，
    不把题库题号、内部 ID 或 active/usable 等技术状态拼进标题、题干或 qsource。
    用 CLI（bank-tex 技能）组装教师版时，题目框放 question_latex，答案框放 answer/solution，不合并进题干。
    正式 bank wrap --manifest 要求每个引用有独立 question/simquestion 题块并保留完整标准题面片段；
    缺小问、缺选项或仅在答案里重述都会拒绝；自定义题框须先映射为标准环境，此检查不解释任意自定义 TeX。
    qb 内置模板的内部接口：先结束 question/simquestion，再用同层 answerblock{显示编号} 包住 qanswer/qsolution。
    用户自带主题/.cls：先读主题提供的能力文档和示例，工作台按公开命令与环境映射生成正文，必要时在项目侧加薄适配层；
    不要求主题改名或新增 answerblock。主题缺少的能力如实说明，不假定支持。
    高/中置信度 agent 标签按配置可用，保留机器来源，不要求教师逐题确认。
    有不存在的 ID 时整次调用报错，错误里的信封列出 missing。
    """
    return envelope_result(run_qb(show_args(ids)))


def bank_validate(ids: _ids_param(MAX_VALIDATE_IDS)) -> Result:
    """核对题目 ID（qb bank validate），<id>:(2) 形式按整题核对。

    data：ok 存在且可用；warning 存在但不可用（编译失败、有警告、来源 weak/none 或重复别名）；missing 不存在。
    有 missing 时整次调用报错，错误里附完整信封。交付选题前先确认全部 ID 都在 ok 中。
    """
    return envelope_result(run_qb(validate_args(ids)))


def source_show(ids: _ids_param(MAX_SHOW_IDS)) -> Result:
    """题目来源（qb source show）。

    data.items[]：provider、part、book、file（原件，相对原件根）、answer_file、locator 位置、origin 原题出处、
    level 来源级别（strong / document / weak；weak 不进选题池）、adapter、sha256、evidence、duplicate_of、usable。
    有不存在的 ID 时报错。
    """
    return envelope_result(run_qb(source_show_args(ids)))


def source_stats() -> Result:
    """来源统计（qb source stats）。

    data：count 题目总数；by_level 按来源级别；usable_by_level 可用题按级别；by_part 按来源部分；
    source_files 原件文件数；duplicates 标为重复的题数。
    """
    return envelope_result(run_qb(['source', 'stats']))


def classify_report(
    chapters: ChapterList = None,
    id_limit: Annotated[int, Field(ge=0, le=10000, description='pending/unconfirmed 两个 ID 清单各最多返回多少个，默认 100')] = 100,
) -> Result:
    """分类覆盖报告（qb classify report，只读，不改标注）。

    data：chapters 各章 total/tagged/usable/coverage（键 "None" 为无章节的工作站题）；by 按标注方式；confidence；
    topics[] 每个探究点 (lesson_id, topic) 的 usable 与可作巩固题的 practice_usable；shortages 巩固题少于
    practice_target 的探究点；knowledge_usable；pending_count/pending 待判题；unconfirmed_count/unconfirmed 未经教师
    确认的标注（含已按配置可用的 agent 标签，不代表教师待办）。两个 ID 清单按 id_limit 截断（截断时
    data.ids_truncated_to 为截断长度，*_count 仍是真实总数）。
    覆盖率不等于分类准确率。
    """
    env = run_qb(report_args(chapters))
    data = env.get('data') if isinstance(env.get('data'), dict) else {}
    cut = False
    for key in ('pending', 'unconfirmed'):
        if isinstance(data.get(key), list) and len(data[key]) > id_limit:
            data[key], cut = data[key][:id_limit], True
    if cut:
        data['ids_truncated_to'] = id_limit
    return envelope_result(env)


def doctor() -> Result:
    """环境与数据检查（qb doctor）：配置、题库索引、分类文件、模板、xelatex、PyMuPDF、三个根、日志目录、git 设置。

    data.checks[]：name、status（ok/warn/fail）、detail；data.fails、data.warns。任一项 fail 时 qb 返回码 3，
    本工具报错并在错误文字中附完整检查结果；warn 不算失败。
    """
    return envelope_result(run_qb(['doctor']))


def topics(
    chapter: Annotated[int | None, Field(ge=1, le=20, description='只看某一章')] = None,
    lesson_id: Annotated[str | None, Field(max_length=40, description='只看某一课时，精确匹配，如 dx-2.2-1、dx-zj1')] = None,
    include_summary: Annotated[bool, Field(description='附上导学案方法小结 summary（较长，建议同时按章或课时过滤）')] = False,
) -> Result:
    """探究点词表（分类/探究点.json，进程内只读，不经 qb 子进程，因此 log_id 为空）。

    data.topics[]：lesson_id、chapter、section、lesson（课时标题）、topic、methods、confirmed（词表条目是否经教师
    确认）、subs（该探究点已维护的二级小标签词表，可为空数组；词表 v0.2 旧文件一律输出空数组），可选 summary；
    另有 path、version、count。探究点用 (lesson_id, topic) 唯一定位，同名探究点不同课时不能
    混用；bank_search 的 topic 参数取这里的 topic。
    """
    return envelope_result(topics_envelope(chapter, lesson_id, include_summary))




# ---------------- 资料目录查找（经 workspace.py search 命令边界，不导入工作台代码） ----------------
def find_args(query, kind=None, type=None, book=None, chapter=None, limit=8):
    query = check_text(query, 'query', 100)
    if not query:
        raise ToolError('query 不能为空：给出资料名、简称、章节或主题词，如 滚动3、正切 导学案、周考02')
    args = ['search', '--' if query.startswith('-') else None, query]
    args = [a for a in args if a]
    kinds = check_list(kind, 'kind', 3)
    bad = [k for k in kinds if k not in FIND_KINDS]
    if bad:
        raise ToolError('kind 只能是 %s' % '、'.join(FIND_KINDS))
    args[1:1] = [f'--kind={k}' for k in kinds]
    if type is not None:
        if type not in FIND_TYPES:
            raise ToolError('type 只能是 %s' % '、'.join(FIND_TYPES))
        args.insert(1, '--type=' + type)
    book = check_text(book, 'book', 30)
    if book:
        args.insert(1, '--book=' + book)
    if chapter is not None:
        args.insert(1, '--chapter=%d' % check_int(chapter, 'chapter', 1, 20))
    args.insert(1, '--limit=%d' % check_int(limit, 'limit', 1, 30))
    return args


def course_html(path):
    """课件位置（课程/ 下，如 高中数学/必修1/3.2-函数的基本性质/第2课时/课堂课件）→ '课程/<…>.html'；与 workspace_themes.course_path 同规则。"""
    text = check_text(path, 'path', 300)
    if not text:
        raise ToolError('path 不能为空：写 课程/ 下的位置，如 高中数学/必修1/3.2-函数的基本性质/第2课时/课堂课件')
    text = text.replace('\\', '/')
    text = text[len('课程/'):] if text.startswith('课程/') else text
    text = text[:-5] if text.lower().endswith('.html') else text
    parts = text.split('/')
    if not text or len(parts) > 6 or any(not p or p.startswith('.') or len(p) > 60 or not COURSE_SEGMENT.fullmatch(p) for p in parts):
        raise ToolError('path 须是 课程/ 下的相对位置（最多 6 层，每层是中文、字母、数字或 -_.()），'
                        '如 高中数学/必修1/3.2-函数的基本性质/第2课时/课堂课件')
    if parts[-1].endswith('.src'):
        raise ToolError('path 不能以 .src 结尾（那是源文件的名字）')
    return '课程/' + '/'.join(parts) + '.html'


def workspace_allowed(args):
    """workspace.py 子命令白名单：search、只读的 theme list / show / guide / source，只写 课程/ 的 theme build -，
    以及只新增或替换 上传/ 里一份资料的 upload -（教材、章、类型、文件名都要给，预览在后台转）。"""
    if any(not isinstance(a, str) or '\x00' in a for a in args):
        return False
    if args[:1] == ['search']:
        return True
    if args == ['theme', 'list']:
        return True
    if args[:2] == ['theme', 'guide']:
        return args[2:] in ([], ['--format=beamer'], ['--format=pptx'], ['--format=html'])
    if args[:2] == ['theme', 'show']:
        rest = args[3:]
        return (len(args) >= 3 and THEME_ID.fullmatch(args[2]) is not None
                and all(a in ('--css', '--format=beamer', '--format=pptx', '--format=html') for a in rest)
                and len(rest) == len(set(rest)) and sum(a.startswith('--format=') for a in rest) <= 1)
    if args[:2] == ['theme', 'source']:
        return len(args) == 3 and _course_ok(args[2])
    if args[:3] == ['theme', 'build', '-']:
        rest = args[3:]
        outs = [a for a in rest if a.startswith('--out=')]
        themes = [a for a in rest if a.startswith('--theme=')]
        flags = [a for a in rest if a in ('--catalog', '--no-overwrite', '--safe')]
        return (len(outs) == 1 and _course_ok(outs[0][len('--out='):]) and '--catalog' in flags and len(themes) <= 1
                and all(THEME_ID.fullmatch(t) for t in (themes[0][len('--theme='):].split(',') if themes else []))
                and len(outs) + len(themes) + len(flags) == len(rest) and len(set(rest)) == len(rest))
    if args[:2] == ['upload', '-']:
        rest = args[2:]
        keyed = dict(a.split('=', 1) for a in rest if a.startswith('--') and '=' in a)
        flags = [a for a in rest if a in ('--replace', '--preview-later')]
        return (set(keyed) == {'--name', '--type', '--book', '--chapter'} and keyed['--type'] in FIND_TYPES
                and 0 < len(keyed['--name']) <= 160 and len(keyed['--book']) <= 30
                and re.fullmatch(r'\d{0,2}', keyed['--chapter']) is not None and '--preview-later' in flags
                and len(keyed) + len(flags) == len(rest) and len(set(rest)) == len(rest))
    return False


def _course_ok(value):
    try:
        return course_html(value) == value
    except ToolError:
        return False


def run_workspace(args, label='workspace.py search', input=None, timeout=FIND_TIMEOUT):
    """运行 python3 workspace.py search / theme …（白名单见 workspace_allowed），把它的一行 JSON 包成 qb 式信封。
    input 是给标准输入的字节（theme build - 的源课件）；不给就接空的标准输入。"""
    if not workspace_allowed(args):
        raise ToolError('只允许 workspace.py search、theme list / show / guide / source / build 与 upload')
    if not _slots.acquire(timeout=QB_TIMEOUT):
        raise ToolError(f'{label}：已有 {MAX_PARALLEL} 个命令在运行，请稍后重试')
    try:
        stdin = {'input': input} if input is not None else {'stdin': subprocess.DEVNULL}
        proc = subprocess.run([sys.executable, WORKSPACE_SCRIPT, *args], cwd=ROOT, env=child_env(), **stdin,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise ToolError(f'{label} 超过 {timeout} 秒未完成，已终止') from None
    except OSError as e:
        raise ToolError(f'{label} 无法启动：{e}') from None
    finally:
        _slots.release()
    try:
        out = json.loads((proc.stdout or b'').decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise ToolError('%s 没有输出 JSON（返回码 %s）；stderr 末尾：%s' % (label, proc.returncode, _tail(proc.stderr))) from None
    if proc.returncode != 0 or not isinstance(out, dict) or out.get('ok') is not True:
        errors = out.get('errors') if isinstance(out, dict) else None
        raise ToolError('%s 失败：%s' % (label, '；'.join(map(str, errors or ['（未给出错误信息）']))))
    out.pop('ok', None)
    warnings = ['资料索引比来源旧，结果可能不含最新资料；在该机器上运行 python3 workspace.py index 更新'] if out.get('stale') else []
    return {'ok': True, 'data': out, 'warnings': warnings, 'errors': [], 'log_id': None}


def find(
    query: Annotated[str, Field(min_length=1, max_length=100, description='资料名、简称、编号、章节或主题词，如 滚动3、周考02、第三章 测评卷、正切 导学案、基本不等式 讲义')],
    kind: Annotated[list[Literal['资料', '题组', '考次']] | None, Field(max_length=3, description='只查这几类；不给三类都查')] = None,
    type: Annotated[Literal['备课稿', '课件', '学案', '习题', '试卷', '讲义', '教材'] | None, Field(description='只要这一类资料')] = None,
    book: Annotated[str | None, Field(max_length=30, description='只要这一册的资料，如 必修第一册、选择性必修第一册')] = None,
    chapter: Annotated[int | None, Field(ge=1, le=20, description='只要这一章的资料与题组')] = None,
    limit: Annotated[int, Field(ge=1, le=30, description='每类最多返回条数，默认 8')] = 8,
) -> Result:
    """按名称查找资料、题组与考次（workspace.py search，工作台资料目录 + 题库题组 + 考试公开导出），毫秒级。

    提到任何资料、试卷、题组、考次的名字或简称时先调用它；没找到才能说“没有”。匹配是字面加规则：中文数字与
    阿拉伯数字互通（滚动3 = 滚动习题(三)，周考2 = 周考02，第三章 = 第3章），常见别名（测评卷≈单元卷、课件≈PPT、
    学案≈导学案），标题优先于路径；不是语义检索，查不到时换个说法（更短的关键词、去掉修饰词）再试一次。

    data：资料[]（title、type、shelf 书架、book、chapter、section、answer 是否答案卷、path 仓库内路径、preview、
    bank_sets 这份资料入库后的题组编号、why 命中说明）；题组[]（set 编号、title、part 来源、chapter、section、lesson、
    count 题数、usable 可用题数）；考次[]（exam、date、scope、items、full_total）；各类 *_total 为命中总数（只返回前
    limit 条且分数不低于第一名 65% 的）；parsed 查询的拆分结果；stale 为 true 表示索引旧（见 warnings）。
    题组的题目用 bank_search(set=[编号]) 取；资料正文不在这里返回。
    """
    return envelope_result(run_workspace(find_args(query, kind, type, book, chapter, limit)))


def catalog_overview() -> Result:
    """资料目录概览（workspace.py search --overview）：只给数量与名称，不列出全部资料。

    data：counts 资料 / 题组 / 考次各多少；资料.by_type / by_shelf 书架 / by_book / by_chapter；题组.by_part 来源、
    questions 题数、usable 可用题数；系列[]（name、numbers，如 滚动习题 1–12、单元素养测评卷）；考次[]。
    具体找某份资料用 find。
    """
    return envelope_result(run_workspace(['search', '--overview']))


# ---------------- 课件主题（经 workspace.py theme 命令边界，只读） ----------------


def theme_list() -> Result:
    """PPT 设计示例、历史模板、Beamer 主题与角色素材（workspace.py theme list），数量以返回结果为准。

    默认同时交付可编辑 PPTX 与 LaTeX/PDF；明确只要一种时才生成单格式，均无动画。实际可用状态以返回结果为准。
    新 PPT 由 agent 从空白文稿逐页自主设计，不套现有主题/模板；公式必须为原生 OMML（m:oMath）。LaTeX 可复用主题包。
    data.themes[] 含 beamer / pptx 两组样张下载与本机构建命令，以及 id、name、original_name、mode 浅色/深色、summary、
    suits 适合的课型、stickers 贴画集、sticker_count、has_banner、has_wallpaper、swatches 主要颜色、sources 来源课件、status；
    data.asset_sets[]：各贴画集的 key、name、kind（sticker/banner/wallpaper/mascot）、ok；data.build 为默认双格式制作流程；
    data.formats 为支持的查询格式，data.default_outputs 为默认 PPTX、TeX、PDF 交付；data.format=beamer 只保留旧查询兼容。
    data.guide / data.components 为说明与组件词表。选好主题后用 theme_show 看配色、素材与 PPTX/POTX/PDF/源码包下载入口。
    """
    return envelope_result(run_workspace(['theme', 'list'], 'workspace.py theme list'))


def theme_show(
    id: Annotated[str, Field(min_length=2, max_length=31, pattern=r'^[a-z][a-z0-9-]{1,30}$', description='主题 id，如 ultraman、balala、doubao、genshin、bright；全部见 theme_list')],
    include_css: Annotated[bool, Field(description='兼容旧 HTML：附上 CSS 和 deck.js；默认静态双格式工作流不需要')] = False,
    format: Annotated[Literal['beamer', 'pptx', 'html'], Field(description='资料查询格式，默认 beamer 兼容旧调用；PPT 自主设计/原生OMML规范选 pptx，LaTeX可复用主题；生成默认双格式；明确HTML才选html')] = 'beamer',
) -> Result:
    """一套课件主题的配色、角色素材与 PPTX/POTX、Beamer 源码包/PDF 入口（workspace.py theme show）。

    data：tokens 全部颜色令牌、contrast 文字对比度核对（都要 ≥ 4.5:1）、adjusted 为投影调深过的颜色及原值、assets 这套主题的
    横幅/壁纸/贴画（path、尺寸、ok）、rights 版权说明、prompts 素材提示词、sources 来源课件、build 本机编译命令。
    默认 format=beamer 提供 TeX 主题与固定可信源码包下载信息：工作台认证后 GET /api/theme/sample?id=<id>&format=zip，
    format=pdf 取静态样张；format=pptx 提供 PPT 自主设计规范，设计示例与历史模板下载分别用 format=pptx / format=potx。
    新 PPT 从空白演示文稿逐页自主设计，不套这些模板；公式必须为原生 OMML（m:oMath）。LaTeX 可复用主题包。
    默认同时交付 PPTX 与 LaTeX/PDF，明确只要一种才单独生成；旧 theme pptx/slides 仅供历史复现。format 默认值仅控制查询资料。
    不向 MCP 提交任意编译任务。格式为 html 时返回旧 HTML 说明；
    include_css=true 保留附带 css、js 与 kit 版本的兼容能力。Beamer 组件与示例请读 theme_components(format="beamer")。
    """
    if not isinstance(id, str) or not THEME_ID.fullmatch(id):
        raise ToolError('id 须为主题 id（小写字母开头的英文短名，如 genshin）')
    if format not in ('beamer', 'pptx', 'html'):
        raise ToolError('format 只能是 beamer、pptx 或 html')
    return envelope_result(run_workspace(['theme', 'show', id, '--format=' + format] + (['--css'] if include_css else []),
                                         'workspace.py theme show'))


def theme_components(
    format: Annotated[Literal['beamer', 'pptx', 'html'], Field(description='资料查询格式，默认beamer兼容旧调用；生成默认双格式，pptx查询逐页自主设计与原生OMML规范，不强制JSON页型；明确HTML才选html')] = 'beamer',
) -> Result:
    """查询课件内容规格；默认查询 Beamer 资料保持旧调用兼容，生成默认 PPTX 与 LaTeX/PDF 双格式。

    data：pages 页型规范、page_types 页型清单、components 组件词表、example 完整 TeX 示例、themes 可用主题 id、
    path_rule 源文件位置、rules 必守规则。题目与解析静态分页，留白供批注；方法汇总、对照表和小结必须总结后置，
    放在相应方法与例题讲完之后。用 theme_show 取所选主题的配色、素材与源码包，再在本机用 CLI/XeLaTeX 编译 PDF。
    MCP 不编译任意 TeX；验收后仅在用户已授权上传服务器时用 material_upload 上传 PDF。
    format=pptx 返回从空白文稿逐页自主设计及原生 OMML 公式规范，不套主题、模板或固定卡片，不强制 JSON 页型。
    公式必须包含真实 m:oMath；text+tex 配对与公式图片均不是原生可编辑公式。可用本机 工具/pptx_omml.py 写入并校验。
    默认同时交 PPTX 与 LaTeX/PDF；LaTeX 可用 theme beamer。theme pptx/slides 仅作历史复现，不主动附加动画。
    format=html 保留旧 HTML 组件与示例，仅用户明确要 HTML 时读取，并由 theme_build 构建 HTML。
    """
    if format not in ('beamer', 'pptx', 'html'):
        raise ToolError('format 只能是 beamer、pptx 或 html')
    return envelope_result(run_workspace(['theme', 'guide', '--format=' + format], 'workspace.py theme guide'))


def theme_source(
    path: Annotated[str, Field(min_length=1, max_length=300, description='已构建课件的位置：课程/ 下的相对路径，如 高中数学/必修1/3.2-函数的基本性质/第2课时/课堂课件（可带或不带 .html）')],
) -> Result:
    """仅用户明确要 HTML 时，取回旧 HTML 课件中的源文件（workspace.py theme source）。

    改完再用 theme_build 同一个 path、overwrite=true 构建 HTML；此工具不读取 Beamer/TeX。
    data：path、title、source（完整源课件 HTML）。只认主题库构建的 HTML 课件；找资料名先用 find。
    """
    return envelope_result(run_workspace(['theme', 'source', course_html(path)], 'workspace.py theme source'))


def theme_build(
    source: Annotated[str, Field(min_length=1, max_length=MAX_COURSE_SOURCE, description='仅 HTML 源课件，不接受 TeX；<body> 里是 <section class="slide"> 各页；写法照 theme_components(format="html")')],
    path: Annotated[str, Field(min_length=1, max_length=300, description='写到 课程/ 下的位置，不写扩展名，如 高中数学/必修1/3.2-函数的基本性质/第2课时/课堂课件')],
    themes: Annotated[list[str] | None, Field(max_length=5, description='主题 id（全部见 theme_list），第一个为默认，可带几套供 HTML 右上角切换；不给就用源课件的 deck:theme 或明亮')] = None,
    overwrite: Annotated[bool, Field(description='课程/<path>.html 已存在时是否替换（只能替换主题库构建的课件）；默认 false，已存在就报错')] = False,
) -> Result:
    """仅用户明确要 HTML 时，把源 HTML 构建成单文件离线 HTML（workspace.py theme build - --catalog）。

    此工具不生成 PDF/PPTX，也不编译任意 TeX；默认本机交付自主设计且含原生 OMML 公式的 PPTX 与 LaTeX/PDF。连接远程 MCP 调用本工具前须已有上传授权。
    写到 课程/<path>.html 并重建资料目录。写法用 theme_components(format="html")。
    课件内嵌 KaTeX、字体、所选主题与贴画，断网能打开；工作台资料库里马上能找到（本机或服务器，看连的是哪一台）。
    data：out 写到的位置、title、themes、slides 页数、bytes 大小、external_refs 网络引用数（必须为 0）、contrast 各主题
    文字对比度是否达标、assets 内嵌的贴画、catalog 目录条数。只写 课程/ 下主题库生成的课件，不碰题库、考试与学生资料；
    源课件里引用本地图片会被拒绝（用内联 SVG）。构建成功不等于内容正确：交付前按技能 courseware-html 复核，状态“未复核”。
    """
    if not isinstance(source, str) or not source.strip():
        raise ToolError('source 须为源课件 HTML（写法见 theme_components(format="html")）')
    if any((ord(c) < 32 and c not in '\n\r\t') or ord(c) == 127 for c in source):
        raise ToolError('source 不能含控制字符')
    if len(source.encode('utf-8')) > MAX_COURSE_SOURCE:
        raise ToolError(f'源课件超过 {MAX_COURSE_SOURCE // 1024} KB，拆成几份课件')
    args = ['theme', 'build', '-', '--out=' + course_html(path)]
    ids = check_list(themes, 'themes', 5)
    bad = [i for i in ids if not isinstance(i, str) or not THEME_ID.fullmatch(i)]
    if bad:
        raise ToolError('themes 只能是主题 id（小写字母开头的英文短名，全部见 theme_list）')
    if ids:
        args.append('--theme=' + ','.join(dict.fromkeys(ids)))
    args.append('--catalog')
    if not overwrite:
        args.append('--no-overwrite')
    return envelope_result(run_workspace(args, 'workspace.py theme build', input=source.encode('utf-8')))


def material_upload(
    name: Annotated[str, Field(min_length=1, max_length=160, description='文件名（带扩展名），如 3.2 函数的单调性 讲义.pdf；只收 pdf、docx、doc、pptx、ppt、html、htm、md')],
    type: Annotated[Literal['备课稿', '课件', '学案', '习题', '试卷', '讲义', '教材'], Field(description='资料类型，按老师说的选')],
    book: Annotated[str | None, Field(max_length=30, description='教材：必修第一册、选择性必修第一册；不属于某一册就不给（归到“综合资料”）')] = None,
    chapter: Annotated[int | None, Field(ge=1, le=20, description='第几章；不分章不给（归到“全册”）')] = None,
    content_base64: Annotated[str | None, Field(max_length=MATERIAL_MAX_B64, description='文件内容的 base64（PDF、Word、PPT 用）；与 content_text 二选一')] = None,
    content_text: Annotated[str | None, Field(max_length=MATERIAL_MAX_BYTES, description='文本文件（html、htm、md）的内容，UTF-8；与 content_base64 二选一')] = None,
    replace: Annotated[bool, Field(description='同名资料已在时是否替换；默认 false，已在就报错，问过老师再用 true')] = False,
) -> Result:
    """上传一份资料到工作台资料库（workspace.py upload）：只能新增或替换，不能删除（删除只在网页上做，可以恢复）。

    存到 上传/<教材>/<第N章>/<类型>/<文件名>，教材、章、类型按参数归类（不从文件名猜），资料库里马上能打开；Word/PPT
    的预览在后台转（几秒到一两分钟）。连 qb-remote（公网）或 qb-server 就传到服务器，连 qb-local 就放在本机仓库。
    Beamer 课件先在本机编译并验收 PDF，用户已明确授权上传服务器后再用本工具上传；theme_build 只用于用户显式要求的 HTML。
    本机做好的 PDF、Word、PPT、HTML 等均可上传。经 MCP 单个文件不超过 11 MB，
    更大的在网页“上传”或用本机脚本。上传的 HTML 在浏览器沙盒里打开（脚本照跑，拿不到工作台的登录）。
    data：path 在资料库的位置、title、format、bytes、replaced 是否替换了同名资料、preview（Word/PPT 为 pending）、
    catalog 目录更新结果。同名已在而 replace=false 时报错；名字里带“考卷”“成绩”“学情”等字样的文件按隐私规则不公开，会被拒绝。
    """
    if (content_base64 is None) == (content_text is None):
        raise ToolError('content_base64 与 content_text 二选一：PDF、Word、PPT 给 base64，html、md 可直接给文本')
    if content_text is not None:
        data = content_text.encode('utf-8')
    else:
        try:
            data = base64.b64decode(content_base64, validate=True)
        except (ValueError, binascii.Error):
            raise ToolError('content_base64 不是合法的 base64') from None
    if not data:
        raise ToolError('文件是空的')
    if len(data) > MATERIAL_MAX_BYTES:
        raise ToolError(f'经 MCP 上传的文件不能超过 {MATERIAL_MAX_BYTES >> 20} MB：更大的请在网页资料库“上传”，或用本机「上传到服务器」脚本')
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ToolError('文件名不能含控制字符')
    args = ['upload', '-', '--name=' + name, '--type=' + type, '--book=' + (book or '综合资料'),
            '--chapter=' + (str(chapter) if chapter else ''), '--preview-later']
    if replace:
        args.append('--replace')
    return envelope_result(run_workspace(args, 'workspace.py upload', input=data, timeout=UPLOAD_TIMEOUT))


# ---------------- 入库工具（写题库；dry_run 默认 True 只预演，正式写入要确认码） ----------------
OriginalFile = Annotated[str, Field(max_length=400, description='原件相对原件根（originals_root）的相对路径，如 备课/创学案（校本导学案）/第二章/xxx.docx；不在这个根下会被 qb 拒绝')]
DraftCode = Annotated[str, Field(pattern=CODE_PATTERN, max_length=60, description='草稿代号（字母、数字、汉字开头，可含 _ . -），draft 与 commit 须一致，如 cx-2.1')]
DryRun = Annotated[bool, Field(description='为 true（默认）时只预演：带 --dry-run 校验与统计、不写文件，并返回 confirm 确认码；核对无误后传 false 并带 confirm 才正式写入')]
Confirm = Annotated[str | None, Field(max_length=64, description='正式写入（dry_run=false）时必填：相同参数预演返回的 confirm；30 分钟内有效、只能用一次，参数、输入文件、题库索引或考试文件在预演后变化即作废')]
TexFileOpt = Annotated[str | None, Field(max_length=400, description='原件根（originals_root）下的 .tex 相对路径，如 备课/xx/xxx.tex；与直传参数三选一')]
TexText = Annotated[str | None, Field(max_length=MAX_TEX_TEXT_BYTES, description='qitem LaTeX 纯文本（UTF-8，编码后 ≤ 200 KB；带题图的题必须走 ingest_zip 的 question-bank-agent ZIP）；三选一')]
TexB64 = Annotated[str | None, Field(max_length=MAX_BASE64_CHARS, description='.tex 文件内容的标准 base64（解码后不超过 20 MB），与 filename 一起用；三选一')]
TexB64Name = Annotated[str | None, Field(max_length=120, description='content_base64 的原文件名（.tex；目录部分与非法字符会被去掉）')]
ZipFileOpt = Annotated[str | None, Field(max_length=400, description='原件根（originals_root）下的 .zip 相对路径（question-bank-agent/v1 题包）；与 zip_base64 + zip_filename 二选一')]
ZipB64 = Annotated[str | None, Field(max_length=MAX_BASE64_CHARS, description='question-bank-agent/v1 ZIP 内容的标准 base64（解码后不超过 20 MB），与 zip_filename 一起用；agent 免 scp 直传，包落 收件箱/批量入库/ 后入库；与 file 二选一')]
ZipB64Name = Annotated[str | None, Field(max_length=120, description='zip_base64 的原文件名（.zip；目录部分与非法字符会被去掉）')]


# ---------------- 分类标注（agent 标签：只能从候选里选，不能覆盖教师、原书与金标；正式写入要确认码） ----------------
DECISIONS_DIR = 'scratch/分类决定'


class ClassifyDecision(BaseModel):
    id: Annotated[str, Field(pattern=ID_PATTERN, description='题库 ID（classify_propose 给出的）')]
    lesson_id: Annotated[str, Field(min_length=1, max_length=40, description='该题 candidates 里的课时，如 dx-3.2.1-1')]
    topic: Annotated[str, Field(min_length=1, max_length=60, description='该题 candidates 里的探究点名称，原样照抄')]
    reason: Annotated[str, Field(min_length=4, max_length=400, description='判断依据：用“”引用题干里的关键词或式子，不能只写结论')]
    confidence: Literal['高', '中', '低']


def _topic_add_values(values, name, limit=20, max_len=60):
    values = check_list(values, name, limit)
    out = []
    for value in values:
        if not isinstance(value, str):
            raise ToolError('%s 每项须为字符串' % name)
        value = check_text(value, name, max_len)
        if value is None:
            raise ToolError('%s 每项不能为空' % name)
        if value not in out:
            out.append(value)
    return out


def _topic_add_args(lesson_id, topic, summary=None, section=None, lesson=None, methods=None,
                    patterns=None, pitfalls=None, subs=None, reason=None, dry_run=True):
    lesson_id = check_text(lesson_id, 'lesson_id', 40)
    if not lesson_id or not ID_RE.fullmatch(lesson_id):
        raise ToolError('lesson_id 格式不对（综合分类固定使用 cx-comprehensive）')
    topic = check_text(topic, 'topic', 60)
    if not topic:
        raise ToolError('topic 不能为空')
    if topic.startswith('-'):
        raise ToolError('topic 不能以 - 开头')
    summary = check_text(summary, 'summary', 400)
    section = check_text(section, 'section', 20)
    if section and not SECTION_RE.fullmatch(section):
        raise ToolError('section 须为小节号，如 2.3')
    if lesson is not None:
        lesson = check_int(lesson, 'lesson', 1, 99)
    methods = _topic_add_values(methods, 'methods')
    patterns = _topic_add_values(patterns, 'patterns')
    pitfalls = _topic_add_values(pitfalls, 'pitfalls')
    subs = _topic_add_values(subs, 'subs', max_len=30)
    reason = check_text(reason, 'reason', 400)
    args = ['classify', 'topic-add', lesson_id, topic]
    for flag, value in (('--summary', summary), ('--section', section), ('--lesson', lesson), ('--reason', reason)):
        if value is not None:
            args.append('%s=%s' % (flag, value))
    for flag, values in (('--method', methods), ('--pattern', patterns), ('--pitfall', pitfalls), ('--sub', subs)):
        args.extend('%s=%s' % (flag, value) for value in values)
    return _write_flag(args, dry_run)


def classify_propose(
    chapters: Annotated[list[int] | None, Field(max_length=10, description='只要这几章的题，如 [3]；不给就全部章')] = None,
    limit: Annotated[int, Field(ge=1, le=50, description='一次最多几道，默认 20（逐题判断，别贪多）')] = 20,
) -> Result:
    """取一批待判题与各自的候选探究点（qb classify propose --pending；只在 scratch/分类决定/ 临时写一个包，不改题库）。

    data：vocab_version（提交时原样带上）、decision_format、items[]（id、text 题干、lessons 候选课时、hint 资料自带的栏目标题、
    current 现有机器标签、candidates[]：lesson_id、topic、definition 定义、score、examples 例题 ID）。逐题读题干，从 candidates
    里选一个；reason 要用“”引用题干原文；拿不准就给 confidence=低（留待处理，不进选题）。然后用 classify_commit 提交。
    """
    bad = [c for c in (chapters or []) if not isinstance(c, int) or isinstance(c, bool) or not 1 <= c <= 20]
    if bad:
        raise ToolError('chapters 只能是 1–20 的章号')
    rel = f"{DECISIONS_DIR}/propose-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
    (Path(ROOT) / DECISIONS_DIR).mkdir(parents=True, exist_ok=True)
    args = ['classify', 'propose', '--pending', '--limit=%d' % limit, '--out=' + rel]
    if chapters:
        args += ['--chapters', *[str(c) for c in dict.fromkeys(chapters)]]
    env = run_qb(args)
    target = Path(ROOT) / rel
    try:
        bundle = json.loads(target.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise ToolError('qb classify propose 没有写出待判题包') from None
    finally:
        target.unlink(missing_ok=True)                  # 包只给这次调用看，决定另写
    return envelope_result({'ok': True, 'data': bundle, 'warnings': env.get('warnings') or [], 'errors': [], 'log_id': env.get('log_id')})


def classify_topic_add(
    lesson_id: Annotated[str, Field(max_length=40, description='课时或自定义分类 ID；综合分类固定使用 cx-comprehensive')],
    topic: Annotated[str, Field(min_length=1, max_length=60, description='新建探究点/主标签名称')],
    summary: Annotated[str | None, Field(max_length=400, description='标签定义，可选')] = None,
    section: Annotated[str | None, Field(max_length=20, description='教材小节号，可选')] = None,
    lesson: Annotated[int | None, Field(ge=1, le=99, description='课时序号，可选')] = None,
    methods: Annotated[list[str] | None, Field(max_length=20, description='方法词，可选')] = None,
    patterns: Annotated[list[str] | None, Field(max_length=20, description='规则正则，可选')] = None,
    pitfalls: Annotated[list[str] | None, Field(max_length=20, description='易错点，可选')] = None,
    subs: Annotated[list[str] | None, Field(max_length=20, description='该主标签的小分类，可选')] = None,
    reason: Annotated[str | None, Field(max_length=400, description='为什么需要新标签，可选')] = None,
    dry_run: DryRun = True,
    confirm: Confirm = None,
) -> WriteResult:
    """新增 agent 自定义探究点词表项（qb classify topic-add）。

    只创建词表条目，不会给任何题目写标签；新条目标记 source=agent、confirmed=false。
    综合分类使用 lesson_id=cx-comprehensive，主题名例如“不等式”“极坐标”，并可在 subs 中给出小分类。
    仍须先预演取得 confirm，再用相同参数正式写入。
    """
    real = _topic_add_args(lesson_id, topic, summary, section, lesson, methods, patterns, pitfalls, subs, reason, False)
    dry = _topic_add_args(lesson_id, topic, summary, section, lesson, methods, patterns, pitfalls, subs, reason, True)
    return single_write('classify_topic_add', real, dry_run, confirm, watch=label_watch)


def classify_commit(
    items: Annotated[list[ClassifyDecision], Field(min_length=1, max_length=50, description='每道题的决定')],
    vocab_version: Annotated[str, Field(min_length=1, max_length=40, description='classify_propose 返回的 vocab_version，原样带上')],
    dry_run: DryRun = True,
    confirm: Confirm = None,
) -> WriteResult:
    """提交 agent 的分类决定（qb classify commit，写 题库/必修1/主题标注.json 与 分类/待核对.json，默认预演）。

    每项只能选该题 candidates 里的 (lesson_id, topic)；教师改过的、原书自带的、金标准里的题一律跳过（stats.protected）；
    高/中置信度直接进选题题池（by=agent，confirmed=false，不冒充教师确认），低置信度进待处理。reason 必须引用题干原文。
    data.stats：accepted 写入、pending 待处理、withdrawn 撤回的旧标签、protected 跳过。预演不写文件并返回 confirm，
    核对后用同样的 items 加 dry_run=false 与 confirm 正式写入。服务器上的写入随每 10 分钟的同步提交；老师在网页“修改标签”随时可改。
    """
    rows = [item.model_dump() if hasattr(item, 'model_dump') else dict(item) for item in items]
    blob = json.dumps({'vocab_version': vocab_version, 'items': rows}, ensure_ascii=False, sort_keys=True, indent=1) + '\n'
    rel = f"{DECISIONS_DIR}/{hashlib.sha256(blob.encode('utf-8')).hexdigest()[:16]}.json"   # 同样的决定同一个文件：确认码对得上
    path = Path(ROOT) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(blob, encoding='utf-8')
    return single_write('classify_commit', ['classify', 'commit', rel], dry_run, confirm, files=[str(path)], watch=label_watch)



def ingest_tex(file: TexFileOpt = None, content_text: TexText = None, content_base64: TexB64 = None,
               filename: TexB64Name = None, dry_run: DryRun = True, confirm: Confirm = None) -> WriteResult:
    """LaTeX qitem 直通入库（qb ingest tex，写题库，默认预演）。只收纯文本；带题图的题必须走 ingest_zip 的 question-bank-agent ZIP。

    题源三选一：file（原件根下的 .tex，qitem 环境）、content_text（qitem LaTeX 纯文本，≤ 200 KB，免 scp 直传）、
    content_base64 + filename（.tex 直传，≤ 20 MB）。直传内容先落 收件箱/批量入库/（同名同内容复用，同名不同内容另存 -2；
    content_text 按内容哈希命名，路径稳定，确认码照样对得上正式写入）。qb 临时编译抽检通过后才发布，重复 ID、题图冲突都会被拒绝。
    data：items 题数、ids、out 题库文件、indexed 是否进索引、compile_failed、duplicates、source_sha256、sample_pdf 抽检 PDF、dry_run。
    预演（dry_run=true）不写文件并返回 confirm；核对后用同样的参数加 dry_run=false 与 confirm 正式入库。
    """
    path = tex_source(file, content_text, content_base64, filename)
    real = ['ingest', 'tex', path]
    return single_write('ingest_tex', real, dry_run, confirm, files=[path])


def ingest_zip(file: ZipFileOpt = None, zip_base64: ZipB64 = None, zip_filename: ZipB64Name = None,
               dry_run: DryRun = True, confirm: Confirm = None) -> WriteResult:
    """导入 question-bank-agent/v1 ZIP（qb ingest zip，写题库，默认预演）。

    file 是符合 qbank-zip 契约的 .zip（原件根相对路径）；或 zip_base64 + zip_filename 直传（≤ 20 MB，免 scp）：包先落
    收件箱/批量入库/（与 ingest_batch 同一条通道：同名同内容复用，同名不同内容另存 -2），接同一条入库命令。
    ZIP 来源级别为 document（无原始页码）。data 字段同 ingest_tex。预演（dry_run=true）不写文件并返回 confirm；
    正式入库传 dry_run=false 与 confirm。
    """
    path = zip_source(file, zip_base64, zip_filename)
    real = ['ingest', 'zip', path]
    return single_write('ingest_zip', real, dry_run, confirm, files=[path])


def ingest_draft(file: OriginalFile, code: DraftCode, dry_run: DryRun = True, confirm: Confirm = None) -> WriteResult:
    """Word 转段落台账（qb ingest draft，写 scratch/入库草稿/，默认预演）。

    把 .docx 解析成段落台账 <code>.ledger.json 与题图，供人工核对段落归属后写 <code>.decision.json，再用
    ingest_commit 入库。含未识别 Word 公式（unknown_omml）时不能提交。data：ledger 台账路径、paragraphs 段数、
    source_sha256、dry_run。预演（dry_run=true）不写文件并返回 confirm；正式生成台账传 dry_run=false 与 confirm。
    """
    real = ingest_draft_args(file, code, dry_run=False)
    return single_write('ingest_draft', real, dry_run, confirm, files=[real[2]])


def ingest_commit(code: DraftCode, dry_run: DryRun = True, confirm: Confirm = None) -> WriteResult:
    """校验段落归属决定后入库（qb ingest commit，写题库，默认预演）。

    读取 scratch/入库草稿/<code>.ledger.json 与 <code>.decision.json：原件未变、段落 100% 归属、无未识别公式才允许
    入库；决定文件只能给段落归属，不能重打正文。data 字段同 ingest_tex。预演（dry_run=true）不写文件并返回 confirm；
    确认码同时绑定台账、决定文件与台账记录的 Word 原件，预演后任一改动都要重新预演。
    """
    real = ingest_commit_args(code, dry_run=False)
    return single_write('ingest_commit', real, dry_run, confirm, files=draft_files(check_code(code)))


ZxxkCodes = Annotated[list[Annotated[str, Field(max_length=20)]], Field(min_length=1, max_length=MAX_ZXXK_CODES, description='学科网清单（题库/来源清单/学科网.json）里的代号，一次 1–%d 份，如 ["a33", "a34"]' % MAX_ZXXK_CODES)]
ZxxkCode = Annotated[str, Field(max_length=20, description='学科网清单里的一个代号，如 a33')]
BatchInbox = Annotated[str | None, Field(max_length=200, description='私有收件箱（<private_root>/收件箱/）里的压缩包相对路径；三选一')]
BatchDownload = Annotated[str | None, Field(max_length=120, description='导入目录（默认 ~/Downloads，配置 ingest.import_dirs）里的压缩包文件名，如 学科网资料2026092601(39)份.zip；会先复制进 收件箱/批量入库/；三选一')]
BatchZipB64 = Annotated[str | None, Field(max_length=MAX_BASE64_CHARS, description='压缩包内容的标准 base64（解码后不超过 20 MB），与 zip_filename 一起用；agent 在别的机器上免 scp 直传入库；三选一')]
BatchZipName = Annotated[str | None, Field(max_length=120, description='zip_base64 的原文件名（.zip；目录部分与非法字符会被去掉）')]
BatchName = Annotated[str | None, Field(max_length=40, description='批次目录名（默认取压缩包名里的日期，如 2026-09-26）')]


def ingest_batch(file: BatchInbox = None, download: BatchDownload = None,
                 zip_base64: BatchZipB64 = None, zip_filename: BatchZipName = None,
                 batch: BatchName = None,
                 dry_run: DryRun = True, confirm: Confirm = None) -> WriteResult:
    """学科网资料批量入库（qb ingest batch，默认预演）。

    解压（GBK 文件名、内层 zip）、体检、分类（解析版入库；原卷版、教案、课件、知识梳理、自动编号版式、重复文件等跳过并
    写明原因）、配对、推断小节、续编代号。预演在临时目录抽取、编译，data.docs[] 给出每份的代号、类型、小节、是否已登记、
    预演统计（题数、带答案、编译、可用、公式转换），另有 report 预演报告、sample_pdf 抽检教师版、audit_pdfs 公式对照页
    （都在仓库 scratch/入库批次/ 下）；原件根、清单、题库都不动。正式写入（dry_run=false 与 confirm）：原件复制进原件根的
    批次目录（同名不同内容时拒绝），登记 题库/来源清单/学科网.json，再按 ingest zxxk 入库（编号保护、只写用到的题图、
    自动精确去重），data 另有 ingested 与 commit_message。最长 15 分钟。
    压缩包三条路三选一：file（收件箱相对路径）、download（导入目录文件名）、zip_base64 + zip_filename（直接上传，免 scp）。
    """
    path = batch_source(file, download, zip_base64, zip_filename)
    args = ['ingest', 'batch', path]
    if given(batch):
        if not BATCH_NAME_RE.fullmatch(batch.strip()):
            raise ToolError('batch 只能含字母、数字、汉字和 _ . -，最长 40 个字符')
        args.append('--batch=' + batch.strip())
    envs, code = write_flow('ingest_batch', [(args + ['--apply'], INGEST_TIMEOUT)], [(args, INGEST_TIMEOUT)], dry_run, confirm,
                            files=[path, zxxk_manifest_path()])
    return write_result(envs[0], code, {'file': os.path.relpath(path, inbox_root())}, dry_run)


def ingest_zxxk(codes: ZxxkCodes, dry_run: DryRun = True, confirm: Confirm = None) -> WriteResult:
    """学科网 Word 入库（qb ingest zxxk，写题库，默认预演）。

    文档先在 题库/来源清单/学科网.json 登记（代号、相对路径、章节）；预演在临时目录抽取、编译，报告每份的题数、带答案、
    编译通过、可用数与编号对照（matched 沿用旧 ID、new 新题、vanished 消失的旧 ID），题库逐字节不变。正式写入：
    重抽已入库文档时按内容沿用旧 ID 与旧重复标记；被引用的旧 ID 对不上时拒绝写入（MCP 不能强制，需教师在命令行决定）；
    只写被题目引用的题图，写入后重建索引并自动标记精确重复。data：docs[]（id、items、answered、compiled、usable、
    mtef_converted/failed、guard）、compile_failed、blocked、file_warnings、index_count、dedupe。一次最多 8 份，最长 15 分钟。
    """
    real = ingest_zxxk_args(codes, dry_run=False)
    return single_write('ingest_zxxk', real, dry_run, confirm, files=zxxk_files(zxxk_codes(codes)), timeout=INGEST_TIMEOUT)


def ingest_remove(code: ZxxkCode, dry_run: DryRun = True, confirm: Confirm = None) -> WriteResult:
    """退回一份学科网文档（qb ingest remove，写题库，默认预演）。

    删除 题库/必修1/外部/zx-<代号>.json 与它的题图，清单里这一份改为跳过并记下原因，重建索引。题目被标注、题池、验收集
    或学情档案引用时拒绝（MCP 不能强制，需教师在命令行加 --force）。data：code、items、media、refs、dry_run。
    """
    real = ingest_remove_args(code, dry_run=False)
    return single_write('ingest_remove', real, dry_run, confirm, files=[zxxk_manifest_path()])


def bank_reindex(dry_run: DryRun = True, confirm: Confirm = None) -> WriteResult:
    """按题库文件重建 index.json 与 待修清单.md（qb bank reindex，默认预演）。

    题库文件与索引不一致（只读命令报“题库索引与题库文件不一致”）时用。预演只数题库文件与题目，不写文件。data：files、
    count、dry_run。
    """
    return single_write('bank_reindex', ['bank', 'reindex'], dry_run, confirm)


def audit_formulas(
    code: ZxxkCode,
    limit: Annotated[int, Field(ge=1, le=500, description='随机抽多少个转换成功的公式（默认 40）')] = 40,
    seed: Annotated[int, Field(ge=0, le=1_000_000, description='抽样种子（默认 0，同样参数结果可复现）')] = 0,
    all_formulas: Annotated[bool, Field(description='为 true 时列出全部公式对象（大文档可达几十页）')] = False,
) -> Result:
    """MathType 公式对照页（qb ingest audit-formulas）：Word 预览图 ↔ 转出的 LaTeX，排成 PDF 供教师抽查。

    只读原件、不写题库；PDF 写在仓库 scratch/公式对照/ 下，返回相对路径。转换失败的公式写明原因（它们在题库里带
    “未转换”警告，不进选题池）。data：file、objects、converted、failed、failure_reasons、listed、previews、
    wmf_converted、latex_compile_failed、preview_failed、pdf。
    """
    return envelope_result(run_qb(audit_formulas_args(code, limit, seed, all_formulas), INGEST_TIMEOUT))


# ---------------- 考试工具（写入开启且本机私有根存在时才注册；返回一律脱敏） ----------------
ExamName = Annotated[str, Field(pattern=EXAM_PATTERN, max_length=60, description='考次，如 周考03；即私有 考卷/<考次>/ 与公开 考试/<考次>/ 的目录名')]
InboxFile = Annotated[str | None, Field(max_length=200, description='私有收件箱（<private_root>/收件箱/）下的相对路径，如 周考03/周考03.docx；与 base64 上传二选一')]
Base64Content = Annotated[str | None, Field(max_length=MAX_BASE64_CHARS, description='文件内容的标准 base64（解码后不超过 20 MB），与收件箱路径二选一；会存进 收件箱/<考次>/')]
UploadName = Annotated[str | None, Field(max_length=200, description='base64 上传时的原文件名（据扩展名判断格式；目录部分与非法字符会被去掉）')]
DateText = Annotated[str | None, Field(pattern=DATE_PATTERN, description='考试日期 YYYY-MM-DD')]
ScopeList = Annotated[list[Annotated[str, Field(pattern=SECTION_PATTERN)]] | None, Field(max_length=30, description='考查范围小节，如 ["1.1", "2.3"]')]


def trim_show(env, item=None, brief=False, limit=10):
    """exam show 的输出较长：可只留一题、brief 去掉 LaTeX 与候选列表、按 limit 截断每题候选（截断时记 candidates_truncated_to）。"""
    data = env.get('data') if isinstance(env.get('data'), dict) else {}
    items = [i for i in data.get('items') or [] if isinstance(i, dict)]
    if item:
        items = [i for i in items if i.get('id') == item]
        if not items:
            raise ToolError('%s 的试卷里没有题号 %s' % (data.get('exam') or '该考次', item))
    out, cut = [], False
    for it in items:
        it = dict(it)
        if brief:
            for key in SHOW_LATEX_FIELDS + ('candidates',):
                it.pop(key, None)
        elif isinstance(it.get('candidates'), list) and len(it['candidates']) > limit:
            it['candidates'], cut = it['candidates'][:limit], True
        out.append(it)
    data = dict(data, items=out)
    if cut:
        data['candidates_truncated_to'] = limit
    return dict(env, data=data)


def exam_list() -> Result:
    """考次列表与进度（qb exam list，只读）。

    data.exams[]：exam、date、scope、items 题数、full_total 试卷总分、public 是否已发布公开部分、private 本机是否有私有
    考卷、published_at、stages（registered 已登记 / pool 已建题池 / stats 已有匿名统计 / answers 已录小题分 / selected
    已选题 / rendered 已出 PDF / checked 最近一次核对是否通过）、shortage 题池不足的题数、confirmed 教师确认的候选数。
    """
    return envelope_result(run_qb(['exam', 'list'], privacy=Privacy()))


def exam_show(
    exam: ExamName,
    item: Annotated[str | None, Field(pattern=ITEM_PATTERN, max_length=40, description='只看这一题，如 q05、q17-2')] = None,
    brief: Annotated[bool, Field(description='为 true 时只留评分卡：去掉题干/答案/解答 LaTeX 与候选列表（题池计数仍在）')] = False,
    candidate_limit: Annotated[int, Field(ge=0, le=1000, description='每题最多返回多少道候选，默认 10')] = 10,
) -> Result:
    """某次考试的试卷题、评分卡、题池与匿名统计（qb exam show，只读，只依赖公开导出）。

    data：exam、date、scope、full_total、note、source、published_at、pool_built_at；items[] 逐题 id、label、type、full、
    final、parent、lesson_id/topic/topic_by、stem_latex/part_latex/answer_latex/solution_latex、difficulty_est/difficulty_by
    （预估）、measured（实测得分率、难度、区分度、人数；small_sample=true 时区分度只作参考）、difficulty 与 difficulty_source
    （实测/预估/压轴/无）、pool 题池计数（layer1 同探究点、layer2 扩展候选、usable、confirmed、excluded、stars、shortage）、
    pool_reason、candidates[]（id、layer、score 匹配分 0–100 只用于排序、sim、type、difficulty 规则推断、topic_by、
    label_confirmed、subs 二级小标签数组、source_level、status auto/confirmed/excluded、by、stars、active 当前本题可选资格、
    added_effective 生效挂载、built 是否来自建池）。导出同类题先筛 active=true，再用 bank_validate 核对 usable；
    星级只用于排序，不能替代资格。逐题核实对应小问和解题方法，不能只取标签相同或排序前 N 道；清单保存匹配理由与缺口。
    不手算原始题池决定：生效字段已考虑教师意见、AI 置信度与第二层确认限制。若另要求“确认或高星”，只在 active=true 中再筛。
    parent 是分组键，不保证同一大题小问相邻；按 parent 或 id 首次出现顺序成组、组内保留原顺序。
    内部题库 ID 只用于引用、导出清单与核验，保留 JSON 的 id；PDF 只显示阅读编号，如 18(1)-3，
    不把题库题号、内部 ID 或 active/usable 等技术状态拼进标题、题干或 qsource。
    用 CLI（bank-tex 技能）组装教师版时，题目框放 stem_latex/part_latex，答案框放 answer_latex/solution_latex，不合并进题干。
    qb 内置模板的内部接口：先结束 question/simquestion，再用同层 answerblock{显示编号} 包住 qanswer/qsolution。
    用户自带主题/.cls：先读主题提供的能力文档和示例，工作台按公开命令与环境映射生成正文，必要时在项目侧加薄适配层；
    不要求主题改名或新增 answerblock。主题缺少的能力如实说明，不假定支持。
    stats 匿名班级统计（录入小题分后才有）；summary
    （items、shortage 缺题题号、candidates、confirmed、excluded、stages）。输出较长：先 brief=true 看评分卡，再按 item 看单题；
    截断时 data.candidates_truncated_to 为截断长度。还没有公开导出时报错（先 exam_pool_build）。
    """
    args = ['exam', 'show', '--exam=' + check_exam(exam)]
    item, limit = check_item(item), check_int(candidate_limit, 'candidate_limit', 0, 1000)
    return envelope_result(trim_show(run_qb(args, privacy=Privacy()), item, brief, limit))


def exam_upload(
    exam: ExamName,
    file: InboxFile = None,
    content_base64: Base64Content = None,
    filename: UploadName = None,
    answers_file: Annotated[str | None, Field(max_length=200, description='参考答案 Word：收件箱相对路径（只用于 .docx 试卷）')] = None,
    answers_base64: Annotated[str | None, Field(max_length=MAX_BASE64_CHARS, description='参考答案 Word 的 base64（与 answers_file 二选一）')] = None,
    answers_filename: Annotated[str | None, Field(max_length=200, description='answers_base64 的原文件名（.docx）')] = None,
    date: DateText = None,
    scope: ScopeList = None,
    force: Annotated[bool, Field(description='覆盖已有的私有 考卷.json（之前的核对会丢失）')] = False,
    dry_run: DryRun = True,
    confirm: Confirm = None,
) -> WriteResult:
    """上传试卷并摘题登记（qb exam from-docx / from-tex，写私有 考卷/<考次>/，默认预演）。

    试卷二选一：file 为私有收件箱下的相对路径，或 content_base64 + filename（解码后不超过 20 MB）。base64 上传件存到
    收件箱/<考次>/（预演也存；同名不同内容改存 名称-2 等，不覆盖），返回的 inbox 给出实际路径。.docx 走 exam from-docx
    （可带参考答案 Word、date、scope）；.tex（qitem）走 exam from-tex（分值、探究点、答案写在 qitem 里，不接受答案文件、
    date、scope）；.zip（question-bank-agent/v1，PDF、照片经 OCR 技能生成）走 exam from-zip（分值待填、探究点按规则猜，可带 scope）。
    命令都带 --archive-original：正式写入时把
    试卷与答案原件复制到 原件根/考试/<考次>/（同名不同内容时 qb 拒绝）。登记后逐题用 exam_edit 核对，再 exam_pool_build。
    预演返回 confirm；正式写入用相同参数（上传件可改传 file=inbox 里的路径）加 dry_run=false 与 confirm。
    """
    exam, date, scope = check_exam(exam), check_date(date), check_scope(scope)
    paper = upload_spec(file, content_base64, filename, PAPER_EXTS)
    answers = upload_spec(answers_file, answers_base64, answers_filename, ANSWER_EXTS, ('answers_file', 'answers_base64', 'answers_filename'), required=False)
    if spec_ext(paper) == '.tex' and (answers or date or scope):
        raise ToolError(TEX_UPLOAD_LIMIT)
    with write_guard('exam_upload'):
        paper_path, paper_rel = upload_path(exam, paper, PAPER_EXTS)
        answers_path, answers_rel = upload_path(exam, answers, ANSWER_EXTS)
        real = exam_upload_args(exam, paper_path, answers_path, date, scope, force)
        inbox = dict({'file': paper_rel}, **({'answers_file': answers_rel} if answers_rel else {}))
        return single_write('exam_upload', real, dry_run, confirm, files=[paper_path, answers_path], watch=lambda: exam_watch(exam),
                            privacy=Privacy(), timeout=EXAM_TIMEOUT, inbox=inbox)


def exam_edit(
    exam: ExamName,
    item: Annotated[str | None, Field(pattern=ITEM_PATTERN, max_length=40, description='题号，如 q05、q17-2；改题目字段时必填')] = None,
    lesson_id: Annotated[str | None, Field(max_length=40, description='探究点所在课时，与 topic 一起给，取自 topics 工具，如 dx-1.4-2')] = None,
    topic: Annotated[str | None, Field(max_length=60, description='探究点名称，与 lesson_id 一起给，取 topics 工具里的词表条目；词表确实没有合适项时用 unmatched=true 代替')] = None,
    full: Annotated[float | None, Field(gt=0, le=150, description='本题（小问）分值')] = None,
    final: Annotated[bool | None, Field(description='是否压轴题')] = None,
    difficulty: Annotated[Literal['基础', '中档', '较难', '压轴', 'none'] | None, Field(description='预估难度；none 清除预估；压轴会同时标为压轴题')] = None,
    answer_latex: Annotated[str | None, Field(max_length=4000, description='答案 LaTeX，只来自参考答案；没有就写“原书未给出”')] = None,
    solution_latex: Annotated[str | None, Field(max_length=20000, description='解答 LaTeX，只来自参考答案；没有就写“原书未给出”')] = None,
    full_total: Annotated[float | None, Field(gt=0, le=1000, description='试卷总分（分数段按得分占总分的比例划分）')] = None,
    date: DateText = None,
    scope: ScopeList = None,
    unmatched: Annotated[bool, Field(description='标为「未匹配探究点」：词表中确实没有合适的探究点时用（与 lesson_id/topic 互斥）；题池改用题干相似度兜底候选，需教师确认后入池')] = False,
    dry_run: DryRun = True,
    confirm: Confirm = None,
) -> WriteResult:
    """逐题核对私有考卷（qb exam edit --by agent，写私有 考卷/<考次>/考卷.json，默认预演）。

    题目字段要给 item：lesson_id 与 topic 一起给（取 topics 工具里的 (lesson_id, topic)；词表确实没有合适项时改用
    unmatched=true 标「未匹配探究点」，题池按题干相似度兜底出候选）、full 分值、final 是否压轴、difficulty 预估难度、
    answer_latex / solution_latex（只来自参考答案，没有就写“原书未给出”，不编造）。试卷字段：full_total、date、scope。
    本工具的修改一律记为 by=agent（待教师确认），不能代替教师确认。data：exam、changes、by、dry_run。
    改完要再 exam_pool_build，公开导出才会更新。
    """
    real = exam_edit_args(exam, item, lesson_id, topic, full, final, difficulty, answer_latex, solution_latex, full_total, date, scope,
                          unmatched=unmatched)
    exam = check_exam(exam)
    return single_write('exam_edit', real, dry_run, confirm, watch=lambda: exam_watch(exam), privacy=Privacy(), timeout=EXAM_TIMEOUT)


def exam_pool_build(exam: ExamName, dry_run: DryRun = True, confirm: Confirm = None) -> WriteResult:
    """建同类题池与评分卡并发布公开部分（qb exam pool，写公开 考试/<考次>/，默认预演）。

    第一层为同探究点的全部可用题（不含本卷题）；第二层为题干相似、探究点未标或不同的扩展候选，教师在网页上确认后才进池。
    同探究点可用题不足 5 道的题如实报缺，不用其他探究点凑数。公开导出（试卷.json、题池.json、题图）只含白名单字段、没有
    学生信息；网页上的确认、排除、星级（题池决定.json）重建时保留，由教师在网页上做。data：items[]（item、topic、layer1、
    layer2、reason）、shortage、media、written、dry_run。公开导出进 Git 并推送后，服务器网页“考试”栏目才能看到。
    """
    exam = check_exam(exam)
    return single_write('exam_pool_build', exam_pool_args(exam), dry_run, confirm, watch=lambda: exam_watch(exam),
                        privacy=Privacy(), timeout=EXAM_TIMEOUT)


def answers_upload(exam: ExamName, file: InboxFile = None, content_base64: Base64Content = None, filename: UploadName = None,
                   dry_run: DryRun = True, confirm: Confirm = None) -> WriteResult:
    """上传小题分表并录入学生档案（qb student scores → student ingest，写私有学情，默认预演）。

    表格二选一：file（收件箱相对路径）或 content_base64 + filename；只收 .csv / .xlsx（阅卷系统导出的小题分，长表或宽表）。
    答题卡照片由 agent 先逐题识读成表格并标“机器识读，待核对”，教师核对后再上传。预演只运行 student scores --dry-run
    （按学号对桌面官方花名册、题号须在考卷里、得分不超过满分、总分与小题分之和一致）；正式写入先 student scores（写
    得分表.csv、成绩与错因.csv 与匿名 班级统计.json），再 student ingest 更新学生档案。返回只有汇总：学生只以学号出现，
    逐人、逐行的明细一律省略（显示为 {"omitted_rows": 条数}）。
    """
    exam = check_exam(exam)
    spec = upload_spec(file, content_base64, filename, SCORE_EXTS)
    with write_guard('answers_upload'):
        path, rel = upload_path(exam, spec, SCORE_EXTS)
        real = answers_steps(exam, path)
        dry = [(real[0][0] + ['--dry-run'], real[0][1])]
        envs, code = write_flow('answers_upload', real, dry, dry_run, confirm, files=[path],
                                watch=lambda: exam_watch(exam, PRIVATE_SCORE_FILES), privacy=Privacy('summary', tables=[path]))
        env = envs[0] if dry_run else combine(envs, {'exam': exam, 'steps': step_rows(real, envs)})
        return write_result(env, code, {'file': rel}, dry_run)


def analysis_run(
    exam: ExamName,
    class_name: Annotated[str | None, Field(pattern=CLASS_PATTERN, max_length=20, description='只做一个班，如 高一13班')] = None,
    students: Annotated[list[Annotated[str, Field(pattern=SNO_PATTERN)]] | None, Field(max_length=200, description='只做这些学生（只收学号，不收姓名）')] = None,
    dry_run: DryRun = True,
    confirm: Confirm = None,
    mode: Annotated[Literal['full', 'render'], Field(description='full 完整分析；render 沿用现有选题和范围，重导 PDF、同步实际印题并核对，保留重做反馈，不重选、不重建报表')] = 'full',
) -> WriteResult:
    """个性化试卷分析，或复用选题仅重导（写私有学情，默认预演）。

    mode=full 默认依次 select → render --register → check → report。mode=render 用于展示调整，沿用已保存的选题及范围，
    预演只检查选题、不编译；正式运行 render --register → check，默认仅学生版，不重选、不重建报表。登记保留已有重做结果及备注，
    被裁掉但已有反馈的题留作重做记录。render 模式不能另指定 class_name/students。预检不替代数学核验和实际 PDF 样稿检查。

    完整流程预演运行 exam show 与 student ingest --dry-run，data 为就绪情况：paper（题数、缺题、各阶段进度、题池建立时间）、answers
    （失分记录录入预演）、will_run（正式运行的命令），并返回 confirm。正式运行依次：选题（同类题只从本卷题池选，按分数梯度
    取舍）、仅生成学生版 PDF 并登记已发题（最长 30 分钟）、qb check 核对（不通过即停止并报告）、班级学情总览；任一步
    失败即停止，错误里写明已完成的步骤。data：exam、passed（核对是否通过）、steps[]（step、log_id、data 汇总）。PDF 与
    选题日志只在本机私有目录；返回只有汇总，学生只以学号出现。
    """
    real, dry = analysis_steps(exam, class_name, students, mode), analysis_dry_steps(exam, mode)
    exam = check_exam(exam)
    envs, code = write_flow('analysis_run', real, dry, dry_run, confirm, watch=lambda: exam_watch(exam, PRIVATE_SCORE_FILES, profiles=True, selections=True),
                            privacy=Privacy('summary'))
    if dry_run:
        show, ingest = (e.get('data') if isinstance(e.get('data'), dict) else {} for e in envs)
        summary = show.get('summary') if isinstance(show.get('summary'), dict) else {}
        paper = dict({k: show.get(k) for k in ('date', 'scope', 'full_total', 'published_at', 'pool_built_at')}, **summary)
        data = {'exam': exam, 'mode': mode, 'paper': paper, 'answers' if mode == 'full' else 'render': ingest,
                'will_run': ['qb ' + ' '.join(a) for a, _ in real]}
    else:
        check_env = next(e for (args, _), e in zip(real, envs) if command_key(args) == ('check',))
        check = check_env.get('data') if isinstance(check_env.get('data'), dict) else {}
        data = {'exam': exam, 'mode': mode, 'passed': check.get('passed'), 'steps': step_rows(real, envs)}
    return write_result(combine(envs, data), code, None, dry_run)


def analysis_status(exam: ExamName) -> Result:
    """某次考试的分析进度与最近一次核对结果（只读：qb exam list + 私有 学情档案/<考次>/核对结果.json）。

    data：exam；listing 为 exam_list 里该考次的一行（stages、shortage、confirmed 等）；check 为最近一次 qb check 的汇总
    （passed、failures、refs、classes 各班分散度、pdfs、repeats；逐人明细省略为 {"omitted_rows": 条数}），没核对过时为 null。
    学生只以学号出现。
    """
    exam = check_exam(exam)
    privacy = Privacy()
    listing = run_qb(['exam', 'list'], privacy=privacy)
    rows = (listing.get('data') or {}).get('exams') if isinstance(listing.get('data'), dict) else None
    row = next((r for r in rows or [] if isinstance(r, dict) and r.get('exam') == exam), None)
    if row is None:
        raise ToolError('没有考次 %s（exam_list 可看全部考次）' % exam)
    path = os.path.join(private_path('profiles'), exam, '核对结果.json')
    check = None
    if os.path.isfile(path):
        try:
            with open(path, encoding='utf-8') as f:
                check = privacy.scrub(json.load(f), summary=True)
        except (OSError, ValueError) as e:
            raise ToolError('无法读取 学情档案/%s/核对结果.json（%s）' % (exam, type(e).__name__)) from None
    return envelope_result({'ok': True, 'data': {'exam': exam, 'listing': row, 'check': check}, 'warnings': listing.get('warnings') or [],
                            'errors': [], 'log_id': listing.get('log_id')})


# ---------------- 题池人工调整（AI 语义预审三件套，方案 §4.1；进程内调 qbank.exam_pool，不经 qb 子进程） ----------------
POOL_ADD_TYPES = ('单选题', '多选题', '填空题', '解答题')


class PoolDecision(BaseModel):
    """一条题池决定（§2.4）：item 与 action 必填；confirm/exclude/star/add 与 exclude-all/exclude-below 必须带 reason 与
    confidence；writer 由工具固定为 agent，by/teacher/writer 等额外字段一律忽略（pydantic extra=ignore），伪造不了教师。"""

    item: Annotated[str, Field(pattern=ITEM_PATTERN, max_length=40, description='试卷题号，如 q05、q17-2')]
    action: Annotated[Literal['confirm', 'exclude', 'star', 'reset', 'add', 'unadd', 'reset-all', 'exclude-all', 'exclude-below'],
                      Field(description='confirm 收录；exclude 排除；star 打星（要带 stars）；reset 清 AI 侧状态；add 挂载题库里的题；'
                                        'unadd/reset-all 仅教师可用，AI 调用该条会失败（清自己的意见用 reset）；'
                                        'exclude-all / exclude-below 批量排除（后者要带 below）')]
    id: Annotated[str | None, Field(pattern=ID_PATTERN, description='题库 ID；exclude-all / exclude-below 不用给')] = None
    stars: Annotated[int | None, Field(ge=0, le=5, description='星级 1–5（0 清除），仅 star 用')] = None
    reason: Annotated[str | None, Field(max_length=400, description='审核理由：一句话，用“”引用题面证据；缺省引擎拒绝该条')] = None
    confidence: Annotated[Literal['高', '中', '低'] | None, Field(description='置信度；低置信永远只作建议（不进活动题池，挂载会被拒）')] = None
    relabel: Annotated[bool, Field(description='confirm/add 跨探究点时顺带经完整护栏写 by=agent 标签；遇教师/原书/金标保护整条失败')] = False
    below: Annotated[float | None, Field(ge=0, le=100, description='exclude-below 的匹配分阈值（0–100）')] = None


def exam_feedback(
    exam: Annotated[str | None, Field(pattern=EXAM_PATTERN, description='考次名；不给跨考次读取公开反馈')] = None,
    state: Annotated[Literal['open', 'all', 'awaiting_reason', 'pending', 'done'], Field(description='open 为待填理由与待处理；默认只看未完成')] = 'open',
    limit: Annotated[int, Field(ge=1, le=200, strict=True, description='每页条数，默认 20，最多 200')] = 20,
    offset: Annotated[int, Field(ge=0, strict=True, description='跳过前多少条，用于分页')] = 0,
) -> Result:
    """只读公开反馈待办，不依赖学生资料、私有根或试卷分析开关。

    默认跨考次返回未完成的 20 条，data={items,counts,total,limit,offset,has_more}。每条含冻结的 teacher_reason、
    paper、candidate、agent_review 和 revision；先核对这些证据再讨论原因、提出优化。没有理由的记录先等教师填写。
    不能验证完成时不要标 done；不得凭反馈自动修改代码或技能。写回处理回执用 exam_feedback_update。
    """
    exam = check_exam(exam) if exam is not None else None
    if state not in ('open', 'all', 'awaiting_reason', 'pending', 'done'):
        raise ToolError('state 只能是 open/all/awaiting_reason/pending/done')
    limit = check_int(limit, 'limit', 1, 200)
    offset = check_int(offset, 'offset', 0, 2 ** 63 - 1)
    try:
        return envelope_result(local_envelope(F.list_feedback(exam=exam, state=state, limit=limit, offset=offset)))
    except CliError as exc:
        raise ToolError(exc.message) from None


def exam_feedback_update(
    exam: ExamName,
    feedback_id: Annotated[str, Field(pattern=r'^fb-[0-9a-f]{32}$', description='exam_feedback 返回的反馈编号')],
    expected_revision: Annotated[int, Field(ge=1, strict=True, description='读取时的反馈 revision；版本变化须重新读取')],
    action: Annotated[Literal['done', 'reopen'], Field(description='done 标记已核验处理；reopen 重新打开待办')] = 'done',
    summary: Annotated[str, Field(max_length=2000, description='处理摘要：做了什么、得到什么结论；done 必填')] = '',
    evidence: Annotated[str, Field(max_length=4000, description='核验依据与结果；无法核验不得标 done')] = '',
    dry_run: DryRun = True,
    confirm: Confirm = None,
) -> WriteResult:
    """写 AI 处理回执（固定 agent），默认预演；不改教师理由、题池状态、代码或技能。

    先用 exam_feedback 读教师理由与冻结题干，完成讨论和核验后带 summary、evidence 标 done；无法验证时保留待办。
    expected_revision 防止覆盖新理由，确认码另绑定公开考试文件。仅需写入开关，不依赖私有根或试卷分析开关。
    """
    exam = check_exam(exam)
    if not isinstance(feedback_id, str) or not re.fullmatch(r'fb-[0-9a-f]{32}', feedback_id):
        raise ToolError('feedback_id 格式无效')
    expected_revision = check_int(expected_revision, 'expected_revision', 1, 2 ** 63 - 1)
    if action not in ('done', 'reopen'):
        raise ToolError('action 只能是 done/reopen')
    summary = check_latex(summary, 'summary', 2000) or ''
    evidence = check_latex(evidence, 'evidence', 4000) or ''
    if action == 'done' and (not summary.strip() or not evidence.strip()):
        raise ToolError('done 需要非空 summary 与 evidence；无法验证时请保留待办')
    row = dict(id=feedback_id, expected_revision=expected_revision, action=action, summary=summary, evidence=evidence)

    def call(dry):
        try:
            return F.update_feedback(exam, [row], writer='agent', dry_run=dry), []
        except CliError as exc:
            raise ToolError(exc.message) from None

    return direct_write('exam_feedback_update', {'exam': exam, **row}, call, dry_run, confirm,
                        watch=lambda: exam_watch(exam, private=()))


def exam_pool_review(
    exam: ExamName,
    item: Annotated[str | None, Field(pattern=ITEM_PATTERN, max_length=40, description='只看这一题，如 q05；不给返回全卷（输出较长，建议逐题看）')] = None,
    candidate_limit: Annotated[int, Field(ge=0, le=1000, description='每题最多返回多少道候选，默认 100；截断时 data.candidates_truncated_to 为截断长度')] = 100,
) -> Result:
    """题池审核读取（只读）：AI 语义预审的输入，按题返回原卷题干与候选的全部证据字段。

    data：试卷信息（exam、date、scope、full_total、published_at、pool_built_at）；items[]（id、label、type、full、final、
    lesson_id/topic/topic_by、stem_latex/part_latex/answer_latex/solution_latex、difficulty 与 difficulty_source、measured
    匿名实测、pool 计数、pool_reason）；每题 candidates[]：id、layer、score（匹配分只用于排序）、sim、type、difficulty、
    subs 二级小标签数组、score_parts（text/type/difficulty/tag/source 各 0–1）、keywords（与原卷题干共享的关键词 ≤8）、生效值（status
    auto/confirmed/excluded、stars、by teacher/agent；教师优先，AI 不覆盖）、added（历史挂载事实）、added_by（来源，旧记录可空）、
    added_effective（有效挂载）、active（可供选题）、agent_review（status、stars、reason、
    confidence、at）、teacher（status、stars、at）；summary.pool_stale 为出卷后题池是否有改动（true 要重跑出卷）。
    逐题读完后用 exam_pool_decide 落审核意见。还没有公开导出时报错（先 exam_pool_build）。
    """
    exam, item = check_exam(exam), check_item(item)
    limit = check_int(candidate_limit, 'candidate_limit', 0, 1000)
    try:
        data = P.show_data(exam)
    except CliError as e:
        raise ToolError(e.message) from None
    return envelope_result(trim_show({'ok': True, 'data': data, 'warnings': [], 'errors': [], 'log_id': None}, item, False, limit))


def exam_pool_decide(
    exam: ExamName,
    decisions: Annotated[list[PoolDecision], Field(min_length=1, max_length=200, description='逐条决定（一次最多 200 条）；逐条校验、逐条返回，部分成功不株连')],
    dry_run: DryRun = True,
    confirm: Confirm = None,
) -> WriteResult:
    """批量落 AI 题池审核意见（进程内 apply_decisions，固定 writer='agent'；写公开 考试/<考次>/题池决定.json，默认预演）。

    只写 agent_review 与由服务端记录的 AI 挂载来源：教师字段不会被新增或改动，请求里的 by/teacher/writer 等字样一律忽略。
    unadd/reset-all 仅教师可用，AI 该条失败；reset 只清自己的审核意见。add 低置信一律拒绝。
    每条 confirm/exclude/star/add 必填 reason（一句话，用“”引用题面证据）与 confidence（高/中/低），缺省该条失败、
    不影响其他条。生效范围写死：低置信永远仅建议；第二层候选的 agent confirm 不生效；exclude、第一层 confirm、add
    挂载与 stars 在 review.agent_pool_decisions_accepted 开启时生效。data：results[]（item、id、action、result
    ok/failed、detail、status、stars、label_written）、applied、shortage_warnings（活动题池不足 min_pool 的题如实报缺，
    不用其他探究点凑数）、written、dry_run。预演不写盘并返回 confirm。
    """
    exam = check_exam(exam)
    entries = [{k: v for k, v in (d.model_dump(exclude_none=True) if hasattr(d, 'model_dump') else dict(d)).items()
                if k in PoolDecision.model_fields and v is not None} for d in decisions]

    def call(dry):
        try:
            result = P.apply_decisions(exam, entries, writer='agent', dry_run=dry)
        except CliError as e:
            raise ToolError(e.message) from None
        return result, result.get('shortage_warnings') or []

    return direct_write('exam_pool_decide', {'exam': exam, 'decisions': entries}, call, dry_run, confirm,
                        watch=lambda: exam_watch(exam, private=()))


def exam_pool_add(
    exam: ExamName,
    item: Annotated[str, Field(pattern=ITEM_PATTERN, max_length=40, description='给哪一道试卷题补同类题（新题挂进它的题池），如 q05')],
    stem_latex: Annotated[str, Field(min_length=1, max_length=20000, description='题干 LaTeX（必给）：只收文本；Word、图片、照片由 agent 先转录成 LaTeX 再贴')],
    qtype: Annotated[Literal['单选题', '多选题', '填空题', '解答题'], Field(description='题型')],
    difficulty: Annotated[Literal['基础', '中档', '较难'], Field(description='难度（录入者判断，题卡标明机器/录入来源）')],
    options_latex: Annotated[list[str] | None, Field(max_length=8, description='选择支 LaTeX 列表（单选/多选必给，2–8 支；其余题型不要给）')] = None,
    full: Annotated[float | None, Field(gt=0, le=150, description='本题分值；不给取试卷题分值')] = None,
    answer_latex: Annotated[str | None, Field(max_length=4000, description='答案 LaTeX：只能来自参考答案或本人解答；没有就不给')] = None,
    solution_latex: Annotated[str | None, Field(max_length=20000, description='解答 LaTeX：只能来自参考答案或本人解答；留空时教师版渲染“原书未给出。”')] = None,
    note: Annotated[str | None, Field(max_length=400, description='录入说明（可选），如题目出处、为什么补这道题')] = None,
    dry_run: DryRun = True,
    confirm: Confirm = None,
) -> WriteResult:
    """把手上的一道题录入题库并挂进本卷题池（教师录入、agent 转录，固定 writer='agent'，默认预演）。

    只收文本（LaTeX）；Word、图片、照片由 agent 先转录成 LaTeX 再贴进来。答案与解答只能来自参考答案或本人解答，
    留空渲染“原书未给出。”，不得编造。新题落 题库/教师录入/<考次>/（source.provider=“教师录入”，level=strong），
    全量预检（校验、临时编译、去重比较、标签护栏预演、决定演练）通过才发布；与旧题近似时按去重规则自动改挂或写
    duplicate_review 保留并给差异清单。成功后标签记 by=agent（完整 commit 护栏），题池决定写 added 与 agent_review
    confirmed，活动池排序等同确认。data 为入库结果（新题 ID、改挂说明、去重分支等）。预演（dry_run=true）只做
    全量预检、不落盘并返回 confirm；正式写入传 dry_run=false 与 confirm。
    """
    exam, item = check_exam(exam), check_item(item)
    if not item:
        raise ToolError('item 不能为空：给哪一道试卷题补同类题，如 q05')
    stem = check_latex(stem_latex, 'stem_latex', 20000)
    if not stem:
        raise ToolError('stem_latex 不能为空')
    if qtype not in POOL_ADD_TYPES:
        raise ToolError('qtype 只能是 %s：%r' % ('、'.join(POOL_ADD_TYPES), qtype))
    if difficulty not in DIFFICULTIES:
        raise ToolError('difficulty 只能是 %s：%r' % ('、'.join(DIFFICULTIES), difficulty))
    options = [o for o in (check_latex(o, 'options_latex', 4000) for o in check_list(options_latex, 'options_latex', 8)) if o]
    if qtype in ('单选题', '多选题') and not options:
        raise ToolError('%s 需要 options_latex（选择支 LaTeX 列表）' % qtype)
    if qtype not in ('单选题', '多选题') and options:
        raise ToolError('%s 不要给 options_latex' % qtype)
    if full is not None:
        check_number(full, 'full', 150)
    answer, solution = check_latex(answer_latex, 'answer_latex', 4000), check_latex(solution_latex, 'solution_latex', 20000)
    note = check_text(note, 'note', 400)
    from qbank import exam_pool_add as addmod          # WS2 模块（qbank/exam_pool_add.py），函数体内延迟导入；测试替身改在模块对象上 patch 属性
    params = {'exam': exam, 'item': item, 'stem_latex': stem, 'options_latex': options or None, 'qtype': qtype,
              'difficulty': difficulty, 'full': full, 'answer_latex': answer, 'solution_latex': solution, 'note': note}

    def call(dry):
        try:
            result = addmod.pool_add(exam, item, stem, options_latex=params['options_latex'], qtype=qtype,
                                     difficulty=difficulty, full=full, answer_latex=answer, solution_latex=solution,
                                     note=note, writer='agent', dry_run=dry)
        except CliError as e:
            raise ToolError(e.message) from None
        warnings = result.get('warnings') if isinstance(result, dict) else None
        return result, warnings if isinstance(warnings, list) else []

    return direct_write('exam_pool_add', params, call, dry_run, confirm, watch=lambda: exam_watch(exam, private=()))


READ_ONLY_TOOLS = (
    (bank_stats, '题库总览', READ_ONLY), (bank_lessons, '课时列表', READ_ONLY), (bank_search, '检索题目', READ_ONLY),
    (bank_show, '查看题目', READ_ONLY), (bank_validate, '核对题目 ID', READ_ONLY),
    (source_show, '题目来源', READ_ONLY), (source_stats, '来源统计', READ_ONLY), (classify_report, '分类覆盖报告', READ_ONLY),
    (doctor, '环境检查', READ_ONLY), (topics, '探究点词表', READ_ONLY),
    (find, '查找资料、题组与考次', READ_ONLY), (catalog_overview, '资料目录概览', READ_ONLY),
    (theme_list, '课件主题列表', READ_ONLY), (theme_show, '课件主题详情', READ_ONLY),
    (theme_components, 'Beamer 课件组件与示例', READ_ONLY), (theme_source, '取回旧 HTML 课件源文件', READ_ONLY),
    (exam_feedback, '公开反馈待办', READ_ONLY),
)

# 保留旧 HTML 能力；默认 PPTX 与 LaTeX/PDF 双格式在本机构建后按授权上传。
COURSEWARE_TOOLS = ((theme_build, '构建 HTML 课件（显式选择）', COURSEWARE),)
CONTENT_TOOLS = ((material_upload, '上传资料', COURSEWARE),)   # 只新增或替换 上传/ 里的一份资料，默认注册

WRITE_TOOLS = (
    (ingest_tex, 'LaTeX 入库', WRITE), (ingest_zip, 'ZIP 入库', WRITE),
    (ingest_draft, 'Word 转段落台账', WRITE), (ingest_commit, '台账决定入库', WRITE),
    (ingest_batch, '学科网批量入库', OVERWRITE), (ingest_zxxk, '学科网 Word 入库', OVERWRITE), (ingest_remove, '退回学科网文档', OVERWRITE),
    (bank_reindex, '重建题库索引', WRITE), (audit_formulas, '公式对照页', READ_ONLY),
    (classify_propose, '取待判题', READ_ONLY), (classify_topic_add, '新建自定义标签', OVERWRITE),
    (classify_commit, '提交分类决定', OVERWRITE),
    (exam_feedback_update, '反馈处理回执', OVERWRITE),
)

EXAM_TOOLS = (
    (exam_list, '考次列表', READ_ONLY), (exam_show, '考试详情与题池', READ_ONLY), (exam_upload, '上传试卷', OVERWRITE),
    (exam_edit, '核对考卷', OVERWRITE), (exam_pool_build, '建题池并发布', OVERWRITE), (answers_upload, '上传小题分', OVERWRITE),
    (analysis_run, '个性化分析', OVERWRITE), (analysis_status, '分析进度', READ_ONLY),
    (exam_pool_review, '题池审核读取', READ_ONLY), (exam_pool_decide, '题池批量决定', OVERWRITE), (exam_pool_add, '题池录入新题', OVERWRITE),
)
# 门内考试工具（2026-10-02 按用户收窄）：只有碰**学生数据**的才过试卷分析开关——answers_upload 小题分（学生逐题得分）、
# analysis_run/status（学生档案与个性化 PDF）。其余试卷材料（公开根 考试/ 与题库）不设门；student_* 由 mcp_student 注册侧恒设门。
EXAM_GATED = frozenset({'answers_upload', 'analysis_run', 'analysis_status'})
TOOLS = READ_ONLY_TOOLS + COURSEWARE_TOOLS + WRITE_TOOLS + EXAM_TOOLS

# ponytail: 默认只注册跨机器读取与资料上传；操作流程由 skill 按需调用 CLI。
CORE_TOOL_NAMES = frozenset({
    'find', 'bank_search', 'bank_show', 'bank_validate', 'topics', 'material_upload', 'exam_show',
    'student_roster', 'student_profile', 'student_sheet',
})
CORE_READ_INSTRUCTIONS = """qb 题库与教学资料（默认最多 10 个工具）。
- 资料、题组、考次先 find；单题用 bank_search；bank_show 含完整 question_latex、答案与 provenance 来源证据。
- 只引用真实 ID，选题仅 usable=true，交付前 bank_validate。探究点以 (lesson_id, topic) 定位，取值见 topics。
  机器标签注明来源，不能覆盖教师、原书或金标；答案解析只用已有内容，缺失写“原书未给出”。
- 课件与主题走 courseware-html / beamer-slides，本机 CLI 构建；纸面导出走 bank-tex。
- 入库、分类、统计、试卷分析和反馈处理走 qb-cli / exam-analysis 技能，按需使用本机 CLI 或工具/qb-mcp-call.py，
  该脚本只临时连接完整接口，不把全部工具定义加载进对话；沿用服务器预演、确认码和学生资料开关，不以 SSH 绕过门控。
- material_upload 上传已验收成品，须有上传授权；同名替换须明确授权。服务器不编译任意用户 TeX。
- 返回 {ok,data,warnings,errors,log_id}，错误不得盲目重试写入。无 shell 客户端可用工作台，旧接口显式 QB_MCP_PROFILE=full。"""
CORE_EXAM_INSTRUCTIONS = """
- exam_show 同时提供评分卡、题池和审核证据，先 brief=true 再按 item 读取；候选截断时按 candidate_limit 调大（最多 1000）。
  只选 active=true 再 bank_validate 核对 usable，核实对应小问与解题方法；不足如实报缺，不跨探究点凑数。
- 学生姓名先 student_roster 查 pid，再 student_profile（已含进步历史、逐题记录）、student_sheet 看档案和遮挡答题卡。
  三个学生入口仍受“试卷分析”开关；真实姓名和成绩不写公开目录。全班统计与分析执行见 exam-analysis / qb-cli。"""
CORE_DESCRIPTIONS = {
    'bank_show': '查看题目完整题面、答案、解析、标签与来源证据（最多 50 个，建议每次不超过 10 个）。'
                 'data.items[] 含 question_latex（含小问、选项、题图，不含答案）、answer、solution、usable、warnings、topic/topic_by、subs；'
                 'provenance 含 provider/file/locator/level/adapter/sha256/evidence/duplicate_of，替代 source_show。'
                 'subparts[].latex 是字符串。无解答写“原书未给出”；仅用可用题，交付前 bank_validate。排版与导出走 bank-tex。',
    'exam_show': '考试详情、评分卡、题池与匿名统计；同时作为 AI 审核输入，替代 exam_pool_review。'
                 '先 brief=true 看全卷，再按 item 看单题；candidate_limit 默认 10、最大 1000，截断标 candidates_truncated_to。'
                 'candidates[] 含 score_parts、keywords、teacher、agent_review、status/by/stars、added_by、active、added_effective、built；'
                 'summary.pool_stale 提示出卷过期。只选 active=true，另用 bank_validate 核对 usable，核实对应小问和解题方法。'
                 '教师优先，AI 第二层确认不生效。审核与建池操作走 exam-analysis / qb-cli。',
}


def tool_profile():
    value = os.environ.get(PROFILE_ENV, 'core').strip().lower()
    if value not in {'core', 'full'}:
        raise ValueError(f'{PROFILE_ENV} 只接受 core 或 full')
    return value


def write_enabled():
    """只有显式 truthy 环境变量才开放会写题库的工具。"""
    return os.environ.get(WRITE_ENV, '').strip().lower() in {'1', 'true', 'yes', 'on'}


def exam_enabled():
    """考试工具：写入开关已开，且本机私有根存在（服务器没有私有资料，考试工具不出现）。"""
    return write_enabled() and private_root_ready()


def enabled_tools(profile=None):
    profile = tool_profile() if profile is None else profile
    if not write_enabled():
        tools = READ_ONLY_TOOLS + COURSEWARE_TOOLS + CONTENT_TOOLS
    else:
        from qbank.mcp_student import gated     # 两档共用学生资料开关
        exam = tuple((gated(fn) if fn.__name__ in EXAM_GATED else fn, title, annotations)
                     for fn, title, annotations in EXAM_TOOLS) if private_root_ready() else ()
        tools = READ_ONLY_TOOLS + COURSEWARE_TOOLS + CONTENT_TOOLS + WRITE_TOOLS + exam
    return tuple(t for t in tools if profile == 'full' or t[0].__name__ in CORE_TOOL_NAMES)


def build_server(log_level='INFO'):
    write, exam = write_enabled(), exam_enabled()
    profile = tool_profile()
    instructions = (CORE_READ_INSTRUCTIONS + (CORE_EXAM_INSTRUCTIONS if exam else '')
                    if profile == 'core' else READ_ONLY_INSTRUCTIONS + (WRITE_INSTRUCTIONS if write else '') + (EXAM_INSTRUCTIONS if exam else ''))
    server = MCPServer('qb', title='qb 题库', description='高中数学 qb 题库查询、入库与试卷分析',
                       instructions=instructions,
                       version=SERVER_VERSION, log_level=log_level)
    for fn, title, annotations in enabled_tools(profile):
        description = CORE_DESCRIPTIONS.get(fn.__name__) if profile == 'core' else None
        server.add_tool(fn, title=title, description=description or inspect.cleandoc(fn.__doc__), annotations=annotations)
    from qbank import mcp_student          # 学生成长档案（只读）：只在 QB_ARCHIVE_ROOT 下有 索引.json 时注册 5 个工具，见该模块
    mcp_student.register(server, CORE_TOOL_NAMES if profile == 'core' else None)
    return server


# ---------------- HTTP：Bearer 令牌与 Host/Origin 校验 ----------------
def token_problem(token):
    if not token:
        return f'未设置环境变量 {TOKEN_ENV}'
    if not TOKEN_RE.fullmatch(token):
        return f'{TOKEN_ENV} 须为至少 16 个可见 ASCII 字符（不含空格），可用 python3 -c "import secrets; print(secrets.token_urlsafe(32))" 生成'
    return None


class BearerTokenAuth:
    """ASGI 中间件：每个 HTTP 请求必须带且只带一个 Authorization: Bearer <令牌>，否则 401；lifespan 原样放行。"""

    def __init__(self, app, token):
        problem = token_problem(token)
        if problem:
            raise ValueError(problem)
        self.app = app
        self._token = token.encode('ascii')

    def problem(self, headers):
        """None 表示通过；'missing' 没带令牌；'invalid' 令牌不对或格式不对。"""
        values = [v for k, v in headers if k.lower() == b'authorization']
        if not values:
            return 'missing'
        scheme, _, credential = values[0].strip().partition(b' ')
        ok = len(values) == 1 and scheme.lower() == b'bearer'
        # 无论格式对错都做一次常数时间比较，不因提前返回泄露信息。
        return None if hmac.compare_digest(credential.strip(), self._token) and ok else 'invalid'

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'lifespan':
            return await self.app(scope, receive, send)
        if scope['type'] != 'http':                       # MCP 不用 WebSocket
            if scope['type'] == 'websocket':
                await receive()
                await send({'type': 'websocket.close', 'code': 1008})
            return
        reason = self.problem(scope.get('headers') or [])
        if reason is None:
            return await self.app(scope, receive, send)
        challenge = 'Bearer realm="qb"' + ('' if reason == 'missing' else ', error="invalid_token"')
        body = compact({'error': 'unauthorized', 'error_description': '需要 Authorization: Bearer <QB_MCP_TOKEN>'}).encode('utf-8')
        await send({'type': 'http.response.start', 'status': 401,
                    'headers': [(b'content-type', b'application/json; charset=utf-8'), (b'www-authenticate', challenge.encode('ascii')),
                                (b'content-length', str(len(body)).encode('ascii'))]})
        await send({'type': 'http.response.body', 'body': body})


def transport_security(host, allowed_hosts=()):
    """SDK 的 DNS 重绑定防护：只接受列出的 Host；带 Origin 的请求只接受本机来源（否则 403）。"""
    extra = []
    for h in allowed_hosts or ():
        h = h.strip()
        if not h or re.search(r'[\s/]', h) or '://' in h:
            raise ValueError(f'--allowed-host 须为 主机 或 主机:端口（端口可写 *），不带协议和路径：{h!r}')
        extra.append(h)
    hosts, origins = [], []
    if host in LOOPBACK_HOSTS:
        hosts = ['127.0.0.1:*', 'localhost:*', '[::1]:*']
        origins = ['http://127.0.0.1:*', 'http://localhost:*', 'http://[::1]:*']
    elif not extra:
        raise ValueError(f'监听非本机地址 {host} 时必须用 --allowed-host 列出客户端访问用的 Host，如 --allowed-host 192.0.2.20:8081')
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts + extra, allowed_origins=origins)


def build_http_app(token, host='127.0.0.1', allowed_hosts=(), log_level='INFO'):
    # 课程/ 与 上传/ 的 HTML 由工作台放进浏览器沙盒打开（拿不到登录与接口），公网构建的课件也能带互动脚本。
    security = transport_security(host, allowed_hosts)
    app = build_server(log_level).streamable_http_app(json_response=True, stateless_http=True, transport_security=security, host=host)
    return BearerTokenAuth(app, token)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python3 -m qbank.mcp_server', description='qb 题库 MCP 服务（查询与入库，官方 MCP Python SDK）。日志只写 stderr。')
    ap.add_argument('--transport', choices=('stdio', 'http'), default='stdio', help='stdio（默认）或 http（Streamable HTTP，端点 /mcp，需要 QB_MCP_TOKEN）')
    ap.add_argument('--host', default='127.0.0.1', help='HTTP 监听地址，默认 127.0.0.1')
    ap.add_argument('--port', type=int, default=DEFAULT_PORT, help='HTTP 端口，默认 %d' % DEFAULT_PORT)
    ap.add_argument('--allowed-host', action='append', default=[], metavar='主机[:端口]',
                    help='HTTP 允许的 Host 请求头，可重复，端口可写 *；监听非本机地址时必填')
    ap.add_argument('--log-level', default='INFO', choices=('DEBUG', 'INFO', 'WARNING', 'ERROR'))
    args = ap.parse_args(argv)
    if not 1 <= args.port <= 65535:
        ap.error('--port 须为 1–65535')
    if args.transport == 'stdio':
        build_server(args.log_level).run('stdio')
        return 0
    token = os.environ.get(TOKEN_ENV, '')
    problem = token_problem(token)
    if problem:
        print(f'拒绝启动 HTTP 模式：{problem}', file=sys.stderr)
        return 3
    try:
        app = build_http_app(token, args.host, args.allowed_host, args.log_level)
    except ValueError as e:
        print(f'拒绝启动 HTTP 模式：{e}', file=sys.stderr)
        return 2
    import uvicorn
    shown = '[%s]' % args.host if ':' in args.host else args.host
    print('qb MCP（Streamable HTTP）：http://%s:%d/mcp ，每个请求需 Authorization: Bearer <%s>' % (shown, args.port, TOKEN_ENV), file=sys.stderr)
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level.lower(), server_header=False)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
