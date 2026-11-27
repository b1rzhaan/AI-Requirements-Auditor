import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from time import monotonic
from typing import Literal
from uuid import uuid4

from auditor import prompts
from auditor.consolidation import consolidate_findings
from auditor.errors import ProviderError
from auditor.evidence import SourceIndex, merge_findings, validate_finding
from auditor.intelligence import analyze_rules, build_graph, compare_reports, knowledge, simulate
from auditor.intelligence.rules import policy_questions
from auditor.orchestration import (
    _assess, _block_payload, _confirmed_criteria, _readiness, _requirement_payload,
    _validate_questions, run_audit,
)
from auditor.policy import authorize_external
from auditor.provider import Provider
from auditor.schemas import (
    ITEM_CRITERIA, SET_CRITERIA, AgentResult, AuditReport, Classification, Document, Finding, FindingDraft, FindingKind,
    ModelCall, QuestionDraft, QuoteRef, Schema, Verification, VerificationDecision,
)

AGENT_NAMES = {
    "document": "Document Analyzer",
    "quality": "Quality Agent",
    "contradiction": "Contradiction Agent",
    "knowledge": "Banking Knowledge Agent",
    "business": "AI Business Analyst",
    "scenario": "Scenario Simulation Agent",
    "evidence": "Evidence Verification Agent",
}


class CandidateReview(Schema):
    findings: list[FindingDraft]


class QuestionAnswer(Schema):
    question_index: int
    evidence: list[QuoteRef]


class BusinessReview(Schema):
    findings: list[FindingDraft]
    questions: list[QuestionDraft]
    answered_questions: list[QuestionAnswer] = []


class VerdictDraft(Schema):
    finding_id: str
    verdict: Literal["supported", "refuted", "insufficient"]
    reason: str


class VerdictBatch(Schema):
    decisions: list[VerdictDraft]


_CONFLICT_PROMPT = prompts._COMMON + prompts._FINDINGS + """
Проверь только перекрёстные противоречия и несогласованность API.
Для каждого кандидата назови один совместимый вход, разные обещанные исходы
и точные опоры обеих сторон. Сравни исход приёмки с правилами, лимит с исключением
и операции чтения/записи с фактическими эффектами. Не считай различие форматов
или отсутствие упоминания в одном абзаце самостоятельным противоречием.
"""
_BUSINESS_PROMPT = prompts._COMMON + prompts._FINDINGS + """
Найди нерешённые бизнес-развилки в явно заявленной области. Возвращай только
потенциальные пробелы missing_business_rule. Для каждого существенного пробела
задай конкретный вопрос на русском: какое поведение должен выбрать аналитик,
при каком условии и какой тест или процесс зависит от ответа. Сверяй
полный документ, исключай вопросы с уже указанным ответом.
Оставайся в заявленной области действия. Исключённый субъект или объект не создаёт пробел.
Если документ прямо отвечает на existing_questions при том же условии, укажи
индекс и дословную цитату ответа в answered_questions. Не считай совпадение темы
ответом. Не дублируй вопросы из required_followups.
"""
_BLIND = prompts._COMMON + """
Ты независимый проверяющий. По каждой записи самостоятельно проверь, доказывают ли
оригинальные цитаты дефект заданного класса. Укажи supported, refuted или insufficient.
Если исходы совместимы, если для разных случаев действуют разные правила или если
из фрагментов нельзя доказать отсутствие требования, не подтверждай дефект.
Используй контекст оригинала, чтобы проверить исключения, отрицания, субъектов,
каналы, даты, статусы, единицы и условия. Совпадение слов, адреса или кода
само по себе не означает одинаковый сценарий. Не подтверждай дублируемое толкование.
Верни по одному решению на переданный ID. Объясни решение по-русски.
"""


def _packs(findings: list[Finding]):
    batch: list[Finding] = []
    size = 0
    for finding in findings:
        length = sum(len(ev.quote) for ev in finding.evidence)
        if length > 3300:
            continue
        if batch and (len(batch) == 4 or size + length > 3300):
            yield batch
            batch = []
            size = 0
        batch.append(finding)
        size += length
    if batch:
        yield batch


def _verify(
    findings: list[Finding], rules: set[str], index: SourceIndex, primary: Provider,
    verifier: Provider | None, calls: list[ModelCall],
) -> tuple[list[Finding], Verification]:
    started = monotonic()
    primary_confirmed_ids = [item.id for item in findings if item.status == "confirmed"]
    if verifier is None:
        output = [
            item if item.id in rules else item.model_copy(update={
                "status": "review_required",
                "verification_note": f"{item.verification_note} Независимая проверка недоступна.",
            }) for item in findings
        ]
        return output, Verification(
            status="not_checked", review_queue=[f.id for f in output if f.status == "review_required"],
            primary_confirmed_ids=primary_confirmed_ids,
        )

    failure_reason = None
    verifier_unavailable = False

    def ask(model, candidates, round_no, decisions):
        nonlocal failure_reason, verifier_unavailable
        if model is verifier and verifier_unavailable:
            return {}
        data = []
        for item in candidates:
            entry = {
                "finding_id": item.id,
                "kind": item.kind,
                "original": [
                    {"block_id": proof.block_id, "section": proof.section, "text": proof.quote,
                     "source_context": index.supporting_context(proof)[:950]}
                    for proof in item.evidence
                ],
            }
            if round_no:
                entry["context"] = [
                    {"block_id": proof.block_id, "text": index.blocks[proof.block_id].text[:600]}
                    for proof in item.evidence
                ]
            data.append(entry)
        try:
            result, call = model.request(
                f"сверка доказательств · {round_no}", _BLIND, json.dumps(data, ensure_ascii=False),
                VerdictBatch,
            )
            calls.append(call)
        except ProviderError as error:
            if model is verifier:
                failure_reason = str(error)
                verifier_unavailable = error.status_code in {401, 403, 404, 429}
            return {}
        by_id = {}
        allowed_ids = {item.id for item in candidates}
        seen = set()
        for item in result.decisions:
            if item.finding_id not in allowed_ids:
                continue
            if item.finding_id in seen:
                by_id.pop(item.finding_id, None)
                continue
            seen.add(item.finding_id)
            decision = VerificationDecision(
                finding_id=item.finding_id, round=round_no, status=item.verdict,
                reason=item.reason, provider=getattr(model, "name", "primary"),
            )
            decisions.append(decision)
            by_id[item.finding_id] = item.verdict
        return by_id

    decisions: list[VerificationDecision] = []
    initial = {}
    eligible = [item for item in findings if item.id not in rules and item.status == "confirmed"]
    for batch in _packs(eligible):
        initial.update(ask(verifier, batch, 0, decisions))
    confirmed = {
        item.id for item in eligible if item.status == "confirmed" and initial.get(item.id) == "supported"
    }
    disagreements = [
        item for item in eligible if item.status == "confirmed"
        and initial.get(item.id) in {"refuted", "insufficient"}
    ]
    rounds = 0
    for round_no in (1, 2):
        if not disagreements:
            break
        rounds = round_no
        remaining = []
        for batch in _packs(disagreements):
            a = ask(primary, batch, round_no, decisions)
            b = ask(verifier, batch, round_no, decisions)
            for item in batch:
                if a.get(item.id) == b.get(item.id) == "supported":
                    confirmed.add(item.id)
                elif a.get(item.id) and b.get(item.id) and a[item.id] != b[item.id]:
                    remaining.append(item)
        disagreements = remaining

    output = []
    for item in findings:
        if item.id in rules:
            output.append(item)
        elif item.id in confirmed:
            output.append(item.model_copy(update={
                "verification_note": "Цитаты совпали с источником. Независимая модель поддержала вывод.",
            }))
        else:
            output.append(item.model_copy(update={
                "status": "review_required",
                "verification_note": f"{item.verification_note} Нужна проверка аналитиком.",
            }))
    queue = [item.id for item in output if item.status == "review_required"]
    checked = all(item.id in initial for item in eligible)
    unresolved = any(item.status == "confirmed" and item.id not in confirmed for item in eligible)
    return output, Verification(
        status="completed" if checked and not unresolved else "partial",
        provider=getattr(verifier, "name", None), model=verifier.model, rounds=rounds, decisions=decisions,
        duration_seconds=round(monotonic() - started, 3), failure_reason=failure_reason,
        primary_confirmed_ids=primary_confirmed_ids,
        review_queue=queue,
    )


def run_multi(
    document: Document, primary: Provider, verifier: Provider | None,
    classification: Classification | None = None, *, progress=None, prior=None, prepared: AuditReport | None = None,
    consolidate: bool = True,
) -> AuditReport:
    classification = authorize_external(document, classification)
    started_at, timer = datetime.now().astimezone(), monotonic()
    agents: dict[str, AgentResult] = {}

    def emit(agent, status, percent, detail, ids=()):
        if status != "running":
            agents[agent] = AgentResult(id=agent, name=AGENT_NAMES[agent], status=status,
                                       detail=detail, findings=list(ids))
        if progress:
            progress({"agent": agent, "status": status, "progress": percent, "detail": detail})

    def core_progress(event):
        if event["agent"] != "evidence":
            emit(event["agent"], event["status"], int(event["progress"] * .53), event["detail"])

    if prepared is None:
        base = run_audit(document, primary, classification, progress=core_progress)
    else:
        if (prepared.profile, prepared.document_sha256, prepared.configured_model, prepared.classification) != (
            "core", document.sha256, primary.model, classification,
        ):
            raise ValueError("Повторно используемый отчёт не соответствует входу и модели.")
        base = prepared
        emit("document", "completed", 14, f"Извлечено требований: {len(base.requirements)}")
        emit("quality", "completed", 30, "Индивидуальная проверка завершена")
    preparation_seconds = base.duration_seconds if prepared is not None else 0
    calls = list(base.model_calls)
    index = SourceIndex(document)
    requirements = {r.id: r for r in base.requirements}
    context = {
        "blocks": [_block_payload(block) for block in document.blocks],
        "requirements": [_requirement_payload(req, include_quotes=False) for req in base.requirements],
    }
    compact = dict(ensure_ascii=False, separators=(",", ":"))
    findings = list(base.findings)
    limitations = [note for note in base.limitations if not note.startswith("Профиль core")]
    rule_notes: set[str] = set()

    def add(drafts, agent, *, deterministic=False):
        for draft in drafts:
            candidate = validate_finding(draft, "set", index, requirements)
            if candidate is None:
                continue
            introduced_by = [agent, "rule_engine"] if deterministic else [agent]
            candidate = candidate.model_copy(update={"detected_by": introduced_by})
            if deterministic and candidate.status == "confirmed":
                note = "Детерминированное правило. " + candidate.explanation
                candidate = candidate.model_copy(update={"verification_note": note})
                rule_notes.add(note)
                findings.insert(0, candidate)
            else:
                findings.append(candidate)

    local_questions, _ = _validate_questions(policy_questions(document, base.requirements), index, set(requirements))
    questions = [*local_questions, *base.questions]
    discarded_questions = 0
    business_context = {
        **context,
        "existing_questions": [{"question_index": i, "question": item.question}
                               for i, item in enumerate(base.questions)],
        "required_followups": [item.question for item in local_questions],
    }
    emit("contradiction", "running", 48, "Сопоставление сценариев, условий и интерфейсов")
    emit("business", "running", 49, "Поиск пробелов и уточняющих вопросов")
    with ThreadPoolExecutor(max_workers=2) as executor:
        conflicts = executor.submit(
            primary.request, "Contradiction Agent", _CONFLICT_PROMPT,
            json.dumps(context, **compact), CandidateReview,
        )
        business = executor.submit(
            primary.request, "AI Business Analyst", _BUSINESS_PROMPT,
            json.dumps(business_context, **compact), BusinessReview,
        )
        emit("knowledge", "running", 50, "Поиск положений в разрешённом каталоге")
        normative = knowledge(document, base.requirements)
        emit("knowledge", "completed", 53, "Определена доступность нормативных источников")
        add(analyze_rules(document, base.requirements), "contradiction", deterministic=True)
        try:
            response, call = conflicts.result()
            calls.append(call)
            add([draft for draft in response.findings
                 if draft.kind in {FindingKind.CONTRADICTION, FindingKind.API_INCONSISTENCY}], "contradiction")
            contradiction_status = "completed"
        except ProviderError:
            limitations.append("Дополнительный перекрёстный анализ недоступен. Сохранена базовая оценка.")
            contradiction_status = "partial"
        emit("contradiction", contradiction_status, 58, "Сопоставление с детерминированными правилами выполнено")
        try:
            response, call = business.result()
            calls.append(call)
            add([draft for draft in response.findings if draft.kind == FindingKind.MISSING_BUSINESS_RULE], "business")
            answered = set()
            for answer in response.answered_questions:
                evidence, exact = index.verify(answer.evidence)
                if exact and evidence and 0 <= answer.question_index < len(base.questions):
                    answered.add(answer.question_index)
            questions = [*local_questions, *(item for i, item in enumerate(base.questions) if i not in answered)]
            if answered:
                limitations.append(f"Исключены вопросы с найденным в источнике ответом: {len(answered)}.")
            more, discarded_questions = _validate_questions(response.questions, index, set(requirements))
            already = {" ".join(q.question.casefold().rstrip("?").split()) for q in questions}
            questions.extend(q for q in more if " ".join(q.question.casefold().rstrip("?").split()) not in already)
            business_status = "completed"
        except ProviderError:
            limitations.append("Дополнительный анализ бизнес-пробелов недоступен.")
            business_status = "partial"
    emit("business", business_status, 74, f"Уточняющих вопросов: {len(questions)}")

    findings = merge_findings(findings, rule_notes=rule_notes)
    emit("scenario", "running", 76, "Проверка переходов и альтернатив")
    scenarios = simulate(document, base.requirements, findings)
    emit("scenario", "completed", 82, f"Сценариев вычислено: {len(scenarios)}")

    emit("evidence", "running", 84, "Проверка цитат и независимая сверка")
    proven = {item.id for item in findings if item.verification_note in rule_notes}
    findings, verification = _verify(findings, proven, index, primary, verifier, calls)
    if consolidate:
        original_count = len(findings)
        findings, aliases = consolidate_findings(findings, base.requirements)

        def canonical_ids(ids):
            return list(dict.fromkeys(aliases.get(identifier, identifier) for identifier in ids))

        verification.review_queue = canonical_ids(verification.review_queue)
        verification.primary_confirmed_ids = canonical_ids(verification.primary_confirmed_ids)
        for decision in verification.decisions:
            canonical_id = aliases.get(decision.finding_id, decision.finding_id)
            if canonical_id != decision.finding_id:
                decision.source_finding_id = decision.finding_id
                decision.finding_id = canonical_id
        for scenario in scenarios:
            scenario["related_findings"] = canonical_ids(scenario["related_findings"])
        if len(findings) != original_count:
            limitations.append(f"Объединено повторных замечаний: {original_count - len(findings)}. Опоры и авторство сохранены.")
    emit("evidence", verification.status, 96, f"На ручной проверке: {len(verification.review_queue)}")
    if verification.status == "not_checked":
        limitations.append("Второй AI-провайдер недоступен. Модельные замечания ждут ручной сверки.")
    elif verification.failure_reason:
        limitations.append(f"Независимая проверка: {verification.failure_reason} Непроверенные кандидаты ждут аналитика.")

    for name in ("quality", "contradiction", "business"):
        agents[name].findings = [finding.id for finding in findings if name in finding.detected_by]
    graph = build_graph(document, base.requirements, findings, scenarios)
    partial = (base.status == "partial" or verification.status != "completed"
               or business_status != "completed" or contradiction_status != "completed")
    result = base.model_copy(update={
        "profile": "multi", "started_at": started_at, "status": "partial" if partial else "completed",
        "run_id": uuid4().hex if prepared is not None else base.run_id,
        "duration_seconds": round(preparation_seconds + monotonic() - timer, 3), "model_calls": calls,
        "findings": findings, "questions": questions,
        "coverage": base.coverage.model_copy(update={
            "discarded_questions": base.coverage.discarded_questions + discarded_questions,
        }),
        "readiness": _readiness(findings, partial), "limitations": limitations,
        "agents": [agents[key] for key in AGENT_NAMES],
        "verification": verification, "graph": graph, "scenarios": scenarios, "knowledge": normative,
        "item_assessments": [
            row.model_copy(update={"criteria": _assess(
                row.criteria, ITEM_CRITERIA, _confirmed_criteria(findings, "item", row.requirement_id),
            )}) for row in base.item_assessments
        ],
        "set_assessments": _assess(base.set_assessments, SET_CRITERIA, _confirmed_criteria(findings, "set")),
    })
    if prior is not None:
        result.comparison = compare_reports(result, prior)
    return result
