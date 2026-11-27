import json
from pathlib import Path

import pytest

from auditor import cli
from auditor.evidence import SourceIndex, extract_requirements, validate_finding
from auditor.errors import InputError, PolicyError, ProviderError
from auditor.ingest.document import read_document
from auditor.orchestration import run_audit
from auditor.reporting import output_paths, render_markdown, write_reports
from auditor.schemas import (
    ITEM_CRITERIA,
    SET_CRITERIA,
    Activity,
    Assessment,
    AuditReport,
    Classification,
    CriterionStatus,
    Extraction,
    FindingDraft,
    FindingKind,
    ItemAssessment,
    ItemReview,
    ModelCall,
    QuestionDraft,
    QuoteRef,
    RequirementDraft,
    RequirementKind,
    SetReview,
    Severity,
)


@pytest.fixture
def synthetic(tmp_path):
    path = tmp_path / "доставка тест.md"
    path.write_text(
        "# Сервис доставки\n\n"
        "## Сроки\n\n"
        "- **SLA-1.** При обычной доставке статус появляется через 10 секунд.\n"
        "- **SLA-2.** При обычной доставке статус появляется через 30 секунд.\n",
        encoding="utf-8",
    )
    return path, read_document(path)


class SyntheticProvider:
    """Scripted responses for the synthetic fixture only."""
    model = "unit-test-model"

    def __init__(self, *, missing_criterion=False, broken_citation=False):
        self.calls = []
        self.missing_criterion = missing_criterion
        self.broken_citation = broken_citation

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def request(self, stage, instructions, payload, schema):
        self.calls.append(schema)
        data = json.loads(payload)
        assert "недоверенными" in instructions
        assert set(data) <= {"blocks", "requirements", "extraction_uncertainties", "unreadable_pages"}

        def assessment(criterion):
            return Assessment(criterion=criterion, status=CriterionStatus.PASS, explanation="Сверено.")

        if schema is Extraction:
            candidates = [
                RequirementDraft(
                    source_id=label, summary=f"Задержка обычной доставки {number} секунд",
                    kind=RequirementKind.FUNCTIONAL,
                    evidence=[QuoteRef(block_id=block["id"], quote=block["text"].split("** ")[-1])],
                )
                for block, label, number in zip(
                    [block for block in data["blocks"] if block["kind"] == "list"],
                    ["SLA-1", "SLA-2"], [10, 30], strict=True,
                )
            ]
            result = Extraction(requirements=candidates, uncertain_block_ids=[])
        elif schema is ItemReview:
            criteria = ITEM_CRITERIA[:-1] if self.missing_criterion else ITEM_CRITERIA
            result = ItemReview(
                assessments=[ItemAssessment(
                    requirement_id=req["id"], criteria=[assessment(key) for key in criteria],
                ) for req in data["requirements"]],
                findings=[],
            )
        else:
            blocks = [block for block in data["blocks"] if block["kind"] == "list"]
            good = [QuoteRef(block_id=block["id"], quote=block["text"].split("** ")[-1])
                    for block in blocks]
            evidence = (
                [good[0], good[1].model_copy(update={"quote": "после 80 секунд"})]
                if self.broken_citation else good
            )
            result = SetReview(
                assessments=[assessment(key) for key in SET_CRITERIA],
                findings=[
                    FindingDraft(
                        kind=FindingKind.CONTRADICTION, severity=Severity.CRITICAL,
                        requirement_ids=["R001", "R002"], evidence=evidence, verdict="supported",
                        explanation="Для одного и того же события заданы разные сроки.",
                        recommendation="Указать один срок и согласовать обе формулировки.",
                        conflict_condition="Обычная доставка", blocked_activities=[Activity.TESTING],
                    ),
                    FindingDraft(
                        kind=FindingKind.MISSING_BUSINESS_RULE, severity=Severity.MEDIUM,
                        requirement_ids=["R001"], evidence=[good[0]], verdict="supported",
                        explanation="Нужно уточнить область условия доставки.",
                        recommendation="Проверить ожидания по обслуживанию экспресс-доставки.",
                        conflict_condition="", blocked_activities=[],
                    ),
                ],
                questions=[QuestionDraft(
                    requirement_ids=["R001", "R002"], evidence=good,
                    question="Когда должен появляться статус при обычной доставке?",
                    impact="Ответ определяет ожидание в тесте доставки.",
                )],
            )
        return result, ModelCall(stage=stage, model="unit-test-model-version")


def test_structured_audit_conflict_and_output(synthetic, tmp_path, monkeypatch):
    source, document = synthetic
    provider = SyntheticProvider()
    result = run_audit(document, provider, Classification.SYNTHETIC)
    assert provider.calls == [Extraction, ItemReview, SetReview]
    assert result.status == "completed"
    assert [(req.id, req.source_id) for req in result.requirements] == [
        ("R001", "SLA-1"), ("R002", "SLA-2"),
    ]
    conflict, risk = result.findings
    assert conflict.kind == FindingKind.CONTRADICTION and conflict.status == "confirmed"
    assert [e.line_start for e in conflict.evidence] == [5, 6]
    assert all(e.document_sha256 == document.sha256 for e in conflict.evidence)
    assert risk.kind == FindingKind.MISSING_BUSINESS_RULE and risk.status == "review_required"
    assert [entry.status for entry in result.readiness] == ["ready", "blocked"]
    assert result.questions and "обычной доставке" in result.questions[0].question
    rendered = render_markdown(result)
    assert "## Паспорт прогона" in rendered and "## Проверка всего документа" in rendered
    assert "## Подтверждённые нарушения" in rendered and "## Потенциальные риски" in rendered
    assert "## Критические проблемы" in rendered and "## Уточняющие вопросы" in rendered
    assert "## Рекомендации" in rendered and "строка 6" in rendered

    output, sidecar = output_paths(source, tmp_path / "папка отчёта" / "аудит.md")
    write_reports(result, output, sidecar)
    assert AuditReport.model_validate_json(sidecar.read_bytes()) == result
    assert output.read_text(encoding="utf-8") == rendered

    def cannot_replace_markdown(old, new):
        if new == output:
            raise PermissionError("locked")
        return original_replace(old, new)

    from auditor import reporting
    original_replace = reporting.os.replace
    monkeypatch.setattr(reporting.os, "replace", cannot_replace_markdown)
    with pytest.raises(InputError, match="Не удалось сохранить"):
        write_reports(result.model_copy(update={"run_id": "second-run"}), output, sidecar)
    assert AuditReport.model_validate_json(sidecar.read_bytes()).run_id == result.run_id
    assert output.read_text(encoding="utf-8") == rendered
    assert {item.name for item in output.parent.iterdir()} == {output.name, sidecar.name}


def test_fabricated_and_duplicate_evidence_never_confirmed(synthetic):
    _, document = synthetic
    result = run_audit(document, SyntheticProvider(broken_citation=True), Classification.PUBLIC)
    conflict = result.findings[0]
    assert conflict.status == "review_required"
    assert len(conflict.evidence) == 1
    duplicate = QuoteRef(block_id=conflict.evidence[0].block_id, quote=conflict.evidence[0].quote)
    options = dict(
        kind=FindingKind.CONTRADICTION, severity=Severity.CRITICAL, requirement_ids=["R001"],
        verdict="supported", explanation="Результаты разные.", recommendation="Уточнить.",
        conflict_condition="одна доставка", blocked_activities=[],
    )
    candidate = validate_finding(
        FindingDraft(evidence=[duplicate, duplicate], **options), "set", SourceIndex(document),
        {req.id: req for req in result.requirements},
    )
    assert candidate is not None and candidate.status == "review_required"
    assert len(candidate.evidence) == 1


def test_incomplete_assessments_are_visible(synthetic):
    _, document = synthetic
    result = run_audit(document, SyntheticProvider(missing_criterion=True), Classification.SYNTHETIC)
    assert result.status == "partial"
    assert result.coverage.assessed_requirements == 0
    assert result.item_assessments[0].criteria[-1].status == CriterionStatus.NOT_CHECKED
    assert result.readiness[0].status == "insufficient_evidence"


def test_numbered_source_recovers_when_extraction_returns_no_quotes(synthetic):
    class EmptyExtraction(SyntheticProvider):
        def request(self, stage, instructions, payload, schema):
            if schema is Extraction:
                return Extraction(requirements=[], uncertain_block_ids=[]), ModelCall(stage=stage, model=self.model)
            return super().request(stage, instructions, payload, schema)

    _, document = synthetic
    report = run_audit(document, EmptyExtraction(), Classification.SYNTHETIC)
    assert [item.source_id for item in report.requirements] == ["SLA-1", "SLA-2"]
    assert all(item.evidence[0].quote == SourceIndex(document).blocks[item.evidence[0].block_id].text
               for item in report.requirements)
    assert any("восстановлено требований: 2" in note for note in report.limitations)


def test_extraction_drops_bad_quotes_and_rejects_invented_source_id(synthetic):
    _, document = synthetic
    block = document.blocks[2]
    good = RequirementDraft(
        source_id="MADE-UP-55", summary="Задержка обычной доставки",
        kind=RequirementKind.FUNCTIONAL,
        evidence=[QuoteRef(block_id=block.id, quote="статус появляется через 10 секунд.")],
    )
    wrong_quote = good.model_copy(update={
        "evidence": [QuoteRef(block_id=block.id, quote="статус появляется через 15 секунд.")],
    })
    extracted, discarded = extract_requirements([wrong_quote, good], SourceIndex(document))
    assert discarded == 1
    assert len(extracted) == 1 and extracted[0].source_id == "SLA-1"


@pytest.mark.parametrize("classification", [None, Classification.UNKNOWN, Classification.CONFIDENTIAL])
def test_policy_stops_at_provider_boundary(synthetic, classification):
    _, document = synthetic
    provider = SyntheticProvider()
    with pytest.raises(PolicyError, match="заблокирована"):
        run_audit(document, provider, classification)
    assert provider.calls == []


@pytest.mark.parametrize(("prefix", "length"), [("sk-", 32), ("AIza", 35), ("gsk_", 30)])
def test_secret_signature_blocks_explicitly_public_input(tmp_path, prefix, length):
    source = tmp_path / "looks_public.md"
    source.write_text("# Synthetic canary\n\n" + prefix + "z" * length, encoding="utf-8")
    provider = SyntheticProvider()
    with pytest.raises(PolicyError, match="признак секрета"):
        run_audit(read_document(source), provider, Classification.PUBLIC)
    assert provider.calls == []


def test_cli_fake_transport_and_safe_failure(synthetic, tmp_path, monkeypatch, capsys):
    source, _ = synthetic
    output = tmp_path / "каталог с пробелом" / "аудит.md"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "test-fixture")
    provider = SyntheticProvider()
    monkeypatch.setattr(cli, "open_provider", lambda setting: provider)
    args = ["--input", str(source), "--output", str(output), "--classification", "synthetic"]
    assert cli.main(args) == 0
    assert output.exists() and output.with_suffix(".json").exists()
    saved = output.read_bytes()

    def fail(*args):
        raise ProviderError("OpenAI: тестовый сбой.")

    monkeypatch.setattr(provider, "request", fail)
    assert cli.main(args) == 1
    assert "тестовый сбой" in capsys.readouterr().err
    assert output.read_bytes() == saved


def test_organizer_cli_without_key_never_creates_result(tmp_path, monkeypatch, capsys):
    source = Path(__file__).resolve().parents[1] / "docs" / "requirements.md"
    output = tmp_path / "audit.md"
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert cli.main(["--input", str(source), "--output", str(output)]) == 1
    assert "OPENAI_API_KEY отсутствует" in capsys.readouterr().err
    assert not output.exists() and not output.with_suffix(".json").exists()


def test_protect_original_from_output(synthetic):
    source, _ = synthetic
    with pytest.raises(InputError, match="совпадает"):
        output_paths(source, source)
