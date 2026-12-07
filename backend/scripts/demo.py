"""Run VFJ in demo mode: separate demo database, synthetic jobs and students, every row and AI call tagged
`demo` so the staff panel can tell demo traffic from live use.

    uv run python scripts/demo.py                     # Claude login (claude -p) if installed, runs recorded; else cached
    uv run python scripts/demo.py --provider replay   # cached mode: replays recorded runs, no key needed (TA)
    uv run python scripts/demo.py --no-record         # live, but don't save runs
    uv run python scripts/demo.py --reset             # wipe the demo database first

Then open http://localhost:8000 (students: maya, dev, lena, sam / 123) and http://localhost:8000/admin.html
(staff / 123). The live database (backend/vfj.db) is never touched."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
DEMO_DB = BACKEND / "demo" / "vfj_demo.db"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", choices=["auto", "replay", "claude", "gemini"], default="auto",
                    help="auto: Claude CLI if installed, otherwise cached replay")
    ap.add_argument("--no-record", action="store_true", help="don't save live results to demo/recordings")
    ap.add_argument("--reset", action="store_true", help="delete the demo database first")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-serve", action="store_true", help="seed and exit")
    ap.add_argument("--db", type=Path, default=DEMO_DB, help="demo SQLite file (default backend/demo/vfj_demo.db)")
    a = ap.parse_args()
    if a.provider == "auto":
        a.provider = "claude" if shutil.which(os.environ.get("CLAUDE_BIN", "claude")) else "replay"
    a.record = a.provider != "replay" and not a.no_record

    a.db.parent.mkdir(parents=True, exist_ok=True)
    if a.reset and a.db.exists():
        a.db.unlink()
    sys.path.insert(0, str(BACKEND))
    # Settings and the DB engine are built at import time, so the environment must be set before any app import.
    students = json.loads((BACKEND / "content" / "synthetic" / "students.json").read_text())
    accounts = "free:123:free,demo:123:pro,staff:123:pro:staff," + ",".join(f"{s['username']}:123:{s['tier']}" for s in students)
    os.environ.update({
        "VFJ_RUN_MODE": "demo", "DATABASE_URL": f"sqlite:///{a.db}", "VERCEL_ENV": "development",
        "JOB_SOURCES": "synthetic", "LLM_PROVIDER": a.provider, "LLM_RECORD": "true" if a.record else "false",
        "SEED_ACCOUNTS": accounts, "BILLING_PROVIDER": "disabled", "APP_ORIGIN": f"http://localhost:{a.port}",
    })
    from app.ai import llm
    from app.db import session_scope
    from app.demo_seed import seed

    with session_scope() as db:
        made = seed(db)
    st = llm.status()
    print(f"\nVFJ demo mode | AI: {st['provider']} (available={st['available']}) | embeddings: {st['embedder']} | "
          f"recorded runs: {st['recordings']} | seeded: {made}")
    if a.provider == "replay" and not st["recordings"]:
        print("  No recordings yet: AI features fall back to their non-AI paths. Run once with the Claude CLI installed to record.")
    print(f"  App:   http://localhost:{a.port}        students: maya, dev, lena, sam  (password 123)")
    print(f"  Staff: http://localhost:{a.port}/admin.html   staff / 123\n")
    if not a.no_serve:
        import uvicorn

        uvicorn.run("main:app", app_dir=str(BACKEND), port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
