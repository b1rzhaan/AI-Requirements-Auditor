from auditor.consolidation import consolidate_findings
from auditor.schemas import Evidence, Finding, FindingKind, Requirement, RequirementKind, Severity


def proof(block, text, *, start=0, end=None, sha256="a" * 64):
    end = len(text) if end is None else end
    return Evidence(document_sha256=sha256, block_id=block, quote=text[start:end], start=start, end=end,
                    section=["Тестовый контракт"], line_start=3, line_end=3)


def finding(identifier, kind, explanation, spans, *, reqs=("R001",), agent="quality", status="confirmed"):
    return Finding(id=identifier, scopes=["set"], status=status, kind=kind, severity=Severity.MEDIUM,
                   requirement_ids=list(reqs), evidence=list(spans), explanation=explanation,
                   recommendation="Уточнить договорённость.", conflict_condition="Одно обращение",
                   blocked_activities=[], verification_note="Опоры проверены.", detected_by=[agent])


def test_cross_agent_status_mismatch_preserves_ranges_provenance_and_requirements():
    heading = proof("B001", "### 204. Ответ без содержимого")
    text = "Для обновлённой записи возвращается HTTP 200 с описанием результата."
    full = proof("B002", text)
    excerpt = proof("B002", text, start=4, end=51)
    appendix = proof("B003", "HTTP 200 возвращает обновлённые данные.")
    primary = finding("F001", FindingKind.AMBIGUITY, "В заголовке код 204, а в описании HTTP 200.",
                      [heading, excerpt, appendix], reqs=("R001", "R003"))
    rule = finding("F002", FindingKind.API_INCONSISTENCY, "Раздел HTTP 204 описывает возврат кода 200.",
                   [heading, full], agent="rule_engine")
    [merged], aliases = consolidate_findings([primary, rule], [])
    assert merged.id == "F002" and aliases == {"F001": "F002", "F002": "F002"}
    assert set(merged.requirement_ids) == {"R001", "R003"}
    assert merged.detected_by == ["quality", "rule_engine"]
    assert len(merged.evidence) == 4 and all(item in merged.evidence for item in [heading, full, excerpt, appendix])
    assert merged.consolidation is not None
    assert "первопричина" in merged.consolidation.reason
    assert [item.finding_id for item in merged.consolidation.contributions] == ["F001", "F002"]


def test_aliases_require_same_source_id_when_generated_ids_differ():
    spans = [proof("B001", "### HTTP 202"), proof("B002", "При записи возвращается статус 201.")]
    claim = "Код 202 в заголовке расходится со статусом 201 в описании."
    left = finding("F001", FindingKind.API_INCONSISTENCY, claim, spans, reqs=("R001",))
    right = finding("F002", FindingKind.API_INCONSISTENCY, claim, spans, reqs=("R002",))
    assert len(consolidate_findings([left, right], [])[0]) == 2
    reqs = [Requirement(id=rid, source_id="UPD-1", kind=RequirementKind.INTEGRATION,
                        summary="Отправить результат операции.", evidence=spans) for rid in ("R001", "R002")]
    [merged], _ = consolidate_findings([left, right], reqs)
    assert merged.requirement_ids == ["R001", "R002"]


def test_disjoint_root_causes_same_requirement_and_same_spans_are_separate():
    spans = [proof("B001", "Объявлены целые amount и count."), proof("B002", "В JSON переданы строками amount и count.")]
    a = finding("F001", FindingKind.API_INCONSISTENCY, "Поле amount имеет тип integer, пример содержит string.", spans)
    b = finding("F002", FindingKind.API_INCONSISTENCY, "Поле count имеет тип integer, пример содержит string.", spans)
    assert consolidate_findings([a, b], [])[0] == [a, b]


def test_same_codes_different_api_paths_are_separate():
    spans = [proof("B001", "### HTTP 202"), proof("B002", "При записи возвращается статус 201.")]
    a = finding("F001", FindingKind.API_INCONSISTENCY, "Код 202 расходится со статусом 201 на /orders.", spans)
    b = finding("F002", FindingKind.API_INCONSISTENCY, "Код 202 расходится со статусом 201 на /claims.", spans)
    assert consolidate_findings([a, b], [])[0] == [a, b]


def test_unrelated_timing_actions_on_same_requirement_are_separate():
    span = proof("B001", "Оплата и формирование квитанции должны выполняться в разумный срок.")
    a = finding("F001", FindingKind.UNVERIFIABLE, "Время оплаты не определено количественно.", [span])
    b = finding("F002", FindingKind.AMBIGUITY, "Время формирования квитанции не имеет метрик.", [span])
    assert consolidate_findings([a, b], [])[0] == [a, b]


def test_conflicting_verdicts_and_disjoint_evidence_are_retained():
    text = "Требуемый срок в документе не определён количественно."
    input_rows = [
        finding("F001", FindingKind.UNVERIFIABLE, text, [proof("B001", text)]),
        finding("F002", FindingKind.UNVERIFIABLE, text, [proof("B001", text)], status="review_required"),
        finding("F003", FindingKind.UNVERIFIABLE, text, [proof("B002", text)]),
        finding("F004", FindingKind.UNVERIFIABLE, text, [proof("B001", text, sha256="b" * 64)]),
    ]
    assert consolidate_findings(input_rows, [])[0] == input_rows


def test_complete_link_does_not_bridge_two_disjoint_scopes():
    phrase = "Файл формируется в произвольное время после начала."
    rows = [finding(f"F{i:03}", FindingKind.UNVERIFIABLE, "Время формирования не измеримо.",
                    [proof("B001", phrase, start=start, end=start + 20)])
            for i, start in enumerate((0, 5, 10), 1)]
    result, aliases = consolidate_findings(rows, [])
    assert [item.id for item in result] == ["F001", "F003"]
    assert aliases == {"F001": "F001", "F002": "F001", "F003": "F003"}
