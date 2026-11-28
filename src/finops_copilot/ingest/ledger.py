"""General-ledger CSV exports: map whatever columns the export tool used, clean every value,
keep the source row number, and log anything skipped or repaired as an ingest issue.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime
from pathlib import Path

from ..store import Store

HEADER_SYNONYMS: dict[str, list[str]] = {
    "date": ["date", "posting date", "entry date", "transaction date"],
    "account": ["account", "gl acct", "gl account", "account number"],
    "account_name": ["account name", "gl description", "account description"],
    "department": ["dept", "department", "cost center"],
    "vendor": ["vendor", "payee", "supplier", "counterparty"],
    "memo": ["memo", "description", "narrative"],
    "debit": ["debit", "dr"],
    "credit": ["credit", "cr"],
    "amount": ["amount", "signed amount", "net amount"],
}
DATE_FORMATS = ["%Y-%m-%d", "%m/%d/%Y", "%d-%b-%Y", "%d/%m/%Y", "%Y/%m/%d"]
VENDOR_ALIASES = {
    "aws": "Amazon Web Services",
    "amazon web services": "Amazon Web Services",
    "salesforce.com": "Salesforce",
    "salesforce": "Salesforce",
}


class ParseError(ValueError):
    pass


def decode(data: bytes) -> tuple[str, str]:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1"), "latin-1"


def map_headers(headers: list[str]) -> dict[str, str]:
    """Canonical field -> actual header in this file."""
    norm = {h.strip().lower(): h for h in headers}
    out = {}
    for field, names in HEADER_SYNONYMS.items():
        for n in names:
            if n in norm:
                out[field] = norm[n]
                break
    return out


def parse_date(text: str) -> date:
    t = text.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    raise ParseError(f"unrecognised date {text!r}")


def parse_money(text: str) -> float:
    t = (text or "").strip()
    if t == "":
        return 0.0
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()").replace("$", "").replace(",", "").strip()
    if t.startswith("-"):
        neg, t = (not neg), t[1:]
    if not re.fullmatch(r"\d+(\.\d+)?", t):
        raise ParseError(f"unparseable amount {text!r}")
    v = float(t)
    return -v if neg else v


def normalise_vendor(raw: str) -> str:
    v = re.sub(r"\s+", " ", raw or "").strip()
    return VENDOR_ALIASES.get(v.lower(), v)


def period_of(d: date) -> str:
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def is_revenue_account(account: str) -> bool:
    return account.startswith("4")


def ingest_chart_of_accounts(store: Store, path: Path) -> int:
    text, _ = decode(path.read_bytes())
    rows = list(csv.DictReader(io.StringIO(text)))
    store.execute("DELETE FROM account_map")
    for r in rows:
        store.execute(
            "INSERT INTO account_map VALUES (?, ?, ?)",
            [r["account"].strip(), r["account_name"].strip(), r["line_key"].strip()],
        )
    return len(rows)


def ingest_ledger(store: Store, path: Path, sha: str) -> str:
    doc_id = path.stem
    text, encoding = decode(path.read_bytes())
    issues: list[list[str]] = []
    if encoding != "utf-8-sig":
        issues.append([doc_id, "file", "info", f"Decoded as {encoding} (not UTF-8)", ""])
    reader = csv.reader(io.StringIO(text))
    headers = next(reader)
    cols = map_headers(headers)
    missing = [f for f in ("date", "account") if f not in cols]
    signed = "amount" in cols and "debit" not in cols
    if not signed and not ("debit" in cols and "credit" in cols):
        missing.append("debit/credit or amount")
    if missing:
        issues.append(
            [doc_id, "header", "error", f"Missing columns: {', '.join(missing)}", ",".join(headers)]
        )
        for row in issues:
            store.execute("INSERT INTO ingest_issues VALUES (?, ?, ?, ?, ?)", row)
        raise ParseError(f"{path.name}: missing columns {missing}")
    if signed:
        issues.append(
            [
                doc_id,
                "header",
                "info",
                "Signed 'Amount' column (credits negative) instead of Debit/Credit",
                "",
            ]
        )
    idx = {f: headers.index(h) for f, h in cols.items()}

    seen: set[tuple[str, ...]] = set()
    base = int(store.scalar("SELECT coalesce(max(entry_id), 0) FROM ledger_entries"))
    loaded = 0
    for rowno, row in enumerate(reader, start=2):  # row 1 is the header
        if not any(c.strip() for c in row):
            continue
        key = tuple(c.strip() for c in row)
        raw = json.dumps(dict(zip(headers, row, strict=False)))
        if key in seen:
            issues.append([doc_id, f"row {rowno}", "warning", "Exact duplicate row skipped", raw])
            continue
        seen.add(key)

        def get(field: str, r: list[str] = row) -> str:
            return r[idx[field]].strip() if field in idx and idx[field] < len(r) else ""

        try:
            d = parse_date(get("date"))
            account = get("account")
            if signed:
                amt = parse_money(get("amount"))
                amount = -amt if is_revenue_account(account) else amt
            else:
                debit, credit = parse_money(get("debit")), parse_money(get("credit"))
                amount = credit - debit if is_revenue_account(account) else debit - credit
        except ParseError as exc:
            issues.append([doc_id, f"row {rowno}", "error", f"Row skipped: {exc}", raw])
            continue
        vendor_raw = get("vendor")
        loaded += 1
        store.execute(
            "INSERT INTO ledger_entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                base + loaded,
                doc_id,
                rowno,
                d,
                period_of(d),
                account,
                re.sub(r"\s+", " ", get("account_name")).strip(),
                get("department"),
                normalise_vendor(vendor_raw),
                vendor_raw,
                get("memo"),
                round(amount, 2),
                raw,
            ],
        )
    periods = store.query(
        "SELECT period, count(*) AS n FROM ledger_entries WHERE doc_id = ? GROUP BY 1 ORDER BY 2 DESC",
        [doc_id],
    )
    for row in issues:
        store.execute("INSERT INTO ingest_issues VALUES (?, ?, ?, ?, ?)", row)
    store.execute(
        "INSERT INTO documents (doc_id, kind, filename, sha256, period, pages, rows_loaded) "
        "VALUES (?, 'ledger', ?, ?, ?, NULL, ?)",
        [doc_id, path.name, sha, periods[0]["period"] if periods else None, loaded],
    )
    return doc_id
