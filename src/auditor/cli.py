import argparse
import sys
from pathlib import Path

from auditor.errors import AuditError
from auditor.ingest.document import read_document
from auditor.orchestration import run_audit
from auditor.policy import authorize_external
from auditor.provider import open_provider
from auditor.reporting import output_paths, write_reports
from auditor.schemas import Classification
from auditor.settings import Settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Статический аудит требований из PDF или Markdown.")
    parser.add_argument("--input", required=True, type=Path, help="исходный PDF или Markdown")
    parser.add_argument("--output", required=True, type=Path, help="путь Markdown-отчёта")
    parser.add_argument("--profile", choices=["core", "multi"], default="core", help="профиль запуска")
    parser.add_argument(
        "--classification", type=Classification,
        choices=list(Classification), help="класс внешней обработки конкретного документа",
    )
    args = parser.parse_args(argv)
    try:
        markdown, sidecar = output_paths(args.input, args.output)
        document = read_document(args.input)
        classification = authorize_external(document, args.classification)
        if args.profile == "multi":
            from auditor.service import run_profile
            report = run_profile(document, profile="multi", classification=classification)
        else:
            settings = Settings.load()
            with open_provider(settings) as provider:
                report = run_audit(document, provider, classification)
        write_reports(report, markdown, sidecar)
    except AuditError as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Аудит прерван пользователем.", file=sys.stderr)
        return 130
    print(f"Аудит завершён ({'частичное покрытие' if report.status == 'partial' else report.profile}).")
    print(f"Markdown: {markdown}")
    print(f"JSON: {sidecar}")
    return 0
