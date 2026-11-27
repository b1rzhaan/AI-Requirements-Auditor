from collections import defaultdict
from difflib import SequenceMatcher
import re

from auditor.schemas import AuditReport, Requirement

from .facts import canonical
from .graph import analyze_impact, impact_paths


def _text(requirement: Requirement) -> str:
    return " ".join(canonical(e.quote) for e in requirement.evidence)


def _key(requirement: Requirement) -> tuple[str, str]:
    return canonical(requirement.source_id or ""), _text(requirement)


def _locator(requirement: Requirement) -> list[dict]:
    return [span.model_dump(mode="json") for span in requirement.evidence]


def _row(requirement: Requirement) -> dict:
    return {"id": requirement.id, "source_id": requirement.source_id,
            "summary": requirement.summary, "evidence": _locator(requirement)}


def compare_reports(current: AuditReport, previous: AuditReport | None) -> dict:
    """Keep exact and ambiguous version matches separate. Never align by generated IDs."""
    before = {requirement.id: requirement for requirement in previous.requirements} if previous else {}
    after = {requirement.id: requirement for requirement in current.requirements}
    old_index = defaultdict(list)
    new_index = defaultdict(list)
    for requirement in before.values():
        old_index[_key(requirement)].append(requirement.id)
    for requirement in after.values():
        new_index[_key(requirement)].append(requirement.id)

    matched = {}
    for key, ids in old_index.items():
        if len(ids) == 1 and len(new_index[key]) == 1:
            matched[ids[0]] = new_index[key][0]

    unmatched_old = {key: value for key, value in before.items() if key not in matched}
    unmatched_new = {key: value for key, value in after.items() if key not in matched.values()}
    candidate_by_old = defaultdict(list)
    candidate_by_new = defaultdict(list)
    for old_id, old in unmatched_old.items():
        for new_id, new in unmatched_new.items():
            if old.source_id or new.source_id:
                if not old.source_id or not new.source_id or canonical(old.source_id) != canonical(new.source_id):
                    continue
                same_id = True
            else:
                same_id = False
                if old.kind != new.kind or not old.evidence or not new.evidence:
                    continue
                old_scope = [canonical(heading) for heading in old.evidence[0].section[1:]]
                new_scope = [canonical(heading) for heading in new.evidence[0].section[1:]]
                if old_scope != new_scope:
                    continue
            old_text = re.sub(r"\s+", " ", _text(old))
            new_text = re.sub(r"\s+", " ", _text(new))
            similarity = SequenceMatcher(None, old_text, new_text, autojunk=False).ratio()
            if same_id or similarity >= 0.78:
                candidate_by_old[old_id].append(new_id)
                candidate_by_new[new_id].append(old_id)
    uncertain = []
    for old_id, candidates in candidate_by_old.items():
        if len(candidates) == 1 and len(candidate_by_new[candidates[0]]) == 1:
            matched[old_id] = candidates[0]
        else:
            uncertain.append({"previous_id": old_id, "candidate_ids": candidates,
                              "reason": "Возможны несколько соответствий. Требуется ручная сверка."})

    unchanged = []
    changed = []
    for old_id, new_id in matched.items():
        left, right = before[old_id], after[new_id]
        record = {"previous_id": old_id, "current_id": new_id, "source_id": right.source_id,
                  "before": _row(left), "after": _row(right)}
        if _text(left) == _text(right) and left.kind == right.kind:
            unchanged.append(record)
        else:
            changed.append(record)
    removed = [_row(value) for key, value in before.items() if key not in matched]
    added = [_row(value) for key, value in after.items() if key not in matched.values()]

    affected_seeds = [record["current_id"] for record in changed] + [record["id"] for record in added]
    previous_seeds = [record["previous_id"] for record in changed] + [record["id"] for record in removed]
    current_graph = getattr(current, "graph", None) or {}
    previous_graph = (getattr(previous, "graph", None) or {}) if previous else {}
    impact = {
        "current": analyze_impact(current_graph, affected_seeds),
        "previous": analyze_impact(previous_graph, previous_seeds),
        "paths": impact_paths(current_graph, affected_seeds),
        "previous_paths": impact_paths(previous_graph, previous_seeds),
    }
    resolved = []
    persisted = []
    fresh = []
    previous_findings = previous.findings if previous else []

    def key_for(finding, ids):
        return finding.kind, tuple(sorted(ids)), tuple(sorted(canonical(e.quote) for e in finding.evidence))

    current_keys = {key_for(finding, finding.requirement_ids): finding.id for finding in current.findings}
    paired_current = set()
    for finding in previous_findings:
        ids = [matched.get(identifier) for identifier in finding.requirement_ids]
        current_id = current_keys.get(key_for(finding, ids)) if all(ids) else None
        if current_id:
            paired_current.add(current_id)
            persisted.append({"previous_id": finding.id, "current_id": current_id})
        else:
            resolved.append(finding.id)
    fresh.extend(finding.id for finding in current.findings if finding.id not in paired_current)
    return {
        "status": "compared" if previous else "initial",
        "previous_run_id": previous.run_id if previous else None,
        "current_run_id": current.run_id,
        "source_changed": bool(previous and previous.document_sha256 != current.document_sha256),
        "added": added, "removed": removed, "changed": changed, "unchanged": unchanged,
        "uncertain": uncertain,
        "impact": impact,
        "finding_changes": {"absent_in_new_run": resolved, "new": fresh, "persisted": persisted},
    }
