#!/usr/bin/env python3
"""extract_quanpin.py — 从《全品学练考 必修第一册 RJA》Word 资料抽取题目，生成题库 JSON（原 iCloud 工具/qbank_extract.py）。

用法：
    python3 qb ingest quanpin --chapters 1 2            # 抽取第一、二章（导学案/练习册/备用题库/测评卷/教师备用习题）
    python3 qb ingest quanpin --chapters 1 2 --compile  # 抽取后逐文件 XeLaTeX 编译检查，按行号定位到题
    python3 qb ingest quanpin --only "1.3" --chapters 1 --print   # 调试：只处理文件名含 1.3 的文件并打印题目

原件在 originals_root 下的 配置.json originals.quanpin_book；输出：题库/必修1/第X章/<前缀>-<编号>.json、media/、index.json、待修清单.md
"""
import argparse, glob, hashlib, json, os, re, subprocess, sys

from qbank import bank as Q
from qbank.docx_math import DocxReader, Atom, atoms_plain, atoms_latex, UNKNOWN_OMML
from qbank.envelope import CliError

SYS_ROOT = Q.ROOT                                                  # 仓库根 = 数据根
OUT = os.path.join(SYS_ROOT, '题库', '必修1')
SCRATCH = os.path.join(SYS_ROOT, 'scratch', 'compile')


def book_dir():
    """全品原件目录（originals_root / 配置 originals.quanpin_book）；原件根缺失时返回码 3。"""
    return Q.originals_path('quanpin_book')


originals_rel = Q.originals_rel

CN = {'一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10, '十一': 11, '十二': 12, '十三': 13, '十四': 14, '十五': 15}
CH_NAME = {1: '第一章', 2: '第二章', 3: '第三章', 4: '第四章', 5: '第五章'}
SOURCES = [
    ('dx', '导学案', '3.Word书稿（配套全品学生用书）/0*/*【正文】导学案.docx'),
    ('lx', '练习册', '3.Word书稿（配套全品学生用书）/0*/*【正文】练习册.docx'),
    ('by', '备用题库', '5.Word备用题库（供选用）/0*/*【正文】练习册.docx'),
    ('cp', '测评卷', '3.Word书稿（配套全品学生用书）/测评卷/*【正文】测评卷.docx'),
    ('cb', '备用测评卷', '5.Word备用题库（供选用）/测评卷/*【正文】测评卷.docx'),
    ('js', '教师备用习题', '4.Word教师备用习题/*.docx'),
]
KEY_MATH, KEY_IMG, KEY_OLE = '', '', ''
WARN = []   # (file, id, message)
FILE_WARN = {}   # 题库文件 id → 文件里记下的 file_warnings（write_index 读入，write_todo 汇总全题库的文件级提示）


# ---------------- 文件名解析 ----------------
def parse_name(path, prefix):
    base = os.path.splitext(os.path.basename(path))[0]
    name = re.sub(r'【(正文|答案)】(导学案|练习册|测评卷)', '', base).strip()
    parent = os.path.basename(os.path.dirname(path))
    info = {'chapter': None, 'section': None, 'lesson': None, 'title': name, 'code': None, 'kind': 'lesson', 'scope': None}
    m = re.match(r'0?(\d)\s*第', parent)
    if m:
        info['chapter'] = int(m.group(1))
    if '滚动习题' in name:
        m = re.search(r'滚动习题\(([一二三四五六七八九十]+)\)', name)
        n = CN.get(m.group(1), 0) if m else 0
        info.update(kind='gd', code='gd%02d' % n, title='滚动习题(%s)' % (m.group(1) if m else '?'))
        s = re.search(r'范围\s*([\d.]+)\s*[~～]\s*([\d.]+)', name)
        if s: info['scope'] = [s.group(1), s.group(2)]
        return info
    if '测评卷' in name:
        m = re.match(r'(\d+)\s*(.*?)(?:\s*\[(.*?)\])?\s*$', name)
        n = int(m.group(1)) if m else 0
        info.update(kind='cp', code='%02d' % n, title=(m.group(2).strip() if m else name))
        if m and m.group(3): info['scope'] = m.group(3)
        if info['chapter'] is None:
            c = re.search(r'\[第([一二三四五六])章\]', name)
            info['chapter'] = CN[c.group(1)] if c else 0
        return info
    if '本章总结提升' in name:
        info.update(kind='zj', code='zj%s' % (info['chapter'] or 0), title='本章总结提升')
        return info
    if '习题课' in name:
        m = re.search(r'习题课\(([一二三四五六七八九十]+)\)\s*(.*)', name)
        info.update(kind='xt', code='xt%02d' % (CN.get(m.group(1), 0) if m else 0), title=(m.group(2).strip('　 ') if m else name))
        return info
    if '拓展微课' in name or '微专题' in name:
        m = re.search(r'(拓展微课|微专题)\(([一二三四五六七八九十]+)\)\s*(.*)', name)
        n = CN.get(m.group(2), 0) if m else 0
        info.update(kind='wk', code='wk%02d' % n, title=(m.group(3).strip() if m else name))
        return info
    secs = re.findall(r'\d+\.\d+(?:\.\d+)?', name)
    if secs:
        info['section'] = secs[-1]
        if info['chapter'] is None:
            info['chapter'] = int(secs[-1].split('.')[0])
    m = re.search(r'第(\d+)课时', name)
    if m:
        info['lesson'] = int(m.group(1))
    parts = [p for p in re.split(r'(?:^|\s)\d{2}\s+', name) if p.strip()]
    tail = parts[-1] if parts else name
    tail = re.sub(r'^\d+\.\d+(?:\.\d+)?\s*', '', tail)
    tail = re.sub(r'^第\d+课时\s*', '', tail).strip('　 ')
    info['title'] = tail or name
    info['code'] = (info['section'] or re.sub(r'[^0-9A-Za-z\u4e00-\u9fff]+', '', name)[:12]) + ('-%d' % info['lesson'] if info['lesson'] else '')
    return info


# ---------------- 段落包装 ----------------
def atom_key(a):
    k = a['kind']
    if k == 'text': return a['ch']
    if k == 'math': return KEY_MATH
    if k == 'img': return KEY_IMG
    if k == 'ole': return KEY_OLE
    if k == 'tab': return '\t'
    if k == 'br': return '\n'
    return ''


class Para:
    def __init__(self, atoms):
        self.atoms = list(atoms)
        self.key = ''.join(atom_key(a) for a in self.atoms)

    def sub(self, i, j=None):
        return Para(self.atoms[i:j])

    def strip(self):
        i, j = 0, len(self.atoms)
        while i < j and self.key[i] in ' \t　\n': i += 1
        while j > i and self.key[j - 1] in ' \t　\n': j -= 1
        return self.sub(i, j)

    def images(self):
        return [a for a in self.atoms if a['kind'] == 'img']

    def has_ole(self):
        return any(a['kind'] == 'ole' for a in self.atoms)

    def is_image_only(self):
        return bool(self.images()) and not self.key.replace(KEY_IMG, '').strip(' \t　\n')

    def is_blank(self):
        return not self.key.strip(' \t　\n') and not self.images()

    def render(self, img_paths, sets=('R', 'Q', 'Z', 'N')):
        p = self.strip()
        return {'plain': atoms_plain(p.atoms).strip(), 'latex': atoms_latex(p.atoms, img_paths=img_paths, sets=sets)}

    def plain(self):
        return atoms_plain(self.atoms)


def join_paras(paras):
    atoms = []
    for i, p in enumerate(paras):
        if i: atoms.append(Atom(kind='br'))
        atoms.extend(p.atoms)
    return Para(atoms)


def render_paras(paras, img_paths, sets=('R', 'Q', 'Z', 'N')):
    paras = [p for p in paras if not p.is_blank()]
    if not paras: return None
    if len(paras) == 1: return paras[0].render(img_paths, sets)
    rs = [p.render(img_paths, sets) for p in paras]
    return {'plain': '\n'.join(r['plain'] for r in rs), 'latex': r'\par '.join(r['latex'] for r in rs)}


# ---------------- 选项 / 小问切分 ----------------
def split_options(para):
    k = para.key
    hits = []
    for m in re.finditer(r'([A-D])[.．]', k):
        if m.start() == 0 or k[m.start() - 1] in ' \t　':
            if not hits or ord(m.group(1)) == ord(hits[-1][2]) + 1:
                hits.append((m.start(), m.end(), m.group(1)))
    if not hits or hits[0][2] != 'A' and not hits:
        return None
    if k[:hits[0][0]].strip(' \t　'):
        return None                      # 标签前还有正文，不是选项行
    opts = []
    for idx, (s, e, label) in enumerate(hits):
        end = hits[idx + 1][0] if idx + 1 < len(hits) else len(k)
        opts.append((label, para.sub(e, end).strip()))
    return opts


def math_labels(para):
    """整个公式就是 (1)(2)… 的公式对象（试卷常把小问编号打成公式），返回 [(start, end, n)]，位置按 key。"""
    out, pos = [], 0
    for a in para.atoms:
        width = len(atom_key(a))
        m = re.fullmatch(r'\s*[(（]\s*(\d)\s*[)）]\s*', a.get('latex') or '') if a['kind'] == 'math' else None
        if m and width:
            out.append((pos, pos + width, int(m.group(1))))
        pos += width
    return out


def split_subparts(para):
    """返回 [(label|None, Para)]；小问标记 (1)(2)…（正文或整个公式）出现在段首或句末之后才算。"""
    k = para.key
    marks = []
    cands = [(m.start(), m.end(), int(m.group(1))) for m in re.finditer(r'[(（](\d)[)）]', k)] + math_labels(para)
    for s, e, n in sorted(cands):
        prev = k[s - 1] if s else ''
        if s == 0 or prev in ' \t　．.;；:：\n':
            if not marks or n == marks[-1][2] + 1:
                marks.append((s, e, n))
    if not marks:
        return [(None, para)]
    pieces = []
    if k[:marks[0][0]].strip(' \t　'):
        pieces.append((None, para.sub(0, marks[0][0])))
    for idx, (s, e, n) in enumerate(marks):
        end = marks[idx + 1][0] if idx + 1 < len(marks) else len(k)
        pieces.append(('(%d)' % n, para.sub(e, end)))
    return pieces


def build_item(paras):
    """把一道题的若干段落整理成 题干 / 小问 / 选项 / 图。"""
    item = {'text': [], 'options': [], 'figures': [], 'subparts': []}
    target = item
    for para in paras:
        if para.is_blank():
            continue
        if para.is_image_only():
            target['figures'].extend(para.images()); continue
        opts = split_options(para)
        if opts:
            target['options'].extend(opts); continue
        for label, piece in split_subparts(para):
            if label:
                sp = {'label': label, 'text': [], 'options': [], 'figures': []}
                item['subparts'].append(sp); target = sp
            piece = piece.strip()
            if piece.key.strip(' \t　\n') or piece.images():
                # 小问首段里可能紧跟选项（如 “(1)……A.…”），再切一次
                o2 = None
                m = re.search(r'(?:^|[\s　])A[.．]', piece.key)
                if m and m.start() > 0:
                    head, tail = piece.sub(0, m.start()), piece.sub(m.start())
                    o2 = split_options(tail.strip())
                    if o2: piece = head.strip()
                target['text'].append(piece)
                if o2: target['options'].extend(o2)
    return item


# ---------------- 答案内容解析 ----------------
def parse_answer(paras, img_paths=None):
    big = join_paras([p for p in paras if not p.is_blank()]).strip()
    k = big.key
    res = {'answer': None, 'sub_answers': {}, 'solution': None}
    if not k.strip():
        return res
    idx = k.find('[解析]')
    if idx >= 0:
        ans, sol = big.sub(0, idx).strip(), big.sub(idx + 4).strip()
    elif re.match(r'^\s*(\(\d\)\s*)?(\[解析\]|(解|证明|解析|证)\s*[:：])', k):
        ans, sol = None, big
    else:
        ans, sol = big, None
    if ans is not None and ans.key.strip():
        marks = [(m.start(), m.end(), m.group(1)) for m in re.finditer(r'\((\d)\)', ans.key)
                 if m.start() == 0 or ans.key[m.start() - 1] in ' \t　\n']
        # 小问编号打成公式或全角（1），只认段首、换行、“解：”“【详解】”之后的，并只留从 (1) 起连续的编号（“由(1)得”里的不算）
        extra = [(st, e, str(n)) for st, e, n in math_labels(ans) + [(m.start(), m.end(), int(m.group(1))) for m in re.finditer(r'（(\d)）', ans.key)]
                 if st == 0 or ans.key[st - 1] in ' \t　\n:：】']
        if extra:
            seq = []
            for m in sorted(marks + extra):
                if int(m[2]) == len(seq) + 1: seq.append(m)
            marks = seq
        if marks and marks[0][2] == '1':
            for i, (s, e, n) in enumerate(marks):
                end = marks[i + 1][0] if i + 1 < len(marks) else len(ans.key)
                res['sub_answers']['(%s)' % n] = ans.sub(e, end).strip()
            res['answer'] = ans
        else:
            res['answer'] = ans
    if sol is not None and (sol.key.strip() or sol.images()):
        res['solution'] = sol
    return res


def decide_sets(texts):
    """同一题里若把 N 当集合变量使用（集合N、N=、N⊆…），则不把 ∈N 转成自然数集。"""
    joined = ''.join(texts)
    sets = ['R', 'Q', 'Z', 'N']
    if re.search(r'集合\s*N|N\s*=|N\s*[⊆⊇⊂⊊∪∩]|[∪∩]\s*N|N\s*的|N\s*是|,\s*N\s*[是为]', joined):
        sets.remove('N')
    return tuple(sets)


# ---------------- 媒体导出 ----------------
DECORATIVE = set()


def image_dims(data):
    try:
        if data[:8] == b'\x89PNG\r\n\x1a\n':
            import struct
            return struct.unpack('>II', data[16:24])
        if data[:2] == b'\xff\xd8':
            i = 2
            while i < len(data) - 9:
                if data[i] != 0xFF: i += 1; continue
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2):
                    import struct
                    h, w = struct.unpack('>HH', data[i + 5:i + 9]); return w, h
                seg = int.from_bytes(data[i + 2:i + 4], 'big'); i += 2 + seg
    except Exception:
        pass
    return None


def scan_decorative(docx_paths):
    """在多个文件中重复出现且很宽（宽高比≥2.5）的图片视为栏目装饰图（如“思维探索”），不作为题图。"""
    files_by_hash, dims_by_hash = {}, {}
    for path in docx_paths:
        try:
            rd = DocxReader(path)
        except Exception:
            continue
        for rid, target in rd.rels.items():
            if 'media/' not in (target or ''):
                continue
            name, data = rd.media_bytes(rid)
            if not data:
                continue
            h = hashlib.sha1(data).hexdigest()[:10]
            files_by_hash.setdefault(h, set()).add(path)
            if h not in dims_by_hash: dims_by_hash[h] = image_dims(data)
    for h, files in files_by_hash.items():
        d = dims_by_hash.get(h)
        if len(files) >= 2 and d and d[1] and d[0] / d[1] >= 2.5:
            DECORATIVE.add(h)
    return DECORATIVE


def export_media(reader, chapter_dir, slug, pending=None):
    """导出 Word 里的图片，返回 rid → 'media/<文件名>'。给了 pending（dict）时先不写盘，只把 {文件名: 字节} 放进去，
    由 write_used_media 只写被题目引用的图片（学科网 MathType 公式的预览图也在 media 里，全量导出会带进上万个无用文件）。"""
    media_dir = os.path.join(chapter_dir, 'media')
    os.makedirs(media_dir, exist_ok=True)
    paths, seen = {}, {}
    for rid, target in reader.rels.items():
        if 'media/' not in (target or ''):
            continue
        name, data = reader.media_bytes(rid)
        if not data:
            continue
        h = hashlib.sha1(data).hexdigest()[:10]
        if h in DECORATIVE:
            paths[rid] = ''
            continue
        ext = os.path.splitext(name)[1].lower() or '.bin'
        if ext in ('.wmf', '.emf') and pending is None:
            WARN.append((slug, None, '图片为 %s 格式，XeLaTeX 无法直接引用：%s' % (ext, name)))
        fname = '%s-%s%s' % (slug, h, ext)
        if h not in seen:
            if pending is None:
                with open(os.path.join(media_dir, fname), 'wb') as f:
                    f.write(data)
            else:
                pending[fname] = data
            seen[h] = fname
        paths[rid] = 'media/' + seen[h]
    return paths


def write_used_media(chapter_dir, slug, pending, items):
    """只写被题目引用的图片，并删掉该文档以前导出、现在不再引用的图片；返回 (写入数, 删除数, 引用的 WMF/EMF 数)。"""
    media_dir = os.path.join(chapter_dir, 'media')
    used = set(re.findall(r'media/(%s-[0-9a-f]{10}\.[A-Za-z0-9]+)' % re.escape(slug), json.dumps(items, ensure_ascii=False)))
    written = 0
    for fname in sorted(used):
        if fname in pending:
            with open(os.path.join(media_dir, fname), 'wb') as f:
                f.write(pending[fname])
            written += 1
    removed = 0
    for old in glob.glob(os.path.join(media_dir, glob.escape(slug) + '-*')):
        if re.fullmatch(r'%s-[0-9a-f]{10}\.[A-Za-z0-9]+' % re.escape(slug), os.path.basename(old)) and os.path.basename(old) not in used:
            os.remove(old)
            removed += 1
    metafiles = sum(1 for f in used if f.lower().endswith(('.wmf', '.emf')))
    if metafiles:
        WARN.append((slug, None, '题目引用了 %d 张 WMF/EMF 图片，XeLaTeX 无法直接引用' % metafiles))
    return written, removed, metafiles


# ---------------- 各来源的题目切分 ----------------
def read_paras(reader):
    paras = []
    for kind, el in reader.blocks():
        if kind == 'p':
            paras.append(Para(reader.para_atoms(el)))
        else:   # 表格：逐单元格并入，前后加标记
            for tc in el.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tc'):
                for p in tc.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p'):
                    pa = Para(reader.para_atoms(p))
                    if not pa.is_blank(): paras.append(pa)
    return paras


RE_TANJIU = re.compile(r'^[◆◇●■▶►]?\s*(?:探究点|题型|考点)\s*([一二三四五六七八九十]+)\s*(.*)$')
RE_LI = re.compile(r'^例(?!如|题|子)(\d{0,2})(?=\s|$|[(（\[【])\s*')
RE_BIANSHI = re.compile(r'^变式(\d{0,2})(?=\s|$|[(（\[【])\s*')
# 题号“8.”：排除“1.3　集合的基本运算”这类章节标题（小节号后必须有空格再接中文）
RE_NUM = re.compile(r'^\s*(\d{1,2})[.．、](?!\d+(?:\.\d+)?[\u3000 ]+[\u4e00-\u9fff第【])\s*')
RE_WK_HEAD = re.compile(r'^(典型例题|拓展应用|拓展训练|巩固练习)\s*$')
RE_SECTION = re.compile(r'^[一二三四五六七八][、．.]\s*(单选题|选择题|单项选择题|多项选择题|多选题|填空题|解答题)')


def segment_daoxuean(paras):
    items, summaries = [], {}
    sec, sec_title, mode, cur, bs_count, li_count, seen = None, None, None, None, {}, {}, set()
    for para in paras:
        k = para.key.strip(' \t　\n')
        if not k and not para.images():
            continue
        m = RE_TANJIU.match(k)
        if m:
            sec = CN.get(m.group(1), 0); sec_title = m.group(2).strip(); mode = None; cur = None; continue
        m = RE_WK_HEAD.match(k)
        if m:
            sec = 1 if m.group(1) == '典型例题' else 2; sec_title = m.group(1); mode = None; cur = None
            if sec == 2:      # 拓展应用：题目无“例”标签，整块作为一题
                li_count[sec] = li_count.get(sec, 0) + 1
                cur = {'kind': '例', 'num': li_count[sec], 'sec': sec, 'sec_title': sec_title, 'paras': []}
                items.append(cur); mode = 'item'
            continue
        if re.match(r'^\[?(题目溯源|总结拓展)\]?', k):
            mode = 'skip'; cur = None; continue
        if k.startswith('【') or re.match(r'^[◆◇●■▶]\s*知识点', k):
            mode = 'skip'; cur = None; continue
        if re.match(r'^\[?\s*(素养小结|类型总述|方法总结)', k):
            mode = 'summary'; cur = None; summaries.setdefault(sec, {'title': sec_title, 'text': []}); continue
        m = RE_LI.match(k)
        if m and sec is not None:
            li_count[sec] = li_count.get(sec, 0) + 1
            num = int(m.group(1)) if m.group(1) else li_count[sec]
            while (sec, '例', num) in seen: num += 1
            seen.add((sec, '例', num)); li_count[sec] = max(li_count[sec], num)
            cur = {'kind': '例', 'num': num, 'sec': sec, 'sec_title': sec_title, 'paras': []}
            items.append(cur); mode = 'item'
            rest = para.strip().sub(len(m.group(0)))
            if rest.key.strip(' \t　') or rest.images(): cur['paras'].append(rest)
            continue
        m = RE_BIANSHI.match(k)
        if m and sec is not None:
            bs_count[sec] = bs_count.get(sec, 0) + 1
            num = int(m.group(1)) if m.group(1) else bs_count[sec]
            while (sec, '变式', num) in seen: num += 1
            seen.add((sec, '变式', num)); bs_count[sec] = max(bs_count[sec], num)
            cur = {'kind': '变式', 'num': num, 'sec': sec, 'sec_title': sec_title, 'paras': []}
            items.append(cur); mode = 'item'
            rest = para.strip().sub(len(m.group(0)))
            if rest.key.strip(' \t　') or rest.images(): cur['paras'].append(rest)
            continue
        if mode == 'item' and cur is not None:
            cur['paras'].append(para)
        elif mode == 'summary' and sec in summaries:
            summaries[sec]['text'].append(para)
    return items, summaries


def segment_numbered(paras):
    items, cur, expected, section = [], None, 1, None
    for para in paras:
        k = para.key.strip(' \t　\n')
        m = RE_SECTION.match(k)
        if m:
            score = re.search(r'每小题\s*(\d+)\s*分', k)
            section = {'type': m.group(1), 'score': int(score.group(1)) if score else None}
            cur = None; continue
        m = RE_NUM.match(k)
        if m and int(m.group(1)) == expected:
            cur = {'kind': '题', 'num': expected, 'section': section, 'paras': []}
            items.append(cur); expected += 1
            rest = para.strip().sub(len(m.group(0)))
            if rest.key.strip(' \t　') or rest.images(): cur['paras'].append(rest)
            continue
        if cur is not None and (k or para.images()):
            cur['paras'].append(para)
    return items


def take_inline_answer(para, cur):
    """教师备用习题把选择题答案直接写在括号里，如“( B )”：取出答案并还原为空括号。"""
    m = re.search(r'\(\s*[　 ]*([A-D]{1,4})[　 ]*\s*\)\s*$', para.key)
    if not m:
        return para
    cur.setdefault('inline_answer', m.group(1))
    atoms = para.atoms[:m.start()] + [Atom(kind='text', ch=c, sup=False, sub=False, bold=False) for c in '(　 )']
    return Para(atoms)


def take_filled_blanks(para):
    """教师原稿的已填下划线：两端为带下划线空白，中间可含无样式的 OMML。"""
    atoms, answers, i = [], [], 0
    while i < len(para.atoms):
        first = para.atoms[i]
        if first.get('underline') and first.get('ch', '').isspace():
            end = i
            while end < len(para.atoms) and (para.atoms[end].get('underline') or para.atoms[end]['kind'] == 'math'):
                end += 1
            last = para.atoms[end - 1]
            if last.get('underline') and last.get('ch', '').isspace():
                content = para.sub(i, end)
                value = Para(a for a in content.atoms if not (a['kind'] == 'text' and a['ch'].isspace()))
                if value.key.strip('_＿'):
                    answers.append(content)
                    atoms.extend(Atom(kind='text', ch='_') for _ in range(3))
                    i = end
                    continue
        atoms.append(first)
        i += 1
    return Para(atoms), answers


def segment_jiaoshi(paras):
    items, cur = [], None
    for para in paras:
        k = para.key.strip(' \t　\n')
        m = RE_LI.match(k)
        if m:
            cur = {'kind': '例', 'num': int(m.group(1)) if m.group(1) else len(items) + 1, 'paras': [], 'sol': []}
            items.append(cur)
            rest = take_inline_answer(para.strip().sub(len(m.group(0))), cur)
            if rest.key.strip(' \t　') or rest.images(): cur['paras'].append(rest)
            continue
        if cur is None:
            continue
        if re.match(r'^\d+\.\s*[\u4e00-\u9fff]', k) or re.match(r'^[一二三四五六七八九十]、', k) or k.startswith('【'):
            cur = None; continue          # 回到知识点笔记，本题结束
        if re.match(r'^(\(\d\)\s*)?(\[解析\]|(解析|解|证明|证)\s*[:：])', k) or cur['sol']:
            cur['sol'].append(para)
        elif k or para.images():
            cur['paras'].append(take_inline_answer(para, cur))
    return items


def answers_daoxuean(paras):
    out, sec, cur, bs, li = {}, None, None, {}, {}
    for para in paras:
        k = para.key.strip(' \t　\n')
        if not k and not para.images():
            continue
        m = re.match(r'^[◆◇●■]?\s*(?:探究点|题型|考点)\s*([一二三四五六七八九十]+)', k)
        if m:
            sec = CN.get(m.group(1), 0); cur = None; continue
        m = RE_WK_HEAD.match(k)
        if m:
            sec = 1 if m.group(1) == '典型例题' else 2; cur = None
            if sec == 2:
                cur = (2, '例', 1); out[cur] = []
            continue
        if re.match(r'^\[?(题目溯源|总结拓展)\]?', k):
            cur = None; continue
        if k.startswith('【') or re.match(r'^(诊断分析|知识点|课堂探究|课前预习)', k):
            if '课堂探究' not in k: cur = None
            continue
        m = RE_LI.match(k)
        if m and sec is not None:
            li[sec] = li.get(sec, 0) + 1
            num = int(m.group(1)) if m.group(1) else li[sec]
            while (sec, '例', num) in out: num += 1
            li[sec] = max(li[sec], num)
            cur = (sec, '例', num); out[cur] = [para.strip().sub(len(m.group(0)))]; continue
        m = RE_BIANSHI.match(k)
        if m and sec is not None:
            bs[sec] = bs.get(sec, 0) + 1
            num = int(m.group(1)) if m.group(1) else bs[sec]
            while (sec, '变式', num) in out: num += 1
            bs[sec] = max(bs[sec], num)
            cur = (sec, '变式', num); out[cur] = [para.strip().sub(len(m.group(0)))]; continue
        if cur is not None:
            out[cur].append(para)
    return out


def answers_numbered(paras):
    out, cur, expected = {}, None, 1
    queue = list(paras)
    while queue:
        para = queue.pop(0)
        if cur is not None:
            # 下一题答案接在上一题最后一段的换行后（“…12分\n16、【详解】…”）：从换行处切开
            nxt = next((m.start() + 1 for m in re.finditer(r'\n', para.key)
                        if (lambda r: r and int(r.group(1)) == expected)(RE_NUM.match(para.key[m.start() + 1:]))), None)
            if nxt is not None:
                queue.insert(0, para.sub(nxt)); para = para.sub(0, nxt)
        k = para.key.strip(' \t　\n')
        m = RE_NUM.match(k)
        if m and int(m.group(1)) == expected:
            cur = expected; expected += 1
            out[cur] = [para.strip().sub(len(m.group(0)))]; continue
        if cur is not None and (k or para.images()):
            out[cur].append(para)
    return out


# ---------------- 题型 / 难度 ----------------
def infer_type(stem_plain, options, subparts, section):
    if section and section.get('type'):
        t = section['type']
        return {'选择题': '单选题', '单选题': '单选题', '单项选择题': '单选题', '多项选择题': '多选题', '多选题': '多选题', '填空题': '填空题', '解答题': '解答题'}.get(t, t)
    has_opts = bool(options) or any(sp['options'] for sp in subparts)
    text = stem_plain + ''.join(sp.get('plain', '') for sp in subparts)
    if has_opts:
        return '多选题' if '多选' in text else '单选题'
    if re.search(r'　{2,}|_{3,}', text) or text.rstrip().endswith('　'):
        return '填空题'
    return '解答题'


def assign_difficulty(items, prefix):
    if prefix == 'dx':
        for it in items: it['tags']['difficulty'] = '中档'
        return
    if prefix == 'js':
        for it in items: it['tags']['difficulty'] = '中档'
        return
    groups = {}
    for it in items:
        groups.setdefault(it['type'], []).append(it)
    for t, lst in groups.items():
        n = len(lst)
        for i, it in enumerate(lst):
            if t in ('单选题', '填空题'):
                d = '基础' if i < (n + 1) // 2 else '中档'
                if prefix in ('cp', 'cb') and i >= n - 1: d = '较难'
            elif t == '多选题':
                d = '中档'
            else:
                d = '中档'
                if prefix in ('cp', 'cb') and i == n - 1: d = '较难'
            it['tags']['difficulty'] = d


# ---------------- 主流程 ----------------
def process_file(path, prefix, part, chapters, only=None, do_print=False):
    info = parse_name(path, prefix)
    if chapters and info['chapter'] not in chapters:
        return None
    if only and only not in os.path.basename(path):
        return None
    slug = '%s-%s' % (prefix, info['code'])
    chapter_dir = os.path.join(OUT, CH_NAME.get(info['chapter'], '第%s章' % info['chapter']))
    os.makedirs(chapter_dir, exist_ok=True)
    reader = DocxReader(path)
    img_paths = export_media(reader, chapter_dir, slug)
    paras = read_paras(reader)
    rel = originals_rel(path)
    answer_path = None
    if prefix != 'js':
        cand = path.replace('【正文】', '【答案】')
        answer_path = cand if os.path.exists(cand) else None
        if not answer_path:
            WARN.append((slug, None, '找不到答案文件'))
    ans_reader = DocxReader(answer_path) if answer_path else None
    ans_img = export_media(ans_reader, chapter_dir, slug + '-ans') if ans_reader else {}
    ans_paras = read_paras(ans_reader) if ans_reader else []

    items_out, summaries_out = [], {}
    knowledge = [info['title']]
    if prefix == 'dx':
        raw, summaries = segment_daoxuean(paras)
        answers = answers_daoxuean(ans_paras) if ans_paras else {}
        for sec, s in summaries.items():
            r = render_paras(s['text'], img_paths)
            summaries_out['探究点%d' % sec] = {'title': s['title'], 'summary': r['plain'] if r else ''}
        for it in raw:
            code = 't%d-%s%d' % (it['sec'], 'e' if it['kind'] == '例' else 'v', it['num'])
            key = (it['sec'], it['kind'], it['num'])
            a = parse_answer(answers[key]) if key in answers else None
            items_out.append(finish_item(slug, code, it, a, 'same-section-example' if a else ('unmatched' if answers else 'source-absent'),
                                         info, prefix, part, img_paths, knowledge, topic=it['sec_title'], ans_img=ans_img))
    elif prefix == 'js':
        raw = segment_jiaoshi(paras)
        for it in raw:
            body = build_item(it['paras'])
            a = parse_answer(it['sol']) if it['sol'] else None
            if a and a['answer'] is not None and a['solution'] is None:
                a['solution'], a['answer'] = a['answer'], None
            items_out.append(finish_item(slug, 'e%02d' % it['num'], it, a, 'inline' if a else 'source-absent', info, prefix, part, img_paths, knowledge, body=body, ans_img={}))
    else:
        raw = segment_numbered(paras)
        answers = answers_numbered(ans_paras) if ans_paras else {}
        for it in raw:
            a = parse_answer(answers[it['num']]) if it['num'] in answers else None
            items_out.append(finish_item(slug, 'q%02d' % it['num'], it, a, 'same-file-number' if a else ('unmatched' if answers else 'source-absent'),
                                         info, prefix, part, img_paths, knowledge, ans_img=ans_img))
    assign_difficulty(items_out, prefix)
    data = {
        'schema': 'qbank/v0.1', 'id': slug, 'prefix': prefix, 'part': part,
        'source': {'book': '全品学练考 高中数学 必修第一册 RJA', 'file': rel, 'answer_file': originals_rel(answer_path) if answer_path else None},
        'chapter': info['chapter'], 'section': info['section'], 'lesson': info['lesson'], 'title': info['title'], 'kind': info['kind'], 'scope': info['scope'],
        'summaries': summaries_out, 'items': items_out,
    }
    file_warnings = [w for s, i, w in WARN if i is None and s in (slug, slug + '-ans')]
    if file_warnings:
        data['file_warnings'] = file_warnings       # 文件级提示随文件保存，待修清单汇总全题库而不只是本次运行
    out_path = os.path.join(chapter_dir, slug + '.json')
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    if do_print:
        for it in items_out[:6]:
            print(json.dumps({k: it[k] for k in ('id', 'type', 'stem', 'options', 'subparts', 'answer', 'solution', 'pairing', 'figures')}, ensure_ascii=False, indent=1)[:1800])
            print('-----')
    return out_path, data


def finish_item(slug, code, raw, ans, pairing, info, prefix, part, img_paths, knowledge, topic=None, body=None, ans_img=None):
    body = body or build_item(raw['paras'])
    iid = '%s-%s' % (slug, code)
    ans = ans or {'answer': None, 'sub_answers': {}, 'solution': None}
    if prefix == 'js':
        for target in [body] + body['subparts']:
            blanks = []
            for n, para in enumerate(target['text']):
                target['text'][n], values = take_filled_blanks(para)
                blanks.extend(values)
            if blanks:
                captured = join_paras(blanks)
                if target is body:
                    ans['answer'] = captured
                else:
                    ans['sub_answers'][target['label']] = captured
    texts = [p.plain() for p in body['text']] + [p.plain() for _, p in body['options']]
    for sp in body['subparts']:
        texts += [p.plain() for p in sp['text']] + [p.plain() for _, p in sp['options']]
    for para in [ans['answer'], ans['solution']] + list(ans['sub_answers'].values()):
        if para is not None: texts.append(para.plain())
    sets = decide_sets(texts)
    ans_img_paths = dict(img_paths); ans_img_paths.update(ans_img or {})
    stem = render_paras(body['text'], img_paths, sets) or {'plain': '', 'latex': ''}
    options = [{'label': l, **p.render(img_paths, sets)} for l, p in body['options']]
    subparts = []
    for sp in body['subparts']:
        r = render_paras(sp['text'], img_paths, sets) or {'plain': '', 'latex': ''}
        sa = ans['sub_answers'].get(sp['label'])
        subparts.append({'label': sp['label'], 'plain': r['plain'], 'latex': r['latex'],
                         'options': [{'label': l, **p.render(img_paths, sets)} for l, p in sp['options']],
                         'figures': [img_paths.get(a.get('rid')) for a in sp['figures'] if img_paths.get(a.get('rid'))],
                         'answer': sa.render(ans_img_paths, sets) if sa is not None else None})
    answer = ans['answer'].render(ans_img_paths, sets) if ans['answer'] is not None else None
    if answer is None and raw.get('inline_answer'):
        answer = {'plain': raw['inline_answer'], 'latex': '$%s$' % raw['inline_answer']}
    if ans['sub_answers'] and (answer or prefix == 'js'):
        answer = answer or {'plain': '；'.join('%s %s' % (sp['label'], sp['answer']['plain']) for sp in subparts if sp.get('answer'))}
        answer['latex'] = '；'.join('%s %s' % (lab, sub['answer']['latex']) for lab, sub in ((sp['label'], sp) for sp in subparts) if sub.get('answer'))
    solution = ans['solution'].render(ans_img_paths, sets) if ans['solution'] is not None else None
    figures = [img_paths.get(a.get('rid')) for a in body['figures'] if img_paths.get(a.get('rid'))]
    section = raw.get('section')
    for sp in subparts:
        sp['type'] = infer_type(sp['plain'], sp['options'], [], None)
    itype = infer_type(stem['plain'], options, subparts, section)
    if subparts and not options and not (section and section.get('type')):
        typed = [sp['type'] for sp in subparts if sp['plain'] or sp['options']]
        if typed:
            itype = typed[0] if len(set(typed)) == 1 else '综合题(%s)' % '/'.join(dict.fromkeys(typed))
    origin = None
    m_origin = re.match(r'^\[(\d{4})·([^\]]+)\]', stem['plain'] or (subparts[0]['plain'] if subparts else ''))
    if m_origin:
        origin = m_origin.group(0)[1:-1]
    warnings = []
    all_paras = list(body['text']) + [p for _, p in body['options']] + [p for sp in body['subparts'] for p in sp['text']] + [p for sp in body['subparts'] for _, p in sp['options']]
    all_paras += [x for x in (ans['answer'], ans['solution']) if x is not None] + list(ans['sub_answers'].values())
    oles = [a for p in all_paras for a in p.atoms if a['kind'] == 'ole']
    if any(not a.get('field') for a in oles):
        warnings.append('含 MathType 公式对象（OLE），未转换')
    if any(a.get('field') for a in oles):
        warnings.append('含 Word 域公式（EQ 域），未转换')
    if itype in ('单选题', '多选题'):
        n_opts = max([len(options)] + [len(sp['options']) for sp in subparts])
        if n_opts != 4:
            warnings.append('选择题选项数为 %d' % n_opts)
    if not stem['plain'] and not subparts:
        warnings.append('题干为空')
    if pairing == 'unmatched':
        warnings.append('答案文件中找不到对应条目')
    for w in warnings:
        WARN.append((slug, iid, w))
    return {
        'id': iid, 'kind': raw['kind'], 'number': raw['num'], 'type': itype, 'score': (section or {}).get('score'),
        'stem': stem, 'options': options, 'subparts': subparts, 'figures': figures,
        'answer': answer, 'solution': solution, 'pairing': pairing,
        'tags': {'knowledge': knowledge, 'topic': topic, 'origin': origin, 'method': [], 'pitfalls': [], 'difficulty': None, 'difficulty_by': 'rule'},
        'checks': {'latex_compiles': None, 'warnings': warnings},
    }


# ---------------- 编译检查 ----------------
COMPILE_CACHE_VERSION = 1      # 改了编译文档头或判定规则时加一，旧缓存全部作废


def _item_lines(it):
    lines = [it['stem']['latex'] + r'\par']
    for sp in it['subparts']:
        lines.append(r'\noindent %s %s\par' % (sp['label'], sp['latex']))
        for o in sp['options']:
            lines.append(r'\noindent %s. %s\par' % (o['label'], o['latex']))
        lines.append(Q._figs_tex(sp['figures']))
        if sp.get('answer'):
            lines.append(r'\noindent 【答】%s\par' % sp['answer']['latex'])
        if sp.get('solution'):
            lines.append(r'\noindent 【解析】%s\par' % sp['solution']['latex'])
    for o in it['options']:
        lines.append(r'\noindent %s. %s\par' % (o['label'], o['latex']))
    lines.append(Q._figs_tex(it['figures']))
    if it['answer']:
        lines.append(r'\noindent 【答案】%s\par' % it['answer']['latex'])
    if it['solution']:
        lines.append(r'\noindent 【解析】%s\par' % it['solution']['latex'])
    return lines


def _cache_key(it):
    """题目 LaTeX 的哈希；题图文件名里带内容哈希，所以不必把题图目录算进去（写入时在临时目录编译，目录每次不同）。"""
    return hashlib.sha256(('%d\n' % COMPILE_CACHE_VERSION + '\n'.join(_item_lines(it))).encode('utf-8')).hexdigest()


def compile_check(json_paths, workers=None):
    """先批量编译，失败时对半拆分隔离；只认可无错误生成的 PDF。编译通过的题按 LaTeX 哈希记入 scratch/compile/编译缓存.json，
    重抽时 LaTeX 没变的题不再重编（失败的每次都重编）；多份文档并行编译（配置 ingest.compile_workers，默认 4）。"""
    import concurrent.futures, tempfile, threading

    os.makedirs(SCRATCH, exist_ok=True)
    engine = Q.xelatex()
    cache_path = os.path.join(SCRATCH, '编译缓存.json')
    try:
        with open(cache_path, encoding='utf-8') as f:
            cache = set(json.load(f).get('ok', []))
    except (OSError, ValueError):
        cache = set()
    lock = threading.Lock()
    workers = workers or int(Q.config().get('ingest', {}).get('compile_workers', 4))
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for failed in pool.map(lambda jp: _compile_doc(jp, engine, cache, lock), json_paths):
            results.append(failed)
    try:
        from qbank.source import atomic_json
        atomic_json(cache_path, {'version': COMPILE_CACHE_VERSION, 'ok': sorted(cache)})
    except OSError:
        pass
    return sum(results)


def _compile_doc(jp, engine, cache, lock):
    """编译一份题库文件：缓存里有的题直接记为通过，其余批量编译、失败时对半拆分找出出错的题。"""
    import tempfile
    from qbank.source import atomic_json
    with open(jp, encoding='utf-8') as f:
        data = json.load(f)
    chapter_dir = os.path.dirname(os.path.abspath(jp)).replace('\\', '/')
    header = [r'\documentclass[UTF8]{ctexart}', r'\xeCJKsetup{CJKmath=true}', r'\usepackage{amsmath,amssymb,graphicx}',
              r'\graphicspath{{%s/}}' % chapter_dir, r'\setlength{\parindent}{0pt}', r'\begin{document}']

    def compile_items(items, work, name):
        lines = list(header)
        for it in items:
            lines += _item_lines(it)
        lines.append(r'\end{document}')
        tex = os.path.join(work, name + '.tex')
        with open(tex, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
        try:
            result = subprocess.run([engine, '-no-shell-escape', '-interaction=nonstopmode',
                                     '-halt-on-error', name + '.tex'], cwd=work,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, errors='replace', timeout=180,
                                    env=dict(os.environ, max_print_line='10000'))   # 日志不按 79 列折行，报错里的文件名完整
        except (subprocess.TimeoutExpired, OSError) as e:
            error = 'XeLaTeX 编译超时（180 秒）' if isinstance(e, subprocess.TimeoutExpired) else 'XeLaTeX 启动失败：%s' % e
            return False, [error], [error]
        log_path = os.path.join(work, name + '.log')
        log = result.stdout or ''
        if os.path.exists(log_path):
            with open(log_path, encoding='utf-8', errors='replace') as f:
                log = f.read()
        log_lines = [_relative(line, (work, chapter_dir)) for line in log.splitlines()]
        errors, file_level = [], []
        for i, line in enumerate(log_lines):
            if line.startswith('Missing character:'):
                errors.append(line.strip())
                continue
            if not line.startswith('!'):
                continue
            errors.append(line.strip())
            location = re.search(r'(?m)^l\.(\d+)', '\n'.join(log_lines[i + 1:i + 8]))
            if location is None or int(location.group(1)) <= len(header):
                file_level.append(line.strip())
        pdf = os.path.join(work, name + '.pdf')
        if result.returncode and not errors:
            errors.append('XeLaTeX 返回码 %d' % result.returncode)
        if not os.path.isfile(pdf) or not os.path.getsize(pdf):
            errors.append('XeLaTeX 未生成新的非空 PDF')
        return not errors and result.returncode == 0, errors[:3], file_level[:3]

    def check_items(items, work, name):
        passed, errors, file_level = compile_items(items, work, name)
        if not passed and len(items) > 1:
            middle = len(items) // 2
            check_items(items[:middle], work, name + '-0')
            check_items(items[middle:], work, name + '-1')
            return passed, file_level
        for it in items:
            checks = it.setdefault('checks', {})
            checks['latex_compiles'] = passed
            checks.pop('latex_errors', None)
            if not passed:
                checks['latex_errors'] = errors
        return passed, file_level

    keys = {id(it): _cache_key(it) for it in data['items']}
    with lock:
        cached = {id(it) for it in data['items'] if keys[id(it)] in cache}
    todo = [it for it in data['items'] if id(it) not in cached]
    for it in data['items']:
        if id(it) in cached:
            checks = it.setdefault('checks', {})
            checks['latex_compiles'] = True
            checks.pop('latex_errors', None)
    pdf_ok, file_level = True, []
    if todo:
        # 每次独立目录，拆分批次各用唯一名字，不会复用旧 PDF、log 或 aux。
        with tempfile.TemporaryDirectory(prefix='qb-compile-', dir=SCRATCH) as work:
            pdf_ok, file_level = check_items(todo, work, 'batch')
        with lock:
            cache.update(keys[id(it)] for it in todo if it['checks']['latex_compiles'])
    failed = sum(not it['checks']['latex_compiles'] for it in data['items'])
    data['compile'] = {'pdf': pdf_ok, 'file_level_errors': file_level, 'items_failed': failed}
    atomic_json(jp, data)
    print('  编译 %-14s pdf=%s 题目失败=%d 重编 %d/%d %s' % (data['id'], pdf_ok, failed, len(todo), len(data['items']),
          ('文件级错误: ' + file_level[0]) if file_level else ''), file=sys.stderr)
    return failed


def write_index(json_paths):
    from qbank.source import atomic_text
    index = []
    seen = set()
    FILE_WARN.clear()
    for jp in sorted(json_paths):
        with open(jp, encoding='utf-8') as f:
            data = json.load(f)
        if data.get('file_warnings'):
            FILE_WARN[data['id']] = list(data['file_warnings'])
        for it in data['items']:
            if it['id'] in seen:
                raise CliError(2, '重复题目 ID，索引未改写：%s' % it['id'])
            seen.add(it['id'])
            index.append({'id': it['id'], 'file': os.path.relpath(jp, SYS_ROOT), 'prefix': data['prefix'], 'part': data['part'], 'chapter': it.get('chapter', data['chapter']),
                          'section': it.get('section', data['section']), 'lesson': it.get('lesson', data['lesson']), 'lesson_title': data['title'], 'type': it['type'], 'kind': it['kind'],
                          'topic': it['tags']['topic'], 'difficulty': it['tags']['difficulty'], 'has_answer': bool(it['answer'] or any(sp.get('answer') for sp in it['subparts'])),
                          'has_solution': bool(it['solution']), 'pairing': it['pairing'], 'figures': len(it['figures']) + sum(len(sp['figures']) for sp in it['subparts']),
                          'latex_compiles': it['checks']['latex_compiles'], 'warnings': it['checks']['warnings'],
                          **{k: v for k, v in {'duplicate_of': it.get('duplicate_of'), 'latex_errors': it['checks'].get('latex_errors') or None,
                             'source_level': (it.get('source') or {}).get('level')}.items() if v is not None}})
    atomic_text(os.path.join(OUT, 'index.json'), json.dumps({'schema': 'qbank-index/v0.1', 'count': len(index), 'items': index}, ensure_ascii=False, indent=0) + '\n')
    return index


def _relative(line, dirs):
    """编译日志里的绝对路径去掉编译目录与题库文件所在目录（题图只剩 media/…），题库文件里不留本机路径或临时目录名。"""
    for d in dirs:
        for root in sorted({os.path.realpath(d), os.path.abspath(d)}, key=len, reverse=True):
            line = line.replace(root + '/', '')
    return line


def compile_failure_kind(row):
    """编译失败归类：缺字 / 插图格式 / 编译错误（原因来自题目 checks.latex_errors）。"""
    errors = ' '.join(row.get('latex_errors') or [])
    if 'Missing character' in errors:
        return '缺字（字体里没有的字符）'
    if re.search(r'\.(wmf|emf)\b|Unknown graphics extension|Cannot determine size of graphic', errors, re.I):   # 日志按 79 列折行，文件名常被截断
        return '插图格式（WMF/EMF）'
    return '编译错误'


def write_todo(index):
    from qbank.source import atomic_text
    lines = ['# 题库待修清单', '', '由 qb ingest 自动生成；修正应改抽取规则后重跑，而不是手改 JSON。', '']
    bad = [i for i in index if i['latex_compiles'] is False]
    lines.append('## 一、LaTeX 编译失败（%d 题）' % len(bad))
    groups = {}
    for i in bad:
        groups.setdefault(compile_failure_kind(i), []).append(i)
    for kind in sorted(groups, key=lambda k: -len(groups[k])):
        lines.append('\n### %s（%d 题）' % (kind, len(groups[kind])))
        for i in groups[kind]:
            detail = '；'.join((i.get('latex_errors') or [])[:1])
            lines.append('- `%s`（%s）%s' % (i['id'], i['file'], ('：' + detail[:120]) if detail else ''))
    um = [i for i in index if i['pairing'] == 'unmatched']
    lines.append('\n## 二、答案未配对（%d 题）' % len(um))
    for i in um: lines.append('- `%s`' % i['id'])
    ww = [(i['id'], w) for i in index for w in i['warnings'] if '答案' not in w]
    lines.append('\n## 三、结构警告（%d 条）' % len(ww))
    for iid, w in ww: lines.append('- `%s`：%s' % (iid, w))
    fw, seen = {}, set()
    runtime = [(s, w) for s, iid, w in WARN if iid is None]
    for s, w in [(s, w) for s, ws in FILE_WARN.items() for w in ws] + runtime:   # 各文件记下的 + 本次运行的（抽取异常等），去重
        s = s[:-4] if s.endswith('-ans') else s                                   # 答案文件的提示记在所属文件下
        if (s, w) in seen:
            continue
        seen.add((s, w))
        fw.setdefault((s, re.sub(r'：.*$', '', w)), []).append(w)
    lines.append('\n## 四、文件级提示（%d 条）' % sum(len(v) for v in fw.values()))
    for (s, head), ws in fw.items():
        lines.append('- `%s`：%s' % (s, ws[0] if len(ws) == 1 else '%s（%d 条，如 %s）' % (head, len(ws), ws[0])))
    empties = sorted({(i['file']) for i in index} ^ {os.path.relpath(p, SYS_ROOT) for p in glob.glob(os.path.join(OUT, '*', '*.json'))})
    lines.append('\n## 五、未抽出任何题目的文件（%d 个，需单独处理的版式）' % len(empties))
    for e in empties: lines.append('- `%s`' % e)
    lines.append('\n## 六、未识别的 Word 公式结构')
    lines.append('- ' + (', '.join(sorted(UNKNOWN_OMML)) if UNKNOWN_OMML else '无'))
    atomic_text(os.path.join(OUT, '待修清单.md'), '\n'.join(lines) + '\n')


def add_args(ap):
    ap.add_argument('--chapters', nargs='*', type=int, default=[])
    ap.add_argument('--sources', nargs='*', default=[s[0] for s in SOURCES], help='来源前缀：dx lx by cp cb js')
    ap.add_argument('--only', default=None, help='只处理文件名含此字符串的文件（调试；不重建索引）')
    ap.add_argument('--compile', action='store_true', help='抽取后逐文件 XeLaTeX 编译检查')
    ap.add_argument('--print', action='store_true', help='打印前几题（调试）')


def run(args):
    book = book_dir()
    if not os.path.isdir(book):
        raise CliError(3, '找不到全品原件目录：%s' % book)
    os.makedirs(OUT, exist_ok=True)
    scan_list = []
    for prefix, part, pattern in SOURCES:
        if prefix in args.sources:
            for path in glob.glob(os.path.join(book, pattern)):
                if args.chapters and parse_name(path, prefix)['chapter'] not in set(args.chapters): continue
                scan_list.append(path)
                if os.path.exists(path.replace('【正文】', '【答案】')): scan_list.append(path.replace('【正文】', '【答案】'))
    scan_decorative(scan_list)
    print('装饰图 %d 张（重复且宽高比≥2.5，不作题图）' % len(DECORATIVE), file=sys.stderr)
    json_paths, n_items, files = [], 0, []
    for prefix, part, pattern in SOURCES:
        if prefix not in args.sources:
            continue
        for path in sorted(glob.glob(os.path.join(book, pattern))):
            if os.path.basename(path).startswith('~$'):
                continue
            try:
                res = process_file(path, prefix, part, set(args.chapters), args.only, args.print)
            except Exception as e:
                WARN.append((os.path.basename(path), None, '抽取异常：%r' % e)); print('  异常', path, repr(e), file=sys.stderr); continue
            if res:
                json_paths.append(res[0]); n_items += len(res[1]['items'])
                files.append({'id': res[1]['id'], 'items': len(res[1]['items']), 'file': os.path.relpath(res[0], SYS_ROOT)})
                print('  %-46s %3d 题' % (res[1]['id'], len(res[1]['items'])), file=sys.stderr)
    print('抽取文件 %d 个，题目 %d 道' % (len(json_paths), n_items), file=sys.stderr)
    fails = None
    if args.compile:
        fails = compile_check(json_paths)
        print('编译失败题目 %d 道' % fails, file=sys.stderr)
    index_count = None
    if not args.only:
        # 索引与待修清单覆盖题库目录下全部 JSON（含以前抽取的章节）
        all_json = [p for p in glob.glob(os.path.join(OUT, '*', '*.json'))]
        index = write_index(all_json)
        write_todo(index)
        index_count = len(index)
        print('索引 %d 题 → %s' % (len(index), os.path.join(OUT, 'index.json')), file=sys.stderr)
    if UNKNOWN_OMML:
        print('未识别 OMML:', UNKNOWN_OMML, file=sys.stderr)
    return {'files': files, 'items': n_items, 'compile_failed': fails, 'index_count': index_count, 'unknown_omml': sorted(UNKNOWN_OMML),
            'file_warnings': [dict(file=s, message=w) for s, i, w in WARN if i is None]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_args(ap)
    run(ap.parse_args(argv))


if __name__ == '__main__':
    main()
