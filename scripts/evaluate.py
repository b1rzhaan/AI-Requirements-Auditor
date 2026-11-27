"""Score real core/multi reports against held-out line-anchored labels."""
import argparse
import json
from contextlib import ExitStack
from pathlib import Path

from auditor.errors import AuditError
from auditor.evidence import SourceIndex
from auditor.ingest.document import read_document
from auditor.multi import run_multi
from auditor.orchestration import run_audit
from auditor.provider import open_provider
from auditor.settings import Settings
from auditor.schemas import Classification


def metrics(gold, findings):
    remaining = list(gold)
    tp = 0
    for finding in findings:
        lines = {
            line for proof in finding.evidence
            for line in range(proof.line_start or 0, (proof.line_end or 0) + 1)
        }
        match = next((g for g in remaining if finding.kind in g["kinds"] and set(g["lines"]) <= lines), None)
        if match:
            tp += 1
            remaining.remove(match)
    fp, fn = len(findings) - tp, len(remaining)
    return summarize(tp, fp, fn)


def summarize(tp, fp, fn):
    return {"tp": tp, "fp": fp, "fn": fn,
            "precision": round(tp / (tp + fp), 4) if tp + fp else None,
            "recall": round(tp / (tp + fn), 4) if tp + fn else None,
            "f1": round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else None}


def run(args):
    fixture_dir = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "evaluation"
    gold = json.loads((fixture_dir / "gold.json").read_text(encoding="utf-8"))
    settings = Settings.load(provider="gemini")
    if args.model:
        settings = Settings.model_validate({**settings.model_dump(), "model": args.model})
    results = []
    errors = []
    output = args.output
    output.parent.mkdir(parents=True, exist_ok=True)

    with ExitStack() as stack:
        provider = stack.enter_context(open_provider(settings))
        for name in args.sample or list(gold):
            if name not in gold:
                raise SystemExit("Неизвестный тестовый документ.")
            document = read_document(fixture_dir / name)
            for profile in ("core", "multi"):
                print(f"Оценка: {name} · {profile}", flush=True)
                try:
                    if profile == "core":
                        report = run_audit(document, provider, Classification.SYNTHETIC)
                    else:
                        report = run_multi(document, provider, None, Classification.SYNTHETIC)
                except AuditError as error:
                    errors.append({"sample": name, "profile": profile, "error": str(error)})
                    continue
                verified = [f for f in report.findings if f.status == "confirmed"]
                evidence = [ev for item in [*report.requirements, *report.findings, *report.questions]
                            for ev in item.evidence]
                blocks = SourceIndex(document).blocks
                exact = sum(
                    ev.block_id in blocks and blocks[ev.block_id].text[ev.start:ev.end] == ev.quote
                    for ev in evidence
                )
                results.append({
                    "sample": name, "profile": profile, "run_id": report.run_id,
                    "status": report.status, "model": report.configured_model,
                    "confirmed": metrics(gold[name], verified),
                    "candidates": metrics(gold[name], report.findings),
                    "evidence_exact": exact, "evidence_total": len(evidence),
                    "seconds": report.duration_seconds,
                    "responses": len(report.model_calls),
                    "attempts": sum(call.attempts for call in report.model_calls),
                    "input_tokens": sum(call.input_tokens or 0 for call in report.model_calls),
                    "output_tokens": sum(call.output_tokens or 0 for call in report.model_calls),
                    "independent_verification": report.verification.status if report.verification else "not_run",
                })
                output.write_text(json.dumps({"runs": results, "errors": errors}, ensure_ascii=False, indent=2),
                                  encoding="utf-8")

    paired = {row["sample"] for row in results if row["profile"] == "core"} & {
        row["sample"] for row in results if row["profile"] == "multi"
    }
    aggregate = {
        profile: {bucket: summarize(*(
            sum(r[bucket][key] for r in results if r["profile"] == profile and r["sample"] in paired)
            for key in ("tp", "fp", "fn")
        )) for bucket in ("confirmed", "candidates")} for profile in ("core", "multi")
    }
    output.write_text(json.dumps({"runs": results, "errors": errors, "paired_samples": sorted(paired),
                                  "micro": aggregate}, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    print(output, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", action="append")
    parser.add_argument("--model")
    parser.add_argument("--output", type=Path, default=Path("reports/evaluation.json"))
    run(parser.parse_args())
