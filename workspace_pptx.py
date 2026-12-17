"""同一份可信本机 JSON 源稿生成静态 PowerPoint 与 Beamer 课件。"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

import workspace_beamer as B
import workspace_themes as T

KIT = "主题库/PPTX"
SCHEMA = "classroom-pptx/v1"
SOURCE_SCHEMA = "classroom-slides/v1"
MANIFEST = B.MANIFEST
KINDS = {"cover": "封面", "intro": "引入", "definition": "概念", "theorem": "定理",
         "method": "方法", "example": "例题", "answer": "解答", "exercise": "练习",
         "pitfall": "辨析", "summary": "小结", "homework": "作业", "assets": "同行"}
DEFAULT_ROLES = dict(zip(KINDS, ("welcome", "welcome", "reader", "proof", "planner", "teacher",
                                "teacher", "practice", "pitfall", "success", "homework", "")))
PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
POTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"


def _text(value, label, *, required=False, limit=1200):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise T.ThemeError(f"{label} 必须是{'非空' if required else ''}纯文本（最多 {limit} 字）")
    if any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise T.ThemeError(f"{label} 不能含控制字符")
    return value


def load_deck(root, source=None):
    source = Path(root) / (source or f"{KIT}/示例.json")
    if source.suffix.lower() != ".json" or not source.is_file():
        raise T.ThemeError(f"找不到课件 JSON 源稿：{source}")
    if source.stat().st_size > T.MAX_SOURCE_BYTES:
        raise T.ThemeError("课件源稿过大，请按课时拆分")
    try:
        deck = json.loads(source.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise T.ThemeError(f"课件 JSON 无法读取：{exc}") from None
    validate_deck(deck)
    for slide in deck["slides"]:
        if slide["kind"] not in {"cover", "assets"}:
            slide.setdefault("role", DEFAULT_ROLES[slide["kind"]])
    return deck


def validate_deck(deck):
    if not isinstance(deck, dict) or deck.get("schema") != SOURCE_SCHEMA:
        raise T.ThemeError(f"课件 schema 必须为 {SOURCE_SCHEMA}")
    if set(deck) - {"schema", "title", "subtitle", "course", "slides"}:
        raise T.ThemeError("课件含未知字段；本格式只支持静态教学内容")
    _text(deck.get("title"), "课题", required=True, limit=80)
    for name in ("subtitle", "course"):
        _text(deck.get(name, ""), name, limit=140)
    slides = deck.get("slides")
    if not isinstance(slides, list) or not 1 <= len(slides) <= 120:
        raise T.ThemeError("slides 必须包含 1–120 页")
    fields = {"kind", "title", "role", "body", "formula", "steps", "options", "note", "writing_mm"}
    for index, slide in enumerate(slides, 1):
        label = f"第 {index} 页"
        if (not isinstance(slide, dict) or set(slide) - fields or not isinstance(slide.get("kind"), str)
                or slide["kind"] not in KINDS):
            raise T.ThemeError(f"{label} 的页型或字段不受支持")
        if slide["kind"] in {"cover", "assets"} and set(slide) - {"kind", "title"}:
            raise T.ThemeError(f"{label} 封面/素材页只支持 kind/title，副标题与课程写在整份源稿中")
        _text(slide.get("title"), label + "标题", required=True, limit=80)
        role = slide.get("role", DEFAULT_ROLES[slide["kind"]])
        if not isinstance(role, str) or role not in {*B.ROLES, *T.RESERVED_KEYS, ""}:
            raise T.ThemeError(f"{label} 使用了未知角色 {role}")
        for name, maximum in (("body", 8), ("options", 4)):
            values = slide.get(name, [])
            if not isinstance(values, list) or len(values) > maximum:
                raise T.ThemeError(f"{label} {name} 最多 {maximum} 项")
            for value in values:
                _text(value, label + name)
        _text(slide.get("note", ""), label + "note")
        steps = slide.get("steps", [])
        if not isinstance(steps, list) or len(steps) > 6:
            raise T.ThemeError(f"{label} 最多 6 个步骤；内容过多请拆页")
        for step in steps:
            if not isinstance(step, dict) or set(step) != {"label", "text"}:
                raise T.ThemeError(f"{label} 的步骤必须包含 label/text")
            _text(step["label"], label + "步骤标签", required=True, limit=30)
            _text(step["text"], label + "步骤正文", required=True)
        formula = slide.get("formula")
        if formula is not None:
            if not isinstance(formula, dict) or set(formula) != {"text", "tex"}:
                raise T.ThemeError(f"{label} 的公式必须同时包含 text 与 tex")
            _text(formula["text"], label + "公式文字", required=True)
            _text(formula["tex"], label + "LaTeX 公式", required=True)
            if re.search(r"\\(?:pause|only|uncover|onslide|animate\w*|trans\w*|movie|multimedia)\b", formula["tex"]):
                raise T.ThemeError(f"{label} 公式不能包含动画或渐进揭示命令")
        space = slide.get("writing_mm", 0)
        if isinstance(space, bool) or not isinstance(space, (int, float)) or not 0 <= space <= 45:
            raise T.ThemeError(f"{label} writing_mm 必须为 0–45 的数字")
    return deck


def to_tex(deck, items=()):
    """正文始终转义；仅 formula.tex 是可信本机原生数学 LaTeX。"""
    validate_deck(deck)
    lines = [r"\documentclass[UTF8,aspectratio=169,12pt,fontset=fandol]{ctexbeamer}",
             r"\usepackage{lmodern}", r"\usefonttheme{professionalfonts}", r"\usetheme{Classroom}",
             r"\renewcommand{\ClassroomCourse}{" + B._tex(deck.get("course", "")) + "}", r"\begin{document}"]
    for slide in deck["slides"]:
        kind = slide["kind"]
        if kind == "cover":
            lines.append(r"\ClassroomCover{" + B._tex(slide["title"]) + "}{" +
                         B._tex(deck.get("subtitle", "")) + "}{" + B._tex(deck.get("course", "")) + "}")
            continue
        body = [B._tex(text) + r"\par" for text in slide.get("body", [])]
        if slide.get("formula"):
            body.append(r"\ClassroomFormula{" + slide["formula"]["tex"] + "}")
        for step in slide.get("steps", []):
            body.append(r"\ClassroomStep{" + B._tex(step["label"]) + "}{" + B._tex(step["text"]) + "}")
        options = slide.get("options", [])
        if options:
            # 2–4 项分别排列，避免给不足四项的题目添加空的 C/D 选项。
            body += [r"\textbf{" + chr(65 + i) + ".} " + B._tex(value) + r"\quad " for i, value in enumerate(options)]
            body.append(r"\par")
        if slide.get("note"):
            body.append(r"\ClassroomNote{" + B._tex(slide["note"]) + "}")
        if kind == "assets":
            stickers = [item for item in items if item["kind"] == "sticker"]
            if stickers:
                # 王者荣耀有 14 张动作图；七列两行保留全套，避免第三行挤出页边。
                columns = 7 if len(stickers) > 10 else 5
                width = 14 if columns == 7 else 20
                body.append(r"\begin{center}\setlength{\tabcolsep}{1.5mm}\begin{tabular}{" + "c" * columns + "}")
                figures = [r"\includegraphics[width=" + str(width) + r"mm,height=21mm,keepaspectratio]{assets/" + item["key"] + ".png}" for item in stickers]
                body.extend(" & ".join(figures[i:i + columns]) + r"\\[2mm]" for i in range(0, len(figures), columns))
                body.append(r"\end{tabular}\end{center}")
        if slide.get("writing_mm"):
            body.append(r"\ClassroomWritingSpace[" + str(slide["writing_mm"]) + "mm]")
        role = slide.get("role", DEFAULT_ROLES[kind])
        label = "练习" if kind == "assets" and not stickers else KINDS[kind]
        lines.append(r"\ClassroomSlide{" + label + "}{" + B._tex(slide["title"]) + "}{" + role + "}{\n" + "\n".join(body) + "\n}")
    return "\n".join(lines + [r"\end{document}", ""])


def _selection(root, theme_ids):
    by_id = {theme["id"]: theme for theme in T.load_themes(root)}
    if isinstance(theme_ids, str):
        theme_ids = theme_ids.split(",")
    wanted = list(dict.fromkeys(theme_ids or ["bright"]))
    if wanted == ["all"]:
        wanted = list(by_id)
    if any(theme_id not in by_id for theme_id in wanted):
        raise T.ThemeError(f"未知主题；可用：{'、'.join(by_id)}")
    return by_id, wanted


def _check_existing(folder, theme_id):
    B._no_symlinks(folder)
    if not folder.exists():
        return
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        hashes = manifest["files"]
        if manifest["schema"] != SCHEMA or manifest["theme"] != theme_id or not isinstance(hashes, dict):
            raise ValueError("清单不匹配")
        entries = list(folder.rglob("*"))
        if any(path.is_symlink() for path in entries):
            raise ValueError("含符号链接")
        files = {path.relative_to(folder).as_posix() for path in entries if path.is_file()}
        if files != set(hashes) | {MANIFEST} or any(B._sha(folder / name) != digest for name, digest in hashes.items()):
            raise ValueError("存在额外、缺失或手改文件")
        if any(path.is_dir() and path.relative_to(folder).as_posix() != "assets" for path in entries):
            raise ValueError("存在额外目录")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise T.ThemeError(f"不能覆盖 {folder}：不是完整的 PPTX 构建产物或已被手改（{exc}）；请换输出目录") from None


def _runtime(root):
    bundled = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node"
    node = os.environ.get("RUNTIME_NODE") or (str(bundled) if bundled.is_file() else shutil.which("node"))
    script = root / "工具/build_classroom_pptx.mjs"
    if not node or not Path(node).is_file() or not script.is_file():
        raise T.ThemeError("缺少 Node 或 PPTX 构建脚本；请配置 RUNTIME_NODE 并使用完整项目")
    return [node, str(script)]


def _validate_pptx(path, expected_pages):
    try:
        with zipfile.ZipFile(path) as archive:
            names = [name for name in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)]
            if len(names) != expected_pages:
                raise ValueError("幻灯片页数不匹配")
            p = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
            a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
            size = ET.fromstring(archive.read("ppt/presentation.xml")).find(p + "sldSz")
            if size is None or abs(int(size.get("cx")) / int(size.get("cy")) - 16 / 9) > .001:
                raise ValueError("幻灯片不是 16:9")
            for name in names:
                slide = ET.fromstring(archive.read(name))
                if slide.find(".//" + p + "timing") is not None or slide.find(".//" + p + "transition") is not None:
                    raise ValueError("包含动画或转场")
                if not any(node.text for node in slide.iter(a + "t")):
                    raise ValueError("幻灯片没有可编辑文字")
            if PPTX_TYPE not in archive.read("[Content_Types].xml").decode():
                raise ValueError("PPTX 主类型不正确")
    except (OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, ET.ParseError) as exc:
        raise T.ThemeError(f"PPTX 结构验收失败：{exc}") from None


def _template(pptx, potx):
    with zipfile.ZipFile(pptx) as source, zipfile.ZipFile(potx, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            payload = source.read(item.filename)
            if item.filename == "[Content_Types].xml":
                payload = payload.replace(PPTX_TYPE.encode(), POTX_TYPE.encode())
            target.writestr(item, payload)


def _publish(stage, destinations):
    published, backups = [], []
    try:
        for index, (source, target, check, theme_id) in enumerate(destinations):
            check(target, theme_id)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                backup = stage / f"previous-{index}"
                target.rename(backup)
                backups.append((backup, target))
            source.rename(target)
            published.append((source, target))
    except BaseException:
        for source, target in reversed(published):
            target.rename(source)
        for backup, target in reversed(backups):
            backup.rename(target)
        raise


def build(root, out, theme_ids=None, source=None):
    root = Path(root).resolve()
    out = B._output(root, out)
    deck = load_deck(root, source)
    by_id, wanted = _selection(root, theme_ids)
    command = _runtime(root)
    assets = T.load_assets(root)
    for theme_id in wanted:
        _check_existing(out / theme_id, theme_id)
        theme = by_id[theme_id]
        items = assets.get(theme.get("stickers"), {}).get("items", [])
        if not T.contrast_report(theme["tokens"])["ok"]:
            raise T.ThemeError(f"{theme_id} 文字对比度未通过")
        if any(not item["ok"] for item in items) or (not items and theme_id not in {"bright", "night"}):
            raise T.ThemeError(f"{theme_id} 缺失或不匹配的主题图片")
    try:
        from PIL import Image
    except ImportError:
        raise T.ThemeError("主题素材转换需要 Pillow；请使用项目 Python 环境") from None
    out.mkdir(parents=True, exist_ok=True)
    reports = []
    with tempfile.TemporaryDirectory(prefix=".pptx-", dir=out) as temporary:
        stage = Path(temporary)
        review = B._output(root, root / "scratch/pptx-review" / stage.name.removeprefix("."))
        for theme_id in wanted:
            theme = by_id[theme_id]
            folder = stage / theme_id
            (folder / "assets").mkdir(parents=True)
            items = assets.get(theme.get("stickers"), {}).get("items", [])
            config, roles = B._config(theme, items)
            colors = {key: "#" + color for key, color in re.findall(r"\\definecolor\{Classroom(\w+)\}\{HTML\}\{([A-F0-9]+)\}", config)}
            copied, engine_assets = [], []
            for item in items:
                original = root / item["path"]
                B._no_symlinks(original)
                if not original.resolve().is_relative_to((root / T.ASSET_DIR).resolve()):
                    raise T.ThemeError(f"主题图片路径越界：{item['key']}")
                target = folder / "assets" / f"{item['key']}.png"
                with Image.open(original) as image:
                    image.seek(0)
                    image.convert("RGBA").save(target, format="PNG")
                copied.append({"key": item["key"], "kind": item["kind"], "source": item["path"],
                               "source_sha256": B._sha(original), "path": target.relative_to(folder).as_posix(), "sha256": B._sha(target)})
                engine_assets.append({"key": item["key"], "name": item["name"], "kind": item["kind"], "path": str(target)})
            (folder / "source.json").write_text(json.dumps(deck, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            request = stage / f"{theme_id}-input.json"
            request.write_text(json.dumps({"theme": theme, "colors": colors, "roles": roles, "assets": engine_assets, "deck": deck}, ensure_ascii=False), encoding="utf-8")
            try:
                result = subprocess.run([*command, str(request), str(folder)], capture_output=True, text=True,
                                        errors="replace", timeout=600,
                                        env={**os.environ, "CLASSROOM_PPTX_REVIEW_DIR": str(review / theme_id)})
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise T.ThemeError(f"{theme_id} PPTX 构建未完成：{exc}") from None
            if result.returncode:
                raise T.ThemeError(f"{theme_id} PPTX 构建失败，未发布：\n{(result.stdout + result.stderr)[-2500:]}")
            _validate_pptx(folder / "main.pptx", len(deck["slides"]))
            _template(folder / "main.pptx", folder / "template.potx")
            shutil.copyfile(root / KIT / "内容格式.md", folder / "使用说明.md")
            files = [folder / name for name in ("main.pptx", "template.potx", "source.json", "使用说明.md")]
            files += sorted((folder / "assets").iterdir())
            with zipfile.ZipFile(folder / "source.zip", "w", zipfile.ZIP_DEFLATED) as archive:
                for path in files:
                    archive.write(path, path.relative_to(folder).as_posix())
            files.append(folder / "source.zip")
            if (folder / "preview.png").is_file():
                files.append(folder / "preview.png")
            unknown = {path for path in folder.iterdir() if path.name != "assets"} - set(files)
            if unknown:
                raise T.ThemeError("PPTX 引擎生成了未声明文件；验收中间件应放在 scratch/pptx-review")
            manifest = {"schema": SCHEMA, "theme": theme_id, "name": theme["name"], "status": "未复核",
                        "built_at": datetime.now(timezone.utc).isoformat(), "pages": len(deck["slides"]),
                        "source_sha256": B._sha(folder / "source.json"), "assets": copied, "roles": roles,
                        "formula_mode": "editable-text", "static": True,
                        "files": {path.relative_to(folder).as_posix(): B._sha(path) for path in files}}
            (folder / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            target = out / theme_id
            reports.append({"id": theme_id, "name": theme["name"], "directory": str(target), "pptx": str(target / "main.pptx"),
                            "potx": str(target / "template.potx"), "pages": len(deck["slides"]), "assets": len(copied),
                            "manifest": str(target / MANIFEST), "source_zip": str(target / "source.zip"), "status": "未复核"})
        _publish(stage, [(stage / theme_id, out / theme_id, _check_existing, theme_id) for theme_id in wanted])
    return {"ok": True, "out": str(out), "format": "pptx", "themes": reports}


def build_slides(root, out, theme_ids=None, source=None, format="both"):
    """两种格式全部构建通过后一起发布；任一失败保持已有结果不变。"""
    root = Path(root).resolve()
    out = B._output(root, out)
    if format not in {"both", "pptx", "beamer"}:
        raise T.ThemeError("format 只能是 both、pptx 或 beamer")
    deck = load_deck(root, source)
    themes, wanted = _selection(root, theme_ids)
    selected = [("PPTX", _check_existing)] if format == "pptx" else [("Beamer", B._check_existing)]
    if format == "both":
        selected = [("PPTX", _check_existing), ("Beamer", B._check_existing)]
    for kind, check in selected:
        B._output(root, out / kind)
        for theme_id in wanted:
            check(out / kind / theme_id, theme_id)
    out.mkdir(parents=True, exist_ok=True)
    report = {"ok": True, "out": str(out), "format": format}
    with tempfile.TemporaryDirectory(prefix=".slides-", dir=out) as temporary:
        stage = Path(temporary)
        normalized = stage / "source.json"
        normalized.write_text(json.dumps(deck, ensure_ascii=False), encoding="utf-8")
        if format in {"both", "pptx"}:
            report["pptx"] = build(root, stage / "PPTX", wanted, normalized)
        if format in {"both", "beamer"}:
            assets = T.load_assets(root)
            report["beamer"] = {"ok": True, "out": str(stage / "Beamer"), "compiled": True, "themes": []}
            for theme_id in wanted:
                tex = stage / f"{theme_id}.tex"
                items = assets.get(themes[theme_id].get("stickers"), {}).get("items", [])
                tex.write_text(to_tex(deck, items), encoding="utf-8")
                result = B.build(root, stage / "Beamer", [theme_id], tex)
                manifest_path = stage / "Beamer" / theme_id / MANIFEST
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                sample_pages = {}
                for number, slide in enumerate(deck["slides"], 1):
                    sample_pages.setdefault(slide["kind"], number)
                manifest["sample_pages"] = sample_pages
                manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                report["beamer"]["themes"].extend(result["themes"])
        _publish(stage, [(stage / kind / theme_id, out / kind / theme_id, check, theme_id)
                         for kind, check in selected for theme_id in wanted])
        # 报告中的绝对位置只供本机命令显示，不写入分发清单或源码 ZIP。
        def published(value):
            if isinstance(value, str):
                return value.replace(str(stage) + os.sep, str(out) + os.sep)
            if isinstance(value, list):
                return [published(item) for item in value]
            if isinstance(value, dict):
                return {key: published(item) for key, item in value.items()}
            return value
        report = published(report)
    return report
