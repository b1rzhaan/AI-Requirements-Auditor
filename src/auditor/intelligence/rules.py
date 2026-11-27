from collections import defaultdict
from dataclasses import replace
from decimal import Decimal
from itertools import combinations
import re
from typing import Iterable

from auditor.schemas import (
    Activity, Document, FindingDraft, FindingKind, QuestionDraft, QuoteRef, Requirement, Severity, SourceBlock,
)

from .facts import (
    Limit, canonical, fields, json_examples, limits, mutates, obligations,
    operation_for, operations, ref, requirement_ids, transitions,
)
from .periods import calendar_cases, history_cases

RULESET_VERSION = "local-rules-v2"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
_STATUS_HEADING = re.compile(r"^\s*(?:#{1,6}\s+)?(?:HTTP\s+)?([1-5]\d{2})(?:[.:—–\-]|\s*$)", re.I)
_RETURNED_STATUS = re.compile(
    r"\b(?:возвраща(?:ется|ет|ть)|returns?|responds with)\s+"
    r"(?:(?:HTTP(?:-статус|\s+status)?|код|статус)\s+)?([1-5]\d{2})\b", re.I,
)
_LIST_IDENTIFIER = re.compile(r"^\s*[-*+]\s+\**[\w]+[-_.–]\d+\**[.:)]?\**\s*")
_EXACT_TIME = re.compile(
    r"\b(?:ровно через|exactly after|after exactly)\s+(\d+(?:[.,]\d+)?)\s+"
    r"(мс|миллисекунд\w*|секунд\w*|минут\w*|час\w*|milliseconds?|seconds?|minutes?|hours?)\b", re.I,
)
_TIME_QUALIFIER = re.compile(r"\b(?:в разумный срок|как можно скорее|as soon as possible|in a reasonable time)\b", re.I)
_TIME_BOUND = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:мс|миллисекунд\w*|секунд\w*|минут\w*|час\w*|milliseconds?|seconds?|minutes?|hours?)\b", re.I)
_UNITS = (
    ("KZT", 100, ("kzt", "тенге", "₸")),
    ("KZT", 1, ("тиын", "тиына", "тиынов", "тиынах")),
    ("USD", 1, ("usd", "$", "доллар", "доллара", "долларов", "долларах")),
    ("EUR", 1, ("eur", "евро")),
    ("duration_ms", 1, ("ms", "мс", "миллисекунд", "миллисекунда", "миллисекунды", "миллисекундах")),
    ("duration_ms", 1000, ("секунд", "секунда", "секунды", "секундах", "seconds", "second", "sec")),
    ("duration_ms", 60000, ("минут", "минута", "минуты", "минутах", "min", "minute", "minutes")),
    ("bytes", 1, ("байт", "байта", "байтов", "байтах", "bytes", "byte")),
    ("bytes", 1000, ("kb", "кб")),
    ("%", 1, ("%",)),
)
_UNIT_MAP = {alias: (family, Decimal(multiplier)) for family, multiplier, aliases in _UNITS for alias in aliases}


def canonical_limit(limit: Limit) -> Limit:
    if not limit.unit:
        return limit
    family, multiplier = _UNIT_MAP.get(limit.unit, (limit.unit, Decimal(1)))
    return replace(
        limit, unit=family,
        lower=limit.lower * multiplier if limit.lower is not None else None,
        upper=limit.upper * multiplier if limit.upper is not None else None,
    )


def incompatible_limits(left: Limit, right: Limit) -> bool:
    if left.unit != right.unit:
        return False
    for lower, upper in ((left, right), (right, left)):
        if lower.lower is None or upper.upper is None:
            continue
        if lower.lower > upper.upper:
            return True
        if lower.lower == upper.upper and not (lower.lower_closed and upper.upper_closed):
            return True
    return False


def _draft(
    requirements: list[Requirement], blocks: tuple[SourceBlock, ...], *,
    kind: FindingKind, explanation: str, recommendation: str, condition: str,
    quotes: list[QuoteRef] | None = None, high: bool = False, supported: bool = True,
) -> FindingDraft:
    return FindingDraft(
        kind=kind,
        severity=Severity.HIGH if high else Severity.MEDIUM,
        requirement_ids=requirement_ids(requirements, *blocks),
        evidence=quotes if quotes is not None else [ref(block) for block in blocks],
        verdict="supported" if supported else "potential",
        explanation=explanation,
        recommendation=recommendation,
        conflict_condition=condition,
        blocked_activities=list(Activity) if high and supported else [],
    )


def _api_findings(document: Document, requirements: list[Requirement]) -> Iterable[FindingDraft]:
    declarations = operations(document)
    status_sections = {}
    status_declarations: dict[tuple[str, ...], list[tuple[SourceBlock, str]]] = {}
    for block in document.blocks:
        section = tuple(block.section)
        if block.kind == "heading" and operation_for(block, declarations) is not None:
            if match := _STATUS_HEADING.match(block.text):
                status_sections[section] = (block, match.group(1))
            continue
        if block.kind == "code" or section not in status_sections:
            continue
        for code in _RETURNED_STATUS.findall(block.text):
            status_declarations.setdefault(section, []).append((block, code))
    for section, (heading, expected) in status_sections.items():
        written = status_declarations.get(section, [])
        codes = {code for _, code in written}
        if len(codes) != 1 or expected in codes:
            continue
        block, actual = max(written, key=lambda pair: bool(requirement_ids(requirements, pair[0])))
        yield _draft(
            requirements, (heading, block), kind=FindingKind.API_INCONSISTENCY,
            explanation=f"Заголовок ответа указывает HTTP {expected}, а описание того же раздела — HTTP {actual}.",
            recommendation="Согласовать заголовок с описанным кодом и отдельно указать условия для других ответов.",
            condition="Код ответа в одном разделе API",
        )
    for op in declarations:
        if op.method not in _SAFE_METHODS:
            continue
        effects = [
            block for block in document.blocks
            if operation_for(block, declarations) == op and mutates(block)
        ]
        if not effects:
            continue
        # A complete explicit behavior step is a stronger citation than a heading or abstract label.
        effect = min(effects, key=lambda block: (
            not bool(requirement_ids(requirements, block)), block.kind == "heading",
            block.kind == "table_row", block.id,
        ))
        quotes = [ref(op.block), ref(effect)]
        if op.block.id == effect.id:
            declaration = " ".join(term for term in (op.method, op.path) if term)
            if declaration not in effect.text:
                continue
            suffix = effect.text.split(declaration, 1)[1].strip()
            if not suffix:
                continue
            quotes = [ref(op.block, declaration), ref(effect, suffix)]
        yield _draft(
            requirements, (op.block, effect), kind=FindingKind.API_INCONSISTENCY,
            explanation=f"Для {op.method} описан изменяющий состояние эффект. Это расходится с семантикой безопасного метода по RFC 9110, §9.2.1.",
            recommendation="Разделить чтение и изменение состояния либо описать операцию изменения подходящим HTTP-методом.",
            condition=f"Заявленный эффект операции {op.method} {op.path or ''}".strip(),
            quotes=quotes, high=True,
        )

    declared = fields(document, declarations)
    same_field = {}
    for field in declared:
        if field.side == "unspecified":
            continue
        context = field.operation.block.id if field.operation else tuple(field.block.section[:-1])
        if context:
            same_field.setdefault((context, field.side, field.name), []).append(field)
    for (_, side, name), group in same_field.items():
        for left, right in combinations(group, 2):
            sides = (left.block, right.block)
            types = {left.value_type, right.value_type}
            if len(types) > 1 and types != {"integer", "number"}:
                yield _draft(
                    requirements, sides, kind=FindingKind.API_INCONSISTENCY,
                    explanation=f"Для поля {name} в одном направлении заданы разные типы: {left.value_type} и {right.value_type}.",
                    recommendation="Зафиксировать один тип или явно описать различающиеся схемы.",
                    condition=f"Поле {name}, направление {side}",
                )
            if not left.unit or not right.unit or left.unit == right.unit:
                continue
            left_family = _UNIT_MAP.get(left.unit, (left.unit,))[0]
            right_family = _UNIT_MAP.get(right.unit, (right.unit,))[0]
            distinct = left_family != right_family
            yield _draft(
                requirements, sides, kind=FindingKind.API_INCONSISTENCY,
                explanation=f"Для поля {name} в одном направлении заявлены единицы «{left.unit}» и «{right.unit}».",
                recommendation="Указать единицу в каждой ссылающейся схеме и явно зафиксировать преобразование, если оно предусмотрено.",
                condition=f"Единицы поля {name}, направление {side}",
                supported=distinct,
            )

    for example, operation, side, body in json_examples(document, declarations):
        for field in declared:
            same_contract = (
                operation is not None and field.operation == operation
                or operation is None and field.operation is None and field.block.section == example.section
            )
            if not same_contract or field.side != side or field.name not in body:
                continue
            value = body[field.name]
            if type(value) is bool:
                observed = "boolean"
            elif type(value) is int or type(value) is float and value.is_integer():
                observed = "integer"
            elif type(value) is float:
                observed = "number"
            else:
                observed = {str: "string", list: "array", dict: "object", type(None): "null"}[type(value)]
            # JSON permits implementations to distinguish integer and number only when the
            # contract specifies an additional representation constraint.
            if observed == field.value_type or field.value_type == "number" and observed == "integer":
                continue
            yield _draft(
                requirements, (field.block, example), kind=FindingKind.API_INCONSISTENCY,
                explanation=f"Объявленный тип поля {field.name} — {field.value_type}, в примере JSON — {observed}.",
                recommendation="Согласовать тип поля в схеме и в примере JSON.",
                condition=f"Пример {side} для поля {field.name}",
            )


def analyze_rules(document: Document, requirements: list[Requirement]) -> list[FindingDraft]:
    """Derive only exact-source findings using explicitly comparable statements."""
    result = list(_api_findings(document, requirements))
    exact_times = defaultdict(list)
    covered_blocks = {span.block_id for item in requirements for span in item.evidence}
    timed_sections = {tuple(block.section) for block in document.blocks
                      if block.kind != "code" and _TIME_BOUND.search(block.text)}
    for block in document.blocks:
        if block.kind not in {"list", "paragraph"} or block.id not in covered_blocks:
            continue
        body = canonical(_LIST_IDENTIFIER.sub("", block.text))
        if match := _EXACT_TIME.search(body):
            if not re.search(r"\b(?:не|not|кроме|except|или|or)\b", body):
                key = (tuple(block.section), body[:match.start(1)], body[match.end(1):])
                exact_times[key].append((block, Decimal(match[1].replace(",", "."))))
        if (_TIME_QUALIFIER.search(body) and tuple(block.section) not in timed_sections
                and not re.search(r"\b(?:см\.|секци\w*|раздел\w*|section|specified in)\b", body)):
            result.append(_draft(
                requirements, (block,), kind=FindingKind.UNVERIFIABLE,
                explanation="Формулировка срока относительна. В том же разделе отсутствует измеримое ограничение времени.",
                recommendation="Задать измеримый предел и событие, от которого отсчитывается срок.",
                condition="Срок выполнения операции",
            ))
    for group in exact_times.values():
        for (left, left_value), (right, right_value) in combinations(group, 2):
            if left_value == right_value:
                continue
            result.append(_draft(
                requirements, (left, right), kind=FindingKind.CONTRADICTION,
                explanation=f"При одинаковом условии указан один эффект с разным точным временем: {left_value} и {right_value}.",
                recommendation="Зафиксировать одно время эффекта либо явно разделить случаи.",
                condition="Одинаковый вход и эффект с двумя точными сроками", high=True,
            ))
    bounds = limits(document)
    normalized = [canonical_limit(bound) for bound in bounds]
    for condition in normalized:
        if incompatible_limits(condition, condition):
            result.append(_draft(
                requirements, (condition.block,), kind=FindingKind.INFEASIBLE, high=True,
                explanation=f"По условию «{condition.name}» допустимый диапазон пуст.",
                recommendation="Исправить границы диапазона и привести проверяемые примеры.",
                condition=f"Диапазон {condition.name}", quotes=[ref(condition.block, condition.quote)],
            ))
    for left, right in combinations(normalized, 2):
        if (left.block.section == right.block.section and left.name == right.name
                and left.quote != right.quote and incompatible_limits(left, right)):
            result.append(_draft(
                requirements, (left.block, right.block), kind=FindingKind.CONTRADICTION, high=True,
                explanation=f"Ограничения для «{left.name}» не имеют общего допустимого значения.",
                recommendation="Согласовать границы одного условия или явно разделить области его действия.",
                condition=f"Ограничение {left.name} в одном разделе",
                quotes=[ref(left.block, left.quote), ref(right.block, right.quote)],
            ))
    for left, right in combinations(transitions(document), 2):
        if (left.block.section == right.block.section and left.state == right.state
                and left.event == right.event and left.result != right.result):
            result.append(_draft(
                requirements, (left.block, right.block), kind=FindingKind.CONTRADICTION, high=True,
                explanation=f"Из состояния «{left.state}» событие «{left.event}» приводит к двум разным состояниям.",
                recommendation="Развести переходы взаимоисключающими условиями или выбрать один исход.",
                condition=f"{left.state}, событие {left.event}",
                quotes=[ref(left.block, left.quote), ref(right.block, right.quote)],
            ))
    for left, right in combinations(obligations(document), 2):
        if (left.block.section == right.block.section and left.event == right.event
                and left.action == right.action and left.required != right.required):
            result.append(_draft(
                requirements, (left.block, right.block), kind=FindingKind.CONTRADICTION, high=True,
                explanation=f"При «{left.event}» документ одновременно требует и запрещает «{left.action}».",
                recommendation="Указать одно правило для этих условий либо явно разделить исключения.",
                condition=f"Условие «{left.event}»",
                quotes=[ref(left.block, left.quote), ref(right.block, right.quote)],
            ))
    for case in calendar_cases(document):
        if case.replayed_month != case.expected_month:
            result.append(_draft(
                requirements, (case.rule, case.example), kind=FindingKind.CONTRADICTION, high=True,
                explanation=f"Правило относит событие к месяцу №{case.replayed_month}, а пример — к месяцу №{case.expected_month}.",
                recommendation="Уточнить дату, по которой событие относится к периоду, и исправить ожидаемый результат.",
                condition="Дата события и его обработки приходятся на разные месяцы",
            ))
    for limit, change, effect, period in history_cases(document):
        result.append(_draft(
            requirements, (limit, change), kind=FindingKind.CONTRADICTION,
            explanation=f"После изменения настройки правило исключает учёт истории. Неясно, продолжает ли действовать лимит на {effect} за {period}.",
            recommendation="Задать приоритет правил и явно описать повторное событие после изменения настройки в том же периоде.",
            condition="Действие уже было выполнено в текущем периоде, настройка изменена и условие снова выполнено",
            supported=False,
        ))
    return result


def policy_questions(document: Document, requirements: list[Requirement]) -> list[QuestionDraft]:
    return [
        QuestionDraft(
            requirement_ids=requirement_ids(requirements, cap, change),
            evidence=[ref(cap), ref(change)],
            question=(f"Действует ли лимит на «{effect}» после изменения настройки, если в том же периоде "
                      "действие уже выполнено и условие срабатывает снова?"),
            impact="Ответ определяет, подавлять ли повторное действие в том же периоде, и задаёт ожидаемый результат теста.",
        )
        for cap, change, effect, _ in history_cases(document)
    ]
