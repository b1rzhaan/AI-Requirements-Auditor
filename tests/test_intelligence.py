from pathlib import Path
from types import SimpleNamespace

from auditor.evidence import SourceIndex, extract_requirements, validate_finding
from auditor.ingest.document import read_document
from auditor.intelligence import analyze_impact, analyze_rules, build_graph, compare_reports, knowledge, simulate
from auditor.intelligence.rules import policy_questions
from auditor.schemas import FindingKind, QuoteRef, RequirementDraft, RequirementKind


def _document(tmp_path: Path, text: str, name="demo.md"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    document = read_document(path)
    source_index = SourceIndex(document)
    requirements, discarded = extract_requirements([
        RequirementDraft(
            source_id=None, summary=block.text, kind=RequirementKind.TECHNICAL,
            evidence=[QuoteRef(block_id=block.id, quote=block.text)],
        )
        for block in document.blocks if block.kind in {"paragraph", "list", "table_row"}
    ], source_index)
    assert not discarded
    return document, requirements


def test_rfc_retrieval_is_versioned_and_banking_sources_are_missing(tmp_path):
    document, requirements = _document(tmp_path, "# Домашняя библиотека\n\nGET /shelves. Возвращает JSON.\n")
    result = knowledge(document, requirements)
    assert result["version"]
    assert {check["scope"]: check["status"] for check in result["checks"]} == {
        "banking": "not_checked", "iso_ieee": "not_checked", "technical_http_json": "checked",
    }
    assert {source["id"] for source in result["sources"]} == {"rfc9110.safe-methods", "rfc8259.values"}
    for source in result["sources"]:
        assert source["url"].startswith("https://www.rfc-editor.org/")
        assert source["evidence"][0]["line_start"] == 3


def test_api_contract_findings_are_grounded_in_same_operation_and_direction(tmp_path):
    document, requirements = _document(tmp_path, """# API библиотеки

## Архив

- **ARC-1.** GET /archives
- **ARC-2.** Сохранить новую запись.

### Запрос

| Поле | Тип | Единица |
| --- | --- | --- |
| length | integer | bytes |
| length | string | секунды |

### Ответ

| Поле | Тип |
| --- | --- |
| length | integer |

```json
{"length":"15"}
```

## Чтение

- **CAT-1.** GET /catalog
- **CAT-2.** Сервис не изменяет каталог.
""")
    drafts = analyze_rules(document, requirements)
    assert any("GET /archives" in item.conflict_condition and "RFC 9110" in item.explanation for item in drafts)
    assert not any("GET /catalog" in item.conflict_condition for item in drafts)
    assert any("заявлены единицы" in item.explanation for item in drafts)
    assert any("в примере JSON" in item.explanation for item in drafts)
    assert sum("заданы разные типы" in item.explanation for item in drafts) == 1
    source = SourceIndex(document)
    for draft in drafts:
        finding = validate_finding(draft, "set", source, {r.id: r for r in requirements})
        assert finding is not None
        assert finding.kind == FindingKind.API_INCONSISTENCY
        assert len(finding.evidence) == 2 and finding.status == "confirmed"


def test_status_section_detects_only_explicit_local_mismatch(tmp_path):
    document, requirements = _document(tmp_path, """# Поиск записи

GET /records

## 403. Forbidden

Для закрытой записи возвращается 404.

## 200. OK

Для открытой записи возвращается HTTP 200.

## 500. Error

Сервер возвращает 500.

Для дальнего интервала сервис возвращает 503.

## Связь с отделением

Процедура возвращает 204.
""")
    [draft] = analyze_rules(document, requirements)
    assert draft.kind == FindingKind.API_INCONSISTENCY
    assert "HTTP 403" in draft.explanation and "HTTP 404" in draft.explanation
    finding = validate_finding(draft, "set", SourceIndex(document), {r.id: r for r in requirements})
    assert finding and finding.status == "confirmed" and len(finding.evidence) == 2


def test_exact_timing_keeps_conditions_and_excludes_upper_bounds(tmp_path):
    doc, requirements = _document(tmp_path, """# Доставка журнала

- **LOG-1.** После закрытия смены журнал отправляется ровно через 10 минут.
- **LOG-2.** После закрытия смены журнал отправляется ровно через 20 минут.
- **LOG-3.** После открытия смены журнал отправляется ровно через 15 минут.
- **LOG-4.** После закрытия смены журнал отправляется не позднее чем через 20 минут.
""")
    [conflict] = analyze_rules(doc, requirements)
    exact, matched = SourceIndex(doc).verify(conflict.evidence)
    assert matched and [span.line_start for span in exact] == [3, 4]
    assert conflict.kind == FindingKind.CONTRADICTION


def test_period_policy_question_keeps_both_original_citations(tmp_path):
    document, requirements = _document(tmp_path, """# Напоминания

- Максимум одно напоминание в день.
- При смене правила отправлять напоминание независимо от истории.
""")
    [draft] = policy_questions(document, requirements)
    evidence, matched = SourceIndex(document).verify(draft.evidence)
    assert matched and [span.line_start for span in evidence] == [3, 4]
    assert set(draft.requirement_ids) == {item.id for item in requirements}
    assert "после изменения" in draft.question and "повторное" in draft.impact


def test_scenario_replay_distinguishes_boundaries_and_alternative_states(tmp_path):
    document, requirements = _document(tmp_path, """# Бронирование

## Ограничения

- **LIM-1.** duration >= 2 seconds
- **LIM-2.** duration < 2000 ms
- **LIM-3.** items от 2 до 5

## Состояния

- **ST-1.** held --expired--> canceled
- **ST-2.** held --expired--> waiting

## Исключения

- **EX-1.** Если истёк срок, система должна освободить экземпляр.
- **EX-2.** Если истёк срок, система не должна освободить экземпляр.
""")
    drafts = analyze_rules(document, requirements)
    assert [item.kind for item in drafts] == [FindingKind.CONTRADICTION] * 3
    scenarios = simulate(document, requirements, [])
    boundaries = next(item for item in scenarios if item["given"].get("variable") == "items")
    assert boundaries["outcomes"] == [
        {"input": "1", "accepted": False}, {"input": "2", "accepted": True},
        {"input": "3", "accepted": True}, {"input": "4", "accepted": True},
        {"input": "5", "accepted": True}, {"input": "6", "accepted": False},
    ]
    branch = next(item for item in scenarios if item["kind"] == "state_transition")
    assert branch["status"] == "conflict"
    assert branch["outcomes"] == [{"next_state": "canceled"}, {"next_state": "waiting"}]
    conflict = next(item for item in scenarios if item["kind"] == "boundary_conflict")
    assert conflict["outcomes"] == [{"input": "2000", "left_accepts": True, "right_accepts": False}]
    assert any(item["kind"] == "policy_conflict" for item in scenarios)
    assert all(item["evidence"] and item["requirement_ids"] for item in scenarios)


def test_graph_impact_and_version_comparison_use_source_ids(tmp_path):
    first, before = _document(tmp_path, """# Книги

- **BOOK-1.** Срок бронирования составляет 2 дня.
- **BOOK-2.** Отмена бронирования зависит от BOOK-1.
- **BOOK-3.** Проверка целостности имени.
""")
    second, after = _document(tmp_path, """# Книги

- **BOOK-4.** Напоминание накануне окончания.
- **BOOK-2.** Отмена бронирования зависит от BOOK-1.
- **BOOK-1.** Срок бронирования составляет 3 дня.
""", "demo-v2.md")
    first_graph = build_graph(first, before, [], [])
    second_graph = build_graph(second, after, [], [])
    current = SimpleNamespace(run_id="two", document_sha256=second.sha256, requirements=after,
                              findings=[], graph=second_graph)
    previous = SimpleNamespace(run_id="one", document_sha256=first.sha256, requirements=before,
                               findings=[], graph=first_graph)
    difference = compare_reports(current, previous)
    assert [row["source_id"] for row in difference["added"]] == ["BOOK-4"]
    assert [row["source_id"] for row in difference["removed"]] == ["BOOK-3"]
    assert [row["source_id"] for row in difference["changed"]] == ["BOOK-1"]
    assert [row["source_id"] for row in difference["unchanged"]] == ["BOOK-2"]
    assert difference["source_changed"] is True
    assert difference["impact"]["paths"]["R002"] == ["R003", "R002"]
    assert analyze_impact(second_graph, ["R003", "absent"]) == ["R002"]
    assert all(edge["evidence"] for edge in second_graph["edges"])


def test_period_and_redelivery_scenarios_compare_actual_alternatives(tmp_path):
    document, requirements = _document(tmp_path, """# Продажа билетов

## Учёт

- **ACC-1.** Месяц определяется по дате создания заказа.
- **ACC-2.** Максимум одно напоминание за месяц.
- **ACC-3.** После изменения настройки напоминание отправляется независимо от истории.
- **ACC-4.** Повторная доставка одного события не меняет итог.

## Критерии

| Условия | Действие | Ожидаемый результат |
| --- | --- | --- |
| Заказ оформлен 31 марта | Обработать 1 апреля | Апрельский итог вырос |
""")
    drafts = analyze_rules(document, requirements)
    assert [draft.verdict for draft in drafts] == ["supported", "potential"]
    assert all(len(draft.evidence) == 2 for draft in drafts)
    cases = {scenario["kind"]: scenario for scenario in simulate(document, requirements, [])}
    assert cases["calendar_boundary"]["outcomes"] == [
        {"declared_rule_month": 3, "acceptance_month": 4}
    ]
    assert [result["emit"] for result in cases["state_policy_alternatives"]["outcomes"]] == [False, True]
    assert [result["apply"] for result in cases["duplicate_delivery"]["outcomes"]] == [True, False]
