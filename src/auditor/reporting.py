import html
import os
import re
import shutil
import tempfile
from pathlib import Path

from auditor.errors import InputError
from auditor.schemas import Activity, AuditReport, Evidence, Finding, Severity

_CRITERIA = {
    "clarity": "Однозначность", "verifiability": "Проверяемость",
    "completeness": "Полнота формулировки", "atomicity": "Атомарность",
    "feasibility": "Осуществимость", "necessity": "Необходимость",
    "constraints": "Обоснованность ограничений", "consistency": "Согласованность",
    "coverage": "Полнота набора", "api_alignment": "Согласованность API",
}
_CRITERION_STATES = {
    "pass": "В порядке", "fail": "Есть нарушение", "uncertain": "Требуется уточнение",
    "not_applicable": "Не применимо", "not_checked": "Не проверено",
}
_KINDS = {
    "functional": "Функциональное", "non_functional": "Нефункциональное",
    "integration": "Интеграционное", "data": "Данные", "technical": "Техническое",
    "business": "Бизнес-требование",
}
_FINDINGS = {
    "ambiguity": "Двусмысленность", "contradiction": "Противоречие",
    "unverifiable": "Непроверяемость", "incomplete": "Неполная формулировка",
    "missing_business_rule": "Возможное отсутствие бизнес-правила",
    "unnecessary_constraint": "Избыточное техническое ограничение",
    "api_inconsistency": "Несогласованность API",
    "compound_requirement": "Составное требование", "infeasible": "Неосуществимость",
    "unnecessary_requirement": "Избыточное требование",
}
_SEVERITY = {"critical": "Критическая", "high": "Высокая", "medium": "Средняя", "low": "Низкая"}
_DETECTORS = {
    "quality": "Quality Agent", "contradiction": "Contradiction Agent",
    "business": "AI Business Analyst", "rule_engine": "Rule Engine",
}
_READINESS = {
    "blocked": "Сначала нужны исправления", "ready": "Можно начинать",
    "insufficient_evidence": "Недостаточно данных",
}
_CLASSIFICATION = {"public": "публичный", "synthetic": "синтетический"}
_MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]()<>#+!|~])")
_LINE_SPLIT = re.compile(r"\r\n|\r|\n")


def _plain(value: str) -> str:
    cleaned = " ".join(value.split())
    return _MARKDOWN_SPECIAL.sub(r"\\\1", html.escape(cleaned, quote=False))


def _location(span: Evidence) -> str:
    if span.page is not None:
        place = f"стр. {span.page}"
        if span.bbox:
            place += " (блок " + ", ".join(f"{coord:g}" for coord in span.bbox) + " пт)"
    elif span.line_start == span.line_end:
        place = f"строка {span.line_start}"
    else:
        place = f"строки {span.line_start}–{span.line_end}"
    if span.section:
        place += ", " + " → ".join(_plain(title) for title in span.section)
    return f"{place} · {span.block_id}"


def _quotes(lines: list[str], evidence: list[Evidence]) -> None:
    for number, span in enumerate(evidence, 1):
        lines.extend([f"**Опора {number}.** {_location(span)}", ""])
        # Indented Markdown code displays literal text, including HTML/Markdown from the input.
        lines.extend("    " + line for line in _LINE_SPLIT.split(span.quote))
        lines.append("")


def _finding(lines: list[str], item: Finding) -> None:
    lines.extend([
        f"### {item.id} · {_FINDINGS[item.kind]}",
        "",
        f"- Критичность — {_SEVERITY[item.severity]}",
        "- Требования — " + (", ".join(item.requirement_ids) or "уточнить связь"),
        "- Уровень — " + ", ".join("индивидуальный" if scope == "item" else "набор" for scope in item.scopes),
        f"- Проблема — {_plain(item.explanation)}",
        f"- Доказательства — {_plain(item.verification_note)}",
    ])
    if item.conflict_condition:
        lines.append(f"- Условия сопоставления — {_plain(item.conflict_condition)}")
    if item.detected_by:
        lines.append("- Обнаружили — " + ", ".join(_plain(_DETECTORS.get(agent, agent)) for agent in item.detected_by))
    if item.consolidation:
        lines.append(f"- Причина объединения — {_plain(item.consolidation.reason)}")
        for original in item.consolidation.contributions:
            authors = ", ".join(_plain(_DETECTORS.get(agent, agent)) for agent in original.detected_by)
            lines.append(f"  - {_plain(original.finding_id)} ({authors or 'автор не указан'}) — {_plain(original.explanation)}")
    lines.append("")
    _quotes(lines, item.evidence)


def render_markdown(report: AuditReport) -> str:
    confirmed = [finding for finding in report.findings if finding.status == "confirmed"]
    risks = [finding for finding in report.findings if finding.status == "review_required"]
    critical = [finding for finding in confirmed if finding.severity == Severity.CRITICAL]
    actual_models = ", ".join(dict.fromkeys(_plain(call.model) for call in report.model_calls)) or "—"
    providers = ", ".join(dict.fromkeys(call.provider for call in report.model_calls if call.provider)) or "—"
    lines = [
        "# Отчёт о статическом аудите требований", "", "## Паспорт прогона", "",
        f"- Документ — {_plain(report.document_name)} ({report.document_format.upper()})",
        f"- SHA-256 — `{report.document_sha256}`",
        f"- ID прогона — `{report.run_id}`",
        f"- Дата — {report.started_at.isoformat(timespec='seconds')}",
        f"- Агент — {_plain(report.agent_version)}, профиль {report.profile}",
        f"- Рубрика — `{report.criteria_version}`, парсер — `{report.parser}`",
        f"- Модель в конфигурации — {_plain(report.configured_model)}",
        f"- Провайдер API — {providers}",
        f"- Модели вызовов — {actual_models}",
        f"- Классификация — {_CLASSIFICATION[report.classification]}",
        f"- Структурированных ответов — {len(report.model_calls)}, время — {report.duration_seconds:g} с",
        f"- Попыток для успешных стадий — {sum(call.attempts for call in report.model_calls)}",
        "- Состояние покрытия — " + ("частичное" if report.status == "partial" else "проверка завершена"),
        "", "## Сводка", "",
        f"- Выделено требований — {len(report.requirements)}",
        f"- Подтверждённых нарушений — {len(confirmed)}",
        f"- Критических нарушений — {len(critical)}",
        f"- Рисков на проверку — {len(risks)}",
        f"- Уточняющих вопросов — {len(report.questions)}",
        "", "## Критические проблемы", "",
    ]
    if not critical:
        lines.extend(["Подтверждённых критических проблем в проверенной области не выявлено.", ""])
    for item in critical:
        lines.append(
            f"- **{item.id} · {_FINDINGS[item.kind]}** — {', '.join(item.requirement_ids)}. "
            + "; ".join(_location(span) for span in item.evidence)
        )
    lines.extend([
        "", "## Карта требований", "",
        "| ID отчёта | ID исходника | Вид | Краткая формулировка | Место |",
        "| --- | --- | --- | --- | --- |",
    ])
    for req in report.requirements:
        location = "; ".join(dict.fromkeys(_location(span) for span in req.evidence))
        lines.append(
            f"| {req.id} | {_plain(req.source_id) if req.source_id else '—'} | "
            f"{_KINDS[req.kind]} | {_plain(req.summary)} | {location} |"
        )
    lines.extend(["", "## Индивидуальная проверка", ""])
    assessments = {item.requirement_id: item for item in report.item_assessments}
    for req in report.requirements:
        lines.extend([f"### {req.id} · {_plain(req.summary)}", ""])
        _quotes(lines, req.evidence)
        for result in assessments[req.id].criteria:
            lines.append(
                f"- **{_CRITERIA[result.criterion]}** · {_CRITERION_STATES[result.status]} — "
                + _plain(result.explanation)
            )
        linked = [finding.id for finding in report.findings if req.id in finding.requirement_ids]
        if linked:
            lines.append(f"- Связанные замечания — {', '.join(linked)}")
        lines.append("")
    lines.extend(["## Проверка всего документа", ""])
    for result in report.set_assessments:
        lines.append(
            f"- **{_CRITERIA[result.criterion]}** · {_CRITERION_STATES[result.status]} — "
            + _plain(result.explanation)
        )
    for title, findings in (("Подтверждённые нарушения", confirmed), ("Потенциальные риски", risks)):
        lines.extend(["", f"## {title}", ""])
        if not findings:
            lines.append("В этой категории нет замечаний.")
        for finding in findings:
            _finding(lines, finding)
    lines.extend(["", "## Уточняющие вопросы", ""])
    if not report.questions:
        lines.extend(["В проверенной области вопросы с подтверждаемой привязкой отсутствуют.", ""])
    for number, question in enumerate(report.questions, 1):
        lines.extend([f"### Вопрос {number}. {_plain(question.question)}", ""])
        if question.requirement_ids:
            lines.append(f"- Требования — {', '.join(question.requirement_ids)}")
        lines.extend([f"- Влияние ответа — {_plain(question.impact)}", ""])
        _quotes(lines, question.evidence)
    lines.extend(["## Рекомендации", ""])
    suggested = [item for item in [*confirmed, *risks] if item.recommendation]
    if not suggested:
        lines.append("Рекомендаций по выявленным замечаниям нет.")
    for item in suggested:
        kind = "исправление" if item.status == "confirmed" else "предложение на проверку"
        lines.append(f"- **{item.id} · {kind}** — {_plain(item.recommendation)}")
    lines.extend(["", "## Готовность к разработке и тестированию", ""])
    for result in report.readiness:
        title = "Разработка" if result.activity == Activity.DEVELOPMENT else "Тестирование"
        ids = " · " + ", ".join(result.finding_ids) if result.finding_ids else ""
        lines.append(
            f"- **{title} — {_READINESS[result.status]}**{ids}. {_plain(result.explanation)}"
        )
    coverage = report.coverage
    lines.extend([
        "", "## Покрытие и ограничения", "",
        f"- Передано на извлечение блоков — {coverage.submitted_blocks} из {coverage.block_count}",
        f"- Полностью оценено выделенных требований — {coverage.assessed_requirements} из {coverage.requirement_count}",
        "- Критерии проверки набора — " + ("заполнены" if coverage.set_review_complete else "есть пропуски"),
        "- Блоки с неопределённой классификацией — " + (", ".join(coverage.uncertain_block_ids) or "нет"),
        "- Пропущенные PDF-страницы — " + (", ".join(map(str, coverage.unreadable_pages)) or "нет"),
        f"- Отброшено недостоверных записей — требований {coverage.discarded_requirements}, "
        f"замечаний {coverage.discarded_findings}, вопросов {coverage.discarded_questions}",
    ])
    lines.extend(f"- {_plain(note)}" for note in report.limitations)
    if report.agents:
        lines.extend(["", "## Агенты", ""])
        states = {"completed": "выполнено", "partial": "частично",
                  "not_checked": "не проверено", "failed": "ошибка"}
        for agent in report.agents:
            lines.append(f"- **{_plain(agent.name)}** · {states[agent.status]} — {_plain(agent.detail)}")
        if report.verification:
            lines.extend(["", "## Независимая проверка", "",
                          f"- Статус — {states[report.verification.status]}",
                          f"- Дополнительных раундов — {report.verification.rounds}",
                          f"- На ручной проверке — {', '.join(report.verification.review_queue) or 'нет'}"])
            if report.verification.model:
                lines.append(f"- Проверочная модель — {_plain(report.verification.model)}")
            if report.verification.failure_reason:
                lines.append(f"- Причина неполной проверки — {_plain(report.verification.failure_reason)}")
        if report.scenarios:
            lines.extend(["", "## Детерминированные сценарии", ""])
            for scenario in report.scenarios:
                title = _plain(str(scenario.get("title", "")))
                consequence = _plain(str(scenario.get("consequence", "")))
                lines.append(f"- **{title}** — {consequence}")
        if report.graph:
            lines.extend(["", "## Граф зависимостей", "",
                          f"- Узлов: {len(report.graph.get('nodes', []))}",
                          f"- Связей: {len(report.graph.get('edges', []))}"])
    return "\n".join(lines).rstrip() + "\n"


def output_paths(source: Path, destination: Path) -> tuple[Path, Path]:
    if destination.suffix.lower() != ".md":
        raise InputError("Укажите путь выходного Markdown-файла с расширением .md.")
    try:
        source = source.resolve()
        targets = (destination.resolve(), destination.with_suffix(".json").resolve())
        for target in targets:
            if target == source or (target.exists() and source.exists() and target.samefile(source)):
                raise InputError("Путь результата совпадает с исходным документом.")
            if target.exists() and not target.is_file():
                raise InputError("Путь результата указывает на каталог или специальный файл.")
        if targets[0] == targets[1] or (
            all(target.exists() for target in targets) and targets[0].samefile(targets[1])
        ):
            raise InputError("Пути Markdown и JSON должны быть разными файлами.")
        if targets[0].parent != targets[1].parent:
            raise InputError("Markdown и JSON должны сохраняться в один каталог.")
        return targets
    except (OSError, RuntimeError):
        raise InputError("Не удалось разрешить путь к результату.") from None


def _temporary(folder: Path, text: str | None = None) -> Path:
    with tempfile.NamedTemporaryFile(
        dir=folder, prefix=".audit-", suffix=".tmp",
        mode="w", encoding="utf-8", newline="\n", delete=False,
    ) as handle:
        path = Path(handle.name)
        try:
            if text is not None:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            path.unlink(missing_ok=True)
            raise
        return path


def write_reports(report: AuditReport, markdown: Path, sidecar: Path) -> None:
    folder = markdown.parent
    lock = folder / f".{markdown.stem}.audit.lock"
    temporary = []
    acquired = False
    try:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise InputError("Этот путь отчёта занят. Проверьте, выполняется ли другой прогон.") from None
        acquired = True
        os.close(fd)

        md_temp = _temporary(folder, render_markdown(report))
        temporary.append(md_temp)
        json_temp = _temporary(folder, report.model_dump_json(indent=2) + "\n")
        temporary.append(json_temp)
        backup = None
        if sidecar.exists():
            backup = _temporary(folder)
            temporary.append(backup)
            shutil.copyfile(sidecar, backup)

        os.replace(json_temp, sidecar)
        try:
            # The Markdown is the completion marker. Both formats carry the same run ID.
            os.replace(md_temp, markdown)
        except BaseException:
            if backup:
                os.replace(backup, sidecar)
            else:
                sidecar.unlink(missing_ok=True)
            raise
    except OSError:
        raise InputError("Не удалось сохранить комплект Markdown и JSON.") from None
    finally:
        for path in temporary:
            path.unlink(missing_ok=True)
        if acquired:
            lock.unlink(missing_ok=True)
