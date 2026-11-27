from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import (
    JSON, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text,
    UniqueConstraint, create_engine, event, func, select, update,
)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from auditor.schemas import Classification, Document


ACTIVE_LEASE = timedelta(minutes=10)


def now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(value: datetime) -> str:
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


class Conflict(Exception):
    pass


class Missing(Exception):
    pass


class Base(DeclarativeBase):
    pass


class Entry(Base):
    __tablename__ = "audit_documents"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Version(Base):
    __tablename__ = "audit_versions"
    __table_args__ = (UniqueConstraint("document_id", "number"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("audit_documents.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    classification: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    parsed: Mapped[dict] = mapped_column(JSON, deferred=True)


class Audit(Base):
    __tablename__ = "audit_runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("audit_versions.id"), index=True)
    previous_audit_id: Mapped[str | None] = mapped_column(ForeignKey("audit_runs.id"))
    request_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    profile: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), index=True)
    progress: Mapped[float] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim: Mapped[str | None] = mapped_column(String(32))
    summary: Mapped[dict | None] = mapped_column(JSON)
    report: Mapped[dict | None] = mapped_column(JSON, deferred=True)
    markdown: Mapped[str | None] = mapped_column(Text, deferred=True)


class RunEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_id: Mapped[str] = mapped_column(ForeignKey("audit_runs.id"), index=True)
    agent: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(32))
    progress: Mapped[float] = mapped_column(Float)
    detail: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Review(Base):
    __tablename__ = "audit_reviews"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_id: Mapped[str] = mapped_column(ForeignKey("audit_runs.id"), index=True)
    finding_id: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def version_view(version: Version) -> dict:
    return {
        "id": version.id, "number": version.number, "name": version.name,
        "sha256": version.sha256, "classification": version.classification,
        "created_at": timestamp(version.created_at),
    }


def entry_view(entry: Entry, versions: list[Version]) -> dict:
    return {
        "id": entry.id, "name": entry.name, "created_at": timestamp(entry.created_at),
        "versions": [version_view(version) for version in versions],
    }


def audit_view(audit: Audit, version: Version, entry: Entry) -> dict:
    return {
        "id": audit.id, "document_id": entry.id, "version_id": version.id,
        "document_name": version.name, "profile": audit.profile, "status": audit.status,
        "created_at": timestamp(audit.created_at), "updated_at": timestamp(audit.updated_at),
        "error": audit.error, "progress": audit.progress, "summary": audit.summary,
        "previous_audit_id": audit.previous_audit_id,
    }


def report_summary(report: dict) -> dict:
    findings = report.get("findings", [])
    return {
        "requirements": len(report.get("requirements", [])),
        "confirmed": sum(finding.get("status") == "confirmed" for finding in findings),
        "risks": sum(finding.get("status") == "review_required" for finding in findings),
        "questions": len(report.get("questions", [])),
    }


def review_view(review: Review) -> dict:
    return {
        "finding_id": review.finding_id, "status": review.status, "note": review.note,
        "created_at": timestamp(review.created_at),
    }


@dataclass(frozen=True)
class Job:
    id: str
    claim: str
    profile: str
    classification: Classification
    document: Document
    prior: dict | None


class Store:
    def __init__(self, database_url: str | None = None):
        if database_url is None:
            directory = Path(".auditor")
            directory.mkdir(parents=True, exist_ok=True)
            database_url = f"sqlite:///{directory.resolve().as_posix()}/auditor.sqlite3"
        url = make_url(database_url)
        if url.drivername in {"postgres", "postgresql"}:
            url = url.set(drivername="postgresql+psycopg")
        options = {}
        if url.get_backend_name() == "sqlite":
            options["connect_args"] = {"check_same_thread": False, "timeout": 20}
            if url.database in (None, "", ":memory:"):
                options["poolclass"] = StaticPool
        self.engine = create_engine(url, hide_parameters=True, pool_pre_ping=True, **options)
        if url.get_backend_name() == "sqlite":
            @event.listens_for(self.engine, "connect")
            def sqlite_constraints(connection, _record):
                connection.execute("PRAGMA foreign_keys=ON")
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    def initialize(self) -> None:
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._sessions.begin() as session:
            yield session

    def close(self) -> None:
        self.engine.dispose()

    def add_document(self, document: Document, content: bytes, classification: Classification) -> dict:
        instant = now()
        entry = Entry(id=uuid4().hex, name=document.name, created_at=instant)
        version = self._new_version(entry.id, 1, document, content, classification, instant)
        with self.session() as session:
            session.add(entry)
            session.flush()
            session.add(version)
        return entry_view(entry, [version])

    def _new_version(self, document_id, number, document, content, classification, instant) -> Version:
        return Version(
            id=uuid4().hex, document_id=document_id, number=number, name=document.name,
            sha256=document.sha256, classification=classification.value, created_at=instant,
            content=content, parsed=document.model_dump(mode="json"),
        )

    def add_version(
        self, document_id: str, document: Document, content: bytes, classification: Classification,
    ) -> dict:
        for _ in range(3):
            try:
                with self.session() as session:
                    entry = session.get(Entry, document_id, with_for_update=True)
                    if not entry:
                        raise Missing
                    latest = session.scalars(
                        select(Version).where(Version.document_id == document_id)
                        .order_by(Version.number.desc()).limit(1)
                    ).first()
                    if latest.sha256 == document.sha256 and latest.classification == classification.value:
                        return version_view(latest)
                    version = self._new_version(
                        document_id, latest.number + 1, document, content, classification, now(),
                    )
                    session.add(version)
                    return version_view(version)
            except IntegrityError:
                continue
        raise Conflict("Не удалось сохранить версию. Повторите загрузку.")

    def documents(self, offset: int, limit: int) -> dict:
        with self.session() as session:
            entries = list(session.scalars(
                select(Entry).order_by(Entry.created_at.desc(), Entry.id).offset(offset).limit(limit)
            ))
            ids = [entry.id for entry in entries]
            versions: dict[str, list[Version]] = {identity: [] for identity in ids}
            for version in session.scalars(
                select(Version).where(Version.document_id.in_(ids)).order_by(Version.number.desc())
            ):
                versions[version.document_id].append(version)
            return {
                "items": [entry_view(entry, versions[entry.id]) for entry in entries],
                "total": session.scalar(select(func.count()).select_from(Entry)),
            }

    def source(self, document_id: str, version_id: str) -> tuple[str, bytes, str]:
        with self.session() as session:
            version = session.get(Version, version_id)
            if not version or version.document_id != document_id:
                raise Missing
            return version.name, version.content, version.parsed["format"]

    def _audit_row(self, audit_id: str):
        return (
            select(Audit, Version, Entry)
            .join(Version, Version.id == Audit.version_id)
            .join(Entry, Entry.id == Version.document_id)
            .where(Audit.id == audit_id)
        )

    def audits(self, offset: int, limit: int) -> dict:
        with self.session() as session:
            rows = session.execute(
                select(Audit, Version, Entry).join(Version, Version.id == Audit.version_id)
                .join(Entry, Entry.id == Version.document_id)
                .order_by(Audit.created_at.desc(), Audit.id).offset(offset).limit(limit)
            )
            return {
                "items": [audit_view(*row) for row in rows],
                "total": session.scalar(select(func.count()).select_from(Audit)),
            }

    def audit_detail(self, audit_id: str) -> dict:
        with self.session() as session:
            row = session.execute(self._audit_row(audit_id)).first()
            if row is None:
                raise Missing
            audit, version, entry = row
            latest: dict[str, Review] = {}
            for review in session.scalars(
                select(Review).where(Review.audit_id == audit_id).order_by(Review.id.desc())
            ):
                latest.setdefault(review.finding_id, review)
            events = session.scalars(
                select(RunEvent).where(RunEvent.audit_id == audit_id).order_by(RunEvent.id)
            )
            return {
                **audit_view(audit, version, entry),
                "events": [
                    {"agent": item.agent, "status": item.status, "progress": item.progress,
                     "detail": item.detail, "at": timestamp(item.at)}
                    for item in events
                ],
                "report": audit.report,
                "reviews": [review_view(review) for review in latest.values()],
            }

    def classification(self, version_id: str) -> tuple[Document, Classification]:
        with self.session() as session:
            version = session.get(Version, version_id)
            if not version:
                raise Missing
            return Document.model_validate(version.parsed), Classification(version.classification)

    def create_audit(
        self, version_id: str, profile: str, previous_audit_id: str | None, request_key: str | None,
    ) -> tuple[dict, bool]:
        def existing(session: Session):
            if request_key is None:
                return None
            row = session.execute(
                select(Audit, Version, Entry).join(Version, Version.id == Audit.version_id)
                .join(Entry, Entry.id == Version.document_id).where(Audit.request_key == request_key)
            ).first()
            if row is None:
                return None
            audit = row[0]
            if (audit.version_id, audit.profile, audit.previous_audit_id) != (
                version_id, profile, previous_audit_id,
            ):
                raise Conflict("Ключ идемпотентности уже использован с другими параметрами.")
            return audit_view(*row)

        try:
            with self.session() as session:
                duplicate = existing(session)
                if duplicate is not None:
                    return duplicate, False
                version = session.get(Version, version_id)
                if not version:
                    raise Missing
                entry = session.get(Entry, version.document_id)
                if previous_audit_id:
                    prior = session.execute(self._audit_row(previous_audit_id)).first()
                    if prior is None:
                        raise Missing
                    if prior[1].document_id != version.document_id or not prior[0].report:
                        raise Conflict("Предыдущий аудит должен быть завершён для этого документа.")
                instant = now()
                audit = Audit(
                    id=uuid4().hex, version_id=version_id, previous_audit_id=previous_audit_id,
                    request_key=request_key, profile=profile, status="queued", progress=0,
                    created_at=instant, updated_at=instant,
                )
                session.add(audit)
                session.flush()
                self._record(session, audit, "Orchestrator", "queued", 0, "Аудит ожидает запуска.")
                return audit_view(audit, version, entry), True
        except IntegrityError:
            with self.session() as session:
                duplicate = existing(session)
                if duplicate is None:
                    raise
                return duplicate, False

    def _record(self, session, audit, agent, status, progress, detail):
        session.add(RunEvent(
            audit_id=audit.id, agent=agent, status=status, progress=progress,
            detail=detail, at=now(),
        ))

    def claim_next(self) -> Job | None:
        with self.session() as session:
            instant = now()
            for item in session.scalars(
                select(Audit).where(Audit.status == "running", Audit.lease_until < instant)
                .with_for_update(skip_locked=True)
            ):
                item.status = "failed"
                item.error = "Работа прервана. Запустите аудит повторно."
                item.updated_at = instant
                item.lease_until = None
                item.claim = None
                self._record(session, item, "Orchestrator", "failed", item.progress, item.error)
            audit = session.scalars(
                select(Audit).where(Audit.status == "queued").order_by(Audit.created_at)
                .limit(1).with_for_update(skip_locked=True)
            ).first()
            if not audit:
                return None
            claim = uuid4().hex
            # The conditional update also protects concurrent SQLite clients, which ignore row locks.
            result = session.execute(
                update(Audit).where(Audit.id == audit.id, Audit.status == "queued").values(
                    status="running", progress=1, lease_until=instant + ACTIVE_LEASE,
                    claim=claim, updated_at=instant,
                )
            )
            if result.rowcount != 1:
                return None
            self._record(session, audit, "Orchestrator", "running", 1, "Аудит запущен.")
            version = session.get(Version, audit.version_id)
            prior = session.get(Audit, audit.previous_audit_id) if audit.previous_audit_id else None
            return Job(
                audit.id, claim, audit.profile, Classification(version.classification),
                Document.model_validate(version.parsed), prior.report if prior else None,
            )

    def progress(self, job: Job, *, agent: str, status: str, progress: float, detail: str) -> None:
        with self.session() as session:
            audit = session.get(Audit, job.id, with_for_update=True)
            if not audit or audit.status != "running" or audit.claim != job.claim:
                return
            audit.progress = max(audit.progress, min(progress, 99))
            audit.updated_at = now()
            audit.lease_until = audit.updated_at + ACTIVE_LEASE
            self._record(session, audit, agent[:100], status[:32], audit.progress, detail[:500])

    def finish(self, job: Job, report: dict | None, markdown: str | None, error: str | None) -> None:
        with self.session() as session:
            audit = session.get(Audit, job.id, with_for_update=True)
            if not audit or audit.status != "running" or audit.claim != job.claim:
                return
            audit.updated_at = now()
            audit.claim = None
            audit.lease_until = None
            audit.report = report
            audit.markdown = markdown
            audit.error = error
            audit.status = report["status"] if report is not None else "failed"
            if report is not None:
                audit.progress = 100
                audit.summary = report_summary(report)
            self._record(session, audit, "Orchestrator", audit.status, audit.progress,
                         error or "Отчёт сохранён.")

    def evidence(self, audit_id: str, block_id: str) -> dict:
        with self.session() as session:
            row = session.execute(self._audit_row(audit_id)).first()
            if row is None:
                raise Missing
            for block in row[1].parsed["blocks"]:
                if block["id"] == block_id:
                    return block
        raise Missing

    def add_review(self, audit_id: str, finding_id: str, status: str, note: str) -> dict:
        with self.session() as session:
            audit = session.get(Audit, audit_id)
            if not audit:
                raise Missing
            if audit.report is None:
                raise Conflict("Результаты аудита ещё недоступны.")
            if not any(item["id"] == finding_id for item in audit.report["findings"]):
                raise Missing
            review = Review(audit_id=audit_id, finding_id=finding_id, status=status,
                            note=note, created_at=now())
            session.add(review)
            return review_view(review)

    def export(self, audit_id: str, format: str) -> dict | str:
        with self.session() as session:
            audit = session.get(Audit, audit_id)
            if not audit:
                raise Missing
            if audit.report is None:
                raise Conflict("Отчёт ещё недоступен.")
            return audit.markdown if format == "md" else audit.report

    def import_demo(self, document: Document, content: bytes, report: dict, markdown: str) -> dict:
        def insert_demo(session: Session) -> None:
            if session.get(Audit, report["run_id"]):
                return
            version = session.scalars(
                select(Version).where(
                    Version.sha256 == document.sha256,
                    Version.classification == Classification.PUBLIC.value,
                ).order_by(Version.created_at, Version.number).limit(1)
            ).first()
            instant = now()
            if version is None:
                entry = Entry(id=uuid4().hex, name=document.name, created_at=instant)
                session.add(entry)
                session.flush()
                version = self._new_version(
                    entry.id, 1, document, content, Classification.PUBLIC, instant,
                )
                session.add(version)
                session.flush()
            audit = Audit(
                id=report["run_id"], version_id=version.id, profile=report["profile"],
                status=report["status"], progress=100,
                created_at=datetime.fromisoformat(report["started_at"]).astimezone(timezone.utc),
                updated_at=instant,
                report=report, markdown=markdown, summary=report_summary(report),
            )
            session.add(audit)
            session.flush()
            self._record(session, audit, "Orchestrator", audit.status, 100,
                         "Импортирован результат реального прогона CLI.")
        try:
            with self.session() as session:
                insert_demo(session)
        except IntegrityError:
            # Concurrent imports of the same measured run share its original run identifier.
            return self.audit_detail(report["run_id"])
        return self.audit_detail(report["run_id"])
