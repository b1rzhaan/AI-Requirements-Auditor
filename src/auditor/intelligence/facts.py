from dataclasses import dataclass
from decimal import Decimal
import json
import re
from typing import Literal

from auditor.schemas import Document, QuoteRef, Requirement, SourceBlock


@dataclass(frozen=True)
class Operation:
    method: str
    path: str | None
    block: SourceBlock
    section: tuple[str, ...]


@dataclass(frozen=True)
class Field:
    name: str
    value_type: str
    unit: str | None
    side: str
    block: SourceBlock
    operation: Operation | None


@dataclass(frozen=True)
class Limit:
    name: str
    lower: Decimal | None
    upper: Decimal | None
    lower_closed: bool
    upper_closed: bool
    unit: str | None
    block: SourceBlock
    quote: str

    def accepts(self, value: Decimal) -> bool:
        if self.lower is not None and (value < self.lower or value == self.lower and not self.lower_closed):
            return False
        if self.upper is not None and (value > self.upper or value == self.upper and not self.upper_closed):
            return False
        return True


@dataclass(frozen=True)
class Transition:
    state: str
    event: str
    result: str
    block: SourceBlock
    quote: str


@dataclass(frozen=True)
class Obligation:
    event: str
    action: str
    required: bool
    block: SourceBlock
    quote: str


_METHODS = r"GET|HEAD|OPTIONS|TRACE|POST|PUT|PATCH|DELETE"
_PATH = r"/[A-Za-z0-9][A-Za-z0-9_./{}:-]*"
_DIRECT = re.compile(r"\b(" + _METHODS + r")\s+`?(" + _PATH + r")(?=[\s`|,;.]|$)")
_METHOD_FIELD = {"method", "http method", "rest type", "метод", "http-метод", "тип rest"}
_PATH_FIELD = {"url", "path", "request url", "endpoint", "путь", "адрес запроса", "эндпоинт"}
_TABLE_GENERIC = {"общие параметры", "параметры операции", "метод", "overview", "operation parameters"}
_MUTATION = re.compile(
    r"\b(сохран(?:ить|яет|ение)|замен(?:ить|яет|а)|обнов(?:ить|ляет|ление)|удал(?:ить|яет|ение)"
    r"|созда(?:ть|ёт|ет|ние)|записа(?:ть|л)|записывает|измен(?:ить|яет|ение)|"
    r"(?:write|save|replace|delete|update|insert|create|mutate)(?:s|d)?)\b", re.I
)
_NEGATION = re.compile(r"\b(?:не (?:меняет|изменяет|сохраняет|удаляет|обновляет)|read[- ]only|do(?:es)? not)\b", re.I)
_NAME = r"[A-Za-zА-Яа-яЁё_][A-Za-zА-Яа-яЁё0-9_.-]{0,60}"
_TYPE = r"integer|int|строка|string|bool(?:ean)?|number|decimal|число|объект|object|массив|array|целое|логическое"
_TYPES = {
    "integer": "integer", "int": "integer", "целое": "integer",
    "string": "string", "строка": "string",
    "boolean": "boolean", "bool": "boolean", "логическое": "boolean",
    "number": "number", "decimal": "number", "число": "number",
    "object": "object", "объект": "object", "array": "array", "массив": "array",
}
_FIELD = re.compile(
    r"^\s*(?:[-*]\s+)?(?:поле|field|параметр|parameter)?\s*`?(?P<name>" + _NAME +
    r")`?\s*[:—–]\s*(?P<type>" + _TYPE + r")\b", re.I,
)
_UNIT_PATTERN = (
    r"₸|KZT|тенге|тиын(?:а|ов|ах)?|\$|USD|доллар(?:а|ов|ах)?|EUR|евро|"
    r"миллисекунд(?:а|ы|ах)?|ms|мс|секунд(?:а|ы|ах)?|seconds?|sec|"
    r"минут(?:а|ы|ах)?|minutes?|min|байт(?:а|ов|ах)?|bytes?|KB|кб|%"
)
_UNIT = re.compile(r"(?<!\w)(?:" + _UNIT_PATTERN + r")(?!\w)", re.I)
_DECIMAL = r"-?\d{1,12}(?:[ \u00A0\u202F]\d{3})*(?:[.,]\d{1,6})?"
_RANGE = re.compile(
    r"(?P<name>(?:" + _NAME + r"))\s*(?:(?:должен\s+)?(?:быть|составляет)\s+)?[:=]?\s*"
    r"(?:от|from)\s+(?P<lo>" + _DECIMAL + r")\s+(?:до|to)\s+(?P<hi>" + _DECIMAL +
    r")\s*(?P<unit>" + _UNIT_PATTERN + r")?(?!\w)", re.I
)
_BOUND = re.compile(
    r"(?P<name>(?:" + _NAME + r"))`?\s*(?:(?:долж(?:ен|на|но)\s+)?(?:быть|be)\s+|"
    r"must\s+(?:be\s+)?|should\s+(?:be\s+)?)?[:=]?\s*"
    r"(?P<op>>=|<=|≥|≤|>|<|не менее|не более|не превышает|меньше|больше|at least|at most)\s*"
    r"(?P<value>" + _DECIMAL + r")\s*(?P<unit>" + _UNIT_PATTERN + r")?(?!\w)", re.I,
)
_TRANSITION = re.compile(
    r"(?P<before>" + _NAME + r")\s*--+\s*(?P<event>" + _NAME + r")\s*--+>\s*(?P<after>" + _NAME + r")",
    re.I,
)
_NATURAL_TRANSITION = re.compile(
    r"(?:при событии|on event)\s+`?(?P<event>" + _NAME + r")`?\s+"
    r"(?:из состояния|from state)\s+`?(?P<before>" + _NAME + r")`?\s+"
    r"(?:в состояние|to state)\s+`?(?P<after>" + _NAME + r")`?", re.I,
)
_OBLIGATION = re.compile(
    r"(?:при\s+|если\s+|when\s+|if\s+)(?P<event>[^,.;\n]{2,90})[,;]\s*"
    r"(?:система|сервис|приложение|(?:the )?system|service|application)\s+"
    r"(?P<polarity>не долж(?:ен|на|но)|долж(?:ен|на|но)|must not|must)\s+"
    r"(?P<action>[^.!?;\r\n]{2,110})", re.I,
)


def canonical(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


def cells(block: SourceBlock) -> list[str]:
    if block.kind not in {"table_header", "table_row"}:
        return []
    return [cell.strip().strip("*` ").strip() for cell in re.split(r"(?<!\\)\|", block.text.strip("| "))]


def ref(block: SourceBlock, text: str | None = None) -> QuoteRef:
    return QuoteRef(block_id=block.id, quote=text if text is not None else block.text)


def requirement_ids(requirements: list[Requirement], *blocks: SourceBlock) -> list[str]:
    ids = {block.id for block in blocks}
    return [r.id for r in requirements if any(e.block_id in ids for e in r.evidence)]


def operations(document: Document) -> list[Operation]:
    result: list[Operation] = []
    for block in document.blocks:
        if block.kind == "code":
            continue
        section = tuple(block.section)
        direct = _DIRECT.search(block.text)
        if direct:
            result.append(Operation(direct[1], direct[2].rstrip("."), block, section))
            continue
        row = cells(block)
        if len(row) < 2 or canonical(row[0]) not in _METHOD_FIELD or not re.fullmatch(_METHODS, row[1]):
            continue
        paths = {
            path
            for candidate in document.blocks
            if candidate.section == block.section
            and len(parts := cells(candidate)) > 1
            and canonical(parts[0]) in _PATH_FIELD
            for path in re.findall(_PATH, parts[1])
        }
        if section and canonical(section[-1]) in _TABLE_GENERIC:
            section = section[:-1]
        result.append(Operation(row[1], next(iter(paths)) if len(paths) == 1 else None, block, section))
    return result


def operation_for(block: SourceBlock, declarations: list[Operation]) -> Operation | None:
    same_section = [
        op for op in declarations
        if op.section and tuple(block.section[:len(op.section)]) == op.section
    ]
    if not same_section:
        return None
    depth = max(len(op.section) for op in same_section)
    nearest = [op for op in same_section if len(op.section) == depth]
    if len(nearest) == 1:
        return nearest[0]
    exact = [op for op in nearest if op.path and op.path in block.text]
    return exact[0] if len(exact) == 1 else None


def mutates(block: SourceBlock) -> bool:
    return block.kind != "code" and bool(_MUTATION.search(block.text) and not _NEGATION.search(block.text))


def _side(block: SourceBlock) -> str:
    # Request and response contracts routinely represent a field in distinct formats.
    for heading in reversed(block.section):
        heading = canonical(heading)
        if re.search(r"ответ|результат|response|output", heading):
            return "response"
        if re.search(r"запрос|request|query|input|path parameter", heading):
            return "request"
    return "unspecified"


def unit(text: str) -> str | None:
    match = _UNIT.search(text)
    if match is None:
        return None
    return canonical(match[0])


def fields(document: Document, declarations: list[Operation]) -> list[Field]:
    headers = {block.table_id: [canonical(s) for s in cells(block)] for block in document.blocks
               if block.kind == "table_header" and block.table_id}
    name_headings = {"parameter", "поле", "field", "параметр", "name", "имя"}
    type_headings = {"format", "type", "тип", "формат", "data type", "тип данных"}
    result = []
    for block in document.blocks:
        row = cells(block)
        header = headers.get(block.table_id, [])
        name_indexes = [i for i, name in enumerate(header) if name in name_headings]
        type_indexes = [i for i, name in enumerate(header) if name in type_headings]
        if row and name_indexes and type_indexes and max(name_indexes[0], type_indexes[0]) < len(row):
            name, raw_type = row[name_indexes[0]], row[type_indexes[0]]
            candidate = re.match(_TYPE + r"\b", raw_type, re.I)
        elif block.kind not in {"table_row", "table_header", "code"} and (match := _FIELD.match(block.text)):
            name, candidate = match["name"], re.match(_TYPE, match["type"], re.I)
        else:
            continue
        if candidate and re.fullmatch(_NAME, name):
            result.append(Field(
                name, _TYPES[canonical(candidate[0])], unit(block.text),
                _side(block), block, operation_for(block, declarations),
            ))
    return result


def json_examples(document: Document, declarations: list[Operation]):
    for block in document.blocks:
        lines = block.text.splitlines()
        if block.kind != "code" or len(lines) < 3 or not re.match(r"^\s*(?:```|~~~)\s*json\s*$", lines[0], re.I):
            continue
        try:
            payload = json.loads("\n".join(lines[1:-1]))
        except ValueError:
            continue
        side = _side(block)
        if isinstance(payload, dict) and side != "unspecified":
            yield block, operation_for(block, declarations), side, payload


def decimal(token: str) -> Decimal:
    return Decimal(re.sub(r"\s", "", token).replace(",", "."))


def limits(document: Document) -> list[Limit]:
    result: list[Limit] = []
    for block in document.blocks:
        if block.kind == "code":
            continue
        for match in _RANGE.finditer(block.text):
            result.append(Limit(
                canonical(match["name"]), decimal(match["lo"]), decimal(match["hi"]),
                True, True, canonical(match["unit"]) if match["unit"] else None, block, match[0].strip(),
            ))
        for match in _BOUND.finditer(block.text):
            op, value = canonical(match["op"]), decimal(match["value"])
            lower = op in {">", ">=", "≥", "не менее", "больше", "at least"}
            inclusive = op not in {">", "<", "меньше", "больше"}
            result.append(Limit(
                canonical(match["name"]), value if lower else None, None if lower else value,
                inclusive if lower else False, False if lower else inclusive,
                canonical(match["unit"]) if match["unit"] else None, block, match[0].strip(),
            ))
    return result


def transitions(document: Document) -> list[Transition]:
    return [
        Transition(canonical(m["before"]), canonical(m["event"]), canonical(m["after"]), block, m[0])
        for block in document.blocks for rule in (_TRANSITION, _NATURAL_TRANSITION)
        for m in rule.finditer(block.text)
    ]


def obligations(document: Document) -> list[Obligation]:
    return [
        Obligation(canonical(m["event"]), canonical(m["action"]),
                   not m["polarity"].lower().startswith("не") and not m["polarity"].lower().endswith("not"),
                   block, m[0])
        for block in document.blocks if block.kind != "code" for m in _OBLIGATION.finditer(block.text)
    ]
