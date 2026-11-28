"""Earnings-release PDFs: page text plus parsed income-statement lines with their page number.

Handles "(in thousands)" scaling, parenthesised negatives, em-dash zeros, footnote markers,
line names that drift between quarters, and statements that continue onto the next page.
Subtotals are re-added and any mismatch is logged as an ingest issue.
"""

from __future__ import annotations

import re
from pathlib import Path

import pdfplumber

from ..store import Store

PERIOD_RE = re.compile(r"\bQ([1-4])\s+FY(\d{4})\b")
LINE_RE = re.compile(
    r"^(?P<label>[A-Za-z][A-Za-z0-9 ,&()'/.\-]*?[A-Za-z)])\s+(?P<val>\(?\$?[\d,]+(?:\.\d+)?\)?|—|-)$"
)
FOOTNOTE_RE = re.compile(r"\s*\(\d\)\s*$")

# Normalised label -> line_key. Labels are lower-cased, footnote markers removed.
SYNONYMS: dict[str, str] = {
    "product revenue": "product_revenue",
    "product": "product_revenue",
    "products": "product_revenue",
    "services revenue": "services_revenue",
    "services": "services_revenue",
    "services and support": "services_revenue",
    "total revenue": "total_revenue",
    "net sales": "total_revenue",
    "total net revenue": "total_revenue",
    "revenue": "total_revenue",
    "cost of revenue": "cost_of_revenue",
    "cost of sales": "cost_of_revenue",
    "gross profit": "gross_profit",
    "gross margin": "gross_profit",
    "research and development": "research_development",
    "sales and marketing": "sales_marketing",
    "general and administrative": "general_administrative",
    "total operating expenses": "total_operating_expenses",
    "operating income": "operating_income",
    "income from operations": "operating_income",
    "other income (expense), net": "other_income",
    "income before income taxes": "pretax_income",
    "provision for income taxes": "income_tax",
    "net income": "net_income",
    "diluted net income per share": "eps_diluted",
}

# (total, [parts with sign]) checks run on each period after parsing.
SUBTOTALS = [
    ("total_revenue", [("product_revenue", 1), ("services_revenue", 1)]),
    ("gross_profit", [("total_revenue", 1), ("cost_of_revenue", -1)]),
    (
        "total_operating_expenses",
        [("research_development", 1), ("sales_marketing", 1), ("general_administrative", 1)],
    ),
    ("operating_income", [("gross_profit", 1), ("total_operating_expenses", -1)]),
    ("pretax_income", [("operating_income", 1), ("other_income", 1)]),
    ("net_income", [("pretax_income", 1), ("income_tax", -1)]),
]


def parse_number(text: str) -> float:
    t = text.strip()
    if t in ("—", "-", "–"):
        return 0.0
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()").replace("$", "").replace(",", "")
    v = float(t)
    return -v if neg else v


def normalise_label(label: str) -> str:
    return re.sub(r"\s+", " ", FOOTNOTE_RE.sub("", label)).strip().lower()


def ingest_pdf(store: Store, path: Path, sha: str) -> str:
    doc_id = path.stem
    issues: list[tuple[str, str, str, str, str]] = []
    lines: list[tuple[int, str, str, float, int, float, str, str]] = []
    period: str | None = None
    scale = 1
    with pdfplumber.open(path) as pdf:
        n_pages = len(pdf.pages)
        in_statement = False
        for pno, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            store.execute("INSERT INTO pdf_pages VALUES (?, ?, ?)", [doc_id, pno, text])
            for raw in text.splitlines():
                s = raw.strip()
                if period is None and (m := PERIOD_RE.search(s)):
                    period = f"{m.group(2)}Q{m.group(1)}"
                if "in thousands" in s.lower():
                    scale = 1000
                if "statement of operations" in s.lower():
                    in_statement = True
                    continue
                if not in_statement:
                    continue
                if s.startswith("(1)") or s.lower().startswith("figures in"):
                    in_statement = False
                    continue
                m = LINE_RE.match(s)
                if not m:
                    continue
                label = m.group("label").strip()
                key = SYNONYMS.get(normalise_label(label))
                if key is None:
                    if not PERIOD_RE.search(s):
                        issues.append((doc_id, f"page {pno}", "warning", "Unmapped statement line", s))
                    continue
                reported = parse_number(m.group("val"))
                per_share = key == "eps_diluted"
                line_scale = 1 if per_share else scale
                lines.append(
                    (
                        pno,
                        key,
                        label,
                        reported,
                        line_scale,
                        reported * line_scale,
                        "USD/share" if per_share else "USD",
                        s,
                    )
                )
    if period is None:
        issues.append((doc_id, "document", "error", "No fiscal period (e.g. 'Q3 FY2026') found", ""))
    if scale == 1:
        issues.append(
            (doc_id, "document", "warning", "No '(in thousands)' note; values taken as dollars", "")
        )

    seen: dict[str, float] = {}
    base = int(store.scalar("SELECT coalesce(max(line_id), 0) FROM statement_lines"))
    for i, (pno, key, label, reported, line_scale, usd, unit, raw) in enumerate(lines, start=1):
        if key in seen:
            issues.append((doc_id, f"page {pno}", "warning", f"Duplicate line {key}; first kept", raw))
            continue
        seen[key] = usd
        store.execute(
            "INSERT INTO statement_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [base + i, doc_id, pno, period, key, label, reported, line_scale, usd, unit, raw],
        )
    for total, parts in SUBTOTALS:
        if total in seen and all(p in seen for p, _ in parts):
            expected = sum(seen[p] * sign for p, sign in parts)
            if abs(expected - seen[total]) > 0.5 * scale:
                issues.append(
                    (
                        doc_id,
                        "statement",
                        "error",
                        f"{total} does not foot: parts sum to {expected:,.0f}, reported {seen[total]:,.0f}",
                        "",
                    )
                )
    for row in issues:
        store.execute("INSERT INTO ingest_issues VALUES (?, ?, ?, ?, ?)", list(row))
    store.execute(
        "INSERT INTO documents (doc_id, kind, filename, sha256, period, pages, rows_loaded) "
        "VALUES (?, 'pdf', ?, ?, ?, ?, ?)",
        [doc_id, path.name, sha, period, n_pages, len(seen)],
    )
    return doc_id
