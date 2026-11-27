import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from pydantic import ValidationError

from auditor.errors import InputError
from auditor.ingest.markdown import parse_markdown
from auditor.schemas import Document, SourceBlock

MAX_FILE_BYTES = 12 * 1024 * 1024
MAX_PDF_PAGES = 100
MAX_SOURCE_CHARS = 90_000
PDF_TIMEOUT_SECONDS = 30
_PDF_ERRORS = {
    "pages": f"PDF содержит больше {MAX_PDF_PAGES} страниц.",
    "encrypted": "PDF защищён паролем. Подайте доступную для чтения копию.",
    "invalid": "PDF повреждён либо его текстовая структура не читается.",
    "memory": "PDF превысил лимит памяти извлечения.",
    "text_limit": "Объём текста PDF превышает лимит профиля core.",
}


def _parse_pdf(raw: bytes) -> tuple[list[SourceBlock], list[int], int]:
    if not raw.startswith(b"%PDF-"):
        raise InputError("Файл с расширением .pdf не содержит сигнатуру PDF.")
    env = {
        key: os.environ[key]
        for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR")
        if key in os.environ
    }
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-m", "auditor.ingest.pdf_worker", str(MAX_PDF_PAGES)],
            input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, timeout=PDF_TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired:
        raise InputError("Чтение PDF превысило лимит времени.") from None
    except OSError:
        raise InputError("Не удалось запустить процесс чтения PDF.") from None
    if proc.returncode:
        raise InputError("Процесс чтения PDF завершился с ошибкой.")
    try:
        result = json.loads(proc.stdout)
        if "error" in result:
            raise InputError(_PDF_ERRORS.get(result["error"], _PDF_ERRORS["invalid"]))
        blocks = [SourceBlock.model_validate(block) for block in result["blocks"]]
        return blocks, result["unreadable_pages"], result["page_count"]
    except (ValueError, KeyError, TypeError, ValidationError):
        raise InputError("Не удалось прочитать результат PDF-парсера.") from None


def read_document(path: Path) -> Document:
    suffix = path.suffix.lower()
    if suffix not in {".pdf", ".md", ".markdown"}:
        raise InputError("Поддерживаются файлы PDF и Markdown (.md, .markdown).")
    try:
        if not path.is_file():
            raise InputError("Входной путь должен указывать на обычный файл.")
        with path.open("rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise InputError("Не удалось открыть входной файл.") from None
    if not raw or len(raw) > MAX_FILE_BYTES:
        raise InputError("Входной файл пуст или превышает 12 МиБ.")

    pages = None
    unreadable_pages: list[int] = []
    if suffix == ".pdf":
        blocks, unreadable_pages, pages = _parse_pdf(raw)
        file_format, parser = "pdf", "pdfplumber-layout-v1"
    else:
        blocks = parse_markdown(raw)
        file_format, parser = "md", "markdown-it-layout-v1"
    if not any(any(char.isalnum() for char in block.text) for block in blocks):
        detail = " Проверьте текстовый слой PDF или примените OCR локально." if pages else ""
        raise InputError(f"В документе нет читаемого текста.{detail}")
    if len(blocks) > 1_500 or sum(len(block.text) for block in blocks) > MAX_SOURCE_CHARS:
        raise InputError("Объём документа превышает лимит профиля core (90 000 символов и 1500 блоков).")

    return Document(
        name=path.name, sha256=hashlib.sha256(raw).hexdigest(), format=file_format,
        parser=parser, blocks=blocks, page_count=pages, unreadable_pages=unreadable_pages,
    )
