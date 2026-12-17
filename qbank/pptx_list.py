"""pptx_list.py — 列出 PPT 课件里带题的页，供教师勾选后再走 LaTeX 入库（改进计划决定 D5：课件不整体入库）。

    python3 qb ingest pptx --list <课件.pptx 或目录>        只读：逐页读文字（文本框、表格）、数公式与图片，按题目标记判断是否带题

判断带题：有“例 N / 练习 / 变式 / 训练 / 习题 / 课堂检测”等标记，或同时有“已知/设”和“求/则/判断/证明”，或有答题括号“（　）”
与选项 A–D。带答案：有“答案 / 解析 / 解：/ 证明：”。输出每页的页码、第一行、文字摘录（前 120 字）、公式数、图片数；
Markdown 清单写进 scratch/课件题页/<课件名>.md。不改原件、不写题库。
"""
import os, re, zipfile

from qbank import bank as Q
from qbank.envelope import CliError, OUT

A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
RE_MARK = re.compile(r'例\s*\d|【例|练习|变式|训练|习题|课堂检测|当堂检测|巩固|跟踪')
RE_GIVEN, RE_ASK = re.compile(r'已知|设|若'), re.compile(r'求|则|判断|证明|比较|是否')
RE_BRACKET = re.compile(r'[(（]\s*[)）]')
RE_OPTIONS = re.compile(r'(?:^|\s)A[.．、]\s*\S.*(?:^|\s)B[.．、]', re.S)
RE_ANSWER = re.compile(r'答案|解析|解[:：]|证明[:：]')


def _slides(z):
    names = [n for n in z.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml', n)]
    return sorted(names, key=lambda n: int(re.search(r'(\d+)\.xml$', n).group(1)))


def slide_info(xml):
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml)
    paras = []
    for p in root.iter(A + 'p'):
        text = ''.join(t.text or '' for t in p.iter(A + 't')).strip()
        if text:
            paras.append(text)
    text = '\n'.join(paras)
    formulas = len(re.findall(rb'<m:oMath[ >]', xml)) + len(re.findall(rb'ProgID="Equation', xml))
    images = len(re.findall(rb'<a:blip ', xml))
    question = bool(RE_MARK.search(text) or (RE_GIVEN.search(text) and RE_ASK.search(text))
                    or (RE_BRACKET.search(text) and RE_OPTIONS.search(text)))
    return {'first_line': paras[0][:40] if paras else '', 'text': re.sub(r'\s+', ' ', text)[:120], 'chars': len(text),
            'formulas': formulas, 'images': images, 'question': question, 'answer': bool(RE_ANSWER.search(text))}


def list_pptx(path):
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise CliError(2, '不是有效的 pptx：%s' % path)
    rows = []
    for n, name in enumerate(_slides(z), 1):
        info = slide_info(z.read(name))
        info['slide'] = n
        rows.append(info)
    return rows


def _targets(src):
    if os.path.isdir(src):
        return sorted(os.path.join(b, f) for b, _, fs in os.walk(src) for f in fs if f.lower().endswith('.pptx') and not f.startswith(('~$', '.')))
    if not src.lower().endswith('.pptx'):
        raise CliError(2, '只收 .pptx 文件或目录：%s' % src)
    return [src]


def cmd_list(args):
    if not args.list:
        raise CliError(2, '目前只支持 --list：列出带题的页，勾选后再走 LaTeX 入库')
    src = os.path.abspath(os.path.expanduser(args.source))
    if not os.path.exists(src):
        raise CliError(2, '找不到：%s' % src)
    out_dir = os.path.join(Q.ROOT, 'scratch', '课件题页')
    os.makedirs(out_dir, exist_ok=True)
    results = []
    for path in _targets(src):
        rows = list_pptx(path)
        picked = [r for r in rows if r['question']]
        stem = os.path.splitext(os.path.basename(path))[0]
        md = ['# %s：带题的页（%d / %d 页）' % (stem, len(picked), len(rows)), '',
              '勾选要入库的页，再按页改写成 qitem LaTeX（`qb ingest tex`）；没有答案的页要补答案或另找来源。', '',
              '| 勾选 | 页 | 第一行 | 摘录 | 公式 | 图片 | 有答案 |', '|---|---|---|---|---|---|---|']
        for r in picked:
            md.append('| ☐ | %d | %s | %s | %d | %d | %s |' % (r['slide'], r['first_line'].replace('|', '／'), r['text'].replace('|', '／'),
                                                         r['formulas'], r['images'], '是' if r['answer'] else '否'))
        report = os.path.join(out_dir, stem + '.md')
        with open(report, 'w', encoding='utf-8') as f:
            f.write('\n'.join(md) + '\n')
        results.append({'file': os.path.basename(path), 'slides': len(rows), 'question_slides': [r['slide'] for r in picked],
                        'with_answer': [r['slide'] for r in picked if r['answer']], 'report': os.path.relpath(report, Q.ROOT), 'pages': picked})
    OUT.out('课件 %d 个，带题的页共 %d 页' % (len(results), sum(len(r['question_slides']) for r in results)))
    return {'files': results}


def add_args(ap):
    ap.add_argument('source', help='课件 .pptx 或包含课件的目录')
    ap.add_argument('--list', action='store_true', help='列出带题的页（只读）')
