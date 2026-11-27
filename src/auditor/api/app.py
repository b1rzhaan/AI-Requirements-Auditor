import hashlib
import ipaddress
import os
import re
import secrets
import unicodedata
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from urllib.parse import quote

from dotenv import dotenv_values
from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from auditor.errors import AuditError, InputError, PolicyError
from auditor.ingest.document import MAX_FILE_BYTES, read_document
from auditor.policy import ORGANIZER_DIGESTS, authorize_external
from auditor.reporting import render_markdown
from auditor.schemas import AuditReport, Classification, Document, Schema

from .jobs import Worker, run_delayed
from .store import Conflict, Missing, Store


Profile = Literal["core", "multi"]
ExportFormat = Literal["md", "json"]
DEFAULT_ORIGINS = frozenset({
    "http://127.0.0.1:3000", "http://localhost:3000",
    "http://127.0.0.1:8000", "http://localhost:8000",
})
SAFE_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,149}\Z")


class AuditStart(Schema):
    version_id: str = Field(min_length=1, max_length=32)
    profile: Profile = "multi"
    previous_audit_id: str | None = Field(default=None, max_length=32)


class RerunStart(Schema):
    version_id: str = Field(min_length=1, max_length=32)
    profile: Profile | None = None


class ReviewInput(Schema):
    finding_id: str = Field(min_length=1, max_length=80)
    status: Literal["confirmed", "dismissed", "open"]
    note: str = Field(default="", max_length=1000)


def _environment() -> dict[str, str | None]:
    return {**dotenv_values(".env", encoding="utf-8-sig", interpolate=False), **os.environ}


def _setting(environment: dict, key: str, default: str = "") -> str:
    return (environment.get(key) or default).strip()


def _settings_view() -> dict:
    environment = _environment()
    providers = {
        "gemini": ("GEMINI_API_KEY", "GEMINI_MODEL", "gemini-3.5-flash-lite"),
        "openai": ("OPENAI_API_KEY", "OPENAI_MODEL", "gpt-5.4-mini-2026-03-17"),
        "groq": ("GROQ_API_KEY", "GROQ_MODEL", "qwen/qwen3.8-27b"),
        "claude": ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "claude-haiku-5-5"),
    }

    def public_config(provider: str) -> dict:
        if provider not in providers:
            return {"provider": "off", "model": None, "configured": False}
        key_name, model_name, default = providers[provider]
        credential = _setting(environment, key_name)
        model = _setting(environment, model_name, default)
        if not SAFE_MODEL.fullmatch(model) or model.startswith(("sk-", "gsk_", "AIza")):
            model = None
        if model and credential and credential in model:
            model = None
        configured = bool(credential) and not credential.startswith("your_") and model is not None
        return {"provider": provider, "model": model, "configured": configured}

    return {
        "primary": public_config(_setting(environment, "AUDITOR_PROVIDER", "openai").lower()),
        "verifier": public_config(_setting(environment, "AUDITOR_VERIFIER", "groq").lower()),
    }


def _read_upload(upload: UploadFile) -> tuple[Document, bytes]:
    name = PurePosixPath((upload.filename or "").replace("\\", "/")).name
    name = "".join(char for char in name if not unicodedata.category(char).startswith("C"))
    suffix = Path(name).suffix.lower()
    if suffix not in {".pdf", ".md", ".markdown"} or not name or len(name) > 255:
        raise HTTPException(415, "Загрузите PDF или Markdown с допустимым именем файла.")
    try:
        raw = upload.file.read(MAX_FILE_BYTES + 1)
    finally:
        upload.file.close()
    if len(raw) > MAX_FILE_BYTES:
        raise HTTPException(413, "Размер файла превышает 12 МиБ.")
    with TemporaryDirectory(prefix="auditor-upload-") as directory:
        temp = Path(directory) / ("source" + suffix)
        temp.write_bytes(raw)
        doc = read_document(temp).model_copy(update={"name": name})
    return doc, raw


def _attachment(name: str) -> dict[str, str]:
    return {
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }


def _loopback(host: str | None) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback if host else False
    except ValueError:
        return host == "localhost"


def create_app(
    database_url: str | None = None,
    *,
    runner: Callable[..., AuditReport] = run_delayed,
    background: bool = True,
    demo_root: Path | None = None,
    token: str | None = None,
) -> FastAPI:
    environment = _environment()
    try:
        store = Store(database_url or _setting(environment, "DATABASE_URL") or None)
    except Exception:
        raise RuntimeError("Не удалось настроить хранилище аудитов.") from None
    worker = Worker(store, runner)
    web_token = token if token is not None else _setting(environment, "AUDITOR_WEB_TOKEN")
    demo_root = demo_root if demo_root is not None else Path.cwd()
    hosts = [
        host.strip() for host in _setting(environment, "AUDITOR_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
        if host.strip() and host.strip() != "*"
    ]
    origins = DEFAULT_ORIGINS | {
        origin.strip() for origin in _setting(environment, "AUDITOR_ALLOWED_ORIGINS").split(",")
        if origin.strip() and origin.strip() != "*"
    }

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            store.initialize()
        except Exception:
            raise RuntimeError("Не удалось открыть хранилище аудитов.") from None
        if background:
            worker.start()
        try:
            yield
        finally:
            if worker.stop():
                store.close()

    app = FastAPI(title="AI Requirements Auditor", version="1.0", lifespan=lifespan)
    app.state.store = store
    app.state.worker = worker
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @app.middleware("http")
    async def local_access(request: Request, call_next):
        if web_token:
            expected = f"Bearer {web_token}".encode()
            actual = request.headers.get("authorization", "").encode()
            if not secrets.compare_digest(actual, expected):
                return JSONResponse(
                    {"detail": "Требуется авторизация."}, 401,
                    headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
                )
        elif not _loopback(request.client.host if request.client else None):
            return JSONResponse({"detail": "API доступен только локально."}, 403)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin is not None and origin not in origins:
                return JSONResponse({"detail": "Источник запроса не разрешён."}, 403)
            length = request.headers.get("content-length", "")
            if length.isdecimal() and int(length) > MAX_FILE_BYTES + 512 * 1024:
                return JSONResponse({"detail": "Размер запроса превышает лимит загрузки."}, 413)
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    @app.exception_handler(InputError)
    async def reject_input(_request, error):
        return JSONResponse({"detail": str(error)}, 422)

    @app.exception_handler(PolicyError)
    async def reject_policy(_request, error):
        return JSONResponse({"detail": str(error)}, 403)

    @app.exception_handler(Missing)
    async def reject_missing(_request, _error):
        return JSONResponse({"detail": "Запрошенный объект не найден."}, 404)

    @app.exception_handler(Conflict)
    async def reject_conflict(_request, error):
        return JSONResponse({"detail": str(error)}, 409)

    @app.exception_handler(SQLAlchemyError)
    async def storage_unavailable(_request, _error):
        return JSONResponse({"detail": "Хранилище аудитов временно недоступно."}, 503)

    @app.get("/v1/health")
    def health():
        return {"status": "ok"}

    @app.get("/v1/settings")
    def provider_settings():
        return _settings_view()

    @app.get("/v1/documents")
    def list_documents(
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ):
        return store.documents(offset, limit)

    @app.post("/v1/documents", status_code=201)
    def upload_document(
        file: Annotated[UploadFile, File()],
        classification: Annotated[Classification, Form()],
    ):
        document, raw = _read_upload(file)
        return store.add_document(document, raw, classification)

    @app.post("/v1/documents/{document_id}/versions", status_code=201)
    def upload_version(
        document_id: str,
        file: Annotated[UploadFile, File()],
        classification: Annotated[Classification, Form()],
    ):
        document, raw = _read_upload(file)
        return store.add_version(document_id, document, raw, classification)

    @app.get("/v1/documents/{document_id}/versions/{version_id}/source")
    def source_file(document_id: str, version_id: str):
        name, content, kind = store.source(document_id, version_id)
        return Response(
            content, media_type="application/pdf" if kind == "pdf" else "text/markdown",
            headers=_attachment(name),
        )

    @app.get("/v1/audits")
    def list_audits(
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ):
        return store.audits(offset, limit)

    def start_audit(audit: AuditStart, request_key: str | None):
        document, classification = store.classification(audit.version_id)
        authorize_external(document, classification)
        result, created = store.create_audit(
            audit.version_id, audit.profile, audit.previous_audit_id, request_key,
        )
        if created:
            worker.notify()
        return result

    @app.post("/v1/audits", status_code=202)
    def queue_audit(
        audit: AuditStart,
        idempotency_key: Annotated[str | None, Header(max_length=128)] = None,
    ):
        return start_audit(audit, idempotency_key)

    @app.post("/v1/audits/{audit_id}/rerun", status_code=202)
    def rerun(
        audit_id: str,
        options: RerunStart,
        idempotency_key: Annotated[str | None, Header(max_length=128)] = None,
    ):
        previous = store.audit_detail(audit_id)
        return start_audit(AuditStart(
            version_id=options.version_id, profile=options.profile or previous["profile"],
            previous_audit_id=audit_id,
        ), idempotency_key)

    @app.get("/v1/audits/{audit_id}")
    def audit_detail(audit_id: str):
        return store.audit_detail(audit_id)

    @app.get("/v1/audits/{audit_id}/findings")
    def findings(audit_id: str, status: str | None = None):
        detail = store.audit_detail(audit_id)
        report = detail["report"] or {}
        items = report.get("findings", [])
        return {
            "items": [item for item in items if status is None or item["status"] == status],
            "reviews": detail["reviews"],
        }

    @app.get("/v1/audits/{audit_id}/evidence/{block_id}")
    def evidence(audit_id: str, block_id: str):
        return store.evidence(audit_id, block_id)

    @app.get("/v1/audits/{audit_id}/graph")
    def graph(audit_id: str):
        return (store.audit_detail(audit_id)["report"] or {}).get("graph") or {"nodes": [], "edges": []}

    @app.get("/v1/audits/{audit_id}/scenarios")
    def scenarios(audit_id: str):
        return (store.audit_detail(audit_id)["report"] or {}).get("scenarios") or []

    @app.get("/v1/audits/{audit_id}/agents")
    def agents(audit_id: str):
        detail = store.audit_detail(audit_id)
        return {"items": (detail["report"] or {}).get("agents") or [], "events": detail["events"]}

    @app.get("/v1/audits/{audit_id}/verification")
    def verification(audit_id: str):
        return (store.audit_detail(audit_id)["report"] or {}).get("verification")

    @app.get("/v1/audits/{audit_id}/comparison")
    def comparison(audit_id: str):
        return (store.audit_detail(audit_id)["report"] or {}).get("comparison")

    @app.post("/v1/audits/{audit_id}/reviews", status_code=201)
    def review(audit_id: str, options: ReviewInput):
        return store.add_review(audit_id, options.finding_id, options.status, options.note)

    @app.get("/v1/audits/{audit_id}/export")
    def export(audit_id: str, format: ExportFormat = "md"):
        content = store.export(audit_id, format)
        headers = _attachment(f"audit-{audit_id}.{format}")
        if format == "json":
            return JSONResponse(content, headers=headers)
        return Response(content, media_type="text/markdown", headers=headers)

    @app.get("/v1/audits/{audit_id}/report")
    def report_file(audit_id: str, format: ExportFormat = "md"):
        return export(audit_id, format)

    @app.post("/v1/demo/import")
    def demo_import():
        source = demo_root / "docs" / "requirements.md"
        reports = [
            demo_root / "reports" / name
            for name in (
                "audit.json", "audit-core.json", "audit-multi.json", "audit_multi.json", "audit-release.json",
                "audit-consolidated.json",
            )
        ]
        available = [path for path in reports if path.is_file()]
        if not source.is_file() or not available:
            raise HTTPException(404, "Сохранённый отчёт по официальному ТЗ недоступен.")
        document = read_document(source)
        try:
            raw = source.read_bytes()
        except OSError:
            raise Conflict("Не удалось прочитать оригинал ТЗ.") from None
        if (document.sha256 not in ORGANIZER_DIGESTS
                or hashlib.sha256(raw).hexdigest() != document.sha256):
            raise Conflict("Исходник не совпадает с документом организаторов.")
        candidates = []
        for path in available:
            try:
                report = AuditReport.model_validate_json(path.read_bytes())
            except (ValidationError, OSError):
                continue
            if (report.document_sha256 == document.sha256
                    and report.classification == Classification.PUBLIC
                    and report.model_calls
                    and re.fullmatch(r"[0-9a-f]{32}", report.run_id)):
                candidates.append(report)
        if not candidates:
            raise Conflict("Отчёт не связан с реальным прогоном официального ТЗ.")
        imported = [
            store.import_demo(document, raw, report.model_dump(mode="json"), render_markdown(report))
            for report in sorted(candidates, key=lambda item: item.started_at.timestamp())
        ]
        return imported[-1]

    return app
