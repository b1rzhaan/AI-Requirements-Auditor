import json
import subprocess
from collections import Counter
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import monotonic
from typing import Literal
from uuid import uuid4

from auditor import prompts
from auditor.errors import InputError
from auditor.evidence import SourceIndex, extract_requirements, merge_findings, validate_finding
from auditor.policy import authorize_external
from auditor.provider import Provider
from auditor.schemas import (
    ITEM_CRITERIA,
    SET_CRITERIA,
    Activity,
    Assessment,
    AuditReport,
    Classification,
    Coverage,
    Criterion,
    CriterionStatus,
    Document,
    Extraction,
    Finding,
    FindingDraft,
    FindingKind,
    ItemAssessment,
    ItemReview,
    ModelCall,
    Question,
    QuestionDraft,
    Readiness,
    Requirement,
    SetReview,
    Severity,
    SourceBlock,
)

_FINDING_CRITERIA = {
    FindingKind.AMBIGUITY: {Criterion.CLARITY},
    FindingKind.CONTRADICTION: {Criterion.CONSISTENCY},
    FindingKind.UNVERIFIABLE: {Criterion.VERIFIABILITY},
    FindingKind.INCOMPLETE: {Criterion.COMPLETENESS, Criterion.COVERAGE},
    FindingKind.MISSING_BUSINESS_RULE: {Criterion.COVERAGE},
    FindingKind.UNNECESSARY_CONSTRAINT: {Criterion.CONSTRAINTS},
    FindingKind.API_INCONSISTENCY: {Criterion.API_ALIGNMENT, Criterion.CONSISTENCY},
    FindingKind.COMPOUND_REQUIREMENT: {Criterion.ATOMICITY},
    FindingKind.INFEASIBLE: {Criterion.FEASIBILITY},
    FindingKind.UNNECESSARY_REQUIREMENT: {Criterion.NECESSITY},
}


def _agent_version() -> str:
    try:
        package_version = "v" + version("ai-requirements-auditor")
    except PackageNotFoundError:
        package_version = "v0.1.0"
    repository = Path(__file__).resolve().parents[2]
    if not (repository / ".git").exists():
        return package_version
    try:
        def git(*args: str) -> str:
            return subprocess.check_output(
                ["git", "-C", str(repository), *args],
                stderr=subprocess.DEVNULL, text=True, timeout=3,
            ).strip()

        revision = git("rev-parse", "HEAD")
        dirty = git("status", "--porcelain", "--", "src", "pyproject.toml")
        return f"{package_version} · {revision}" + (" (локальные изменения)" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        return package_version


def _block_payload(block: SourceBlock) -> dict:
    section = [title[:120] for title in block.section[-3:]]
    payload = {"id": block.id, "kind": block.kind, "section": section, "text": block.text}
    if block.table_id is not None:
        payload["table"] = {
            "id": block.table_id, "row": block.table_row, "column": block.table_column,
        }
    return payload


def _requirement_payload(requirement: Requirement, include_quotes: bool) -> dict:
    result = {
        "id": requirement.id, "source_id": requirement.source_id,
        "kind": requirement.kind, "summary": requirement.summary,
        "block_ids": list(dict.fromkeys(span.block_id for span in requirement.evidence)),
    }
    if include_quotes:
        result["evidence"] = [{"block_id": span.block_id, "quote": span.quote}
                              for span in requirement.evidence]
    return result


def _block_batches(blocks: list[SourceBlock]):
    batch: list[SourceBlock] = []
    size = 0
    for block in blocks:
        cost = len(block.text) + sum(min(len(title), 120) for title in block.section[-3:]) + 70
        if batch and (size + cost > 16_000 or len(batch) == 90):
            yield batch
            batch = []
            size = 0
        batch.append(block)
        size += cost
    if batch:
        yield batch


def _within_refs(
    drafts: list[FindingDraft], requirement_ids: set[str], block_ids: set[str],
) -> list[FindingDraft]:
    return [
        draft for draft in drafts
        if set(draft.requirement_ids) <= requirement_ids
        and all(ref.block_id in block_ids for ref in draft.evidence)
    ]


def _assess(
    supplied: list[Assessment], expected: tuple[Criterion, ...],
    confirmed_criteria: set[Criterion],
) -> list[Assessment]:
    counts = Counter(item.criterion for item in supplied)
    by_criterion = {item.criterion: item for item in supplied}
    result = []
    for criterion in expected:
        assessment = by_criterion.get(criterion)
        if assessment is None or counts[criterion] != 1 or not assessment.explanation.strip():
            result.append(Assessment(
                criterion=criterion, status=CriterionStatus.NOT_CHECKED,
                explanation="Модель не вернула однозначную оценку с объяснением.",
            ))
        elif assessment.status == CriterionStatus.FAIL and criterion not in confirmed_criteria:
            result.append(Assessment(
                criterion=criterion, status=CriterionStatus.UNCERTAIN,
                explanation="Модель указала на проблему. Достаточное доказательство не подтверждено.",
            ))
        elif criterion in confirmed_criteria:
            result.append(Assessment(
                criterion=criterion, status=CriterionStatus.FAIL,
                explanation="Подтверждённое замечание по критерию приведено в списке нарушений.",
            ))
        else:
            result.append(assessment)
    return result


def _confirmed_criteria(findings: list[Finding], scope: str, identifier: str | None = None):
    return {
        criterion
        for finding in findings
        if finding.status == "confirmed" and scope in finding.scopes
        and (identifier is None or identifier in finding.requirement_ids)
        for criterion in _FINDING_CRITERIA[finding.kind]
    }


def _validate_questions(
    drafts: list[QuestionDraft], sources: SourceIndex, requirement_ids: set[str],
) -> tuple[list[Question], int]:
    questions = []
    discarded = 0
    seen = set()
    for draft in drafts:
        evidence, matched = sources.verify(draft.evidence)
        question, impact = draft.question.strip(), draft.impact.strip()
        if (not matched or not evidence or not question or not impact
                or not set(draft.requirement_ids) <= requirement_ids):
            discarded += 1
            continue
        key = " ".join(question.casefold().rstrip("?").split())
        if key not in seen:
            seen.add(key)
            questions.append(Question(
                question=question, impact=impact,
                requirement_ids=list(dict.fromkeys(draft.requirement_ids)),
                evidence=evidence,
            ))
    return questions, discarded


def _readiness(findings: list[Finding], partial: bool) -> list[Readiness]:
    results = []
    for activity in Activity:
        blockers = [
            finding.id for finding in findings
            if finding.status == "confirmed" and activity in finding.blocked_activities
            and finding.severity in {Severity.CRITICAL, Severity.HIGH}
        ]
        risks = [
            finding.id for finding in findings
            if finding.status == "review_required" and finding.severity == Severity.CRITICAL
            and (not finding.blocked_activities or activity in finding.blocked_activities)
        ]
        if blockers:
            results.append(Readiness(
                activity=activity, status="blocked", finding_ids=blockers,
                explanation="Сначала устранить перечисленные блокеры и повторить аудит.",
            ))
        elif partial or risks:
            results.append(Readiness(
                activity=activity, status="insufficient_evidence", finding_ids=risks,
                explanation="Покрытие или разрешение критичных вопросов пока недостаточно.",
            ))
        else:
            results.append(Readiness(
                activity=activity, status="ready", finding_ids=[],
                explanation="Можно начинать в пределах проверенной области, учитывая замечания и риски.",
            ))
    return results


def run_audit(
    document: Document, provider: Provider, classification: Classification | None = None, *, progress=None,
) -> AuditReport:
    """Coordinate extracted facts, item review, set review and local evidence verification."""
    classification = authorize_external(document, classification)
    started_at, started = datetime.now().astimezone(), monotonic()
    agent_version = _agent_version()
    sources = SourceIndex(document)
    calls: list[ModelCall] = []

    def announce(agent, status, percent, detail):
        if progress:
            progress({"agent": agent, "status": status, "progress": percent, "detail": detail})

    def call(stage, instructions, data, model_schema):
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        result, details = provider.request(stage, instructions, payload, model_schema)
        calls.append(details)
        return result

    announce("document", "running", 10, "Извлечение требований")
    drafts = []
    uncertain_blocks: set[str] = set()
    discarded_requirements = 0
    for blocks in _block_batches(document.blocks):
        result = call("извлечение требований", prompts.EXTRACT, {
            "blocks": [_block_payload(block) for block in blocks],
        }, Extraction)
        submitted_ids = {block.id for block in blocks}
        uncertain_blocks.update(submitted_ids.intersection(result.uncertain_block_ids))
        for draft in result.requirements:
            if all(ref.block_id in submitted_ids for ref in draft.evidence):
                drafts.append(draft)
            else:
                discarded_requirements += 1
    requirements, invalid_requirements = extract_requirements(drafts, sources)
    discarded_requirements += invalid_requirements
    covered = {span.block_id for requirement in requirements for span in requirement.evidence}
    fallback_drafts = list(sources.numbered_fallbacks(covered))
    if fallback_drafts:
        requirements, _ = extract_requirements([*drafts, *fallback_drafts], sources)
        uncertain_blocks.difference_update(draft.evidence[0].block_id for draft in fallback_drafts)
    if not requirements:
        raise InputError("Модель не выделила требований с проверяемыми цитатами.")
    announce("document", "completed", 26, f"Извлечено требований: {len(requirements)}")

    requirements_by_id = {requirement.id: requirement for requirement in requirements}
    findings: list[Finding] = []
    all_item_assessments: list[ItemAssessment] = []
    discarded_findings = 0

    def collect(candidates: list[FindingDraft], scope: Literal["item", "set"], ids, blocks):
        nonlocal discarded_findings
        allowed = _within_refs(candidates, ids, blocks)
        discarded_findings += len(candidates) - len(allowed)
        for draft in allowed:
            if scope == "item" and draft.kind in {
                FindingKind.CONTRADICTION, FindingKind.API_INCONSISTENCY, FindingKind.INCOMPLETE,
            }:
                # A neighbourhood-only pass cannot establish a cross-document absence or conflict.
                draft = draft.model_copy(update={"verdict": "potential"})
            finding = validate_finding(draft, scope, sources, requirements_by_id)
            if finding is None:
                discarded_findings += 1
            else:
                findings.append(finding.model_copy(update={"detected_by": ["quality" if scope == "item" else "contradiction"]}))

    announce("quality", "running", 32, "Индивидуальная проверка")
    for start in range(0, len(requirements), 10):
        batch = requirements[start:start + 10]
        ids = {req.id for req in batch}
        positions = {
            neighbor
            for req in batch for span in req.evidence
            for neighbor in range(max(0, sources.order[span.block_id] - 1),
                                  min(len(document.blocks), sources.order[span.block_id] + 2))
        }
        blocks = [document.blocks[index] for index in sorted(positions)]
        result = call("индивидуальная проверка", prompts.REVIEW_ITEMS, {
            "requirements": [_requirement_payload(req, include_quotes=True) for req in batch],
            "blocks": [_block_payload(block) for block in blocks],
        }, ItemReview)
        all_item_assessments.extend(item for item in result.assessments if item.requirement_id in ids)
        collect(result.findings, "item", ids, {block.id for block in blocks})

    announce("quality", "completed", 56, "Индивидуальная проверка завершена")
    announce("contradiction", "running", 60, "Сопоставление разделов")
    set_result = call("проверка всего документа", prompts.REVIEW_SET, {
        "requirements": [_requirement_payload(req, include_quotes=False) for req in requirements],
        "blocks": [_block_payload(block) for block in document.blocks],
        "extraction_uncertainties": sorted(uncertain_blocks),
        "unreadable_pages": document.unreadable_pages,
    }, SetReview)
    all_ids = set(requirements_by_id)
    collect(set_result.findings, "set", all_ids, set(sources.blocks))
    findings = merge_findings(findings)
    announce("contradiction", "completed", 82, "Проверка документа завершена")

    counts = Counter(item.requirement_id for item in all_item_assessments)
    by_id = {item.requirement_id: item.criteria for item in all_item_assessments}
    item_assessments = [
        ItemAssessment(requirement_id=req.id, criteria=_assess(
            by_id.get(req.id, []) if counts[req.id] == 1 else [], ITEM_CRITERIA,
            _confirmed_criteria(findings, "item", req.id),
        )) for req in requirements
    ]
    set_assessments = _assess(
        set_result.assessments, SET_CRITERIA, _confirmed_criteria(findings, "set"),
    )
    questions, discarded_questions = _validate_questions(set_result.questions, sources, all_ids)
    assessed = sum(
        all(assessment.status != CriterionStatus.NOT_CHECKED for assessment in item.criteria)
        for item in item_assessments
    )
    set_complete = all(item.status != CriterionStatus.NOT_CHECKED for item in set_assessments)
    partial = bool(
        document.unreadable_pages or uncertain_blocks or discarded_requirements
        or discarded_findings or assessed != len(requirements) or not set_complete
    )
    limitations = [
        "Использована проектная рубрика статического ревью. Нормативные тексты ISO/IEEE "
        "и внутренние правила банка не проверялись.",
        "Профиль core использует одну модель. Код проверяет буквальное совпадение цитат, "
        "а семантическая оценка опирается на вывод модели.",
        "Число выделенных требований не является оценкой полноты относительно внешнего эталона.",
    ]
    if document.unreadable_pages:
        limitations.append("PDF-страницы без пригодного текстового слоя исключены. OCR не выполнялся.")
    if partial:
        limitations.append("Покрытие частичное. Проверьте карту охвата и открытые вопросы.")
    if fallback_drafts:
        limitations.append(f"Из исходных нумерованных пунктов восстановлено требований: {len(fallback_drafts)}.")
    announce("evidence", "completed", 96, "Цитаты сверены с исходником")
    return AuditReport(
        run_id=uuid4().hex, status="partial" if partial else "completed",
        started_at=started_at, agent_version=agent_version, configured_model=provider.model,
        model_calls=calls, duration_seconds=round(monotonic() - started, 3),
        classification=classification, document_name=document.name, document_sha256=document.sha256,
        document_format=document.format, parser=document.parser, requirements=requirements,
        item_assessments=item_assessments, set_assessments=set_assessments, findings=findings,
        questions=questions, readiness=_readiness(findings, partial),
        coverage=Coverage(
            block_count=len(document.blocks), submitted_blocks=len(document.blocks),
            uncertain_block_ids=sorted(uncertain_blocks), requirement_count=len(requirements),
            assessed_requirements=assessed, set_review_complete=set_complete,
            unreadable_pages=document.unreadable_pages, discarded_requirements=discarded_requirements,
            discarded_findings=discarded_findings, discarded_questions=discarded_questions,
        ),
        limitations=limitations,
    )
