"""Source diversity and conservative quote location repair."""

from collections import OrderedDict


def diverse(rows, limit):
    groups = OrderedDict()
    for row in rows:
        groups.setdefault(row["asset_id"], []).append(row)
    result = []
    while groups and len(result) < limit:
        for key in list(groups):
            result.append(groups[key].pop(0))
            if not groups[key]:
                del groups[key]
            if len(result) >= limit:
                break
    return result


def normalized(value):
    # Preserve arithmetic signs, identifiers and punctuation semantics. Only
    # typography variants and layout whitespace are normalized, never words.
    aliases = str.maketrans(
        {
            "，": ",",
            "；": ";",
            "：": ":",
            "。": ".",
            "（": "(",
            "）": ")",
            "“": '"',
            "”": '"',
            "‘": "'",
            "’": "'",
        }
    )
    characters = []
    positions = []
    for i, char in enumerate(value):
        if char.isspace():
            continue
        characters.append(char.translate(aliases))
        positions.append(i)
    return "".join(characters), positions


def excerpt(text, quote):
    if quote in text:
        return quote
    target, _ = normalized(quote)
    source, positions = normalized(text)
    if len(target) < 4:
        return None
    start = source.find(target)
    if start < 0:
        return None
    raw = text[positions[start] : positions[start + len(target) - 1] + 1]
    return raw if len(raw) <= 120 else None


def resolve(citation, seen):
    span = seen.get(citation.get("key"))
    quote = citation.get("quote", "")
    if span is None or not isinstance(quote, str) or not quote.strip() or len(quote) > 120:
        raise ValueError("Citation needs a retrieved key and a nonempty quote of at most 120 characters")
    candidates = [span] + [
        row
        for row in seen.values()
        if row["key"] != span["key"]
        and row.get("asset_id") == span.get("asset_id")
        and row.get("revision") == span.get("revision")
    ]
    for candidate in candidates:
        raw = excerpt(candidate["text"], quote)
        if raw is not None:
            return candidate, raw
    raise ValueError(
        "Citation must copy the original text exactly. For key "
        + str(citation["key"])
        + " use an actual continuous excerpt from: "
        + span["text"][:220]
    )
