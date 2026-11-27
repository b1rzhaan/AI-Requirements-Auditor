"""Compare a shared primary result before and after a real verifier pass."""
import argparse
import json
from contextlib import ExitStack
from pathlib import Path

from evaluate import metrics, summarize

from auditor.errors import AuditError
from auditor.ingest.document import read_document
from auditor.multi import run_multi
from auditor.provider import open_provider
from auditor.schemas import Classification
from auditor.settings import Settings


def configuration(provider: str, model: str | None) -> Settings:
    settings = Settings.load(provider=provider)
    return settings if model is None else Settings.model_validate({**settings.model_dump(), "model": model})


def measure(expected, document, report):
    verification = report.verification
    first_blind = {decision.finding_id for decision in verification.decisions if decision.round == 0}
    eligible = {finding.id for finding in report.findings
                if finding.id in verification.primary_confirmed_ids
                and not finding.verification_note.startswith("Детерминированное правило.")}
    evidence = [span for output in [*report.requirements, *report.findings, *report.questions]
                for span in output.evidence]
    blocks = {block.id: block for block in document.blocks}
    return {
        "run_id": report.run_id,
        "source_sha256": report.document_sha256,
        "primary": metrics(expected, [finding for finding in report.findings
                                      if finding.id in verification.primary_confirmed_ids]),
        "dual": metrics(expected, [finding for finding in report.findings if finding.status == "confirmed"]),
        "candidates": metrics(expected, report.findings),
        "paired": verification.failure_reason is None and eligible <= first_blind,
        "first_blind_decisions": len(first_blind),
        "eligible_candidates": len(eligible),
        "verification_status": verification.status,
        "verification_failure": verification.failure_reason,
        "reconciliation_rounds": verification.rounds,
        "seconds": report.duration_seconds,
        "verification_seconds": verification.duration_seconds,
        "responses": len(report.model_calls),
        "verification_responses": sum(call.stage.startswith("сверка") for call in report.model_calls),
        "attempts_for_successful_responses": sum(call.attempts for call in report.model_calls),
        "input_tokens": sum(call.input_tokens or 0 for call in report.model_calls),
        "output_tokens": sum(call.output_tokens or 0 for call in report.model_calls),
        "evidence_count": len(evidence),
        "exact_evidence": sum(
            span.document_sha256 == document.sha256 and span.block_id in blocks
            and blocks[span.block_id].text[span.start:span.end] == span.quote for span in evidence
        ),
    }


def run(args):
    folder = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "evaluation"
    gold = json.loads((folder / "verifier_gold.json").read_text(encoding="utf-8"))
    primary = configuration("gemini", args.model)
    verifier = configuration(args.verifier, args.verifier_model)
    if (primary.provider, primary.model) == (verifier.provider, verifier.model):
        raise SystemExit("Укажите другую проверочную модель.")

    result = {"primary": primary.model, "verifier_provider": verifier.provider,
              "verifier_model": verifier.model, "errors": [], "runs": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        primary_client = stack.enter_context(open_provider(primary))
        second_client = stack.enter_context(open_provider(verifier))
        for filename in args.sample or gold:
            if filename not in gold:
                raise SystemExit("Неизвестный размеченный документ.")
            print(f"Сравнение: {filename}", flush=True)
            document = read_document(folder / filename)
            try:
                report = run_multi(document, primary_client, second_client, Classification.SYNTHETIC)
                result["runs"].append({"sample": filename, **measure(gold[filename], document, report)})
            except AuditError as error:
                result["errors"].append({"sample": filename, "error": str(error)})
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    pairs = [row for row in result["runs"] if row["paired"]]
    result["paired_samples"] = [row["sample"] for row in pairs]
    result["micro"] = {
        mode: summarize(*(sum(row[mode][key] for row in pairs) for key in ("tp", "fp", "fn")))
        for mode in ("primary", "dual", "candidates")
    }
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(args.output, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", action="append")
    parser.add_argument("--model")
    parser.add_argument("--verifier", choices=("groq", "gemini"), default="groq")
    parser.add_argument("--verifier-model")
    parser.add_argument("--output", type=Path, default=Path("reports/evaluation_verifier.json"))
    try:
        run(parser.parse_args())
    except AuditError as error:
        parser.exit(2, f"{error}\n")
