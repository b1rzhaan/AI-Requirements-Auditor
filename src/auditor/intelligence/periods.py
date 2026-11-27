from dataclasses import dataclass
import re

from auditor.schemas import Document, SourceBlock

from .facts import canonical, cells


_MONTHS = [
    ("января", "январск", "january"), ("февраля", "февральск", "february"),
    ("марта", "мартовск", "march"), ("апреля", "апрельск", "april"),
    ("мая", "майск", "may"), ("июня", "июньск", "june"),
    ("июля", "июльск", "july"), ("августа", "августовск", "august"),
    ("сентября", "сентябрьск", "september"), ("октября", "октябрьск", "october"),
    ("ноября", "ноябрьск", "november"), ("декабря", "декабрьск", "december"),
]
_MONTH_DATE = {spelling: i for i, (ru, _, en) in enumerate(_MONTHS, 1) for spelling in (ru, en)}
_MONTH_PERIOD = {spelling: i for i, (_, adj, en) in enumerate(_MONTHS, 1) for spelling in (adj, en)}
_DATE = re.compile(r"\b(?:0?[1-9]|[12]\d|3[01])\s+(" + "|".join(_MONTH_DATE) + r")\b", re.I)
_PERIOD = re.compile(r"\b(" + "|".join(_MONTH_PERIOD) + r")\w*\s+(?:сч[её]тчик|итог|бюджет|counter|total|bucket)", re.I)
_BASIS = re.compile(
    r"\b(?:месяц|период|(?:reporting )?month)\s+(?:определяется по дате|is based on(?: the)? (?:date of)?)"
    r"\s*(?P<basis>совершения|создания|регистрации|проведения|обработки|occurrence|creation|processing|posting)\b",
    re.I,
)
_PROCESSED = re.compile(r"\b(?:провести|обработать|учесть|оприходовать|process|post|settle)\b", re.I)
_EVENT_GROUPS = (
    re.compile(r"покуп|purchase|заказ|order", re.I),
    re.compile(r"транзакц|transaction|операци|operation|платеж|payment", re.I),
    re.compile(r"событи|event|заявк|request|application", re.I),
)
_CAP = re.compile(
    r"\b(?:максимум|не более|at most|maximum)\s+(?:один|одно|одну|one|1)\s+(?:такой|такое|such)?\s*"
    r"(?P<effect>push|уведомлен\w*|напоминани\w*|notification\w*|reminder\w*)"
    r"(?:\s+(?:за|в|на|per|a))\s+(?:(?:календарный|calendar)\s+)?"
    r"(?P<period>месяц|день|сутки|неделю|month|week|day)\b", re.I,
)
_AFTER_CHANGE = re.compile(r"\b(?:при|после|after|upon)\s+(?:изменени\w*|смен\w*|chang\w*|reset\w*)", re.I)
_HISTORY = re.compile(r"независимо от истории|без уч[её]та истории|regardless of (?:the )?(?:previous |prior )?history", re.I)
_DUPLICATE = re.compile(r"повторн\w*\s+доставк\w*|redelivery|duplicate delivery", re.I)
_UNCHANGED = re.compile(r"сохраняет\s+(?:исходн\w*|прежн\w*)|не меняет|не изменяет|does not change|leaves.{0,45}unchanged", re.I)


@dataclass(frozen=True)
class CalendarCase:
    rule: SourceBlock
    example: SourceBlock
    basis: str
    occurrence_month: int
    processing_month: int
    expected_month: int

    @property
    def replayed_month(self) -> int:
        return self.occurrence_month if self.basis == "occurrence" else self.processing_month


def calendar_cases(document: Document) -> list[CalendarCase]:
    candidates = []
    for block in document.blocks:
        match = _BASIS.search(block.text) if block.kind != "code" else None
        if not match:
            continue
        basis = ("processing" if canonical(match["basis"]) in {"проведения", "обработки", "processing", "posting"}
                 else "occurrence")
        groups = {i for i, rule in enumerate(_EVENT_GROUPS) if rule.search(block.text[match.end():match.end() + 50])}
        if groups:
            candidates.append((block, basis, groups))
    result = []
    for block in document.blocks:
        parts = cells(block)
        if block.kind != "table_row" or len(parts) != 3 or not _PROCESSED.search(parts[1]):
            continue
        occurrence, posted, expected = _DATE.findall(parts[0]), _DATE.findall(parts[1]), _PERIOD.findall(parts[2])
        if len(occurrence) != 1 or len(posted) != 1 or len(expected) != 1:
            continue
        groups = {i for i, rule in enumerate(_EVENT_GROUPS) if rule.search(parts[0])}
        matched = [(rule, basis) for rule, basis, scopes in candidates if scopes & groups]
        if len(matched) != 1:
            continue
        rule, basis = matched[0]
        result.append(CalendarCase(
            rule, block, basis, _MONTH_DATE[canonical(occurrence[0])], _MONTH_DATE[canonical(posted[0])],
            _MONTH_PERIOD[canonical(expected[0])],
        ))
    return result


def _effect_kind(value: str) -> str:
    name = canonical(value)
    if name.startswith(("уведомлен", "notification")):
        return "уведомление"
    if name.startswith(("напоминани", "reminder")):
        return "напоминание"
    return name


def history_cases(document: Document) -> list[tuple[SourceBlock, SourceBlock, str, str]]:
    caps = []
    changed = []
    for block in document.blocks:
        if block.kind in {"code", "table_header"}:
            continue
        if (cap := _CAP.search(block.text)) is not None:
            caps.append((block, _effect_kind(cap["effect"]), canonical(cap["period"])))
        if _AFTER_CHANGE.search(block.text) and _HISTORY.search(block.text):
            changed.append(block)
    result = []
    for cap_block, effect, period in caps:
        for changed_block in changed:
            if cap_block.section != changed_block.section or cap_block.id == changed_block.id:
                continue
            words = {_effect_kind(word) for word in re.findall(r"\w+", changed_block.text)}
            if effect in words:
                result.append((cap_block, changed_block, effect, period))
    return result


def duplicate_rules(document: Document) -> list[SourceBlock]:
    return [block for block in document.blocks if block.kind != "code"
            and _DUPLICATE.search(block.text) and _UNCHANGED.search(block.text)]
