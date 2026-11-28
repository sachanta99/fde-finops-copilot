"""DuckDB store: one file holds documents, parsed data, runs, actions and the audit log."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import duckdb

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id VARCHAR PRIMARY KEY, kind VARCHAR, filename VARCHAR, sha256 VARCHAR,
    period VARCHAR, pages INTEGER, rows_loaded INTEGER, ingested_at TIMESTAMP DEFAULT now()
);
CREATE TABLE IF NOT EXISTS pdf_pages (doc_id VARCHAR, page INTEGER, text VARCHAR);
CREATE TABLE IF NOT EXISTS statement_lines (
    line_id INTEGER, doc_id VARCHAR, page INTEGER, period VARCHAR, line_key VARCHAR,
    label VARCHAR, value_reported DOUBLE, scale INTEGER, value_usd DOUBLE, unit VARCHAR,
    raw_text VARCHAR
);
CREATE TABLE IF NOT EXISTS ledger_entries (
    entry_id INTEGER, doc_id VARCHAR, source_row INTEGER, entry_date DATE, period VARCHAR,
    account VARCHAR, account_name VARCHAR, department VARCHAR, vendor VARCHAR,
    vendor_raw VARCHAR, memo VARCHAR, amount_usd DOUBLE, raw VARCHAR
);
CREATE TABLE IF NOT EXISTS account_map (account VARCHAR, account_name VARCHAR, line_key VARCHAR);
CREATE TABLE IF NOT EXISTS ingest_issues (
    doc_id VARCHAR, location VARCHAR, severity VARCHAR, issue VARCHAR, raw VARCHAR
);
CREATE TABLE IF NOT EXISTS journal_adjustments (
    adjustment_id INTEGER, action_id VARCHAR, period VARCHAR, account VARCHAR,
    amount_usd DOUBLE, memo VARCHAR, approved_by VARCHAR, applied_at TIMESTAMP DEFAULT now()
);
CREATE TABLE IF NOT EXISTS runs (
    run_id VARCHAR PRIMARY KEY, question VARCHAR, status VARCHAR, planner VARCHAR,
    created_at TIMESTAMP DEFAULT now(), result VARCHAR
);
CREATE TABLE IF NOT EXISTS actions (
    action_id VARCHAR PRIMARY KEY, run_id VARCHAR, kind VARCHAR, status VARCHAR,
    payload VARCHAR, proposed_at TIMESTAMP DEFAULT now(), decided_at TIMESTAMP,
    reviewer VARCHAR, note VARCHAR
);
CREATE TABLE IF NOT EXISTS audit_log (
    seq INTEGER PRIMARY KEY, ts VARCHAR, run_id VARCHAR, event VARCHAR,
    payload VARCHAR, prev_hash VARCHAR, hash VARCHAR
);
"""

# Tables the copilot's SQL may read. Run bookkeeping and the audit log are not queryable.
QUERYABLE = {
    "documents": "One row per ingested file (pdf or ledger), with period and row counts.",
    "statement_lines": "Income-statement lines parsed from earnings PDFs. value_usd is scaled "
    "to dollars (value_reported is as printed, scale is the multiplier). line_key is normalised, "
    "e.g. total_revenue, services_revenue, net_income, eps_diluted. Cite doc_id and page.",
    "ledger_entries": "General-ledger entries from CSV exports, cleaned. amount_usd is positive "
    "for normal balances (revenue credits, expense debits). period like 2026Q3.",
    "account_map": "Chart of accounts: maps ledger account to statement line_key.",
    "journal_adjustments": "Adjustments a human approved through the copilot.",
    "ingest_issues": "Problems found while ingesting (duplicates, unparseable values, mismatches).",
}


class Store:
    """Thread-safe wrapper around one DuckDB file (DuckDB connections are not shareable)."""

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(self.path)
        self._lock = threading.RLock()
        with self._lock:
            self._con.execute(SCHEMA)

    def execute(self, sql: str, params: list[Any] | None = None) -> duckdb.DuckDBPyConnection:
        with self._lock:
            return self._con.execute(sql, params or [])

    def query(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._con.execute(sql, params or [])
            cols = [d[0] for d in cur.description or []]
            return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]

    def scalar(self, sql: str, params: list[Any] | None = None) -> Any:
        with self._lock:
            row = self._con.execute(sql, params or []).fetchone()
            return row[0] if row else None

    def cursor(self) -> duckdb.DuckDBPyConnection:
        """A separate cursor for read-only analytical queries (used by the SQL tool)."""
        with self._lock:
            return self._con.cursor()

    def describe(self) -> str:
        parts = []
        for table, doc in QUERYABLE.items():
            cols = self.query(f"DESCRIBE {table}")
            col_txt = ", ".join(f"{c['column_name']} {c['column_type']}" for c in cols)
            parts.append(f"{table}({col_txt})\n  -- {doc}")
        return "\n".join(parts)

    def close(self) -> None:
        with self._lock:
            self._con.close()
