"""latex_theme.py — 选题篮与 qb bank tex --template 用的 LaTeX 主题，以及“隐藏题目来源”。

    python3 qb bank tex <id>... --template dailytest3 --mode student [--title 标题] [--subtitle 副标题] [--source | --strip-origin] --out 文件.tex
    python3 qb bank wrap body.tex --mode teacher --out main.tex
    python3 qb bank themes                          列出 LaTeX 主题

主题放在 配置.json paths.latex_themes（默认 主题库/LaTeX）下，每套一个文件夹：theme.json（名称、默认标题、是否按题型分大题、
各题型作答留白、样张题号）与 template.tex（__TITLE__ 等占位符）。模板要定义正文用到的命令：\\qsection{大题名}{说明}、
question 环境（参数是题号）、\\qsource{出处}、\\qspace{留白}、\\qanswer{答案}、\\qsolution{解答}；教师答案另放同层 answerblock 环境，
旧主题没有定义时退化为普通段落。本模块只读题库，不写任何题库文件；
【规范解答】仍只取题库 solution，没有写“原书未给出。”。

strip_origins 去掉题干与小问里的原题出处标注（如“（25-26高一上·北京延庆·期中）”“[2026·华南师大附中高一月考]”“【2025山东济南质检】”
“[教材P146练习第1题]”），题型与分值标注（“（多选题）”“(13分)”）和题目本身的括号都保留；公式的 $ 始终成对。
"""
import json, os, re
from pathlib import Path

from qbank import bank as Q
from qbank.envelope import CliError

THEME_ID = re.compile(r'^[a-z][a-z0-9-]{1,30}$')
ASSET_REF = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.(?:cls|sty)')
PLACEHOLDERS = ('__TITLE__', '__SUBTITLE__', '__EDITION__', '__GRAPHICS_PATH__', '__BODY__')
TYPE_ORDER = ('单选题', '多选题', '填空题', '解答题')
SECTIONS = {
    '单选题': ('单项选择题', '本大题共 %d 小题。在每小题给出的四个选项中，只有一项是符合题目要求的。'),
    '多选题': ('多项选择题', '本大题共 %d 小题。在每小题给出的选项中，有多项符合题目要求。'),
    '填空题': ('填空题', '本大题共 %d 小题。'),
    '解答题': ('解答题', '本大题共 %d 小题。解答应写出文字说明、证明过程或演算步骤。'),
}
CN_NUMBERS = '一二三四五六七八九十'
MAX_TITLE, MAX_SUBTITLE = 40, 60

# ---------------- 隐藏来源：题干与小问里的原题出处 ----------------
OPENERS = {'（': 'round', '(': 'round', '[': 'square', '【': 'lenticular'}
CLOSERS = {'）': 'round', ')': 'round', ']': 'square', '】': 'lenticular'}
ORIGIN_WORDS = re.compile(r'高考|模拟|[一二三四]模|联考|月考|期中|期末|质检|检测|调研|开学|入学|摸底|阶段|单元|卷|原创|真题|教材|课本|'
                          r'改编|学业水平|竞赛|中学|一中|二中|三中|附中|外国语|实验|学校|联盟|学年|高[一二三]')
ORIGIN_YEAR = re.compile(r'(?:19|20)\d{2}|(?<!\d)\d{2}\s*[-~～—]\s*\d{2}(?!\d)')
KEEP_MARKS = re.compile(r'^(?:单选题?|多选题?|单项选择题|多项选择题|不定项选择题|填空题|解答题|判断题|综合题|\d+\s*分|本小题满分\s*\d+\s*分)$')
MATHY = re.compile(r'[=<>+^_]|\\(?:frac|sqrt|le|ge|in|cup|cap|infty|times|div)\b')


def _plain(raw):
    """括号里的 LaTeX → 判断用的纯文字：去掉 $，\\cdot 之类换成 ·，其余命令去掉。"""
    text = raw.replace('$', '')
    text = re.sub(r'\\(?:cdot|bullet|centerdot|cdotp)\b\s*', '·', text)
    text = re.sub(r'\\[A-Za-z]+\*?|\\.', ' ', text)
    return re.sub(r'\s+', ' ', text.replace('{', '').replace('}', '')).strip()


def looks_like_origin(raw):
    """括号里的内容像不像原题出处（年份、考试、学校、教材）；题型、分值标注和数学内容都不算。"""
    text = _plain(raw)
    if not text or len(text) > 60 or KEEP_MARKS.match(text) or MATHY.search(raw.replace('\\cdot', '')):
        return False
    if re.match(r'^(?:教材|课本|人教|北师)', text):
        return True
    words, year, dot = ORIGIN_WORDS.search(text), ORIGIN_YEAR.search(text), '·' in text
    return bool((words and (year or dot)) or (year and dot))


def _dollars(text):
    """未转义的 $ 的位置。"""
    spots, index = [], 0
    while index < len(text):
        if text[index] == '\\':
            index += 2
            continue
        if text[index] == '$':
            spots.append(index)
        index += 1
    return spots


def _match(text, start):
    """从 text[start] 的开括号找配对的闭括号（同一类括号计层数，跳过转义）；找不到或太长返回 None。"""
    family, depth, index = OPENERS[text[start]], 0, start
    while index < len(text) and index - start <= 90:
        char = text[index]
        if char == '\\':
            index += 2
            continue
        if OPENERS.get(char) == family:
            depth += 1
        elif CLOSERS.get(char) == family:
            depth -= 1
            if depth == 0:
                return index
        elif text.startswith('\\par', index) or char == '\n':
            return None
        index += 1
    return None


def strip_origins(latex):
    """去掉一段 LaTeX 里的原题出处，返回 (新文字, 去掉的出处列表)。
    括号整个在正文里、里面的 $ 成对：整段删掉；括号开在公式里、到正文里才闭合（如 $[2026\\cdot$成都外国语学校高一期中]）：
    删掉并在原处补一个 $ 把公式合上，若公式只剩开头的 $，就连它一起删。"""
    if not latex or not any(char in latex for char in OPENERS):
        return latex, []
    removed, out, index, math = [], [], 0, False
    while index < len(latex):
        char = latex[index]
        if char == '\\':
            out.append(latex[index:index + 2])
            index += 2
            continue
        if char == '$':
            math = not math
            out.append(char)
            index += 1
            continue
        if char in OPENERS:
            end = _match(latex, index)
            if end is not None:
                inner = latex[index + 1:end]
                inside = len(_dollars(inner))
                straddles = math and inside % 2 == 1
                if ((not math and inside % 2 == 0) or straddles) and looks_like_origin(inner):
                    removed.append(_plain(inner))
                    if straddles:
                        if out and out[-1] == '$':
                            out.pop()                     # 公式里只有这段出处：连开头的 $ 一起删
                        else:
                            out.append('$')               # 公式前面还有内容：在这里合上公式
                        math = False
                    index = end + 1
                    while index < len(latex) and latex[index] in ' \u3000':
                        index += 1
                    continue
        out.append(char)
        index += 1
    text = ''.join(out)
    if len(_dollars(text)) % 2 != len(_dollars(latex)) % 2:
        return latex, []                                    # 保险：万一 $ 不再成对，就不动这一段
    return text.lstrip(), removed


def without_origin(item):
    """题目的副本：题干、各小问（及其选项）去掉原题出处；题库里的题目本身不改。"""
    copy = dict(item)
    copy['stem'] = dict(item['stem'], latex=strip_origins(item['stem'].get('latex') or '')[0])
    copy['subparts'] = [dict(part, latex=strip_origins(part.get('latex') or '')[0]) for part in item.get('subparts') or []]
    return copy


# ---------------- 主题 ----------------
def themes_dir():
    rel = Q.config().get('paths', {}).get('latex_themes') or '主题库/LaTeX'
    return os.path.normpath(os.path.join(Q.ROOT, rel))


def list_themes():
    base = themes_dir()
    rows = []
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            if THEME_ID.match(name) and os.path.isfile(os.path.join(base, name, 'theme.json')):
                meta = load(name)[0]
                rows.append({key: meta.get(key) for key in ('id', 'name', 'order', 'summary', 'suits', 'default_title', 'group_by_type')})
    return sorted(rows, key=lambda row: (99 if row.get('order') is None else row['order'], row['id']))


def load(theme_id):
    """(theme.json, template.tex 文字)；主题不存在或模板缺占位符返回码 2。"""
    if not isinstance(theme_id, str) or not THEME_ID.match(theme_id):
        raise CliError(2, 'LaTeX 主题 id 无效：%s' % theme_id)
    folder = os.path.join(themes_dir(), theme_id)
    meta_path, template_path = os.path.join(folder, 'theme.json'), os.path.join(folder, 'template.tex')
    if not os.path.isfile(meta_path) or not os.path.isfile(template_path):
        names = '、'.join(row for row in sorted(os.listdir(themes_dir())) if THEME_ID.match(row)) if os.path.isdir(themes_dir()) else '（没有）'
        raise CliError(2, '没有 LaTeX 主题 %s；可用：%s' % (theme_id, names))
    with open(meta_path, encoding='utf-8') as handle:
        meta = json.load(handle)
    with open(template_path, encoding='utf-8') as handle:
        template = handle.read()
    missing = [mark for mark in PLACEHOLDERS if mark not in template]
    if meta.get('id') != theme_id or missing:
        raise CliError(3, 'LaTeX 主题 %s 不完整：%s' % (theme_id, '缺少占位符 ' + '、'.join(missing) if missing else 'theme.json 的 id 与文件夹不一致'))
    assets(theme_id, theme=(meta, template))
    return meta, template


def _asset_ref(ref):
    if not isinstance(ref, str) or not ASSET_REF.fullmatch(ref):
        raise CliError(2, '主题依赖必须是主题目录内的 cls/sty 文件名：%s' % ref)
    return ref


def assets(theme_id='dailytest3', *, theme=None):
    """主题依赖清单；真实文件只能位于当前主题与仓库内，题图另走 media。"""
    if not isinstance(theme_id, str) or not THEME_ID.match(theme_id):
        raise CliError(2, 'LaTeX 主题 id 无效：%s' % theme_id)
    meta, _ = theme if theme is not None else load(theme_id)
    refs = meta.get('assets', [])
    if not isinstance(refs, list) or len(refs) > 8 or any(not isinstance(ref, str) for ref in refs) or len(refs) != len(set(refs)):
        raise CliError(2, 'LaTeX 主题 assets 必须是至多 8 个不重复文件名的列表')
    root, base = Path(Q.ROOT).resolve(), Path(themes_dir()).resolve()
    folder = (base / theme_id).resolve()
    rows = []
    for ref in refs:
        target = (folder / _asset_ref(ref)).resolve()
        if not folder.is_relative_to(root) or not folder.is_relative_to(base) or not target.is_relative_to(folder) or not target.is_file():
            raise CliError(2, '主题依赖缺失或越界：%s' % ref)
        rows.append({'ref': ref, 'path': target.relative_to(root).as_posix()})
    return rows


def copy_assets(entries, out_dir):
    """全量预检后复制依赖；已有同内容文件复用，不覆盖不同内容或链接。"""
    root, output = Path(Q.ROOT).resolve(), Path(out_dir).resolve()
    theme_root = Path(themes_dir()).resolve()
    pending = []
    for entry in entries:
        source = (root / entry['path']).resolve()
        if not source.is_relative_to(root) or not source.is_relative_to(theme_root) or not source.is_file():
            raise CliError(2, '主题依赖缺失或越界：%s' % entry['ref'])
        target = output / _asset_ref(entry['ref'])
        content = source.read_bytes()
        if target.is_symlink() or target.resolve() != target or (target.exists() and (not target.is_file() or target.read_bytes() != content)):
            raise CliError(2, '输出目录已有不同内容或链接的同名主题依赖：%s' % entry['ref'])
        pending.append((target, content))
    try:
        for target, content in pending:
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('xb') as stream:
                    stream.write(content)
    except OSError as exc:
        raise CliError(3, '无法复制主题依赖：%s' % exc) from exc


def tex_text(text):
    """用户写的标题、副标题 → LaTeX 正文（特殊字符转义，去掉控制字符与换行）。"""
    table = {'\\': r'\textbackslash{}', '{': r'\{', '}': r'\}', '$': r'\$', '&': r'\&', '#': r'\#', '^': r'\^{}', '_': r'\_', '%': r'\%', '~': r'\~{}'}
    clean = re.sub(r'[\x00-\x1f\x7f]+', ' ', text or '').strip()
    return ''.join(table.get(char, char) for char in clean)


# ---------------- 渲染 ----------------
def _options(options):
    """主题与普通导出共用原生选项列表。"""
    return Q._options_tex(options)


def question_tex(item, mode, number, sub=None, space_cm=None, note=None, *, environment='question'):
    """题面与教师答案同层分开；number 是导出显示编号，不是题库 ID。"""
    if environment not in ('question', 'simquestion'):
        raise CliError(2, '题目环境只能是 question 或 simquestion')
    label = tex_text(str(number))
    parts = [r'\begin{%s}{%s}' % (environment, label), Q.item_body_tex(item, sub=sub, options=_options).lstrip()]
    if note:
        parts.append(r'\qsource{%s}' % note)
    if mode == 'student' and space_cm:
        parts.append(r'\qspace{%.2fcm}' % space_cm)
    parts.append(r'\end{%s}' % environment)
    if mode == 'teacher':
        parts.append(r'\begin{answerblock}{%s}' % label)
        answer = Q.answer_latex(item, sub)
        if answer:
            parts.append(r'\qanswer{%s}' % answer)
        solution = (item.get('solution') or {}).get('latex')
        parts.append(r'\qsolution{%s}' % (solution or '原书未给出。'))
        parts.append(r'\end{answerblock}')
    return '\n'.join(parts)


def section_of(item, sub=None):
    kind = Q.item_type(item, sub)
    return kind if kind in TYPE_ORDER else '解答题'


def fill(template, values):
    """一次替换全部 __名字__ 占位符（替换进去的内容不再被扫描）。"""
    return re.sub(r'__([A-Z][A-Z_]*?)__', lambda match: values.get(match.group(1), match.group(0)), template)


def _validate_metadata(mode, title, subtitle):
    if mode not in ('student', 'teacher', 'bare'):
        raise CliError(2, 'mode 只能是 student、teacher 或 bare')
    if title is not None and len(title) > MAX_TITLE or subtitle is not None and len(subtitle) > MAX_SUBTITLE:
        raise CliError(2, '标题不超过 %d 字，副标题不超过 %d 字' % (MAX_TITLE, MAX_SUBTITLE))


def render_document(body, mode='student', theme_id='dailytest3', title=None, subtitle=None, count=None, graphics_path='{./}', *, theme=None):
    """为已编排正文套主题，不重排或验证引用／题图；theme 可传已验证的 (meta, template)。"""
    _validate_metadata(mode, title, subtitle)
    # 只接受正文片段；注释里的示例命令不算文档边界。
    uncommented = re.sub(r'\\.|%[^\n]*', lambda match: '' if match[0].startswith('%') else match[0], body)
    if re.search(r'\\documentclass\b|\\(?:begin|end)\s*\{\s*document\s*\}', uncommented):
        raise CliError(2, r'bank wrap 只接受正文片段；请移除导言区、\begin{document} 与 \end{document}')
    meta, template = theme if theme is not None else load(theme_id)
    # 老主题用普通段落接住新答案块；自定义环境和主题主动隐藏答案的命令原样保留。
    body = '\n'.join((r'\ifdefined\answerblock\else',
                      r'\newenvironment{answerblock}[1]{\par\begingroup}{\par\endgroup}', r'\fi', body))
    values = {'TITLE': tex_text(title if title is not None and title.strip() else meta.get('default_title', '练习')),
              'SUBTITLE': tex_text(subtitle or ''), 'EDITION': '教师版' if mode == 'teacher' else '', 'MODE': mode,
              'GRADE': tex_text(Q.config().get('grade_label', '')), 'COUNT': '' if count is None else str(count),
              'GRAPHICS_PATH': graphics_path, 'BODY': body}
    return fill(template, values)


def render(refs, mode='student', theme_id='dailytest3', title=None, subtitle=None, source=False, strip=False, out_dir=None, split_ref=None, *, theme=None):
    """按 LaTeX 主题生成完整的 .tex 文字。refs 是 <id> 或 <id>:(2)；不存在、已删除的题返回码 2。"""
    _validate_metadata(mode, title, subtitle)
    theme = theme if theme is not None else load(theme_id)
    meta, _ = theme
    space = dict(Q.config()['layout']['space_by_type_cm'], **(meta.get('space_cm') or {}))
    entries = []
    for ref in refs:
        iid, sub = split_ref(ref)
        item, _ = Q.get_item(iid)
        if not item:
            raise CliError(2, '不存在的题目 ID：%s' % iid)
        Q.require_active(iid)
        shown = without_origin(item) if strip else item
        entries.append((item, shown, sub))
    if meta.get('group_by_type'):
        rank = {kind: index for index, kind in enumerate(TYPE_ORDER)}
        entries = sorted(entries, key=lambda entry: rank[section_of(entry[0], entry[2])])     # 同一题型内保持选题顺序
    blocks, current, number = [], None, 0
    for item, shown, sub in entries:
        section = section_of(item, sub)
        if meta.get('group_by_type') and section != current:
            count = sum(1 for other, _, other_sub in entries if section_of(other, other_sub) == section)
            label, note = SECTIONS[section]
            blocks.append(r'\qsection{%s、%s}{（%s）}' % (CN_NUMBERS[len([b for b in blocks if b.startswith(r'\qsection')])], label, note % count))
            current = section
        number += 1
        kind = Q.item_type(item, sub)
        height = space.get(kind, space.get('解答题', 3.0)) if mode == 'student' else None
        blocks.append(question_tex(shown, mode, number, sub=sub, space_cm=height, note=Q.source_note(item, sub=sub) if source else None))
    return render_document('\n\n'.join(blocks), mode=mode, theme_id=theme_id, title=title, subtitle=subtitle,
                           count=number, graphics_path=Q.graphics_path_for(out_dir), theme=theme)
