"""Ingestion: earnings PDFs and general-ledger CSVs into the DuckDB store."""

from __future__ import annotations

import hashlib
from pathlib import Path

from ..store import Store
from .ledger import ingest_chart_of_accounts, ingest_ledger
from .pdf import ingest_pdf

__all__ = ["file_sha256", "ingest_chart_of_accounts", "ingest_ledger", "ingest_path", "ingest_pdf"]


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ingest_path(store: Store, folder: Path, files_dir: Path | None = None) -> dict[str, int]:
    """Ingest every PDF and CSV in a folder. Re-ingesting an identical file is a no-op.

    With files_dir, each ingested file is also copied there so the API can render PDF pages.
    """
    import shutil

    counts = {"pdf": 0, "ledger": 0, "skipped": 0}
    if files_dir is not None:
        files_dir.mkdir(parents=True, exist_ok=True)
    coa = folder / "chart_of_accounts.csv"
    if coa.is_file():
        ingest_chart_of_accounts(store, coa)
    for path in sorted(folder.iterdir()):
        if path.name == "chart_of_accounts.csv":
            continue
        suffix = path.suffix.lower()
        if suffix not in (".pdf", ".csv"):
            continue
        sha = file_sha256(path)
        if store.scalar("SELECT count(*) FROM documents WHERE sha256 = ?", [sha]):
            counts["skipped"] += 1
            continue
        if suffix == ".pdf":
            ingest_pdf(store, path, sha)
            counts["pdf"] += 1
        else:
            ingest_ledger(store, path, sha)
            counts["ledger"] += 1
        if files_dir is not None and path.resolve().parent != files_dir.resolve():
            shutil.copy2(path, files_dir / path.name)
    return counts
