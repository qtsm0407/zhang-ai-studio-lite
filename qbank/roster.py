#!/usr/bin/env python3
"""roster.py — 只读花名册 Excel（桌面官方文件，见 配置.json roster.glob），返回 姓名 → {sno, class}。不依赖 openpyxl。原 iCloud 工具/roster.py，未改逻辑。"""
import glob, os, re, sys, zipfile
import xml.etree.ElementTree as ET

from qbank import bank as Q

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
RNS = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'


def _sheet_rows(z, target, shared):
    root = ET.fromstring(z.read(target))
    rows = []
    for row in root.iter('{%s}row' % NS['m']):
        cells = []
        for c in row.findall('m:c', NS):
            v = c.find('m:v', NS); t = c.get('t'); val = None
            if v is not None:
                val = shared[int(v.text)] if t == 's' else v.text
            elif c.find('m:is', NS) is not None:
                val = ''.join(x.text or '' for x in c.iter('{%s}t' % NS['m']))
            cells.append(val)
        rows.append(cells)
    return rows


def load_roster():
    cfg = Q.config()['roster']
    files = [f for f in glob.glob(os.path.expanduser(cfg['glob'])) if '备份' not in os.path.basename(f)]
    if not files:
        return {}, None
    path = sorted(files)[0]
    z = zipfile.ZipFile(path)
    shared = []
    if 'xl/sharedStrings.xml' in z.namelist():
        shared = [''.join(t.text or '' for t in si.iter('{%s}t' % NS['m'])) for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('m:si', NS)]
    wb = ET.fromstring(z.read('xl/workbook.xml'))
    rels = {r.get('Id'): r.get('Target') for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
    roster = {}
    for s in wb.iter('{%s}sheet' % NS['m']):
        target = rels[s.get(RNS + 'id')]
        target = target if target.startswith('xl/') else 'xl/' + target.lstrip('/')
        rows = _sheet_rows(z, target, shared)
        if len(rows) < 2:
            continue
        title = (rows[0][0] or '') if rows[0] else ''
        m = re.search(cfg['class_from_sheet_title'], title)
        klass = ('高一%s班' % m.group(1)) if m else s.get('name')
        header = rows[1]
        try:
            ni, si = header.index(cfg['columns']['name']), header.index(cfg['columns']['sno'])
        except ValueError:
            continue
        for r in rows[2:]:
            if len(r) > max(ni, si) and r[ni]:
                roster[r[ni].strip()] = {'sno': (r[si] or '').strip() or None, 'class': klass}
    return roster, path


if __name__ == '__main__':
    r, p = load_roster()
    print('花名册：%s，%d 人' % (p, len(r)))
