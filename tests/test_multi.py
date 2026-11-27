import json

import httpx
import pytest

from auditor.aux_providers import AuxiliaryProvider
from auditor.evidence import SourceIndex, merge_findings
from auditor.multi import AGENT_NAMES, BusinessReview, CandidateReview, QuestionAnswer, VerdictBatch, _verify, run_multi
from auditor.orchestration import run_audit
from auditor.schemas import Classification, Extraction, ModelCall, QuoteRef, Severity
from auditor.settings import Settings

from test_audit import SyntheticProvider, synthetic  # pytest fixture and deterministic transport


class MultiProvider(SyntheticProvider):
    name = "gemini"

    def request(self, stage, instructions, payload, schema):
        if schema is CandidateReview:
            return CandidateReview(findings=[]), ModelCall(stage=stage, model=self.model, provider="gemini")
        if schema is BusinessReview:
            return BusinessReview(findings=[], questions=[]), ModelCall(
                stage=stage, model=self.model, provider="gemini",
            )
        return super().request(stage, instructions, payload, schema)


def test_all_agents_run_and_missing_verifier_never_confirms_model_findings(synthetic):
    events = []
    _, document = synthetic
    report = run_multi(document, MultiProvider(), None, Classification.SYNTHETIC, progress=events.append)
    assert report.profile == "multi" and report.status == "partial"
    assert [agent.id for agent in report.agents] == list(AGENT_NAMES)
    assert report.verification.status == "not_checked"
    assert report.verification.review_queue
    assert report.graph["nodes"]
    assert report.knowledge["status"] == "not_checked"
    assert events[-1]["agent"] == "evidence"
    assert events[-1]["status"] == "not_checked"


def test_deterministic_finding_absorbs_model_paraphrase_on_identical_anchors(synthetic):
    _, document = synthetic
    report = run_audit(document, MultiProvider(), Classification.SYNTHETIC)
    candidate = next(f for f in report.findings if f.status == "confirmed")
    rule = candidate.model_copy(update={
        "verification_note": "Детерминированное правило", "scopes": ["set"],
        "conflict_condition": "Условие правила", "severity": Severity.HIGH,
    })
    paraphrase = candidate.model_copy(update={
        "conflict_condition": "Перефразировано моделью", "severity": Severity.CRITICAL, "scopes": ["item"],
    })
    other = paraphrase.model_copy(update={"evidence": paraphrase.evidence[:1]})
    merged = merge_findings([paraphrase, rule, other], rule_notes={rule.verification_note})
    assert len(merged) == 2
    grounded = next(f for f in merged if f.verification_note == rule.verification_note)
    assert grounded.severity == Severity.HIGH and grounded.conflict_condition == rule.conflict_condition
    assert set(grounded.scopes) == {"set", "item"}


class VerdictProvider:
    model = "model"

    def __init__(self, name, answer):
        self.name, self.answer = name, answer
        self.rounds = []

    def request(self, stage, instructions, payload, schema):
        assert schema is VerdictBatch
        batch = json.loads(payload)
        number = int(stage.split(" · ")[-1])
        self.rounds.append(number)
        if number == 0:
            assert all(set(row) == {"finding_id", "kind", "original"} for row in batch)
            assert all(proof["text"] in proof["source_context"] for item in batch for proof in item["original"])
        assert all(item["original"] for item in batch)
        out = VerdictBatch(decisions=[
            {"finding_id": item["finding_id"], "verdict": self.answer, "reason": "Проверено по двум цитатам."}
            for item in batch
        ])
        return out, ModelCall(stage=stage, model=self.model)


@pytest.mark.parametrize("verdict,rounds,status", [
    ("supported", 0, "confirmed"), ("refuted", 2, "review_required"),
])
def test_blind_verifier_has_capped_reconciliation(synthetic, verdict, rounds, status):
    _, doc = synthetic
    report = run_audit(doc, MultiProvider(), Classification.SYNTHETIC)
    item = next(f for f in report.findings if f.status == "confirmed")
    primary = VerdictProvider("gemini", "supported")
    verifier = VerdictProvider("groq", verdict)
    findings, verification = _verify([item], set(), SourceIndex(doc), primary, verifier, [])
    assert findings[0].status == status
    assert verification.rounds == rounds
    assert verifier.rounds == list(range(rounds + 1))
    if status == "review_required":
        assert verification.review_queue == [item.id]


def test_groq_terminal_permission_denial_stops_further_batches(synthetic):
    _, document = synthetic
    primary = MultiProvider()
    base = run_audit(document, primary, Classification.SYNTHETIC)
    item = next(finding for finding in base.findings if finding.status == "confirmed")
    candidates = [item.model_copy(update={"id": f"F{index:03}"}) for index in range(1, 6)]
    attempts = 0

    def handler(request):
        nonlocal attempts
        attempts += 1
        return httpx.Response(403, json={"error": {
            "code": "model_permission_blocked_org", "message": "private provider debug details",
        }})

    settings = Settings(provider="groq", api_key="test", model="test-model")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    with AuxiliaryProvider(settings, client=client) as verifier:
        findings, result = _verify(candidates, set(), SourceIndex(document), primary, verifier, [])
    assert attempts == 1 and result.status == "partial"
    assert result.failure_reason == "groq: HTTP 403 — модель запрещена настройками организации Groq."
    assert result.decisions == [] and result.primary_confirmed_ids == [item.id for item in findings]
    assert all(item.status == "review_required" for item in findings)


def test_model_cannot_trigger_verification_for_risks_already_sent_to_review(synthetic):
    _, document = synthetic
    primary = MultiProvider()
    report = run_audit(document, primary, Classification.SYNTHETIC)
    risk = next(finding for finding in report.findings if finding.status == "review_required")
    verifier = VerdictProvider("groq", "supported")
    findings, verification = _verify([risk], set(), SourceIndex(document), primary, verifier, [])
    assert verifier.rounds == [] and verification.review_queue == [risk.id]
    assert findings[0].status == "review_required"


def test_consolidated_audit_keeps_agent_and_verification_references(synthetic):
    _, document = synthetic
    model = MultiProvider()
    base = run_audit(document, model, Classification.SYNTHETIC)
    original = next(item for item in base.findings if item.status == "confirmed")
    span = original.evidence[0]
    clipped = SourceIndex(document).locate(QuoteRef(block_id=span.block_id, quote=span.quote[:-3]))
    assert clipped is not None
    base.findings.append(original.model_copy(update={"id": "F009", "detected_by": ["quality"],
                                                     "evidence": [clipped, original.evidence[1]]}))
    result = run_multi(document, model, VerdictProvider("gemini", "supported"), Classification.SYNTHETIC, prepared=base)
    [merged] = [item for item in result.findings if item.status == "confirmed"]
    assert merged.consolidation is not None and set(merged.detected_by) == {"contradiction", "quality"}
    assert {decision.finding_id for decision in result.verification.decisions} == {merged.id}
    assert any(decision.source_finding_id for decision in result.verification.decisions)
    assert result.verification.primary_confirmed_ids == [merged.id]
    assert merged.id in next(agent for agent in result.agents if agent.id == "quality").findings


def test_business_filter_requires_existing_question_and_literal_answer(synthetic):
    class BusinessAnswers(MultiProvider):
        def request(self, stage, instructions, payload, schema):
            if schema is BusinessReview:
                data = json.loads(payload)
                block = next(item for item in data["blocks"] if item["kind"] == "list")
                proof = QuoteRef(block_id=block["id"], quote=block["text"])
                assert [q["question_index"] for q in data["existing_questions"]] == [0, 1]
                return BusinessReview(findings=[], questions=[], answered_questions=[
                    QuestionAnswer(question_index=0, evidence=[proof]),
                    QuestionAnswer(question_index=1, evidence=[proof.model_copy(update={"quote": "нет в ТЗ"})]),
                ]), ModelCall(stage=stage, model=self.model)
            return super().request(stage, instructions, payload, schema)

    _, document = synthetic
    model = BusinessAnswers()
    base = run_audit(document, model, Classification.SYNTHETIC)
    question = base.questions[0]
    base.questions = [question.model_copy(update={"question": "Какой срок в первом пункте?"}), question]
    result = run_multi(document, model, None, Classification.SYNTHETIC, prepared=base)
    assert result.run_id != base.run_id and result.questions == [question]


@pytest.mark.parametrize("provider", ["groq", "claude"])
def test_auxiliary_provider_uses_strict_schema_and_no_tools(provider):
    envelope = {"requirements": [], "uncertain_block_ids": []}

    def handler(request):
        body = json.loads(request.content)
        assert "tools" not in body
        assert body["model"] == "test-model"
        if provider == "groq":
            assert request.url.host == "api.groq.com"
            assert body["response_format"]["json_schema"]["strict"]
            return httpx.Response(200, json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(envelope)}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 9},
            })
        assert request.url.host == "api.anthropic.com"
        assert body["output_config"]["format"]["type"] == "json_schema"
        return httpx.Response(200, json={
            "stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(envelope)}],
            "usage": {"input_tokens": 7, "output_tokens": 9},
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with AuxiliaryProvider(Settings(provider=provider, api_key="test", model="test-model"),
                           client=client) as adapter:
        result, usage = adapter.request("test", "system", "{}", Extraction)
    assert result.model_dump() == envelope
    assert (usage.provider, usage.input_tokens, usage.output_tokens) == (provider, 7, 9)
