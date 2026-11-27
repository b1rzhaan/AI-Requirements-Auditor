import re
from collections.abc import Iterable

from auditor.schemas import (
    Activity,
    Document,
    Evidence,
    Finding,
    FindingDraft,
    FindingKind,
    QuoteRef,
    Requirement,
    RequirementDraft,
    RequirementKind,
    Severity,
)

_PREFIX = re.compile(
    r"^\s*(?:[-*+•–—]\s+|\d+[.)]\s+)?\**"
    r"(?P<id>[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9]{0,15}[-_.–]\d+(?:[.-]\d+)*)"
    r"(?=[\s.):*\]]|$)"
)
_LINE_ENDING = re.compile(r"\r\n|\n|\r")
_SEVERITY_ORDER = {level: index for index, level in enumerate(Severity)}
_PAIR_KINDS = {FindingKind.CONTRADICTION, FindingKind.API_INCONSISTENCY}


class SourceIndex:
    def __init__(self, document: Document):
        self.sha256 = document.sha256
        self.blocks = {block.id: block for block in document.blocks}
        self._ordered_blocks = tuple(document.blocks)
        self.order = {block.id: index for index, block in enumerate(document.blocks)}
        self._locations: dict[tuple[str, str], Evidence | None] = {}

    def locate(self, reference: QuoteRef) -> Evidence | None:
        key = (reference.block_id, reference.quote)
        if key not in self._locations:
            self._locations[key] = self._locate(reference)
        return self._locations[key]

    def _locate(self, reference: QuoteRef) -> Evidence | None:
        block = self.blocks.get(reference.block_id)
        quote = reference.quote
        if block is None or not quote.strip():
            return None
        start = block.text.find(quote)
        if start == -1 or block.text.find(quote, start + 1) != -1:
            return None
        end = start + len(quote)
        first, last = None, None
        if block.line_start is not None:
            first = block.line_start + len(_LINE_ENDING.findall(block.text[:start]))
            last = first + len(_LINE_ENDING.findall(quote.rstrip("\r\n")))
        return Evidence(
            document_sha256=self.sha256, block_id=block.id, quote=block.text[start:end],
            start=start, end=end, section=block.section, line_start=first,
            line_end=last, page=block.page, bbox=block.bbox,
        )

    def verify(self, references: Iterable[QuoteRef]) -> tuple[list[Evidence], bool]:
        evidence: dict[tuple[str, int, int], Evidence] = {}
        all_matched = True
        for reference in references:
            match = self.locate(reference)
            if match is None:
                all_matched = False
            else:
                evidence[(match.block_id, match.start, match.end)] = match
        return list(evidence.values()), all_matched

    def requirement_source_id(self, claimed: str | None, evidence: list[Evidence]) -> str | None:
        if claimed:
            claimed = claimed.strip()
            if 0 < len(claimed) <= 60:
                marker = re.compile(r"(?<![\w-])" + re.escape(claimed) + r"(?![\w-])")
                # Preserve only IDs that are visible in the cited source blocks.
                if any(
                    marker.search(self.blocks[span.block_id].text)
                    or any(marker.search(title) for title in span.section)
                    for span in evidence
                ):
                    return claimed
        for span in evidence:
            match = _PREFIX.match(self.blocks[span.block_id].text)
            if match:
                return match["id"]
            if span.section and (match := _PREFIX.match(span.section[-1])):
                return match["id"]
        return None

    def numbered_fallbacks(self, covered: set[str]) -> Iterable[RequirementDraft]:
        for block in self.blocks.values():
            if block.id in covered or block.kind != "list" or not (marker := _PREFIX.match(block.text)):
                continue
            summary = block.text[marker.end():].lstrip("*.)]:–— \t")
            if len(re.findall(r"\w+", summary)) >= 3:
                yield RequirementDraft(
                    source_id=marker["id"], kind=RequirementKind.OTHER, summary=summary,
                    evidence=[QuoteRef(block_id=block.id, quote=block.text)],
                )

    def supporting_context(self, span: Evidence) -> str:
        block = self.blocks[span.block_id]
        left = max(0, span.start - 240)
        right = min(len(block.text), span.end + 240)
        adjacent = [block.text[left:right]]
        following = self.order[span.block_id] + 1
        if right == len(block.text) and following < len(self.blocks):
            neighbor = self._ordered_blocks[following]
            if neighbor.section == block.section and neighbor.kind != "code":
                adjacent.append(neighbor.text[:240])
        return "\n".join(adjacent)


def extract_requirements(
    drafts: list[RequirementDraft], sources: SourceIndex,
) -> tuple[list[Requirement], int]:
    candidates = []
    discarded = 0
    seen = set()
    for draft in drafts:
        evidence, matched = sources.verify(draft.evidence)
        summary = draft.summary.strip()
        if not matched or not evidence or not summary:
            discarded += 1
            continue
        evidence.sort(key=lambda e: (sources.order[e.block_id], e.start, e.end))
        key = (tuple((e.block_id, e.start, e.end) for e in evidence), " ".join(summary.casefold().split()))
        if key in seen:
            continue
        seen.add(key)
        candidates.append((draft, evidence, summary))
    candidates.sort(key=lambda item: (sources.order[item[1][0].block_id], item[1][0].start))
    requirements = [
        Requirement(
            id=f"R{number:03}", source_id=sources.requirement_source_id(draft.source_id, evidence),
            kind=draft.kind, summary=summary, evidence=evidence,
        )
        for number, (draft, evidence, summary) in enumerate(candidates, 1)
    ]
    return requirements, discarded


def _overlaps(left: Evidence, right: Evidence) -> bool:
    return left.block_id == right.block_id and left.start < right.end and right.start < left.end


def _two_sides(evidence: list[Evidence]) -> bool:
    substantial = [span for span in evidence if len(re.findall(r"\w+", span.quote)) >= 2]
    return any(
        not _overlaps(first, second) and first.quote.strip() != second.quote.strip()
        for index, first in enumerate(substantial)
        for second in substantial[index + 1:]
    )


def validate_finding(
    draft: FindingDraft,
    scope: str,
    sources: SourceIndex,
    requirements: dict[str, Requirement],
) -> Finding | None:
    evidence, matched = sources.verify(draft.evidence)
    if not evidence or not draft.explanation.strip():
        return None
    requested = list(dict.fromkeys(draft.requirement_ids))
    grounded = [
        identifier for identifier in requested
        if identifier in requirements and any(
            _overlaps(anchor, span)
            for anchor in requirements[identifier].evidence for span in evidence
        )
    ]
    condition = draft.conflict_condition.strip()
    recommendation = draft.recommendation.strip()
    note = "Цитаты проверены программно, интерпретация получена от основной модели."
    if not matched:
        note = "Часть цитат не найдена дословно или неоднозначна."
    elif not grounded or grounded != requested:
        note = "Доказательства не покрывают все указанные ID требований."
    elif draft.kind in _PAIR_KINDS and (not _two_sides(evidence) or not condition):
        note = "Для сопоставления нужны две независимые опоры и общие условия."
    elif draft.kind == FindingKind.COMPOUND_REQUIREMENT and not _two_sides(evidence):
        note = "Для оценки атомарности нужны отдельные цитаты каждого предполагаемого обязательства."
    elif draft.kind == FindingKind.MISSING_BUSINESS_RULE or draft.verdict == "potential":
        note = "В пределах проверенного контекста требуется уточнение."
    elif not recommendation:
        note = "Нужна предметная рекомендация по указанному дефекту."
    else:
        blocked = list(dict.fromkeys(draft.blocked_activities))
        if draft.severity == Severity.CRITICAL and not blocked:
            blocked = list(Activity)
        return Finding(
            id="", scopes=[scope], status="confirmed", kind=draft.kind, severity=draft.severity,
            requirement_ids=grounded, evidence=evidence, explanation=draft.explanation.strip(),
            recommendation=recommendation, conflict_condition=condition,
            blocked_activities=blocked, verification_note=note,
        )
    return Finding(
        id="", scopes=[scope], status="review_required", kind=draft.kind, severity=draft.severity,
        requirement_ids=grounded, evidence=evidence, explanation=draft.explanation.strip(),
        recommendation=recommendation, conflict_condition=condition,
        blocked_activities=list(dict.fromkeys(draft.blocked_activities)), verification_note=note,
    )


def merge_findings(findings: list[Finding], *, rule_notes: Iterable[str] = ()) -> list[Finding]:
    rule_notes = set(rule_notes)

    def anchor(finding):
        spans = tuple(sorted((e.block_id, e.start, e.end) for e in finding.evidence))
        # Two reports of the same mismatch can differ in API taxonomy or attached IDs.
        if finding.kind in _PAIR_KINDS and len({span[0] for span in spans}) >= 2:
            return ("conflict", spans)
        return (
            finding.kind, tuple(sorted(finding.requirement_ids)), spans,
        )

    def condition(finding):
        return " ".join(finding.conflict_condition.casefold().split())

    rule_conditions: dict[tuple, set[str]] = {}
    for finding in findings:
        if finding.verification_note in rule_notes and finding.status == "confirmed":
            rule_conditions.setdefault(anchor(finding), set()).add(condition(finding))

    by_key: dict[tuple, Finding] = {}
    for finding in findings:
        scope_key = anchor(finding)
        rule_matches = rule_conditions.get(scope_key, ())
        # Only merge with a unique confirmed rule citing exactly the same anchors.
        if len(rule_matches) == 1:
            context = next(iter(rule_matches))
        else:
            context = "" if scope_key[0] == "conflict" and not rule_matches else condition(finding)
        key = (scope_key, context)
        old = by_key.get(key)
        if old is not None:
            preferred = min(
                (old, finding), key=lambda f: (
                    f.verification_note not in rule_notes, f.status != "confirmed", _SEVERITY_ORDER[f.severity],
                ),
            )
            finding = preferred.model_copy(update={
                "scopes": list(dict.fromkeys([*old.scopes, *finding.scopes])),
                "detected_by": list(dict.fromkeys([*old.detected_by, *finding.detected_by])),
            })
        by_key[key] = finding

    ordered = sorted(
        by_key.values(),
        key=lambda finding: (_SEVERITY_ORDER[finding.severity], finding.status != "confirmed"),
    )
    return [value.model_copy(update={"id": f"F{index:03}"}) for index, value in enumerate(ordered, 1)]
