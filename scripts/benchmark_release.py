"""Measure one-model, two-model and multi-agent audits on the frozen corpus."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from time import monotonic

from evaluate import summarize
from evaluate_verifier import configuration

from auditor.errors import AuditError
from auditor.evidence import SourceIndex
from auditor.ingest.document import read_document
from auditor.multi import _verify, run_multi
from auditor.orchestration import run_audit
from auditor.provider import open_provider
from auditor.schemas import Classification, QuoteRef


def covered_lines(evidence):
    return {line for proof in evidence if proof.line_start is not None
            for line in range(proof.line_start, (proof.line_end or proof.line_start) + 1)}


def score(findings, expected):
    compatible = {
        finding.id: [row["id"] for row in expected
                     if finding.kind in row["kinds"] and set(row["lines"]) <= covered_lines(finding.evidence)]
        for finding in findings
    }
    assigned = {}

    def match(finding_id, seen):
        for target in compatible[finding_id]:
            if target in seen:
                continue
            seen.add(target)
            if target not in assigned or match(assigned[target], seen):
                assigned[target] = finding_id
                return True
        return False

    for finding in findings:
        match(finding.id, set())
    matched = set(assigned.values())
    return {
        **summarize(len(matched), len(findings) - len(matched), len(expected) - len(matched)),
        "matches": assigned,
        "missed": [row["id"] for row in expected if row["id"] not in assigned],
        "false_positives": [
            {"id": finding.id, "kind": finding.kind, "lines": sorted(covered_lines(finding.evidence)),
             "explanation": finding.explanation}
            for finding in findings if finding.id not in matched
        ],
    }


def measured(document, index, expected, report, findings, calls, elapsed, verification=None, expected_ids=()):
    evidence = [span for item in [*report.requirements, *findings, *report.questions] for span in item.evidence]
    exact = sum(index.locate(QuoteRef(block_id=span.block_id, quote=span.quote)) == span for span in evidence)
    extracted_lines = {line for item in report.requirements for line in covered_lines(item.evidence)}
    missing = list(set(expected_ids) - {item.finding_id for item in verification.decisions if item.round == 0}) if verification else []
    return {
        "confirmed": score([item for item in findings if item.status == "confirmed"], expected["findings"]),
        "candidates": score(findings, expected["findings"]),
        "audit_status": report.status,
        "verification_status": verification.status if verification else None,
        "verification_error": verification.failure_reason if verification else None,
        "completed_comparison": not missing and (verification is None or verification.failure_reason is None),
        "unverified_candidates": sorted(missing),
        "seconds": round(elapsed, 3),
        "responses": len(calls),
        "attempts_for_successful_stages": sum(call.attempts for call in calls),
        "input_tokens": sum(call.input_tokens or 0 for call in calls),
        "output_tokens": sum(call.output_tokens or 0 for call in calls),
        "evidence_exact": exact,
        "evidence_total": len(evidence),
        "requirements_extracted_lines": len(set(expected["requirement_lines"]) & extracted_lines),
        "requirements_expected_lines": len(expected["requirement_lines"]),
        "source_sha256": document.sha256,
        "report_run_id": report.run_id,
    }


def evaluate(path, expected, primary, second_models, limit_hit):
    outcome = {"sample": path.name, "modes": {}, "errors": {}}
    if limit_hit.is_set():
        outcome["errors"]["gemini"] = "Запуск пропущен после ответа HTTP 429."
        return outcome
    document = read_document(path)
    index = SourceIndex(document)
    try:
        base = run_audit(document, primary, Classification.SYNTHETIC)
    except AuditError as error:
        outcome["errors"]["gemini"] = str(error)
        if getattr(error, "status_code", None) == 429:
            limit_hit.set()
        return outcome
    modes = outcome["modes"]
    modes["gemini"] = measured(document, index, expected, base, base.findings, base.model_calls, base.duration_seconds)
    for provider, verifier in second_models.items():
        started = monotonic()
        calls = list(base.model_calls)
        findings, verification = _verify(base.findings, set(), index, primary, verifier, calls)
        modes[f"gemini_{provider}"] = measured(
            document, index, expected, base, findings, calls, base.duration_seconds + monotonic() - started,
            verification, [item.id for item in base.findings if item.status == "confirmed"],
        )
    try:
        full = run_multi(document, primary, second_models["gemini"], Classification.SYNTHETIC, prepared=base)
        candidates = [item.id for item in full.findings if item.id in full.verification.primary_confirmed_ids
                      and not item.verification_note.startswith("Детерминированное правило.")]
        modes["multi"] = measured(document, index, expected, full, full.findings, full.model_calls,
                                  full.duration_seconds, full.verification, candidates)
    except AuditError as error:
        outcome["errors"]["multi"] = str(error)
    return outcome


def summarize_rows(rows, modes):
    paired = [row for row in rows if all(row["modes"].get(mode, {}).get("completed_comparison") for mode in modes)]
    aggregates = {}
    for mode in modes:
        complete = [row["modes"][mode] for row in rows if row["modes"].get(mode, {}).get("completed_comparison")]
        samples = [row["modes"][mode] for row in paired]
        aggregates[mode] = {"evaluated": len(complete), "paired": len(samples)}
        for bucket in ("confirmed", "candidates"):
            aggregates[mode][bucket] = summarize(*(sum(row[bucket][key] for row in samples) for key in ("tp", "fp", "fn")))
        for counter in ("seconds", "responses", "attempts_for_successful_stages", "input_tokens", "output_tokens",
                        "evidence_exact", "evidence_total", "requirements_extracted_lines", "requirements_expected_lines"):
            aggregates[mode][counter] = round(sum(row[counter] for row in samples), 3)
    return [row["sample"] for row in paired], aggregates


def main(args):
    fixture = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
    anchor = fixture / "final_benchmark"
    labels = json.loads((anchor / "labels.json").read_text(encoding="utf-8"))
    if args.split == "holdout":
        folder, expected = anchor / "holdout", labels["holdout"]
    else:
        folder = fixture / "evaluation"
        development = json.loads((folder / "verifier_gold.json").read_text(encoding="utf-8"))
        expected = {name: {"findings": development[name], "requirement_lines": []} for name in labels["development"]}
    selected = args.sample or list(expected)
    if not set(selected) <= expected.keys() or len(selected) != len(set(selected)):
        raise SystemExit("Укажите разные документы из выбранной выборки.")
    settings = configuration("gemini", args.model)
    second = configuration("gemini", args.second_model)
    if settings.model == second.model:
        raise SystemExit("Эксперименту нужны две разные модели Gemini.")
    modes = ["gemini", "gemini_gemini", "multi"] + (["gemini_groq"] if args.groq else [])
    results = {"split": args.split, "primary": settings.model, "verifier": second.model,
               "configured_gemini_interval": settings.min_interval_seconds, "groq_tested": args.groq,
               "workers": args.workers, "requested": selected, "samples": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    begin = monotonic()
    with ExitStack() as stack:
        primary = stack.enter_context(open_provider(settings))
        verifiers = {"gemini": stack.enter_context(open_provider(second))}
        if args.groq:
            groq = configuration("groq", None)
            results["groq_model"] = groq.model
            verifiers["groq"] = stack.enter_context(open_provider(groq))
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            limit_hit = Event()
            futures = [executor.submit(evaluate, folder / name, expected[name], primary, verifiers, limit_hit)
                       for name in selected]
            for future in as_completed(futures):
                try:
                    row = future.result()
                except Exception:
                    for pending in futures:
                        pending.cancel()
                    raise
                results["samples"].append(row)
                print(f"{row['sample']}: {', '.join(row['modes']) or 'ошибка'}", flush=True)
                results["paired_samples"], results["micro"] = summarize_rows(results["samples"], modes)
                results["wall_seconds"] = round(monotonic() - begin, 3)
                args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "holdout"), default="holdout")
    parser.add_argument("--sample", action="append")
    parser.add_argument("--model")
    parser.add_argument("--second-model", default="gemini-3.1-flash-lite")
    parser.add_argument("--groq", action="store_true")
    parser.add_argument("--workers", type=int, choices=(1, 2), default=2)
    parser.add_argument("--output", type=Path, default=Path("reports/final_benchmark.json"))
    main(parser.parse_args())
