"""Local evidence checks on validated answers. Passing is not semantic proof."""

import re
import unicodedata

_REF = re.compile(r'\[(\d+)\]')
_NUMBER = re.compile(r'(?<![\d.])(?:\d+(?:\.\d+)?|[一二三四五六七八九十百千万两]+)\s*(?:倍|%|毫秒|秒|分钟|小时|天|[KMG]i?B)')


def quantities(text):
    return {re.sub(r'\s+', '', value) for value in _NUMBER.findall(unicodedata.normalize('NFKC', text))}


def claim_checks(result: dict) -> list[dict]:
    citations = result['citations']
    text = re.sub(r'```.*?```|`[^`]*`', ' ', result['answer'], flags=re.S)
    # Keep footnotes placed immediately after punctuation with the preceding sentence.
    text = re.sub(r'([。！？；])([ \t]*(?:\[\d+\][ \t]*)+)', r'\2\1', text)
    checks = []
    for part in re.split(r'[。！？；\n]+|(?<!\d)\.\s+', text):
        refs = list(dict.fromkeys(int(n) for n in _REF.findall(part)))
        claim = _REF.sub('', part).strip()
        if not claim or claim.startswith('#') or not re.search(r'\w', claim):
            continue
        bound = [citations[i - 1] for i in refs if 1 <= i <= len(citations)]
        evidence = '\n'.join(c.get('quote') or '' for c in bound)
        missing = quantities(claim) - quantities(evidence)
        visual = any(c.get('source') == 'VISUAL' for c in bound)
        if not refs or len(bound) != len(refs):
            status = 'unbound'
        elif visual:
            status = 'visual_review'
        elif missing:
            status = 'quantity_gap'
        else:
            status = 'needs_semantic_review'
        checks.append(dict(claim=claim, refs=refs, status=status, missing=sorted(missing)))
    return checks
