"""Command line.

finops sample [DIR]                 write the sample PDFs and ledgers (default data/sample)
finops ingest DIR                   ingest every PDF and CSV in DIR
finops ask "QUESTION"               ask the copilot
finops actions                      list adjustments awaiting approval
finops decide ACTION_ID approve|reject --reviewer NAME [--note TEXT]
finops audit [--verify]             show or verify the audit log
finops serve [--port 8000]          run the API for the web app
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import audit
from .config import Settings, build_copilot
from .ingest import ingest_path
from .models import RunView
from .sample_data import generate


def print_run(run: RunView) -> None:
    print(f"\n{run.answer.text if run.answer else run.error}\n")
    for s in run.steps:
        status = "ok" if s.ok else f"FAILED: {s.error}"
        lineage = ", ".join(f"{len(v)} {t.replace('_', ' ')}" for t, v in s.lineage.items())
        print(
            f"  [{s.id}] {s.kind:6} {s.purpose}  ({status}; {s.elapsed_ms:,.0f} ms"
            + (f"; from {lineage}" if lineage else "")
            + ")"
        )
    for a in run.actions:
        p = a.payload
        print(
            f"  ACTION {a.action_id} [{a.status}] post {p['amount_usd']:,.2f} to account {p['account']} "
            f"for {p['period']}: {p['memo']}"
        )
    print(f"\n  run {run.run_id} · {run.status} · planner: {run.planner}")
    if run.error and run.answer:
        print(f"  note: {run.error[:300]}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="finops", description="Financial ops and 10-K copilot.")
    p.add_argument("--offline", action="store_true", help="Use the rule-based planner even if a key is set.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("dir", nargs="?", default="data/sample")
    i = sub.add_parser("ingest")
    i.add_argument("dir")
    a = sub.add_parser("ask")
    a.add_argument("question")
    a.add_argument("--json", action="store_true")
    sub.add_parser("actions")
    d = sub.add_parser("decide")
    d.add_argument("action_id")
    d.add_argument("decision", choices=["approve", "reject"])
    d.add_argument("--reviewer", required=True)
    d.add_argument("--note", default="")
    au = sub.add_parser("audit")
    au.add_argument("--verify", action="store_true")
    au.add_argument("--limit", type=int, default=20)
    sv = sub.add_parser("serve")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--host", default="127.0.0.1")
    args = p.parse_args(argv)

    settings = Settings.from_env(offline=True if args.offline else None)
    if args.cmd == "sample":
        truth = generate(Path(args.dir))
        print(f"Wrote sample data for {truth['company']} to {args.dir}")
        return 0
    if args.cmd == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return 0

    copilot = build_copilot(settings)
    try:
        if args.cmd == "ingest":
            files = Path(settings.db_path).parent / "files"
            counts = ingest_path(copilot.store, Path(args.dir), files)
            audit.append(copilot.store, "data_ingested", None, source=args.dir, **counts)
            print(
                f"Ingested {counts['pdf']} PDFs and {counts['ledger']} ledgers ({counts['skipped']} unchanged)."
            )
            for row in copilot.store.query(
                "SELECT severity, count(*) AS n FROM ingest_issues GROUP BY 1 ORDER BY 1"
            ):
                print(f"  {row['n']} {row['severity']} issue(s) logged in ingest_issues")
        elif args.cmd == "ask":
            run = copilot.ask(args.question)
            if args.json:
                print(run.model_dump_json(indent=1))
            else:
                print_run(run)
        elif args.cmd == "actions":
            for act in copilot.pending_actions():
                print(
                    f"{act.action_id}  {act.payload['period']}  account {act.payload['account']}  "
                    f"{act.payload['amount_usd']:,.2f}  {act.payload['memo']}"
                )
        elif args.cmd == "decide":
            print_run(copilot.decide(args.action_id, args.decision, args.reviewer, args.note))
        elif args.cmd == "audit":
            if args.verify:
                print(json.dumps(audit.verify(copilot.store), indent=1))
            else:
                for e in reversed(audit.events(copilot.store, limit=args.limit)):
                    print(
                        f"{e['seq']:>5} {e['ts'][:19]} {e['event']:<18} {e['run_id'] or '':<14} "
                        f"{json.dumps(e['payload'])[:90]}"
                    )
    except (KeyError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        copilot.store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
