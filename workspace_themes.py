"""课件主题库：主题令牌、页型、皮肤、贴画与课件构建，以及 LaTeX 主题的登记（只用标准库，不导入 qbank）。

数据都在 主题库/：主题/<id>.json（令牌、页型的图标/叫法/角色贴画、来源课件、启动画面）与可选的 主题/<id>.css（皮肤，
只许写 html[data-theme="<id>"] 开头的规则）、贴画/清单.json（贴画名称，抽取件另记来源与哈希）与 贴画/<id>/ 里的图片、
课件骨架/base.css 与 deck.js、示例/示例.src.html、页型规范.md、提示词.md，以及 LaTeX/<id>/（选题篮导出 PDF 用的
theme.json 与 template.tex，由 qb bank tex --template 套用）。本模块负责：校验主题与皮肤并核对文字对比度；按清单从原课件
抽回贴画（图片不进 Git）；把源课件（*.src.html）构建成单文件离线课件；登记与校验 LaTeX 主题；给工作台写只读快照
（工作台/主题/目录.json 与 预览.html）；以及 workspace.py theme 子命令。
"""

import base64
from datetime import datetime, timezone
import functools
import hashlib
import html
import json
import os
from pathlib import Path, PurePosixPath
import re
import struct
import sys
import tempfile

LIBRARY = "主题库"
THEME_DIR = f"{LIBRARY}/主题"
ASSET_DIR = f"{LIBRARY}/贴画"
ASSET_MANIFEST = f"{ASSET_DIR}/清单.json"
KIT_DIR = f"{LIBRARY}/课件骨架"
SAMPLE = f"{LIBRARY}/示例/示例.src.html"
PROMPTS = f"{LIBRARY}/提示词.md"
PAGE_GUIDE = f"{LIBRARY}/页型规范.md"
LATEX_DIR = f"{LIBRARY}/LaTeX"
SNAPSHOT_DIR = "工作台/主题"
KATEX_DIR = "工作台/vendor/katex"
SNAPSHOT_SCHEMA = "workbench-themes/v1"
THEME_SCHEMA = "theme/v1"

# 课件骨架要求每套主题都给出的令牌（base.css 只用这些颜色）；其余令牌可选，base.css 里有默认值。
REQUIRED_TOKENS = (
    "--bg", "--bg-stage", "--card-bg", "--card-border", "--card-shadow", "--title-color", "--body-color", "--muted-color",
    "--primary", "--primary-subtle", "--primary-border", "--on-primary", "--btn-bg", "--ans-bg",
    "--blue", "--blue-subtle", "--blue-border", "--green", "--green-subtle", "--green-border",
    "--amber", "--amber-subtle", "--amber-border", "--red", "--red-subtle", "--red-border",
    "--purple", "--purple-subtle", "--purple-border",
)
OPTIONAL_TOKENS = (
    "--page-bg", "--card-radius", "--card-border-width", "--accent-line", "--header-bg", "--header-border",
    "--tag-bg", "--tag-color", "--tag-border", "--badge-bg", "--badge-color", "--badge-border",
    "--sticker-shadow", "--wall-veil", "--font-sans", "--font-display", "--grid-line",
)
HUES = ("blue", "green", "amber", "red", "purple")
# 色块给工作台展示用：令牌、名称。
SWATCHES = (("--bg", "页面"), ("--card-bg", "卡片"), ("--title-color", "标题"), ("--body-color", "正文"), ("--muted-color", "次要文字"),
            ("--primary", "主色"), ("--blue", "蓝"), ("--green", "绿"), ("--amber", "琥珀"), ("--red", "红"), ("--purple", "紫"))
THEME_ID = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
ASSET_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
TOKEN_NAME = re.compile(r"^--[a-z][a-z0-9-]{0,40}$")
# 令牌值原样写进 CSS：不许出现能跳出声明的字符。
TOKEN_VALUE = re.compile(r"^[^;{}<>\\]{1,300}$")
IMAGE_TYPES = {".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif"}
RESERVED_KEYS = ("banner", "wallpaper", "mascot")
KINDS = {"banner": "横幅", "wallpaper": "壁纸", "mascot": "头像", "sticker": "贴画"}
MIN_CONTRAST = 4.5
MAX_ASSET_BYTES = 8 << 20
MAX_SOURCE_BYTES = 600 << 10
COURSE_ROOT = "课程"
# 构建出的课件带这个 generator；只有带它的文件才允许被重新构建覆盖。
GENERATOR = "主题库 · 课件骨架"
# 安全模式（公网 MCP 构建用）：课件与工作台同源，带脚本的课件能借教师的登录会话调用工作台接口，所以令牌通道不收可执行内容。
TAG = re.compile(r"<\s*([A-Za-z][\w:.-]*)([^>]*)>")      # 只看开始标签：单独的结束标签什么也执行不了
ACTIVE_TAGS = {"script", "iframe", "frame", "frameset", "object", "embed", "applet", "base", "form", "meta", "link", "portal", "template"}
ACTIVE_ATTR = re.compile(r"(?:^|[\s/\"'])(?:on[a-z]+|srcdoc|formaction)\s*=", re.I)
ACTIVE_URLS = ("javascript:", "vbscript:", "data:text/html")
SOURCE_BLOCK = re.compile(r'<script type="application/octet-stream" id="deck-source" data-encoding="base64">([A-Za-z0-9+/=\s]*)</script>')
EXTERNAL = re.compile(r"""(?:\b(?:src|href|poster|data-src)\s*=\s*["']\s*(?:[a-z][a-z0-9+.-]*:)?//|url\(\s*["']?\s*(?:https?:)?//|@import)""", re.I)
LOCAL_IMAGE = re.compile(r"""(<img\b[^>]*?\bsrc\s*=\s*)(["'])([^"'<>]+)\2""", re.I)
NAMED = {"white": (255, 255, 255, 1.0), "black": (0, 0, 0, 1.0), "transparent": (0, 0, 0, 0.0)}
COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)|\b(?:white|black|transparent)\b")
# 页型（<section class="slide" data-page="…">，主题库/页型规范.md）：deck.js 按它在页首放胶囊；主题的 pages 可给每种页型配图标、叫法与角色贴画。
PAGE_TYPES = {"intro": "引入", "definition": "定义", "theorem": "定理", "method": "方法", "example": "例题", "exercise": "练习",
              "pitfall": "易错辨析", "summary": "小结", "homework": "作业"}
PAGE_USES = {"intro": "上课开头的一个情境或问题", "definition": "一个新概念：定义原文加 1–3 条要点",
             "theorem": "一条定理、性质或公式：条件、结论、取等，证明收起", "method": "解题步骤：一行一件事，左边写这一步做什么",
             "example": "一页一道例题：思路、答案、易错分开揭示；长题拆成题目页和解答页", "exercise": "学生自己做：1–3 道短题，点一空揭一空",
             "pitfall": "判断对错：2–3 条，揭示后 ✓ ✗ 加理由", "summary": "2–3 张卡片加一句话，横幅放页底", "homework": "必做、选做，最多 4 条"}
PAGE_HUES = {"intro": "primary", "definition": "blue", "theorem": "purple", "method": "amber", "example": "primary", "exercise": "green",
             "pitfall": "red", "summary": "blue", "homework": "amber"}     # 与 课件骨架/base.css 的 .slide[data-page] 一致
PAGE_FIELDS = {"icon", "flavor", "stickers"}
PAGE_SECTION = re.compile(r"<section\b([^>]*)>|<img\b([^>]*\bdata-sticker\b[^>]*)>", re.I)
# 皮肤 CSS（主题/<id>.css）：每条规则的选择器都要以 html[data-theme="<id>"] 开头，只许 @media 与以 <id>- 开头的 @keyframes；
# 不许外链、图片地址与转义（贴画一律走 data-sticker）。
SKIN_FORBIDDEN = re.compile(r"<|\\|@import|@font-face|url\s*\(|expression\s*\(|javascript:|behavior\s*:", re.I)
MAX_SKIN_BYTES = 40 << 10
# LaTeX 主题（LaTeX/<id>/theme.json + template.tex）：选题篮与 qb bank tex --template 套用；模板里必须有这些占位符。
LATEX_PLACEHOLDERS = ("__TITLE__", "__SUBTITLE__", "__EDITION__", "__GRAPHICS_PATH__", "__BODY__")
LATEX_FIELDS = {"id", "name", "order", "summary", "suits", "default_title", "group_by_type", "space_cm", "sample", "sample_subtitle", "status", "layout", "assets"}
LATEX_ASSET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.(?:cls|sty)$")


class ThemeError(ValueError):
    """主题库数据或构建输入有问题；消息可直接给用户看。"""


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ThemeError(f"缺少 {path}") from None
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ThemeError(f"{path} 不是有效的 JSON：{exc}") from None


def _write_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


# ---------------- 颜色与对比度 ----------------
def parse_color(value):
    """#rgb / #rrggbb / #rrggbbaa / rgb() / rgba() / 少量颜色名 → (r, g, b, a)；认不出返回 None。"""
    text = value.strip().lower()
    if text in NAMED:
        return NAMED[text]
    if text.startswith("#"):
        digits = text[1:]
        if len(digits) in {3, 4}:
            digits = "".join(c * 2 for c in digits)
        if len(digits) not in {6, 8} or not re.fullmatch(r"[0-9a-f]+", digits):
            return None
        r, g, b = (int(digits[i:i + 2], 16) for i in (0, 2, 4))
        return r, g, b, (int(digits[6:8], 16) / 255 if len(digits) == 8 else 1.0)
    match = re.fullmatch(r"rgba?\(([^)]*)\)", text)
    if not match:
        return None
    parts = [part for part in re.split(r"[\s,/]+", match.group(1)) if part]
    if len(parts) not in {3, 4}:
        return None
    try:
        rgb = [float(part[:-1]) * 2.55 if part.endswith("%") else float(part) for part in parts[:3]]
        alpha = (float(parts[3][:-1]) / 100 if parts[3].endswith("%") else float(parts[3])) if len(parts) == 4 else 1.0
    except ValueError:
        return None
    return (*(max(0.0, min(255.0, c)) for c in rgb), max(0.0, min(1.0, alpha)))


def _composite(color, under):
    """半透明颜色叠在不透明底色上的结果。"""
    r, g, b, a = color
    return tuple(c * a + u * (1 - a) for c, u in zip((r, g, b), under[:3])) + (1.0,)


def _luminance(color):
    def channel(value):
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    r, g, b = color[:3]
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(foreground, background):
    high, low = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _colors(value):
    """一个令牌值里出现的全部颜色（渐变取每个色标）。"""
    return [color for color in (parse_color(match) for match in COLOR.findall(value or "")) if color]


def contrast_report(tokens):
    """文字与底色的 WCAG 对比度：正文、标题、次要文字、按钮、标签、徽章与五种强调色，都要求 ≥ 4.5:1。"""
    card = _colors(tokens.get("--card-bg"))
    page = _colors(tokens.get("--bg"))
    header = _colors(tokens.get("--header-bg") or tokens.get("--bg-stage"))
    checks = []

    def check(label, fg_token, bg_values, under):
        fgs = _colors(tokens.get(fg_token) or "")
        if not fgs or not bg_values or not under:
            checks.append({"label": label, "ratio": None, "ok": False, "problem": "颜色无法解析"})
            return
        fg = _composite(fgs[0], under[0])
        ratios = [contrast(fg, _composite(bg, under[0])) for bg in bg_values]
        ratio = round(min(ratios), 2)
        checks.append({"label": label, "ratio": ratio, "ok": ratio >= MIN_CONTRAST})

    def token(name, fallback):
        return _colors(tokens.get(name) or tokens.get(fallback) or "")

    check("正文 / 卡片", "--body-color", card, card)
    check("标题 / 卡片", "--title-color", card, card)
    check("次要文字 / 卡片", "--muted-color", card, card)
    check("标题 / 页面", "--title-color", page, page)
    check("次要文字 / 页面", "--muted-color", page, page)
    check("按钮文字 / 按钮", "--on-primary", _colors(tokens.get("--btn-bg")), card)
    check("主色文字 / 卡片", "--primary", card, card)
    tag_bg = token("--tag-bg", "--primary-subtle")
    check("标签文字 / 标签", "--tag-color" if tokens.get("--tag-color") else "--primary", tag_bg, card)
    badge_bg = token("--badge-bg", "--tag-bg") or tag_bg
    check("页首徽章 / 徽章", "--badge-color" if tokens.get("--badge-color") else ("--tag-color" if tokens.get("--tag-color") else "--primary"),
          badge_bg, header or card)
    for hue in HUES:
        check(f"{hue} 强调字 / 浅底", f"--{hue}", _colors(tokens.get(f"--{hue}-subtle")), card)
    return {"ok": all(item["ok"] for item in checks), "min": MIN_CONTRAST, "checks": checks}


# ---------------- 主题 ----------------
def _theme_files(root):
    directory = Path(root) / THEME_DIR
    if not directory.is_dir():
        raise ThemeError(f"缺少主题目录 {THEME_DIR}/")
    return sorted(path for path in directory.glob("*.json") if path.is_file())


def validate_theme(theme, filename):
    problems = []
    tid = theme.get("id") if isinstance(theme, dict) else None
    if not isinstance(theme, dict):
        return [f"{filename}：内容必须是一个对象"]
    if not isinstance(tid, str) or not THEME_ID.fullmatch(tid):
        problems.append(f"{filename}：id 须为小写字母开头的英文短名（如 genshin）")
    elif Path(filename).stem != tid:
        problems.append(f"{filename}：文件名须与 id（{tid}）一致")
    for field in ("name", "summary", "origin"):
        if not isinstance(theme.get(field), str) or not theme[field].strip():
            problems.append(f"{filename}：缺少 {field}")
    if theme.get("mode") not in {"light", "dark"}:
        problems.append(f"{filename}：mode 只能是 light 或 dark")
    tokens = theme.get("tokens")
    if not isinstance(tokens, dict):
        problems.append(f"{filename}：缺少 tokens")
        tokens = {}
    missing = [name for name in REQUIRED_TOKENS if name not in tokens]
    if missing:
        problems.append(f"{filename}：缺少令牌 {'、'.join(missing)}")
    for name, value in tokens.items():
        if not TOKEN_NAME.fullmatch(str(name)) or name not in REQUIRED_TOKENS + OPTIONAL_TOKENS:
            problems.append(f"{filename}：未知令牌 {name}")
        elif not isinstance(value, str) or not TOKEN_VALUE.fullmatch(value):
            problems.append(f"{filename}：令牌 {name} 的值含不允许的字符或为空")
    stickers = theme.get("stickers", tid)
    if stickers is not None and (not isinstance(stickers, str) or not ASSET_KEY.fullmatch(stickers)):
        problems.append(f"{filename}：stickers 须为贴画集名（贴画/ 下的文件夹名）")
    sources = theme.get("sources", [])
    if not isinstance(sources, list) or not all(isinstance(item, str) and item and not item.startswith("/") and ".." not in item.split("/") for item in sources):
        problems.append(f"{filename}：sources 须为仓库内相对路径列表")
    suits = theme.get("suits", [])
    if not isinstance(suits, list) or not all(isinstance(item, str) for item in suits):
        problems.append(f"{filename}：suits 须为课型列表")
    launch = theme.get("launch")
    if launch is not None and not (isinstance(launch, dict) and isinstance(launch.get("title"), str)):
        problems.append(f"{filename}：launch 须带 title")
    pages = theme.get("pages", {})
    if not isinstance(pages, dict):
        problems.append(f"{filename}：pages 须为 {{页型: {{icon, flavor, stickers}}}}")
        pages = {}
    for page, config in pages.items():
        if page not in PAGE_TYPES:
            problems.append(f"{filename}：未知页型 {page}（可用：{'、'.join(PAGE_TYPES)}）")
            continue
        if not isinstance(config, dict) or set(config) - PAGE_FIELDS:
            problems.append(f"{filename}：pages.{page} 只能写 {'、'.join(sorted(PAGE_FIELDS))}")
            continue
        for field, limit in (("icon", 4), ("flavor", 8)):
            value = config.get(field)
            if value is not None and (not isinstance(value, str) or not 0 < len(value) <= limit or re.search(r"[<>&\"'\\]", value)):
                problems.append(f"{filename}：pages.{page}.{field} 须为不超过 {limit} 个字的文字")
        stickers = config.get("stickers")
        if stickers is not None and (not isinstance(stickers, list) or len(stickers) > 8
                                     or not all(isinstance(key, str) and ASSET_KEY.fullmatch(key) for key in stickers)):
            problems.append(f"{filename}：pages.{page}.stickers 须为贴画键的列表（最多 8 个）")
    return problems


def skin_problems(text, theme_id, filename):
    """皮肤 CSS 的问题：只许 html[data-theme="<id>"] 开头的规则、@media 与 <id>- 开头的 @keyframes，不许外链与转义。"""
    problems = []
    if len(text.encode("utf-8")) > MAX_SKIN_BYTES:
        return [f"{filename}：超过 {MAX_SKIN_BYTES >> 10} KB"]
    body = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    found = SKIN_FORBIDDEN.search(body)
    if found:
        return [f"{filename}：不能写 {found.group(0).strip()}（皮肤只放颜色与形状，图片走 data-sticker）"]
    scope = f'html[data-theme="{theme_id}"]'

    def walk(chunk, depth):
        position = 0
        while True:
            start = chunk.find("{", position)
            if start == -1:
                if chunk[position:].strip():
                    problems.append(f"{filename}：末尾有不完整的规则")
                return
            prelude = chunk[position:start].strip()
            level, index = 1, start + 1
            while index < len(chunk) and level:
                level += {"{": 1, "}": -1}.get(chunk[index], 0)
                index += 1
            if level:
                problems.append(f"{filename}：花括号不配对")
                return
            inner = chunk[start + 1:index - 1]
            if prelude.startswith("@media"):
                if depth:
                    problems.append(f"{filename}：@media 不能嵌套")
                else:
                    walk(inner, depth + 1)
            elif prelude.startswith("@keyframes"):
                if not re.fullmatch(r"@keyframes\s+" + re.escape(theme_id) + r"-[a-z0-9-]+", prelude):
                    problems.append(f"{filename}：@keyframes 名字要以 {theme_id}- 开头")
            elif prelude.startswith("@"):
                problems.append(f"{filename}：不支持 {prelude.split()[0]}")
            else:
                for selector in (part.strip() for part in prelude.split(",")):
                    if not selector.startswith(scope):
                        problems.append(f"{filename}：选择器 {selector[:60]} 要以 {scope} 开头（带几套主题时不能串到别的主题）")
                if "{" in inner or "}" in inner:
                    problems.append(f"{filename}：规则里不能再套规则")
            position = index
    walk(body, 0)
    return problems[:8]


def load_themes(root):
    """全部主题，按 order 排序；任何一套有问题就整体报错（列出全部问题）。"""
    themes, problems, seen = [], [], set()
    for path in _theme_files(root):
        theme = _read_json(path)
        found = validate_theme(theme, path.name)
        problems.extend(found)
        if found:
            continue
        if theme["id"] in seen:
            problems.append(f"{path.name}：id {theme['id']} 重复")
            continue
        seen.add(theme["id"])
        theme.setdefault("stickers", theme["id"])
        skin = path.with_suffix(".css")
        theme["skin"] = ""
        if skin.is_file():
            text = skin.read_text(encoding="utf-8")
            found = skin_problems(text, theme["id"], skin.name)
            if found:
                problems.extend(found)
                continue
            theme["skin"] = text.strip()
        themes.append(theme)
    if problems:
        raise ThemeError("；".join(problems))
    if not themes:
        raise ThemeError(f"{THEME_DIR}/ 里没有主题")
    return sorted(themes, key=lambda item: (item.get("order", 99), item["id"]))


def theme_css(theme):
    """令牌（CSS 变量）加上皮肤；皮肤里每条规则都限定在 html[data-theme="<id>"] 下，带几套主题也不会互相串。"""
    body = "; ".join(f"{name}: {value}" for name, value in theme["tokens"].items())
    tokens = f'html[data-theme="{theme["id"]}"] {{ {body}; }}'
    return tokens + ("\n" + theme["skin"] if theme.get("skin") else "")


def page_types(body):
    """源课件 <body> 里每个 data-sticker 所在页的页型（与 deck.js 的 closest(".slide") 相同）：[(贴画引用, 页型)]。"""
    found, current = [], ""
    for match in PAGE_SECTION.finditer(body):
        if match.group(1) is not None:
            page = re.search(r"""\bdata-page\s*=\s*["']([a-z]+)["']""", match.group(1), re.I)
            current = page.group(1).lower() if page else ""
            continue
        value = re.search(r"""\bdata-sticker(?:\s*=\s*["']([^"']*)["'])?""", match.group(2), re.I)
        found.append(((value.group(1) or "").strip() or "auto", current))
    return found


def sticker_plan(theme, available, slots):
    """一套主题里 data-sticker="auto" 各位置用哪张图（与 deck.js applyStickers 同一算法）：
    页型配了角色贴画（pages.<页型>.stickers）就在角色里轮流，其余位置按通用轮换 rotation。
    available 是这套主题可用的贴画键（按清单顺序），slots 是 page_types 给的 [(引用, 页型)]；返回 (要嵌入的键, rotation)。"""
    pages = theme.get("pages") or {}
    general = [slot for slot in slots if slot[0] == "auto" and not [key for key in (pages.get(slot[1]) or {}).get("stickers", []) if key in available]]
    rotation = available[:len(general)]
    used, counters = [], {}
    for reference, page in slots:
        if reference != "auto":
            continue
        roles = [key for key in (pages.get(page) or {}).get("stickers", []) if key in available]
        if roles:
            used.append(roles[counters.get(page, 0) % len(roles)])
            counters[page] = counters.get(page, 0) + 1
    return list(dict.fromkeys(used + rotation)), rotation


# ---------------- 贴画、横幅与壁纸 ----------------
def image_size(payload):
    """PNG / JPEG / WebP / GIF 的宽高（只读文件头）；认不出返回 (None, None)。"""
    try:
        if payload[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", payload[16:24])
        if payload[:6] in {b"GIF87a", b"GIF89a"}:
            return struct.unpack("<HH", payload[6:10])
        if payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
            chunk = payload[12:16]
            if chunk == b"VP8X":
                return 1 + int.from_bytes(payload[24:27], "little"), 1 + int.from_bytes(payload[27:30], "little")
            if chunk == b"VP8L":
                bits = int.from_bytes(payload[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if chunk == b"VP8 ":
                width, height = struct.unpack("<HH", payload[26:30])
                return width & 0x3FFF, height & 0x3FFF
        if payload[:2] == b"\xff\xd8":
            index = 2
            while index < len(payload) - 9:
                if payload[index] != 0xFF:
                    index += 1
                    continue
                marker = payload[index + 1]
                if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                    height, width = struct.unpack(">HH", payload[index + 5:index + 9])
                    return width, height
                index += 2 + struct.unpack(">H", payload[index + 2:index + 4])[0]
    except (struct.error, IndexError):
        pass
    return None, None


def _sniff(payload):
    if payload[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return ".webp"
    if payload[:2] == b"\xff\xd8":
        return ".jpg"
    if payload[:6] in {b"GIF87a", b"GIF89a"}:
        return ".gif"
    return None


def load_manifest(root):
    manifest = _read_json(Path(root) / ASSET_MANIFEST)
    sets = manifest.get("sets")
    if not isinstance(sets, dict):
        raise ThemeError(f"{ASSET_MANIFEST} 缺少 sets")
    for set_id, meta in sets.items():
        if not ASSET_KEY.fullmatch(set_id) or not isinstance(meta, dict):
            raise ThemeError(f"{ASSET_MANIFEST}：贴画集 {set_id} 无效")
        for item in meta.get("items", []):
            if not isinstance(item, dict) or not ASSET_KEY.fullmatch(str(item.get("key", ""))):
                raise ThemeError(f"{ASSET_MANIFEST}：{set_id} 里有无效的键")
    return manifest


def _folder_files(root, set_id):
    """贴画集文件夹里的图片：键 → 路径（同名不同扩展名时取第一个，按扩展名顺序）。"""
    folder = Path(root) / ASSET_DIR / set_id
    found = {}
    if folder.is_dir():
        for path in sorted(folder.iterdir(), key=lambda p: (p.stem, list(IMAGE_TYPES).index(p.suffix.lower()) if p.suffix.lower() in IMAGE_TYPES else 99)):
            key = path.stem.lower()
            if (path.suffix.lower() in IMAGE_TYPES and ASSET_KEY.fullmatch(key) and path.is_file() and not path.is_symlink()
                    and key not in found):
                found[key] = path
    return found


def _kind(key, declared=None):
    if declared in KINDS:
        return declared
    return key if key in RESERVED_KEYS else "sticker"


def load_assets(root):
    """每个贴画集：清单里的抽取件（查文件与哈希）加上文件夹里自行放入的图片。"""
    root = Path(root)
    manifest = load_manifest(root)
    result = {}
    for set_id, meta in manifest["sets"].items():
        files = _folder_files(root, set_id)
        items, listed = [], set()
        for entry in meta.get("items", []):
            key = entry["key"]
            listed.add(key)
            path = files.get(key)
            # 图片还没抽出（新检出、服务器上旧课件未同步）时，尺寸先用清单里记的
            item = {"key": key, "name": entry.get("name") or key, "kind": _kind(key, entry.get("kind")), "origin": "extracted" if entry.get("from") else "added",
                    "sha256": entry.get("sha256"), "from": entry.get("from") or [], "path": None, "format": entry.get("format"),
                    "bytes": entry.get("bytes"), "width": entry.get("width"), "height": entry.get("height"), "ok": False, "problem": None}
            if path is None:
                item["problem"] = "图片还没有抽出" if entry.get("from") else "文件夹里没有这张图"
            else:
                payload = path.read_bytes()
                item.update(_describe(root, path, payload))
                if entry.get("sha256") and hashlib.sha256(payload).hexdigest() != entry["sha256"]:
                    item["problem"] = "图片与清单记录的哈希不一致（被替换过？）"
                else:
                    item["ok"] = True
            items.append(item)
        for key, path in files.items():
            if key in listed:
                continue
            payload = path.read_bytes()
            items.append({"key": key, "name": key, "kind": _kind(key), "origin": "added", "sha256": None, "from": [],
                          **_describe(root, path, payload), "ok": True, "problem": None})
        result[set_id] = {"id": set_id, "name": meta.get("name") or set_id, "rights": meta.get("rights") or "",
                          "folder": f"{ASSET_DIR}/{set_id}", "items": items}
    for set_id in sorted(p.name for p in (root / ASSET_DIR).iterdir() if p.is_dir()) if (root / ASSET_DIR).is_dir() else []:
        if set_id not in result and ASSET_KEY.fullmatch(set_id):
            files = _folder_files(root, set_id)
            result[set_id] = {"id": set_id, "name": set_id, "rights": "", "folder": f"{ASSET_DIR}/{set_id}",
                              "items": [{"key": key, "name": key, "kind": _kind(key), "origin": "added", "sha256": None, "from": [],
                                         **_describe(root, path, path.read_bytes()), "ok": True, "problem": None} for key, path in files.items()]}
    return result


def _describe(root, path, payload):
    width, height = image_size(payload)
    return {"path": path.relative_to(root).as_posix(), "format": path.suffix.lower().lstrip("."), "bytes": len(payload),
            "width": width, "height": height}


def _decode_from_courseware(root, source):
    """从原课件的资产字典（如 const GENSHIN_ASSETS = {"nahida": "data:image/webp;base64,…"}）里取出一张图。"""
    relative = source.get("path", "")
    if not relative or relative.startswith("/") or ".." in relative.split("/"):
        raise ThemeError("来源路径无效")
    path = Path(root) / relative
    text = path.read_text(encoding="utf-8", errors="ignore")
    block = re.search(r"const\s+" + re.escape(source["dict"]) + r"\s*=\s*\{(.*?)\n\s*\};", text, re.S)
    if not block:
        raise ThemeError(f"{relative} 里没有 {source['dict']}")
    match = re.search(r'"' + re.escape(source["key"]) + r'"\s*:\s*"data:image/[\w+.-]+;base64,([A-Za-z0-9+/=]+)"', block.group(1))
    if not match:
        raise ThemeError(f"{relative} 的 {source['dict']} 里没有 {source['key']}")
    return base64.b64decode(match.group(1))


def extract_assets(root, *, force=False):
    """按清单把还没抽出的贴画从原课件恢复到 贴画/<集>/<键>.<格式>；哈希不对就不写。原课件只读。"""
    root = Path(root)
    manifest = load_manifest(root)
    written, skipped, failed = [], 0, []
    for set_id, meta in manifest["sets"].items():
        files = _folder_files(root, set_id)
        for entry in meta.get("items", []):
            if not entry.get("from"):
                continue
            if entry["key"] in files and not force:
                skipped += 1
                continue
            problems = []
            for source in entry["from"]:
                try:
                    payload = _decode_from_courseware(root, source)
                except (OSError, ThemeError, ValueError) as exc:
                    problems.append(str(exc))
                    continue
                if entry.get("sha256") and hashlib.sha256(payload).hexdigest() != entry["sha256"]:
                    problems.append(f"{source['path']} 里的图片与清单哈希不一致")
                    continue
                suffix = _sniff(payload) or f".{entry.get('format', 'webp')}"
                target = root / ASSET_DIR / set_id / f"{entry['key']}{suffix}"
                _write_atomic(target, payload)
                written.append(target.relative_to(root).as_posix())
                break
            else:
                failed.append({"set": set_id, "key": entry["key"], "problems": problems[:3] or ["没有来源"]})
    return {"ok": not failed, "written": written, "skipped": skipped, "failed": failed}


# ---------------- 构建 ----------------
@functools.lru_cache(maxsize=4)
def _katex_inline(root, css_mtime, js_mtime):
    """KaTeX 样式（字体改成 woff2 的 data: 地址）与脚本，供单文件课件内嵌。"""
    base = Path(root) / KATEX_DIR
    css = (base / "katex.min.css").read_text(encoding="utf-8")

    def font(match):
        woff2 = re.search(r"url\((fonts/[^)]+?\.woff2)\)", match.group(0))
        if not woff2:
            return match.group(0)
        data = base64.b64encode((base / woff2.group(1)).read_bytes()).decode("ascii")
        return f'src:url(data:font/woff2;base64,{data}) format("woff2")'
    css = re.sub(r"src:[^;}]+", font, css)
    js = (base / "katex.min.js").read_text(encoding="utf-8")
    return css, js


def _katex_assets(root):
    base = Path(root) / KATEX_DIR
    return _katex_inline(str(Path(root)), (base / "katex.min.css").stat().st_mtime_ns, (base / "katex.min.js").stat().st_mtime_ns)


def kit_files(root):
    base = Path(root) / KIT_DIR
    css = (base / "base.css").read_text(encoding="utf-8")
    js = (base / "deck.js").read_text(encoding="utf-8")
    version = hashlib.sha256((css + "\0" + js).encode("utf-8")).hexdigest()[:12]
    return css, js, version


def parse_source(text):
    """源课件：<title>、可选 <meta name="deck:badge|deck:theme" content="…">、<head> 里的 <style>，以及 <body> 的内容。"""
    head_match = re.search(r"<head\b[^>]*>(.*?)</head>", text, re.S | re.I)
    head = head_match.group(1) if head_match else ""
    body_match = re.search(r"<body\b[^>]*>(.*)</body>", text, re.S | re.I)
    body = body_match.group(1) if body_match else (text[head_match.end():] if head_match else text)
    title_match = re.search(r"<title>(.*?)</title>", head or text, re.S | re.I)
    metas = {}
    for tag in re.findall(r"<meta\b[^>]*>", head, re.I):
        name = re.search(r"""\bname\s*=\s*["']deck:([\w-]+)["']""", tag, re.I)
        content = re.search(r"""\bcontent\s*=\s*["']([^"']*)["']""", tag, re.I)
        if name and content:
            metas[name.group(1).lower()] = html.unescape(content.group(1)).strip()
    styles = re.findall(r"<style\b[^>]*>.*?</style>", head, re.S | re.I)
    return {"title": html.unescape(re.sub(r"\s+", " ", title_match.group(1))).strip() if title_match else "",
            "badge": metas.get("badge", ""), "themes": [t for t in re.split(r"[\s,，]+", metas.get("theme", "")) if t],
            "styles": styles, "body": body.strip()}


def _sticker_refs(body):
    refs = []
    for value in re.findall(r"""\bdata-sticker(?:\s*=\s*["']([^"']*)["'])?""", body, re.I):
        refs.append(value.strip() or "auto")
    return refs


def _script_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def _embed_local_images(body, base_dir, *, inline):
    """单文件课件：把 <img src="assets/…"> 这类本地相对路径的图换成 data: 地址（不许越出源文件所在文件夹）。"""
    if not inline:
        return body, []
    if base_dir is None:
        for match in LOCAL_IMAGE.finditer(body):
            src = html.unescape(match.group(3)).strip()
            if not re.match(r"^(?:data:|#)", src, re.I):
                raise ThemeError(f"经 MCP 或标准输入构建时不能引用本地图片（{src}）；图形请用内联 SVG")
        return body, []
    embedded = []
    base_dir = Path(base_dir).resolve()

    def replace(match):
        src = html.unescape(match.group(3)).strip()
        if re.match(r"^(?:[a-z][a-z0-9+.-]*:|//|#)", src, re.I):
            return match.group(0)
        target = (base_dir / src).resolve()
        if not target.is_relative_to(base_dir) or target.suffix.lower() not in IMAGE_TYPES or not target.is_file():
            raise ThemeError(f"图片 {src} 不存在，或不在源文件所在文件夹里")
        data = base64.b64encode(target.read_bytes()).decode("ascii")
        embedded.append(src)
        return f'{match.group(1)}{match.group(2)}data:{IMAGE_TYPES[target.suffix.lower()]};base64,{data}{match.group(2)}'
    return LOCAL_IMAGE.sub(replace, body), embedded


def active_content(text):
    """源课件里第一处可执行内容（脚本、内嵌页面、事件属性、javascript: 链接）的片段；没有就返回 None。
    属性值先按浏览器的做法解开实体、去掉空白再查，防止 java&#115;cript: 这类写法。"""
    for match in TAG.finditer(text):
        name = match.group(1).split(":")[-1].lower()
        attributes = html.unescape(match.group(2))
        compact = re.sub(r"[\x00-\x20]+", "", attributes).lower()
        if name in ACTIVE_TAGS or ACTIVE_ATTR.search(attributes) or any(scheme in compact for scheme in ACTIVE_URLS):
            return re.sub(r"\s+", " ", match.group(0))[:80]
    return None


def build_deck(root, source_text, theme_ids=None, *, inline=True, base_dir=None, asset_href=None, katex_href=None):
    """源课件 + 主题 → 完整 HTML。inline=True 时公式、字体、贴画全部内嵌（离线单文件）；
    inline=False 给工作台预览用：KaTeX 用 katex_href，贴画用 asset_href(集, 文件名) 的相对地址。"""
    root = Path(root)
    source = parse_source(source_text)
    if not source["title"]:
        raise ThemeError("源课件缺少 <title>")
    slides = len(re.findall(r"""<section\b[^>]*\bclass\s*=\s*["'][^"']*\bslide\b""", source["body"], re.I))
    if not slides:
        raise ThemeError('源课件里没有 <section class="slide">')
    if inline and (EXTERNAL.search(source["body"]) or any(EXTERNAL.search(style) for style in source["styles"])):
        raise ThemeError("源课件引用了网络资源（http/https、// 或 @import）；课堂离线课件只能用本地内容")
    themes = load_themes(root)
    by_id = {theme["id"]: theme for theme in themes}
    wanted = list(dict.fromkeys(theme_ids or source["themes"] or [themes[0]["id"]]))
    unknown = [tid for tid in wanted if tid not in by_id]
    if unknown:
        raise ThemeError(f"没有这些主题：{'、'.join(unknown)}；可用：{'、'.join(by_id)}")
    chosen = [by_id[tid] for tid in wanted]
    body, local_images = _embed_local_images(source["body"], base_dir, inline=inline)
    css, js, version = kit_files(root)
    assets_by_set = load_assets(root)
    refs = _sticker_refs(body)
    slots = page_types(body)
    assets, embedded, rotations = {}, [], {}

    def url(item):
        path = root / item["path"]
        if not inline:
            return asset_href(item["path"]) if asset_href else item["path"]
        payload = path.read_bytes()
        if len(payload) > MAX_ASSET_BYTES:
            raise ThemeError(f"{item['path']} 超过 {MAX_ASSET_BYTES >> 20} MB")
        return f"data:{IMAGE_TYPES[path.suffix.lower()]};base64,{base64.b64encode(payload).decode('ascii')}"

    def add(set_id, key):
        item = next((row for row in assets_by_set.get(set_id, {}).get("items", []) if row["key"] == key and row["ok"]), None)
        if item and key not in assets.get(set_id, {}):
            assets.setdefault(set_id, {})[key] = url(item)
            embedded.append(f"{set_id}/{key}")
        return item is not None

    for theme in chosen:
        set_id = theme.get("stickers")
        items = [row for row in assets_by_set.get(set_id, {}).get("items", []) if row["ok"]]
        stickers = [row["key"] for row in items if row["kind"] == "sticker"]
        keys, rotations[theme["id"]] = sticker_plan(theme, stickers, slots)
        for key in keys:
            add(set_id, key)
        for ref in refs:
            if ref in {"banner", *stickers}:
                add(set_id, ref)          # data-sticker="banner" 或写明当前主题里的某个键
        add(set_id, "wallpaper")
        if not add(set_id, "mascot") and stickers and not keys:
            add(set_id, stickers[0])      # 没有头像时顶栏用第一张已嵌入的贴画
    for ref in refs:
        if "/" in ref:
            set_id, key = ref.split("/", 1)
            if not add(set_id, key):
                raise ThemeError(f"没有贴画 {ref}")

    def pages_meta(theme):
        return {page: {field: value for field, value in config.items() if field in PAGE_FIELDS}
                for page, config in (theme.get("pages") or {}).items()}
    themes_meta = [{"id": t["id"], "name": t["name"], "mode": t["mode"], "stickers": t.get("stickers"),
                    "pages": pages_meta(t), "rotation": rotations[t["id"]],
                    **({"launch": t["launch"]} if t.get("launch") else {})} for t in chosen]
    title = html.escape(source["title"])
    badge = f'<span class="deck-badge">{html.escape(source["badge"])}</span>' if source["badge"] else ""
    if inline:
        katex_css, katex_js = _katex_assets(root)
        katex_head = f'<style id="katex-css">{katex_css}</style>'
        katex_tail = '<script id="katex-js">' + katex_js.replace("</script", "<\\/script") + "</script>"
    else:
        href = (katex_href or KATEX_DIR).rstrip("/")
        katex_head = f'<link rel="stylesheet" href="{html.escape(href)}/katex.min.css">'
        katex_tail = f'<script src="{html.escape(href)}/katex.min.js"></script>'
    theme_block = "\n".join(theme_css(t) for t in chosen)
    source_styles = "\n".join(source["styles"])
    deck_js = js.replace("</script", "<\\/script")
    theme_list = ",".join(t["id"] for t in chosen)
    source_b64 = base64.b64encode(source_text.encode("utf-8")).decode("ascii")
    page = f"""<!doctype html>
<html lang="zh-CN" data-theme="{chosen[0]['id']}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="{GENERATOR} {version}">
<meta name="deck:themes" content="{theme_list}">
<title>{title}</title>
{katex_head}
<style id="deck-kit">{css}</style>
<style id="deck-theme-css">{theme_block}</style>
{source_styles}
</head>
<body>
<header class="deck-bar deck-top">
  <div class="deck-lead"><img class="deck-mascot" data-sticker="mascot" alt="" hidden>{badge}<span class="deck-lead-title">{title}</span></div>
  <div class="deck-tools">
    <span class="deck-count" aria-live="polite"></span>
    <button type="button" class="deck-btn" data-act="smaller" title="缩小字号（-）" aria-label="缩小字号">A-</button>
    <button type="button" class="deck-btn" data-act="bigger" title="放大字号（+）" aria-label="放大字号">A+</button>
    <label class="sr-only" for="deck-theme-select">主题</label><select class="deck-select" id="deck-theme-select" title="切换主题（T）" hidden></select>
    <button type="button" class="deck-btn" data-act="full" title="全屏（F）">全屏</button>
  </div>
</header>
<main class="deck-stage" id="deck-stage">
{body}
</main>
<footer class="deck-bar deck-bottom">
  <button type="button" class="deck-btn" data-act="prev" title="上一页（←）" aria-label="上一页">◀<span class="deck-btn-label"> 上一页</span></button>
  <nav class="deck-dots" aria-label="页码"></nav>
  <button type="button" class="deck-btn" data-act="next" title="下一页（→ 或空格）" aria-label="下一页"><span class="deck-btn-label">下一页 </span>▶</button>
</footer>
<div class="deck-launch" aria-hidden="true"></div>
<script type="application/json" id="deck-themes">{_script_json(themes_meta)}</script>
<script type="application/json" id="deck-assets">{_script_json(assets)}</script>
{katex_tail}
<script id="deck-js">{deck_js}</script>
<script type="application/octet-stream" id="deck-source" data-encoding="base64">{source_b64}</script>
</body>
</html>
"""
    external = len(EXTERNAL.findall(page)) if inline else None
    pages = slide_pages(source["body"])
    report = {"title": source["title"], "themes": [t["id"] for t in chosen], "slides": slides, "sticker_slots": len(refs),
              "assets": embedded, "local_images": local_images, "bytes": len(page.encode("utf-8")), "kit": version,
              "external_refs": external,
              "contrast": {t["id"]: contrast_report(t["tokens"])["ok"] for t in chosen},
              # 页型（主题库/页型规范.md）：每种各几页；untyped 是除封面外没写 data-page 的页（胶囊与角色贴画都没有）
              "pages": {page_type: sum(1 for row in pages if row["page"] == page_type) for page_type in PAGE_TYPES if any(row["page"] == page_type for row in pages)},
              "untyped": [row["slide"] for row in pages if not row["page"] and not row["cover"]]}
    return page, report


def slide_pages(body):
    """每页的页型：[{slide: 第几页, page: 页型或空, cover: 是否封面, title: data-title 或标题}]。"""
    rows = []
    for index, match in enumerate(re.finditer(r"""<section\b([^>]*\bclass\s*=\s*["'][^"']*\bslide\b[^>]*)>(.*?)</section>""", body, re.I | re.S), 1):
        attributes, inner = match.group(1), match.group(2)
        page = re.search(r"""\bdata-page\s*=\s*["']([a-z]+)["']""", attributes, re.I)
        title = re.search(r"""\bdata-title\s*=\s*["']([^"']*)["']""", attributes, re.I)
        heading = re.search(r"""<h[12]\b[^>]*>(.*?)</h[12]>""", inner, re.I | re.S)
        text = title.group(1) if title else re.sub(r"<[^>]+>", "", heading.group(1)) if heading else ""
        rows.append({"slide": index, "page": page.group(1).lower() if page and page.group(1).lower() in PAGE_TYPES else "",
                     "cover": bool(re.search(r"""\bclass\s*=\s*["'][^"']*\bcover\b""", attributes, re.I)),
                     "title": html.unescape(re.sub(r"\s+", " ", text)).strip()[:40]})
    return rows


def _protected_roots(root):
    root = Path(root).resolve()
    roots = [root / "教学资料", root / "私有资料"]
    for name in ("QB_ORIGINALS_ROOT", "QB_PRIVATE_ROOT"):
        if os.environ.get(name):
            roots.append(Path(os.environ[name]).resolve())
    return roots


def source_from_html(text):
    """构建出的课件里带的源文件（base64）；没有就返回 None。"""
    match = SOURCE_BLOCK.search(text)
    if not match:
        return None
    return base64.b64decode(re.sub(r"\s+", "", match.group(1))).decode("utf-8")


def course_path(value):
    """MCP 给的课件位置（课程/ 下，如 高中数学/必修1/3.2-函数的基本性质/第2课时/课堂课件）→ 课程/<…>.html；非法就报错。"""
    if not isinstance(value, str):
        raise ThemeError("path 须为文字")
    text = value.strip().replace("\\", "/")
    text = text[len(COURSE_ROOT) + 1:] if text.startswith(COURSE_ROOT + "/") else text
    text = text[:-5] if text.lower().endswith(".html") else text
    parts = text.split("/")
    if not text or len(parts) > 6 or any(not part or part.startswith(".") or len(part) > 60
                                         or not re.fullmatch(r"[\w\u4e00-\u9fff（）()·、，. +-]+", part) for part in parts):
        raise ThemeError("path 须是 课程/ 下的相对位置（最多 6 层，每层是中文、字母、数字或 -_.()），如 高中数学/必修1/3.2-函数的基本性质/第2课时/课堂课件")
    if parts[-1].endswith(".src"):
        raise ThemeError("path 不能以 .src 结尾（那是源文件的名字）")
    return PurePosixPath(COURSE_ROOT, *parts[:-1], parts[-1] + ".html")


def build_file(root, source, out=None, theme_ids=None, *, text=None, overwrite=True, safe=False):
    """workspace.py theme build：读源文件（或 text：MCP 与标准输入给的源课件）、构建、写出单文件课件。
    原件根与私有根里一律不写；目标已存在时只覆盖主题库自己构建的课件，overwrite=False 时一律不覆盖。"""
    root = Path(root).resolve()
    if text is None:
        source = Path(source).resolve()
        if not source.is_file():
            raise ThemeError(f"找不到源文件 {source}")
        text, base_dir = source.read_text(encoding="utf-8"), source.parent
        if out is None:
            if not source.name.endswith(".src.html"):
                raise ThemeError("源文件不是 *.src.html 时要用 --out 指定输出文件")
            out = source.with_name(source.name[:-len(".src.html")] + ".html")
    else:
        source, base_dir = None, None
        if out is None:
            raise ThemeError("从标准输入构建时要用 --out 指定输出文件")
    if len(text.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ThemeError(f"源课件超过 {MAX_SOURCE_BYTES >> 10} KB；拆成几份课件，或去掉内嵌的大图")
    if safe:
        # 只查会进课件的部分：<body> 与 <head> 里的 <style>（<head> 的 meta、title 不照抄进课件）
        parsed = parse_source(text)
        found = active_content(parsed["body"] + "".join(parsed["styles"]))
        if found:
            raise ThemeError(f"公网 MCP 构建的课件不能带脚本、内嵌页面、事件属性或 javascript: 链接（{found}）；"
                             "互动实验请在本机或家里的局域网用 qb-local / qb-server 构建，或用命令行 workspace.py theme build")
    out = Path(out) if Path(out).is_absolute() else root / out
    out = out.resolve()
    if out.suffix.lower() not in {".html", ".htm"}:
        raise ThemeError("输出文件须是 .html")
    if source is not None and out == source:
        raise ThemeError("输出文件不能覆盖源文件")
    if any(out.is_relative_to(protected) for protected in _protected_roots(root)):
        raise ThemeError("不能写进 教学资料/ 或 私有资料/（原件只读）；新课件放在 课程/ 下")
    shown = out.relative_to(root).as_posix() if out.is_relative_to(root) else str(out)
    if out.exists():
        if not overwrite:
            raise ThemeError(f"{shown} 已经有了；要替换就传 overwrite=true（命令行去掉 --no-overwrite），想保留就换一个 path")
        if GENERATOR not in out.read_text(encoding="utf-8", errors="ignore")[:4000]:
            raise ThemeError(f"{shown} 不是主题库构建出的课件，不能覆盖；换一个 path")
    page, report = build_deck(root, text, theme_ids, inline=True, base_dir=base_dir)
    _write_atomic(out, page)
    report["out"] = shown
    return report


def read_source(root, path):
    """workspace.py theme source：取回构建出的课件里带的源文件，供修改后重新构建。"""
    root = Path(root).resolve()
    target = Path(path) if Path(path).is_absolute() else root / path
    target = target.resolve()
    if not target.is_file() or target.suffix.lower() not in {".html", ".htm"}:
        raise ThemeError(f"找不到课件 {path}")
    text = source_from_html(target.read_text(encoding="utf-8", errors="ignore"))
    if text is None:
        sibling = target.with_name(target.stem + ".src.html")
        if sibling.is_file():
            text = sibling.read_text(encoding="utf-8")
        else:
            raise ThemeError(f"{path} 里没有源文件：不是主题库构建的，或是 2026-09-28 带源文件之前构建的")
    return {"path": target.relative_to(root).as_posix() if target.is_relative_to(root) else str(target), "source": text,
            "title": parse_source(text)["title"]}


BEAMER_DIR = f"{LIBRARY}/Beamer"
PPTX_DIR = f"{LIBRARY}/PPTX"
PPTX_WORKFLOW = "agent 先独立规划教学内容，再从空白 PPTX 逐页自主设计；不套现有主题、POTX、母版或固定卡片；公式必须为可编辑的原生 OMML（m:oMath）"
DUAL_WORKFLOW = PPTX_WORKFLOW + "；默认另交同内容 LaTeX/PDF，LaTeX 可用 theme beamer 复用现有包"
OMML_COMMAND = "python3 工具/pptx_omml.py source.pptx formulas.json --out output.pptx"
BEAMER_SAMPLE_PAGES = {"cover": 1, "intro": 2, "definition": 3, "theorem": 4, "method": 15,
                       "example": 6, "exercise": 10, "pitfall": 12, "summary": 15, "homework": 16}
BEAMER_PAGE_USES = {**PAGE_USES, "theorem": "条件、结论与取等条件；证明单独一页",
                    "method": "单个方法随例题讲解；方法汇总必须后置", "example": "一页一题并留书写区，解答另页",
                    "exercise": "短题练习页留白，参考答案另页", "pitfall": "先判断与说明理由，辨析解答另页",
                    "summary": "所有相关方法与例题讲完后归纳"}


def beamer_info(root, theme_id):
    folder = Path(root) / SNAPSHOT_DIR / "Beamer" / theme_id
    sample_pages = BEAMER_SAMPLE_PAGES
    try:
        manifest = json.loads((folder / "构建清单.json").read_text(encoding="utf-8"))
        pages = manifest.get("sample_pages")
        if (isinstance(pages, dict) and pages and all(isinstance(value, int) and not isinstance(value, bool)
                and 1 <= value <= manifest.get("pages", 0) for value in pages.values())):
            sample_pages = pages
    except (OSError, ValueError, TypeError):
        pass
    return {"sample_pages": sample_pages, "pdf_url": f"/api/theme/sample?id={theme_id}&format=pdf",
            "source_url": f"/api/theme/sample?id={theme_id}&format=zip",
            "available": (folder / "main.pdf").is_file() and (folder / "source.zip").is_file(),
            "build": f"python3 workspace.py theme beamer [source.tex] --theme {theme_id} --out <输出目录>"}


def pptx_info(root, theme_id):
    folder = Path(root) / SNAPSHOT_DIR / "PPTX" / theme_id
    pages, sample_pages = None, {}
    try:
        manifest = json.loads((folder / "构建清单.json").read_text(encoding="utf-8"))
        if isinstance(manifest, dict) and isinstance(manifest.get("pages"), int) and not isinstance(manifest["pages"], bool) and manifest["pages"] > 0:
            pages = manifest["pages"]
            mapping = manifest.get("sample_pages", {})
            if isinstance(mapping, dict) and all(isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= pages for value in mapping.values()):
                sample_pages = mapping
    except (OSError, ValueError, TypeError):
        pass
    return {"pptx_url": f"/api/theme/sample?id={theme_id}&format=pptx",
            "potx_url": f"/api/theme/sample?id={theme_id}&format=potx",
            "available": (folder / "main.pptx").is_file(), "template_available": (folder / "template.potx").is_file(),
            "pages": pages, "sample_pages": sample_pages, "build": PPTX_WORKFLOW, "omml_command": OMML_COMMAND,
            "legacy_build": f"python3 workspace.py theme pptx [source.json] --theme {theme_id} --out <输出目录>"}


def guide(root, format="beamer"):
    """workspace.py theme guide：组件词表与完整示例，给只连了 MCP、没有仓库的 agent。"""
    root = Path(root)
    if format not in {"beamer", "pptx", "html"}:
        raise ThemeError("format 只能是 beamer、pptx 或 html")
    defaults = {"formats": ["pptx", "beamer", "html"], "default_format": "both", "default_outputs": ["pptx", "tex", "pdf"],
                "default_build": DUAL_WORKFLOW}
    if format == "pptx":
        return {**defaults, "format": "pptx", "components": (root / PPTX_DIR / "内容格式.md").read_text(encoding="utf-8"),
                "pages": "agent 按教学内容独立决定每页布局与页数，不受固定 JSON 页型限制。16:9 静态页；题解分页、保留书写留白，相关方法与例题讲完再总结。",
                "example": "先规划：引入问题 → 方法一及例题 → 方法二及例题 → 方法比较与总结。再从空白演示文稿按各页内容分别设计；这只是教学次序示例，不是版式模板。",
                "themes": [theme["id"] for theme in load_themes(root)],
                "themes_note": "仅提供角色素材与历史设计示例；新 PPT 不套这些主题、模板或母版",
                "page_types": [], "build": PPTX_WORKFLOW, "omml_command": OMML_COMMAND,
                "legacy_build": "仅复现旧稿：python3 workspace.py theme pptx [source.json] --theme <id|all> --out <输出目录>",
                "legacy_dual_build": "仅复现旧稿：python3 workspace.py theme slides [source.json] --format both --theme <id|all> --out <输出目录>",
                "path_rule": "本机输出独立目录，PPTX 与同内容 LaTeX/Beamer 并列保存；保留可编辑源稿、素材与公式清单",
                "rules": ["未指定课件格式默认同时交付 PPTX 与 LaTeX/PDF；明确只要 PPT/PPTX 或 LaTeX/PDF 时才生成对应单格式",
                          PPTX_WORKFLOW,
                          "PPT 公式必须包含真实 m:oMath，和 Word 同类的可编辑原生 OMML；普通文本、LaTeX 字符串、图片、text+tex 配对均不是替代",
                          "theme pptx / theme slides 仅用于明确要求的历史复现；不作为新课件的默认生成器，不强制套 JSON 页型；LaTeX 可复用现有主题包",
                          "16:9 静态页，题目和解答分开，保留书写留白，不主动添加动画、转场、GIF 或视频",
                          "先逐项讲授，再归纳总结；方法汇总和对照表放在所涉及内容讲完后",
                          "MCP 只提供规范与固定样张，不执行任意远程编译；上传成品仍须已有用户授权"]}
    if format == "beamer":
        return {**defaults, "format": "beamer", "components": (root / BEAMER_DIR / "组件.md").read_text(encoding="utf-8"),
                "pages": (root / BEAMER_DIR / "页型规范.md").read_text(encoding="utf-8"),
                "example": (root / BEAMER_DIR / "示例.tex").read_text(encoding="utf-8"),
                "template": (root / BEAMER_DIR / "beamerthemeClassroom.sty").read_text(encoding="utf-8"),
                "themes": [theme["id"] for theme in load_themes(root)],
                "page_types": [{"type": page, "name": name, "use": BEAMER_PAGE_USES[page], "hue": PAGE_HUES[page]} for page, name in PAGE_TYPES.items()],
                "path_rule": "本机输出独立目录，发布 PDF 放 课程/ 或经 material_upload 上传；源码和图片一起保留",
                "rules": ["默认同时交付 16:9 静态 PPTX 与 LaTeX/Beamer PDF，题目和解答分独立页，保留纯色书写留白，不用动画或隐藏答案",
                          "format=beamer 是向后兼容的资料查询默认值，不表示只交 PDF；默认另做由 agent 从空白文稿逐页自主设计的 PPTX，公式用原生 OMML",
                          "PPT 制作规范用 format=pptx 查询，不套现有 PPT 模板；LaTeX/PDF 可用本格式与 theme beamer 复用主题包",
                          "普通课件/PPT/课堂演示或生动的主题不表示要动画，不主动附送 generative_ui HTML 小组件、动画网页、GIF 或视频；仅本次明确要求动画时例外",
                          "先逐项讲授，再归纳总结；方法汇总和对照表放在所涉及内容讲完后",
                          "源文件为完整 ctexbeamer + usetheme{Classroom}，按组件词表写内容；既有素材、主题配色自动打包",
                          "只在本机编译可信 TeX，检查日志和逐页图；MCP 不执行任意用户 TeX；上传 PDF 仍须用户授权",
                          "仅明确要求 HTML 时使用 format=html 取旧指南，并调用 HTML 专用 theme_build/theme_source"]}
    guide_path = root / PAGE_GUIDE
    return {**defaults, "format": "html", "components": (root / f"{LIBRARY}/组件.md").read_text(encoding="utf-8"),
            "pages": guide_path.read_text(encoding="utf-8") if guide_path.is_file() else "",
            "page_types": [{"type": page, "name": name, "use": PAGE_USES[page], "hue": PAGE_HUES[page]} for page, name in PAGE_TYPES.items()],
            "example": (root / SAMPLE).read_text(encoding="utf-8"),
            "themes": [theme["id"] for theme in load_themes(root)],
            "path_rule": "path 写 课程/ 下的位置，如 高中数学/必修1/3.2-函数的基本性质/第2课时/课堂课件（不写扩展名）",
            "rules": ["每页先定页型：除封面外每个 <section class=\"slide\"> 写 data-page（intro 引入、definition 定义、theorem 定理、method 方法、"
                      "example 例题、exercise 练习、pitfall 易错辨析、summary 小结、homework 作业），照 pages（页型规范）里这一页型的写法；"
                      "胶囊、编号、图标、叫法和角色贴画由主题自动给，不要自己写“例 1”“一、概念”",
                      "源课件只写内容：不写翻页脚本、不引网络资源、不贴 base64 图片；贴画用 data-sticker，图形用内联 SVG",
                      "解答只来自题库 solution 或教材原文，没有就写“原书未给出”；题目 ID 先 bank_validate，写在 HTML 注释里，不上页面",
                      "一页一个核心问题，内容多就拆页；主体文字不缩小；页面只写给学生看的内容，不写设计说明",
                      "构建报告里 external_refs 必须是 0、contrast 全为 true、untyped 为空；构建后交给教师复核（状态未复核）"]}


def sample_html(root, theme_id):
    """工作台“下载示例课件”：用示例源文件按一套主题构建单文件课件。"""
    root = Path(root)
    themes = {theme["id"]: theme for theme in load_themes(root)}
    if theme_id not in themes:
        raise ThemeError("没有这套主题")
    page, _ = build_deck(root, (root / SAMPLE).read_text(encoding="utf-8"), [theme_id], inline=True, base_dir=(root / SAMPLE).parent)
    return page.encode("utf-8"), f"主题示例-{themes[theme_id]['name']}.html"


# ---------------- 提示词 ----------------
def prompt_sections(root):
    """提示词.md 按 “## <主题 id> · 名称” 分节；“## 通用要求” 放在 common。"""
    path = Path(root) / PROMPTS
    if not path.is_file():
        return {}
    sections, key, lines = {}, None, []
    for line in path.read_text(encoding="utf-8").splitlines():
        heading = re.match(r"^##\s+(.+?)\s*$", line)
        if heading:
            if key:
                sections[key] = "\n".join(lines).strip()
            label = heading.group(1)
            ident = re.match(r"^([a-z][a-z0-9-]*)\b", label)
            key = ident.group(1) if ident else ("common" if "通用" in label else None)
            lines = []
        elif key:
            lines.append(line)
    if key:
        sections[key] = "\n".join(lines).strip()
    return sections


# ---------------- 查看与检查 ----------------
def _catalog_titles(root):
    try:
        catalog = json.loads((Path(root) / "工作台/catalog.json").read_text(encoding="utf-8"))
        return {item["path"]: item.get("title") for item in catalog.get("items", [])}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def theme_summary(theme, assets, titles=None, root=None):
    titles = titles or {}
    set_info = assets.get(theme.get("stickers") or "", {})
    items = [row for row in set_info.get("items", []) if row["ok"]]
    names = {row["key"]: row["name"] for row in items}
    pages = [{"type": page, "name": label, "icon": (theme.get("pages") or {}).get(page, {}).get("icon", ""),
              "flavor": (theme.get("pages") or {}).get(page, {}).get("flavor", ""),
              "stickers": [{"key": key, "name": names[key]} for key in (theme.get("pages") or {}).get(page, {}).get("stickers", []) if key in names]}
             for page, label in PAGE_TYPES.items()]
    return {"id": theme["id"], "name": theme["name"], "original_name": theme.get("original_name", ""), "order": theme.get("order", 99),
            "mode": theme["mode"], "summary": theme["summary"], "suits": theme.get("suits", []), "stickers": theme.get("stickers"),
            "pages": pages, "skin": bool(theme.get("skin")),
            "sticker_count": sum(1 for row in items if row["kind"] == "sticker"),
            "has_banner": any(row["kind"] == "banner" for row in items), "has_wallpaper": any(row["kind"] == "wallpaper" for row in items),
            "launch": bool(theme.get("launch")),
            "swatches": [{"token": token, "label": label, "value": theme["tokens"].get(token)} for token, label in SWATCHES],
            "sources": [{"path": path, "title": titles.get(path) or PurePosixPath(path).stem,
                         "exists": bool(root) and (Path(root) / path).is_file(), "catalog": path in titles} for path in theme.get("sources", [])],
            "status": theme.get("status", "未复核"), "format": "beamer",
            "formats": ["pptx", "beamer", "html"], "default_format": "both", "default_outputs": ["pptx", "tex", "pdf"],
            "default_build": DUAL_WORKFLOW,
            "beamer": beamer_info(root, theme["id"]) if root else {"sample_pages": BEAMER_SAMPLE_PAGES},
            "pptx": pptx_info(root, theme["id"]) if root else {"available": False}}


def list_themes(root):
    root = Path(root)
    themes, assets, titles = load_themes(root), load_assets(root), _catalog_titles(root)
    latex, _ = load_latex_themes(root)
    return {"themes": [theme_summary(theme, assets, titles, root) for theme in themes],
            "asset_sets": [{"id": info["id"], "name": info["name"], "folder": info["folder"],
                            "items": [{"key": row["key"], "name": row["name"], "kind": row["kind"], "ok": row["ok"]} for row in info["items"]]}
                           for info in assets.values()],
            "page_types": [{"type": page, "name": name, "use": BEAMER_PAGE_USES[page], "hue": PAGE_HUES[page]} for page, name in PAGE_TYPES.items()],
            "latex_themes": [latex_summary(theme) for theme in latex],
            "format": "beamer", "formats": ["pptx", "beamer", "html"], "default_format": "both", "default_outputs": ["pptx", "tex", "pdf"],
            "build": DUAL_WORKFLOW, "pptx_workflow": PPTX_WORKFLOW, "omml_command": OMML_COMMAND,
            "beamer_build": "python3 workspace.py theme beamer [source.tex] --theme <id|all> --out <输出目录>",
            "legacy_pptx_build": "仅复现旧稿：python3 workspace.py theme pptx [source.json] --theme <id|all> --out <输出目录>",
            "legacy_dual_build": "仅复现旧稿：python3 workspace.py theme slides [source.json] --format both --theme <id|all> --out <输出目录>",
            "html_build": "python3 workspace.py theme build <源文件.src.html> --theme <id>[,<id>…]",
            "latex_build": "python3 qb bank tex <题号…> --template <LaTeX 主题 id> --mode student|teacher [--title 标题] [--strip-origin] --out 文件.tex",
            "guide": f"{LIBRARY}/AGENTS.md", "components": f"{BEAMER_DIR}/组件.md", "pages_guide": f"{BEAMER_DIR}/页型规范.md"}


# ---------------- LaTeX 主题（选题篮导出 PDF 的版式；由 qb bank tex --template 套用） ----------------
def latex_problems(meta, template, folder):
    """一套 LaTeX 主题的问题：theme.json 字段与 template.tex 占位符。"""
    name = f"{LATEX_DIR}/{folder}"
    problems = []
    if not isinstance(meta, dict):
        return [f"{name}/theme.json：内容必须是一个对象"]
    unknown = set(meta) - LATEX_FIELDS
    if unknown:
        problems.append(f"{name}/theme.json：未知字段 {'、'.join(sorted(unknown))}")
    if meta.get("id") != folder or not THEME_ID.fullmatch(str(meta.get("id", ""))):
        problems.append(f"{name}/theme.json：id 须与文件夹名一致，且是小写英文短名")
    for field in ("name", "summary", "default_title"):
        if not isinstance(meta.get(field), str) or not meta[field].strip():
            problems.append(f"{name}/theme.json：缺少 {field}")
    if isinstance(meta.get("default_title"), str) and len(meta["default_title"]) > 30:
        problems.append(f"{name}/theme.json：default_title 太长")
    if not isinstance(meta.get("suits", []), list) or not all(isinstance(item, str) for item in meta.get("suits", [])):
        problems.append(f"{name}/theme.json：suits 须为文字列表")
    if not isinstance(meta.get("group_by_type", False), bool):
        problems.append(f"{name}/theme.json：group_by_type 须为 true 或 false")
    space = meta.get("space_cm", {})
    if not isinstance(space, dict) or not all(isinstance(k, str) and isinstance(v, (int, float)) and 0 <= v <= 20 for k, v in space.items()):
        problems.append(f"{name}/theme.json：space_cm 须为 {{题型: 厘米}}")
    sample = meta.get("sample", [])
    if not isinstance(sample, list) or not sample or len(sample) > 12 or not all(isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:()\-]{0,80}", i) for i in sample):
        problems.append(f"{name}/theme.json：sample 须为 1–12 个题库 ID（样张用）")
    if meta.get("sample_subtitle") is not None and (not isinstance(meta["sample_subtitle"], str) or len(meta["sample_subtitle"]) > 60):
        problems.append(f"{name}/theme.json：sample_subtitle 须为不超过 60 字的文字")
    layout = meta.get("layout", {})
    if not isinstance(layout, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in layout.items()):
        problems.append(f"{name}/theme.json：layout 须为 {{项目: 说明}}")
    assets = meta.get("assets", [])
    if (not isinstance(assets, list) or len(assets) > 8
            or not all(isinstance(ref, str) and LATEX_ASSET.fullmatch(ref) for ref in assets)
            or len(set(assets)) != len(assets)):
        problems.append(f"{name}/theme.json：assets 须为至多 8 个不重复的安全 .cls/.sty 文件名")
    if template is None:
        problems.append(f"{name}：缺少 template.tex")
    else:
        missing = [mark for mark in LATEX_PLACEHOLDERS if mark not in template]
        if missing:
            problems.append(f"{name}/template.tex：缺少占位符 {'、'.join(missing)}")
        if re.search(r"\\(?:write18|immediate\s*\\write|openout|openin|input|include|read)\b", template):
            problems.append(f"{name}/template.tex：不能读写其他文件或调用外部命令")
    return problems


def latex_asset_paths(folder, meta):
    """声明的类/样式文件只从主题目录读取，不接受链接到主题之外的文件。"""
    folder = Path(folder).resolve()
    sources = {}
    for ref in meta.get("assets", []):
        if not isinstance(ref, str) or not LATEX_ASSET.fullmatch(ref):
            raise ThemeError("主题依赖须为安全的 .cls/.sty 文件名")
        source = (folder / ref).resolve()
        if not source.is_relative_to(folder) or not source.is_file():
            raise ThemeError(f"主题依赖缺失或越界：{ref}")
        sources[ref] = source
    return sources


def load_latex_themes(root):
    """LaTeX/<id>/：(按 order 排好的主题列表, 问题列表)；没有这个目录就是空的。"""
    directory = Path(root) / LATEX_DIR
    themes, problems = [], []
    if not directory.is_dir():
        return themes, problems
    if not directory.resolve().is_relative_to(Path(root).resolve()):
        return [], [f"{LATEX_DIR}：主题目录越界"]
    for folder in sorted(path for path in directory.iterdir() if path.is_dir() and not path.name.startswith(".")):
        if not folder.resolve().is_relative_to(directory.resolve()):
            problems.append(f"{LATEX_DIR}/{folder.name}：主题目录越界")
            continue
        try:
            meta = _read_json(folder / "theme.json")
        except ThemeError as exc:
            problems.append(str(exc))
            continue
        template_path = folder / "template.tex"
        template = template_path.read_text(encoding="utf-8") if template_path.is_file() else None
        found = latex_problems(meta, template, folder.name)
        if not found:
            try:
                latex_asset_paths(folder, meta)
            except (OSError, ThemeError) as exc:
                found.append(f"{LATEX_DIR}/{folder.name}：{exc}")
        if found:
            problems.extend(found)
            continue
        themes.append({**meta, "template_sha": hashlib.sha256(template.encode("utf-8")).hexdigest()[:12]})
    return sorted(themes, key=lambda item: (item.get("order", 99), item["id"])), problems


def latex_summary(theme):
    return {key: theme.get(key) for key in ("id", "name", "order", "summary", "suits", "default_title", "group_by_type", "layout", "sample", "sample_subtitle", "template_sha", "assets")} \
        | {"status": theme.get("status", "未复核")}


def show_theme(root, theme_id, *, css=False, format="beamer"):
    root = Path(root)
    if format not in {"beamer", "pptx", "html"}:
        raise ThemeError("format 只能是 beamer、pptx 或 html")
    themes = {theme["id"]: theme for theme in load_themes(root)}
    if theme_id not in themes:
        raise ThemeError(f"没有主题 {theme_id}；可用：{'、'.join(themes)}")
    theme = themes[theme_id]
    assets = load_assets(root)
    data = {**theme_summary(theme, assets, _catalog_titles(root), root), "tokens": theme["tokens"], "adjusted": theme.get("adjusted", {}),
            "derived": theme.get("derived", []), "origin": theme.get("origin", ""), "contrast": contrast_report(theme["tokens"]),
            "assets": [{k: row[k] for k in ("key", "name", "kind", "origin", "path", "width", "height", "bytes", "ok", "problem")}
                       for row in assets.get(theme.get("stickers") or "", {}).get("items", [])],
            "rights": assets.get(theme.get("stickers") or "", {}).get("rights", ""),
            "prompts": prompt_sections(root).get(theme_id, ""),
            "build": f"python3 workspace.py theme build <源文件.src.html> --theme {theme_id}",
            "guide": f"{LIBRARY}/AGENTS.md", "components": f"{LIBRARY}/组件.md"}
    data["format"] = format
    if format == "beamer":
        import workspace_beamer
        try:
            config, roles = workspace_beamer._config(theme, [row for row in assets.get(theme.get("stickers"), {}).get("items", []) if row["ok"]])
        except ThemeError as exc:
            config, roles = None, {}
            data["beamer"]["errors"] = [str(exc)]
        data.update({"build": data["beamer"]["build"], "components": f"{BEAMER_DIR}/组件.md",
                     "config_tex": config, "roles": roles, "format_note": "源码包自带图片；使用本机 XeLaTeX 编译，theme_build 只兼容 HTML"})
    elif format == "pptx":
        data.update({"build": data["pptx"]["build"], "components": f"{PPTX_DIR}/内容格式.md",
                     "format_note": "下载仅为设计示例或历史模板；新 PPT 由 agent 从空白文稿逐页自主设计、公式用原生 OMML；LaTeX 可复用主题包，默认两种都交"})
    if css:
        kit_css, kit_js, version = kit_files(root)
        data.update({"kit": version, "css": kit_css + "\n" + theme_css(theme), "js": kit_js})
    return data


def sample_beamer(root, theme_id, format="pdf"):
    """只下载可信预构建文件；HTTP/MCP 请求绝不触发 TeX 编译。"""
    if format not in {"pdf", "zip"}:
        raise ThemeError("样张 format 只能是 pdf、zip、pptx、potx 或显式 html")
    return _sample_file(root, theme_id, format)


def sample_pptx(root, theme_id, format="pptx"):
    """只下载预构建的 PPTX/POTX，不在服务器运行用户内容。"""
    if format not in {"pptx", "potx"}:
        raise ThemeError("PPT 样张 format 只能是 pptx 或 potx")
    return _sample_file(root, theme_id, format)


def _sample_file(root, theme_id, format):
    root = Path(root).resolve()
    themes = {theme["id"]: theme for theme in load_themes(root)}
    if theme_id not in themes:
        raise ThemeError("没有这套主题")
    kind, filename, label = {"pdf": ("Beamer", "main.pdf", "静态课件样张.pdf"),
                             "zip": ("Beamer", "source.zip", "LaTeX源码包.zip"),
                             "pptx": ("PPTX", "main.pptx", "PPT样张.pptx"),
                             "potx": ("PPTX", "template.potx", "PPT模板.potx")}[format]
    folder = root / SNAPSHOT_DIR / kind / theme_id
    path, manifest = folder / filename, folder / "构建清单.json"
    if path.resolve() != path or manifest.resolve() != manifest:
        raise ThemeError(f"{kind} 样张路径不能含符号链接")
    if not path.is_file() or not manifest.is_file():
        raise ThemeError(f"这套主题的 {kind} 样张尚未构建，请先在本机构建并同步")
    info = _read_json(manifest)
    payload = path.read_bytes()
    if (not isinstance(info, dict) or info.get("schema") != f"classroom-{kind.lower()}/v1"
            or info.get("theme") != theme_id or (kind == "Beamer" and not info.get("compiled"))
            or not isinstance(info.get("files"), dict)
            or info["files"].get(filename) != hashlib.sha256(payload).hexdigest()):
        raise ThemeError(f"{kind} 样张与构建清单不一致，请重新构建并同步")
    return payload, f"{themes[theme_id]['name']}-{label}"


def check(root):
    """主题、对比度、贴画文件与示例构建；任何一项不过都算失败。"""
    root = Path(root)
    problems, warnings = [], []
    try:
        themes = load_themes(root)
    except ThemeError as exc:
        return {"ok": False, "errors": [str(exc)], "warnings": []}
    try:
        assets = load_assets(root)
    except ThemeError as exc:
        return {"ok": False, "errors": [str(exc)], "warnings": []}
    for theme in themes:
        report = contrast_report(theme["tokens"])
        for item in report["checks"]:
            if not item["ok"]:
                problems.append(f"{theme['id']}：{item['label']} 对比度 {item['ratio']}:1，低于 {MIN_CONTRAST}:1")
        missing = [path for path in theme.get("sources", []) if not (root / path).is_file()]
        if missing:
            warnings.append(f"{theme['id']}：{len(missing)} 份来源课件本机没有")
        if theme.get("stickers") and theme["stickers"] not in assets:
            warnings.append(f"{theme['id']}：贴画集 {theme['stickers']} 还没有文件夹或清单")
        # 角色贴画找不到时课件退回通用轮换，不算错，但要提醒（多半是键写错了或图还没放进来）
        listed = {row["key"] for row in assets.get(theme.get("stickers") or "", {}).get("items", [])}
        missing_roles = sorted({key for config in (theme.get("pages") or {}).values() for key in config.get("stickers", []) if key not in listed})
        if missing_roles and theme.get("stickers") in assets:
            warnings.append(f"{theme['id']}：页型角色贴画 {'、'.join(missing_roles)} 不在贴画集 {theme['stickers']} 里")
    sample_pages = slide_pages(parse_source((root / SAMPLE).read_text(encoding="utf-8"))["body"]) if (root / SAMPLE).is_file() else []
    uncovered = [name for page, name in PAGE_TYPES.items() if not any(row["page"] == page for row in sample_pages)]
    if uncovered:
        problems.append(f"示例课件缺少这些页型：{'、'.join(uncovered)}（示例要覆盖全部页型，工作台主题页靠它展示）")
    latex, latex_found = load_latex_themes(root)
    problems.extend(latex_found)
    for info in assets.values():
        for item in info["items"]:
            if not item["ok"]:
                (problems if item["origin"] == "added" or item.get("path") else warnings).append(f"{info['id']}/{item['key']}：{item['problem']}")
    samples = {}
    try:
        for theme in themes:
            _, report = build_deck(root, (root / SAMPLE).read_text(encoding="utf-8"), [theme["id"]], inline=True, base_dir=(root / SAMPLE).parent)
            samples[theme["id"]] = {"bytes": report["bytes"], "external_refs": report["external_refs"], "assets": len(report["assets"])}
            if report["external_refs"]:
                problems.append(f"{theme['id']}：示例课件有 {report['external_refs']} 处网络引用")
    except (OSError, ThemeError) as exc:
        problems.append(f"示例构建失败：{exc}")
    return {"ok": not problems, "errors": problems, "warnings": warnings, "themes": len(themes), "latex_themes": len(latex),
            "assets": sum(1 for info in assets.values() for item in info["items"] if item["ok"]), "samples": samples}


# ---------------- 工作台快照 ----------------
def servable(relative):
    """工作台静态服务放行 主题库/贴画/<集>/<键>.<位图>（不含 SVG 与其他文件）。"""
    parts = PurePosixPath(relative).parts
    return (len(parts) == 4 and "/".join(parts[:2]) == ASSET_DIR and ASSET_KEY.fullmatch(parts[2]) is not None
            and PurePosixPath(parts[3]).suffix.lower() in IMAGE_TYPES and ASSET_KEY.fullmatch(PurePosixPath(parts[3]).stem.lower()) is not None)


def build_snapshot(root):
    """workspace.py index 调用：先按清单抽回缺的贴画，再写 工作台/主题/目录.json 与 预览.html（全部主题、可切换）。"""
    root = Path(root)
    extracted = extract_assets(root)
    themes, assets, titles = load_themes(root), load_assets(root), _catalog_titles(root)
    prompts = prompt_sections(root)
    _, _, version = kit_files(root)
    rows = []
    for theme in themes:
        row = theme_summary(theme, assets, titles, root)
        row.update({"tokens": theme["tokens"], "adjusted": theme.get("adjusted", {}), "derived": theme.get("derived", []),
                    "origin": theme.get("origin", ""), "contrast": contrast_report(theme["tokens"]), "prompts": prompts.get(theme["id"], "")})
        rows.append(row)
    sets = []
    for info in assets.values():
        sets.append({"id": info["id"], "name": info["name"], "rights": info["rights"], "folder": info["folder"],
                     "items": [{k: item[k] for k in ("key", "name", "kind", "origin", "width", "height", "bytes", "format", "ok", "problem")}
                               | {"url": ("../../" + item["path"]) if item["ok"] and item.get("path") else None} for item in info["items"]]})
    sample_text = (root / SAMPLE).read_text(encoding="utf-8")
    latex, _ = load_latex_themes(root)
    snapshot = {"schema": SNAPSHOT_SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "kit": version, "themes": rows, "asset_sets": sets, "prompts_common": prompts.get("common", ""),
                "page_types": [{"type": page, "name": name, "use": BEAMER_PAGE_USES[page], "hue": PAGE_HUES[page]} for page, name in PAGE_TYPES.items()],
                "sample_pages": slide_pages(parse_source(sample_text)["body"]), "pages_guide": f"{BEAMER_DIR}/页型规范.md",
                "format": "beamer", "formats": ["pptx", "beamer", "html"], "default_format": "both", "default_outputs": ["pptx", "tex", "pdf"],
                "beamer": {"sample_pages": BEAMER_SAMPLE_PAGES},
                "latex": [latex_summary(theme) for theme in latex],
                "preview": "预览.html", "library": LIBRARY}
    page, report = build_deck(root, sample_text, [theme["id"] for theme in themes], inline=False,
                              asset_href=lambda path: "../../" + path, katex_href="../vendor/katex")
    output = root / SNAPSHOT_DIR
    _write_atomic(output / "预览.html", page)
    _write_atomic(output / "目录.json", json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")) + "\n")
    return {"ok": extracted["ok"], "themes": len(rows), "latex_themes": len(latex), "assets": sum(1 for s in sets for i in s["items"] if i["ok"]),
            "extracted": len(extracted["written"]), "extract_failed": extracted["failed"][:5], "preview_bytes": report["bytes"]}


# ---------------- 命令行（workspace.py theme …） ----------------
def add_parser(commands):
    theme = commands.add_parser("theme", help="课件主题库：列出、查看、构建课件、抽回贴画、检查（一行 JSON）")
    actions = theme.add_subparsers(dest="theme_command", required=True)
    actions.add_parser("list", help="全部主题与贴画集")
    show = actions.add_parser("show", help="一套主题的令牌、对比度、贴画与构建命令")
    show.add_argument("id")
    show.add_argument("--format", choices=("beamer", "pptx", "html"), default="beamer")
    show.add_argument("--css", action="store_true", help="附上课件骨架与该主题的 CSS、deck.js（给不能跑命令的客户端）")
    build = actions.add_parser("build", help="把源课件（*.src.html，或 - 表示从标准输入读）构建成单文件离线课件")
    build.add_argument("source")
    build.add_argument("--theme", help="主题 id，逗号分隔，第一个为默认；不给就用源文件 <meta name=\"deck:theme\"> 或第一套主题")
    build.add_argument("--out", "-o", help="输出 .html（相对仓库根或绝对路径）；默认把 X.src.html 写成同目录的 X.html")
    build.add_argument("--no-overwrite", action="store_true", help="输出文件已存在就报错（默认会替换主题库自己构建的课件）")
    build.add_argument("--catalog", action="store_true", help="写完后把这份课件加进资料目录，工作台里立刻能看到")
    build.add_argument("--safe", action="store_true", help="拒绝脚本、内嵌页面、事件属性与 javascript: 链接（公网 MCP 构建用）")
    source = actions.add_parser("source", help="取回构建出的课件里带的源文件（改完再 build）")
    source.add_argument("path")
    guide_parser = actions.add_parser("guide", help="默认查询 Beamer 兼容资料；生成课件默认 PPTX 与 LaTeX 双格式")
    guide_parser.add_argument("--format", choices=("beamer", "pptx", "html"), default="beamer")
    beamer = actions.add_parser("beamer", help="本机可信 TeX 构建静态 PDF 与自带素材的源码包")
    beamer.add_argument("source", nargs="?", help="完整 TeX；省略则使用已核对的主题示例")
    beamer.add_argument("--theme", default="bright", help="主题 ID、逗号分隔或 all")
    beamer.add_argument("--out", required=True, help="输出目录，各主题单独一层")
    beamer.add_argument("--no-compile", action="store_true", help="只生成可移植源码包，不运行编译器")
    for name, help_text in (("pptx", "历史复现兼容：按旧 JSON 构建 PPTX/POTX；新 PPT 须自主设计并用原生 OMML"),
                            ("slides", "历史复现兼容：按旧 JSON 构建双格式；非新课件默认流程")):
        parser = actions.add_parser(name, help=help_text)
        parser.add_argument("source", nargs="?", help="JSON 内容稿；省略则使用主题示例")
        parser.add_argument("--theme", default="bright", help="主题 ID、逗号分隔或 all")
        parser.add_argument("--out", required=True, help="输出目录，各格式与主题分别保存")
        if name == "slides":
            parser.add_argument("--format", choices=("both", "pptx", "beamer"), default="both")
    assets = actions.add_parser("assets", help="贴画、横幅与壁纸的状态；--extract 从原课件抽回缺的图")
    assets.add_argument("--extract", action="store_true")
    actions.add_parser("check", help="校验主题、对比度、贴画与示例构建")
    return theme


def command(root, args):
    """执行 theme 子命令，返回 (退出码, 结果字典)。"""
    action = args.theme_command
    try:
        if action == "list":
            return 0, {"ok": True, **list_themes(root)}
        if action == "show":
            return 0, {"ok": True, **show_theme(root, args.id, css=args.css, format=args.format)}
        if action == "beamer":
            import workspace_beamer
            ids = [part for part in re.split(r"[\s,，]+", args.theme) if part]
            return 0, workspace_beamer.build(root, args.out, ids, args.source, compile_pdf=not args.no_compile)
        if action in {"pptx", "slides"}:
            import workspace_pptx
            ids = [part for part in re.split(r"[\s,，]+", args.theme) if part]
            if action == "slides":
                return 0, workspace_pptx.build_slides(root, args.out, ids, args.source, format=args.format)
            return 0, workspace_pptx.build(root, args.out, ids, args.source)
        if action == "build":
            ids = [part for part in re.split(r"[\s,，]+", args.theme or "") if part] or None
            text = sys.stdin.read() if args.source == "-" else None
            return 0, {"ok": True, **build_file(root, args.source, args.out, ids, text=text, overwrite=not args.no_overwrite,
                                                safe=getattr(args, "safe", False))}
        if action == "source":
            return 0, {"ok": True, **read_source(root, args.path)}
        if action == "guide":
            return 0, {"ok": True, **guide(root, format=args.format)}
        if action == "assets":
            result = extract_assets(root) if args.extract else None
            sets = load_assets(root)
            data = {"sets": [{"id": info["id"], "name": info["name"], "folder": info["folder"],
                              "items": [{k: item[k] for k in ("key", "name", "kind", "origin", "path", "ok", "problem")} for item in info["items"]]}
                             for info in sets.values()]}
            if result is not None:
                data["extract"] = result
            return (0 if result is None or result["ok"] else 1), {"ok": result is None or result["ok"], **data}
        if action == "check":
            result = check(root)
            return (0 if result["ok"] else 1), result
    except (OSError, ThemeError) as exc:
        return 1, {"ok": False, "errors": [str(exc)]}
    return 2, {"ok": False, "errors": [f"未知子命令 {action}"]}
