from types import SimpleNamespace

import pytest

from videoatlas.agent import Agent


def test_plan_scoped_and_bounded():
    calls = []
    sources = [{'id': 'a', 'revision': 3}]

    def search(owner, course, scope, query, limit):
        assert (owner, course, scope, limit) == ('u', 'c', sources, 3)
        calls.append(query)
        return [{'key': query}] if len(calls) == 1 else []

    lease = SimpleNamespace(ensure=lambda: None, event=lambda *_: None)
    agent = Agent(SimpleNamespace(search=search), None, lease,
                  {'owner': 'u', 'course': 'c', 'sources': sources})
    update = agent.plan_tasks({'question': '如何恢复？如何恢复？为什么失败？', 'mode': 'ASK'})
    assert calls == ['如何恢复', '为什么失败']
    assert update['task_plan'][1]['candidates'] == []
    assert list(update['seen']) == ['如何恢复']


@pytest.mark.parametrize('question', ['为什么？', '截图是什么？为什么？', '一？二？三？四？五？'])
def test_no_unscoped_fanout(question):
    assert not Agent(None, None, None, {}).plan_tasks({'question': question, 'mode': 'ASK'})
