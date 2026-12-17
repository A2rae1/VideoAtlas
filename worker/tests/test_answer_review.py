import json
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from videoatlas.agent import Agent
from videoatlas.answer_review import ABSTENTION, passages, review_answer


@pytest.mark.parametrize('rounds,corrected', [(3, True), (3, False), (7, False)])
def test_claim_recovery_budget(rounds, corrected):
    lease = SimpleNamespace(ensure=lambda: None, event=lambda *_: None)
    agent = Agent(None, None, lease, {})
    evidence = row('x', text='耗时12秒')
    def draft(value):
        return {'content': json.dumps({'answer_type': 'grounded', 'answer': f'耗时{value}秒[1]。',
                                       'citations': [{'key': 'x', 'quote': evidence['text']}]})}
    state = {'mode': 'ASK', 'question': '耗时多久？', 'seen': {'x': evidence},
             'rounds': rounds, 'response': draft(2)}
    state.update(agent.verify(state))
    state.update(agent.recover(state))
    if rounds < 7:
        assert state['claim_repaired'] and not state['result']
        state.update(response=draft(12 if corrected else 2), rounds=rounds + 1)
        state.update(agent.verify(state))
        state.update(agent.recover(state))
    assert state['result']['answer_type'] == ('grounded' if corrected else 'insufficient')
    assert bool(state['result']['citations']) == corrected


def row(identity, start=0, **fields):
    return {
        "key": identity,
        "id": identity,
        "text": "原始语音" + identity,
        "asset_id": "a",
        "revision": 1,
        "index_key": "published",
        "source": "ASR",
        "start_ms": start,
        "end_ms": start + 1000,
    } | fields


def test_passages_keep_chronology_and_original_spans_without_crossing_boundaries():
    first, second = row("first"), row("second", 1000)
    separate = [
        row("gap", 6000),
        row("other", 1000, asset_id="b"),
        row("old", 1000, revision=2),
        row("unpublished", 1000, index_key="stale"),
        row("ocr", 1000, source="OCR"),
    ]
    windows = passages([second, *separate, first])
    assert [first, second] in windows
    assert all(len(window) == 1 for window in windows if any(item in separate for item in window))
    assert first["text"] == "原始语音first" and second["text"] == "原始语音second"
    assert max(len(window) for window in passages([row(str(i), i * 1000) for i in range(30)])) <= 6


@pytest.mark.parametrize("raw", ["invalid", '{"verdict":"accept"}', '{"verdict":"approve","reason":"ok"}'])
def test_malformed_review_cannot_certify_answer(raw):
    result = {"answer": "未找到", "answer_type": "insufficient", "citations": []}
    review = review_answer(SimpleNamespace(chat=lambda *_: {"content": raw}), "什么？", result)
    assert review["verdict"] == "repair" and not review["valid"]


def test_grounded_label_cannot_bypass_one_bounded_review_and_retrieval():
    calls = []
    model = SimpleNamespace(
        chat=lambda *_: (
            calls.append(1)
            or {"content": '{"verdict":"retrieve","reason":"正文只说没有依据，未回答讲者本人的经历"}'}
        )
    )
    agent = Agent(
        None, model, SimpleNamespace(ensure=lambda: None, event=lambda *_: None), {}, review_enabled=True
    )
    original = row("general", text="有些人可能准备半年")
    draft = {
        "answer": "现有片段只举了别人的例子[1]，不能确认讲者本人经历。",
        "answer_type": "grounded",
        "citations": [{"key": "general", "quote": original["text"]}],
    }
    recovered = row("self", text="我准备了两个月")
    agent.coverage_retry = lambda state: (state["seen"] | {"self": recovered}, True)
    state = {
        "mode": "ASK",
        "question": "讲者自己准备多久？",
        "rounds": 3,
        "seen": {"general": original},
        "response": {"content": json.dumps(draft)},
    }
    checked = state | agent.verify(state)
    checked |= agent.review(checked)
    update = agent.recover(checked)
    update["review_checked"] = checked["review_checked"]
    assert update["review_checked"] and update["coverage_checked"] and not update["result"]
    assert "self" in update["seen"] and len(calls) == 1
    # Persisted flags fence both the review and the recovery on subsequent reasoning.
    repaired = state | checked | update
    repaired["response"] = {
        "content": json.dumps(
            {
                "answer": "讲者准备了两个月[1]。",
                "answer_type": "grounded",
                "citations": [{"key": "self", "quote": recovered["text"]}],
            }
        )
    }
    final = agent.verify(repaired)
    assert final["result"] and len(calls) == 1


def test_explicit_interval_is_never_widened_by_reviewer():
    model = SimpleNamespace(chat=lambda *_: {"content": '{"verdict":"retrieve","reason":"缺少详情"}'})
    agent = Agent(
        None, model, SimpleNamespace(ensure=lambda: None, event=lambda *_: None), {}, review_enabled=True
    )
    agent.coverage_retry = lambda _: pytest.fail("Must not retrieve outside the requested interval")
    state = {
        "mode": "ASK",
        "question": "只根据00:01–00:03说明具体数量",
        "rounds": 2,
        "seen": {},
        "response": {
            "content": '{"answer":"现有片段未给出具体数量。","answer_type":"insufficient","citations":[]}'
        },
    }
    checked = state | agent.verify(state)
    checked |= agent.review(checked)
    update = agent.recover(checked)
    update["review_checked"] = checked["review_checked"]
    assert update["review_checked"] and not update["result"] and "coverage_checked" not in update


def test_selected_context_is_presented_in_time_order_not_stack_order():
    calls = []
    agent = Agent(
        None,
        SimpleNamespace(chat=lambda messages, *_, **__: calls.append(messages) or {}),
        SimpleNamespace(ensure=lambda: None),
        {},
    )
    a, b = row("before", 1000), row("after", 2000)
    agent.reason({"mode": "ASK", "question": "解释原因和结果", "seen": {a["key"]: a, b["key"]: b}})
    context = json.loads(calls[0][1]["content"])["retrieved"]
    assert [item["key"] for item in context] == ["before", "after"]


def test_resume_after_review_checkpoint_reuses_verdict_without_paid_replay(tmp_path):
    counts = {"answer": 0, "review": 0}
    source = row("s", text="缓存采用先更新数据库再删除缓存")

    def chat(messages, *_, **__):
        if "覆盖审查器" in messages[0]["content"]:
            counts["review"] += 1
            return {"content": '{"verdict":"accept","reason":""}'}
        counts["answer"] += 1
        return {
            "content": json.dumps(
                {
                    "answer": source["text"] + "[1]",
                    "answer_type": "grounded",
                    "citations": [{"key": "s", "quote": source["text"]}],
                }
            )
        }

    agent = Agent(
        None,
        SimpleNamespace(chat=chat),
        SimpleNamespace(ensure=lambda: None, event=lambda *_: None),
        {},
        review_enabled=True,
    )
    config = {"configurable": {"thread_id": "checkpoint-review-test"}}
    database = str(tmp_path / "review.sqlite3")
    with SqliteSaver.from_conn_string(database) as saver:
        graph = agent.build(saver)
        graph.invoke(
            {"mode": "ASK", "question": "如何更新缓存？", "seen": {"s": source}, "rounds": 0},
            config,
            interrupt_after=["review"],
        )
        snapshot = graph.get_state(config)
        assert snapshot.values["review_checked"] and snapshot.next == ("recover",)
    # Reopen persisted storage and use a fresh agent, as the native worker does.
    resumed = Agent(
        None,
        SimpleNamespace(chat=chat),
        SimpleNamespace(ensure=lambda: None, event=lambda *_: None),
        {},
        review_enabled=True,
    )
    with SqliteSaver.from_conn_string(database) as saver:
        graph = resumed.build(saver)
        assert graph.get_state(config).values['rounds'] == 1
        final = graph.invoke(None, config)
    assert final["result"]["answer_type"] == "grounded" and counts == {"answer": 1, "review": 1}


@pytest.mark.parametrize('fixed', [True, False])
def test_semantic_resume_and_scoped_repair(tmp_path, fixed):
    from videoatlas.claim_review import POLICY

    source = row('s', text='使用缓存降低延迟')
    extra = row('t', text='更新后删除缓存')
    searches, reviews, drafts = [], [], []
    sources = [{'id': 'a', 'revision': 1, 'kind': 'VIDEO'}]

    def search(owner, course, scope, question, limit):
        assert (owner, course, scope) == ('u', 'c', sources)
        searches.append((question, limit))
        return [extra] if limit == 6 else [source]

    def chat(messages, *args, **kwargs):
        if messages[0]['content'] == POLICY:
            reviews.append(1)
            complete = fixed and len(reviews) == 2
            return {'content': json.dumps({'claims': ['supported'] * (2 if complete else 1),
                    'tasks': ['answered', 'answered' if complete else 'missing']})}
        drafts.append(1)
        evidence = [source, extra] if fixed and len(drafts) == 2 else [source]
        return {'content': json.dumps({'answer_type': 'grounded',
            'answer': '。'.join(r['text'] + f'[{i}]' for i, r in enumerate(evidence, 1)),
            'citations': [{'key': r['key'], 'quote': r['text']} for r in evidence]})}

    def build(saver):
        agent = Agent(SimpleNamespace(search=search), SimpleNamespace(chat=chat),
                      SimpleNamespace(ensure=lambda: None, event=lambda *_: None),
                      {'owner': 'u', 'course': 'c', 'sources': sources})
        agent.semantic_enabled = True
        return agent.build(saver)

    config = {'configurable': {'thread_id': 'semantic-resume'}}
    db = str(tmp_path / 'semantic.sqlite3')
    with SqliteSaver.from_conn_string(db) as saver:
        graph = build(saver)
        graph.invoke({'mode': 'ASK', 'question': '为何缓存？如何更新？', 'rounds': 0, 'seen': {}},
                     config, interrupt_after=['assess_claims'])
        assert graph.get_state(config).next == ('resolve_claims',)
    with SqliteSaver.from_conn_string(db) as saver:
        final = build(saver).invoke(None, config)
    assert searches == [('为何缓存', 3), ('如何更新', 3), ('如何更新', 6)]
    assert len(reviews) == len(drafts) == final['rounds'] == 2
    assert final['result']['answer_type'] == ('grounded' if fixed else 'insufficient')
    assert len(final['result']['citations']) == (2 if fixed else 0)


def test_explicit_gap_triggers_recovery_even_with_grounded_label_and_no_paid_review():
    agent = Agent(None, None, SimpleNamespace(ensure=lambda: None, event=lambda *_: None), {})
    calls = []
    agent.coverage_retry = lambda state: calls.append(1) or (state.get("seen", {}), False)
    state = {
        "mode": "ASK",
        "question": "讲者自己准备多久？",
        "rounds": 3,
        "result": {
            "answer_type": "grounded",
            "answer": "当前检索到的片段未提供足够依据回答这个问题。",
            "citations": [],
        },
    }
    update = agent.recover(state)
    assert update["coverage_checked"] and len(calls) == 1
    assert update["result"]["answer_type"] == "insufficient" and update["result"]["citations"] == []


def test_abstention_normalizes_background_citations_and_keeps_original_draft_for_audit():
    events = []
    agent = Agent(
        None, None, SimpleNamespace(ensure=lambda: None, event=lambda *args: events.append(args)), {}
    )
    source = row("s", text="视频讨论键盘兼容性")
    draft = {
        "answer_type": "insufficient",
        "answer": "视频讨论键盘兼容性[1]，但是没有人物手臂的描述。",
        "citations": [{"key": "s", "quote": source["text"]}],
    }
    checked = agent.verify({"mode": "ASK", "seen": {"s": source}, "response": {"content": json.dumps(draft)}})
    assert checked["result"]["answer"] == ABSTENTION and not checked["result"]["citations"]
    assert events[0][1]["draft_answer"] == draft["answer"]


def test_abstention_normalization_does_not_bypass_foreign_evidence_validation():
    agent = Agent(None, None, SimpleNamespace(ensure=lambda: None, event=lambda *_: None), {})
    draft = {
        "answer_type": "insufficient",
        "answer": "没有证据[1]",
        "citations": [{"key": "foreign", "quote": "别人的数据"}],
    }
    checked = agent.verify({"mode": "ASK", "seen": {}, "response": {"content": json.dumps(draft)}})
    assert not checked["result"] and checked["error"]


def test_nonobject_answer_is_rejected_as_a_validation_error():
    agent = Agent(None, None, SimpleNamespace(ensure=lambda: None, event=lambda *_: None), {})
    checked = agent.verify({"mode": "ASK", "response": {"content": "[]"}})
    assert not checked["result"] and "object" in checked["error"]
