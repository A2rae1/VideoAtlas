import json
from types import SimpleNamespace

import pytest

from videoatlas.claim_review import assess


def verify(raw, refs=(1,)):
    def chat(messages):
        data = json.loads(messages[1]['content'])
        assert 'secret-neighbor' not in messages[1]['content']
        assert data['tasks'] == ['first', 'second']
        return {'content': raw}

    return assess(SimpleNamespace(chat=chat), 'both', [{'claim': 'answer', 'refs': refs}],
                  [{'quote': 'text'}, {'quote': 'secret-neighbor'}],
                  [{'question': 'first'}, {'question': 'second'}])


def test_identifies_omission_without_borrowing_neighbors():
    result = verify('{"claims":["supported"],"tasks":["answered","missing"]}')
    assert result['valid'] and result['tasks'][1] == 'missing'


@pytest.mark.parametrize('raw', ['bad', '{}', '{"claims":[],"tasks":[]}',
    '{"claims":["supported"],"tasks":["answered"]}',
    '{"claims":["maybe"],"tasks":["answered","answered"]}'])
def test_invalid_verdict_never_certifies(raw):
    assert not verify(raw)['valid']


def test_unbound_fact_cannot_be_supported():
    assert not verify('{"claims":["supported"],"tasks":["answered","answered"]}', ())['valid']
