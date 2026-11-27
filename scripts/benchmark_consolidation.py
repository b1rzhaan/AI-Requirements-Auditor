"""Measure consolidation before and after on the same genuinely generated Gemini findings."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
import json
from hashlib import sha256
from pathlib import Path
from threading import Event
from time import monotonic

from benchmark_release import score
from evaluate import summarize
from evaluate_verifier import configuration

from auditor.consolidation import consolidate_findings
from auditor.errors import AuditError
from auditor.evidence import SourceIndex
from auditor.ingest.document import read_document
from auditor.multi import run_multi
from auditor.provider import open_provider
from auditor.schemas import Classification, QuoteRef


def evaluate(path, expected, primary, verifier, stop):
    if stop.is_set():
        return {"sample": path.name, "error": "Пропуск после HTTP 429."}
    document = read_document(path)
    try:
        report = run_multi(document, primary, verifier, Classification.SYNTHETIC, consolidate=False)
    except AuditError as error:
        if getattr(error, "status_code", None) == 429:
            stop.set()
        return {"sample": path.name, "error": str(error)}

    started = monotonic()
    after, aliases = consolidate_findings(report.findings, report.requirements)
    local_seconds = monotonic() - started
    reviewed = {decision.finding_id for decision in report.verification.decisions if decision.round == 0}
    expected_reviews = {finding.id for finding in report.findings
                        if finding.id in report.verification.primary_confirmed_ids
                        and "rule_engine" not in finding.detected_by}
    sources = SourceIndex(document)

    def metrics(findings):
        spans = [span for finding in findings for span in finding.evidence]
        return {
            "confirmed": score([finding for finding in findings if finding.status == "confirmed"], expected),
            "all_candidates": score(findings, expected),
            "findings": len(findings),
            "exact_evidence": sum(sources.locate(QuoteRef(block_id=span.block_id, quote=span.quote)) == span for span in spans),
            "evidence_total": len(spans),
        }

    evidence_key = lambda span: (span.document_sha256, span.block_id, span.start, span.end)
    before_evidence = {evidence_key(span) for finding in report.findings for span in finding.evidence}
    after_evidence = {evidence_key(span) for finding in after for span in finding.evidence}
    assert before_evidence == after_evidence
    assert {agent for finding in after for agent in finding.detected_by} == {
        agent for finding in report.findings for agent in finding.detected_by
    }
    return {
        "sample": path.name, "source_sha256": document.sha256, "run_id": report.run_id,
        "paired": expected_reviews <= reviewed and report.verification.failure_reason is None,
        "unverified": sorted(expected_reviews - reviewed), "verification_error": report.verification.failure_reason,
        "audit_seconds": report.duration_seconds, "consolidation_seconds": round(local_seconds, 6),
        "before": metrics(report.findings), "after": metrics(after),
        "aliases": {key: value for key, value in aliases.items() if key != value},
        "unique_evidence_preserved": len(before_evidence),
        "requirements": [item.model_dump(mode="json") for item in report.requirements],
        "before_findings": [finding.model_dump(mode="json") for finding in report.findings],
        "groups": [finding.model_dump(mode="json") for finding in after if finding.consolidation],
        "model_calls": [call.model_dump(mode="json") for call in report.model_calls],
    }


def aggregate(rows):
    paired = [row for row in rows if row.get("paired")]
    return {"paired_samples": [row["sample"] for row in paired], "micro": {
        side: {kind: summarize(*(sum(row[side][kind][key] for row in paired) for key in ("tp", "fp", "fn")))
               for kind in ("confirmed", "all_candidates")}
        for side in ("before", "after")
    }}


def main(args):
    raw_labels = args.labels.read_bytes()
    labels = json.loads(raw_labels)["holdout"]
    selected = args.sample or list(labels)
    if len(set(selected)) != len(selected) or not set(selected) <= labels.keys():
        raise SystemExit("Укажите разные документы из выбранной разметки.")
    primary_settings = configuration("gemini", "gemini-3.5-flash-lite")
    second_settings = configuration("gemini", "gemini-3.1-flash-lite")
    result = {"primary": primary_settings.model, "verifier": second_settings.model,
              "labels_sha256": sha256(raw_labels).hexdigest(), "interval_seconds": primary_settings.min_interval_seconds,
              "requested": selected, "rows": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    start = monotonic()
    with ExitStack() as stack:
        primary = stack.enter_context(open_provider(primary_settings))
        second = stack.enter_context(open_provider(second_settings))
        with ThreadPoolExecutor(max_workers=2) as executor:
            stop = Event()
            futures = [executor.submit(evaluate, args.labels.parent / "holdout" / name, labels[name]["findings"],
                                       primary, second, stop) for name in selected]
            for future in as_completed(futures):
                try:
                    row = future.result()
                except Exception:
                    for queued in futures:
                        queued.cancel()
                    raise
                result["rows"].append(row)
                result.update(aggregate(result["rows"]))
                result["wall_seconds"] = round(monotonic() - start, 3)
                args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                print(row["sample"], "сопоставим" if row.get("paired") else "частично", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", type=Path, default=Path("tests/fixtures/final_benchmark/labels.json"))
    parser.add_argument("--sample", action="append")
    parser.add_argument("--output", type=Path, default=Path("reports/consolidation_benchmark.json"))
    main(parser.parse_args())
