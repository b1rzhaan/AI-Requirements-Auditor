"""Conservatively group equivalent claims without dropping source evidence."""
from dataclasses import dataclass
from decimal import Decimal
import re

from auditor.schemas import Evidence, Finding, FindingConsolidation, FindingContribution, FindingKind, Requirement


_RELATIONAL = {FindingKind.CONTRADICTION, FindingKind.API_INCONSISTENCY}
_QUALITY = {FindingKind.AMBIGUITY, FindingKind.INCOMPLETE, FindingKind.UNVERIFIABLE}
_TYPE_WORDS = {
    "int": "integer", "integer": "integer", "целое": "integer",
    "string": "string", "строка": "string", "строку": "string", "строки": "string",
    "number": "number", "decimal": "number", "число": "number",
    "boolean": "boolean", "bool": "boolean", "логическое": "boolean",
    "array": "array", "массив": "array", "object": "object", "объект": "object",
}
_FIELD = re.compile(r"\b(?:поле|поля|параметр|параметра|field|parameter)\s+[`'«\"]?([a-zа-яё_][a-zа-яё_0-9.-]*)", re.I)
_NUMBERS = re.compile(r"(?<!\w)[+-]?\d+(?:[.,]\d+)?(?!\w)")
_STATUS = re.compile(r"\b[1-5]\d{2}\b")
_METHODS = re.compile(r"\b(GET|HEAD|OPTIONS|TRACE|POST|PUT|PATCH|DELETE)\b", re.I)
_PATH = re.compile(r"(?<![\w./])/[a-zA-Z0-9][a-zA-Z0-9_./{}-]*")
_TIMING = re.compile(r"срок|врем[яе]|времен|задерж|быстр|оператив|длительност|latency|deadline|quick|\btime\b", re.I)
_MEASURE = re.compile(r"измер|количествен|метрик|не определ|не указан|провер|reasonable|quantif|measur|undefined", re.I)
_MUTATION = re.compile(r"измен|меня[ею]|сохран|запис|обнов|созда|удал|замен|writ|sav|creat|updat|mutat|delet", re.I)
_STOP = set("котор требо услов указа сформ доказ разны описа несог должн позво невоз рекоменд определ относ показы".split())
_ACTIONS = {
    "validation": re.compile(r"валид|провер[кия]|validat"),
    "payment": re.compile(r"оплат|платеж|payment"),
    "delivery": re.compile(r"достав|отправ|deliver|send"),
    "creation": re.compile(r"формирован|создани|generat|creat"),
    "storage": re.compile(r"хранен|сохран|persist|storag"),
    "response": re.compile(r"ответ|respons"),
}


@dataclass(frozen=True)
class Claim:
    facet: tuple[str, ...]
    terms: frozenset[str]
    numbers: frozenset[Decimal]
    fields: frozenset[str]
    paths: frozenset[str]
    actions: frozenset[str]


def _claim(item: Finding) -> Claim:
    text = item.explanation.casefold().replace("ё", "е")
    words = re.findall(r"[a-zа-я_]{4,}", text)
    terms = frozenset(word[:5] for word in words if word[:5] not in _STOP)
    codes = set(_STATUS.findall(text))
    fields = frozenset(field.rstrip(".") for field in _FIELD.findall(item.explanation))
    types = sorted({_TYPE_WORDS[word] for word in words if word in _TYPE_WORDS})
    methods = sorted(set(_METHODS.findall(text.upper())))
    core_method = [method for method in methods if method in {"GET", "HEAD", "OPTIONS", "TRACE"}]
    facet: tuple[str, ...] = ()
    if len(codes) == 2 and re.search(r"код|http|статус|status", text):
        facet = ("http_status", *sorted(codes))
    elif len(fields) == 1 and len(types) == 2:
        facet = ("field_type", *fields, *types)
    elif len(core_method) == 1 and _MUTATION.search(text):
        facet = ("method_effect", *core_method)
    elif item.kind in _QUALITY and _TIMING.search(text) and _MEASURE.search(text):
        facet = ("unmeasurable_timing",)
    numbers = frozenset(Decimal(w.replace(",", ".")) for w in _NUMBERS.findall(text))
    paths = frozenset(path.rstrip(".") for path in _PATH.findall(item.explanation))
    actions = frozenset(name for name, pattern in _ACTIONS.items() if pattern.search(text))
    return Claim(facet, terms, numbers, fields, paths, actions)


def _overlap(left: Evidence, right: Evidence) -> bool:
    if (left.document_sha256, left.block_id) != (right.document_sha256, right.block_id):
        return False
    size = min(left.end - left.start, right.end - right.start)
    overlap = min(left.end, right.end) - max(left.start, right.start)
    return size > 0 and overlap > 0 and overlap / size >= .72


def _aligned(left: Finding, right: Finding) -> set[tuple[str, str]]:
    return {(a.document_sha256, a.block_id) for a in left.evidence for b in right.evidence if _overlap(a, b)}


def _same_issue(
    left: Finding, right: Finding, a: Claim, b: Claim, source_ids: dict[str, str],
) -> str | None:
    if left.status != right.status:
        return None
    if any(x and y and x.isdisjoint(y) for x, y in ((a.fields, b.fields), (a.paths, b.paths))):
        return None
    left_ids, right_ids = set(left.requirement_ids), set(right.requirement_ids)
    left_sources = {source_ids[req] for req in left_ids if req in source_ids}
    right_sources = {source_ids[req] for req in right_ids if req in source_ids}
    if left_ids and right_ids and not (left_ids & right_ids or left_sources & right_sources):
        return None
    same_kind = left.kind == right.kind
    relational = left.kind in _RELATIONAL and right.kind in _RELATIONAL
    two_sided = bool({left.kind, right.kind} & _RELATIONAL)
    shared = _aligned(left, right)
    if len(shared) < (2 if two_sided else 1):
        return None
    compatible_facet = bool(a.facet and a.facet == b.facet)
    related_kinds = {left.kind, right.kind} <= _RELATIONAL | _QUALITY
    if compatible_facet and a.facet == ("unmeasurable_timing",) and a.actions and b.actions and a.actions.isdisjoint(b.actions):
        return None
    if compatible_facet and (same_kind or related_kinds):
        return "Совпали первопричина и пересекающиеся фрагменты источника."
    if a.facet and b.facet:
        return None
    if not (same_kind or relational) or (a.numbers and b.numbers and a.numbers != b.numbers):
        return None
    common = a.terms & b.terms
    similarity = len(common) / max(1, len(a.terms | b.terms))
    containment = len(common) / max(1, min(len(a.terms), len(b.terms)))
    if len(common) >= 3 and similarity >= (.34 if two_sided else .60) and containment >= .60:
        return "Совпали смысл объяснения и пересекающиеся фрагменты источника."
    return None


def _unique(values):
    return list(dict.fromkeys(values))


def _combine(items: list[Finding], reason: str) -> Finding:
    # Keep the local rule's wording when a model rediscovered the same defect.
    preferred = min(items, key=lambda item: ("rule_engine" not in item.detected_by, item.id))
    evidence = {(span.document_sha256, span.block_id, span.start, span.end): span
                for item in items for span in item.evidence}
    contributions = [FindingContribution(
        finding_id=item.id, kind=item.kind, status=item.status, detected_by=item.detected_by,
        requirement_ids=item.requirement_ids, explanation=item.explanation, verification_note=item.verification_note,
    ) for item in items]
    return preferred.model_copy(update={
        "evidence": sorted(evidence.values(), key=lambda span: (span.page or 0, span.line_start or 0,
                                                                 span.block_id, span.start, span.end)),
        "requirement_ids": _unique(value for item in items for value in item.requirement_ids),
        "scopes": _unique(value for item in items for value in item.scopes),
        "detected_by": _unique(value for item in items for value in item.detected_by),
        "blocked_activities": _unique(value for item in items for value in item.blocked_activities),
        "consolidation": FindingConsolidation(reason=reason, contributions=contributions),
    })


def consolidate_findings(findings: list[Finding], requirements: list[Requirement]) -> tuple[list[Finding], dict[str, str]]:
    """Return merged findings and an ID map for the other report sections."""
    source_ids = {item.id: item.source_id.casefold() for item in requirements if item.source_id}
    claims = {item.id: _claim(item) for item in findings}
    groups: list[tuple[list[Finding], list[str]]] = []
    for item in findings:
        for members, explanations in groups:
            reasons = [_same_issue(member, item, claims[member.id], claims[item.id], source_ids) for member in members]
            # All members must match. A third finding cannot bridge two separate defects.
            if all(reasons):
                members.append(item)
                explanations.extend(reason for reason in reasons if reason)
                break
        else:
            groups.append(([item], []))

    consolidated = []
    aliases = {}
    for members, explanations in groups:
        result = _combine(members, " ".join(_unique(explanations))) if len(members) > 1 else members[0]
        consolidated.append(result)
        aliases.update((member.id, result.id) for member in members)
    return consolidated, aliases
