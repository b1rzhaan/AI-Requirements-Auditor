from dataclasses import asdict, dataclass
import re

from auditor.evidence import SourceIndex
from auditor.schemas import Document, Requirement

from .facts import canonical, ref, requirement_ids

CORPUS_VERSION = "technical-2026.11-v1"


@dataclass(frozen=True)
class Provision:
    id: str
    title: str
    publisher: str
    version: str
    section: str
    url: str
    scope: str
    summary: str
    keywords: tuple[str, ...]


_PROVISIONS = (
    Provision(
        "rfc9110.safe-methods", "RFC 9110. Безопасные методы", "IETF", "2022-06", "9.2.1",
        "https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.1", "http_method",
        "Клиент вправе считать семантику GET, HEAD, OPTIONS и TRACE предназначенной для чтения.",
        ("get", "head", "options", "trace", "http-метод", "rest type"),
    ),
    Provision(
        "rfc9110.idempotency", "RFC 9110. Идемпотентность", "IETF", "2022-06", "9.2.2",
        "https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2", "http_method",
        "Для идемпотентного HTTP-метода повтор запроса должен иметь тот же предполагаемый эффект.",
        ("идемпотентность", "idempotency", "повтор запроса"),
    ),
    Provision(
        "rfc9110.forbidden", "RFC 9110. Отказ в доступе", "IETF", "2022-06", "15.5.4",
        "https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.4", "http_status",
        "Сервер вправе вернуть 404 для сокрытия существования ресурса, доступ к которому запрещён.",
        ("403", "forbidden", "404", "отказ в доступе"),
    ),
    Provision(
        "rfc8259.values", "RFC 8259. Типы JSON", "IETF", "2017-12", "3",
        "https://www.rfc-editor.org/rfc/rfc8259.html#section-3", "json",
        "Строки, числа, логические значения, null, объекты и массивы различаются при сериализации JSON.",
        ("json", "application/json", "json schema"),
    ),
)


def knowledge(document: Document, requirements: list[Requirement]) -> dict:
    """Retrieve only attributed technical provisions from an immutable, local catalogue."""
    source_index = SourceIndex(document)
    ranked = []
    for provision in _PROVISIONS:
        keywords = [re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)") for term in provision.keywords]
        scored = [
            (sum(bool(term.search(canonical(block.text))) for term in keywords), block)
            for block in document.blocks if block.kind != "heading"
        ]
        matches = [block for score, block in sorted(scored, key=lambda item: -item[0]) if score][:3]
        if not matches:
            continue
        data = asdict(provision)
        del data["keywords"]
        data["corpus_version"] = CORPUS_VERSION
        data["rights"] = "Публичный первичный источник. В каталоге используется краткий пересказ."
        data["evidence"] = [
            span.model_dump(mode="json") for block in matches
            if (span := source_index.locate(ref(block))) is not None
        ]
        data["requirement_ids"] = requirement_ids(requirements, *matches)
        ranked.append((sum(score for score, _ in scored), data))
    sources = [data for _, data in sorted(ranked, key=lambda item: -item[0])]
    return {
        "version": CORPUS_VERSION,
        "status": "not_checked",
        "sources": sources,
        "checks": [
            {"scope": "banking", "status": "not_checked", "explanation": "Разрешённые банковские нормы не загружены."},
            {"scope": "iso_ieee", "status": "not_checked", "explanation": "Лицензированный текст стандартов отсутствует."},
            {
                "scope": "technical_http_json",
                "status": "checked" if sources else "not_applicable",
                "explanation": "Поиск по локальному каталогу HTTP и JSON. Применимость проверяется отдельными правилами.",
            },
        ],
    }
