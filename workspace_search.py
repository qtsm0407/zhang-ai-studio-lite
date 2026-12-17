"""workspace_search.py — 资料、题组、考次的统一查找索引（只用标准库，不导入 qbank）。

    python3 workspace.py search 滚动3                      按名称、简称、章节找资料、题组与考次
    python3 workspace.py search 正切 导学案 --kind 资料 --limit 5
    python3 workspace.py search --overview                   目录概览：各类数量、书架、系列名、考次
    python3 workspace.py search --eval tests/fixtures/资料搜索评测.json    命中率评测

索引由 `workspace.py index` 顺带生成到 工作台/search.sqlite（生成物，不进 Git），来源都是工作台已有的生成文件与
命令边界：工作台/catalog.json（资料）、`qb bank lessons --json` 与 工作台/题库/（题组及其原件）、考试/<考次>/试卷.json
（考次）。来源比索引新时查询前自动重建。只收公开白名单里的东西，不含私有资料。

匹配规则（查询与标题做同样的归一化）：全角转半角、大小写统一，中文数字转阿拉伯数字（“（三）”“第三章”“必修一”），
数字按数值比较（“周考2”＝“周考02”），中文按二字片段计覆盖率，少量别名（测评卷≈单元卷、课件≈PPT 等），
标题权重高于文件夹与路径；查询里的数字没出现在标题里要扣分。不是向量语义检索。
"""
from collections import Counter, defaultdict
import json
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata

DB_NAME = "search.sqlite"
SCHEMA = "workspace-search/v8"
KINDS = ("资料", "题组", "考次")
TYPES = ("备课稿", "课件", "学案", "习题", "试卷", "讲义", "教材")
DEFAULT_LIMIT = 8
MAX_LIMIT = 30
CN_DIGIT = {c: n for n, c in enumerate("一二三四五六七八九", 1)}
# 中文数字转成阿拉伯数字，但“三角函数”“一元二次”“统一”这类词里的不算数字
CN_NUMBER = re.compile(r"(?<![统唯单同万])(?:[一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九])(?![角元次项般致些样定直切起对数])")
NUMBER = re.compile(r"\d+(?:\.\d+)*")
STOP = re.compile(r"那份|这份|那个|这个|有没有|有哪些|帮我|给我|找一下|查一下|一下|是什么|在哪|的")
SPLIT = re.compile(r"[\s,，、;；:：/|()（）\[\]【】<>《》“”\"'·.。!?！？~～\-—_+=#]+")
# 查询词的别名：命中任一写法都算命中该词；值里的 type: 表示按资料类型命中
ALIASES = {
    "学案": ["学案", "导学案", "type:学案"], "导学案": ["导学案", "type:学案"],
    "课件": ["课件", "ppt", "pptx", "幻灯片", "type:课件"], "ppt": ["ppt", "pptx", "课件", "type:课件"], "幻灯片": ["课件", "type:课件"],
    "测评卷": ["测评卷", "单元卷", "单元测试"], "单元卷": ["测评卷", "单元卷", "单元测试"], "单元测试": ["测评卷", "单元卷", "单元测试"],
    "卷子": ["试卷", "卷", "type:试卷"], "试卷": ["试卷", "卷", "type:试卷"], "考卷": ["试卷", "考卷", "type:试卷"],
    "周测": ["周测", "周考", "周练"], "周练": ["周测", "周考", "周练"], "周考": ["周考", "周测"],
    "答案": ["答案", "解析"], "解析": ["解析", "答案"], "讲义": ["讲义", "type:讲义"], "教案": ["教案", "备课稿", "type:备课稿"],
    "备课稿": ["备课稿", "教案", "type:备课稿"], "习题": ["习题", "练习", "type:习题"], "练习": ["练习", "习题", "作业"],
    "作业": ["作业", "练习"], "滚动练习": ["滚动"], "滚动卷": ["滚动"], "滚动训练": ["滚动训练", "滚动"], "课本": ["课本", "教材", "type:教材"], "教材": ["教材", "课本", "type:教材"],
}
ANSWER_WORDS = ("答案", "解析", "解析版")


# ---------------- 归一化 ----------------
def cn_value(text):
    """一…九十九 的中文数字 → int。"""
    if "十" not in text:
        return CN_DIGIT[text]
    tens, _, ones = text.partition("十")
    return (CN_DIGIT[tens] if tens else 1) * 10 + (CN_DIGIT[ones] if ones else 0)


def norm(text):
    """全角转半角、小写、中文数字转阿拉伯数字（两侧同样处理，所以“一元二次”变“1元2次”也照样相互匹配）。"""
    text = unicodedata.normalize("NFKC", str(text or "")).lower()
    text = CN_NUMBER.sub(lambda m: f" {cn_value(m.group(0))} ", text)
    text = re.sub(r"第\s*(\d+)\s*(章|节|课时|单元|册|课)", r" 第\1\2 ", text)      # “第 3 章”合成一个词
    return re.sub(r"\s+", " ", text).strip()


def number_key(token):
    """数字按数值比较：02 → 2，2.10 → 2.10（小节号逐段去掉前导零）。"""
    return ".".join(str(int(part)) for part in token.split("."))


def numbers(text):
    """(独立的数字, 小节号的首段)：“滚动习题(3) 范围2.1~2.3” → ({3, 2.1, 2.3}, {2})。"""
    plain, heads = set(), set()
    for token in NUMBER.findall(text):
        plain.add(number_key(token))
        if "." in token:
            heads.add(number_key(token.split(".")[0]))
    return plain, heads


def bigrams(text):
    text = re.sub(r"\s+", "", text)
    return {text[i:i + 2] for i in range(len(text) - 1)} if len(text) > 1 else ({text} if text else set())


def parse_query(query):
    """查询 → (词列表, 数字集合, 是否问答案)。“第3章”这类保留为一个词，其余数字另行提取；停用词去掉。"""
    text = norm(STOP.sub(" ", unicodedata.normalize("NFKC", query or "")))
    units = re.findall(r"第\d+(?:章|节|课时|单元|册|课)", text)
    text = re.sub(r"第\d+(?:章|节|课时|单元|册|课)", " ", text)
    nums = {number_key(t) for t in NUMBER.findall(text)}
    words = units + [w for w in SPLIT.split(NUMBER.sub(" ", text)) if w]
    wants_answer = any(w in ANSWER_WORDS for w in words)
    return words, nums, wants_answer


# ---------------- 建索引 ----------------
def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _qb_lessons(root):
    """题组清单经 qb 命令边界取得（与 qb bank lessons 的 file_id 一致）。"""
    if not (root / "qb").exists():
        return []
    proc = subprocess.run([sys.executable, str(root / "qb"), "bank", "lessons", "--json"], cwd=root, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=300, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    try:
        envelope = json.loads(proc.stdout.decode("utf-8"))
    except ValueError:
        raise ValueError("qb bank lessons 没有输出 JSON：" + proc.stderr.decode("utf-8", "replace")[-300:]) from None
    if not envelope.get("ok"):
        raise ValueError("qb bank lessons 失败：" + "；".join(map(str, envelope.get("errors") or [])))
    return envelope["data"]["lessons"]


def _deleted(root, relative, *, materials=False):
    """删除状态独立于生成快照；旧快照也不能把已删除内容重新带回搜索。"""
    try:
        data = json.loads((root / relative).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    items = data.get("items") if isinstance(data, dict) else None
    if materials:
        if not isinstance(items, list) or any(not isinstance(x, dict) or not isinstance(x.get("path"), str) for x in items):
            raise ValueError("资料删除记录格式错误")
        return {x["path"] for x in items}
    if not isinstance(items, dict):
        raise ValueError("题目删除记录格式错误")
    return set(items)


def _bank_index(root):
    spec = (_read_json(root / "工作区.json") or {}).get("question_bank")
    return root / spec["index"] if spec else None


def _bank_originals(root, lessons):
    """题组 → 原件与可用题数；新快照使用 qb 的 file_id，旧快照才按最长 ID 前缀兼容。"""
    ids = sorted((row["file_id"] for row in lessons), key=len, reverse=True)
    known = set(ids)
    originals, usable = defaultdict(set), Counter()
    index = _bank_index(root)
    deleted = _deleted(root, index.with_name("删除记录.json")) if index else set()
    directory = _read_json(root / "工作台" / "题库" / "目录.json") or {}
    for shelf in directory.get("shelves") or []:
        data = _read_json(root / "工作台" / "题库" / shelf["file"]) or {}
        for item in data.get("items") or []:
            if item["id"] in deleted:
                continue
            fid = item.get("file_id") if "file_id" in item else next((f for f in ids if item["id"].startswith(f + "-")), None)
            if fid not in known:
                continue
            usable[fid] += bool(item.get("usable"))
            for key in ("original", "original_answer"):
                if item.get(key):
                    originals[fid].add("教学资料/" + item[key])
    return originals, usable


def _documents(root):
    catalog = _read_json(root / "工作台" / "catalog.json") or {}
    deleted = _deleted(root, "资料删除记录.json", materials=True)
    lessons = _qb_lessons(root)
    originals, usable = _bank_originals(root, lessons)
    sets_by_path = defaultdict(list)
    for fid, paths in originals.items():
        for path in paths:
            sets_by_path[path].append(fid)
    docs = []
    for item in catalog.get("items") or []:
        if item["path"] in deleted:
            continue
        meta = {k: item.get(k) for k in ("type", "subtype", "shelf", "book", "chapter", "chapters", "section", "lesson", "format", "answer", "path")}
        meta["preview"] = bool(item.get("preview"))
        meta["sets"] = sorted(sets_by_path.get(item["path"], []))
        path = re.sub(r"^教学资料/", "", item.get("path") or "")          # 共同前缀不参与匹配（否则“资料”处处命中）
        docs.append(("资料", item["id"], item["title"], " ".join((str(item.get("folder") or ""), path)),
                     " ".join(str(item.get(k) or "") for k in ("type", "subtype", "shelf", "book")), meta))
    for row in lessons:
        meta = {k: row.get(k) for k in ("part", "chapter", "chapters", "section", "sections", "lesson", "count")}
        meta["usable"] = usable.get(row["file_id"], 0)
        meta["originals"] = sorted(originals.get(row["file_id"], []))[:2]
        meta["topics"] = row.get("topics") or []
        rest = ([re.sub(r"^教学资料/", "", p) for p in meta["originals"]] + meta["topics"]
                + [f"第{chapter}章" for chapter in meta.get("chapters") or []])
        docs.append(("题组", row["file_id"], row["title"], " ".join(rest), row.get("part") or "", meta))
    exam_root = root / "考试"
    for paper_path in sorted(exam_root.glob("*/试卷.json")) if exam_root.is_dir() else []:
        paper = _read_json(paper_path) or {}
        name = paper.get("exam") or paper_path.parent.name
        meta = {"date": paper.get("date"), "scope": paper.get("scope") or [], "items": len(paper.get("items") or []),
                "full_total": paper.get("full_total")}
        docs.append(("考次", name, name, " ".join(meta["scope"]), "考试 试卷分析", meta))
    return docs


def sources(root):
    root = Path(root)
    paths = [root / "工作台" / "catalog.json", root / "工作台" / "题库" / "目录.json", root / "工作区.json", root / "资料删除记录.json"]
    index = _bank_index(root)
    if index:
        paths += [index, index.with_name("删除记录.json")]
    if (root / "考试").is_dir():
        paths += sorted((root / "考试").glob("*/试卷.json"))
    return [p for p in paths if p.exists()]


def _deletion_revision(root):
    digest = hashlib.sha256()
    index = _bank_index(root)
    paths = [root / "资料删除记录.json"] + ([index.with_name("删除记录.json")] if index else [])
    for path in paths:
        try:
            digest.update(path.read_bytes())
        except FileNotFoundError:
            pass
        digest.update(b"\0")
    return digest.hexdigest()


def build_search(root):
    """重建 工作台/search.sqlite（先写临时文件再替换）。返回条数统计。"""
    root = Path(root).resolve()
    t0 = time.monotonic()
    revision = _deletion_revision(root)
    docs = _documents(root)
    out_dir = root / "工作台"
    out_dir.mkdir(exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=out_dir, prefix=".search-", suffix=".sqlite")
    os.close(fd)
    try:
        db = sqlite3.connect(temp)
        db.execute("create table meta (key text primary key, value text)")
        db.execute("create table docs (kind text, key text, title text, ntitle text, nrest text, nmeta text, nall text, meta text)")
        db.executemany("insert into docs values (?,?,?,?,?,?,?,?)",
                       [(kind, key, title, norm(title), norm(rest), norm(extra), norm(" ".join((title, rest, extra))),
                         json.dumps(meta, ensure_ascii=False)) for kind, key, title, rest, extra, meta in docs])
        db.execute("insert into meta values ('schema', ?)", (SCHEMA,))
        db.execute("insert into meta values ('deletion_revision', ?)", (revision,))
        db.commit()
        db.close()
        if revision != _deletion_revision(root):
            raise ValueError("删除状态在构建搜索索引时变化，请重试")
        os.replace(temp, out_dir / DB_NAME)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    counts = Counter(d[0] for d in docs)
    return {"ok": True, "count": len(docs), "kinds": {k: counts.get(k, 0) for k in KINDS}, "ms": int((time.monotonic() - t0) * 1000)}


def _schema(path, key="schema"):
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = db.execute("select value from meta where key = ?", (key,)).fetchone()
        finally:
            db.close()
        return row[0] if row else None
    except sqlite3.Error:
        return None


def open_db(root, rebuild=True):
    """打开索引；缺失或比来源旧时先重建（rebuild=False 时只报告过期）。"""
    root = Path(root).resolve()
    path = root / "工作台" / DB_NAME
    stale = (not path.exists() or any(p.stat().st_mtime > path.stat().st_mtime for p in sources(root)) or _schema(path) != SCHEMA
             or _schema(path, "deletion_revision") != _deletion_revision(root))
    if stale and rebuild:
        if not (root / "工作台" / "catalog.json").exists():
            raise ValueError("还没有资料目录：先运行 python3 workspace.py index")
        build_search(root)
        stale = False
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    return db, stale


# ---------------- 查询 ----------------
def _alternatives(word):
    return ALIASES.get(word, [word])


def _score(row, words, nums, wants_answer):
    kind, key, title, ntitle, nrest, nmeta, nall, meta = row
    meta = json.loads(meta)
    score, hits, missing, anchored = 0.0, [], [], False
    doc_type = meta.get("type") or ""
    for word in words:
        best, where = 0.0, None
        unit = re.fullmatch(r"第(\d+)章", word)
        if unit and (meta.get("chapter") == int(unit.group(1)) or int(unit.group(1)) in (meta.get("chapters") or [])):
            best, where = 8.0, "章"
        for alt in _alternatives(word):
            if alt.startswith("type:"):
                if doc_type == alt[5:] and best < 7.0:
                    best, where = 7.0, "类型"
                continue
            alt = norm(alt)
            if alt and alt in ntitle:
                best, where = max(best, 10.0), "标题"
            elif alt and (alt in nrest or alt in nmeta):
                if best < 4.0:
                    best, where = 4.0, "目录"
            elif len(alt) > 2:
                grams = bigrams(alt)
                cover_t = len(grams & bigrams(ntitle)) / len(grams)
                cover_r = len(grams & bigrams(nrest)) / len(grams)
                partial = max(8.0 * cover_t, 3.0 * cover_r) if max(cover_t, cover_r) >= 0.5 else 0.0
                if partial > best:
                    best, where = partial, "标题" if 8.0 * cover_t >= 3.0 * cover_r else "目录"
        if best:
            score += best
            hits.append(word)
            anchored = anchored or where in ("标题", "类型", "章")
        else:
            missing.append(word)
    if words and not anchored:          # 标题里一个词都没有：只靠目录路径碰上的，数字也不再加分
        return None
    plain, heads = numbers(ntitle)
    rest_plain, _ = numbers(nrest)
    for n in nums:
        if n in plain:
            score += 8.0
        elif n in heads or n == str(meta.get("chapter")):
            score += 1.0
        elif n in rest_plain:
            score += 1.0
        else:
            score -= 4.0
            missing.append(n)
            continue
        hits.append(n)
    if not hits:
        return None
    is_answer = bool(meta.get("answer")) or any(w in ntitle for w in ANSWER_WORDS)
    if kind == "资料":
        score += 3.0 if (wants_answer and is_answer) else (-1.0 if is_answer else 0.0)
    score -= len(ntitle) / 200.0          # 同分时短标题在前
    return score, hits, missing, meta


def _row(kind, key, title, meta, hits, missing):
    reason = "命中：" + "、".join(dict.fromkeys(hits)) + (("；未命中：" + "、".join(dict.fromkeys(missing))) if missing else "")
    if kind == "资料":
        out = {"title": title, "type": meta.get("type"), "shelf": meta.get("shelf"), "book": meta.get("book"),
               "chapter": meta.get("chapter"), "chapters": meta.get("chapters"), "section": meta.get("section"), "answer": bool(meta.get("answer")),
               "path": meta.get("path"), "preview": meta.get("preview")}
        if meta.get("sets"):
            out["bank_sets"] = meta["sets"]
    elif kind == "题组":
        out = {"set": key, "title": title, "part": meta.get("part"), "chapter": meta.get("chapter"), "section": meta.get("section"),
               "chapters": meta.get("chapters"), "sections": meta.get("sections"),
               "lesson": meta.get("lesson"), "count": meta.get("count"), "usable": meta.get("usable")}
    else:
        out = {"exam": key, "date": meta.get("date"), "scope": meta.get("scope"), "items": meta.get("items"), "full_total": meta.get("full_total")}
    out["why"] = reason
    return {k: v for k, v in out.items() if v not in (None, [], "")}


def search(root, query, kinds=None, type=None, book=None, chapter=None, limit=DEFAULT_LIMIT):
    """按类分组返回最相关的条目。kinds 缺省为三类都查；type/book/chapter 只过滤资料（chapter 也过滤题组）。"""
    t0 = time.monotonic()
    words, nums, wants_answer = parse_query(query)
    if not words and not nums:
        raise ValueError("查询为空：给出资料名、简称、章节或主题词，如 滚动3、正切 导学案、周考02")
    limit = max(1, min(int(limit), MAX_LIMIT))
    kinds = [k for k in (kinds or KINDS) if k in KINDS]
    db, stale = open_db(root)
    try:
        like = sorted({f"%{alt}%" for w in words for a in _alternatives(w) if not a.startswith("type:")
                       for alt in ([norm(a)] if len(norm(a)) <= 2 else bigrams(norm(a)))})
        types = sorted({a[5:] for w in words for a in _alternatives(w) if a.startswith("type:")})
        if not words:
            like = [f"%{n.split('.')[0]}%" for n in nums]
        clause = " or ".join(["nall like ?"] * len(like) + ["json_extract(meta, '$.type') = ?"] * len(types)
                             + (["(json_extract(meta, '$.chapter') = ? or exists (select 1 from json_each(meta, '$.chapters') where value = ?))"]
                                if any(re.fullmatch(r"第\d+章", w) for w in words) else [])) or "1"
        chapters = [int(w[1:-1]) for w in words if re.fullmatch(r"第\d+章", w)][:1]
        placeholders = ",".join("?" * len(kinds))
        rows = db.execute(f"select * from docs where kind in ({placeholders}) and ({clause})", [*kinds, *like, *types, *chapters, *chapters]).fetchall()
    finally:
        db.close()
    groups, totals = {k: [] for k in kinds}, Counter()
    for row in rows:
        scored = _score(row, words, nums, wants_answer)
        if not scored:
            continue
        score, hits, missing, meta = scored
        kind = row[0]
        if kind != "资料" and set(missing) & set(words):      # 题组、考次要所有词都对上，否则只是噪声
            continue
        if type and (kind != "资料" or meta.get("type") != type):
            continue
        if book and kind == "资料" and meta.get("book") != book:
            continue
        if (chapter is not None and kind in ("资料", "题组") and meta.get("chapter") != chapter
                and chapter not in (meta.get("chapters") or [])):
            continue
        groups[kind].append((score, _row(kind, row[1], row[2], meta, hits, missing)))
        totals[kind] += 1
    result = {"query": query, "parsed": {"words": words, "numbers": sorted(nums)}, "stale": stale}
    for kind in kinds:
        ranked = sorted(groups[kind], key=lambda pair: -pair[0])
        top = ranked[0][0] if ranked else 0
        # 明显落后于第一名的（不到 65%）不返回，免得凑数
        result[kind] = [row for score, row in ranked if score >= top * 0.65][:limit]
        result[kind + "_total"] = totals[kind]
    result["ms"] = round((time.monotonic() - t0) * 1000, 1)
    return result


# ---------------- 概览 ----------------
def _series(titles):
    """标题里“名字 + 编号”重复出现的系列（滚动习题 1–12、单元素养测评卷 1–5、周考 1–2…）。"""
    found = defaultdict(set)
    for title in titles:
        text = re.sub(r"^\s*\d+\s*[-_.、]\s*", "", norm(title))      # 去掉“05-”这类排序号
        m = re.match(r"([^\d\[\]]{2,12}?)\s*(\d{1,2})(?![\d.])", text)
        if m:
            name = re.sub(r"[\s(\[【]+$", "", m.group(1)).strip()
            if len(name) >= 2 and not re.search(r"第$|章$", name):
                found[name].add(int(m.group(2)))
    return sorted(((name, sorted(ns)) for name, ns in found.items() if len(ns) >= 3), key=lambda x: -len(x[1]))


def overview(root):
    db, stale = open_db(root)
    try:
        rows = db.execute("select kind, key, title, meta from docs").fetchall()
    finally:
        db.close()
    counts = Counter(r[0] for r in rows)
    material = [json.loads(r[3]) for r in rows if r[0] == "资料"]
    sets = [(r[1], r[2], json.loads(r[3])) for r in rows if r[0] == "题组"]
    exams = [(r[1], json.loads(r[3])) for r in rows if r[0] == "考次"]
    series = _series([r[2] for r in rows if r[0] in ("资料", "题组")])[:25]
    return {
        "counts": {k: counts.get(k, 0) for k in KINDS}, "stale": stale,
        "资料": {"by_type": dict(Counter(m.get("type") for m in material).most_common()),
                "by_shelf": dict(Counter(m.get("shelf") for m in material).most_common()),
                "by_book": dict(Counter(m.get("book") or "未归册" for m in material).most_common()),
                "by_chapter": {str(k): v for k, v in sorted(Counter(m.get("chapter") for m in material if m.get("chapter")).items())}},
        "题组": {"by_part": dict(Counter(m.get("part") for _, _, m in sets).most_common()),
                "questions": sum(m.get("count") or 0 for _, _, m in sets), "usable": sum(m.get("usable") or 0 for _, _, m in sets)},
        "系列": [{"name": name, "numbers": f"{ns[0]}–{ns[-1]}" if ns == list(range(ns[0], ns[-1] + 1)) else ns} for name, ns in series],
        "考次": [{"exam": key, "scope": m.get("scope"), "items": m.get("items")} for key, m in exams],
        "说明": "找具体资料按名称、简称、章节或主题词查（MCP 的 find，命令行 workspace.py search）；题组编号交给 bank_search 的 set（命令行 qb bank search --set）取整组题目",
    }


# ---------------- 评测 ----------------
def evaluate(root, cases_path, k=3):
    """评测集：[{q, expect:{kind, title|set|exam}}]；报告前 1 / 前 k 命中率与未命中的查询。"""
    cases = json.loads(Path(cases_path).read_text(encoding="utf-8"))["cases"]
    hit1 = hitk = 0
    misses, later = [], []
    for case in cases:
        expect = case["expect"]
        kind = expect["kind"]
        rows = search(root, case["q"], kinds=[kind], limit=k)[kind]

        def ok(row):
            if "set" in expect:
                return row.get("set") == expect["set"]
            if "exam" in expect:
                return row.get("exam") == expect["exam"]
            return all(part in norm(row.get("title")) for part in map(norm, expect["title"].split("&")))
        ranks = [i for i, row in enumerate(rows) if ok(row)]
        hit1 += bool(ranks and ranks[0] == 0)
        hitk += bool(ranks)
        if ranks and ranks[0] > 0:
            later.append({"q": case["q"], "rank": ranks[0] + 1, "first": rows[0].get("title") or rows[0].get("set") or rows[0].get("exam")})
        if not ranks:
            misses.append({"q": case["q"], "expect": expect, "got": [r.get("title") or r.get("set") or r.get("exam") for r in rows]})
    n = len(cases)
    return {"cases": n, "hit@1": round(hit1 / n, 3), f"hit@{k}": round(hitk / n, 3), "misses": misses, "not_first": later}
