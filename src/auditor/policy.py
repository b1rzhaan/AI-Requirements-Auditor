import re

from auditor.errors import PolicyError
from auditor.schemas import Classification, Document

# SHA-256 of the organizer's public document, in the original LF and Git CRLF forms.
ORGANIZER_DIGESTS = frozenset({
    "8c2b35d617f1629bef0871ec058658b51b2dc093b75eadb3cb59487f4e7da6b5",
    "e7dae55e5453a250d93e335f5ff9c7f775f4457ccddd333f4a67e47b20d74381",
})

_SECRET = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    r"|(?<![\w-])(?:sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{24,}|"
    r"sk-ant-[A-Za-z0-9_-]{24,}|gsk_[A-Za-z0-9_-]{30,}|AKIA[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{35})(?![\w-])"
)


def authorize_external(document: Document, classification: Classification | None) -> Classification:
    if classification is None:
        classification = (
            Classification.PUBLIC
            if document.sha256 in ORGANIZER_DIGESTS
            else Classification.UNKNOWN
        )
    if classification not in {Classification.PUBLIC, Classification.SYNTHETIC}:
        raise PolicyError(
            "Передача во внешний API заблокирована для неизвестного или конфиденциального класса. "
            "Если файл действительно публичный или синтетический, явно укажите его класс."
        )
    if any(_SECRET.search(block.text) for block in document.blocks):
        raise PolicyError("Передача заблокирована: в исходном тексте обнаружен признак секрета.")
    return classification
