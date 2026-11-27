import hashlib
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient

from auditor.api.app import create_app
from auditor.api.store import Store
from auditor.errors import ProviderError
from auditor.evidence import SourceIndex
from auditor.schemas import AuditReport, Coverage, Finding, ItemAssessment, QuoteRef, Requirement


def sample_report(document, *, profile, classification, progress, prior):
    progress({"agent": "Document Analyzer", "status": "running",
              "progress": 25, "detail": "Извлечение требований."})
    source = SourceIndex(document)
    block = document.blocks[-1]
    evidence = source.locate(QuoteRef(block_id=block.id, quote=block.text))
    requirement = Requirement(
        id="R1", source_id=None, summary="Синтетическое требование",
        kind="functional", evidence=[evidence],
    )
    finding = Finding(
        id="F1", scopes=["item"], status="review_required", kind="ambiguity",
        severity="medium", requirement_ids=["R1"], evidence=[evidence],
        explanation="Уточнить критерий.", recommendation="Определить точный порог.",
        conflict_condition="", blocked_activities=[], verification_note="Тест локатора.",
    )
    progress({"agent": "Evidence Verification Agent", "status": "completed",
              "progress": 85, "detail": "Проверка источника завершена."})
    return AuditReport(
        run_id=uuid4().hex, profile=profile, status="completed", started_at=datetime.now(timezone.utc),
        agent_version="test", configured_model="test", model_calls=[], duration_seconds=0,
        classification=classification, document_name=document.name, document_sha256=document.sha256,
        document_format=document.format, parser=document.parser, requirements=[requirement],
        item_assessments=[ItemAssessment(requirement_id="R1", criteria=[])],
        set_assessments=[], findings=[finding], questions=[], readiness=[],
        coverage=Coverage(
            block_count=len(document.blocks), submitted_blocks=len(document.blocks),
            uncertain_block_ids=[], requirement_count=1, assessed_requirements=1, set_review_complete=True,
            unreadable_pages=[], discarded_requirements=0, discarded_findings=0, discarded_questions=0,
        ),
        limitations=[],
    )


def client_for(app, *, headers=None, host="127.0.0.1"):
    return TestClient(app, base_url="http://127.0.0.1:8000", client=(host, 5000), headers=headers)


def test_demo_import_preserves_instant_in_sqlite(tmp_path):
    from auditor.ingest.document import read_document
    from auditor.schemas import Classification

    source = tmp_path / "demo.md"
    source.write_text("# Fixture\n\nДанные отчёта.", encoding="utf-8")
    document = read_document(source)
    report = sample_report(document, profile="core", classification=Classification.PUBLIC,
                           progress=lambda _: None, prior=None)
    report.started_at = datetime.fromisoformat("2026-11-26T04:30:00+05:00")
    store = Store(f"sqlite:///{(tmp_path / 'demo.sqlite3').as_posix()}")
    try:
        store.initialize()
        detail = store.import_demo(document, source.read_bytes(), report.model_dump(mode="json"), "Демо")
        assert detail["created_at"] == "2026-11-25T23:30:00+00:00"
    finally:
        store.close()


def test_demo_endpoint_imports_both_profiles_and_selects_latest(tmp_path):
    from auditor.ingest.document import read_document
    from auditor.schemas import Classification, ModelCall

    directory = tmp_path / "docs"
    directory.mkdir()
    source = directory / "requirements.md"
    original = Path(__file__).resolve().parents[1] / "docs" / "requirements.md"
    source.write_bytes(original.read_bytes())
    document = read_document(source)
    results = tmp_path / "reports"
    results.mkdir()
    reports = []
    for minute, (profile, filename) in enumerate(
        (("core", "audit.json"), ("multi", "audit_multi.json"))
    ):
        report = sample_report(document, profile=profile, classification=Classification.PUBLIC,
                               progress=lambda _: None, prior=None)
        report.started_at = datetime(2026, 11, 26, 0, minute, tzinfo=timezone.utc)
        report.model_calls = [ModelCall(stage="test", model="fixture")]
        (results / filename).write_text(report.model_dump_json(), encoding="utf-8")
        reports.append(report)
    app = create_app(demo_root=tmp_path, background=False, database_url="sqlite:///:memory:")
    with client_for(app) as client:
        response = client.post("/v1/demo/import")
        assert response.json()["id"] == reports[-1].run_id
        items = client.get("/v1/audits").json()["items"]
        assert [item["id"] for item in items] == [report.run_id for report in reversed(reports)]


def upload(client, text=b"# Document\n\nThe operation must finish quickly.", kind="synthetic"):
    return client.post("/v1/documents", files={"file": ("spec.md", text, "text/markdown")},
                       data={"classification": kind})


def queue(client, version_id, **kwargs):
    return client.post("/v1/audits", json={"version_id": version_id, "profile": "core"}, **kwargs)


def test_full_lifecycle_and_reopen(tmp_path):
    database_url = f"sqlite:///{(tmp_path / 'test.sqlite3').as_posix()}"
    calls = []

    def runner(document, **options):
        calls.append((document.sha256, options["prior"]))
        return sample_report(document, **options)

    app = create_app(database_url, runner=runner, background=False, token="")
    raw = b"# Document\n\nThe operation must finish quickly."
    with client_for(app) as client:
        uploaded = upload(client, raw)
        assert uploaded.status_code == 201
        item = uploaded.json()
        source_version = item["versions"][0]
        assert source_version["sha256"] == hashlib.sha256(raw).hexdigest()
        assert client.get("/v1/documents").json()["items"] == [item]
        source = client.get(f"/v1/documents/{item['id']}/versions/{source_version['id']}/source")
        assert source.content == raw
        assert "attachment" in source.headers["content-disposition"]

        started = queue(client, source_version["id"], headers={"Idempotency-Key": "start-1"})
        assert started.status_code == 202 and started.json()["status"] == "queued"
        audit_id = started.json()["id"]
        response = queue(client, source_version["id"], headers={"Idempotency-Key": "start-1"})
        assert response.json()["id"] == audit_id
        assert client.get(f"/v1/audits/{audit_id}/export").status_code == 409

        assert app.state.worker.run_one()
        assert not app.state.worker.run_one()
        report = client.get(f"/v1/audits/{audit_id}").json()
        assert report["status"] == "completed" and report["progress"] == 100
        assert [event["progress"] for event in report["events"]] == [0, 1, 25, 85, 100]
        assert report["summary"] == {"requirements": 1, "confirmed": 0, "risks": 1, "questions": 0}
        assert report["report"]["document_sha256"] == source_version["sha256"]
        assert client.get(f"/v1/audits/{audit_id}/findings?status=confirmed").json()["items"] == []

        evidence = report["report"]["findings"][0]["evidence"][0]
        local_block = client.get(f"/v1/audits/{audit_id}/evidence/{evidence['block_id']}").json()
        assert local_block["text"] == evidence["quote"] and local_block["line_start"] == 3
        markdown = client.get(f"/v1/audits/{audit_id}/export?format=md")
        assert markdown.status_code == 200 and "Сводка" in markdown.text
        assert client.get(f"/v1/audits/{audit_id}/export?format=json").json() == report["report"]
        assert client.get(f"/v1/audits/{audit_id}/graph").json() == {"nodes": [], "edges": []}

        for status in ("confirmed", "dismissed"):
            review = client.post(f"/v1/audits/{audit_id}/reviews", json={
                "finding_id": "F1", "status": status, "note": "Ручное решение",
            })
            assert review.status_code == 201
        revised_result = client.get(f"/v1/audits/{audit_id}").json()
        assert revised_result["reviews"][0]["status"] == "dismissed"
        assert revised_result["report"]["findings"][0]["status"] == "review_required"

        revised = b"# Document\n\nThe operation must finish in two seconds."
        version_path = f"/v1/documents/{item['id']}/versions"
        response = client.post(version_path, files={"file": ("spec.md", revised)},
                               data={"classification": "synthetic"})
        assert response.status_code == 201
        next_version = response.json()
        assert next_version["number"] == 2
        assert client.post(version_path, files={"file": ("spec.md", revised)},
                           data={"classification": "synthetic"}).json()["id"] == next_version["id"]
        assert queue(client, next_version["id"], headers={"Idempotency-Key": "start-1"}).status_code == 409

        response = client.post(f"/v1/audits/{audit_id}/rerun", json={"version_id": next_version["id"]})
        assert response.status_code == 202
        second_id = response.json()["id"]
        assert app.state.worker.run_one()
        assert calls[1][1].document_sha256 == source_version["sha256"]
        assert client.get(f"/v1/audits/{second_id}").json()["previous_audit_id"] == audit_id

        other_doc = upload(client).json()
        different = client.post(f"/v1/audits/{audit_id}/rerun", json={
            "version_id": other_doc["versions"][0]["id"],
        })
        assert different.status_code == 409

    with client_for(create_app(database_url, background=False, token="")) as client:
        rows = client.get("/v1/audits").json()["items"]
        assert {row["id"] for row in rows} == {audit_id, second_id}
        assert client.get(f"/v1/audits/{audit_id}").json()["reviews"][0]["status"] == "dismissed"


def test_policy_auth_and_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "PRIVATE-KEY-VALUE")
    app = create_app("sqlite:///:memory:", token="local-test-token", background=False, demo_root=tmp_path)
    with client_for(app) as client:
        assert client.get("/v1/settings").status_code == 401
    with client_for(app, headers={"Authorization": "Bearer local-test-token"}) as client:
        response = client.get("/v1/settings")
        assert response.status_code == 200
        assert "PRIVATE-KEY-VALUE" not in response.text
        assert upload(client, kind="confidential").status_code == 201
        item = client.get("/v1/documents").json()["items"][0]
        response = queue(client, item["versions"][0]["id"])
        assert response.status_code == 403
        assert client.get("/v1/audits").json()["items"] == []
        assert client.post("/v1/demo/import").status_code == 404
        assert client.post("/v1/documents", files={"file": ("malformed.pdf", b"invalid")},
                           data={"classification": "public"}).status_code == 422
        assert client.post("/v1/documents", files={"file": ("image.png", b"invalid")},
                           data={"classification": "public"}).status_code == 415
        assert client.post("/v1/audits", json={"version_id": "x"},
                           headers={"Origin": "https://example.test"}).status_code == 403
        assert client.get("/v1/settings", headers={"Host": "example.test"}).status_code == 400
        assert client.get("/v1/audits/nonexistent").status_code == 404


def test_worker_failure_does_not_expose_unexpected_error():
    def broken(*args, **kwargs):
        raise RuntimeError("PRIVATE-KEY-VALUE")

    app = create_app("sqlite:///:memory:", runner=broken, background=False, token="")
    with client_for(app) as client:
        version = upload(client).json()["versions"][0]["id"]
        audit_id = queue(client, version).json()["id"]
        assert app.state.worker.run_one()
        response = client.get(f"/v1/audits/{audit_id}")
        assert response.json()["status"] == "failed"
        assert "PRIVATE-KEY-VALUE" not in response.text


def test_worker_keeps_safe_provider_diagnostic():
    def broken(*args, **kwargs):
        raise ProviderError("Исчерпана квота.")

    app = create_app("sqlite:///:memory:", runner=broken, background=False, token="")
    with client_for(app) as client:
        version = upload(client).json()["versions"][0]["id"]
        audit = queue(client, version).json()
        assert app.state.worker.run_one()
        assert client.get(f"/v1/audits/{audit['id']}").json()["error"] == "Исчерпана квота."


def test_remote_access_is_rejected_without_token():
    app = create_app("sqlite:///:memory:", token="", background=False)
    with client_for(app, host="192.0.2.10") as client:
        assert client.get("/v1/health").status_code == 403


def test_background_worker_exposes_live_progress(tmp_path):
    triggered = Event()
    release = Event()

    def runner(document, **options):
        options["progress"]({"agent": "Quality Agent", "status": "running", "progress": 58})
        triggered.set()
        assert release.wait(3)
        return sample_report(document, **options)

    url = f"sqlite:///{(tmp_path / 'background.sqlite3').as_posix()}"
    with client_for(create_app(url, runner=runner, token="")) as client:
        version = upload(client).json()["versions"][0]["id"]
        audit_id = queue(client, version).json()["id"]
        try:
            assert triggered.wait(3)
            detail = client.get(f"/v1/audits/{audit_id}").json()
            assert detail["status"] == "running" and detail["progress"] == 58
            agents = client.get(f"/v1/audits/{audit_id}/agents").json()
            assert agents["events"][-1]["agent"] == "Quality Agent"
        finally:
            release.set()
        deadline = monotonic() + 3
        while detail["status"] == "running" and monotonic() < deadline:
            sleep(0.025)
            detail = client.get(f"/v1/audits/{audit_id}").json()
        assert detail["status"] == "completed"


def test_postgresql_database_url_uses_psycopg_dialect():
    store = Store("postgresql://demo:unused@127.0.0.1:5432/audits")
    try:
        assert store.engine.dialect.name == "postgresql"
        assert store.engine.dialect.driver == "psycopg"
    finally:
        store.close()
