import os
from contextlib import ExitStack

from auditor.errors import ConfigurationError
from auditor.orchestration import run_audit
from auditor.provider import open_provider
from auditor.schemas import AuditReport, Classification, Document
from auditor.settings import Settings, local_configuration


def run_profile(
    document: Document, *, profile="core", classification: Classification | None = None,
    progress=None, prior: AuditReport | None = None,
) -> AuditReport:
    settings = Settings.load()
    with ExitStack() as stack:
        primary = stack.enter_context(open_provider(settings))
        if profile == "core":
            report = run_audit(document, primary, classification, progress=progress)
            if prior is not None:
                from auditor.intelligence import compare_reports
                report.comparison = compare_reports(report, prior)
            return report
        if profile != "multi":
            raise ConfigurationError("Допустимые профили: core, multi.")

        from auditor.multi import run_multi
        config = local_configuration()
        verifier_name = (os.environ.get("AUDITOR_VERIFIER") or config.get("AUDITOR_VERIFIER") or "groq").strip().lower()
        verifier = None
        if verifier_name in {"groq", "claude", "openai"} and verifier_name != settings.provider:
            try:
                verifier_settings = Settings.load(provider=verifier_name)
                verifier = stack.enter_context(open_provider(verifier_settings))
            except ConfigurationError:
                pass
        return run_multi(document, primary, verifier, classification, progress=progress, prior=prior)
