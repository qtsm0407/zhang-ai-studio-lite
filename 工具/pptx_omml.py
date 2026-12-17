#!/usr/bin/env python3
"""把显式 {{MATH:id}} 标记替换为 PowerPoint 原生 Office Math，不负责课件版式。

用法：python3 工具/pptx_omml.py source.pptx formulas.json --out output.pptx
映射：{"formula1": {"tex": "\\frac{x}{2}", "font_size": 28, "color": "#16304C"}}
检查：python3 工具/pptx_omml.py --check output.pptx

依赖本机 Pandoc 与 lxml；Pandoc 只转换公式片段，不设计或替换幻灯片。
结构依据：Microsoft [MS-ODRAWXML] §2.2.5、§3.5。
https://learn.microsoft.com/en-us/openspecs/office_standards/ms-odrawxml/38b13e1f-1102-4bb7-819a-dd5d9abdb176
"""

import argparse
from collections import Counter
from copy import deepcopy
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from lxml import etree as E

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
A14 = "http://schemas.microsoft.com/office/drawing/2010/main"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
NS = {"a": A, "a14": A14, "m": M, "p": P, "w": W, "mc": MC}
MARKER = re.compile(r"\{\{MATH:([A-Za-z][A-Za-z0-9_-]{0,79})\}\}")
SLIDE = re.compile(r"ppt/slides/slide[0-9]+\.xml")
STRUCTURES = {"f", "rad", "sSub", "sSup", "sSubSup", "sPre", "nary", "d", "acc", "bar",
              "func", "limLow", "limUpp", "m", "eqArr", "box", "borderBox", "groupChr", "phant"}


class MathError(ValueError):
    pass


def _xml(payload):
    if len(payload) > 20 * 1024 * 1024:
        raise MathError("单页 XML 过大")
    root = E.fromstring(payload, E.XMLParser(resolve_entities=False, no_network=True))
    if root.getroottree().docinfo.doctype:
        raise MathError("PPTX XML 不应包含 DTD")
    return root


def _specs(formulas):
    if not isinstance(formulas, dict) or not 1 <= len(formulas) <= 1000:
        raise MathError("公式映射须为包含 1–1000 项的 JSON 对象")
    for key, spec in formulas.items():
        if not isinstance(key, str) or not MARKER.fullmatch("{{MATH:" + key + "}}"):
            raise MathError("公式 ID 须以英文字母开头，只含字母、数字、下划线或短横线")
        if not isinstance(spec, dict) or set(spec) - {"tex", "font_size", "color"}:
            raise MathError(f"{key} 仅支持 tex、font_size、color")
        tex = spec.get("tex")
        if not isinstance(tex, str) or not tex.strip() or len(tex.encode("utf-8")) > 16000:
            raise MathError(f"{key} 的 tex 须为非空数学 LaTeX（最多 16 KB）")
        size = spec.get("font_size")
        if size is not None and (isinstance(size, bool) or not isinstance(size, (int, float))
                                 or not math.isfinite(size) or not 1 <= size <= 400):
            raise MathError(f"{key} font_size 须为 1–400 pt")
        color = spec.get("color")
        if color is not None and (not isinstance(color, str) or not re.fullmatch(r"#?[0-9a-fA-F]{6}", color)):
            raise MathError(f"{key} color 须为 #RRGGBB")


def latex_to_omml(tex):
    """经 Pandoc 的原生 Office Math writer 转换；未知命令或文本退化立即失败。"""
    _specs({"formula": {"tex": tex}})
    pandoc = os.environ.get("PANDOC") or shutil.which("pandoc")
    if not pandoc:
        raise MathError("找不到 Pandoc；本工具不会降级为普通文字或公式图片")
    try:
        result = subprocess.run([pandoc, "--from=latex", "--to=pptx", "--sandbox", "--fail-if-warnings"],
                                input=("\\[\n" + tex + "\n\\]\n").encode("utf-8"),
                                capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MathError(f"公式转换未完成：{exc}") from None
    if result.returncode or result.stderr.strip():
        raise MathError("公式无法无损转换为 OMML：" + result.stderr.decode("utf-8", "replace")[-1600:])
    try:
        with zipfile.ZipFile(io.BytesIO(result.stdout)) as archive:
            roots = [_xml(archive.read(name)) for name in archive.namelist() if SLIDE.fullmatch(name)]
        formulas = [node for root in roots for node in root.findall(".//m:oMath", NS)]
        ordinary = [node.text for root in roots for node in root.findall(".//a:t", NS) if node.text]
        if len(formulas) != 1 or ordinary or not formulas[0].findall(".//m:t", NS):
            raise MathError("输入须为一条数学表达式，且必须完整转换为 OMML；不接受普通文字回退")
        formula = deepcopy(formulas[0])
        forbidden = {"cGp", "cGpRule", "cSp", "rSp", "rSpRule", "mcJc"}
        if any(E.QName(node).namespace == W or E.QName(node).localname in forbidden for node in formula.iter()):
            raise MathError("公式包含不适用于 DrawingML 的 Office Math 属性")
        return formula
    except (zipfile.BadZipFile, E.XMLSyntaxError) as exc:
        raise MathError(f"公式转换器未返回可读的原生公式：{exc}") from None


def _math_node(formula, run, paragraph, spec):
    base = run.find("a:rPr", NS)
    if base is None:
        base = paragraph.find("a:pPr/a:defRPr", NS)
    props = deepcopy(base) if base is not None else E.Element("{" + A + "}rPr", sz="2400")
    for name in ("b", "i"):
        props.attrib.pop(name, None)  # 数学粗斜体由 LaTeX 转出的 m:rPr 决定。
    if "font_size" in spec:
        props.set("sz", str(round(spec["font_size"] * 100)))
    for child in list(props):
        if E.QName(child).localname in {"latin", "ea", "cs"} or ("color" in spec and E.QName(child).localname.endswith("Fill")):
            props.remove(child)
    if "color" in spec:
        fill = E.SubElement(props, "{" + A + "}solidFill")
        E.SubElement(fill, "{" + A + "}srgbClr", val=spec["color"].lstrip("#").upper())
    for name in ("latin", "ea", "cs"):
        E.SubElement(props, "{" + A + "}" + name, typeface="Cambria Math")
    math_root = deepcopy(formula)
    for node in list(math_root.iter()):
        tag = E.QName(node)
        if tag.namespace == M and tag.localname == "r":
            old = node.find("a:rPr", NS)
            if old is not None:
                node.remove(old)
            node.insert(1 if node.find("m:rPr", NS) is not None else 0, deepcopy(props))
        elif tag.namespace == M and tag.localname in STRUCTURES:
            properties = node.find("m:" + tag.localname + "Pr", NS)
            if properties is None:
                properties = E.Element("{" + M + "}" + tag.localname + "Pr")
                node.insert(0, properties)
            control = properties.find("m:ctrlPr", NS)
            if control is None:
                control = E.SubElement(properties, "{" + M + "}ctrlPr")
            for old in list(control):
                control.remove(old)
            control.append(deepcopy(props))
    wrapper = E.Element("{" + A14 + "}m", nsmap={"a14": A14, "m": M})
    wrapper.append(math_root)
    return wrapper


def _text_run(run, text):
    result = deepcopy(run)
    result.find("a:t", NS).text = text
    return result


def _replace_shape(shape, formulas, converted, counts):
    changed = False
    for paragraph in shape.findall("p:txBody/a:p", NS):
        runs = paragraph.findall("a:r", NS)
        joined = "".join(run.findtext("a:t", default="", namespaces=NS) for run in runs)
        whole = MARKER.fullmatch(joined)
        if whole and len(runs) > 1:
            # Office 可能把一个独立标记拆成多个 run；只移除该公式的标记片段。
            key = whole[1]
            if key not in formulas:
                raise MathError(f"缺少公式映射：{key}")
            node = _math_node(converted[key], runs[0], paragraph, formulas[key])
            index = paragraph.index(runs[0])
            for run in runs:
                paragraph.remove(run)
            paragraph.insert(index, node)
            counts[key] += 1
            changed = True
        else:
            for run in runs:
                text = run.findtext("a:t", default="", namespaces=NS)
                matches = list(MARKER.finditer(text))
                if not matches:
                    continue
                replacements, offset = [], 0
                for match in matches:
                    key = match[1]
                    if key not in formulas:
                        raise MathError(f"缺少公式映射：{key}")
                    if match.start() > offset:
                        replacements.append(_text_run(run, text[offset:match.start()]))
                    replacements.append(_math_node(converted[key], run, paragraph, formulas[key]))
                    counts[key] += 1
                    offset = match.end()
                if offset < len(text):
                    replacements.append(_text_run(run, text[offset:]))
                index = paragraph.index(run)
                paragraph.remove(run)
                for node in reversed(replacements):
                    paragraph.insert(index, node)
                changed = True
        remaining = "".join(node.text or "" for node in paragraph.findall("a:r/a:t", NS))
        if "{{MATH:" in remaining:
            raise MathError("公式标记无效或跨多个带格式片段；请把该标记放进独立文本框")
    # 直接使用 Office 2010+ 的 a14:m。LibreOffice 会跳过只含 Choice/a14 的
    # AlternateContent；不加该包装，也不写图片或普通文本的退化分支。
    return changed


def validate(path, expected=None):
    """结构检查；不冒充 PowerPoint/希沃真机或逐页视觉验收。"""
    count, pages, structures = 0, [], Counter()
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if not SLIDE.fullmatch(name):
                continue
            root = _xml(archive.read(name))
            if "{{MATH:" in "".join(root.itertext()):
                raise MathError(f"{name} 有未替换的公式标记")
            zones = root.findall(".//a14:m", NS)
            for zone in zones:
                if zone.getparent().tag != "{" + A + "}p" or len(zone) != 1 or zone[0].tag not in {"{" + M + "}oMath", "{" + M + "}oMathPara"}:
                    raise MathError(f"{name} 的 a14:m 不符合 Office Math 结构")
                maths = list(zone.iter("{" + M + "}oMath"))
                if not maths or not zone.findall(".//m:t", NS):
                    raise MathError(f"{name} 的原生公式为空")
                if any(E.QName(node).namespace == W for node in zone.iter()):
                    raise MathError(f"{name} 的公式残留 Word 专用元素")
                for node in zone.iter():
                    if E.QName(node).namespace == M and E.QName(node).localname in STRUCTURES:
                        structures[E.QName(node).localname] += 1
                count += len(maths)
            if zones:
                pages.append(name)
    if not count or (expected is not None and count != expected):
        raise MathError(f"原生公式数量不匹配：实际 {count}，期望 {expected if expected is not None else '至少 1'}")
    return {"ok": True, "equations": count, "slides_with_math": pages, "structures": dict(structures)}


def inject(source, output, formulas):
    _specs(formulas)
    source, output = Path(source).expanduser(), Path(output).expanduser()
    if source.suffix.lower() != ".pptx" or not source.is_file() or output.suffix.lower() != ".pptx":
        raise MathError("输入须是已有 .pptx，输出须是新的 .pptx 路径")
    if output.exists() or output.is_symlink() or source.resolve() == output.resolve():
        raise MathError("输出已存在或与源文件相同；请选择新文件名，原件保持只读")
    if any(path.is_symlink() for path in output.parents):
        raise MathError("输出路径不能经过符号链接")
    converted = {key: latex_to_omml(spec["tex"]) for key, spec in formulas.items()}
    replacements, counts = {}, Counter()
    with zipfile.ZipFile(source) as archive:
        if len(set(archive.namelist())) != len(archive.namelist()):
            raise MathError("PPTX 含重名 ZIP 项")
        for name in archive.namelist():
            if not SLIDE.fullmatch(name):
                continue
            root = _xml(archive.read(name))
            changed = False
            for shape in root.findall(".//p:sp", NS):
                changed = _replace_shape(shape, formulas, converted, counts) or changed
            if changed:
                replacements[name] = E.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)
        unused = set(formulas) - set(counts)
        if unused:
            raise MathError("这些公式没有对应标记：" + "、".join(sorted(unused)))
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix=".omml-", suffix=".pptx", dir=output.parent, delete=False) as temporary:
            stage = Path(temporary.name)
        try:
            with zipfile.ZipFile(stage, "w", zipfile.ZIP_DEFLATED) as target:
                for entry in archive.infolist():
                    target.writestr(entry, replacements.get(entry.filename, archive.read(entry.filename)))
            report = validate(stage)
            # 同目录硬链接原子发布且拒绝覆盖竞争期间新出现的目标文件。
            os.link(stage, output)
        finally:
            stage.unlink(missing_ok=True)
    return {**report, "inserted": sum(counts.values()), "occurrences": dict(counts), "output": str(output)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path)
    parser.add_argument("formulas", type=Path, nargs="?")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.check:
            result = validate(args.source)
        else:
            if not args.formulas or not args.out:
                parser.error("注入公式时须提供 formulas.json 与 --out")
            result = inject(args.source, args.out, json.loads(args.formulas.read_text(encoding="utf-8")))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (MathError, OSError, ValueError, zipfile.BadZipFile, E.XMLSyntaxError) as exc:
        parser.exit(1, f"公式处理失败：{exc}\n")


if __name__ == "__main__":
    main()
