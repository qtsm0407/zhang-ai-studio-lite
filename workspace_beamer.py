"""本机可信 TeX → 自带主题与图片的静态 Beamer/PDF；不供公网 MCP 执行 TeX。"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

import workspace_themes as T

KIT = "主题库/Beamer"
STYLE = "beamerthemeClassroom.sty"
MANIFEST = "构建清单.json"
SCHEMA = "classroom-beamer/v1"
ROLES = {"welcome": "intro", "reader": "definition", "proof": "theorem", "planner": "method",
         "teacher": "example", "thinker": "example", "practice": "exercise", "pitfall": "pitfall",
         "success": "summary", "homework": "homework"}
COLORS = {"Ink": "title-color", "Body": "body-color", "Red": "red", "Blue": "blue", "Line": "card-border",
          "Sky": "blue-border", "Pale": "blue-subtle", "Paper": "bg", "Muted": "muted-color",
          "Green": "green", "Card": "card-bg", "Primary": "primary", "Amber": "amber", "Purple": "purple",
          "Decor": "accent-line"}
LOG_PROBLEMS = re.compile(r"^!.*|Overfull \\[hv]box[^\n]*|Missing character:[^\n]*|"
                          r"(?:Reference|Citation)[^\n]*undefined[^\n]*|"
                          r"There were undefined (?:references|citations)[^\n]*|"
                          r"Label\(s\) may have changed[^\n]*|Fatal error[^\n]*", re.M)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tex(value):
    escapes = {"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$", "&": r"\&",
               "#": r"\#", "%": r"\%", "_": r"\_", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return "".join(escapes.get(char, char) for char in str(value).replace("\n", " "))


def _config(theme, items):
    """沿用现有页型角色；无角色的纯色主题不补图，不把 emoji 送入 TeX 字体。"""
    tokens = theme["tokens"]
    page = T.parse_color(tokens["--bg"])
    card = T.parse_color(tokens["--card-bg"])
    if page is None or card is None:
        raise T.ThemeError(f"{theme['id']}：页面和卡片颜色无法转成静态颜色")
    page = T._composite(page, (255, 255, 255, 1))
    card = T._composite(card, page)
    lines = [f"\\def\\ClassroomThemeID{{{theme['id']}}}", f"\\def\\ClassroomThemeName{{{_tex(theme['name'])}}}",
             r"\def\ClassroomCourse{}", r"\def\ClassroomAssetPath{assets}"]
    for name, token in COLORS.items():
        color = T.parse_color(tokens.get(f"--{token}") or tokens["--primary-border"])
        if color is None:
            raise T.ThemeError(f"{theme['id']}：--{token} 无法转成静态颜色")
        color = T._composite(color, page if token == "bg" else card)
        hex_color = "".join(f"{round(channel):02X}" for channel in color[:3])
        lines.append(f"\\definecolor{{Classroom{name}}}{{HTML}}{{{hex_color}}}")
    stickers = [item["key"] for item in items if item["kind"] == "sticker"]
    keys = {item["key"] for item in items}
    roles = {}
    for index, (role, page_type) in enumerate(ROLES.items()):
        candidates = theme.get("pages", {}).get(page_type, {}).get("stickers", [])
        if role == "thinker":
            candidates = candidates[1:] or theme.get("pages", {}).get("exercise", {}).get("stickers", [])
        missing = [key for key in candidates if key not in keys]
        if missing:
            raise T.ThemeError(f"{theme['id']}：页型 {page_type} 缺少图片 {'、'.join(missing)}")
        roles[role] = candidates[0] if candidates else (stickers[index % len(stickers)] if stickers else "")
    roles.update({key: key if key in keys else "" for key in T.RESERVED_KEYS})
    lines.extend(f"\\def\\ClassroomAsset{role}{{{key}}}" for role, key in roles.items())
    return "\n".join(lines) + "\n", roles


def _no_symlinks(path):
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise T.ThemeError(f"输出或素材路径不能经过符号链接：{path}")


def _output(root, out):
    out = Path(out).expanduser()
    if not out.is_absolute():
        if ".." in out.parts:
            raise T.ThemeError("相对输出目录不能用 .. 越界")
        out = root / out
    _no_symlinks(out)
    out = out.resolve()
    protected = T._protected_roots(root)
    config = root / "配置.json"
    if config.is_file():
        settings = json.loads(config.read_text(encoding="utf-8"))
        protected.extend((root / settings[key]).resolve() for key in ("originals_root", "private_root") if settings.get(key))
    if out == root or any(out.is_relative_to(path.resolve()) for path in protected):
        raise T.ThemeError("不能写进仓库根、教学资料/ 或 私有资料/（原件只读）")
    if out.exists() and not out.is_dir():
        raise T.ThemeError(f"输出位置不是目录：{out}")
    return out


def _check_existing(folder, theme_id):
    """只有未被手工增改的本构建器产物可替换；未知目录保持原样。"""
    _no_symlinks(folder)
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
        if files != set(hashes) | {MANIFEST}:
            raise ValueError("含非构建器文件或缺文件")
        if any(path.is_dir() and path.relative_to(folder).as_posix() != "assets" for path in entries):
            raise ValueError("含非构建器目录")
        if any(_sha(folder / name) != digest for name, digest in hashes.items()):
            raise ValueError("文件已被修改")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise T.ThemeError(f"不能覆盖 {folder}：不是完整的本构建器产物或已被手工修改（{exc}）；请换输出目录") from None


def _compile(folder):
    command = ["latexmk", "-norc", "-xelatex", "-halt-on-error", "-no-shell-escape", "-interaction=nonstopmode", "main.tex"]
    try:
        result = subprocess.run(command, cwd=folder, capture_output=True, text=True, errors="replace", timeout=300,
                                env={**os.environ, "openout_any": "p", "openin_any": "p"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise T.ThemeError(f"Beamer 编译未完成：{exc}") from None
    log_path = folder / "main.log"
    log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
    problems = LOG_PROBLEMS.findall(log)
    if result.returncode or not (folder / "main.pdf").is_file() or not log or problems:
        detail = "\n".join(problems[:12]) or (result.stdout + result.stderr)[-3000:]
        raise T.ThemeError(f"Beamer 编译或排版检查失败，未发布 PDF：\n{detail}")
    if shutil.which("pdfinfo"):
        try:
            info = subprocess.run(["pdfinfo", "main.pdf"], cwd=folder, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise T.ThemeError(f"无法核验生成 PDF 的页数：{exc}") from None
        match = re.search(r"^Pages:\s+(\d+)", info.stdout, re.M)
        if info.returncode or not match or int(match.group(1)) == 0:
            raise T.ThemeError("无法核验生成 PDF 的页数")
        return int(match.group(1))
    try:
        import fitz
        with fitz.open(folder / "main.pdf") as pdf:
            return len(pdf)
    except (ImportError, RuntimeError) as exc:
        raise T.ThemeError(f"需 pdfinfo 或 PyMuPDF 核验 PDF 页数：{exc}") from None


def build(root, out, theme_ids=None, source=None, compile_pdf=True):
    """从可信本机完整 .tex 构建所选主题；全部编译检查通过才发布，旧结果不会冒充本次结果。"""
    root = Path(root).resolve()
    out = _output(root, out)
    themes = T.load_themes(root)
    by_id = {theme["id"]: theme for theme in themes}
    if isinstance(theme_ids, str):
        theme_ids = theme_ids.split(",")
    wanted = list(dict.fromkeys(theme_ids or ["bright"]))
    if wanted == ["all"]:
        wanted = list(by_id)
    if any(theme_id not in by_id for theme_id in wanted):
        raise T.ThemeError(f"未知主题；可用：{'、'.join(by_id)}")
    source = root / (source or f"{KIT}/示例.tex")
    if source.suffix.lower() != ".tex" or not source.is_file():
        raise T.ThemeError(f"找不到完整 TeX 源文件：{source}")
    source_text = source.read_text(encoding="utf-8")
    if len(source_text.encode("utf-8")) > T.MAX_SOURCE_BYTES:
        raise T.ThemeError("TeX 源文件过大；图片请使用 assets/ 引用")
    if not (re.search(r"\\documentclass(?:\s*\[[^\]]*\])?\s*\{(?:ctexbeamer|beamer)\}", source_text)
            and re.search(r"\\usetheme(?:\s*\[[^\]]*\])?\s*\{Classroom\}", source_text)
            and all(marker in source_text for marker in (r"\begin{document}", r"\end{document}"))):
        raise T.ThemeError("源文件须是完整的 beamer/ctexbeamer 文档，并使用 \\usetheme{Classroom}")
    def portable_theme(match):
        option = match[1].strip()
        selected = re.fullmatch(r"theme\s*=\s*([a-z][a-z0-9_-]*)\s*,?", option)
        if option and (not selected or selected[1] not in by_id):
            raise T.ThemeError("Classroom 仅支持 theme=<已安装主题 ID>；不能打包未知主题或其他选项")
        # 导出包以 --theme 生成的本地配置为准，不能依赖作者电脑的 TeX 注册。
        return r"\usetheme{Classroom}"
    source_text = re.sub(r"\\usetheme\s*\[([^\]]*)\]\s*\{Classroom\}", portable_theme, source_text)
    for filename in (STYLE, "使用说明.md"):
        if not (root / KIT / filename).is_file():
            raise T.ThemeError(f"缺少 {KIT}/{filename}")
    assets = T.load_assets(root)
    for theme_id in wanted:
        _check_existing(out / theme_id, theme_id)
        theme = by_id[theme_id]
        if not T.contrast_report(theme["tokens"])["ok"]:
            raise T.ThemeError(f"{theme_id} 主题的文字对比度未通过")
        items = assets.get(theme.get("stickers"), {}).get("items", [])
        bad = [item["key"] for item in items if not item["ok"]]
        if bad or (not items and theme_id not in {"bright", "night"}):
            raise T.ThemeError(f"{theme_id} 缺失或不匹配的主题图片：{'、'.join(bad) or '整套素材'}")
    try:
        from PIL import Image
    except ImportError:
        raise T.ThemeError("WebP 转 PNG 需要已安装的 Pillow；请使用项目 Python 环境") from None
    out.mkdir(parents=True, exist_ok=True)
    reports = []
    with tempfile.TemporaryDirectory(prefix=".beamer-", dir=out) as temporary:
        stage = Path(temporary)
        for theme_id in wanted:
            theme = by_id[theme_id]
            folder = stage / theme_id
            (folder / "assets").mkdir(parents=True)
            items = assets.get(theme.get("stickers"), {}).get("items", [])
            config_text, roles = _config(theme, items)
            (folder / "main.tex").write_text(source_text, encoding="utf-8")
            (folder / "classroom-config.tex").write_text(config_text, encoding="utf-8")
            for filename in (STYLE, "使用说明.md"):
                shutil.copyfile(root / KIT / filename, folder / filename)
            copied = []
            for item in items:
                original = root / item["path"]
                _no_symlinks(original)
                if not original.resolve().is_relative_to((root / T.ASSET_DIR).resolve()):
                    raise T.ThemeError(f"主题图片路径越界：{item['key']}")
                target = folder / "assets" / f"{item['key']}.png"
                try:
                    with Image.open(original) as image:
                        image.seek(0)  # ponytail: 静态课件只保留 GIF 的首帧，原图保持只读。
                        image.convert("RGBA").save(target, format="PNG")
                except (OSError, ValueError) as exc:
                    raise T.ThemeError(f"{theme_id}/{item['key']} 图片转换失败：{exc}") from None
                copied.append({"key": item["key"], "kind": item["kind"], "source": item["path"],
                               "source_sha256": _sha(original), "path": target.relative_to(folder).as_posix(),
                               "sha256": _sha(target)})
            pages = _compile(folder) if compile_pdf else None
            files = [folder / name for name in ("main.tex", STYLE, "classroom-config.tex", "使用说明.md")]
            files += sorted((folder / "assets").iterdir())
            if compile_pdf:
                files += [folder / "main.pdf", folder / "main.log"]
            with zipfile.ZipFile(folder / "source.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for path in files:
                    if path.suffix != ".log":
                        archive.write(path, path.relative_to(folder).as_posix())
            files.append(folder / "source.zip")
            keep = set(files)
            for path in folder.iterdir():
                if path.is_file() and path not in keep:
                    path.unlink()  # 仅清理本次隔离构建目录内的编译辅助文件。
            manifest = {"schema": SCHEMA, "theme": theme_id, "name": theme["name"], "status": "未复核",
                        "built_at": datetime.now(timezone.utc).isoformat(), "compiled": compile_pdf, "pages": pages,
                        "source_sha256": _sha(folder / "main.tex"), "assets": copied, "roles": roles,
                        "files": {path.relative_to(folder).as_posix(): _sha(path) for path in files}}
            (folder / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            destination = out / theme_id
            reports.append({"id": theme_id, "name": theme["name"], "directory": str(destination),
                            "pdf": str(destination / "main.pdf") if compile_pdf else None, "pages": pages,
                            "assets": len(copied), "manifest": str(destination / MANIFEST),
                            "source_zip": str(destination / "source.zip"), "contrast": True, "status": "未复核"})
        # 全部成功后再替换；旧文件在临时目录中保留到整批发布成功，异常时逐个恢复。
        published, backups = [], []
        try:
            for theme_id in wanted:
                target = out / theme_id
                _check_existing(target, theme_id)
                if target.exists():
                    backup = stage / f"previous-{theme_id}"
                    target.rename(backup)
                    backups.append((backup, target))
                (stage / theme_id).rename(target)
                published.append(target)
        except BaseException:
            for target in reversed(published):
                target.rename(stage / target.name)
            for backup, target in reversed(backups):
                backup.rename(target)
            raise
    return {"ok": True, "out": str(out), "compiled": compile_pdf, "themes": reports}
