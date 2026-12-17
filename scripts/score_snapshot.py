"""Reproduce the independent, case-specific review of the first matched run."""
import hashlib
import json
import sys
from pathlib import Path

from videoatlas.paired_eval import summarize

raw = Path(sys.argv[1]).read_bytes()
if hashlib.sha256(raw).hexdigest() != '12606866a10997fca4c3586bde0fd60bdd9238ca9199547771c9243ee2929e52':
    raise ValueError('New answers require fresh independent annotation')
cases = {c['id']: c for c in json.loads(Path('eval/paired.json').read_text('utf8'))}
docs = json.loads(Path('eval/retrieval.json').read_text('utf8'))['documents']
rows = []
for row in json.loads(raw):
    case, arm = row['case'], row['arm']
    spec = cases[case]
    assert spec['question'] == row['question']
    usage = row.pop('usage')
    assert usage and all(u['state'] == 'SETTLED' for u in usage)
    result = row.pop('result')
    row.pop('job')
    refs = []
    for c in result.get('citations', []):
        doc = docs[int(c['span_id'][1:])]
        assert c['quote'] in doc['text']
        refs.append(doc['id'])
    # Labels after reading each response against the rubric, NOT a scorer for new runs.
    missed = {('rag','partial'): 2, ('rag','billing'): 3, ('rag','lease'): 2,
              ('verify','codes'): 3, ('verify','lease'): 4}.get((arm,case), 0)
    covered = len(spec['facts']) - missed
    if not missed:
        assert set(spec['gold']) <= set(refs)
    row.update(answer=result.get('answer',''), refs=refs, calls=len(usage),
               tokens=sum(u['prompt_tokens']+u['completion_tokens'] for u in usage),
               cost_cny=round(sum(u['upper_cny'] for u in usage), 6),
               supported=covered, claims=covered, omitted=missed, success=not missed,
               abstained=not refs and not row['error'])
    rows.append(row)
summary = summarize(rows, cases)
for arm, stats in summary.items():
    stats['calls'] = sum(r['calls'] for r in rows if r['arm'] == arm)
print(json.dumps(summary, ensure_ascii=False))
Path('docs/paired-live.json').write_text(json.dumps(dict(summary=summary, rows=rows), ensure_ascii=False, indent=2)+'\n', encoding='utf8')
