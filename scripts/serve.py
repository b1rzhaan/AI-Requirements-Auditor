"""Launch the native localhost API and Next.js workbench."""
import os
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from auditor.settings import local_configuration


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    web = root / "web"
    next_cli = web / "node_modules" / "next" / "dist" / "bin" / "next"
    node = shutil.which("node")
    if not node or not next_cli.is_file():
        print("Установите Node.js и выполните npm ci в папке web.", file=sys.stderr)
        return 1

    frontend_env = dict(os.environ)
    config = local_configuration(root / ".env")
    if config.get("AUDITOR_WEB_TOKEN") and not frontend_env.get("AUDITOR_WEB_TOKEN"):
        frontend_env["AUDITOR_WEB_TOKEN"] = config["AUDITOR_WEB_TOKEN"]
    for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "ANTHROPIC_API_KEY", "DATABASE_URL"):
        frontend_env.pop(key, None)

    backend = subprocess.Popen([sys.executable, "-m", "auditor.api"], cwd=root)
    frontend = None
    try:
        frontend = subprocess.Popen(
            [node, str(next_cli), "dev", "--hostname", "127.0.0.1", "--port", "3000"],
            cwd=web, env=frontend_env,
        )
        print("Интерфейс: http://127.0.0.1:3000 · API: http://127.0.0.1:8000/docs", flush=True)
        time.sleep(2)
        if (os.getenv("AUDITOR_OPEN_BROWSER", "1") != "0"
                and frontend.poll() is None and backend.poll() is None):
            webbrowser.open("http://127.0.0.1:3000")
        while frontend.poll() is None and backend.poll() is None:
            time.sleep(.4)
        return frontend.poll() or backend.poll() or 0
    except KeyboardInterrupt:
        return 0
    finally:
        for child in (frontend, backend):
            if child and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


if __name__ == "__main__":
    raise SystemExit(main())
