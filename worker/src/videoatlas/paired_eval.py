"""Score matched runs. Judgments are independent annotations, not agent verdicts."""

from math import isfinite
from statistics import mean, median

ARMS = ('rag', 'hybrid', 'plan', 'verify')


def summarize(rows, expected):
    expected = tuple(expected)
    if not expected or len(set(expected)) != len(expected):
        raise ValueError('expected distinct case IDs')
    pairs = {}
    settings = set()
    inputs = {}
    for row in rows:
        key = (row['case'], row['arm'])
        if key in pairs or key[0] not in expected or key[1] not in ARMS:
            raise ValueError('duplicate or unknown pair')
        settings.add((row['model'], row['profile'], row['mode']))
        fingerprint = (row['corpus_sha256'], row['question'])
        if inputs.setdefault(key[0], fingerprint) != fingerprint:
            raise ValueError('unmatched input')
        for field in ('seconds', 'tokens', 'cost_cny'):
            value = row[field]
            if value is None and field != 'seconds':
                continue
            if type(value) not in (float, int) or not isfinite(value) or value < 0:
                raise ValueError(field)
        if not all(type(row[k]) is int and row[k] >= 0 for k in ('supported', 'claims', 'omitted')):
            raise ValueError('invalid counts')
        if row['supported'] > row['claims']:
            raise ValueError('impossible support')
        if any(type(row[k]) is not bool for k in ('success', 'abstained')):
            raise ValueError('invalid outcome')
        if row['success'] and (row['error'] or row['omitted'] or row['supported'] != row['claims']):
            raise ValueError('inconsistent success')
        pairs[key] = row
    if len(settings) != 1 or len(pairs) != len(expected) * len(ARMS):
        raise ValueError('incomplete or mixed experiment')
    result = {}
    for arm in ARMS:
        group = [pairs[case, arm] for case in expected]
        claims = sum(r['claims'] for r in group)
        supported = sum(r['supported'] for r in group)
        report = dict(n=len(group), success_rate=mean(r['success'] for r in group),
                      support_rate=supported / claims if claims else None,
                      supported=supported, claims=claims, omitted=sum(r['omitted'] for r in group),
                      refusals=sum(r['abstained'] for r in group), failures=sum(bool(r['error']) for r in group),
                      median_seconds=median(r['seconds'] for r in group))
        for field in ('tokens', 'cost_cny'):
            values = [r[field] for r in group]
            report[field] = None if None in values else sum(values)
            report[field + '_unknown'] = values.count(None)
        result[arm] = report
    return result
