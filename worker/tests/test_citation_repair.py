import pytest

from videoatlas.evidence import diverse, resolve


def span(key, text, asset="a", revision=1):
    return {"key": key, "id": key, "text": text, "asset_id": asset, "revision": revision}


def test_typographic_quotes_are_replaced_with_actual_continuous_source_text():
    source = span("a", "更新数据时,先更新数据库,再删除缓存")
    row, quote = resolve({"key": "a", "quote": "更新数据时，先更新数据库，再删除缓存"}, {"a": source})
    assert row is source
    assert quote == "更新数据时,先更新数据库,再删除缓存"
    assert quote in source["text"]


def test_wrong_span_key_can_only_rebind_inside_same_retrieved_asset_revision():
    a = span("a", "今天介绍缓存")
    b = span("b", "先更新数据库，再删除缓存")
    row, quote = resolve({"key": "a", "quote": "先更新数据库"}, {"a": a, "b": b})
    assert row is b and quote in b["text"]
    for foreign in [span("b", b["text"], asset="other"), span("b", b["text"], revision=2)]:
        with pytest.raises(ValueError):
            resolve({"key": "a", "quote": "先更新数据库"}, {"a": a, "b": foreign})


def test_meaningful_characters_numbers_and_signs_cannot_be_repaired():
    for original, invented in [
        ("先不要删除缓存", "先要删除缓存"),
        ("阈值是-100", "阈值是100"),
        ("大小是3.14", "大小是314"),
    ]:
        with pytest.raises(ValueError):
            resolve({"key": "k", "quote": invented}, {"k": span("k", original)})


def test_diversity_preserves_relevance_order_within_each_source():
    rows = [span("a1", "x"), span("a2", "y"), span("b1", "z", "b"), span("a3", "w")]
    assert [row["key"] for row in diverse(rows, 3)] == ["a1", "b1", "a2"]
