from collections import defaultdict
from decimal import Decimal
from itertools import combinations

from auditor.evidence import SourceIndex
from auditor.schemas import Document, Finding, Requirement, SourceBlock

from .facts import obligations, limits, ref, requirement_ids, transitions
from .periods import calendar_cases, duplicate_rules, history_cases
from .rules import canonical_limit, incompatible_limits


def _label(number: Decimal) -> str:
    return format(number, "f")


def simulate(document: Document, requirements: list[Requirement], findings: list[Finding]) -> list[dict]:
    """Replay finite source-backed bounds, policy decisions and explicit state transitions."""
    scenarios: list[dict] = []
    source_index = SourceIndex(document)

    def add(
        title: str, kind: str, status: str, given: dict, steps: list[dict],
        outcomes: list[dict], blocks: list[SourceBlock], consequence: str,
    ) -> None:
        ext = []
        for block in {block.id: block for block in blocks}.values():
            if (span := source_index.locate(ref(block))) is not None:
                ext.append(span.model_dump(mode="json"))
        scenarios.append({
            "id": f"S{len(scenarios) + 1:03}",
            "title": title,
            "kind": kind,
            "status": status,
            "given": given,
            "steps": steps,
            "outcomes": outcomes,
            "requirement_ids": requirement_ids(requirements, *blocks),
            "related_findings": [
                item.id for item in findings
                if {e.block_id for e in item.evidence} & {block.id for block in blocks}
            ],
            "evidence": ext,
            "consequence": consequence,
        })

    for condition in limits(document):
        values = [end for end in (condition.lower, condition.upper) if end is not None]
        if not values:
            continue
        # The finest unit explicitly written in a bound determines a repeatable test step.
        step = Decimal(10) ** min(v.as_tuple().exponent for v in values)
        inputs = sorted({candidate for value in values for candidate in (value - step, value, value + step)})
        outcomes = [{"input": _label(value), "accepted": condition.accepts(value)} for value in inputs]
        invalid = incompatible_limits(canonical_limit(condition), canonical_limit(condition))
        add(
            f"Границы условия «{condition.name}»", "boundary", "conflict" if invalid else "replayed",
            {"variable": condition.name, "unit": condition.unit},
            [{"action": "Проверить значение на границе и по обе стороны", "delta": _label(step)}],
            outcomes, [condition.block],
            "Условие исключает все значения." if invalid else "Набор тестов различает допустимые и отклоняемые значения.",
        )

    groups = defaultdict(list)
    for transition in transitions(document):
        groups[(tuple(transition.block.section), transition.state, transition.event)].append(transition)
    for (_, state, event), branches in groups.items():
        alternatives = sorted({transition.result for transition in branches})
        conflict = len(alternatives) > 1
        add(
            f"Переход «{state}» при событии «{event}»", "state_transition",
            "conflict" if conflict else "replayed", {"state": state, "event": event},
            [{"action": "Применить событие", "value": event}, {"action": "Сравнить конечные состояния"}],
            [{"next_state": outcome} for outcome in alternatives], [t.block for t in branches],
            "Реализации могут выбрать разные состояния." if conflict else "Переход детерминирован для указанного условия.",
        )

    groups = defaultdict(list)
    for obligation in obligations(document):
        groups[(tuple(obligation.block.section), obligation.event, obligation.action)].append(obligation)
    for (_, event, action), branches in groups.items():
        outcomes = sorted({branch.required for branch in branches})
        if len(outcomes) > 1:
            add(
                f"Варианты правила при «{event}»", "policy_conflict", "conflict",
                {"event": event, "operation": action}, [{"action": "Применить каждое правило отдельно"}],
                [{"operation_allowed": allowed} for allowed in outcomes], [b.block for b in branches],
                "При одинаковом входе требования дают противоположные решения.",
            )

    bound_groups = defaultdict(list)
    for condition in limits(document):
        normalized = canonical_limit(condition)
        bound_groups[(tuple(condition.block.section), condition.name, normalized.unit)].append(normalized)
    for (_, name, label), group in bound_groups.items():
        for left, right in combinations(group, 2):
            if not incompatible_limits(left, right) or left.quote == right.quote:
                continue
            values = sorted({v for v in (left.lower, left.upper, right.lower, right.upper) if v is not None})
            add(
                f"Совместимость границ «{name}»", "boundary_conflict", "conflict",
                {"variable": name, "normalized_unit": label}, [{"action": "Проверить обе системы ограничений"}],
                [{"input": _label(value), "left_accepts": left.accepts(value), "right_accepts": right.accepts(value)}
                 for value in values], [left.block, right.block],
                "Пересечение ограничений пусто. Проверки граничных значений иллюстрируют различие.",
            )
    for case in calendar_cases(document):
        conflict = case.replayed_month != case.expected_month
        add(
            "Событие и обработка в разных календарных периодах", "calendar_boundary",
            "conflict" if conflict else "replayed",
            {"occurrence_month": case.occurrence_month, "processing_month": case.processing_month,
             "basis": case.basis},
            [{"action": "Применить указанный в правиле источник даты"},
             {"action": "Сопоставить с ожидаемым отчётным месяцем"}],
            [{"declared_rule_month": case.replayed_month, "acceptance_month": case.expected_month}],
            [case.rule, case.example],
            "Правило и критерий приёмки дадут разные итоги периода." if conflict
            else "Отчётный период по правилу совпадает с критерием приёмки.",
        )
    for cap, changed, effect, period in history_cases(document):
        # Both interpretations start after the event has already emitted one effect.
        already_emitted, trigger_after_change, max_per_period = 1, True, 1
        obey_limit = trigger_after_change and already_emitted < max_per_period
        add(
            f"Повтор: {effect} после изменения настройки", "state_policy_alternatives", "review_required",
            {"period": period, "already_emitted": already_emitted, "limit": max_per_period},
            [{"action": "Изменить настройку внутри текущего периода"},
             {"action": "Повторно выполнить условие запуска"}],
            [{"interpretation": "Сохраняется лимит периода", "emit": obey_limit,
              "period_count": already_emitted + int(obey_limit)},
             {"interpretation": "История обнуляется при изменении настройки", "emit": trigger_after_change,
              "period_count": already_emitted + int(trigger_after_change)}],
            [cap, changed], "Неуточнённый приоритет влияет на повтор действия.",
        )
    for block in duplicate_rules(document):
        sequence = ("same_event_id", "same_event_id")
        seen: set[str] = set()
        outcomes = []
        for delivery, event_id in enumerate(sequence, 1):
            applied = event_id not in seen
            seen.add(event_id)
            outcomes.append({"delivery": delivery, "apply": applied, "applied_event_count": len(seen)})
        add(
            "Повторная доставка одного события", "duplicate_delivery", "replayed",
            {"sequence": list(sequence)}, [{"action": "Учесть каждое событие единожды"}],
            outcomes, [block], "Повторяется доставка, число учтённых событий остаётся прежним.",
        )
    return scenarios
