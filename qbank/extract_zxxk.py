#!/usr/bin/env python3
"""extract_zxxk.py — 把学科网等外部 Word 资料（解析版）抽成题库 JSON，ID 前缀 zx（原 iCloud 工具/zxxk_extract.py）。

    python3 qb ingest zxxk                    按学科网清单处理所有 skip=false 的文档
    python3 qb ingest zxxk --codes a01 a02    只处理指定文档
    python3 qb ingest zxxk --codes a47 --dry-run [--out 目录]   在临时目录（或指定目录）抽取、编译，报告与正式题库的差异，不写题库
    python3 qb ingest remove --code a47       退回一份：删题库文件与题图、清单标记跳过、重建索引（题目被引用时拒绝）

支持的版式（学科网常见）：
  ▸ 【题型N】/题型N/题型一：/考点N/知识点一、/一、二、… 作为栏目标题（写入 topic_hint）；
  ▸ 题目起始：编号“1．”“（多选）7.”、“【例1】【典例1】【例题1】/例1”、“【训练1】”、“变式1”“【变式1-1】”、“易错1”、“【巩固练习1】”、
    “举一反三1-1”、栏目行“例题1/单选题/多选题…”后的无标号题；
  ▸ 答案/解析：【答案】、答案：、【分析】、【详解】、【解答】、【解析】、解析：、【规范解答】、证明：、【讲评要点】、【点睛】、【方法小结】；
  ▸ 答案区：“参考答案”“答案以及解析”“四、参考答案与解析”或单独一行“答案”之后，按（栏目标题, 题号）配对，题号全文唯一时只按题号配对；
  ▸ 同号答案行/分值重开行挂回当前题，不另开题（item_markers 的 attach，试卷全解全析版式）；
  ▸ 【讲解·如何讲清】【设计意图】【师生活动】等教法栏目结束当前题，不写进题干。
MathType 公式（OLE）按 MTEF 转成 LaTeX（qbank/mtef.py），转不了的保留警告、不进选题池。只导出被题目引用的图片。
清单没写 layout 时按版式 detect（文件名/正文正则）自动选（detect_layout）。
重抽已入库文档时按内容保持旧 ID（qbank/idguard.py）；旧 ID 被引用却对不上时拒绝写入。写入后自动标记精确重复题。
清单里 numbering: true 的文档才读 Word 自动编号。输出：题库/必修1/外部/zx-<code>.json，并重建 index.json、待修清单.md。
"""
import argparse, collections, datetime, glob, hashlib, json, os, re, shutil, sys, tempfile, zipfile

from qbank import bank as Q
from qbank import extract_quanpin as X
from qbank import idguard
from qbank.extract_quanpin import read_paras, export_media, write_used_media, finish_item, compile_check, write_index, write_todo, WARN, OUT, KEY_IMG
from qbank.docx_math import DocxReader
from qbank.envelope import CliError

INLINE_SOLUTION = re.compile(r'(?:解析|详解)[:：]')            # 行内的“解析：/详解：”（如“答案：AD解析：根据……”）

EXT_DIR = os.path.join(OUT, '外部')


def manifest_path():
    """学科网清单：配置 paths.zxxk_manifest（仓库内、进 Git）优先，否则原件根下 originals.zxxk_manifest。"""
    rel = Q.config()['paths'].get('zxxk_manifest')
    if rel:
        return os.path.normpath(os.path.join(Q.ROOT, rel))
    return Q.originals_path('zxxk_manifest')


def doc_path(info):
    if info.get('_path'):                             # 批量入库预演：原件还在临时目录里，没有复制进原件根
        return info['_path']
    return os.path.join(Q.originals_path('zxxk_dir'), info['file'])


def load_manifest():
    path = manifest_path()
    if not os.path.exists(path):
        raise CliError(3, '找不到学科网清单：%s' % path)
    with open(path, encoding='utf-8') as f:
        return path, json.load(f)


LAYOUT_DEFAULT = '默认'
# 条目类别 → ID 里的字母（ID 是数据契约，不放进版式配置）
KIND_CODES = {'题': 'q', '例': 'e', '训练': 'x', '变式': 'v', '易错': 'w', '范例': 'f'}
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_layout_cache = {}


def layouts_path():
    """版式配置：配置 paths.zxxk_layouts（默认 题库/来源清单/版式.json）；在临时根里找不到时用本仓库的那份。"""
    rel = Q.config()['paths'].get('zxxk_layouts') or '题库/来源清单/版式.json'
    path = os.path.normpath(os.path.join(Q.ROOT, rel))
    if not os.path.exists(path):
        repo_copy = os.path.join(_REPO, rel)
        if os.path.exists(repo_copy):
            return repo_copy
    return path


def load_layouts():
    path = layouts_path()
    if not os.path.exists(path):
        raise CliError(3, '找不到版式配置：%s' % path)
    key = (path, os.path.getmtime(path))
    if key not in _layout_cache:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
        _layout_cache.clear()
        _layout_cache[key] = {'raw': raw, 'compiled': {}}
    return _layout_cache[key]


def _resolve(name, profiles, seen=()):
    """展开 extends：先取被继承的版式，再用本版式的键覆盖，prepend / add 分别加在列表前面 / 后面。"""
    spec = profiles.get(name)
    if spec is None:
        raise CliError(2, '版式配置里没有这个版式：%s（可选：%s）' % (name, '、'.join(profiles)))
    if name in seen:
        raise CliError(3, '版式继承成环：%s' % ' → '.join(seen + (name,)))
    out = dict(_resolve(spec['extends'], profiles, seen + (name,))) if spec.get('extends') else {}
    for k, v in spec.items():
        if k not in ('extends', 'add', 'prepend', 'note', 'detect'):
            out[k] = v
    for k, v in (spec.get('prepend') or {}).items():
        out[k] = list(v) + list(out.get(k, []))
    for k, v in (spec.get('add') or {}).items():
        out[k] = list(out.get(k, [])) + list(v)
    return out


def layout_names():
    return list(load_layouts()['raw']['profiles'])


def get_layout(name=None):
    cache = load_layouts()
    name = name or LAYOUT_DEFAULT
    if name not in cache['compiled']:
        cache['compiled'][name] = Layout(name, _resolve(name, cache['raw']['profiles']))
    return cache['compiled'][name]


def _doc_text(path):
    """docx 正文的纯文本（探测版式用；读不了返回空串）。"""
    try:
        with zipfile.ZipFile(path) as z:
            if 'word/document.xml' not in z.namelist():
                return ''
            xml = z.read('word/document.xml').decode('utf-8', 'replace')
    except Exception:
        return ''
    return re.sub(r'<[^>]+>', '', re.sub(r'</w:p>', '\n', xml))


def detect_layout(path):
    """清单没写 layout 时按 版式.json 各版式的 detect 自动选：file 文件名正则、text 正文正则，都给时同时满足；
    先命中先用（配置顺序），都不中返回 None（用“默认”）。"""
    profiles = load_layouts()['raw']['profiles']
    base = os.path.basename(path)
    text = None
    for name, spec in profiles.items():
        det = spec.get('detect') or {}
        if not det:
            continue
        if det.get('file') and not re.search(det['file'], base):
            continue
        if det.get('text'):
            if text is None:
                text = _doc_text(path)
            if not re.search(det['text'], text):
                continue
        return name
    return None


def _rx(alts, head='^(?:', tail=')'):
    return re.compile(head + '|'.join(alts) + tail) if alts else None


class Layout:
    """一套版式规则（各键的含义见 版式.json 的“说明”）。"""

    def __init__(self, name, spec):
        self.name, self.spec = name, spec
        g = lambda key: spec.get(key) or []
        self.header = _rx(g('header'), '^(', ')')
        self.answer_section = _rx(g('answer_section'))
        self.answer_prefix = tuple(g('answer_section_prefix'))
        self.answer_end = _rx(g('answer_section_end'))
        self.group = _rx(g('group'), '^(', r')\s*$')
        self.meta = _rx(g('meta'))
        self.prompt = _rx(g('prompt'))
        self.ignore = _rx(g('ignore'))
        self.topic_header = _rx(g('topic_header'), '^(', ')')
        self.part_header = _rx(g('part_header'), '(?:', ')')
        self.skip_header = _rx(g('skip_header'), '(?:', ')')
        self.sticky_skip = _rx(g('sticky_skip'))
        self.part_key = _rx(g('part_key'), '(?:', ')')
        self.decor = _rx(g('decor_header'))
        self.sub_answer = _rx(g('sub_answer'))
        self.question_cue = _rx(g('question_cue'), '(?:', ')')
        self.key_norm = [re.compile(p) for p in g('key_norm')]
        self.difficulty = [(d, re.compile(p)) for d, p in g('difficulty')]
        self.warn = [(re.compile(w['pattern']), w['message']) for w in g('warn')]
        self.item_warn = [(re.compile(w['pattern']), w['message']) for w in g('item_warn')]
        self.markers = []
        for i, mk in enumerate(g('item_markers')):
            if mk['kind'] not in KIND_CODES:
                raise CliError(3, '版式 %s 的题目标记用了未知的类别：%s' % (name, mk['kind']))
            self.markers.append(dict(mk, id=i, rx=re.compile('^(?:%s)' % mk['pattern']),
                                     head_rx=re.compile(mk['head_answer']) if mk.get('head_answer') else None))
        self.answers = [dict(a, rx=re.compile('^(?:%s)' % a['pattern'])) for a in g('answer_markers')]
        self.numbering = bool(spec.get('numbering'))
        self.only_answered = bool(spec.get('only_answered'))
        self.pair_order = bool(spec.get('pair_order_in_part'))
        self.tail_solution = bool(spec.get('tail_to_solution'))
        self.multi_cue = spec.get('multi_cue')

    def is_answer_section(self, k):
        return bool((self.answer_prefix and k.startswith(self.answer_prefix)) or (self.answer_section and self.answer_section.match(k)))

    def match_item(self, k, answer_section=False, cur=None):
        for mk in self.markers:
            if (mk.get('answer_only') and not answer_section) or (mk.get('question_only') and answer_section):
                continue
            m = mk['rx'].match(k)
            if not m:
                continue
            if mk.get('attach'):
                # 版式 attach：同号答案行（如“1．【答案】B”“15．（13分）”第二遍），只有当前题正是这个号才算，否则交给后面的普通标记
                n = m.groupdict().get('n') or ''
                if not (cur is not None and cur.get('number') is not None and n.isdigit() and int(n) == cur['number']):
                    continue
            return mk, m
        return None

    def match_answer(self, k, answer_section=False):
        for a in self.answers:
            if a.get('answer_only') and not answer_section:
                continue
            m = a['rx'].match(k)
            if m:
                return a, m
        return None


def norm_title(t):
    return re.sub(r'[\s　：:，,。.]+', '', t)[:40]


class Doc:
    def __init__(self, code, info, decor=None, layout=None):
        self.code, self.info = code, info
        self.L = layout or get_layout(info.get('layout'))
        self.decor = decor or {}                        # 装饰横幅图：rid → 图片哈希
        self.items, self.answers, self.answer_list = [], {}, []
        self.section, self.group, self.answer_section, self.topic = '', None, False, ''
        self.part = None                                # 当前所在的部分标题（练习、作业等）
        self.part_count = collections.Counter()         # 各部分标题出现的次数
        self.topic_marks = []                           # 每个题型标题出现时已开的条目数
        self.layer = None                               # 版式 part_key 认出的大块（A组、第一层…），按块顺序配答案时用
        self.skip_top = False                           # 版式 sticky_skip：顶层栏目跳过时，其下的小标题一并跳过
        self.cur, self.mode, self.last_ans = None, 'stem', None
        self.seq = 0
        self.skip = True          # 文首（标题、目录、知识梳理）默认跳过，直到出现题型/栏目标题

    def close(self):
        if self.cur:
            # 答案区里没有“答案：/【详解】”标记的条目（如“4、根据题目所示图……”）：内容是解析，不是题面
            if self.answer_section and self.cur['paras'] and not self.cur['answer'] and not self.cur['solution']:
                self.cur['solution'], self.cur['paras'] = self.cur['paras'], []
            if self.answer_section:
                self.answers[self.cur['key']] = self.cur
                self.answer_list.append(self.cur)
            else:
                self.items.append(self.cur)
        self.cur, self.mode, self.last_ans = None, 'stem', None

    def key_section(self):
        s = self.section
        for rx in self.L.key_norm:                      # 版式 key_norm：配答案用的栏目名先去掉“（每小题 5 分）”“答案”之类
            s = rx.sub('', s)
        return norm_title(s)

    def open(self, label, kind, first_para=None, implicit=False, multi=False, marker=None, number=None, title='', layer=None):
        self.close()
        self.seq += 1
        key = (self.key_section(), label if not implicit else (self.group or '') + '#%d' % self.seq)
        self.cur = dict(key=key, label=label, kind=kind, section=self.section, group=self.group, paras=[], answer=[], solution=[], note=[],
                        implicit=implicit, seq=self.seq, multi=multi, topic=self.topic, part=self.part, layer=layer or self.layer,
                        marker=marker, number=number, title=title)
        if first_para is not None and (first_para.key.strip(' \t　\n') or first_para.images()):
            self.cur['paras'].append(first_para)

    def set_section(self, title):
        """栏目标题：题型、考点一级的记为当前题型；另起的部分清空题型；题型里的小标题（如“二、解题示例”）沿用当前题型。"""
        self.close()
        L = self.L
        skip = bool(L.skip_header and L.skip_header.search(title))
        if L.sticky_skip:
            if L.sticky_skip.match(title):
                self.skip_top = skip
            else:
                skip = skip or self.skip_top
        self.section, self.group, self.skip = title, None, skip
        if L.part_key:
            m = L.part_key.search(title)
            if m:
                self.layer = m.group(0)
        if self.answer_section:                         # 答案区会把栏目标题再列一遍，只用来给答案配键，不计数
            return
        if L.topic_header and L.topic_header.match(title):
            self.topic, self.part = title, None
            self.topic_marks.append(self.seq)
        elif L.part_header and L.part_header.search(title):
            self.part = norm_title(title)
            self.part_count[self.part] += 1

    def topic_of(self, it):
        """条目所属题型：只出现一次、之后再没有题型标题的部分，不挂上一个题型。"""
        if it['part'] and self.part_count[it['part']] == 1 and not any(m >= it['seq'] for m in self.topic_marks):
            return ''
        return it['topic']

    def feed_answer_marker(self, para, lead=0):
        k = para.key.strip()
        marker, m = self.L.match_answer(k, self.answer_section)
        rest = para.strip().sub(lead + len(m.group(0)))
        kind = marker['kind']
        self.mode = 'answer'; self.last_ans = kind
        if kind == 'answer' and rest.key.strip(' \t　'):
            inline = INLINE_SOLUTION.search(rest.key)              # “答案：AD解析：……”——解析与答案写在同一行，拆开
            if inline and inline.start() > 0:
                tail = rest.sub(inline.end()).strip()
                rest = rest.sub(0, inline.start()).strip()
                if rest.key.strip(' \t　'):
                    self.cur['answer'].append(rest)
                if tail.key.strip(' \t　') or tail.images():
                    self.cur['solution'].append(tail)
                self.last_ans = 'solution'
                return
        if rest.key.strip(' \t　') or rest.images():
            self.cur[kind].append(rest)
        elif kind == 'answer':
            self.last_ans = 'answer_pending'

    def feed(self, para):
        L = self.L
        for a in para.atoms:                         # 文本框里的栏目标题（如“考点一 基本不等式的定义”）照栏目标题处理，其余文本框文字不读
            if a['kind'] == 'textbox':
                for t in a['texts']:
                    if L.header and L.header.match(t) and not (L.answer_section and L.answer_section.match(t)):
                        self.set_section(t.rstrip('　 '))
        k = para.key.strip(' \t　\n')
        if not k and not para.images():
            return
        lead = 0                                                       # 段首的图片占位（图与题号同段，如“◻4、……”）：匹配题号时跳过，原子序号要补回
        while lead < len(k) and k[lead] == KEY_IMG:
            lead += 1
        if lead and k[lead:]:
            k = k[lead:]
        else:
            lead = 0                                                   # 纯图片段不往下匹配，交给 is_image_only 分支
        imgs = para.images()
        if para.is_image_only() and self.decor and all(a.get('rid') in self.decor for a in imgs):
            # 只有装饰横幅的段落（如“专题训练”横幅图）是栏目分界：横幅上的字读不到，之后的条目不再沿用上一个栏目名；
            # 同一横幅重复出现（每个题型各带一组）时仍算各自题型的，规则同文字部分标题
            if not self.answer_section:
                self.close()
                self.section, self.group = '', None
                self.part = 'banner:' + self.decor[imgs[0]['rid']]
                self.part_count[self.part] += 1
            return
        if re.search(r'\t\s*\d{1,3}\s*$', k) and len(k) < 60:
            return                                   # 目录行（标题 + 页码）
        if self.answer_section and L.answer_end and L.answer_end.match(k):
            # 版式 answer_section_end：答案区之后又出现题目（如“随律一验 · 答案”之后的“过关自测”），回到题目区，这一行当栏目标题
            self.close()
            self.answer_section = False; self.layer = None; self.skip_top = False
            self.set_section(k.rstrip('　 '))
            return
        if L.is_answer_section(k):
            self.close()
            self.answer_section = True; self.section = ''; self.group = None; self.skip = False; self.topic = ''; self.part = None
            self.layer = None; self.skip_top = False
            hit = L.part_key.search(k) if L.part_key else None
            if hit:                                  # 答案区标题带着大块名（如“随律一验 · 答案”）：其下答案条目记在这一块里
                self.layer = hit.group(0)
            return
        decor = L.decor.match(k) if L.decor else None
        if decor:
            self.set_section(decor.group('title'))
            return
        if L.header and L.header.match(k):
            self.set_section(k.rstrip('　 '))
            return
        if L.group and L.group.match(k):
            self.close(); self.group = k.strip(); self.skip = False; return
        if ((L.meta and L.meta.match(k)) or (L.prompt and L.prompt.match(k))) and not self.skip:
            self.close()
            return
        if L.ignore and L.ignore.match(k):
            return                                   # 版式 ignore：课堂活动之类的行，不收也不结束当前题
        hit = L.match_item(k, self.answer_section, cur=self.cur)
        if hit:
            marker, m = hit
            n = m.groupdict().get('n') or ''
            if marker.get('sequence') and self.cur is not None and not (
                    self.cur.get('marker') == marker['id'] and n.isdigit() and self.cur.get('number') is not None and int(n) == self.cur['number'] + 1):
                hit = None                           # 版式 sequence：号码不接着上一题的（如“（9）解答：”里的“（1）”），是本题的小问或分条
        if hit and marker.get('attach'):
            # 版式 attach：同号答案/重开行，不开新题——带【答案】等标记的余文喂给答案状态机，只有分值重复的（“15．（13分）”第二遍）整行吞掉
            rest = para.strip().sub(lead + len(m.group(0)))
            if L.match_answer(rest.key.strip(), self.answer_section):
                self.feed_answer_marker(rest)
            return
        if hit:
            if self.skip and marker.get('skippable') and not (n == '1' and not self.section):
                return                               # 知识梳理等栏目里的编号条目；文首没有栏目标题时首个编号题照常开题
            self.skip = False
            rest = para.strip().sub(lead + len(m.group(0)))
            title = ''
            if marker.get('rest_as_title'):          # 版式 rest_as_title：标记后面是小标题（如“范例 2：差化成了积”），题目从下一行起
                title = rest.plain().strip(' ：:　\t')
                rest = rest.sub(len(rest.atoms))
            self.open(marker['label'].format(n=n), marker['kind'], multi=bool(m.groupdict().get('multi')), marker=marker['id'],
                      number=int(n) if n.isdigit() else None, title=title, layer=marker.get('layer'))
            rest = rest.strip()
            head = marker['head_rx'].match(rest.key) if marker.get('head_rx') and self.answer_section else None
            if head:                                 # 版式 head_answer：“解析 1：A。……”——开头的选项是答案，其余是解析
                self.cur['answer'].append(rest.sub(head.start('ans'), head.end('ans')))
                tail = rest.sub(head.end()).strip()
                if tail.key.strip() or tail.images():
                    self.cur['solution'].append(tail)
                self.mode, self.last_ans = 'answer', 'solution'
                return
            rk = rest.key.strip()
            if L.match_answer(rk, self.answer_section):
                self.feed_answer_marker(rest)
            elif rk or rest.images():
                self.cur['paras'].append(rest)
            return
        if self.cur is not None and L.match_answer(k, self.answer_section):
            self.feed_answer_marker(para, lead); return
        if self.cur is None:
            # 栏目行（例题1 / 举一反三 / 单选题…）之后的无标号题
            if self.group is not None and not self.skip:
                self.open('', '题', para, implicit=True)
            return
        if self.mode == 'answer':
            if self.last_ans == 'answer_pending':
                self.cur['answer'].append(para); self.last_ans = 'answer'
            elif self.last_ans == 'answer' and not self.answer_section:
                if self.group is not None:
                    # “例题1 / 单选题”栏目行下，答案给出后又出现段落 → 下一道无标号题
                    self.open('', '题', para, implicit=True)
                elif L.sub_answer and L.sub_answer.match(k):
                    self.cur['answer'].append(para)          # 多问答案的下一问：（2）… / ②…
                else:
                    self.cur['solution'].append(para); self.last_ans = 'solution'   # 答案后的说明归解析，不另开一题
            else:
                self.cur[self.last_ans].append(para)
        elif self.answer_section and L.tail_solution and self.cur['paras']:
            self.cur['solution'].append(para)            # 版式 tail_to_solution：答案区里题号后第一段是答案，其后没有标记的段落是解析
            self.mode, self.last_ans = 'answer', 'solution'
        else:
            self.cur['paras'].append(para)


def order_pairs(doc):
    """版式 pair_order_in_part：同一大块（A组、第一层…）里题目数与答案条目数相等时，第 k 题配第 k 条答案。
    题号与答案号对不上（Word 自动编号在小节间重起，答案却接着编）时靠它配；数目不等的块不配，照常按题号。"""
    qs, ans = collections.defaultdict(list), collections.defaultdict(list)
    for it in doc.items:
        if it['layer'] and not it['implicit'] and (it['paras'] or it['answer'] or it['solution']):
            qs[it['layer']].append(it)
    for e in doc.answer_list:
        if e['layer'] and (e['answer'] or e['solution'] or e['paras']):
            ans[e['layer']].append(e)
    pairs = {}
    for layer, items in qs.items():
        if len(items) == len(ans.get(layer, [])):
            for it, e in zip(items, ans[layer]):
                pairs[id(it)] = e
    return pairs


def _mtef_count(raw):
    return sum(1 for p in raw['paras'] + raw['answer'] + raw['solution'] for a in p.atoms if a.get('src') == 'mtef')


def _odd_chars(item):
    """U+FFFD 与 BMP 私用区字符（原件用了没有 Unicode 的字体符号）：排不出来，也猜不出原意。"""
    text = json.dumps([item['stem'], item['options'], item['subparts'], item['answer'], item['solution']], ensure_ascii=False)
    return sorted({'U+%04X' % ord(c) for c in text if c == '�' or 0xE000 <= ord(c) <= 0xF8FF})


def build_doc(code, info, out_dir=EXT_DIR, do_print=False):
    """抽取一份文档，写 out_dir/zx-<code>.json 与被引用的题图；返回 (json 路径, data, 统计)。"""
    path = doc_path(info)
    layout = get_layout(info.get('layout') or detect_layout(path))   # 清单没写 layout 时按 版式.json 的 detect 自动选
    numbering = info['numbering'] if info.get('numbering') is not None else layout.numbering   # 清单条目优先，其次版式
    reader = DocxReader(path, numbering=bool(numbering))
    os.makedirs(out_dir, exist_ok=True)
    slug = 'zx-' + code
    pending = {}
    img_paths = export_media(reader, out_dir, slug, pending=pending)
    decor = {rid: hashlib.sha1(reader.media_bytes(rid)[1]).hexdigest()[:10] for rid, p in img_paths.items() if p == ''}
    doc = Doc(code, info, decor, layout)
    warned = set()
    for para in read_paras(reader):
        doc.feed(para)
        for rx, message in layout.warn:              # 版式 warn：原文里有这些行时记文件级提示（每条只记一次）
            if message not in warned and rx.search(para.key):
                warned.add(message)
                WARN.append((slug, None, message))
    doc.close()
    ordered = order_pairs(doc) if layout.pair_order else {}
    by_label = collections.defaultdict(list)
    for (_, label), entry in doc.answers.items():
        by_label[label].append(entry)
    label_count = collections.Counter(it['label'] for it in doc.items if not it['implicit'])
    items_out = []
    n_by_kind = {}
    dropped = 0
    manual = [dict(rule, hits=0) for rule in info.get('item_warnings') or []]   # 清单里逐题记的原件问题
    for it in doc.items:
        if not it['paras'] and not it['answer'] and not it['solution']:
            continue
        # 配答案：优先自身，其次答案区同键，再次同一大块里按顺序（版式 pair_order_in_part）；答案区没写栏目标题时，题号在全文唯一就按题号配
        ans_src, pairing = it, 'inline'
        if not it['answer'] and not it['solution']:
            # 答案区里没有答案、解析内容的条目（速查表表头、知识小标题等）不算配上
            hit = doc.answers.get(it['key'])
            by_this_label = [e for e in by_label.get(it['label'], []) if e['answer'] or e['solution']]
            in_order = ordered.get(id(it))
            if hit is not None and (hit['answer'] or hit['solution']):
                ans_src, pairing = hit, 'answer-section-key'
            elif in_order is not None:
                ans_src, pairing = in_order, 'answer-section-order'
            elif not it['implicit'] and label_count[it['label']] == 1 and len(by_this_label) == 1:
                ans_src, pairing = by_this_label[0], 'answer-section-label'
            else:
                pairing = 'source-absent' if not doc.answers else 'unmatched'
        if layout.only_answered and pairing in ('source-absent', 'unmatched'):
            dropped += 1                                 # 版式 only_answered：教案里没有讲解、答案的练习不收
            continue
        ans = dict(answer=None, sub_answers={}, solution=None)
        short = ans_src['paras'] if ans_src is not it and not ans_src['answer'] else []    # 答案区“2．A”：题号后的简短答案
        if ans_src['answer'] or short:
            ans['answer'] = X.join_paras(ans_src['answer'] or short).strip()
        if ans_src['solution']:
            ans['solution'] = X.join_paras(ans_src['solution']).strip()
        n_by_kind[it['kind']] = n_by_kind.get(it['kind'], 0) + 1
        code_i = '%s%02d' % (KIND_CODES[it['kind']], it['seq'])
        raw = dict(kind=it['kind'], num=it['seq'], paras=it['paras'], section=None)
        stitle = it['section'] or ''
        multi_text = stitle + ' ' + (it['group'] or '')
        if it['group'] and re.match(r'^(单选题|多选题|填空题|解答题)$', it['group']):
            raw['section'] = {'type': it['group'], 'score': None}
        elif it.get('multi') or re.search(r'多选', multi_text) or (layout.multi_cue and re.search(layout.multi_cue, multi_text)):
            raw['section'] = {'type': '多选题', 'score': None}                    # 版式 multi_cue：栏目名里认多选的额外线索（如“多项符合”）
        item = finish_item(slug, code_i, raw, ans, pairing, info, 'zx', '学科网', img_paths, [info['title']], topic=None, ans_img={})
        item['label'] = ' '.join(x for x in (stitle[:30], it['group'], it['label'], it.get('title')) if x)
        item['tags']['topic_hint'] = ' / '.join(x for x in dict.fromkeys((doc.topic_of(it), stitle)) if x)
        diff = '中档'
        cue = stitle + ' ' + (it['group'] or '') + ' ' + it['label']
        if it.get('layer'):
            cue = it['layer'] + ' ' + cue                # 版式 part_key 认出的大块（A组、第一层…）也参与推断
        for d, rx in layout.difficulty:
            if rx.search(cue):
                diff = d; break
        item['tags']['difficulty'] = diff
        if ans_src.get('note'):
            item['note'] = X.render_paras(ans_src['note'], img_paths)['plain'][:400]
        warnings = item['checks']['warnings']
        if pairing == 'source-absent':
            # 原文无答案且无答案区：像题目的记“未提供答案”，否则多为知识梳理、方法小结条目；都待教师核对，不进选题池
            question = bool(item['options'] or item['subparts'] or (layout.question_cue and layout.question_cue.search(item['stem']['plain'] or '')))
            warnings.append('原文未提供答案，待教师核对' if question else '原文未提供答案且无参考答案区，疑似知识梳理条目，待教师核对')
        stem = re.sub(r'\s|\[图\]', '', item['stem'].get('plain') or '')
        if len(stem) <= 3 and not item['options'] and not item['subparts']:
            warnings.append('题干过短（%s），疑似答案区条目被切成题目' % (stem or '空'))
        for rx, message in layout.item_warn:            # 版式 item_warn：题干命中时记题目警告（如开放题），不进选题池
            if rx.search(item['stem'].get('plain') or '') and message not in warnings:
                warnings.append(message)
        for rule in manual:                              # 清单 item_warnings：题干含这段文字的题记警告（如原件题干印错），不进选题池
            if rule['stem'] in (item['stem'].get('plain') or ''):
                rule['hits'] += 1
                warnings.append(rule['message'])
        odd = _odd_chars(item)
        if odd:
            warnings.append('含无法识别的字符 %s（原件如此），待人工核对' % '、'.join(odd))
        mtef = _mtef_count(it) + sum(_mtef_count(e) for e in [ans_src] if e is not it)
        if mtef:
            item['checks']['mtef_formulas'] = mtef
        items_out.append(item)
    if dropped:
        WARN.append((slug, None, '版式“%s”只收有答案或讲解的条目：收 %d 条，未收 %d 条（无答案的练习、学生活动）' % (layout.name, len(items_out), dropped)))
    for rule in manual:
        if rule['hits'] != 1:                            # 规则没命中或命中多道：清单写的片段不对，要改清单
            WARN.append((slug, None, '清单 item_warnings 的片段“%s”命中 %d 道题（应为 1 道），请核对清单' % (rule['stem'], rule['hits'])))
    old_items = []
    old_path = os.path.join(EXT_DIR, slug + '.json')
    if os.path.exists(old_path):
        with open(old_path, encoding='utf-8') as f:
            old_items = json.load(f)['items']
    guard = idguard.stabilize(items_out, old_items)
    data = {
        'schema': 'qbank/v0.1', 'id': slug, 'prefix': 'zx', 'part': '学科网',
        'source': {'book': '学科网资料', 'file': Q.originals_rel(path), 'answer_file': None, 'original_title': info.get('original_title')},
        'chapter': info.get('chapter'), 'section': info.get('section'), 'lesson': None, 'title': info['title'], 'kind': 'external',
        'scope_chapters': info.get('scope_chapters'), 'scope_sections': info.get('scope_sections'),
        'summaries': {}, 'items': items_out,
    }
    out_path = os.path.join(out_dir, slug + '.json')
    written, removed, metafiles = write_used_media(out_dir, slug, pending, items_out)
    file_warnings = list(dict.fromkeys(w for s, i, w in WARN if i is None and s == slug))   # 同一进程多次运行时 WARN 会累积
    if file_warnings:
        data['file_warnings'] = file_warnings       # 随文件保存，待修清单汇总全题库的文件级提示
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    stats = {'mtef_converted': reader.mtef_ok, 'mtef_failed': reader.mtef_failed, 'media_written': written, 'media_removed': removed,
             'media_skipped': len(pending) - written, 'guard': guard, 'old_items': len(old_items)}
    unmatched = sum(1 for it in items_out if it['pairing'] == 'unmatched')
    ole = sum(1 for it in items_out if any('OLE' in w for w in it['checks']['warnings']))
    print('  %-8s %-34s %3d 题（%s）未配答案 %d，含未转换公式 %d，MathType 公式转换 %d / 失败 %d，题图 %d（跳过 %d）' % (
        slug, info['title'][:34], len(items_out), ' '.join('%s%d' % kv for kv in n_by_kind.items()), unmatched, ole,
        reader.mtef_ok, reader.mtef_failed, written, len(pending) - written), file=sys.stderr)
    if do_print:
        for it in items_out[:5]:
            print(json.dumps({k: it[k] for k in ('id', 'label', 'type', 'stem', 'options', 'subparts', 'answer', 'solution', 'pairing')}, ensure_ascii=False, indent=1)[:1500]); print('-----')
    return out_path, data, stats


def _summary(data):
    items = data['items']
    ok = lambda it: it['checks']['latex_compiles'] is True
    answered = lambda it: bool(it['answer'] or it['solution'] or any(sp.get('answer') for sp in it['subparts']))
    return {'items': len(items), 'answered': sum(map(answered, items)), 'compiled': sum(map(ok, items)),
            'usable': sum(1 for it in items if ok(it) and not it['checks']['warnings'] and not it.get('duplicate_of')),
            'mtef_unconverted': sum(1 for it in items if any('OLE' in w for w in it['checks']['warnings']))}


def add_args(ap):
    ap.add_argument('--codes', nargs='*', help='只处理清单中这些 code 的文档')
    ap.add_argument('--no-compile', action='store_true')
    ap.add_argument('--print', action='store_true')
    ap.add_argument('--dry-run', action='store_true', help='在临时目录抽取、编译并报告差异，不写题库、索引')
    ap.add_argument('--out', help='输出到这个目录（不写题库、索引），便于核对')
    ap.add_argument('--allow-id-change', action='store_true', help='明确允许被引用的旧 ID 消失（先看预演报告，教师确认后再用）')
    ap.add_argument('--no-dedupe', action='store_true', help='写入后不自动标记精确重复题')


def _blocked(guards, exclude):
    """被引用却要消失的旧 ID：{文档: {ID: [引用类别]}}。"""
    out = {}
    for slug, guard in guards.items():
        if guard['vanished']:
            refs = idguard.references(guard['vanished'], exclude=exclude)
            if refs:
                out[slug] = refs
    return out


def run(args):
    _, manifest = load_manifest()
    wanted = [d for d in manifest['docs'] if not d.get('skip') and (not args.codes or d['code'] in args.codes)]
    # 装饰图（多份资料里重复出现、又宽又扁的栏目横幅，如“专题训练”）：按全部登记在册的资料判断，只抽一份时结果也一样
    X.scan_decorative([doc_path(d) for d in manifest['docs'] if not d.get('skip') and os.path.exists(doc_path(d))])
    if args.codes:
        missing = sorted(set(args.codes) - {d['code'] for d in manifest['docs']})
        if missing:
            raise CliError(2, '清单里没有这些代号：%s' % ' '.join(missing))
        skipped = sorted({d['code'] for d in manifest['docs'] if d['code'] in args.codes and d.get('skip')})
        if skipped:
            raise CliError(2, '这些代号在清单里标为跳过，先改清单再抽取：%s' % ' '.join(skipped))
    preview = bool(getattr(args, 'dry_run', False) or args.out)
    if not args.out:
        os.makedirs(X.SCRATCH, exist_ok=True)
    stage = os.path.abspath(args.out) if args.out else tempfile.mkdtemp(prefix='qb-zxxk-', dir=X.SCRATCH)
    if args.out and os.path.abspath(stage).startswith(os.path.abspath(EXT_DIR)):
        raise CliError(2, '--out 不能指向题库目录：%s' % stage)
    os.makedirs(stage, exist_ok=True)
    try:
        paths, docs, guards = [], [], {}
        for d in wanted:
            try:
                p, data, stats = build_doc(d['code'], d, stage, args.print)
            except Exception as e:
                import traceback; traceback.print_exc()
                WARN.append(('zx-' + d['code'], None, '抽取异常：%r' % e))
                continue
            paths.append(p)
            guards[data['id']] = stats['guard']
            docs.append({'id': data['id'], 'file': os.path.relpath(os.path.join(EXT_DIR, os.path.basename(p)), Q.ROOT), **stats})
        fails = None
        if paths and not args.no_compile:
            fails = compile_check(paths)
            print('编译失败题目 %d 道' % fails, file=sys.stderr)
        for entry, p in zip(docs, paths):
            with open(p, encoding='utf-8') as f:
                entry.update(_summary(json.load(f)))
        exclude = [os.path.join(EXT_DIR, os.path.basename(p)) for p in paths]
        blocked = _blocked(guards, exclude)
        result = {'docs': docs, 'compile_failed': fails, 'dry_run': preview, 'out': stage if args.out else None, 'blocked': blocked,
                  'file_warnings': [dict(file=s, message=w) for s, i, w in WARN if i is None]}
        if preview:
            return result
        if blocked and not args.allow_id_change:
            lines = ['%s：%s' % (slug, '、'.join('%s（%s）' % (iid, '/'.join(kinds)) for iid, kinds in sorted(refs.items())))
                     for slug, refs in blocked.items()]
            raise CliError(1, '重抽会让被引用的旧 ID 消失，未写入：' + '；'.join(lines) + '。先 --dry-run 核对，教师确认后再加 --allow-id-change', result)
        # 发布：题库文件与被引用的题图，删掉这些文档不再引用的旧图
        media_dir = os.path.join(EXT_DIR, 'media')
        os.makedirs(media_dir, exist_ok=True)
        for p, entry in zip(paths, docs):
            slug = os.path.basename(p)[:-5]
            with open(p, encoding='utf-8') as f:
                data = json.load(f)
            used = set(re.findall(r'media/(%s-[0-9a-f]{10}\.[A-Za-z0-9]+)' % re.escape(slug), json.dumps(data, ensure_ascii=False)))
            for fname in used:
                shutil.copy2(os.path.join(stage, 'media', fname), os.path.join(media_dir, fname))
            removed = 0
            for old in glob.glob(os.path.join(media_dir, glob.escape(slug) + '-*')):
                if os.path.basename(old) not in used and re.fullmatch(r'%s-[0-9a-f]{10}\.[A-Za-z0-9]+' % re.escape(slug), os.path.basename(old)):
                    os.remove(old); removed += 1
            entry['media_removed'] = removed
            from qbank.source import atomic_json
            atomic_json(os.path.join(EXT_DIR, slug + '.json'), data)
        index = write_index(glob.glob(os.path.join(OUT, '*', '*.json')))
        write_todo(index)
        result['index_count'] = len(index)
        print('索引 %d 题' % len(index), file=sys.stderr)
        if not args.no_dedupe:
            result['dedupe'] = auto_dedupe()
        return result
    finally:
        if not args.out:
            shutil.rmtree(stage, ignore_errors=True)


def auto_dedupe():
    """写入后标记精确重复题（与 qb bank dedupe --exact-only --apply 相同；重抽不保留旧标记，规范要求每次重抽后都做）。"""
    from qbank import dedupe
    Q.reset_cache()
    result = dedupe.cmd_dedupe(argparse.Namespace(threshold=None, exact_only=True, apply=True, dry_run=False))
    Q.reset_cache()
    return {'exact_groups': len(result['exact']), 'applied': result['applied']}


def cmd_remove(args):
    """退回一份学科网文档：删除题库文件与题图，清单里改为跳过，重建索引；题目被引用时拒绝（--force 除外）。"""
    path, manifest = load_manifest()
    entry = next((d for d in manifest['docs'] if d['code'] == args.code), None)
    if entry is None:
        raise CliError(2, '清单里没有代号 %s' % args.code)
    slug = 'zx-' + args.code
    bank_file = os.path.join(EXT_DIR, slug + '.json')
    ids = []
    if os.path.exists(bank_file):
        with open(bank_file, encoding='utf-8') as f:
            ids = [it['id'] for it in json.load(f)['items']]
    refs = idguard.references(ids, exclude=[bank_file])
    media = [p for p in glob.glob(os.path.join(EXT_DIR, 'media', glob.escape(slug) + '-*'))
             if re.fullmatch(r'%s-[0-9a-f]{10}\.[A-Za-z0-9]+' % re.escape(slug), os.path.basename(p))]
    result = {'code': args.code, 'file': os.path.relpath(bank_file, Q.ROOT), 'exists': os.path.exists(bank_file), 'items': len(ids),
              'media': len(media), 'referenced': refs, 'dry_run': bool(getattr(args, 'dry_run', False))}
    if refs and not args.force:
        raise CliError(1, '%s 有 %d 道题被引用（%s），未退回；确认后加 --force' % (
            slug, len(refs), '、'.join(sorted({k for v in refs.values() for k in v}))), result)
    if result['dry_run']:
        return result
    if os.path.exists(bank_file):
        os.remove(bank_file)
    for p in media:
        os.remove(p)
    entry['skip'] = True
    entry['status'] = 'removed'
    entry['reason'] = '已用 qb ingest remove 退回（%s）' % datetime.date.today().isoformat()
    from qbank.source import atomic_text
    atomic_text(path, json.dumps(manifest, ensure_ascii=False, indent=1) + '\n')
    index = write_index(glob.glob(os.path.join(OUT, '*', '*.json')))
    write_todo(index)
    result['index_count'] = len(index)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_args(ap)
    run(ap.parse_args(argv))


if __name__ == '__main__':
    main()
