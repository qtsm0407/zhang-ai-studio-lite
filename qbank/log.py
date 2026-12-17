"""log.py — 操作日志 日志/操作日志.jsonl（不进 git）。每次 qb 调用追加一行。"""
import datetime, json, os, random

from qbank import bank as Q


def log_path():
    directory = os.environ.get('QB_LOG_DIR')
    return os.path.join(os.path.abspath(os.path.expanduser(directory)), '操作日志.jsonl') if directory else Q.path('log')


def new_id():
    return datetime.datetime.now().strftime('%Y%m%d-%H%M%S') + '-%04x' % random.randrange(16 ** 4)


def append(entry):
    p = log_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')


def tail(n=20, cmd=None):
    p = log_path()
    if not os.path.exists(p):
        return []
    rows = []
    with open(p, encoding='utf-8') as stream:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    if cmd:
        rows = [r for r in rows if r.get('cmd') == cmd or r.get('group') == cmd]
    return rows[-n:]


def cmd_log(args):
    rows = tail(args.n, args.only)
    from qbank.envelope import OUT
    for r in rows:
        OUT.out('%s  %s  %-16s  code=%s  %sms  %s' % (r.get('time', '')[:19], r.get('log_id', ''), ' '.join(x for x in (r.get('group'), r.get('cmd')) if x), r.get('code'), r.get('ms'), '；'.join(r.get('errors') or [])))
    return {'entries': rows, 'path': os.path.relpath(log_path(), Q.ROOT)}
