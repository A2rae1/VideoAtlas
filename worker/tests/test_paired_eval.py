import pytest

from videoatlas.paired_eval import ARMS, summarize


def sample():
    return [dict(case=i, arm=a, model='test', profile='fixed', mode='offline', corpus_sha256='fixture',
                 question=str(i), seconds=1, tokens=10, cost_cny=None, claims=1, supported=1,
                 omitted=0, success=True, abstained=False, error=None) for i in range(2) for a in ARMS]


def test_failure_kept_and_unknown_not_free():
    rows = sample()
    rows[0].update(success=False, error='timeout', claims=0, supported=0)
    report = summarize(rows, [0, 1])['rag']
    assert report['success_rate'] == .5 and report['failures'] == 1
    assert report['cost_cny'] is None and report['cost_cny_unknown'] == 2


@pytest.mark.parametrize('key', ['question', 'corpus_sha256', 'model', 'profile', 'mode'])
def test_mismatch_rejected(key):
    rows = sample()
    rows[0][key] = 'other'
    with pytest.raises(ValueError):
        summarize(rows, [0, 1])


def test_missing_pair_rejected():
    with pytest.raises(ValueError):
        summarize(sample()[1:], [0, 1])
