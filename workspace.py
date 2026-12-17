#!/usr/bin/env python3
"""Teaching-resource catalog, Word/PPT preview conversion and the workbench server (stdlib only).

The question bank is read and written only through `qb … --json` commands; this module never imports qbank.
"""

import argparse
import base64
from collections import Counter, deque
from contextlib import contextmanager
import csv
from datetime import datetime, timedelta, timezone
import errno
import fcntl
import hashlib
import hmac
from io import BytesIO
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPException
from http.cookies import CookieError, SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import webbrowser
import zipfile
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urlsplit
from urllib.request import Request, urlopen

import workspace_search
import workspace_themes


ROOT = Path(__file__).resolve().parent
VERSION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
SCHEMA = "workspace-catalog/v2"
BANK_SCHEMA = "workspace-bank/v2"
# 题库快照多册归架：lesson_id 前缀 → 书（与 qbank.classify.BOOK_CHAPTERS 同一约定；dx=必修一、b2=必修二、xb1-3=选必一二三）。
BANK_BOOKS = [("dx", "必修第一册"), ("b2", "必修第二册"), ("xb1", "选择性必修第一册"), ("xb2", "选择性必修第二册"), ("xb3", "选择性必修第三册")]
BANK_PREFIX_BOOK = dict(BANK_BOOKS)
BANK_BOOK_PREFIX = {book: prefix for prefix, book in BANK_BOOKS}
EXAM_SCHEMA = "workbench-exam/v0.1"
PREVIEW_SCHEMA = "workspace-preview/v1"
MATERIAL_TRASH = "资料删除记录.json"
MATERIAL_LOCK = threading.RLock()
ASSET_ROOT = "教学资料/备课/.assets"
SKIP = {"scratch", "tmp", "temp", "历史归档", "历史", "备份", "旧版", "backup", "backups", "archive", "archives", "node_modules", "__pycache__"}
MANAGEMENT = {"agents", "readme", "design", "skill", "license", "changelog", "contributing", "code_of_conduct", "security"}
PRIVATE = ("私有", "学情", "考卷", "点名", "花名册", "成绩", "学生档案", "周考2分析试卷", "周考02分析试卷")
STATIC = {".html", ".htm", ".pdf", ".md", ".css", ".js", ".mjs", ".json", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".avif", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".mp4", ".webm", ".ogg", ".wav", ".docx", ".doc", ".pptx", ".ppt"}
FORMATS = {"html", "htm", "pdf", "md", "docx", "doc", "pptx", "ppt"}
WORD = {"docx", "doc"}
SLIDES = {"pptx", "ppt"}
# Word 与 PPT 原件在网页上看的是 预览/<原件>.pdf；原件本身只供下载。
OFFICE = WORD | SLIDES
# 冷数据根（服务器数据盘）：与仓库相同的相对路径，只放不常打开的 Word/PPT 原件；PDF 与预览留在仓库所在的固态盘。
# 路径只写在服务器 env 文件里；未设置时一切照旧只看仓库。
COLD_ENV = "WORKSPACE_COLD_ROOT"
# 服务器上没有 WPS：Word/PPT 预览交给只监听本机的转换服务（Gotenberg）。
CONVERTER_ENV = "WORKSPACE_CONVERTER_URL"
# 上传的资料（网页、MCP、本机脚本）：上传/<教材|综合资料>/<第N章|全册>/<类型>/<文件名>，由这三层文件夹归类，不进 Git。
# 服务器上写到冷数据根（数据盘），本机写到仓库；每天的快照见 deploy/content_snapshot.py。
UPLOAD_ROOT = "上传"
UPLOAD_MAX = 200 << 20
UPLOAD_CHUNK = 8 << 20            # 公网反代每个请求只收 16 MB（Cloudflare 每个请求 100 MB）：大文件按 8 MB 分片传
UPLOAD_STAGING = ".进行中"          # 分片上传的暂存（上传/.进行中/<编号>.part 与 .json），与目标同一块盘
UPLOAD_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
UPLOAD_BOOKLESS = "综合资料"
UPLOAD_WHOLE_BOOK = "全册"
UPLOAD_LAYOUT = ["book", "chapter", "type"]
UPLOAD_BAD_CHARS = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')
# 课程/ 与 上传/ 里的 HTML 由 agent 或上传得来：放进浏览器沙盒打开（脚本照跑，但拿不到工作台的登录与接口）。
SANDBOXED_ROOTS = ("课程", UPLOAD_ROOT)
SANDBOX_POLICY = ("sandbox allow-scripts allow-popups allow-modals allow-forms allow-downloads "
                  "allow-presentation allow-pointer-lock allow-orientation-lock")
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}
CN_DIGITS = {c: n for n, c in enumerate("一二三四五六七八九十", 1)}
CHAPTER = re.compile(r"第\s*([一二三四五六七八九十]|\d{1,2})\s*章|chapter\s*0?(\d{1,2})", re.I)
# 跨章的资料（“阶段素养测评卷[第一章~第三章]”“第一-三章期中复习”）不归到其中一章，另记所跨各章。
CHAPTER_RANGE = re.compile(r"第\s*([一二三四五六七八九十]|\d{1,2})\s*章?\s*[-－—–~～∼至到]\s*第?\s*([一二三四五六七八九十]|\d{1,2})\s*章")
SECTION = re.compile(r"(?<![\d.A-Za-z])([1-9])\.([1-9])(?:\.\d)?(?![\d])")
SECTION_RANGE = re.compile(r"(?<![\d.])([1-9])\.[1-9]\s*[-－—~～至到]\s*[1-9]\.[1-9]")
LESSON = re.compile(r"第\s*([1-9一二三四五六七八九])\s*课时")
# 00-备课内容 的课文件夹“第N课…”对应本章第 N 节（“第N课时”不算）；只用于标了 section_from_lesson_folder 的资料根。
LESSON_FOLDER = re.compile(r"^第([一二三四五六七八九十]|[1-9])课(?!时)")
# 课程/ 的节文件夹“3.2-函数的基本性质”；只用于标了 title_from_folders 的资料根，给通用文件名补标题。
SECTION_FOLDER = re.compile(r"^(\d+(?:\.\d+)+)-(.+)$")
ANSWER = re.compile(r"(?<![无不])答案|解析版")
# HTML 课件引用的本地资源（图片、样式、脚本、字体）；外链、data: 与锚点不算。
ASSET_REF = re.compile(r"""\b(?:src|href|poster|data-src)\s*=\s*["']([^"'<>]+)["']|url\(\s*["']?([^"')<>]+?)["']?\s*\)""", re.I)
EXTERNAL_REF = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|#)", re.I)
BANK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:()\-]{0,80}$")
# 2026-10-02 课时命名扩册：dx=必修一导学案（历史），b2=必修第二册，xb1/xb2/xb3=选择性必修一二三。
# cx-comprehensive is the agent-maintained cross-book label bucket.
LESSON_ID = re.compile(r"^(?:dx|b2|xb[123])-[0-9A-Za-z.\-]{1,40}$|^cx-[0-9A-Za-z.\-]{1,40}$")
# 考次名与 qb 的 safe_exam 一致；公开导出根固定为仓库下的 考试/（题图从 考试/<考次>/media/ 提供）。
EXAM_NAME = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_.-]{0,59}$")
EXAM_ITEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._()\-]{0,40}$")
EXAM_ACTIONS = ("confirm", "exclude", "reset", "star")
# 批量决定契约（qb exam decide --batch，qbank exam_pool.DECIDE_FIELDS 的白名单）；指令动作不必带题号。
EXAM_BATCH_ACTIONS = ("confirm", "exclude", "star", "reset", "add", "unadd", "reset-all", "exclude-all", "exclude-below")
EXAM_DIRECTIVES = ("exclude-all", "exclude-below")
EXAM_NO_STARS = ("reset", "unadd", "reset-all", "exclude-all", "exclude-below")
EXAM_CONFIDENCE = ("高", "中", "低")
DECISIONS_MAX = 500
REASON_MAX = 200
FEEDBACK_ID = re.compile(r"fb-[0-9a-f]{32}")
REVIEW_REVISION = re.compile(r"[0-9a-f]{64}")
FEEDBACK_STATES = ("open", "all", "awaiting_reason", "pending", "done")
# 小标签词表维护（qb classify subs）：词表条数与单条字数上限；标注保存的小标签数组同上限。
# 2026-10-02 教师决定：单探究点小标签上限 8 → 20（一章 20 来个细分考点不算多）。
SUB_ACTIONS = ("add", "remove", "rename")
SUB_MAX_COUNT = 20
SUB_MAX_LEN = 30
# 录入新题（qb exam pool-add）：题干等 LaTeX 字段上限、备注单行；题型与难度用题库既有词表。
POOL_ADD_TEXT_MAX = 40000
POOL_ADD_NOTE_MAX = 200
POOL_ADD_TYPES = ("单选题", "多选题", "填空题", "解答题", "综合题", "选择题")
POOL_ADD_DIFFICULTIES = ("基础", "中档", "较难")
EXAM_ROOT = "考试"
ZIP_MAX_FILES = 3000
ZIP_MAX_BYTES = 4 << 30
BASKET_MAX = 200


def _relative(value, *, indexing=False, assets=False):
    """Validate lexical components before pathlib can collapse dot segments."""
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise ValueError("路径必须是仓库内相对路径")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("路径含控制字符")
    parts = value.split("/")
    for number, part in enumerate(parts):
        asset_exception = assets and "/".join(parts[:number + 1]) == ASSET_ROOT
        if not part or part in {".", ".."} or (part.startswith(".") and not asset_exception):
            raise ValueError("隐藏路径或路径穿越")
        if (part.casefold() in SKIP or re.match(r"^_*archives?(?:[_-]|$)", part, re.I)
                or (indexing and part.casefold() == "assets")):
            raise ValueError("临时或归档路径")
        if any(marker in part for marker in PRIVATE):
            raise ValueError("私有资料不允许访问")
        if re.search(r"(?:secret|credential|password|token|api[_-]?key|config|配置)", part, re.I):
            raise ValueError("配置或凭据不允许访问")
    relative = PurePosixPath(value)
    if relative.stem.casefold().endswith(".backup"):
        raise ValueError("历史备份文件不属于公开教学资料")
    if relative.suffix and relative.stem.casefold() in MANAGEMENT:
        raise ValueError("管理文档不属于公开教学资料")
    return relative


def _resolve(root, relative):
    candidate = root
    for part in relative.parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError("符号链接不允许访问")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError("路径越过仓库边界")
    return resolved


def _cold_root(root):
    value = os.environ.get(COLD_ENV, "").strip()
    if not value:
        return None
    cold = Path(value).resolve()
    return None if cold == Path(root).resolve() else cold


def _material(root, relative):
    """资料原件：先找仓库，仓库里没有再找冷数据根（同样不许符号链接、不许越界）。"""
    try:
        return _resolve(root, relative)
    except FileNotFoundError:
        cold = _cold_root(root)
        if cold is None:
            raise
        return _resolve(cold, relative)


def load_config(root=ROOT):
    root = Path(root).resolve()
    config = json.loads((root / "工作区.json").read_text(encoding="utf-8"))
    if config.get("schema") != "workspace-config/v2" or not isinstance(config.get("sources"), list):
        raise ValueError("工作区.json 格式无效")
    if not config["sources"]:
        raise ValueError("工作区.json 缺少资料根")
    books = {book["id"] for book in config.get("books", [])}
    types = [rule["type"] for rule in config.get("types", [])]
    for rule in config.get("types", []):
        if not rule.get("type") or not (rule.get("match") or rule.get("formats")):
            raise ValueError("类型规则需要 type 与 match 或 formats")
        if rule.get("match"):
            re.compile(rule["match"])
    seen_subtypes = set()
    for group in config.get("subtypes", []):
        order, default = group.get("order"), group.get("default")
        if group.get("type") not in types or group["type"] in seen_subtypes:
            raise ValueError("细类需要 types 中声明过的类型，且每类只写一组")
        seen_subtypes.add(group["type"])
        if not isinstance(order, list) or not order or len(set(order)) != len(order) or not all(isinstance(kind, str) and kind for kind in order):
            raise ValueError(f"细类 order 必须是不重复的名称列表: {group['type']}")
        if default not in order:
            raise ValueError(f"细类默认值不在 order 中: {group['type']}")
        for rule in group.get("rules", []):
            if rule.get("kind") not in order or not rule.get("match"):
                raise ValueError(f"细类规则需要 order 中的 kind 与 match: {group['type']}")
            re.compile(rule["match"])
    for source in config["sources"]:
        _relative(source["path"], indexing=True)
        if not source.get("label") or not isinstance(source.get("recursive"), bool):
            raise ValueError("资料根缺少 label 或 recursive")
        if any(not isinstance(source.get(key, False), bool) for key in ("optional", "section_from_lesson_folder", "title_from_folders")):
            raise ValueError("资料根 optional、section_from_lesson_folder、title_from_folders 必须是布尔值")
        if source.get("type") not in types:
            raise ValueError(f"资料根类型未在 types 中声明: {source['path']}")
        if source.get("book") not in (None, "auto") and source["book"] not in books:
            raise ValueError(f"资料根教材未在 books 中声明: {source['path']}")
        if not source.get("formats") or set(source["formats"]) - FORMATS:
            raise ValueError("索引仅支持 HTML、PDF、MD、Word")
        if "layout" in source and source["layout"] != UPLOAD_LAYOUT:
            raise ValueError(f"资料根 layout 只支持 {'/'.join(UPLOAD_LAYOUT)}（教材/章/类型三层文件夹）: {source['path']}")
    if any(value != ASSET_ROOT for value in config.get("asset_roots", [])):
        raise ValueError("静态依赖根仅允许 " + ASSET_ROOT)
    if config.get("preview_root", "预览") != "预览":
        raise ValueError("预览根固定为 预览")
    for rule in config.get("collections", []):
        if not isinstance(rule, dict) or not rule.get("id"):
            raise ValueError("栏目规则需要 id")
        for key in ("filename_match",):
            if rule.get(key):
                re.compile(rule[key])
        for child in rule.get("any_of", []):
            if not isinstance(child, dict):
                raise ValueError("栏目 any_of 必须是对象列表")
            if child.get("filename_match"):
                re.compile(child["filename_match"])
    bank = config.get("question_bank")
    if bank is not None:
        _relative(bank["index"])
        if bank.get("book") not in books:
            raise ValueError("题库教材未在 books 中声明")
    return config


def _required(root, config):
    errors = []
    for source in config["sources"]:
        try:
            path = _resolve(root, _relative(source["path"], indexing=True))
            if not path.is_dir():
                raise ValueError("不是目录")
        except (OSError, ValueError) as exc:
            if source.get("optional") and not (root / source["path"]).exists():
                continue
            errors.append(f"资料目录缺失或不可用: {source['path']} ({exc})")
    if errors:
        raise ValueError("; ".join(errors))


def _source(relative, config, *, indexing):
    for source in config["sources"]:
        base = PurePosixPath(source["path"])
        if relative.is_relative_to(base):
            rest = relative.relative_to(base)
            if not rest.parts or (not source["recursive"] and len(rest.parts) != 1):
                continue
            if (indexing or not source["recursive"]) and relative.suffix.lower().lstrip(".") not in source["formats"]:
                continue
            return source
    return None


class _Title(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inside = False
        self.done = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "title" and not self.done:
            self.inside = True

    def handle_endtag(self, tag):
        if tag == "title" and self.inside:
            self.inside = False
            self.done = True

    def handle_data(self, data):
        if self.inside:
            self.parts.append(data)


def _number(token):
    return int(token) if token.isdigit() else CN_DIGITS.get(token)


def _display_title(stem):
    title = stem.replace("_", " ").replace("　", " ")
    title = re.sub(r"^\d{2}\s+", "", title)
    title = re.sub(r"\s\d{2}\s(?=第)", " ", title)
    return " ".join(title.split())


def _folder_title(title, folders):
    """课程/ 按“节号-节名/第N课时/通用文件名”存放，标题补上节与课时，如“学科哲学备课稿 3.2 函数的基本性质”。"""
    parts = []
    for folder in folders:
        match = SECTION_FOLDER.match(folder)
        if match:
            parts.append(f"{match.group(1)} {match.group(2)}")
        elif LESSON.fullmatch(folder):
            parts.append(folder)
    return " ".join([title, *parts])


def _layout_fields(folders, stem, source, config):
    """上传区三层文件夹定教材、章、类型（上传时选定，不从文件名猜）；小节、课时仍从文件名取，且须属于该章。
    文件夹不合规（直接放在 上传/ 下、教材或类型写错）时按 综合资料 / 全册 / 资料根默认类型 归类。"""
    books = {book["id"]: book for book in config.get("books", [])}
    types = {rule["type"] for rule in config.get("types", [])}
    book_id = folders[0] if folders and folders[0] in books else None
    chapters = {item["n"]: item for item in books[book_id]["chapters"]} if book_id else {}
    found = re.fullmatch(r"第([一二三四五六七八九十]|\d{1,2})章", folders[1]) if book_id and len(folders) > 1 else None
    chapter = _number(found.group(1)) if found else None
    if chapter not in chapters:
        chapter = None
    section = lesson = None
    if chapter:
        section = next((f"{match.group(1)}.{match.group(2)}" for match in SECTION.finditer(stem)
                        if int(match.group(1)) == chapter and f"{match.group(1)}.{match.group(2)}" in chapters[chapter]["sections"]), None)
        found = LESSON.search(stem)
        lesson = _number(found.group(1)) if found else None
    type_ = folders[2] if len(folders) > 2 and folders[2] in types else source["type"]
    return book_id, chapter, None, section, lesson, type_


def _classify(relative, source, config):
    """Derive book / chapter / section / lesson / type from the path; the result is recomputed by check."""
    rel = PurePosixPath(relative)
    folders = list(rel.relative_to(source["path"]).parts[:-1])
    stem, format_ = rel.stem, rel.suffix.lower().lstrip(".")
    texts = [stem, *reversed(folders)]
    books = {book["id"]: book for book in config.get("books", [])}
    book_id = source.get("book")
    if book_id == "auto":
        book_id = next((book["id"] for part in rel.parts for book in books.values() if part in book.get("aliases", [])), None)
    chapter = section = lesson = span = None
    if book_id:
        chapters = {chapter_["n"]: chapter_ for chapter_ in books[book_id]["chapters"]}
        for text in texts:
            spanned = CHAPTER_RANGE.search(text)
            first, last = (_number(spanned.group(1)), _number(spanned.group(2))) if spanned else (None, None)
            if first in chapters and last in chapters and first < last:
                span = list(range(first, last + 1))
                break
            match = CHAPTER.search(text)
            if match:
                chapter = _number(match.group(1) or match.group(2))
                break
        for text in [] if span else texts:
            spanned = SECTION_RANGE.search(text)
            if spanned:
                chapter = chapter or int(spanned.group(1))
                break
            match = SECTION.search(text)
            if match:
                section = f"{match.group(1)}.{match.group(2)}"
                break
        if chapter is None and section:
            chapter = int(section.split(".")[0])
        if chapter not in chapters:
            chapter = section = None
        elif section and (section not in chapters[chapter]["sections"] or int(section.split(".")[0]) != chapter):
            section = None
        if chapter in chapters and section is None and source.get("section_from_lesson_folder"):
            for folder in reversed(folders):
                match = LESSON_FOLDER.search(folder)
                if match and f"{chapter}.{_number(match.group(1))}" in chapters[chapter]["sections"]:
                    section = f"{chapter}.{_number(match.group(1))}"
                    break
        for text in texts:
            match = LESSON.search(text)
            if match:
                lesson = _number(match.group(1))
                break
    type_ = None
    for rule in config["types"]:
        if format_ in rule.get("formats", []):
            type_ = rule["type"]
            break
    if type_ is None and source.get("infer_type", True):
        type_ = next((rule["type"] for text in texts for rule in config["types"]
                      if rule.get("match") and re.search(rule["match"], text)), None)
    if source.get("layout"):
        book_id, chapter, span, section, lesson, type_ = _layout_fields(folders, stem, source, config)
    def collection_match(rule):
        def matches(part):
            labels = part.get("source_labels")
            if labels and source["label"] not in labels:
                return False
            excluded = part.get("exclude_source_labels", [])
            if source["label"] in excluded:
                return False
            pattern = part.get("filename_match")
            return not pattern or bool(re.search(pattern, stem))
        choices = rule.get("any_of")
        return any(matches(part) for part in choices) if choices else matches(rule)

    collections = [rule["id"] for rule in config.get("collections", []) if collection_match(rule)]
    type_ = type_ or source["type"]
    # 细类（课型等）：文件名优先、再由近到远看文件夹，按规则顺序取第一个命中；都不命中取默认值。
    group = next((group for group in config.get("subtypes", []) if group["type"] == type_), None)
    subtype = None
    if group:
        subtype = next((rule["kind"] for text in texts for rule in group.get("rules", []) if re.search(rule["match"], text)), group["default"])
    return {"book": book_id, "chapter": chapter, "chapters": span, "section": section, "lesson": lesson,
            "type": type_, "subtype": subtype, "answer": bool(ANSWER.search(stem)),
            "shelf": source["label"], "folder": " / ".join(folders), "collections": list(dict.fromkeys(collections))}


def _preview_relative(relative):
    return PurePosixPath("预览") / (str(relative) + ".pdf")


def _manifest_path(root):
    return root / "预览" / "清单.json"


def load_manifest(root=ROOT):
    path = _manifest_path(Path(root))
    if not path.exists():
        return {"schema": PREVIEW_SCHEMA, "items": {}}
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        raise ValueError("预览/清单.json 无法解析；删除该文件后重新运行 convert") from None
    if not isinstance(manifest, dict) or manifest.get("schema") != PREVIEW_SCHEMA or not isinstance(manifest.get("items"), dict):
        raise ValueError("预览/清单.json 格式无效")
    return manifest


def _fresh(root, relative, info, manifest):
    entry = manifest["items"].get(relative)
    # 同步到服务器（rsync）只保证秒级修改时间，按秒比较；大小仍须完全一致。
    if (not entry or not entry.get("ok") or entry.get("size") != info.st_size
            or entry.get("mtime_ns", -1) // 10**9 != info.st_mtime_ns // 10**9):
        return False
    try:
        target = _resolve(root, _preview_relative(relative))
        return stat.S_ISREG(target.stat().st_mode)
    except (OSError, ValueError):
        return False


def _local_refs(text, base):
    for match in ASSET_REF.finditer(text):
        ref = (match.group(1) or match.group(2) or "").strip()
        if not ref or EXTERNAL_REF.match(ref):
            continue
        path = unquote(urlsplit(ref).path)
        if not path or path.startswith("/"):
            continue
        target = posixpath.normpath(posixpath.join(base, path))
        if target != ".." and not target.startswith("../"):
            yield target


def _html_assets(root, config, relative, text):
    """课件实际引用且可被服务的本地资源（含 CSS 里再引用的字体/图片一层），供离线打包下载。"""
    found = set()
    queue = list(_local_refs(text, str(PurePosixPath(relative).parent)))
    while queue:
        target = queue.pop()
        if target in found:
            continue
        try:
            rel = _relative(target, assets=True)
            if rel.suffix.lower() in {".html", ".htm"}:
                continue
            path = _servable(root, config, rel, check_deleted_assets=False)
        except (OSError, ValueError):
            continue
        found.add(rel.as_posix())
        if rel.suffix.lower() == ".css" and path.stat().st_size <= 4 << 20:
            queue.extend(_local_refs(path.read_text(encoding="utf-8", errors="replace"), str(rel.parent)))
    return sorted(found)


def _item(root, path, relative, source, config, manifest):
    format_ = path.suffix.lower().lstrip(".")
    title = _display_title(path.stem)
    if source.get("title_from_folders"):
        title = _folder_title(title, PurePosixPath(relative).relative_to(source["path"]).parts[:-1])
    assets = None
    if format_ in {"html", "htm"}:
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
        parser = _Title()
        parser.feed(text[:131072])
        html_title = " ".join("".join(parser.parts).split())
        if html_title and "�" not in html_title and html_title.casefold() not in {"document", "untitled", "index"}:
            title = html_title
        assets = _html_assets(root, config, relative, text)
    info = path.stat()
    href = "../" + quote(relative, safe="/")
    preview, preview_href = {"html": "html", "htm": "html", "pdf": "pdf", "md": "md"}.get(format_), href
    if format_ in OFFICE:
        fresh = _fresh(root, relative, info, manifest)
        preview = "pdf" if fresh else None
        preview_href = "../" + quote(str(_preview_relative(relative)), safe="/") if fresh else None
    item = {
        "id": hashlib.sha256(relative.encode("utf-8")).hexdigest()[:16],
        "title": title, "format": format_, "path": relative, "href": href,
        "preview": preview, "preview_href": preview_href,
        **_classify(relative, source, config),
        "size": info.st_size, "modified": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(timespec="seconds"),
        "status": "未复核",
    }
    # 只有跨章的资料记 chapters；check 重算时缺这一项即为 None。
    if item["chapters"] is None:
        del item["chapters"]
    if assets:
        item["assets"] = assets
    return item


def _write_atomic(directory, name, content):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
    try:
        temporary.replace(directory / name)
    finally:
        temporary.unlink(missing_ok=True)


def _deletion_revision(root, relative):
    try:
        return hashlib.sha256(_resolve(Path(root), PurePosixPath(relative)).read_bytes()).hexdigest()
    except FileNotFoundError:
        return ""


def _material_trash(root, config=None):
    """只保存公开资料的删除标记；原件、预览与依赖仍留在原处。无效记录拒绝读取。"""
    root = Path(root)
    try:
        path = _resolve(root, PurePosixPath(MATERIAL_TRASH))
    except FileNotFoundError:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("items"), list):
        raise ValueError("资料删除记录.json 格式无效")
    config = config or load_config(root)
    items = {}
    for item in data["items"]:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            raise ValueError("资料删除记录缺少公开路径或标题")
        relative = _relative(item.get("path"), indexing=True)
        if not _source(relative, config, indexing=True) or str(relative) in items:
            raise ValueError("资料删除记录路径不在公开白名单或重复")
        assets = item.get("assets", [])
        if not isinstance(assets, list):
            raise ValueError("资料删除记录依赖清单无效")
        for asset in assets:
            rel = _relative(asset, assets=True)
            if not (_source(rel, config, indexing=False)
                    or any(rel.is_relative_to(PurePosixPath(base)) for base in config.get("asset_roots", []))):
                raise ValueError("资料删除记录依赖不在公开白名单")
        items[str(relative)] = {"path": str(relative), "title": item["title"], "assets": assets}
    return items


def _bank_deletion_file(config):
    spec = config.get("question_bank")
    return PurePosixPath(spec["index"]).parent / "删除记录.json" if spec else None


@contextmanager
def _material_delete_lock(root):
    """多线程、多个工作台服务写同一删除记录时都不能丢失另一条删除。"""
    with MATERIAL_LOCK:
        (Path(root) / "日志").mkdir(exist_ok=True)
        directory = _resolve(Path(root), PurePosixPath("日志"))
        descriptor = os.open(directory / "资料删除.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)


def _output_dir(root):
    output = root / "工作台"
    output.mkdir(exist_ok=True)
    if output.is_symlink():
        raise ValueError("工作台不允许是符号链接")
    return output


def _books_meta(config):
    return [{"id": book["id"], "chapters": [{"n": chapter["n"], "title": chapter["title"],
                                             "sections": [[key, value] for key, value in chapter["sections"].items()]}
                                            for chapter in book["chapters"]]} for book in config.get("books", [])]


def _walk(root, config):
    """仓库与冷数据根里的资料；同一相对路径两边都有时以仓库为准。"""
    seen = set(_material_trash(root, config))
    bases = [root] + [cold for cold in [_cold_root(root)] if cold is not None]
    for base in bases:
        for source in config["sources"]:
            for directory, dirs, files in os.walk(base / source["path"], followlinks=False):
                for name in list(dirs):
                    try:
                        _resolve(base, _relative((Path(directory) / name).relative_to(base).as_posix(), indexing=True))
                    except (OSError, ValueError):
                        dirs.remove(name)
                dirs.sort()
                if not source["recursive"]:
                    dirs.clear()
                for name in sorted(files):
                    if name.startswith("~$"):  # Office 打开文件时留下的锁文件
                        continue
                    if name.endswith(".src.html"):  # 课件源文件，构建出的同名 .html 才是资料
                        continue
                    relative = (Path(directory) / name).relative_to(base).as_posix()
                    if relative in seen:
                        continue
                    try:
                        rel = _relative(relative, indexing=True)
                        if _source(rel, config, indexing=True) is not source:
                            continue
                        path = _resolve(base, rel)
                        if stat.S_ISREG(path.stat().st_mode):
                            seen.add(relative)
                            yield relative, path, source
                    except (OSError, ValueError):
                        continue


def build_catalog(root=ROOT):
    root = Path(root).resolve()
    config = load_config(root)
    revision = _deletion_revision(root, MATERIAL_TRASH)
    _required(root, config)
    manifest = load_manifest(root)
    items = {}
    for relative, path, source in _walk(root, config):
        items[relative] = _item(root, path, relative, source, config, manifest)
    catalog = {"schema": SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "deletion_revision": revision,
               "books": _books_meta(config), "types": [rule["type"] for rule in config["types"]],
               "subtypes": {group["type"]: {"order": group["order"], "default": group["default"]} for group in config.get("subtypes", [])},
               "items": [items[key] for key in sorted(items)]}
    _write_catalog(root, catalog)
    return catalog


def _write_catalog(root, catalog):
    output = _output_dir(root)
    payload = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")) + "\n"
    _write_atomic(output, "catalog.json", payload)
    _write_atomic(output, "catalog.js", "window.WORKSPACE_CATALOG=" + payload.replace("<", "\\u003c") + ";\n")


def catalog_upsert(root, relative):
    """把刚写好的一份资料加进（或更新到）现有目录，不重扫全部来源；文件已不在时从目录里去掉（theme build --catalog 用）。

    服务器上经 SSH 或公网启动的 MCP 子进程没有 WORKSPACE_COLD_ROOT，全量重建会漏掉只在冷数据根的 Word/PPT 原件，
    所以这里只动这一条。不在资料来源里、在“已删除”里或还没有目录时不动目录，只在结果里说明原因。"""
    root = Path(root).resolve()
    config = load_config(root)
    try:
        rel = _relative(str(relative), indexing=True)
    except ValueError as exc:
        return {"updated": False, "reason": str(exc)}
    source = _source(rel, config, indexing=True)
    if source is None:
        return {"updated": False, "reason": "不在资料目录的来源里，工作台不会列出"}
    with _material_delete_lock(root):
        return _catalog_upsert_locked(root, config, rel, source)


def _catalog_upsert_locked(root, config, rel, source):
    """catalog_upsert 的主体；调用方已持有 _material_delete_lock（这把锁在同一线程里不能重入）。原件先找仓库、再找冷数据根。"""
    if str(rel) in _material_trash(root, config):
        return {"updated": False, "reason": "这份资料在工作台“已删除”里，恢复后才会出现"}
    try:
        catalog = json.loads(_resolve(root, PurePosixPath("工作台/catalog.json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"updated": False, "reason": "资料目录还没有生成，运行 python3 workspace.py index"}
    items = {row["path"]: row for row in catalog.get("items", [])}
    try:
        path = _material(root, rel)
        present = stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError:
        present = False
    if present:
        items[str(rel)] = _item(root, path, str(rel), source, config, load_manifest(root))
    elif items.pop(str(rel), None) is None:
        return {"updated": False, "reason": "文件不存在，目录里也没有"}
    catalog["items"] = [items[key] for key in sorted(items)]
    catalog["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _write_catalog(root, catalog)
    result = {"updated": True, "path": str(rel), "listed": present, "items": len(items)}
    if present:
        result["title"] = items[str(rel)]["title"]
    return result


def check_catalog(root=ROOT):
    root = Path(root).resolve()
    config = load_config(root)
    _required(root, config)
    catalog_path = _resolve(root, PurePosixPath("工作台/catalog.json"))
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    errors, ids, paths = [], set(), set()
    deleted = _material_trash(root, config)
    if catalog.get("deletion_revision", "") != _deletion_revision(root, MATERIAL_TRASH):
        errors.append("资料删除状态已改变；请运行 index")
    if catalog.get("schema") != SCHEMA or not isinstance(catalog.get("items"), list):
        raise ValueError("catalog.json 格式无效; 请运行 index")
    for item in catalog["items"]:
        try:
            relative = _relative(item["path"], indexing=True)
            if str(relative) in deleted:
                raise ValueError("索引仍包含已删除资料")
            path = _material(root, relative)
            source = _source(relative, config, indexing=True)
            if not source or not stat.S_ISREG(path.stat().st_mode):
                raise ValueError("索引引用不在允许范围")
            if item["id"] in ids or item["path"] in paths:
                raise ValueError("重复 ID 或路径")
            if item["id"] != hashlib.sha256(item["path"].encode("utf-8")).hexdigest()[:16]:
                raise ValueError("ID 与路径不一致")
            expected = _classify(item["path"], source, config)
            if any(item.get(key) != value for key, value in expected.items()) or item["href"] != "../" + quote(item["path"], safe="/"):
                raise ValueError("分类或链接与路径不一致")
            if item.get("preview_href") is not None:
                if item["format"] in OFFICE:
                    if item["preview_href"] != "../" + quote(str(_preview_relative(item["path"])), safe="/"):
                        raise ValueError("Word/PPT 预览链接与路径不一致")
                    _resolve(root, _preview_relative(item["path"]))
                elif item["preview_href"] != item["href"]:
                    raise ValueError("预览链接与原文件不一致")
            if item["format"] in {"html", "htm"}:
                text = path.read_bytes().decode("utf-8-sig", errors="replace")
                if item.get("assets", []) != _html_assets(root, config, item["path"], text):
                    raise ValueError("课件资源清单与文件引用不一致")
            elif "assets" in item:
                raise ValueError("只有 HTML 课件记录资源清单")
            ids.add(item["id"])
            paths.add(item["path"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"{item.get('path', '?') if isinstance(item, dict) else '?'}: {exc}")
    items = [item for item in catalog["items"] if isinstance(item, dict)]
    word = [item for item in items if item.get("format") in WORD]
    slides = [item for item in items if item.get("format") in SLIDES]
    return {"ok": not errors, "total": len(items),
            "types": dict(Counter(item.get("type", "未知") for item in items).most_common()),
            "books": dict(Counter(item.get("book") or "综合资料" for item in items).most_common()),
            "word": {"total": len(word), "converted": sum(1 for item in word if item.get("preview_href"))},
            "slides": {"total": len(slides), "converted": sum(1 for item in slides if item.get("preview_href"))},
            "errors": errors}


# ---------------- Word / PPT → PDF 预览 ----------------

def _wpscli():
    candidates = (os.environ.get("WORKSPACE_WPSCLI"), "/Applications/wpsoffice.app/Contents/MacOS/wpscli",
                  shutil.which("wpscli"))
    return next((candidate for candidate in candidates if candidate and Path(candidate).is_file()), None)


def _converter_url():
    """服务器本机的转换服务地址；只认 http://127.0.0.1 / localhost，别的地址一律不用。"""
    value = os.environ.get(CONVERTER_ENV, "").strip().rstrip("/")
    parts = urlsplit(value)
    return value if parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost"} and parts.port else None


def _can_convert():
    return bool(_wpscli() or _converter_url())


def _gotenberg_to_pdf(source, target, timeout):
    """Word/PPT 交给转换服务（Gotenberg 的 LibreOffice 接口）转成 PDF；整份上传、整份取回，先写临时文件再改名。"""
    boundary = "qb-" + secrets.token_hex(16)
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="input{source.suffix.lower()}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n").encode("ascii")
    body = head + source.read_bytes() + f"\r\n--{boundary}--\r\n".encode("ascii")
    request = Request(_converter_url() + "/forms/libreoffice/convert", data=body, method="POST",
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except HTTPError as exc:
        raise RuntimeError(f"转换服务返回 {exc.code}：{exc.read()[:200].decode('utf-8', 'replace')}") from None
    except (URLError, OSError) as exc:
        raise RuntimeError(f"连不上转换服务：{exc}") from None
    if not payload.startswith(b"%PDF-"):
        raise RuntimeError("转换服务的输出不是 PDF")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("wb", dir=target.parent, delete=False, prefix=".tmp-", suffix=".pdf") as stream:
        temporary = Path(stream.name)
        stream.write(payload)
    try:
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _office_to_pdf(source, target, timeout, subcommand):
    """Word/PPT 经 WPS Office 命令行（wpscli word2pdf / ppt2pdf）转成 PDF；没有 WPS 而配了转换服务时交给它（服务器）。
    在目标旁的临时副本上转换（原件旁不留锁文件，完成后清走）；临时目录
    不能放在 /var/folders 或 Library/Caches——macOS 沙盒只让 WPS 读用户文档。"""
    cli = _wpscli()
    if not cli and _converter_url():
        return _gotenberg_to_pdf(source, target, timeout)
    if not cli:
        raise ValueError("Word/PPT 预览转换需要 WPS Office（安装 WPS Office，或把 wpscli 路径写进 WORKSPACE_WPSCLI），"
                         f"服务器上需要转换服务（{CONVERTER_ENV}）")
    token = hashlib.sha256(str(source).encode("utf-8")).hexdigest()[:16]
    work = target.parent / ('.tmp-' + token)
    work_in, work_out = work / ("in" + source.suffix.lower()), work / "out.pdf"
    work.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, work_in)
    try:
        try:
            result = subprocess.run([cli, subcommand, str(work_in), "-o", str(work_out)],
                                    capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"WPS 转换超过 {timeout} 秒")
        if result.returncode != 0 or not work_out.is_file():
            raise RuntimeError((result.stderr or result.stdout).strip()[-300:] or "WPS 转换失败")
        with work_out.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise RuntimeError("WPS 输出不是 PDF")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(work_out), str(target))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _word_to_pdf(source, target, timeout):
    _office_to_pdf(source, target, timeout, "word2pdf")


def _slides_to_pdf(source, target, timeout):
    _office_to_pdf(source, target, timeout, "ppt2pdf")


def convert_word(root=ROOT, *, limit=None, only=None, retry_failed=False, timeout=180, converter=_word_to_pdf,
                 slide_converter=_slides_to_pdf, progress=None):
    """把已登记、还没有新预览的 Word 与 PPT 经 WPS Office（wpscli）转成 预览/<原件>.pdf。"""
    root = Path(root).resolve()
    catalog = build_catalog(root)
    manifest = load_manifest(root)
    preview_dir = root / "预览"
    preview_dir.mkdir(exist_ok=True)
    if preview_dir.is_symlink():
        raise ValueError("预览不允许是符号链接")
    pending = []
    for item in catalog["items"]:
        if item["format"] not in OFFICE or item.get("preview_href") or (only and item["path"] not in only):
            continue
        info = _material(root, PurePosixPath(item["path"])).stat()
        entry = manifest["items"].get(item["path"], {})
        unchanged = entry.get("size") == info.st_size and entry.get("mtime_ns") == info.st_mtime_ns
        if entry and not entry.get("ok") and unchanged and not retry_failed:
            continue
        pending.append((item["path"], info))
    if limit is not None:
        pending = pending[:limit]
    formats = {PurePosixPath(relative).suffix.lower().lstrip(".") for relative, _ in pending}
    if converter is _word_to_pdf and formats & WORD and not _can_convert():
        raise ValueError(f"Word 预览转换需要 WPS Office（wpscli；安装 WPS Office，或把 wpscli 路径写进 WORKSPACE_WPSCLI）或转换服务（{CONVERTER_ENV}）")
    if slide_converter is _slides_to_pdf and formats & SLIDES and not _can_convert():
        raise ValueError(f"PPT 预览转换需要 WPS Office（wpscli；安装 WPS Office，或把 wpscli 路径写进 WORKSPACE_WPSCLI）或转换服务（{CONVERTER_ENV}）")
    done = failed = 0
    for number, (relative, info) in enumerate(pending, 1):
        target = root / _preview_relative(relative)
        entry = {"size": info.st_size, "mtime_ns": info.st_mtime_ns,
                 "converted_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        convert = slide_converter if PurePosixPath(relative).suffix.lower().lstrip(".") in SLIDES else converter
        try:
            convert(_material(root, PurePosixPath(relative)), target, timeout)
            entry["ok"] = True
            done += 1
        except (OSError, RuntimeError, ValueError) as exc:
            entry.update(ok=False, error=str(exc)[:300])
            failed += 1
        manifest["items"][relative] = entry
        _write_atomic(preview_dir, "清单.json", json.dumps(manifest, ensure_ascii=False, indent=1) + "\n")
        if progress:
            progress(number, len(pending), relative, entry)
    build_catalog(root)
    skipped = sum(1 for entry in manifest["items"].values() if not entry.get("ok"))
    return {"converted": done, "failed": failed, "pending_before": len(pending), "failed_total": skipped}


def preview_one(root, relative, *, timeout=300):
    """一份 Word/PPT 转预览，写预览清单并只更新目录里这一条（上传后用；不重扫全库，服务器上不会漏掉冷数据根的原件）。"""
    root = Path(root).resolve()
    config = load_config(root)
    rel = _relative(str(relative), indexing=True)
    source = _source(rel, config, indexing=True)
    if rel.suffix.lower().lstrip(".") not in OFFICE or source is None:
        return {"converted": False, "error": "不是资料目录里的 Word/PPT"}
    original = _material(root, rel)
    info = original.stat()
    preview_dir = root / "预览"
    preview_dir.mkdir(exist_ok=True)
    if preview_dir.is_symlink():
        raise ValueError("预览不允许是符号链接")
    entry = {"size": info.st_size, "mtime_ns": info.st_mtime_ns,
             "converted_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    convert = _slides_to_pdf if rel.suffix.lower().lstrip(".") in SLIDES else _word_to_pdf
    try:
        convert(original, root / _preview_relative(rel), timeout)
        entry["ok"] = True
    except (OSError, RuntimeError, ValueError) as exc:
        entry.update(ok=False, error=str(exc)[:300])
    with _material_delete_lock(root):
        manifest = load_manifest(root)
        manifest["items"][str(rel)] = entry
        _write_atomic(preview_dir, "清单.json", json.dumps(manifest, ensure_ascii=False, indent=1) + "\n")
        catalog = _catalog_upsert_locked(root, config, rel, source)
    return {"converted": entry["ok"], "error": entry.get("error"), "catalog": catalog}


# ---------------- 试卷分析开关（服务器）：学生私有资料只在老师打开时可用 ----------------
# 与 qbank/analysis_gate.py 读写同一个开关文件（workspace.py 不导入 qbank）：{"until": ISO 时间}，到点自动失效。
ANALYSIS_FLAG_ENV = "WORKSPACE_ANALYSIS_FLAG"
ANALYSIS_PRIVATE_ENV = "WORKSPACE_PRIVATE_ROOT"          # 服务器私有区的学情根（考卷、学情档案…），只在开关打开时列出分析结果
ANALYSIS_HOURS = (1, 2, 3, 4)
ANALYSIS_FILES = {".pdf", ".md"}


def _analysis_flag():
    value = os.environ.get(ANALYSIS_FLAG_ENV, "").strip()
    return Path(value).expanduser() if value else None


def analysis_state():
    flag = _analysis_flag()
    if flag is None:
        return {"available": False, "open": False, "until": None}
    try:
        until = datetime.fromisoformat(json.loads(flag.read_text(encoding="utf-8"))["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return {"available": True, "open": False, "until": None}
    return {"available": True, "open": datetime.now(until.tzinfo) < until, "until": until.isoformat(timespec="minutes")}


def set_analysis(open_, hours=2):
    flag = _analysis_flag()
    if flag is None:
        raise ApiError(404, "这台机器没有设试卷分析开关（只在服务器上有）")
    if not open_:
        flag.unlink(missing_ok=True)
        return analysis_state()
    if hours not in ANALYSIS_HOURS:
        raise ApiError(400, "开启时长只能是 1–4 小时")
    until = datetime.now().astimezone() + timedelta(hours=hours)
    flag.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".tmp-", dir=flag.parent)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump({"until": until.isoformat(timespec="seconds"), "opened_at": datetime.now().astimezone().isoformat(timespec="seconds")}, stream)
    os.chmod(temporary, 0o600)
    os.replace(temporary, flag)
    return analysis_state()


def _analysis_root():
    value = os.environ.get(ANALYSIS_PRIVATE_ENV, "").strip()
    root = Path(value).expanduser() / "学情档案" if value else None
    return root if root is not None and root.is_dir() and not root.is_symlink() else None


def analysis_files(limit=500):
    """开关打开时列出各考次的分析结果（PDF 与选题日志），路径相对 学情档案/；关着或没有私有区时是空的。"""
    root = _analysis_root()
    if root is None or not analysis_state()["open"]:
        return []
    rows = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if (path.is_file() and not path.is_symlink() and path.suffix.lower() in ANALYSIS_FILES
                and not any(part.startswith(".") for part in relative.parts) and len(relative.parts) >= 2):
            info = path.stat()
            rows.append({"exam": relative.parts[0], "path": relative.as_posix(), "name": path.name, "size": info.st_size,
                         "modified": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(timespec="seconds")})
    rows.sort(key=lambda row: (row["exam"], row["path"]))
    return rows[:limit]


def analysis_file(relative):
    """开关打开时取一份分析结果；路径只能在 学情档案/<考次>/ 下、只收 PDF 与 Markdown，不许链接与越界。"""
    root = _analysis_root()
    if root is None or not analysis_state()["open"]:
        raise ApiError(403, "试卷分析没有开启")
    if (not isinstance(relative, str) or not relative or relative.startswith("/") or "\\" in relative
            or any(ord(c) < 32 or ord(c) == 127 for c in relative)):
        raise ApiError(400, "路径不对")
    parts = relative.split("/")
    if len(parts) < 2 or any(not part or part.startswith(".") for part in parts):
        raise ApiError(400, "路径不对")
    try:
        path = _resolve(root, PurePosixPath(relative))
        if not path.is_file() or path.suffix.lower() not in ANALYSIS_FILES:
            raise ApiError(404, "没有这份分析结果")
    except (ValueError, RuntimeError):
        raise ApiError(400, "路径不对") from None
    except OSError:
        raise ApiError(404, "没有这份分析结果") from None
    return path


# ---------------- 上传资料（网页、MCP 的 material_upload、本机上传脚本共用） ----------------

class UploadError(ValueError):
    """上传不成：status 为 HTTP 状态码；exists 表示同名资料已在（要确认替换）；consumed 表示正文已经读完。"""

    def __init__(self, status, message, *, exists=False, path=None, consumed=False, received=None):
        super().__init__(message)
        self.status, self.exists, self.path, self.consumed, self.received = status, exists, path, consumed, received


def _upload_source(config):
    return next((source for source in config["sources"] if source["path"] == UPLOAD_ROOT and source.get("layout")), None)


def upload_options(config):
    """上传对话框与脚本要的选项：教材与各章、类型、收哪些格式、大小上限。"""
    source = _upload_source(config)
    books = [{"id": book["id"], "chapters": [{"n": chapter["n"], "title": chapter.get("title", "")} for chapter in book["chapters"]]}
             for book in config.get("books", [])]
    return {"books": books, "bookless": UPLOAD_BOOKLESS, "whole_book": UPLOAD_WHOLE_BOOK,
            "types": list(dict.fromkeys(rule["type"] for rule in config.get("types", []))),
            "formats": sorted(source["formats"]) if source else [], "max_bytes": UPLOAD_MAX}


def upload_name(name, formats):
    """只留文件名本身：去掉路径、不可见与不能进文件名的字符，合并空白，限长；扩展名必须在白名单里。"""
    name = unicodedata.normalize("NFC", str(name or "")).replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"\s+", " ", UPLOAD_BAD_CHARS.sub("_", name)).strip(" .")
    stem, dot, suffix = name.rpartition(".")
    suffix = suffix.lower()
    if not dot or not stem.strip(" ._"):
        raise UploadError(400, "文件名要带扩展名，例如 函数的单调性讲义.pdf")
    if suffix not in formats:
        raise UploadError(415, f"只收这些类型：{'、'.join(sorted(formats))}")
    if stem.startswith("~$") or name.lower().endswith(".src.html"):
        raise UploadError(400, "不收 Office 临时锁文件或课件源文件（.src.html）")
    return f"{stem[:120].rstrip(' .')}.{suffix}"


def _ensure_dir(home, relative):
    """在 home 下逐级建目录；已有的每一级都不能是符号链接或文件（不会跟着链接建到别处）。"""
    current = Path(home)
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("符号链接不允许访问")
        if not current.exists():
            current.mkdir()
        elif not current.is_dir():
            raise ValueError("路径上有同名文件，不能建目录")
    return current


def upload_relative(config, name, book, chapter, type_):
    """上传件在资料库里的相对路径：上传/<教材|综合资料>/<第N章|全册>/<类型>/<文件名>。"""
    source = _upload_source(config)
    if source is None:
        raise UploadError(500, "工作区.json 没有登记上传区（上传/，layout 为 教材/章/类型）")
    books = {item["id"]: item for item in config.get("books", [])}
    types = list(dict.fromkeys(rule["type"] for rule in config.get("types", [])))
    book = str(book or "").strip() or UPLOAD_BOOKLESS
    if book != UPLOAD_BOOKLESS and book not in books:
        raise UploadError(400, f"教材只能选：{'、'.join([*books, UPLOAD_BOOKLESS])}")
    folder = UPLOAD_WHOLE_BOOK
    if chapter not in (None, "", 0, "0", UPLOAD_WHOLE_BOOK):
        try:
            number = int(chapter)
        except (TypeError, ValueError):
            raise UploadError(400, f"章写数字，例如 3；不分章写 {UPLOAD_WHOLE_BOOK}") from None
        if book == UPLOAD_BOOKLESS or number not in {item["n"] for item in books[book]["chapters"]}:
            raise UploadError(400, f"{book}没有第 {number} 章" if book != UPLOAD_BOOKLESS else "综合资料不分章")
        folder = f"第{number}章"
    if type_ not in types:
        raise UploadError(400, f"类型只能选：{'、'.join(types)}")
    value = f"{UPLOAD_ROOT}/{book}/{folder}/{type_}/{upload_name(name, set(source['formats']))}"
    try:
        return _relative(value, indexing=True)
    except ValueError as exc:
        raise UploadError(400, f"这个文件名不能放进公开资料库（{exc}）：名字里带“考卷”“成绩”“学情”“备份”“配置”等字样的文件"
                               "按隐私规则不公开，改个名字再传") from None


def _upload_target(root, config, rel, replace):
    """收字节之前的核对：不在“已删除”里、同名要 replace；→ (所在根, 目标路径)。服务器上新文件写到冷数据根（数据盘）。"""
    if str(rel) in _material_trash(root, config):
        raise UploadError(409, "同名资料在工作台“已删除”里：先在“已删除”里恢复，或换个文件名", path=str(rel))
    try:
        existing = _material(root, rel)
    except FileNotFoundError:
        existing = None
    if existing is not None and not replace:
        raise UploadError(409, "资料库里已有同名文件：确认替换后再传", exists=True, path=str(rel))
    cold = _cold_root(root)
    home = (root if existing.is_relative_to(root) else cold) if existing is not None else (cold or root)
    return home, existing or home / rel


def _copy_exact(stream, out, length):
    remaining = length
    while remaining:
        chunk = stream.read(min(1 << 20, remaining))
        if not chunk:
            raise UploadError(400, "上传中断：收到的内容比声明的少", consumed=True)
        out.write(chunk)
        remaining -= len(chunk)
    out.flush()
    os.fsync(out.fileno())


def _finalize_upload(root, config, rel, target, temporary, replace, length):
    """收齐的临时文件改名成目标（新 inode：快照里硬链接的旧版本不受影响），只更新目录里这一条。"""
    os.chmod(temporary, 0o644)
    with _material_delete_lock(root):
        if str(rel) in _material_trash(root, config):
            raise UploadError(409, "同名资料刚被放进“已删除”：先恢复，或换个文件名", path=str(rel), consumed=True)
        replaced = target.exists()
        if replaced and not replace:
            raise UploadError(409, "资料库里已有同名文件：确认替换后再传", exists=True, path=str(rel), consumed=True)
        os.replace(temporary, target)
        catalog = _catalog_upsert_locked(root, config, rel, _upload_source(config))
    format_ = rel.suffix.lower().lstrip(".")
    return {"path": str(rel), "title": catalog.get("title"), "format": format_, "bytes": length, "replaced": replaced,
            "catalog": {key: catalog[key] for key in ("updated", "listed", "items", "reason") if key in catalog},
            "preview": "pending" if format_ in OFFICE else None}


def store_upload(root, name, book, chapter, type_, stream, length, *, replace=False, config=None):
    """保存一份上传件（整份一次），并只把这一条加进（或更新到）资料目录。从 stream 读够 length 字节。
    同名已在而 replace 为假时报 409（exists）；在“已删除”里的同名资料要先恢复。先写目标旁的临时文件，写完再改名。
    经公网时反代每个请求只收 16 MB，大文件走分片（upload_begin / upload_append）。"""
    root = Path(root).resolve()
    config = config or load_config(root)
    rel = upload_relative(config, name, book, chapter, type_)
    if not isinstance(length, int) or length <= 0:
        raise UploadError(400, "文件是空的")
    if length > UPLOAD_MAX:
        raise UploadError(413, f"单个文件不能超过 {UPLOAD_MAX >> 20} MB")
    home, target = _upload_target(root, config, rel, replace)
    _ensure_dir(home, rel.parent)
    descriptor, temporary = tempfile.mkstemp(prefix=".upload-", suffix=".part", dir=target.parent)
    temporary = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as out:
            _copy_exact(stream, out, length)
        return _finalize_upload(root, config, rel, target, temporary, replace, length)
    finally:
        temporary.unlink(missing_ok=True)


def _staging_dir(home):
    return home / UPLOAD_ROOT / UPLOAD_STAGING


def _prune_staging(staging, now=None):
    """一天前没传完的分片上传清掉。"""
    now = now or time.time()
    for path in staging.glob("*"):
        try:
            if path.is_file() and now - path.stat().st_mtime > 86400:
                path.unlink()
        except OSError:
            pass


def upload_begin(root, name, book, chapter, type_, total, stream, length, *, replace=False, config=None):
    """分片上传的第一片：教材/章/类型、同名、大小都在这一步核对完，再建暂存并收下这一片。
    → {"upload": 编号, "received": 已收字节, "total": 总字节}；后面的片用 upload_append。"""
    root = Path(root).resolve()
    config = config or load_config(root)
    rel = upload_relative(config, name, book, chapter, type_)
    if not isinstance(total, int) or total <= 0:
        raise UploadError(400, "total（文件总字节数）无效")
    if total > UPLOAD_MAX:
        raise UploadError(413, f"单个文件不能超过 {UPLOAD_MAX >> 20} MB")
    if not isinstance(length, int) or not 0 < length <= min(UPLOAD_CHUNK, total):
        raise UploadError(400, f"每一片 1 字节到 {UPLOAD_CHUNK >> 20} MB，且不超过文件总大小")
    home, _ = _upload_target(root, config, rel, replace)
    staging = _ensure_dir(home, PurePosixPath(UPLOAD_ROOT, UPLOAD_STAGING))
    _prune_staging(staging)
    token = secrets.token_urlsafe(18)
    meta = {"path": str(rel), "replace": bool(replace), "total": total, "created": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    descriptor = os.open(staging / f"{token}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream_meta:
        json.dump(meta, stream_meta, ensure_ascii=False)
    descriptor = os.open(staging / f"{token}.part", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as out:
        _copy_exact(stream, out, length)
    return upload_append(root, token, length, BytesIO(), 0, config=config) if length == total else \
        {"upload": token, "received": length, "total": total}


def upload_append(root, token, offset, stream, length, *, config=None):
    """分片上传的后续片：offset 必须等于已收字节数（不等时 409，data.received 给出该从哪继续）；收齐后照整份上传落盘。"""
    root = Path(root).resolve()
    config = config or load_config(root)
    if not isinstance(token, str) or not UPLOAD_TOKEN.fullmatch(token):
        raise UploadError(400, "分片上传的编号不对")
    bases = [base for base in (_cold_root(root), root) if base is not None]
    staging = next((_staging_dir(base) for base in bases if (_staging_dir(base) / f"{token}.json").is_file()), None)
    if staging is None or staging.is_symlink():
        raise UploadError(404, "这次分片上传已经结束或过期（一天没传完会清掉），请重新上传")
    meta = json.loads((staging / f"{token}.json").read_text(encoding="utf-8"))
    part = staging / f"{token}.part"
    received, total = part.stat().st_size, meta["total"]
    if offset != received:
        raise UploadError(409, f"这一片的位置不对：服务器已收到 {received} 字节", received=received)
    if length and not 0 < length <= min(UPLOAD_CHUNK, total - received):
        raise UploadError(400, f"每一片 1 字节到 {UPLOAD_CHUNK >> 20} MB，且不超过剩下的大小")
    if length:
        with part.open("ab") as out:
            _copy_exact(stream, out, length)
        received += length
    if received < total:
        return {"upload": token, "received": received, "total": total}
    rel = _relative(meta["path"], indexing=True)
    try:
        home, target = _upload_target(root, config, rel, meta["replace"])
        _ensure_dir(home, rel.parent)
        descriptor, temporary = tempfile.mkstemp(prefix=".upload-", suffix=".part", dir=target.parent)
        os.close(descriptor)
        temporary = Path(temporary)
        shutil.move(str(part), str(temporary))  # 暂存与目标通常同一块盘，就是改名
        try:
            return _finalize_upload(root, config, rel, target, temporary, meta["replace"], total)
        finally:
            temporary.unlink(missing_ok=True)
    except UploadError as exc:
        exc.consumed = True
        raise
    finally:
        (staging / f"{token}.json").unlink(missing_ok=True)
        part.unlink(missing_ok=True)

# ---------------- 题库只读导出（经 qb 命令边界） ----------------

def _qb_views(root, ids, chunk=1500):
    views = {}
    for start in range(0, len(ids), chunk):
        envelope = _qb_json(root, ["bank", "show", *ids[start:start + chunk]])
        if not envelope.get("ok"):
            raise ValueError("qb bank show 失败: " + _qb_errors(envelope))
        for view in envelope["data"]["items"]:
            missing = {"file_id", "difficulty_by", "duplicate_of", "duplicate_kept", "unusable_reasons",
                       "effective_lesson_id", "book_prefix", "book_chapter"} - view.keys()
            if missing:
                raise ValueError("qb bank show 缺少公开元数据字段：" + "、".join(sorted(missing)))
            views[view["id"]] = view
    return views


def _latex(value):
    return (value or {}).get("latex") or ""


def _bank_item(row, view, base):
    position = view.get("curriculum") or row
    return {
        "id": row["id"], "part": row["part"], "prefix": row["prefix"], "kind": row["kind"], "type": view["type"],
        "file_id": view["file_id"], "difficulty": view["difficulty"], "difficulty_by": view["difficulty_by"],
        "duplicate_of": view["duplicate_of"], "duplicate_kept": view["duplicate_kept"],
        "effective_lesson_id": view["effective_lesson_id"], "book_prefix": view["book_prefix"], "book_chapter": view["book_chapter"],
        "chapter": position.get("chapter"), "section": position.get("section"), "lesson": position.get("lesson"),
        "lesson_title": position.get("lesson_title") or row["lesson_title"],
        "curriculum_by": position.get("by"), "curriculum_provisional": bool(position.get("provisional")),
        "topic": view["topic"], "topic_by": view["topic_by"], "subs": view.get("subs") or [],
        "usable": bool(view["usable"]), "reasons": view["unusable_reasons"],
        "source": view["source"], "origin": view.get("origin"), "original": view.get("file"), "original_answer": view.get("answer_file"),
        "module": view.get("module"), "knowledge": view.get("knowledge") or [], "base": base,
        "stem": _latex(view["stem"]),
        "options": [[option["label"], option["latex"]] for option in view.get("options") or []],
        "subparts": [{"label": part.get("label"), "latex": part.get("latex") or "", "type": part.get("type"),
                      "options": [[option["label"], option["latex"]] for option in part.get("options") or []],
                      "figures": part.get("figures") or [], "answer": _latex(part.get("answer"))}
                     for part in view.get("subparts") or []],
        "figures": view.get("figures") or [], "answer": _latex(view.get("answer")), "solution": _latex(view.get("solution")),
    }


def _bank_rows(root, spec):
    """只读索引契约：枚举 ID、保留来源显示字段，并由 file 的父目录定位题图；业务值取 qb bank show。"""
    return json.loads(_resolve(root, _relative(spec["index"])).read_text(encoding="utf-8"))["items"]


def _bank_base(row):
    return str(PurePosixPath(row["file"]).parent)


def _bank_item_media(item, config):
    """题干、小问、答案及解析的图片都算活动引用，含 LaTeX 与 HTML 内嵌图片。"""
    pending, found = [item], set()
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, str):
            refs = ([value] if value.startswith("media/") else []) + re.findall(r"\\includegraphics(?:\[[^\]]*\])?\{([^{}]+)\}", value)
            targets = [posixpath.normpath(posixpath.join(item["base"], ref)) for ref in refs]
            targets.extend(_local_refs(value, item["base"]))
            for target in targets:
                try:
                    relative = _relative(target)
                    if _bank_media(relative, config):
                        found.add(str(relative))
                except ValueError:
                    continue
    return found


def build_bank(root=ROOT, config=None):
    """Export a read-only question-bank snapshot for the page; failures keep the previous snapshot."""
    root = Path(root).resolve()
    config = config or load_config(root)
    spec = config.get("question_bank")
    if not spec:
        return {"ok": False, "reason": "未配置题库"}
    try:
        revision = _deletion_revision(root, _bank_deletion_file(config))
        rows = _bank_rows(root, spec)
        if not (root / "qb").exists():
            return {"ok": False, "reason": "缺少 qb 命令"}
        views = _qb_views(root, [row["id"] for row in rows])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return {"ok": False, "reason": str(exc)[:300]}
    config_books = {book["id"]: book for book in config["books"]}
    books = [(prefix, config_books[book]) for prefix, book in BANK_BOOKS if book in config_books]
    titles = {book["id"]: {chapter["n"]: chapter for chapter in book["chapters"]} for _, book in books}
    home_book = spec["book"] if spec.get("book") in titles else (books[0][1]["id"] if books else spec.get("book"))
    shelves = {}
    for row in rows:
        view = views.get(row["id"])
        if not view or view.get("deleted"):
            continue
        item = _bank_item(row, view, _bank_base(row))
        book_id = BANK_PREFIX_BOOK.get(view["book_prefix"], home_book)
        if book_id not in titles:
            book_id = home_book
        chapter = view["book_chapter"]
        placed = (book_id, chapter if chapter in titles.get(book_id, {}) else None)
        shelves.setdefault(placed, []).append(item)
    output = _output_dir(root) / "题库"
    output.mkdir(exist_ok=True)
    if output.is_symlink():
        raise ValueError("工作台/题库不允许是符号链接")
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    directory = {"schema": BANK_SCHEMA, "generated_at": generated, "deletion_revision": revision,
                 "books": [{"id": book["id"], "prefix": prefix,
                            "chapters": [{"n": chapter["n"], "title": chapter["title"]} for chapter in book["chapters"]]}
                           for prefix, book in books],
                 "shelves": [],
                 "media": sorted({ref for items in shelves.values() for item in items for ref in _bank_item_media(item, config)})}
    for book in [book for _, book in books]:
        prefix, book_id = BANK_BOOK_PREFIX[book["id"]], book["id"]
        for chapter in sorted(titles[book_id]):
            items = shelves.get((book_id, chapter))
            if not items:
                continue
            name = f"第{chapter}章"
            _write_atomic(output, f"{prefix}-{name}.json",
                          json.dumps({"schema": BANK_SCHEMA, "deletion_revision": revision, "shelf": f"{book_id}/{name}",
                                      "items": items}, ensure_ascii=False, separators=(",", ":")))
            directory["shelves"].append({"key": f"{book_id}/{name}", "book": book_id, "name": name, "chapter": chapter,
                                         "title": titles[book_id][chapter]["title"], "file": f"{prefix}-{name}.json",
                                         "count": len(items), "usable": sum(1 for item in items if item["usable"])})
        items = shelves.get((book_id, None))
        if items:
            name, title = "外部题源", "工作站导入与未归章题目" if book_id == home_book else "未归章与本册以外题目"
            _write_atomic(output, f"{prefix}-{name}.json",
                          json.dumps({"schema": BANK_SCHEMA, "deletion_revision": revision, "shelf": f"{book_id}/{name}",
                                      "items": items}, ensure_ascii=False, separators=(",", ":")))
            directory["shelves"].append({"key": f"{book_id}/{name}", "book": book_id, "name": name, "chapter": None,
                                         "title": title, "file": f"{prefix}-{name}.json",
                                         "count": len(items), "usable": sum(1 for item in items if item["usable"])})
    directory["count"] = sum(shelf["count"] for shelf in directory["shelves"])
    directory["usable"] = sum(shelf["usable"] for shelf in directory["shelves"])
    _write_atomic(output, "目录.json", json.dumps(directory, ensure_ascii=False, indent=1) + "\n")
    keep = {shelf["file"] for shelf in directory["shelves"]} | {"目录.json"}
    for stale in output.glob("*.json"):
        if stale.name not in keep:
            stale.unlink()
    return {"ok": True, "count": directory["count"], "usable": directory["usable"], "shelves": len(directory["shelves"])}


# ---------------- 考试只读快照（经 qb exam list / show 命令边界） ----------------

def _number_or_none(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _text_or_none(value, limit=120):
    return value if isinstance(value, str) and len(value) <= limit else None


def _anonymous_stats(stats):
    """班级统计只保留接口约定的匿名计数与比率；逐人字段即使出现也不进入页面快照。"""
    if not isinstance(stats, dict):
        return None
    number, text = _number_or_none, _text_or_none
    bands, items = stats.get("bands"), stats.get("items")
    return {
        "n": number(stats.get("n")), "small_sample": bool(stats.get("small_sample")), "full_total": number(stats.get("full_total")),
        "mean": number(stats.get("mean")), "median": number(stats.get("median")),
        "bands": {key: value for key, value in bands.items() if text(key, 20) and number(value) is not None} if isinstance(bands, dict) else {},
        "histogram": [{"from": number(bin_.get("from")), "to": number(bin_.get("to")), "count": number(bin_.get("count"))}
                      for bin_ in stats.get("histogram") or [] if isinstance(bin_, dict)],
        "items": {key: {"rate": number(value.get("rate")), "difficulty": text(value.get("difficulty"), 8),
                        "discrimination": number(value.get("discrimination"))}
                  for key, value in items.items() if EXAM_ITEM.fullmatch(str(key)) and isinstance(value, dict)} if isinstance(items, dict) else {},
        "topics_lost": [{"lesson_id": text(entry.get("lesson_id"), 60), "topic": text(entry.get("topic")),
                         "lost": number(entry.get("lost")), "share": number(entry.get("share"))}
                        for entry in stats.get("topics_lost") or [] if isinstance(entry, dict)],
    }


def _exam_file(name):
    """考次 → 快照文件名；考次须能通过静态服务与题图路径的同一套白名单，否则页面打不开，直接报告。"""
    if not isinstance(name, str) or not EXAM_NAME.fullmatch(name) or name == "目录":
        raise ValueError(f"考次名不能用于工作台：{name!r}")
    _relative(f"工作台/{EXAM_ROOT}/{name}.json")
    _relative(f"{EXAM_ROOT}/{name}/media/图.png")
    return f"{name}.json"


def _exam_output(root):
    output = _output_dir(root) / EXAM_ROOT
    output.mkdir(exist_ok=True)
    if output.is_symlink():
        raise ValueError("工作台/考试不允许是符号链接")
    return output


def _exam_bank_items(root, config, ids):
    """题池候选题 → 与题库快照同格式的题目；题库里已不存在的题号不导出，页面标明缺失。"""
    spec = config.get("question_bank")
    if not spec or not ids:
        return {}
    wanted = set(ids)
    rows = [row for row in _bank_rows(root, spec) if row["id"] in wanted]
    views = _qb_views(root, [row["id"] for row in rows])
    return {row["id"]: _bank_item(row, views[row["id"]], _bank_base(row))
            for row in rows if row["id"] in views and not views[row["id"]].get("deleted")}


_EXAM_BANK_CACHE = {}


def _bank_signature(root, config):
    """题库目录全部 JSON 的 (相对路径, mtime_ns, size) 聚合；题干、主题标注、教师录入或删除记录任一变化签名即变。"""
    spec = config.get("question_bank")
    if not spec:
        return None
    try:
        base = _resolve(Path(root), _relative(spec["index"])).parent
    except (OSError, ValueError):
        return None
    parts = []
    for path in sorted(base.rglob("*.json")):
        try:
            stat_ = path.stat()
        except OSError:
            parts.append((str(path.relative_to(base)), -1, -1))
            continue
        parts.append((str(path.relative_to(base)), stat_.st_mtime_ns, stat_.st_size))
    return tuple(parts)


def _exam_bank_items_cached(root, config, name, ids):
    """bank_items 载荷是考次快照重建的大头（千级候选的 bank show 与题干读取）；题库签名与候选集合都没变就复用上次的。"""
    key = (str(Path(root)), name)
    stamp = (_bank_signature(root, config), tuple(sorted(set(ids))))
    cached = _EXAM_BANK_CACHE.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    payload = _exam_bank_items(root, config, ids)
    if len(_EXAM_BANK_CACHE) >= 8:
        _EXAM_BANK_CACHE.clear()
    _EXAM_BANK_CACHE[key] = (stamp, payload)
    return payload


def build_exam(root, name, config=None):
    """单个考次的快照：qb exam show 的数据 + 候选题；失败抛出异常，调用方保留旧快照。"""
    root = Path(root).resolve()
    config = config or load_config(root)
    deletion_file = _bank_deletion_file(config)
    revision = _deletion_revision(root, deletion_file) if deletion_file else ""
    file = _exam_file(name)
    envelope = _qb_json(root, ["exam", "show", "--exam", name], timeout=120)
    if not envelope.get("ok") or not isinstance(envelope.get("data"), dict):
        raise ValueError(f"qb exam show {name} 失败: " + _qb_errors(envelope))
    data = envelope["data"]
    data["stats"] = _anonymous_stats(data.get("stats"))
    ids = sorted({candidate["id"] for item in data.get("items") or [] for candidate in item.get("candidates") or []})
    snapshot = {"schema": EXAM_SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "deletion_revision": revision,
                "base": f"{EXAM_ROOT}/{name}", "exam": data, "bank_items": _exam_bank_items_cached(root, config, name, ids)}
    _write_atomic(_exam_output(root), file, json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")))
    return snapshot


def _build_exams(root, config, only=None):
    """考次目录与各考次快照；only 只重建该考次（目录仍按 qb exam list 全部刷新）。返回 (摘要, {考次: 新快照})。"""
    if not (root / "qb").exists():
        return {"ok": False, "reason": "缺少 qb 命令"}, {}
    try:
        deletion_file = _bank_deletion_file(config)
        revision = _deletion_revision(root, deletion_file) if deletion_file else ""
        envelope = _qb_json(root, ["exam", "list"], timeout=120)
        if not envelope.get("ok"):
            raise ValueError("qb exam list 失败: " + _qb_errors(envelope))
        exams = envelope["data"]["exams"]
        output = _exam_output(root)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        return {"ok": False, "reason": str(exc)[:300]}, {}
    entries, errors, built = [], [], {}
    for exam in exams if isinstance(exams, list) else []:
        if not isinstance(exam, dict):
            continue
        entry = dict(exam, file=None, error=None)
        name = exam.get("exam")
        try:
            file = _exam_file(name)
        except ValueError as exc:
            file, entry["error"] = None, str(exc)
        if file and exam.get("public") and only in (None, name):
            try:
                built[name] = build_exam(root, name, config)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                entry["error"] = str(exc)[:300]
        # 重建失败时保留上一次的快照，页面照旧可看，目录注明错误。
        if file and exam.get("public") and (output / file).is_file():
            entry["file"] = file
        if entry["error"]:
            errors.append(f"{name}: {entry['error']}")
        entries.append(entry)
    if only is None:
        keep = {entry["file"] for entry in entries if entry["file"]} | {"目录.json"}
        for stale in output.glob("*.json"):
            if stale.name not in keep:
                stale.unlink()
    directory = {"schema": EXAM_SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "deletion_revision": revision, "exams": entries}
    _write_atomic(output, "目录.json", json.dumps(directory, ensure_ascii=False, indent=1) + "\n")
    summary = {"ok": not errors, "exams": len(entries), "snapshots": sum(1 for entry in entries if entry["file"])}
    if errors:
        summary["errors"] = errors
    return summary, built


def build_exams(root=ROOT, config=None, only=None):
    """Export read-only exam snapshots (工作台/考试/) through `qb exam list/show`; failures keep previous snapshots."""
    root = Path(root).resolve()
    return _build_exams(root, config or load_config(root), only)[0]


def rebuild_exam_pools(root=ROOT, config=None, only=None):
    """重算已发布考次的题池；决定文件留在公开根，由 qb 合并新候选时自然淘汰失配成员。"""
    root = Path(root).resolve()
    try:
        envelope = _qb_json(root, ["exam", "list"], timeout=120)
        if not envelope.get("ok") or not isinstance(envelope.get("data"), dict):
            return {"ok": False, "rebuilt": 0, "errors": [_qb_errors(envelope)]}
        exams = envelope["data"].get("exams") or []
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        return {"ok": False, "rebuilt": 0, "errors": [str(exc)[:300]]}
    rebuilt, errors = 0, []
    for row in exams:
        if not isinstance(row, dict) or not row.get("public"):
            continue
        name = row.get("exam")
        if only is not None and name != only:
            continue
        try:
            result = _qb_json(root, ["exam", "pool", "--exam", name], timeout=600)
            if not result.get("ok"):
                errors.append(f"{name}: {_qb_errors(result)}")
            else:
                rebuilt += 1
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            errors.append(f"{name}: {str(exc)[:300]}")
    return {"ok": not errors, "rebuilt": rebuilt, "errors": errors}


# ---------------- 工作台服务 ----------------

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# 公网 MCP（docs/MCP连接指南.md）：/api/mcp 原样转给只在本机监听的 qb MCP（Streamable HTTP，无状态、JSON 响应）。
# 工作台先核对同一个令牌并限速，未带对令牌的请求不进 MCP 进程；这个路径不走网页登录（MCP 客户端不会登录网页）。
MCP_UPSTREAM_ENV, MCP_TOKEN_ENV = "WORKSPACE_MCP_UPSTREAM", "WORKSPACE_MCP_TOKEN"
MCP_PATHS = {"/api/mcp", "/api/mcp/"}
MCP_BODY_MAX = 16 << 20  # 与服务器反代 /demo/ 的 client_max_body_size 一致；material_upload 解码后 ≤ 11 MB
MCP_TIMEOUT = 600
MCP_REQUEST_HEADERS = ("Content-Type", "Accept", "Mcp-Session-Id", "Mcp-Protocol-Version", "Mcp-Method", "Mcp-Name", "Last-Event-ID", "Origin")
MCP_RESPONSE_HEADERS = ("Mcp-Protocol-Version", "Content-Type", "Content-Length", "Mcp-Session-Id", "WWW-Authenticate", "Allow", "Retry-After")
LABEL_LOG = "日志/工作台标注.jsonl"
EXAM_LOG = "日志/工作台题池.jsonl"


class ApiError(Exception):
    def __init__(self, status, message, data=None):
        super().__init__(message)
        self.status, self.message, self.data = status, message, data


def _preview_source(relative, config):
    """预览/<原文件相对路径>.pdf → 对应的已登记 Word/PPT 原文件路径；否则 None。"""
    if not relative.is_relative_to(PurePosixPath("预览")) or relative.suffix.lower() != ".pdf":
        return None
    original = str(relative.relative_to("预览"))[:-4]
    try:
        rel = _relative(original, indexing=True)
    except ValueError:
        return None
    if rel.suffix.lower().lstrip(".") not in OFFICE or not _source(rel, config, indexing=True):
        return None
    return rel


def _bank_media(relative, config):
    spec = config.get("question_bank")
    if not spec:
        return False
    base = PurePosixPath(spec["index"]).parent
    return relative.is_relative_to(base) and relative.parent.name == "media" and relative.suffix.lower() in IMAGES


def _exam_media(relative):
    """考试/<考次>/media/… 的题图（公开导出里题干引用的图）；考试目录下的其他文件不提供。"""
    parts = relative.parts
    return (len(parts) >= 4 and parts[0] == EXAM_ROOT and EXAM_NAME.fullmatch(parts[1]) is not None
            and parts[2] == "media" and relative.suffix.lower() in IMAGES)


SNAPSHOT_DIRS = (PurePosixPath("工作台/题库"), PurePosixPath(f"工作台/{EXAM_ROOT}"))


def _servable(root, config, relative, *, check_deleted_assets=True):
    """静态服务与打包下载共用的白名单：返回可以公开提供的普通文件，否则抛出 ValueError / OSError。"""
    root = Path(root)
    deleted = _material_trash(root, config)
    preview_source = _preview_source(relative, config)
    if str(relative) in deleted or (preview_source is not None and str(preview_source) in deleted):
        raise FileNotFoundError("资料已删除，可从回收站恢复")
    if check_deleted_assets and any(str(relative) in item["assets"] for item in deleted.values()):
        catalog = json.loads(_resolve(root, PurePosixPath("工作台/catalog.json")).read_text(encoding="utf-8"))
        if not any(item["path"] not in deleted and (str(relative) == item["path"] or str(relative) in item.get("assets", []))
                   for item in catalog.get("items", [])):
            raise FileNotFoundError("资源仅属于已删除资料")
    is_workspace = relative.is_relative_to(PurePosixPath("工作台"))
    is_asset = any(relative.is_relative_to(PurePosixPath(value)) for value in config.get("asset_roots", []))
    is_preview = preview_source is not None
    is_media = _bank_media(relative, config) or _exam_media(relative) or workspace_themes.servable(relative)
    if not (is_workspace or is_asset or is_preview or is_media or _source(relative, config, indexing=False)):
        raise ValueError("路径不在公开资料目录")
    suffix = relative.suffix.lower()
    if suffix not in STATIC or (is_asset and suffix in {".html", ".htm", ".pdf", ".md"}):
        raise ValueError("不允许的文件类型")
    if is_workspace and (suffix in {".pdf", ".pptx", ".potx", ".zip", ".md", ".mp3", ".mp4", ".webm", ".ogg", ".wav"}
                         or (suffix == ".json" and relative.as_posix() != "工作台/catalog.json"
                             and relative.parent not in SNAPSHOT_DIRS and relative.as_posix() != "工作台/主题/目录.json")):
        raise ValueError("工作台仅公开页面代码、显示资产及生成索引")
    # 只有资料原件可能放在冷数据根；工作台、预览、题图始终在仓库里。
    is_material = not (is_workspace or is_asset or is_preview or is_media)
    target = _material(Path(root), relative) if is_material else _resolve(Path(root), relative)
    if not stat.S_ISREG(target.stat().st_mode):
        raise ValueError("不允许目录浏览或特殊文件")
    if _bank_media(relative, config):
        revision = _deletion_revision(root, _bank_deletion_file(config))
        if revision:
            directory = json.loads(_resolve(root, PurePosixPath("工作台/题库/目录.json")).read_text(encoding="utf-8"))
            if directory.get("deletion_revision", "") != revision:
                raise ValueError("题库图片索引需要重建，请运行 workspace.py index")
            if str(relative) not in directory.get("media", []):
                raise FileNotFoundError("图片没有活动题目引用")
    # 删除状态与生成时不同就拒绝旧快照；重建失败或另一进程写入时也不能重新提供已删内容。
    if str(relative) in {"工作台/catalog.json", "工作台/catalog.js"}:
        payload = target.read_text(encoding="utf-8")
        if suffix == ".js":
            prefix = "window.WORKSPACE_CATALOG="
            if not payload.startswith(prefix):
                raise ValueError("资料脚本格式无效，请运行 workspace.py index")
            payload = payload[len(prefix):].strip().removesuffix(";")
        snapshot = json.loads(payload)
        if snapshot.get("deletion_revision", "") != _deletion_revision(root, MATERIAL_TRASH):
            raise ValueError("资料索引需要重建，请运行 workspace.py index")
    elif relative.parent in SNAPSHOT_DIRS and suffix == ".json":
        deletion_file = _bank_deletion_file(config)
        revision = _deletion_revision(root, deletion_file) if deletion_file else ""
        snapshot = json.loads(target.read_text(encoding="utf-8"))
        if snapshot.get("deletion_revision", "") != revision:
            raise ValueError("题库或考试快照需要重建，请运行 workspace.py index")
    return target


def save_material_state(root, config, payload, *, deleted):
    if not isinstance(payload, dict) or set(payload) != {"path"}:
        raise ApiError(400, "需要一个资料路径")
    try:
        relative = _relative(payload["path"], indexing=True)
        source = _source(relative, config, indexing=True)
        if source is None:
            raise ValueError("资料不在公开白名单")
        path = _material(Path(root), relative)
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError("只能删除或恢复已登记的资料文件")
    except (OSError, ValueError) as exc:
        raise ApiError(400, str(exc)) from None
    with _material_delete_lock(root):
        items = _material_trash(root, config)
        key = str(relative)
        changed = (key not in items) if deleted else (key in items)
        if deleted and changed:
            catalog = json.loads(_resolve(Path(root), PurePosixPath("工作台/catalog.json")).read_text(encoding="utf-8"))
            if not any(item.get("path") == key for item in catalog.get("items", [])):
                raise ApiError(400, "资料未登记到工作台")
            item = _item(root, path, key, source, config, load_manifest(root))
            items[key] = {"path": key, "title": item["title"], "assets": item.get("assets", [])}
        elif not deleted and changed:
            del items[key]
        if changed:
            _write_atomic(Path(root), MATERIAL_TRASH,
                          json.dumps({"version": 1, "items": [items[key] for key in sorted(items)]}, ensure_ascii=False, indent=2) + "\n")
    return {"path": key, "deleted": deleted, "changed": changed}


def save_bank_state(root, payload, *, deleted):
    if not isinstance(payload, dict) or set(payload) != {"id"} or not isinstance(payload["id"], str) or not BANK_ID.fullmatch(payload["id"]):
        raise ApiError(400, "需要一个有效题号")
    result = _qb_json(root, ["bank", "delete" if deleted else "restore", payload["id"]])
    if not result.get("ok"):
        raise ApiError(422, _qb_errors(result))
    return result["data"]


def trash_items(root, config):
    materials = [{"path": item["path"], "title": item["title"]} for item in _material_trash(root, config).values()]
    questions = []
    if config.get("question_bank") and (Path(root) / "qb").exists():
        result = _qb_json(root, ["bank", "trash"])
        if not result.get("ok"):
            raise ApiError(422, _qb_errors(result))
        questions = [{"id": item["id"], "title": item["title"]} for item in result["data"]["items"]]
    return {"materials": materials, "questions": questions}


def _qb_json(root, args, timeout=600):
    environment = os.environ.copy()
    # 服务器把私有资料根配置给工作台；把它传给 qb 子进程，避免回退到仓库内不存在的默认路径。
    if environment.get("WORKSPACE_PRIVATE_ROOT") and not environment.get("QB_PRIVATE_ROOT"):
        environment["QB_PRIVATE_ROOT"] = environment["WORKSPACE_PRIVATE_ROOT"]
    result = subprocess.run([sys.executable, str(Path(root) / "qb"), *args, "--json"],
                            cwd=root, capture_output=True, text=True, timeout=timeout, env=environment)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise ValueError(f"qb {' '.join(args[:2])} 输出无法解析: " + (result.stderr or result.stdout)[-300:]) from None


def _qb_errors(envelope):
    return "；".join(map(str, envelope.get("errors") or [])) or "qb 返回失败"


def _queue_with_subs(data):
    """qb 队列条目的小标签数组兜底：旧 qb / 旧数据没有 subs 字段时按空数组，网页不判读缺省。"""
    if not isinstance(data, dict):
        return data
    for entry in data.get("items") or []:
        if not isinstance(entry, dict):
            continue
        raw = entry.get("subs")
        entry["subs"] = list(dict.fromkeys(sub.strip() for sub in raw if isinstance(sub, str) and sub.strip())) \
            if isinstance(raw, list) else []
    return data


def _subs_clean(raw, *, allow_empty=False):
    """小标签数组校验：每个 ≤SUB_MAX_LEN 字的非空单行，去重按给出顺序；总数 ≤SUB_MAX_COUNT。"""
    if not isinstance(raw, list) or (not allow_empty and not 1 <= len(raw) <= SUB_MAX_COUNT) or (allow_empty and len(raw) > SUB_MAX_COUNT):
        raise ApiError(400, f"小标签须为 {'0' if allow_empty else '1'}–{SUB_MAX_COUNT} 个")
    subs = []
    for sub in raw:
        if not isinstance(sub, str) or not sub.strip() or len(sub.strip()) > SUB_MAX_LEN or any(c in sub for c in "\r\n"):
            raise ApiError(400, f"小标签无效：须为不超过 {SUB_MAX_LEN} 字的单行文本")
        subs.append(sub.strip())
    if len(subs) != len(set(subs)):
        raise ApiError(400, "小标签有重复")
    return subs


def label_queue(root, scope, confirmed=False, *, config=None):
    """标注队列：scope 收「前缀：章」（dx:1、b2:6、xb1:2、xb2:4、xb3:6）或 gz；旧 "1"-"5" 等同 dx:N（必修第一册）。"""
    config = config or load_config(root)
    chapters = {book["id"]: {chapter["n"] for chapter in book["chapters"]} for book in config["books"]}
    token = str(scope or "").strip()
    if re.fullmatch(r"\d", token):
        token = "dx:" + token
    if token == "gz":
        book_scope = "gz"
    else:
        match = re.fullmatch(r"([a-z]+[0-9]?)[:-](\d{1,2})", token)
        book_id, chapter = (BANK_PREFIX_BOOK.get(match[1]) if match else None), (int(match[2]) if match else None)
        if book_id is None or chapter not in chapters.get(book_id, set()):
            raise ApiError(400, "未知标注范围")
        book_scope = f"{match[1]}:{chapter}"
    envelope = _qb_json(root, ["classify", "queue", "--books", book_scope] + (["--include-confirmed"] if confirmed else []), timeout=300)
    if not envelope.get("ok"):
        raise ApiError(502, _qb_errors(envelope))
    return _queue_with_subs(envelope["data"])


def save_label(root, payload):
    """教师按需修改探究点（可带小标签数组），经 qb classify review --import 写回（by=teacher）。"""
    if not isinstance(payload, dict):
        raise ApiError(400, "请求格式无效")
    unknown = set(payload) - {"id", "lesson_id", "topic", "subs"}
    if unknown:
        raise ApiError(400, "未知字段：" + "、".join(sorted(unknown)))
    iid, lesson, topic = (payload.get(key) for key in ("id", "lesson_id", "topic"))
    if not isinstance(iid, str) or not BANK_ID.fullmatch(iid):
        raise ApiError(400, "题号无效")
    if not isinstance(lesson, str) or not LESSON_ID.fullmatch(lesson):
        raise ApiError(400, "课时无效")
    if not isinstance(topic, str) or not topic.strip() or len(topic) > 80 or any(c in topic for c in "\r\n"):
        raise ApiError(400, "探究点无效")
    subs = _subs_clean(payload.get("subs"), allow_empty=True) if "subs" in payload and payload["subs"] is not None else None
    with tempfile.TemporaryDirectory(prefix="workspace-label-") as temporary:
        sheet = Path(temporary) / "工作台标注.csv"
        with sheet.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["id", "教师改为", "确认", "备注", "教师课时"] + (["小标签"] if subs is not None else []))
            writer.writeheader()
            writer.writerow({"id": iid, "教师改为": topic.strip(), "确认": "1", "备注": "工作台教师修改", "教师课时": lesson,
                             **({"小标签": "|".join(subs)} if subs is not None else {})})
        envelope = _qb_json(root, ["classify", "review", "--import", str(sheet)], timeout=120)
    record = {"time": datetime.now().isoformat(timespec="seconds"), "id": iid, "lesson_id": lesson, "topic": topic.strip(),
              "ok": bool(envelope.get("ok")), "log_id": envelope.get("log_id"), "errors": envelope.get("errors") or [],
              **({"subs": subs} if subs is not None else {})}
    log = Path(root) / LABEL_LOG
    log.parent.mkdir(exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    if not envelope.get("ok"):
        raise ApiError(422, _qb_errors(envelope))
    result = {"id": iid, "lesson_id": lesson, "topic": topic.strip(), "topic_by": "teacher", "log_id": envelope.get("log_id")}
    if subs is not None:
        result["subs"] = subs
    return result


def label_item(root, iid):
    if not isinstance(iid, str) or not BANK_ID.fullmatch(iid):
        raise ApiError(400, "题号无效")
    envelope = _qb_json(root, ["classify", "queue", "--ids", iid, "--include-confirmed"], timeout=120)
    if not envelope.get("ok"):
        raise ApiError(422, _qb_errors(envelope))
    return _queue_with_subs(envelope["data"])


def label_topics(root):
    """标签本的完整词表（课时 → 探究点 → 小标签）：直读 分类/探究点.json，v0.2 条目没有 subs 按空数组。"""
    try:
        data = json.loads(_resolve(Path(root), VOCAB_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        raise ApiError(404, "探究点词表不可用：运行 qb classify vocab build 生成 分类/探究点.json") from None
    topics = data.get("topics") if isinstance(data, dict) else None
    if not isinstance(topics, list):
        raise ApiError(404, "探究点词表格式无效")
    lessons = {}
    for row in topics:
        if not isinstance(row, dict):
            continue
        lid, topic = row.get("lesson_id"), row.get("topic")
        if not isinstance(lid, str) or not LESSON_ID.fullmatch(lid):
            continue
        if not isinstance(topic, str) or not topic.strip() or len(topic) > 80 or any(char in topic for char in "\r\n"):
            continue
        lesson = lessons.setdefault(lid, {"lesson_id": lid,
                                          "section": row["section"] if isinstance(row.get("section"), str) else None,
                                          "title": row["lesson"] if isinstance(row.get("lesson"), str) else
                                          ("综合分类" if lid == "cx-comprehensive" else None),
                                          "topics": []})
        raw = row.get("subs")
        subs = list(dict.fromkeys(sub.strip() for sub in raw if isinstance(sub, str) and sub.strip()
                                  and len(sub.strip()) <= SUB_MAX_LEN and not any(c in sub for c in "\r\n"))) \
            if isinstance(raw, list) else []
        lesson["topics"].append({"topic": topic.strip(), "subs": subs})
    version = data.get("version")
    return {"version": version if isinstance(version, str) else None,
            "lessons": [lessons[lid] for lid in sorted(lessons)]}


def save_label_topic(root, payload):
    """网页教师新建探究点，复用 qb 的校验、写锁与词表写入。"""
    if not isinstance(payload, dict) or set(payload) - {"lesson_id", "topic"}:
        raise ApiError(400, "只接受课时与标签名称")
    lesson, topic = payload.get("lesson_id"), payload.get("topic")
    if not isinstance(lesson, str) or not LESSON_ID.fullmatch(lesson):
        raise ApiError(400, "课时无效")
    if (not isinstance(topic, str) or not topic.strip() or len(topic.strip()) > 60
            or topic.strip().startswith("-") or any(ord(c) < 32 or ord(c) == 127 for c in topic)):
        raise ApiError(400, "标签名称须为 1–60 字的单行文本，不能以 - 开头")
    envelope = _qb_json(root, ["classify", "topic-add", "--by", "teacher", "--", lesson, topic.strip()], timeout=120)
    if not envelope.get("ok"):
        raise ApiError(422, _qb_errors(envelope))
    return {"lesson_id": lesson, "topic": topic.strip(), "log_id": envelope.get("log_id")}


def label_subs_args(payload):
    """标签本词表维护 {action, lesson_id, topic, subs[], prune?} → qb classify subs 参数表（不经 shell）。"""
    if not isinstance(payload, dict):
        raise ApiError(400, "请求格式无效")
    unknown = set(payload) - {"action", "lesson_id", "topic", "subs", "prune"}
    if unknown:
        raise ApiError(400, "未知字段：" + "、".join(sorted(unknown)))
    action = payload.get("action")
    if action not in SUB_ACTIONS:
        raise ApiError(400, "操作无效")
    lesson = payload.get("lesson_id")
    if not isinstance(lesson, str) or not LESSON_ID.fullmatch(lesson):
        raise ApiError(400, "课时无效")
    topic = payload.get("topic")
    if not isinstance(topic, str) or not topic.strip() or len(topic) > 80 or any(c in topic for c in "\r\n"):
        raise ApiError(400, "探究点无效")
    subs = _subs_clean(payload.get("subs"))
    prune = payload.get("prune")
    if prune is not None and not isinstance(prune, bool):
        raise ApiError(400, "prune 只能是 true/false")
    if prune and action != "remove":
        raise ApiError(400, "prune 只适用于 remove")
    if action == "rename":
        if len(subs) != 2:
            raise ApiError(400, "改名需要旧名与新名两个小标签")
        if subs[0] == subs[1]:
            raise ApiError(400, "新旧小标签相同")
        return action, ["classify", "subs", "--rename", lesson, topic.strip(), *subs]
    args = ["classify", "subs", f"--{action}", lesson, topic.strip(), *subs]
    if prune:
        args.append("--prune")
    return action, args


def save_label_subs(root, payload):
    """标签本的小标签词表增删改，经 qb classify subs 写回（教师通道）；qb 拒绝（如仍被引用）原样 422 透传。"""
    action, args = label_subs_args(payload)
    envelope = _qb_json(root, args, timeout=120)
    record = {"time": datetime.now().isoformat(timespec="seconds"), "action": action, "lesson_id": payload["lesson_id"],
              "topic": payload["topic"].strip(), "subs": _subs_clean(payload["subs"]),
              "ok": bool(envelope.get("ok")), "log_id": envelope.get("log_id"), "errors": envelope.get("errors") or []}
    log = Path(root) / LABEL_LOG
    log.parent.mkdir(exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    if not envelope.get("ok"):
        raise ApiError(422, _qb_errors(envelope))
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    return dict(data, action=action, log_id=envelope.get("log_id"))


def exam_decision(payload):
    """校验网页题池决定 {exam, item, id, action, stars?}，返回 qb exam decide 的参数表（不经 shell）。"""
    if not isinstance(payload, dict):
        raise ApiError(400, "请求格式无效")
    exam, item, iid, action, stars = (payload.get(key) for key in ("exam", "item", "id", "action", "stars"))
    # fullmatch：`$` 允许结尾换行，这里必须整串匹配。
    if not isinstance(exam, str) or not EXAM_NAME.fullmatch(exam):
        raise ApiError(400, "考次无效")
    if not isinstance(item, str) or not EXAM_ITEM.fullmatch(item):
        raise ApiError(400, "试卷题号无效")
    if not isinstance(iid, str) or not BANK_ID.fullmatch(iid):
        raise ApiError(400, "题号无效")
    if action not in EXAM_ACTIONS:
        raise ApiError(400, "操作无效")
    if stars is not None and (isinstance(stars, bool) or not isinstance(stars, int) or not 1 <= stars <= 5):
        raise ApiError(400, "星级只能是 1–5")
    if action == "star" and stars is None:
        raise ApiError(400, "打星需要 1–5 星")
    if action == "reset" and stars is not None:
        raise ApiError(400, "恢复不带星级")
    args = ["exam", "decide", "--exam", exam, "--item", item, "--id", iid, "--action", action]
    return args + (["--stars", str(stars)] if stars is not None else [])


def save_exam_decision(root, payload):
    """教师在工作台上对题池候选的确认 / 排除 / 恢复 / 打星，经 qb exam decide 写回；工作台自身不写考试或题库文件。"""
    args = exam_decision(payload)
    envelope = _qb_json(root, args, timeout=120)
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    record = {"time": datetime.now().isoformat(timespec="seconds"), "exam": payload["exam"], "item": payload["item"], "id": payload["id"],
              "action": payload["action"], "stars": payload.get("stars"), "ok": bool(envelope.get("ok")), "status": data.get("status"),
              "label_written": bool(data.get("label_written")), "log_id": envelope.get("log_id"), "errors": envelope.get("errors") or []}
    log = Path(root) / EXAM_LOG
    log.parent.mkdir(exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    if not envelope.get("ok"):
        raise ApiError(422, _qb_errors(envelope))
    return dict(data, log_id=envelope.get("log_id"))


def exam_decision_state(root, config, payload):
    """决定写入后重建该考次快照，取回这道候选题、这道试卷题的题池摘要与目录条目；重建失败时如实返回原因。"""
    exam, item_id, iid = payload["exam"], payload["item"], payload["id"]
    empty = {"candidate": None, "pool": None, "summary": None, "bank_item": None, "entry": None, "feedback": None, "feedback_counts": None}
    try:
        summary, built = _build_exams(Path(root).resolve(), config, only=exam)
        snapshot = built.get(exam)
        if not snapshot:
            reason = next((error for error in summary.get("errors", []) if error.startswith(f"{exam}:")), None)
            return dict(empty, snapshot={"ok": False, "reason": reason or summary.get("reason") or "快照未重建"})
        item = next((row for row in snapshot["exam"].get("items") or [] if row.get("id") == item_id), {})
        directory = json.loads((_exam_output(Path(root)) / "目录.json").read_text(encoding="utf-8"))
        return {"candidate": next((row for row in item.get("candidates") or [] if row.get("id") == iid), None),
                "pool": item.get("pool"), "summary": snapshot["exam"].get("summary"), "bank_item": snapshot["bank_items"].get(iid),
                "feedback": snapshot["exam"].get("feedback", []), "feedback_counts": snapshot["exam"].get("feedback_counts", {}),
                "entry": next((row for row in directory["exams"] if row.get("exam") == exam), None),
                "snapshot": {"ok": True, "generated_at": snapshot["generated_at"]}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # 决定已经写入；快照没刷新只影响页面显示，不能让请求显示为失败。
        return dict(empty, snapshot={"ok": False, "reason": str(exc)[:300]})


def exam_decisions(payload):
    """网页批量题池决定 {exam, decisions:[…]} → (考次, 清洗后的条目)；payload 无 decisions 键返回 None（走旧单条路径）。

    只放行 qb 批量契约的白名单字段（item/id/action/stars/reason/confidence/relabel/below/resolve/review_revision）；
    by/writer 等身份字样一律丢弃——网页决定经 qb exam decide --batch 落盘，CLI 侧 writer 固定 teacher。"""
    if not isinstance(payload, dict):
        raise ApiError(400, "请求格式无效")
    if "decisions" not in payload:
        return None
    exam = payload.get("exam")
    if not isinstance(exam, str) or not EXAM_NAME.fullmatch(exam):
        raise ApiError(400, "考次无效")
    if set(payload) - {"exam", "decisions"}:
        raise ApiError(400, "批量决定只能有 exam 与 decisions")
    decisions = payload.get("decisions")
    if not isinstance(decisions, list) or not 1 <= len(decisions) <= DECISIONS_MAX:
        raise ApiError(400, f"decisions 须为 1–{DECISIONS_MAX} 条")
    entries = []
    for row in decisions:
        if not isinstance(row, dict):
            raise ApiError(400, "决定条目格式无效")
        item, iid, action = row.get("item"), row.get("id"), row.get("action")
        if not isinstance(item, str) or not EXAM_ITEM.fullmatch(item):
            raise ApiError(400, "试卷题号无效")
        if action not in EXAM_BATCH_ACTIONS:
            raise ApiError(400, "操作无效")
        if action in EXAM_DIRECTIVES:
            if iid is not None and (not isinstance(iid, str) or not BANK_ID.fullmatch(iid)):
                raise ApiError(400, "题号无效")
        elif not isinstance(iid, str) or not BANK_ID.fullmatch(iid):
            raise ApiError(400, "题号无效")
        stars = row.get("stars")
        if stars is not None and (isinstance(stars, bool) or not isinstance(stars, int) or not 0 <= stars <= 5):
            raise ApiError(400, "星级只能是 0–5（0 为清除星级）")
        if action == "star" and stars is None:
            raise ApiError(400, "打星需要 0–5 星（0 为清除星级）")
        if action in EXAM_NO_STARS and stars is not None:
            raise ApiError(400, f"{action} 不带星级")
        relabel = row.get("relabel")
        if relabel is not None and not isinstance(relabel, bool):
            raise ApiError(400, "relabel 只能是 true/false")
        if relabel and action not in ("confirm", "add"):
            raise ApiError(400, "relabel 只适用于 confirm/add")
        resolve, revision = row.get("resolve"), row.get("review_revision")
        if "resolve" in row and not isinstance(resolve, bool):
            raise ApiError(400, "resolve 只能是 true/false")
        if "review_revision" in row and (not isinstance(revision, str) or not REVIEW_REVISION.fullmatch(revision)):
            raise ApiError(400, "review_revision 须为 64 位十六进制版本")
        if resolve and (action not in ("confirm", "exclude") or revision is None):
            raise ApiError(400, "resolve 只适用于 confirm/exclude，且须带 review_revision")
        if revision is not None and not resolve:
            raise ApiError(400, "review_revision 只适用于 resolve=true")
        reason = row.get("reason")
        if reason is not None and (not isinstance(reason, str) or not reason.strip() or len(reason) > REASON_MAX
                                   or any(char in reason for char in "\r\n") or any(ord(char) < 32 for char in reason)):
            raise ApiError(400, f"理由须为不超过 {REASON_MAX} 字的单行文本")
        confidence = row.get("confidence")
        if confidence is not None and confidence not in EXAM_CONFIDENCE:
            raise ApiError(400, "置信度只能是 高/中/低")
        below = row.get("below")
        if below is not None and (isinstance(below, bool) or not isinstance(below, (int, float)) or not 0 <= below <= 100):
            raise ApiError(400, "exclude-below 阈值须为 0–100 的数值")
        if action == "exclude-below" and below is None:
            raise ApiError(400, "exclude-below 需要阈值 below")
        if below is not None and action != "exclude-below":
            raise ApiError(400, "below 只适用于 exclude-below")
        entry = {"item": item, "action": action}
        if iid is not None:
            entry["id"] = iid
        if stars is not None:
            entry["stars"] = stars
        if relabel:
            entry["relabel"] = True
        if reason is not None:
            entry["reason"] = reason.strip()
        if confidence is not None:
            entry["confidence"] = confidence
        if below is not None:
            entry["below"] = below
        if resolve is not None:
            entry["resolve"] = resolve
        if revision is not None:
            entry["review_revision"] = revision
        entries.append(entry)
    return exam, entries


def save_exam_decisions(root, exam, entries):
    """批量决定写临时 JSON 转调 qb exam decide --batch；文件锁与逐条语义在 qb 侧（CLI/MCP/网页共用），工作台不直接写决定文件。"""
    with tempfile.TemporaryDirectory(prefix="workspace-decide-") as temporary:
        sheet = Path(temporary) / "题池决定.json"
        sheet.write_text(json.dumps({"decisions": entries}, ensure_ascii=False), encoding="utf-8")
        envelope = _qb_json(root, ["exam", "decide", "--exam", exam, "--batch", str(sheet)], timeout=300)
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    record = {"time": datetime.now().isoformat(timespec="seconds"), "exam": exam, "batch": len(entries),
              "applied": data.get("applied", 0), "ok": bool(envelope.get("ok")),
              "log_id": envelope.get("log_id"), "errors": envelope.get("errors") or []}
    log = Path(root) / EXAM_LOG
    log.parent.mkdir(exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    if not envelope.get("ok"):
        raise ApiError(422, _qb_errors(envelope))
    return dict(data, log_id=envelope.get("log_id"))


def exam_items_state(root, config, exam, items):
    """批量决定 / 录入后重建该考次快照，取回所涉试卷题的题池、候选、题卡与目录条目；items=None 取整考次；重建失败时如实返回原因。"""
    empty = {"pools": None, "candidates": None, "bank_items": None, "summary": None, "entry": None, "feedback": None, "feedback_counts": None}
    try:
        summary, built = _build_exams(Path(root).resolve(), config, only=exam)
        snapshot = built.get(exam)
        if not snapshot:
            reason = next((error for error in summary.get("errors", []) if error.startswith(f"{exam}:")), None)
            return dict(empty, snapshot={"ok": False, "reason": reason or summary.get("reason") or "快照未重建"})
        wanted = set(items) if items is not None else None
        rows = [row for row in snapshot["exam"].get("items") or [] if wanted is None or row.get("id") in wanted]
        ids = {candidate.get("id") for row in rows for candidate in row.get("candidates") or []} - {None}
        bank_items = snapshot.get("bank_items") or {}
        directory = json.loads((_exam_output(Path(root)) / "目录.json").read_text(encoding="utf-8"))
        return {"pools": {row["id"]: row.get("pool") for row in rows},
                "candidates": {row["id"]: row.get("candidates") or [] for row in rows},
                "bank_items": {iid: bank_items[iid] for iid in ids if iid in bank_items},
                "summary": snapshot["exam"].get("summary"),
                "feedback": snapshot["exam"].get("feedback", []), "feedback_counts": snapshot["exam"].get("feedback_counts", {}),
                "entry": next((row for row in directory["exams"] if row.get("exam") == exam), None),
                "snapshot": {"ok": True, "generated_at": snapshot["generated_at"]}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # 写入已经成功；快照没刷新只影响页面显示，不能让请求显示为失败。
        return dict(empty, snapshot={"ok": False, "reason": str(exc)[:300]})


def read_exam_feedback(root, query):
    """只读公开反馈，分页与过滤由 qb 执行。"""
    if set(query) - {"exam", "state", "limit", "offset"} or any(len(values) != 1 for values in query.values()):
        raise ApiError(400, "反馈查询字段无效或重复")
    exam = (query.get("exam") or [""])[0]
    state = (query.get("state") or ["open"])[0]
    limit, offset = (query.get("limit") or ["20"])[0], (query.get("offset") or ["0"])[0]
    if exam and not EXAM_NAME.fullmatch(exam):
        raise ApiError(400, "考次无效")
    if state not in FEEDBACK_STATES or not limit.isascii() or not limit.isdigit() or len(limit) > 3 or not 1 <= int(limit) <= 200:
        raise ApiError(400, "state 无效或 limit 须为 1–200")
    if not offset.isascii() or not offset.isdigit() or len(offset) > 9:
        raise ApiError(400, "offset 须为非负整数")
    args = ["exam", "feedback", "--state", state, "--limit", limit, "--offset", offset]
    if exam:
        args += ["--exam", exam]
    envelope = _qb_json(root, args)
    if not envelope.get("ok"):
        raise ApiError(422, _qb_errors(envelope))
    return envelope.get("data")


def save_exam_feedback(root, payload):
    """仅保存教师理由，经 CLI 严格字段契约；已保存的回执直接返回，不重建题池。"""
    if not isinstance(payload, dict) or set(payload) != {"exam", "updates"}:
        raise ApiError(400, "反馈请求只能有 exam 与 updates")
    exam, updates = payload["exam"], payload["updates"]
    if not isinstance(exam, str) or not EXAM_NAME.fullmatch(exam):
        raise ApiError(400, "考次无效")
    if not isinstance(updates, list) or not 1 <= len(updates) <= 200:
        raise ApiError(400, "updates 须为 1–200 条")
    for row in updates:
        if not isinstance(row, dict) or set(row) != {"id", "action", "expected_revision", "teacher_reason"}:
            raise ApiError(400, "反馈条目只能有 id/action/expected_revision/teacher_reason")
        if not isinstance(row["id"], str) or not FEEDBACK_ID.fullmatch(row["id"]) or row["action"] != "reason":
            raise ApiError(400, "反馈编号无效或 action 不是 reason")
        if type(row["expected_revision"]) is not int or row["expected_revision"] < 1:
            raise ApiError(400, "expected_revision 须为正整数")
        reason = row["teacher_reason"]
        if not isinstance(reason, str) or len(reason) > 2000 or any((ord(c) < 32 and c not in "\n\t") or ord(c) == 127 for c in reason):
            raise ApiError(400, "teacher_reason 须为不超过 2000 字的文本")
    with tempfile.TemporaryDirectory(prefix="workspace-feedback-") as temporary:
        sheet = Path(temporary) / "反馈理由.json"
        sheet.write_text(json.dumps({"updates": updates}, ensure_ascii=False), encoding="utf-8")
        return _exam_qb_call(root, ["exam", "feedback", "--exam", exam, "--batch", str(sheet)],
                             {"action": "feedback-reason", "exam": exam, "batch": len(updates)})


VOCAB_FILE = PurePosixPath("分类/探究点.json")


def exam_topics(root):
    """整题标签弹层的两级词表（课时 → 探究点）：只读 qb 分类词表，非法条目跳过。"""
    try:
        data = json.loads(_resolve(Path(root), VOCAB_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        raise ApiError(404, "探究点词表不可用：运行 qb classify vocab build 生成 分类/探究点.json") from None
    topics = data.get("topics") if isinstance(data, dict) else None
    if not isinstance(topics, list):
        raise ApiError(404, "探究点词表格式无效")
    lessons = {}
    for row in topics:
        if not isinstance(row, dict):
            continue
        lid, topic = row.get("lesson_id"), row.get("topic")
        if not isinstance(lid, str) or not LESSON_ID.fullmatch(lid):
            continue
        if not isinstance(topic, str) or not topic.strip() or len(topic) > 80 or any(char in topic for char in "\r\n"):
            continue
        lesson = lessons.setdefault(lid, {"lesson_id": lid,
                                          "section": row["section"] if isinstance(row.get("section"), str) else None,
                                          "title": row["lesson"] if isinstance(row.get("lesson"), str) else None,
                                          "topics": []})
        lesson["topics"].append(topic)
    version = data.get("version")
    return {"version": version if isinstance(version, str) else None,
            "lessons": [lessons[lid] for lid in sorted(lessons)]}


def exam_edit_args(payload):
    """整题标签修改 → qb exam edit 参数表；网页修改固定写入教师标签。"""
    if not isinstance(payload, dict):
        raise ApiError(400, "请求格式无效")
    unknown = set(payload) - {"exam", "item", "lesson_id", "topic", "unmatched"}
    if unknown:
        raise ApiError(400, "未知字段：" + "、".join(sorted(unknown)))
    exam, item, lesson, topic = (payload.get(key) for key in ("exam", "item", "lesson_id", "topic"))
    unmatched = payload.get("unmatched", False)
    if not isinstance(unmatched, bool):
        raise ApiError(400, "unmatched 只能是 true 或 false")
    if not isinstance(exam, str) or not EXAM_NAME.fullmatch(exam):
        raise ApiError(400, "考次无效")
    if not isinstance(item, str) or not EXAM_ITEM.fullmatch(item):
        raise ApiError(400, "试卷题号无效")
    if unmatched:
        if lesson is not None or topic is not None:
            raise ApiError(400, "unmatched 与 lesson_id/topic 不能同时给（词表里有合适探究点就直改，没有才标未匹配）")
        return exam, item, ["exam", "edit", "--exam", exam, "--item", item, "--unmatched", "--by", "teacher"]
    if not isinstance(lesson, str) or not LESSON_ID.fullmatch(lesson):
        raise ApiError(400, "课时无效")
    if not isinstance(topic, str) or not topic.strip() or len(topic) > 80 or any(char in topic for char in "\r\n"):
        raise ApiError(400, "探究点无效")
    args = ["exam", "edit", "--exam", exam, "--item", item, "--lesson-id", lesson, "--topic", topic.strip(), "--by", "teacher"]
    return exam, item, args


def exam_label_approve_args(payload):
    """校验教师采纳 AI 标签请求，只接收考次与试卷题号。"""
    if not isinstance(payload, dict):
        raise ApiError(400, "请求格式无效")
    unknown = set(payload) - {"exam", "item"}
    if unknown:
        raise ApiError(400, "未知字段：" + "、".join(sorted(unknown)))
    exam, item = payload.get("exam"), payload.get("item")
    if not isinstance(exam, str) or not EXAM_NAME.fullmatch(exam):
        raise ApiError(400, "考次无效")
    if not isinstance(item, str) or not EXAM_ITEM.fullmatch(item):
        raise ApiError(400, "试卷题号无效")
    return exam, item


def approve_exam_label(root, config, payload):
    """把考次中 AI 给出的标签落为教师标签，再重建题池与快照。

    标签先从 qb exam show 读取，避免客户端提交任意课时/探究点冒充 AI 建议。
    """
    exam, item = exam_label_approve_args(payload)
    shown = _qb_json(root, ["exam", "show", "--exam", exam], timeout=120)
    if not shown.get("ok") or not isinstance(shown.get("data"), dict):
        raise ApiError(422, _qb_errors(shown))
    source = next((row for row in shown["data"].get("items") or []
                   if isinstance(row, dict) and row.get("id") == item), None)
    if source is None:
        raise ApiError(404, f"考次中没有题号 {item}")
    topic, lesson, by = source.get("topic"), source.get("lesson_id"), source.get("topic_by")
    if by != "agent" or not isinstance(topic, str) or not topic.strip() or not isinstance(lesson, str) or not lesson.strip():
        raise ApiError(409, "这道题没有可审核的 AI 标签")
    args = ["exam", "edit", "--exam", exam, "--item", item,
            "--lesson-id", lesson, "--topic", topic.strip(), "--by", "teacher"]
    result = _exam_qb_call(root, args, {"action": "label-approve", "exam": exam, "item": item,
                                         "lesson_id": lesson, "topic": topic.strip(), "by": "teacher"})
    try:
        rebuilt = _exam_qb_call(root, ["exam", "pool", "--exam", exam],
                                {"action": "pool-rebuild", "exam": exam, "reason": "label-approve"})
        state = exam_items_state(root, config, exam, None)
        return {"exam": exam, "item": item, "label": result, "pool": rebuilt, "pool_rebuilt": True, **state}
    except (ApiError, OSError, ValueError, subprocess.SubprocessError) as exc:
        # 标签已保存；题池失败时明确返回部分成功，避免重复点击覆盖已采纳标签。
        return {"exam": exam, "item": item, "label": result, "pool_rebuilt": False,
                "pool_error": str(exc)[:300],
                "snapshot": {"ok": False, "reason": "标签已保存，题池更新失败：" + str(exc)[:300]}}


def _exam_qb_call(root, args, record):
    """转调 qb 并补一行工作台题池日志；qb 失败 422 透传。"""
    envelope = _qb_json(root, args, timeout=600)
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    record = {**record, "time": datetime.now().isoformat(timespec="seconds"), "ok": bool(envelope.get("ok")),
              "log_id": envelope.get("log_id"), "errors": envelope.get("errors") or []}
    log = Path(root) / EXAM_LOG
    log.parent.mkdir(exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    if not envelope.get("ok"):
        raise ApiError(422, _qb_errors(envelope))
    return dict(data, log_id=envelope.get("log_id"))


def exam_pool_rebuild_args(payload):
    """校验只含考次的请求 {exam}，用于重建题池或刷新派生快照。"""
    if not isinstance(payload, dict):
        raise ApiError(400, "请求格式无效")
    unknown = set(payload) - {"exam"}
    if unknown:
        raise ApiError(400, "未知字段：" + "、".join(sorted(unknown)))
    exam = payload.get("exam")
    if not isinstance(exam, str) or not EXAM_NAME.fullmatch(exam):
        raise ApiError(400, "考次无效")
    return exam


def exam_pool_add_args(payload):
    """校验网页录入新题 {exam, item, stem_latex, type, difficulty, …}，返回 (考次, 试卷题号, qb exam pool-add 参数表)。
    网页代表教师录入，参数表不带也不接受任何 by/writer 字样（CLI 侧 writer 默认 teacher）。"""
    if not isinstance(payload, dict):
        raise ApiError(400, "请求格式无效")
    unknown = set(payload) - {"exam", "item", "stem_latex", "options_latex", "type", "difficulty", "full",
                              "answer_latex", "solution_latex", "note"}
    if unknown:
        raise ApiError(400, "未知字段：" + "、".join(sorted(unknown)))
    exam, item = payload.get("exam"), payload.get("item")
    if not isinstance(exam, str) or not EXAM_NAME.fullmatch(exam):
        raise ApiError(400, "考次无效")
    if not isinstance(item, str) or not EXAM_ITEM.fullmatch(item):
        raise ApiError(400, "试卷题号无效")
    stem = payload.get("stem_latex")
    if not isinstance(stem, str) or not stem.strip() or len(stem) > POOL_ADD_TEXT_MAX:
        raise ApiError(400, f"题干 LaTeX 不能为空，且不超过 {POOL_ADD_TEXT_MAX} 字")
    kind, difficulty = payload.get("type"), payload.get("difficulty")
    if kind not in POOL_ADD_TYPES:
        raise ApiError(400, "题型只能是 " + "/".join(POOL_ADD_TYPES))
    if difficulty not in POOL_ADD_DIFFICULTIES:
        raise ApiError(400, "难度只能是 " + "/".join(POOL_ADD_DIFFICULTIES))
    full = payload.get("full")
    if full is not None and (isinstance(full, bool) or not isinstance(full, (int, float)) or not 0 < full <= 150):
        raise ApiError(400, "满分须大于 0 且不超过 150")
    args = ["exam", "pool-add", "--exam", exam, "--item", item, "--stem-latex", stem.strip()]
    options = payload.get("options_latex")
    if options is not None and (not isinstance(options, str) or len(options) > POOL_ADD_TEXT_MAX):
        raise ApiError(400, f"选项 LaTeX 不超过 {POOL_ADD_TEXT_MAX} 字")
    lines = [line.strip() for line in (options or "").splitlines() if line.strip()]
    if kind in ("选择题", "单选题", "多选题"):
        if len(lines) != 4:
            raise ApiError(400, "选择题须填写四个非空选项，每行一个")
        cleaned = [re.sub(r"^" + label + r"[.．]\s*", "", line).strip() for label, line in zip("ABCD", lines)]
        if any(not line for line in cleaned):
            raise ApiError(400, "选择题须填写四个非空选项，每行一个")
        # 固定前缀在引擎中去除，避免负数或以 -- 开头的题面被 CLI 当成参数。
        args += ["--options-latex", *(label + ". " + line for label, line in zip("ABCD", cleaned))]
    elif lines:
        raise ApiError(400, "填空、解答等非选择题须留空选项")
    args += ["--type", kind, "--difficulty", difficulty]
    if full is not None:
        args += ["--full", f"{full:g}"]
    for field, flag in (("answer_latex", "--answer-latex"), ("solution_latex", "--solution-latex")):
        value = payload.get(field)
        if value is not None:
            if not isinstance(value, str) or len(value) > POOL_ADD_TEXT_MAX:
                raise ApiError(400, f"答案与解析 LaTeX 不超过 {POOL_ADD_TEXT_MAX} 字")
            if value.strip():
                args += [flag, value.strip()]
    note = payload.get("note")
    if note is not None:
        if (not isinstance(note, str) or not note.strip() or len(note) > POOL_ADD_NOTE_MAX
                or any(char in note for char in "\r\n") or any(ord(char) < 32 for char in note)):
            raise ApiError(400, f"备注须为不超过 {POOL_ADD_NOTE_MAX} 字的单行文本")
        args += ["--note", note.strip()]
    return exam, item, args


def save_exam_pool_add(root, exam, item, args):
    """教师录入新题挂入题池，经 qb exam pool-add 写回；工作台自身不写题库或考试文件。"""
    envelope = _qb_json(root, args, timeout=300)
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    record = {"time": datetime.now().isoformat(timespec="seconds"), "exam": exam, "item": item, "id": data.get("id"),
              "action": "pool-add", "ok": bool(envelope.get("ok")),
              "log_id": envelope.get("log_id"), "errors": envelope.get("errors") or []}
    log = Path(root) / EXAM_LOG
    log.parent.mkdir(exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    if not envelope.get("ok"):
        raise ApiError(422, _qb_errors(envelope))
    return dict(data, log_id=envelope.get("log_id"))


def _xelatex():
    found = shutil.which("xelatex")
    for candidate in (found, "/Library/TeX/texbin/xelatex", "/usr/bin/xelatex"):
        if candidate and Path(candidate).exists():
            return candidate
    raise ApiError(503, "本机没有 XeLaTeX，无法生成 PDF；可以先下载 LaTeX")


BASKET_TEXT = re.compile(r"^[^\x00-\x1f\x7f]{0,60}$")


def basket_args(root, ids, mode, template=None, title=None, subtitle=None, source=True):
    """选题篮导出的 qb bank tex 参数与文件名。template 缺省用 dailytest3；
    source=False 时不括注出处，并去掉题干与小问里的原题出处（qb --strip-origin）。标题、副标题以 --选项=值 传，qb 负责转义。"""
    version = "学生版" if mode == "student" else "教师版"
    template = template or "dailytest3"
    themes = {theme["id"]: theme for theme in workspace_themes.load_latex_themes(root)[0]}
    if template not in themes:
        raise ApiError(400, "没有这套 LaTeX 主题")
    for value, limit in ((title, 40), (subtitle, 60)):
        if value is not None and (not isinstance(value, str) or len(value) > limit or not BASKET_TEXT.match(value)):
            raise ApiError(400, f"标题不超过 40 字、副标题不超过 60 字，且不能有换行")
    args = ["bank", "tex", *ids, "--mode", mode, "--template", template, "--source" if source else "--strip-origin"]
    if title and title.strip():
        args.append("--title=" + title.strip())
    if subtitle and subtitle.strip():
        args.append("--subtitle=" + subtitle.strip())
    shown = (title or "").strip() or themes[template]["default_title"]
    return args, _download_name(f"{shown}_{version}", "选题篮", "").strip()


def export_basket(root, config, ids, mode, fmt, template=None, title=None, subtitle=None, source=True):
    """选题篮导出：PDF 编译并拒绝缺字；LaTeX 连同题图和主题依赖打包。"""
    ids = list(dict.fromkeys(ids))
    if not ids or len(ids) > BASKET_MAX or not all(BANK_ID.match(iid) for iid in ids):
        raise ApiError(400, f"题号无效或超过 {BASKET_MAX} 道")
    if mode not in {"student", "teacher"} or fmt not in {"pdf", "tex"}:
        raise ApiError(400, "导出版本或格式无效")
    template = template or "dailytest3"
    args, name = basket_args(root, ids, mode, template, title, subtitle, source)
    temporary = Path(tempfile.mkdtemp(prefix="workspace-basket-")).resolve()
    try:
        tex = temporary / "basket.tex"          # 编译用固定的文件名（标题里可能有空格、括号）；下载时才用 name
        envelope = _qb_json(root, [*args, "--out", str(tex)], timeout=120)
        if not envelope.get("ok") or not tex.exists():
            raise ApiError(422, _qb_errors(envelope))
        text = tex.read_text(encoding="utf-8")
        figures = set(re.findall(r"\\includegraphics\*?\s*(?:\[[^\]]*\]\s*)?\{([^{}]+)\}", text))
        media = (envelope.get("data") or {}).get("media", [])
        if not isinstance(media, list):
            raise ApiError(422, "题图清单无效，请更新 qb 后重试")
        sources = {}
        for entry in media:
            try:
                ref, relative = _relative(entry["ref"]), _relative(entry["path"])
                if ref.parent != PurePosixPath("media") or not _bank_media(relative, config):
                    raise ValueError("题图不在公开题库范围内")
                target = _resolve(Path(root), relative)
                if not target.is_file() or (str(ref) in sources and sources[str(ref)] != target):
                    raise ValueError("题图缺失或重名")
                sources[str(ref)] = target
            except (KeyError, TypeError, OSError, ValueError):
                raise ApiError(422, "题图清单含缺失、越界或重名文件") from None
        if set(sources) != figures:
            raise ApiError(422, "题图清单与 LaTeX 引用不一致，请更新 qb 后重试")
        try:
            themes = {theme["id"]: theme for theme in workspace_themes.load_latex_themes(root)[0]}
            expected = workspace_themes.latex_asset_paths(Path(root) / workspace_themes.LATEX_DIR / template, themes[template])
            assets = (envelope.get("data") or {}).get("assets", [])
            if not isinstance(assets, list) or len(assets) != len(expected):
                raise ValueError("主题依赖清单不完整")
            seen = set()
            for entry in assets:
                ref, relative = entry["ref"], _relative(entry["path"])
                if (ref not in expected or ref in seen
                        or relative != PurePosixPath(workspace_themes.LATEX_DIR) / template / ref
                        or _resolve(Path(root), relative) != expected[ref]):
                    raise ValueError("主题依赖越界或重名")
                seen.add(ref)
                sources[ref] = expected[ref]
            for ref, target in sources.items():
                destination = temporary / ref
                if destination.resolve() != destination or (destination.exists()
                        and (not destination.is_file() or destination.read_bytes() != target.read_bytes())):
                    raise ValueError("导出目录已有链接或不同内容的同名文件")
        except (KeyError, TypeError, OSError, ValueError):
            raise ApiError(422, "主题依赖或导出文件含缺失、越界或重名文件") from None
        for ref, target in sources.items():
            destination = temporary / ref
            destination.parent.mkdir(exist_ok=True)
            if not destination.exists():
                shutil.copyfile(target, destination)
        if media:
            text = re.sub(r"^\\graphicspath\{.*\}$", lambda _: "\\graphicspath{{./}}", text, count=1, flags=re.M)
            tex.write_text(text, encoding="utf-8")
        if fmt == "pdf":
            command = [_xelatex(), "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape", tex.name]
            try:
                result = subprocess.run(command, cwd=temporary, capture_output=True, text=True, timeout=240)
            except subprocess.TimeoutExpired:
                raise ApiError(504, "PDF 编译超时") from None
            log = (temporary / "basket.log").read_text(encoding="utf-8", errors="replace") if (temporary / "basket.log").exists() else ""
            pdf = temporary / "basket.pdf"
            if result.returncode != 0 or not pdf.exists():
                lines = [line for line in log.splitlines() if line.startswith("!")][:3]
                raise ApiError(422, "PDF 编译失败：" + ("；".join(lines) or (result.stdout or "")[-200:]))
            if "Missing character" in log:
                raise ApiError(422, "PDF 有缺字，已停止导出；请改用 LaTeX 核对")
            return pdf.read_bytes(), f"{name}.pdf", "application/pdf"
        if not sources:
            return text.encode("utf-8"), f"{name}.tex", "application/x-tex; charset=utf-8"
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(f"{name}/{name}.tex", text)
            for ref in sources:
                archive.write(temporary / ref, f"{name}/{ref}")
        return buffer.getvalue(), f"{name}.zip", "application/zip"
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def _zip_members(root, config, paths):
    """打包下载只接受目录中已登记的资料；HTML 课件附带其引用的本地资源。"""
    catalog = json.loads(_resolve(Path(root), PurePosixPath("工作台/catalog.json")).read_text(encoding="utf-8"))
    by_path = {item["path"]: item for item in catalog.get("items", [])}
    if not isinstance(paths, list) or not paths or not all(isinstance(path, str) for path in paths):
        raise ApiError(400, "没有要打包的资料")
    members, seen, total = [], set(), 0
    for path in paths:
        item = by_path.get(path)
        if not item:
            raise ApiError(400, f"不在资料目录中：{path}")
        for relative in (path, *item.get("assets", [])):
            if relative in seen:
                continue
            target = _servable(root, config, _relative(relative, assets=True))
            seen.add(relative)
            members.append((relative, target))
            total += target.stat().st_size
    if len(members) > ZIP_MAX_FILES or total > ZIP_MAX_BYTES:
        raise ApiError(413, "资料太多，请先筛选后再打包")
    strip = all(relative.startswith("教学资料/") for relative, _ in members)
    return [(relative.removeprefix("教学资料/") if strip else relative, target) for relative, target in members], total


def _disposition(filename, inline=False):
    stem, suffix = os.path.splitext(filename)
    fallback = (re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_") or "download") + re.sub(r"[^A-Za-z0-9.]", "", suffix)
    return f"{'inline' if inline else 'attachment'}; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _download_name(value, default, suffix):
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", " ", value or "").strip()[:80] or default
    return name if name.endswith(suffix) else name + suffix


def _host_rules(entries):
    rules = set()
    for entry in entries:
        entry = entry.strip().lower()
        if entry:
            host = urlsplit("//" + entry)
            rules.add((host.hostname, host.port))
    return rules


def make_handler(root=ROOT, *, credentials=None, allowed_hosts=(), base_path="/", mcp=None):
    """单用户内存会话；base_path 是可信反代的外部前缀，代理须剥掉此前缀；mcp 为 (本机 MCP 地址, 令牌) 时开放 /api/mcp。"""
    if not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*", base_path):
        raise ValueError("base-path 必须是 / 或 /demo/ 这样的固定路径")
    root = Path(root).resolve()
    config = load_config(root)
    rules = _host_rules(allowed_hosts)
    # ponytail: 单用户会话仅存在内存，重启即失效；出现多进程部署需求时再共享会话存储。
    auth_lock, sessions, failures, recent_failures = threading.RLock(), {}, {}, deque()
    session_lifetime = 12 * 60 * 60
    home_path = base_path + "工作台/index.html"
    public_assets = {"/工作台/login.css": "text/css", "/工作台/login.js": "application/javascript"}
    # write_lock 串行化所有写题库/考试文件的 qb 调用；exam_lock 串行化考试快照的重建与写出。
    write_lock, exam_lock, refresh = threading.Lock(), threading.Lock(), {"timer": None, "lock": threading.Lock()}

    def refresh_snapshots():
        with write_lock:
            build_bank(root, config)
            # 教师标签优先于 AI 标签；先重建叶题池，再刷新考试快照。
            rebuild_exam_pools(root, config)
            with exam_lock:
                build_exams(root, config)

    def refresh_after_change(bank):
        warnings = []
        # 修改已经持久化：重建失败只报刷新警告，不能让客户端误以为写入没有发生。
        builders = [("题库", lambda: build_bank(root, config)), ("考试", lambda: build_exams(root, config))] if bank else [("资料", lambda: build_catalog(root))]
        builders.append(("搜索", lambda: workspace_search.build_search(root)))
        for name, build in builders:
            try:
                result = build()
                if result.get("ok") is False:
                    warnings.append(f"{name}索引更新失败：" + str(result.get("reason") or result.get("errors") or "请重新运行 index")[:300])
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as exc:
                warnings.append(f"{name}索引更新失败：{str(exc)[:300]}")
        return warnings

    def schedule_bank_refresh():
        # 标注写回后稍等片刻刷新题库与考试只读快照，连续标注只刷新一次。
        with refresh["lock"]:
            if refresh["timer"]:
                refresh["timer"].cancel()
            refresh["timer"] = threading.Timer(4.0, refresh_snapshots)
            refresh["timer"].daemon = True
            refresh["timer"].start()

    class Handler(SimpleHTTPRequestHandler):
        def _host_allowed(self):
            try:
                if len(self.headers.get_all("Host", [])) != 1:
                    return False
                host = urlsplit("//" + self.headers.get("Host", ""))
                if host.username is not None or host.password is not None or host.path or host.query or host.fragment:
                    return False
                name = (host.hostname or "").lower()
                if (name, host.port) in rules or (name, None) in rules:
                    return True
                return name in LOOPBACK and (host.port or 80) == self.server.server_port
            except ValueError:
                return False

        def _trusted_proxy(self):
            host = urlsplit("//" + self.headers.get("Host", ""))
            name = (host.hostname or "").lower()
            return self.client_address[0] in LOOPBACK and ((name, host.port) in rules or (name, None) in rules)

        def _secure_request(self):
            return self._trusted_proxy() and self.headers.get("X-Forwarded-Proto", "").lower() == "https"

        def _session_token(self):
            try:
                cookie = SimpleCookie(self.headers.get("Cookie", ""))
                return cookie["workspace_session"].value if "workspace_session" in cookie else ""
            except CookieError:
                return ""

        def _rate_limited(self, failed=False):
            now = time.monotonic()
            peer = (self.headers.get("X-Real-IP") if self._trusted_proxy() else None) or self.client_address[0]
            with auth_lock:
                while recent_failures and recent_failures[0] <= now - 60:
                    recent_failures.popleft()
                for key in list(failures):
                    failures[key] = [stamp for stamp in failures[key] if stamp > now - 60]
                    if not failures[key]:
                        failures.pop(key)
                limited = len(failures.get(peer, [])) >= 10 or len(recent_failures) >= 100 or len(failures) >= 1024
                if failed and not limited:
                    failures.setdefault(peer, []).append(now)
                    recent_failures.append(now)
                return limited

        def _credentials_match(self, user, password):
            if not isinstance(user, str) or not isinstance(password, str):
                return False
            try:
                return bool(hmac.compare_digest(user.encode(), credentials[0].encode()) &
                            hmac.compare_digest(password.encode(), credentials[1].encode()))
            except UnicodeEncodeError:
                return False

        def _password_status(self, user, password):
            # 检查与失败计数在同一把锁内，并发请求不能一起穿过剩余次数。
            with auth_lock:
                if self._rate_limited():
                    return 429
                if self._credentials_match(user, password):
                    return 200
                self._rate_limited(failed=True)
                return 401

        def _authorized(self):
            if not credentials:
                return True
            now, token = time.monotonic(), self._session_token()
            with auth_lock:
                for key in list(sessions):
                    if sessions[key] <= now:
                        sessions.pop(key)
                if token in sessions:
                    return True
            # 显式 Basic 兼容脚本；浏览器缓存的 Basic 不能让已退出的用户自动重新登录。
            header = self.headers.get("Authorization", "")
            if not header.startswith("Basic ") or self.headers.get("Sec-Fetch-Mode"):
                return False
            try:
                user, _, password = base64.b64decode(header[6:], validate=True).decode("utf-8").partition(":")
            except (ValueError, UnicodeDecodeError):
                user = password = ""
            return self._password_status(user, password) == 200

        def _guard(self):
            if not self._host_allowed():
                self.send_error(403)
                return False
            path = unquote(urlsplit(self.path).path)
            if path in {"/api/health", "/api/session", "/api/login", "/api/logout", "/login"} or path in public_assets:
                return True
            if mcp and path in MCP_PATHS:  # 令牌在 _mcp_proxy 里核对
                return True
            # MCP 令牌只能用于 /api/mcp。资料与上传接口需要网页登录。
            if not self._authorized():
                if (self.command == "GET" and (not self.headers.get("Authorization") or self.headers.get("Sec-Fetch-Mode"))
                        and (path == "/" or path.endswith((".html", ".htm")))):
                    self._redirect(base_path + "login")
                else:
                    self._json(401, {"ok": False, "errors": ["请先登录"]})
                return False
            return True

        def _same_origin(self):
            try:
                origin = urlsplit(self.headers.get("Origin") or self.headers.get("Referer") or "")
                return (origin.scheme == ("https" if self._secure_request() else "http") and
                        origin.netloc.lower() == self.headers.get("Host", "").lower() and
                        self.headers.get("Sec-Fetch-Site") != "cross-site")
            except ValueError:
                return False

        def _json(self, status, payload, headers=()):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            for key, value in headers:
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _redirect(self, path):
            self.send_response(302)
            self.send_header("Location", quote(path, safe="/"))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _session_cookie(self, token, age):
            cookie = SimpleCookie()
            cookie["workspace_session"] = token
            cookie["workspace_session"]["path"] = base_path
            cookie["workspace_session"]["max-age"] = str(age)
            cookie["workspace_session"]["httponly"] = True
            cookie["workspace_session"]["samesite"] = "Lax"
            if self._secure_request():
                cookie["workspace_session"]["secure"] = True
            return cookie.output(header="").strip()

        def _login_resource(self, path):
            if path == "/login" and self._authorized():
                return self._redirect(home_path)
            relative = "工作台/login.html" if path == "/login" else path.lstrip("/")
            try:
                body = _resolve(root, PurePosixPath(relative)).read_bytes()
            except (OSError, ValueError):
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", public_assets.get(path, "text/html") + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self'; script-src 'self'; img-src data:; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _login(self):
            payload = self._json_payload(4096)
            if not isinstance(payload, dict):
                raise ApiError(400, "需要登录信息")
            if not credentials:
                return self._json(200, {"ok": True, "data": {"redirect": home_path}})
            status = self._password_status(payload.get("username"), payload.get("password"))
            if status == 429:
                return self._json(429, {"ok": False, "errors": ["登录尝试过多，请稍后再试"]}, [("Retry-After", "60")])
            if status != 200:
                raise ApiError(401, "账号或密码不正确")
            now, token = time.monotonic(), secrets.token_urlsafe(32)
            with auth_lock:
                for key in list(sessions):
                    if sessions[key] <= now or key == self._session_token():
                        sessions.pop(key)
                if len(sessions) >= 32:
                    sessions.pop(min(sessions, key=sessions.get))
                sessions[token] = now + session_lifetime
            return self._json(200, {"ok": True, "data": {"redirect": home_path}},
                              [("Set-Cookie", self._session_cookie(token, session_lifetime))])

        def _logout(self):
            self._json_payload(4096)
            with auth_lock:
                sessions.pop(self._session_token(), None)
            return self._json(200, {"ok": True, "data": {"redirect": base_path + "login"}},
                              [("Set-Cookie", self._session_cookie("", 0))])

        def _attachment(self, payload, filename, content_type, inline=False):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", _disposition(filename, inline=inline))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _body(self, limit):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "Content-Length 无效") from None
            if length <= 0 or length > limit:
                raise ApiError(413 if length > limit else 400, "请求内容为空或过大")
            return self.rfile.read(length)

        def _json_payload(self, limit=65536):
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                raise ApiError(415, "需要 JSON")
            try:
                return json.loads(self._body(limit))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ApiError(400, "JSON 无法解析") from None

        def _drain(self, length):
            """出错时读掉还没读的正文，客户端才收得到这条错误；超过上限的不读，回完就断开。"""
            remaining = length if 0 < length <= UPLOAD_MAX else 0
            while remaining:
                chunk = self.rfile.read(min(1 << 20, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            if length > UPLOAD_MAX:
                self.close_connection = True

        def _upload(self, query):
            """POST /api/material/upload?name=&book=&chapter=&type=[&replace=1]，正文就是文件本身（不用 multipart）。
            大文件分片：第一片加 &total=<总字节数>，返回 upload 编号；后面每片 ?upload=<编号>&offset=<已收字节>，收齐时返回最终结果。"""
            def arg(name):
                return (query.get(name) or [""])[0]
            if self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                raise ApiError(411, "上传须带 Content-Length")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self.close_connection = True
                raise ApiError(400, "Content-Length 无效") from None
            replace, total = arg("replace").lower() in {"1", "true", "yes"}, arg("total")
            try:
                if arg("upload"):          # 分片上传的后续片
                    offset = int(arg("offset")) if arg("offset").isdigit() else -1
                    result = upload_append(root, arg("upload"), offset, self.rfile, length, config=config)
                elif total and total != str(length):   # 分片上传的第一片
                    result = upload_begin(root, arg("name"), arg("book"), arg("chapter"), arg("type"),
                                          int(total) if total.isdigit() else -1, self.rfile, length, replace=replace, config=config)
                else:
                    result = store_upload(root, arg("name"), arg("book"), arg("chapter"), arg("type"), self.rfile, length,
                                          replace=replace, config=config)
            except UploadError as exc:
                if not exc.consumed:
                    self._drain(length)
                return self._json(exc.status, {"ok": False, "errors": [str(exc)],
                                               "data": {"exists": exc.exists, "path": exc.path, "received": exc.received}})
            if result.get("preview") == "pending":
                threading.Thread(target=self._preview_later, args=(result["path"],), daemon=True).start()
            return self._json(200, {"ok": True, "data": result})

        def _preview_later(self, relative):
            try:
                result = preview_one(root, relative)
                if not result.get("converted"):
                    print(f"预览没转成：{relative}：{result.get('error')}", file=sys.stderr, flush=True)
            except (OSError, ValueError, RuntimeError) as exc:
                print(f"预览转换出错：{relative}：{exc}", file=sys.stderr, flush=True)

        def _api(self, method, path, query):
            try:
                if method == "GET" and path == "/api/health":
                    return self._json(200, {"ok": True, "version": VERSION})
                if method == "GET" and path == "/api/session":
                    return self._json(200, {"ok": True, "data": {"required": bool(credentials), "authenticated": self._authorized()}})
                if method == "GET" and path == "/api/material/preview":
                    iid = (query.get("id") or [""])[0]
                    catalog = json.loads(_resolve(root, PurePosixPath("工作台/catalog.json")).read_text(encoding="utf-8"))
                    item = next((row for row in catalog["items"] if row["id"] == iid and row["format"] in OFFICE), None)
                    if item is None:
                        raise ApiError(404, "资料未登记")
                    state = "pending" if _can_convert() else "disabled"
                    if item.get("preview_href"):
                        state = "ready"
                    else:
                        entry = load_manifest(root)["items"].get(item["path"], {})
                        if state == "pending" and entry.get("ok") is False:
                            info = _material(root, PurePosixPath(item["path"])).stat()
                            if entry.get("mtime_ns") == info.st_mtime_ns and entry.get("size") == info.st_size:
                                state = "failed"
                    return self._json(200, {"ok": True, "data": {"state": state, "href": item.get("preview_href")}})
                if method == "GET" and path == "/api/trash":
                    return self._json(200, {"ok": True, "data": trash_items(root, config)})
                if method == "GET" and path == "/api/label/queue":
                    scope = (query.get("scope") or [""])[0]
                    return self._json(200, {"ok": True, "data": label_queue(root, scope, (query.get("confirmed") or [""])[0] == "1")})
                if method == "GET" and path == "/api/label/item":
                    return self._json(200, {"ok": True, "data": label_item(root, (query.get("id") or [""])[0])})
                if method == "GET" and path == "/api/label/topics":
                    return self._json(200, {"ok": True, "data": label_topics(root)})
                if method == "GET" and path == "/api/exam/topics":
                    return self._json(200, {"ok": True, "data": exam_topics(root)})
                if method == "GET" and path == "/api/exam/feedback":
                    return self._json(200, {"ok": True, "data": read_exam_feedback(root, query)})
                if method == "GET" and path == "/api/basket":
                    ids = [part for part in (query.get("ids") or [""])[0].split(",") if part]
                    value = lambda name: (query.get(name) or [None])[0]
                    payload, filename, content_type = export_basket(root, config, ids, value("mode") or "", value("format") or "",
                                                                    template=value("template") or None, title=value("title"),
                                                                    subtitle=value("subtitle"), source=value("source") != "0")
                    return self._attachment(payload, filename, content_type)
                if method == "GET" and path == "/api/theme/sample":
                    format_ = (query.get("format") or ["pdf"])[0]
                    try:
                        theme_id = (query.get("id") or [""])[0]
                        if format_ == "html":
                            payload, filename = workspace_themes.sample_html(root, theme_id)
                            content_type = "text/html; charset=utf-8"
                        elif format_ in {"pptx", "potx"}:
                            payload, filename = workspace_themes.sample_pptx(root, theme_id, format_)
                            content_type = "application/vnd.openxmlformats-officedocument.presentationml." + ("presentation" if format_ == "pptx" else "template")
                        else:
                            payload, filename = workspace_themes.sample_beamer(root, theme_id, format_)
                            content_type = "application/pdf" if format_ == "pdf" else "application/zip"
                    except workspace_themes.ThemeError as exc:
                        raise ApiError(400, str(exc)) from None
                    return self._attachment(payload, filename, content_type, inline=format_ == "pdf" and (query.get("inline") or [""])[0] == "1")
                if method == "GET" and path == "/api/material/upload":
                    return self._json(200, {"ok": True, "data": upload_options(config)})
                if method == "GET" and path == "/api/analysis":
                    return self._json(200, {"ok": True, "data": {**analysis_state(), "files": analysis_files()}})
                if method == "GET" and path == "/api/analysis/file":
                    target = analysis_file((query.get("path") or [""])[0])
                    kind = "application/pdf" if target.suffix.lower() == ".pdf" else "text/markdown; charset=utf-8"
                    try:
                        payload = target.read_bytes()
                    except OSError:
                        raise ApiError(404, "没有这份分析结果") from None
                    return self._attachment(payload, target.name, kind)
                if method != "POST":
                    raise ApiError(405, "不支持的请求")
                if not self._same_origin():
                    raise ApiError(403, "只接受工作台页面发出的请求")
                if path == "/api/material/upload":
                    return self._upload(query)
                if path == "/api/login":
                    return self._login()
                if path == "/api/logout":
                    return self._logout()
                if path == "/api/analysis":
                    payload = self._json_payload(1024)
                    hours = payload.get("hours", 2)
                    if not isinstance(payload.get("open"), bool) or not isinstance(hours, int) or isinstance(hours, bool):
                        raise ApiError(400, "要给 open（true/false），开启时可给 hours（1–4）")
                    state = set_analysis(payload["open"], hours)
                    return self._json(200, {"ok": True, "data": {**state, "files": analysis_files()}})
                if path in {"/api/material/delete", "/api/material/restore", "/api/bank/delete", "/api/bank/restore"}:
                    payload = self._json_payload(8192)
                    bank, deleted = path.startswith("/api/bank/"), path.endswith("/delete")
                    with write_lock:
                        result = save_bank_state(root, payload, deleted=deleted) if bank else save_material_state(root, config, payload, deleted=deleted)
                        with exam_lock:
                            warnings = refresh_after_change(bank)
                    return self._json(200, {"ok": True, "data": result, "warnings": warnings})
                if path == "/api/label":
                    payload = self._json_payload()
                    with write_lock:
                        result = save_label(root, payload)
                    # ponytail: 标签快照允许短暂旧；复用 4 秒防抖后台刷新，先让保存响应返回。
                    schedule_bank_refresh()
                    return self._json(200, {"ok": True, "data": result, "warnings": []})
                if path == "/api/label/subs":
                    payload = self._json_payload()
                    with write_lock:
                        result = save_label_subs(root, payload)
                    if result.get("action") == "rename":
                        # 改名会同步迁移存量标注引用，题库/考试只读快照后台刷新（防抖合并，不阻塞标签本操作）。
                        schedule_bank_refresh()
                    return self._json(200, {"ok": True, "data": result})
                if path == "/api/label/topics":
                    payload = self._json_payload(8192)
                    with write_lock:
                        result = save_label_topic(root, payload)
                    return self._json(200, {"ok": True, "data": result})
                if path == "/api/exam/decide":
                    payload = self._json_payload(262144)
                    batch = exam_decisions(payload)
                    if batch is None:
                        exam_decision(payload)
                        with write_lock:
                            result = save_exam_decision(root, payload)
                            with exam_lock:
                                state = exam_decision_state(root, config, payload)
                        if result.get("label_written"):
                            schedule_bank_refresh()
                        return self._json(200, {"ok": True, "data": {**result, **state}})
                    exam, entries = batch
                    with write_lock:
                        result = save_exam_decisions(root, exam, entries)
                        with exam_lock:
                            state = exam_items_state(root, config, exam, {entry["item"] for entry in entries})
                    if any(row.get("label_written") for row in result.get("results") or []):
                        schedule_bank_refresh()
                    return self._json(200, {"ok": True, "data": {**result, **state}})
                if path == "/api/exam/feedback":
                    payload = self._json_payload(2 << 20)
                    with write_lock:
                        result = save_exam_feedback(root, payload)
                    return self._json(200, {"ok": True, "data": result})
                if path == "/api/exam/pool-add":
                    payload = self._json_payload(262144)
                    exam, item, args = exam_pool_add_args(payload)
                    with write_lock:
                        result = save_exam_pool_add(root, exam, item, args)
                        with exam_lock:
                            state = exam_items_state(root, config, exam, {item})
                    # 题库新增了题：安排题库快照与考试快照的后台刷新。
                    schedule_bank_refresh()
                    return self._json(200, {"ok": True, "data": {**result, **state}})
                if path == "/api/exam/label-approve":
                    payload = self._json_payload(65536)
                    with write_lock:
                        result = approve_exam_label(root, config, payload)
                    return self._json(200, {"ok": True, "data": result})
                if path == "/api/exam/edit":
                    payload = self._json_payload(65536)
                    exam, item, args = exam_edit_args(payload)
                    with write_lock:
                        result = _exam_qb_call(root, args, {"action": "edit", "exam": exam, "item": item})
                        try:
                            _exam_qb_call(root, ["exam", "pool", "--exam", exam], {"action": "pool-rebuild", "exam": exam})
                            result["pool_rebuilt"] = True
                            with exam_lock:
                                state = exam_items_state(root, config, exam, None)
                        except (ApiError, OSError, ValueError, subprocess.SubprocessError) as exc:
                            # 标签已落盘：如实返回部分成功，不能拿旧公开题池冒充新标签的候选。
                            result.update(pool_rebuilt=False, pool_error=str(exc)[:300])
                            state = {"snapshot": {"ok": False, "reason": "标签已保存，题池更新失败：" + result["pool_error"]}}
                    return self._json(200, {"ok": True, "data": {**result, **state}})
                if path == "/api/exam/refresh":
                    exam = exam_pool_rebuild_args(self._json_payload(65536))
                    with write_lock:
                        with exam_lock:
                            state = exam_items_state(root, config, exam, None)
                    warnings = [] if state["snapshot"]["ok"] else ["快照未刷新：" + state["snapshot"]["reason"]]
                    return self._json(200, {"ok": True, "data": {"exam": exam, **state}, "warnings": warnings})
                if path == "/api/exam/pool-rebuild":
                    payload = self._json_payload(65536)
                    exam = exam_pool_rebuild_args(payload)
                    with write_lock:
                        result = _exam_qb_call(root, ["exam", "pool", "--exam", exam], {"action": "pool-rebuild", "exam": exam})
                        with exam_lock:
                            state = exam_items_state(root, config, exam, None)
                    return self._json(200, {"ok": True, "data": {**result, **state}})
                if path == "/api/zip":
                    form = parse_qs(self._body(8 << 20).decode("utf-8"))
                    try:
                        paths = json.loads((form.get("paths") or ["[]"])[0])
                    except json.JSONDecodeError:
                        raise ApiError(400, "资料清单无法解析") from None
                    members, _ = _zip_members(root, config, paths)
                    return self._stream_zip(members, _download_name((form.get("name") or [""])[0], "教学资料", ".zip"))
                raise ApiError(404, "没有这个接口")
            except ApiError as exc:
                return self._json(exc.status, {"ok": False, "errors": [exc.message]})
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                return self._json(500, {"ok": False, "errors": [str(exc)[:300]]})

        def _stream_zip(self, members, filename):
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", _disposition(filename))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.close_connection = True
            # 已压缩的 PDF/Word 不再压缩，直接流式写出，不在内存中拼整个包。
            with zipfile.ZipFile(self.wfile, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
                for arcname, target in members:
                    archive.write(target, arcname)

        def _mcp_proxy(self):
            """公网 MCP：核对令牌（与 MCP 服务的 QB_MCP_TOKEN 相同）并限速，再把请求交给本机的 MCP 服务、原样回传响应。"""
            if not mcp:
                return self._json(404, {"ok": False, "errors": ["没有这个接口"]})
            header = self.headers.get("Authorization", "")
            presented = header[7:].strip() if header[:7].lower() == "bearer " else ""
            with auth_lock:
                if self._rate_limited():
                    return self._json(429, {"ok": False, "errors": ["尝试过多，请一分钟后再试"]}, [("Retry-After", "60")])
                if not presented or not hmac.compare_digest(presented.encode("utf-8", "replace"), mcp[1].encode("utf-8")):
                    self._rate_limited(failed=True)
                    return self._json(401, {"ok": False, "errors": ["需要 MCP 令牌：Authorization: Bearer <令牌>"]},
                                      [("WWW-Authenticate", 'Bearer realm="qb"')])
            if self.headers.get("Transfer-Encoding"):
                return self._json(411, {"ok": False, "errors": ["请求须带 Content-Length"]})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 <= length <= MCP_BODY_MAX:
                return self._json(413, {"ok": False, "errors": [f"请求体须在 {MCP_BODY_MAX >> 20} MB 以内"]})
            body = self.rfile.read(length) if length else None
            target = urlsplit(mcp[0])
            forwarded = set(MCP_REQUEST_HEADERS)
            forwarded.update(k for k in self.headers if k.lower().startswith("mcp-param-"))
            if any(len(self.headers.get_all(name, [])) > 1 for name in (*forwarded, "Authorization")):
                return self._json(400, {"ok": False, "errors": ["MCP 请求头重复"]})
            headers = {name: self.headers[name] for name in forwarded if self.headers.get(name)}
            # MCP 服务只接受本机 Host（DNS 重绑定防护），转发时改写 Host；令牌照样交给它再核一次。
            headers.update({"Authorization": "Bearer " + presented, "Host": target.netloc})
            connection = HTTPConnection(target.hostname, target.port, timeout=MCP_TIMEOUT)
            try:
                connection.request(self.command, target.path or "/", body=body, headers=headers)
                response = connection.getresponse()
            except (OSError, HTTPException):
                connection.close()
                return self._json(502, {"ok": False, "errors": ["MCP 服务没有运行（请检查本地 MCP 进程）"]})
            try:
                self.send_response(response.status)
                for name in MCP_RESPONSE_HEADERS:
                    value = response.getheader(name)
                    if value is not None:
                        self.send_header(name, value)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                while chunk := response.read1(65536):
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (OSError, HTTPException):
                pass  # 客户端或 MCP 中途断开；响应头已发出，只能结束这次连接
            finally:
                connection.close()

        def do_GET(self):
            if not self._guard():
                return
            parts = urlsplit(self.path)
            path = unquote(parts.path)
            if path == "/login" or path in public_assets:
                return self._login_resource(path)
            if parts.path in MCP_PATHS:
                return self._mcp_proxy()
            if parts.path.startswith("/api/"):
                return self._api("GET", parts.path, parse_qs(parts.query))
            super().do_GET()

        def do_HEAD(self):
            if not self._guard():
                return
            path = unquote(urlsplit(self.path).path)
            if path == "/login" or path in public_assets:
                return self._login_resource(path)
            if path.startswith("/api/"):
                self.send_error(405)
                return
            super().do_HEAD()

        def do_DELETE(self):
            if not self._guard():
                return
            if urlsplit(self.path).path in MCP_PATHS:
                return self._mcp_proxy()
            self.send_error(405)

        def do_POST(self):
            if not self._guard():
                return
            parts = urlsplit(self.path)
            if parts.path in MCP_PATHS:
                return self._mcp_proxy()
            if not parts.path.startswith("/api/"):
                self.send_error(405)
                return
            self._api("POST", parts.path, parse_qs(parts.query))

        def send_head(self):
            self._sandbox = False
            try:
                raw = unquote(urlsplit(self.path).path, encoding="utf-8", errors="strict")
                if raw == "/":
                    self.send_response(302)
                    # 相对跳转：挂在反向代理的子路径（如 /demo/）下也能到达工作台。
                    self.send_header("Location", quote("工作台/index.html", safe="/"))
                    self.end_headers()
                    return None
                relative = _relative(raw.removeprefix("/"), assets=True)
                self._sandbox = (relative.suffix.lower() in {".html", ".htm"}
                                 and any(relative.is_relative_to(PurePosixPath(base)) for base in SANDBOXED_ROOTS))
                self._snapshot_response = str(relative) in {"工作台/catalog.json", "工作台/catalog.js"} or relative.parent in SNAPSHOT_DIRS
                # 文件修改时间精确到秒；连续编辑/恢复时不能用 304 复用旧目录。
                if self._snapshot_response:
                    del self.headers["If-Modified-Since"]
                self.target = _servable(root, config, relative)
            except FileNotFoundError:
                self.send_error(404)
                return None
            except (OSError, ValueError):
                self.send_error(403)
                return None
            return super().send_head()

        def translate_path(self, path):
            return str(self.target)

        def send_header(self, keyword, value):
            if keyword.lower() == "cache-control":
                self._cache_control = True
            super().send_header(keyword, value)

        def end_headers(self):
            self.send_header("X-Workspace-Version", VERSION)
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            # agent 写的、上传来的 HTML 放进沙盒（不给 allow-same-origin）：脚本照跑，读不到登录 Cookie、调不了工作台接口。
            if getattr(self, "_sandbox", False):
                self.send_header("Content-Security-Policy", SANDBOX_POLICY)
                self._sandbox = False
            if getattr(self, "_snapshot_response", False):
                self.send_header("Cache-Control", "no-store")
            # 需要登录时，页面与资料不得被 CDN 或共享缓存保存。
            if not getattr(self, "_cache_control", False):
                self.send_header("Cache-Control", "private, no-store" if credentials else "no-cache")
            self._cache_control = False
            super().end_headers()

        def list_directory(self, path):
            self.send_error(403)
            return None

        def log_message(self, format_, *args):
            pass

    return Handler


def mcp_settings(environ=os.environ):
    """(本机 MCP 地址, 令牌) 或 None：WORKSPACE_MCP_UPSTREAM 与 WORKSPACE_MCP_TOKEN 都设了才开放 /api/mcp。"""
    url, token = environ.get(MCP_UPSTREAM_ENV, "").strip(), environ.get(MCP_TOKEN_ENV, "").strip()
    if url and not token:
        token = environ.get("QB_MCP_TOKEN", "").strip()
    if not url and not token:
        return None
    if not url or not token:
        raise ValueError(f"{MCP_UPSTREAM_ENV} 与 {MCP_TOKEN_ENV} 必须同时设置")
    target = urlsplit(url)
    if target.scheme != "http" or (target.hostname or "").lower() not in LOOPBACK or not target.port or target.query or target.fragment:
        raise ValueError(f"{MCP_UPSTREAM_ENV} 只能是本机地址，如 http://127.0.0.1:8081/mcp")
    if len(token) < 16 or not re.fullmatch(r"[!-~]+", token):
        raise ValueError(f"{MCP_TOKEN_ENV} 须为至少 16 个可见 ASCII 字符（与 MCP 服务的 QB_MCP_TOKEN 相同）")
    return url, token


def _index(root):
    build_catalog(root)
    result = check_catalog(root)
    result["bank"] = build_bank(root)
    result["exams"] = build_exams(root)
    try:
        result["search"] = workspace_search.build_search(root)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        result["search"] = {"ok": False, "reason": str(exc)[:300]}
    try:
        result["themes"] = workspace_themes.build_snapshot(root)
    except (OSError, ValueError, KeyError, TypeError) as exc:  # 主题快照失败不影响资料目录与题库
        result["themes"] = {"ok": False, "reason": str(exc)[:300]}
    return result


def _search_command(args):
    """search 子命令：查找、概览或评测，一律输出一行 JSON。"""
    if args.overview:
        return {"ok": True, **workspace_search.overview(ROOT)}
    if args.eval:
        return {"ok": True, **workspace_search.evaluate(ROOT, args.eval, k=args.limit or 3)}
    if args.rebuild:
        return workspace_search.build_search(ROOT)
    query = " ".join(args.query)
    return {"ok": True, **workspace_search.search(ROOT, query, kinds=args.kind or None, type=args.type, book=args.book,
                                                   chapter=args.chapter, limit=args.limit or workspace_search.DEFAULT_LIMIT)}


def _upload_command(args):
    """workspace.py upload：成功返回码 0；同名已在、参数不合规等返回码 1，结果里 errors 说明原因、exists 表示要确认替换。"""
    if args.file == "-":
        if not args.name:
            return 2, {"ok": False, "errors": ["从标准输入上传时要给 --name"]}
        payload = sys.stdin.buffer.read(UPLOAD_MAX + 1)
        name, stream, length = args.name, BytesIO(payload), len(payload)
    else:
        path = Path(args.file).expanduser()
        if not path.is_file():
            return 2, {"ok": False, "errors": [f"找不到文件：{args.file}"]}
        name, length = args.name or path.name, path.stat().st_size
        stream = path.open("rb")
    try:
        result = store_upload(ROOT, name, args.book, args.chapter, args.type, stream, length, replace=args.replace)
    except UploadError as exc:
        return 1, {"ok": False, "errors": [str(exc)], "status": exc.status, "exists": exc.exists, "path": exc.path}
    finally:
        stream.close()
    if result["preview"] == "pending" and args.preview_later:
        # MCP 经公网调用时 Cloudflare 只等 100 秒：大文件的预览放到脱离的后台进程里转，这次调用马上返回。
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "preview", result["path"]], cwd=ROOT,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    elif result["preview"] == "pending" and not args.no_preview:
        result["preview"] = preview_one(ROOT, result["path"])
    return 0, {"ok": True, **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地教学资料索引、Word/PPT 预览转换与工作台")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("index", help="更新资料索引与题库、考试只读快照")
    commands.add_parser("check", help="检查索引引用与隐私边界")
    convert = commands.add_parser("convert", help="使用 Gotenberg 或 WPS 把 Word 与 PPT 转成预览 PDF")
    convert.add_argument("--limit", type=int, help="本次最多转换的文件数")
    convert.add_argument("--path", action="append", help="只转换指定的资料路径（可重复）")
    convert.add_argument("--retry-failed", action="store_true", help="重试此前失败且未改动的文件")
    convert.add_argument("--timeout", type=int, default=180, help="单个文件超时秒数")
    search = commands.add_parser("search", help="按名称、简称、章节或主题词查找资料、题组与考次（一行 JSON）")
    search.add_argument("query", nargs="*", help="查询，如 滚动3、正切 导学案、周考02")
    search.add_argument("--kind", action="append", choices=workspace_search.KINDS, help="只查这一类（可重复）")
    search.add_argument("--type", choices=workspace_search.TYPES, help="只要这一类资料")
    search.add_argument("--book", help="只要这一册的资料，如 必修第一册")
    search.add_argument("--chapter", type=int, help="只要这一章的资料与题组")
    search.add_argument("--limit", type=int, help="每类最多返回条数（默认 8，最多 30）；--eval 时为前 k 名")
    search.add_argument("--overview", action="store_true", help="目录概览：各类数量、书架、系列名、考次")
    search.add_argument("--eval", help="用评测集（JSON）报告命中率")
    search.add_argument("--rebuild", action="store_true", help="只重建搜索索引")
    workspace_themes.add_parser(commands)
    upload = commands.add_parser("upload", help="上传一份资料到 上传/<教材>/<章>/<类型>/，并加进资料目录（一行 JSON；MCP material_upload 用）")
    upload.add_argument("file", help="要上传的文件；- 表示从标准输入读内容（这时必须给 --name）")
    upload.add_argument("--name", help="在资料库里的文件名（默认用原文件名）")
    upload.add_argument("--book", default=UPLOAD_BOOKLESS, help=f"教材，如 必修第一册；不属于某册写 {UPLOAD_BOOKLESS}")
    upload.add_argument("--chapter", default="", help=f"第几章（数字）；不分章写 {UPLOAD_WHOLE_BOOK} 或不写")
    upload.add_argument("--type", required=True, help="资料类型：备课稿、课件、学案、习题、试卷、讲义、教材")
    upload.add_argument("--replace", action="store_true", help="同名资料已在时替换它")
    upload.add_argument("--no-preview", action="store_true", help="Word/PPT 先不转预览")
    upload.add_argument("--preview-later", action="store_true", help="Word/PPT 的预览在后台转，命令马上返回（MCP 用）")
    preview = commands.add_parser("preview", help="只把这一份 Word/PPT 转成预览，并更新目录这一条（一行 JSON）")
    preview.add_argument("path", help="资料在仓库里的相对路径，如 上传/必修第一册/第3章/课件/xx.pptx")
    preview.add_argument("--timeout", type=int, default=300, help="超时秒数")
    serve = commands.add_parser("serve", help="提供工作台与公开资料（默认只在本机）")
    serve.add_argument("--port", type=int)
    serve.add_argument("--host", help="监听地址，默认 127.0.0.1；对外监听必须设置 WORKSPACE_USER 与 WORKSPACE_PASSWORD")
    serve.add_argument("--allow-host", action="append", default=[], help="允许的访问域名或 IP（可带端口，可重复），用于反向代理或局域网")
    serve.add_argument("--base-path", help="可信反代的外部前缀，如 /demo/；默认 /，也可设 WORKSPACE_BASE_PATH")
    serve.add_argument("--open", action="store_true", help="启动成功后打开系统浏览器")
    args = parser.parse_args(argv)
    try:
        if args.command == "convert":
            def progress(number, total, relative, entry):
                print(f"[{number}/{total}] {'完成' if entry['ok'] else '失败'} {relative}" + ("" if entry["ok"] else f"：{entry['error']}"),
                      file=sys.stderr, flush=True)
            result = convert_word(ROOT, limit=args.limit, only=set(args.path or []) or None, retry_failed=args.retry_failed,
                                  timeout=args.timeout, progress=progress)
            result["check"] = check_catalog(ROOT)
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)
            return 0 if result["check"]["ok"] else 1
        if args.command == "search":
            print(json.dumps(_search_command(args), ensure_ascii=False, separators=(",", ":")), flush=True)
            return 0
        if args.command == "upload":
            code, result = _upload_command(args)
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)
            return code
        if args.command == "preview":
            result = preview_one(ROOT, args.path, timeout=args.timeout)
            print(json.dumps({"ok": bool(result.get("converted")), **result}, ensure_ascii=False, separators=(",", ":")), flush=True)
            return 0 if result.get("converted") else 1
        if args.command == "theme":
            code, result = workspace_themes.command(ROOT, args)
            if code == 0 and getattr(args, "catalog", False):
                result["catalog"] = catalog_upsert(ROOT, result.get("out", ""))  # 新课件立刻出现在工作台资料库
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)
            return code
        result = _index(ROOT) if args.command in {"index", "serve"} else check_catalog(ROOT)
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)
        if not result["ok"]:
            return 1
        if args.command == "serve":
            port = args.port if args.port is not None else load_config(ROOT).get("port", 8080)
            if not isinstance(port, int) or not 1 <= port <= 65535:
                raise ValueError("端口必须在 1–65535 之间")
            host = args.host or os.environ.get("WORKSPACE_HOST") or "127.0.0.1"
            user, password = os.environ.get("WORKSPACE_USER", ""), os.environ.get("WORKSPACE_PASSWORD", "")
            if bool(user) != bool(password):
                raise ValueError("WORKSPACE_USER 与 WORKSPACE_PASSWORD 必须同时设置")
            credentials = (user, password) if user and password else None
            allowed = args.allow_host + [value for value in os.environ.get("WORKSPACE_ALLOWED_HOSTS", "").split(",") if value.strip()]
            base_path = args.base_path or os.environ.get("WORKSPACE_BASE_PATH") or "/"
            if (host not in LOOPBACK or allowed) and not credentials:
                raise ValueError("对外监听或允许其他域名访问时必须设置环境变量 WORKSPACE_USER 与 WORKSPACE_PASSWORD")
            mcp = mcp_settings()
            url = f"http://127.0.0.1:{port}/"
            try:
                server = ThreadingHTTPServer((host, port), make_handler(ROOT, credentials=credentials, allowed_hosts=allowed, base_path=base_path, mcp=mcp))
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE or not args.open:
                    raise
                expected = _resolve(ROOT, PurePosixPath("工作台/catalog.json")).read_bytes()
                catalog_url = url + quote("工作台/catalog.json", safe="/")
                try:
                    with urlopen(catalog_url, timeout=2) as response:
                        current = response.headers.get("X-Workspace-Version") == VERSION
                        matches = (response.status == 200 and response.geturl() == catalog_url
                                   and response.read(len(expected) + 1) == expected)
                except (OSError, ValueError, HTTPException):
                    current = matches = False
                if matches and not current:
                    raise ValueError(f"端口 {port} 上运行的是旧版工作台；请关闭旧的“打开工作台”终端窗口后重新打开") from exc
                if not matches:
                    raise ValueError(f"端口 {port} 已被占用，现有服务与本工作台不匹配；请更换 --port") from exc
                webbrowser.open(url)
                print(json.dumps({"url": url, "reused": True}, ensure_ascii=False), flush=True)
                return 0
            with server:
                print(json.dumps({"url": url}, ensure_ascii=False), flush=True)
                if args.open:
                    webbrowser.open(url)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
        return 0
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        print(json.dumps({"ok": False, "errors": [str(exc)]}, ensure_ascii=False, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
