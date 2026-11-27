"""Run an official audit through the local HTTP API and export its two files."""
import argparse
import hashlib
import os
import time
from pathlib import Path

import httpx

from auditor.settings import local_configuration
from auditor.schemas import AuditReport


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--output", type=Path, default=Path("reports/audit_multi.md"))
    args = parser.parse_args()
    original = Path("docs/requirements.md").read_bytes()
    secret = os.getenv("AUDITOR_WEB_TOKEN") or local_configuration().get("AUDITOR_WEB_TOKEN")
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    with httpx.Client(base_url=args.api, headers=headers, timeout=10, trust_env=False) as client:
        uploaded = client.post("/v1/documents", data={"classification": "public"},
                               files={"file": ("requirements.md", original, "text/markdown")})
        uploaded.raise_for_status()
        version = uploaded.json()["versions"][0]
        assert version["sha256"] == hashlib.sha256(original).hexdigest()
        job = client.post("/v1/audits", json={"version_id": version["id"], "profile": "multi"})
        job.raise_for_status()
        audit_id = job.json()["id"]
        print(f"Аудит {audit_id}", flush=True)
        endpoint = f"/v1/audits/{audit_id}"
        deadline = time.monotonic() + 900
        previous = None
        while time.monotonic() < deadline:
            response = client.get(endpoint)
            response.raise_for_status()
            detail = response.json()
            state = (detail["status"], detail["progress"])
            if state != previous:
                print(f"{state[0]} {state[1]}%", flush=True)
                previous = state
            if state[0] in {"completed", "partial"}:
                break
            if state[0] == "failed":
                raise SystemExit("Аудит завершился ошибкой. Подробности доступны в истории API.")
            time.sleep(2)
        else:
            raise SystemExit("Истекло время ожидания аудита.")

        payload = client.get(endpoint + "/export", params={"format": "json"})
        payload.raise_for_status()
        audit = AuditReport.model_validate_json(payload.content)
        assert audit.document_sha256 == version["sha256"] and len(audit.agents) == 7
        md = client.get(endpoint + "/export", params={"format": "md"})
        md.raise_for_status()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(md.content)
        args.output.with_suffix(".json").write_text(audit.model_dump_json(indent=2) + "\n", encoding="utf-8")
        print(f"{audit.status} · {len(audit.requirements)} требований · {audit.duration_seconds:.1f} с", flush=True)
        print(f"Markdown: {args.output.resolve()}", flush=True)


if __name__ == "__main__":
    main()
