"""Deterministic selection from already scoped memory and timeline events."""
import json
import re
from typing import NamedTuple


def _terms(text):
    """Match words and adjacent Han characters inside unsegmented sentences."""
    terms = set()
    for word in re.findall(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", text.casefold()):
        if len(word) > 1 and "\u3400" <= word[0] <= "\u9fff":
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
        else:
            terms.add(word)
    return terms


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


class _Candidate(NamedTuple):
    scope: str
    entry: dict
    score: int
    size: int


def _balanced(ranked, budget):
    # Prefer the highest ranked affordable pair. Unmatched entries should
    # never displace matches just to fill both scopes.
    pool = [c for c in ranked if c.score] or ranked
    for i, first in enumerate(pool):
        for other in pool[i + 1:]:
            if first.scope != other.scope and first.size + other.size <= budget:
                rest = [c for c in ranked if c is not first and c is not other]
                return [first, other, *rest]
    return ranked


def select_memory(group, project, query, *, limit=3000) -> dict:
    """Rank whole records and charge for the exact compact JSON snapshot."""
    result = {"group": [], "project": []}
    remaining = limit - _size(result)
    terms = _terms(query) if type(query) is str else set()
    ranked = []
    for scope, rows in (("group", group), ("project", project)):
        if type(rows) not in (list, tuple):
            continue
        for row in rows:
            if type(row) is not dict or type(row.get("revision")) is not int:
                continue
            if not all(type(row.get(k)) is str and row[k].strip()
                       for k in ("key", "text", "author")):
                continue
            entry = {k: row[k] for k in ("key", "text", "author", "revision")}
            size = _size(entry)
            if size > remaining:
                continue
            score = 2 * len(terms & _terms(entry["key"])) + len(terms & _terms(entry["text"]))
            ranked.append(_Candidate(scope, entry, score, size))

    ranked.sort(key=lambda c: (-c.score, -c.entry["revision"], c.scope))
    for candidate in _balanced(ranked, remaining):
        selected = result[candidate.scope]
        cost = candidate.size + bool(selected)  # Comma between entries in the same list.
        if cost <= remaining:
            selected.append(candidate.entry)
            remaining -= cost
    return result


_OMISSION = "\n…[中间已省略]…\n"
_OLDER_TEXT_LIMIT = 1024


def select_history(timeline, *, limit=14000, max_messages=30) -> list[dict]:
    """Choose trigger, task messages, then public history. Return in timeline order."""
    rows = [(i, e.get("current_task") is True, e["agent"], e["text"])
            for i, e in enumerate(timeline)
            if type(e) is dict and e.get("type") == "message"
            and type(e.get("agent")) is str and type(e.get("text")) is str]
    if not rows or max_messages <= 0:
        return []
    trigger = rows[-1][0]
    rows.sort(key=lambda r: (r[0] == trigger, r[1], r[0]), reverse=True)
    selected = {}
    seen = set()
    for index, current, sender, text in rows:
        if len(selected) >= max_messages:
            break
        if not current and (sender, text) in seen:
            continue
        seen.add((sender, text))
        room = min(_OLDER_TEXT_LIMIT, limit - len(sender))
        if index != trigger and len(text) > room:
            keep = room - len(_OMISSION)
            if keep < 2:
                continue
            head = keep // 2
            text = text[:head] + _OMISSION + text[-(keep - head):]
        selected[index] = {"sender": sender, "text": text}
        limit -= len(sender) + len(text)
    return [selected[i] for i in sorted(selected)]
