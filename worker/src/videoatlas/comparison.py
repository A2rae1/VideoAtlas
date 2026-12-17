"""Bounded source assignment for explicit multi-material comparisons."""

import json
import re
from collections import Counter

POLICY = (
    "针对明确的跨资料比较，把原问题按资料分成子问题。只使用给定source_id，每个资料恰好出现一次。"
    "保留用户限定的对象和术语；不能猜测材料内容、补充事实或回答。"
    "每个子问题要求可按原文独立回答，必要时保留原指代；不要把检索词扩展为新主题。"
    '只返回JSON对象 {"parts":[{"source_id":"给定ID","question":"原问题拆分项"}]}。'
)

KIND_HINTS = {
    "VIDEO": r"视频|\bvideo\b",
    "SUBTITLE": r"字幕|\b(?:caption|subtitle)s?\b",
    "PDF": r"课件|讲义|\bpdf\b",
}


def applies(question: str, sources: list[dict]) -> bool:
    if not 2 <= len(sources) <= 3 or not re.search(
        r"比较|对比|各自|分别(?:回答|说明|指出|引用|列出)|分开(?:回答|引用)|\bcompare\b", question, re.I
    ):
        return False
    query = question.casefold()
    names = [s.get("name", "").rsplit(".", 1)[0].casefold() for s in sources]
    kinds = Counter(s.get("kind") for s in sources)
    words = [set(re.findall(r"[a-z0-9]{4,}", name)) for name in names]
    word_use = Counter(word for unique in words for word in unique)
    for source, name, unique in zip(sources, names, words, strict=True):
        kind = source.get("kind")
        if name and names.count(name) == 1 and name in query:
            continue
        if kinds[kind] == 1 and kind in KIND_HINTS and re.search(KIND_HINTS[kind], query):
            continue
        if any(word_use[word] == 1 and re.search(rf"\b{re.escape(word)}\b", query) for word in unique):
            continue
        return False
    return True


def parse_plan(raw: str, sources: list[dict]) -> list[dict]:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
    parts = json.loads(raw)["parts"]
    if not isinstance(parts, list) or len(parts) != len(sources):
        raise ValueError("Comparison needs one part per source")
    allowed = {source["id"] for source in sources}
    plan = []
    for part in parts:
        if not isinstance(part, dict) or set(part) != {"source_id", "question"}:
            raise ValueError("Invalid comparison part")
        identity, question = part["source_id"], part["question"]
        if (
            not isinstance(identity, str)
            or identity not in allowed
            or not isinstance(question, str)
            or not 0 < len(question.strip()) <= 180
        ):
            raise ValueError("Invalid comparison source or question")
        allowed.remove(identity)
        plan.append({"source_id": identity, "question": question.strip()})
    return plan
