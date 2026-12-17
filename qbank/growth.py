"""growth.py — 能力难度 L、分半误差与进步率（只和学生自己的过去比）。纯标准库。

尺子：每个计分单元（小题 / 小问；原卷只看得到整题分时用整题）的难度值 d = 1 − 全体得分率，越大越难。
能力难度 L：该生预期得 threshold（默认一半）分数的那个难度值；模型 s ≈ σ(k·(L − d))，k 为本次全体共用的陡度，
按满分加权的分数 logistic 似然。误差：奇偶单元各拟合一次，按 Spearman–Brown 合成信度，SEM = SD(L)·√(1 − 信度)。
进步：近 m 次平均减之前 m 次平均（m = window，不够时取可用次数的一半），进步率 = ΔL ÷ 之前平均（分母 < rate_floor 不算），
判定按 ΔL 与合成误差之比。算法与模拟见 docs/2026-09-28-学生成长档案与答题卡仓库方案.md 第二节。
"""
import math, statistics

ALGORITHM = 'growth/v1'
K_GRID = [2.0, 3.0, 4.0, 4.5, 5.0, 5.5, 6.0, 6.5, 7.0, 8.0, 9.0, 10.0, 12.0]
L_LO, L_HI = -0.5, 1.5


def sig(x):
    if x < -60:
        return 0.0
    if x > 60:
        return 1.0
    return 1.0 / (1.0 + math.exp(-x))


def fit_level(s, d, w, k, lo=L_LO, hi=L_HI):
    """一名学生：Σ w (s − σ(k(L − d))) = 0 的根（单调，二分）。全对 / 全零时没有根，返回边界与标记。"""
    def g(L):
        return sum(wi * (si - sig(k * (L - di))) for si, di, wi in zip(s, d, w))
    if g(hi) > 0:
        return hi, 'ceiling'
    if g(lo) < 0:
        return lo, 'floor'
    for _ in range(40):
        mid = (lo + hi) / 2
        if g(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2, None


def _loglik(rows, k, levels):
    ll = 0.0
    for (s, d, w), L in zip(rows, levels):
        for si, di, wi in zip(s, d, w):
            p = min(max(sig(k * (L - di)), 1e-9), 1 - 1e-9)
            ll += wi * (si * math.log(p) + (1 - si) * math.log(1 - p))
    return ll


def _pearson(x, y):
    mx, my = statistics.mean(x), statistics.mean(y)
    sx = math.sqrt(sum((a - mx) ** 2 for a in x)); sy = math.sqrt(sum((b - my) ** 2 for b in y))
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy) if sx and sy else None


def fit_exam(scores, fulls, threshold=0.5, min_units=6):
    """scores: {学生: {单元: 得分}}；fulls: {单元: 满分}。
    → {'d': {单元: 难度值}, 'rate': {单元: 得分率}, 'k', 'levels': {学生: (L, 标记)}, 'sem', 'reliability', 'n'}。
    学生只用自己有分数的单元；单元得分率只用有分数的学生。"""
    units = list(fulls)
    rate = {}
    for u in units:
        got = [scores[p][u] for p in scores if scores[p].get(u) is not None]
        rate[u] = (sum(got) / (fulls[u] * len(got))) if got else None
    d = {u: (1 - r) for u, r in rate.items() if r is not None}
    people = sorted(scores)

    def rows_for(unit_subset):
        out = []
        for p in people:
            us = [u for u in unit_subset if u in d and scores[p].get(u) is not None]
            out.append(([scores[p][u] / fulls[u] for u in us], [d[u] for u in us], [fulls[u] for u in us]))
        return out

    rows = rows_for(units)
    best = None
    for k in K_GRID:
        levels = [fit_level(*r, k)[0] if r[0] else 0.0 for r in rows]
        ll = _loglik(rows, k, levels)
        if best is None or ll > best[0]:
            best = (ll, k)
    k = best[1]
    shift = -math.log(threshold / (1 - threshold)) / k if threshold != 0.5 else 0.0
    levels = {}
    for p, r in zip(people, rows):
        if len(r[0]) < min_units:
            levels[p] = (None, 'too_few_units')
            continue
        L, flag = fit_level(*r, k)
        levels[p] = (L + shift, flag)
    # 分半：按单元顺序奇偶分组
    odd, even = units[0::2], units[1::2]
    ra, rb = rows_for(odd), rows_for(even)
    pairs = []
    for p, a, b in zip(people, ra, rb):
        if levels[p][1] or not a[0] or not b[0]:
            continue
        La, fa = fit_level(*a, k); Lb, fb = fit_level(*b, k)
        if not fa and not fb:
            pairs.append((La, Lb))
    sem = reliability = None
    valid = [v[0] for v in levels.values() if v[0] is not None and not v[1]]
    if len(pairs) >= 10 and len(valid) >= 10:
        r = _pearson([a for a, _ in pairs], [b for _, b in pairs])
        if r is not None and r > -1:
            reliability = max(0.0, 2 * r / (1 + r))
            sem = statistics.pstdev(valid) * math.sqrt(max(0.0, 1 - reliability))
    return {'d': d, 'rate': rate, 'k': k, 'levels': levels, 'sem': sem, 'reliability': reliability, 'n': len(people)}


def expected(L, d, k):
    return sig(k * (L - d))


def progress(history, window=3, rate_floor=0.2, verdict_se=None):
    """history：按时间排的 [{exam, L, se}]（L 为 None 或带超量程标记的已剔除）。"""
    verdict_se = verdict_se or {'明显': 2.0, '可能': 1.0}
    n = len(history)
    base = {'window': window, 'n_exams': n, 'recent': None, 'previous': None, 'delta': None, 'rate': None, 'se': None, 'z': None, 'cumulative': None}
    if n < 2:
        return dict(base, verdict='暂无（有效考试少于 2 次）')
    m = max(1, min(window, n // 2))

    def mean_of(part):
        L = statistics.mean(h['L'] for h in part)
        se = math.sqrt(sum((h.get('se') or 0) ** 2 for h in part)) / len(part)
        return {'exams': [h['exam'] for h in part], 'L': round(L, 3), 'se': round(se, 3)}

    recent, previous = mean_of(history[-m:]), mean_of(history[-2 * m:-m])
    delta = recent['L'] - previous['L']
    se = math.sqrt(recent['se'] ** 2 + previous['se'] ** 2)
    rate = delta / previous['L'] if previous['L'] >= rate_floor else None
    z = delta / se if se > 0 else None
    if z is None:
        verdict = '误差未知'
    elif z >= verdict_se['明显']:
        verdict = '明显进步'
    elif z >= verdict_se['可能']:
        verdict = '可能进步'
    elif z <= -verdict_se['明显']:
        verdict = '需要关注'
    elif z <= -verdict_se['可能']:
        verdict = '可能退步'
    else:
        verdict = '持平（误差范围内）'
    first = mean_of(history[:m])
    cumulative = None
    if n > m:
        cd = recent['L'] - first['L']
        cumulative = {'from': first['exams'], 'to': recent['exams'], 'delta': round(cd, 3),
                      'rate': round(cd / first['L'], 3) if first['L'] >= rate_floor else None}
    return dict(base, m=m, recent=recent, previous=previous, delta=round(delta, 3), rate=None if rate is None else round(rate, 3),
                se=round(se, 3), z=None if z is None else round(z, 2), verdict=verdict, cumulative=cumulative)


def topic_stats(units, min_units=3, residual_line=0.15):
    """units：跨考试的 [{topics:[(lesson_id, topic)], ratio, expected}] → 每个探究点的得分率与“实得 − 按自己水平应得”。"""
    acc = {}
    for u in units:
        if u.get('expected') is None:
            continue
        for key in u.get('topics') or []:
            a = acc.setdefault(tuple(key), {'n': 0, 'ratio': 0.0, 'resid': 0.0})
            a['n'] += 1; a['ratio'] += u['ratio']; a['resid'] += u['ratio'] - u['expected']
    out = []
    for (lesson_id, topic), a in acc.items():
        resid = a['resid'] / a['n']
        if a['n'] < min_units:
            state = '证据不足'
        elif resid <= -residual_line:
            state = '偏弱'
        elif resid >= residual_line:
            state = '较强'
        else:
            state = '正常'
        out.append({'lesson_id': lesson_id, 'topic': topic, 'units': a['n'], 'rate': round(a['ratio'] / a['n'], 3), 'residual': round(resid, 3), 'state': state})
    order = {'偏弱': 0, '较强': 1, '正常': 2, '证据不足': 3}
    return sorted(out, key=lambda t: (order[t['state']], t['residual']))
