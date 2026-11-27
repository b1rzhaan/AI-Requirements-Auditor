from collections.abc import Callable
from threading import Event, Thread

from auditor.errors import AuditError
from auditor.policy import authorize_external
from auditor.reporting import render_markdown
from auditor.schemas import AuditReport

from .store import Store


def run_delayed(*args, **options) -> AuditReport:
    from auditor.service import run_profile

    return run_profile(*args, **options)


class Worker:
    def __init__(self, store: Store, runner: Callable[..., AuditReport] = run_delayed):
        self.store = store
        self.runner = runner
        self._wake = Event()
        self._shutdown = Event()
        self._thread: Thread | None = None

    def start(self) -> None:
        self._shutdown.clear()
        self._thread = Thread(target=self._poll, name="audit-worker", daemon=True)
        self._thread.start()

    def notify(self) -> None:
        self._wake.set()

    def stop(self) -> bool:
        self._shutdown.set()
        self.notify()
        if self._thread:
            self._thread.join(timeout=3)
            return not self._thread.is_alive()
        return True

    def _poll(self) -> None:
        while not self._shutdown.is_set():
            try:
                if self.run_one():
                    continue
            except Exception:
                # A temporary storage outage must not kill the queue worker or leak its URL.
                pass
            self._wake.wait(2)
            self._wake.clear()

    def run_one(self) -> bool:
        job = self.store.claim_next()
        if job is None:
            return False

        def publish(event: dict) -> None:
            self.store.progress(
                job, agent=str(event.get("agent", "Orchestrator")),
                status=str(event.get("status", "running")),
                progress=float(event.get("progress", 1)),
                detail=str(event.get("detail", "")),
            )

        try:
            authorize_external(job.document, job.classification)
            prior = AuditReport.model_validate(job.prior) if job.prior else None
            result = self.runner(
                job.document, profile=job.profile, classification=job.classification,
                progress=publish, prior=prior,
            )
            if result.document_sha256 != job.document.sha256 or result.profile != job.profile:
                raise AuditError("Результат не соответствует версии или профилю запуска.")
            report = result.model_dump(mode="json")
            markdown = render_markdown(result)
        except AuditError as error:
            self.store.finish(job, None, None, str(error))
        except Exception:
            self.store.finish(job, None, None, "Внутренняя ошибка выполнения аудита.")
        else:
            self.store.finish(job, report, markdown, None)
        return True
