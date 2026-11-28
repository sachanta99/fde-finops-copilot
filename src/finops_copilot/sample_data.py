"""Generate a fictional company's quarterly earnings PDFs and general-ledger CSV exports.

Northwind Robotics, Inc. is invented. The files are deliberately messy in the ways real
enterprise data is, and every number is generated from a known ground truth (`truth.json`)
so tests can check answers exactly.

Mess included on purpose:
- PDFs: "(in thousands)" scaling, parenthesised negatives, em-dash zeros, footnote markers,
  different line-item names per quarter, a statement split across pages, and narrative text
  with rounded figures that must NOT be used as the source of truth.
- Ledgers: amounts in dollars (PDFs are in thousands), mixed date formats, "$1,234.50" and
  "(1,234.50)" amounts, a quarter exported with different column names and signed amounts,
  exact duplicate rows, inconsistent vendor spellings, a non-UTF-8 file, an unparseable row,
  and one quarter where an invoice was never booked (a reconciliation break).
"""

from __future__ import annotations

import csv
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

COMPANY = "Northwind Robotics, Inc."
TICKER = "NWRB (fictional)"
SHARES_DILUTED_K = 41_250
UNBOOKED_Q3_SERVICES_INVOICE = 240_000.00  # dollars missing from the Q3 ledger


@dataclass(frozen=True)
class Quarter:
    name: str  # "Q1 FY2026"
    key: str  # "2026Q1"
    start: date
    end: date


QUARTERS = [
    Quarter("Q1 FY2026", "2026Q1", date(2026, 1, 1), date(2026, 3, 31)),
    Quarter("Q2 FY2026", "2026Q2", date(2026, 4, 1), date(2026, 6, 30)),
    Quarter("Q3 FY2026", "2026Q3", date(2026, 7, 1), date(2026, 9, 30)),
    Quarter("Q4 FY2026", "2026Q4", date(2026, 10, 1), date(2026, 12, 31)),
]

# Ledger accounts and how statement lines split across them.
ACCOUNTS = {
    "4000": ("Product revenue", "product_revenue", 1.0),
    "4100": ("Services revenue", "services_revenue", 1.0),
    "5000": ("Cost of revenue", "cost_of_revenue", 1.0),
    "6100": ("R&D salaries", "research_development", 0.78),
    "6150": ("Cloud hosting", "research_development", 0.22),
    "6210": ("Advertising", "sales_marketing", 0.35),
    "6220": ("Sales commissions", "sales_marketing", 0.65),
    "6310": ("Software subscriptions", "general_administrative", 0.30),
    "6320": ("Travel", "general_administrative", 0.15),
    "6330": ("Professional fees", "general_administrative", 0.55),
}
DEPARTMENTS = {"4": "Sales", "5": "Operations", "61": "Engineering", "62": "Marketing", "63": "G&A"}
VENDORS = {
    "6150": ["Amazon Web Services", "AWS", "aws ", "Google Cloud"],
    "6210": ["LinkedIn Ads", "Google Ads", "Trade Show Partners LLC"],
    "6220": ["Payroll - Commissions"],
    "6100": ["Payroll - Engineering"],
    "6310": ["Atlassian", "Salesforce", "salesforce.com", "Slack Technologies"],
    "6320": ["Delta Air Lines", "Marriott", "Uber", "Café Lumière"],
    "6330": ["Baker & Lane LLP", "KPMG LLP", "Northbridge Consulting"],
    "5000": ["Precision Motors Co.", "Allied Components", "FreightWay Logistics"],
    "4000": ["Customer invoices"],
    "4100": ["Customer invoices", "Support contracts"],
}

# Line names as they appear in each quarter's PDF (they drift, like real filings do).
LINE_LABELS: dict[str, list[str]] = {
    "product_revenue": ["Product revenue", "Product", "Product revenue", "Products"],
    "services_revenue": ["Services revenue", "Services", "Services and support", "Services"],
    "total_revenue": ["Total revenue", "Net sales", "Total revenue (1)", "Total net revenue"],
    "cost_of_revenue": ["Cost of revenue", "Cost of sales", "Cost of revenue", "Cost of revenue"],
    "gross_profit": ["Gross profit", "Gross margin", "Gross profit", "Gross profit"],
    "research_development": ["Research and development"] * 4,
    "sales_marketing": ["Sales and marketing"] * 4,
    "general_administrative": ["General and administrative"] * 4,
    "total_operating_expenses": ["Total operating expenses"] * 4,
    "operating_income": [
        "Operating income",
        "Income from operations",
        "Operating income",
        "Operating income",
    ],
    "other_income": ["Other income (expense), net"] * 4,
    "pretax_income": ["Income before income taxes"] * 4,
    "income_tax": ["Provision for income taxes"] * 4,
    "net_income": ["Net income"] * 4,
    "eps_diluted": ["Diluted net income per share"] * 4,
}
STATEMENT_ORDER = list(LINE_LABELS)


def statement(qi: int) -> dict[str, float]:
    """Income statement for quarter index qi, in thousands (EPS in dollars)."""
    product = round(41_200 * 1.041**qi)
    services = round(12_300 * 1.063**qi)
    revenue = product + services
    cogs = round(product * 0.452 + services * 0.298)
    gross = revenue - cogs
    rd = round(revenue * 0.181)
    sm = round(revenue * 0.162)
    ga = round(revenue * 0.094)
    opex = rd + sm + ga
    op = gross - opex
    other = [-310, -295, 0, -262][qi]  # Q3 nets to zero: shown as an em dash
    pretax = op + other
    tax = round(pretax * 0.21)
    net = pretax - tax
    return {
        "product_revenue": product,
        "services_revenue": services,
        "total_revenue": revenue,
        "cost_of_revenue": cogs,
        "gross_profit": gross,
        "research_development": rd,
        "sales_marketing": sm,
        "general_administrative": ga,
        "total_operating_expenses": opex,
        "operating_income": op,
        "other_income": other,
        "pretax_income": pretax,
        "income_tax": tax,
        "net_income": net,
        "eps_diluted": round(net / SHARES_DILUTED_K, 2),
    }


def fmt_k(v: float, key: str) -> str:
    if key == "eps_diluted":
        return f"${v:.2f}"
    if v == 0:
        return "—"
    s = f"{abs(v):,.0f}"
    return f"({s})" if v < 0 else s


# ---------- PDFs ----------


def write_pdf(path: Path, qi: int, q: Quarter, st: dict[str, float], prior: dict[str, float] | None) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(
        str(path),
        pagesize=LETTER,
        title=f"{COMPANY} {q.name} results",
        leftMargin=0.8 * inch,
        rightMargin=0.8 * inch,
    )
    story: list[Any] = []
    story.append(Paragraph(f"{COMPANY}", styles["Title"]))
    story.append(Paragraph(f"Reports {q.name} Financial Results", styles["Heading2"]))
    story.append(
        Paragraph(f"Quarter ended {q.end:%B %d, %Y}. Fictional company for demonstration.", styles["Italic"])
    )
    story.append(Spacer(1, 10))
    growth = (
        f" up {round((st['total_revenue'] / prior['total_revenue'] - 1) * 100)}% from the prior quarter"
        if prior
        else ""
    )
    story.append(
        Paragraph(
            f"Revenue was approximately ${st['total_revenue'] / 1000:.1f} million{growth}. "
            f"Services momentum continued, and management reiterated full-year guidance. "
            f"Net income was about ${st['net_income'] / 1000:.0f} million. "
            "Figures in this paragraph are rounded; see the condensed statement below.",
            styles["BodyText"],
        )
    )
    story.append(Spacer(1, 14))
    story.append(Paragraph("Condensed Consolidated Statement of Operations", styles["Heading3"]))
    story.append(Paragraph("(Unaudited; in thousands, except per-share data)", styles["Italic"]))
    story.append(Spacer(1, 6))

    rows = [["", q.name]]
    for key in STATEMENT_ORDER:
        rows.append([LINE_LABELS[key][qi], fmt_k(st[key], key)])
    style = TableStyle(
        [
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.black),
            ("FONTSIZE", (0, 0), (-1, -1), 9.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]
    )
    widths = [3.6 * inch, 1.5 * inch]
    if qi == 2:  # Q3: the statement continues on the next page
        story.append(Table(rows[:9], colWidths=widths, style=style))
        story.append(PageBreak())
        story.append(
            Paragraph("Condensed Consolidated Statement of Operations (continued)", styles["Heading3"])
        )
        story.append(Paragraph("(in thousands, except per-share data)", styles["Italic"]))
        story.append(Table([rows[0], *rows[9:]], colWidths=widths, style=style))
    else:
        story.append(Table(rows, colWidths=widths, style=style))
    story.append(Spacer(1, 10))
    story.append(
        Paragraph(
            "(1) Total revenue includes product and services revenue. Diluted share count of "
            f"{SHARES_DILUTED_K:,} thousand.",
            styles["BodyText"],
        )
    )
    doc.build(story)


# ---------- ledgers ----------


def split_amount(total_cents: int, n: int, rng: random.Random) -> list[int]:
    cuts = sorted(rng.sample(range(1, total_cents), n - 1))
    return [b - a for a, b in zip([0, *cuts], [*cuts, total_cents], strict=True)]


def dept_for(acct: str) -> str:
    return DEPARTMENTS.get(acct[:2], DEPARTMENTS.get(acct[:1], "G&A"))


def ledger_rows(qi: int, q: Quarter, st: dict[str, float], rng: random.Random) -> list[dict[str, Any]]:
    rows = []
    days = (q.end - q.start).days
    allocated: dict[str, float] = {}
    for acct, (name, line, share) in ACCOUNTS.items():
        group = [a for a, v in ACCOUNTS.items() if v[1] == line]
        if acct == group[-1]:  # last account in a statement line takes the exact remainder
            dollars = round(st[line] * 1000 - allocated.get(line, 0.0), 2)
        else:
            dollars = round(st[line] * 1000 * share, 2)
            allocated[line] = allocated.get(line, 0.0) + dollars
        if qi == 2 and acct == "4100":
            dollars -= UNBOOKED_Q3_SERVICES_INVOICE
        n = 12 if acct.startswith("4") else rng.randint(8, 22)
        for cents in split_amount(round(dollars * 100), n, rng):
            d = q.start + timedelta(days=rng.randint(0, days))
            rows.append(
                {
                    "date": d,
                    "account": acct,
                    "account_name": name,
                    "department": dept_for(acct),
                    "vendor": rng.choice(VENDORS[acct]),
                    "memo": f"{name} {q.key}",
                    "amount": cents / 100,
                    "is_revenue": acct.startswith("4"),
                }
            )
    rng.shuffle(rows)
    return rows


def fmt_date(d: date, style: int) -> str:
    return [d.isoformat(), f"{d:%m/%d/%Y}", f"{d:%d-%b-%Y}"][style]


def fmt_money(v: float, rng: random.Random) -> str:
    style = rng.randint(0, 2)
    if style == 0:
        return f"{v:.2f}"
    if style == 1:
        return f"{v:,.2f}"
    return f"${v:,.2f}"


def write_ledger(path: Path, qi: int, rows: list[dict[str, Any]], rng: random.Random) -> int:
    """Write one quarter's GL export. Returns the number of junk rows added."""
    junk = 0
    if qi == 2:
        # Different export tool: other headers, signed amounts (credits negative), cp1252.
        with path.open("w", newline="", encoding="cp1252") as fh:
            w = csv.writer(fh)
            w.writerow(
                ["Posting Date", "GL Acct", "GL Description", "Cost Center", "Payee", "Description", "Amount"]
            )
            for r in rows:
                signed = -r["amount"] if r["is_revenue"] else r["amount"]
                amt = f"({abs(signed):,.2f})" if signed < 0 else f"{signed:,.2f}"
                w.writerow(
                    [
                        fmt_date(r["date"], 1),
                        r["account"],
                        r["account_name"],
                        r["department"],
                        r["vendor"],
                        r["memo"],
                        amt,
                    ]
                )
            w.writerow(["09/30/2026", "6320", "Travel", "G&A", "Unknown", "Expense report pending", "N/A"])
            junk += 1
        return junk
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Date", "Account", "Account Name", "Dept", "Vendor", "Memo", "Debit", "Credit"])
        out = []
        for r in rows:
            debit = "" if r["is_revenue"] else fmt_money(r["amount"], rng)
            credit = fmt_money(r["amount"], rng) if r["is_revenue"] else ""
            out.append(
                [
                    fmt_date(r["date"], rng.randint(0, 2)),
                    r["account"],
                    f"{r['account_name']} ",
                    r["department"],
                    r["vendor"],
                    r["memo"],
                    debit,
                    credit,
                ]
            )
        if qi == 1:  # export glitch: a block of rows exported twice
            dupes = out[10:16]
            out += dupes
            junk += len(dupes)
        for row in out:
            w.writerow(row)
    return junk


def generate(out_dir: Path, seed: int = 2026) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    truth: dict[str, Any] = {
        "company": COMPANY,
        "units": "statement in USD thousands; ledger in USD",
        "quarters": {},
    }
    prior = None
    for qi, q in enumerate(QUARTERS):
        st = statement(qi)
        write_pdf(out_dir / f"northwind_{q.key}_earnings.pdf", qi, q, st, prior)
        rows = ledger_rows(qi, q, st, rng)
        ext = "csv"
        junk = write_ledger(out_dir / f"northwind_gl_{q.key}.{ext}", qi, rows, rng)
        ledger_by_account: dict[str, float] = {}
        for r in rows:
            ledger_by_account[r["account"]] = round(ledger_by_account.get(r["account"], 0) + r["amount"], 2)
        truth["quarters"][q.key] = {
            "label": q.name,
            "period_end": q.end.isoformat(),
            "statement_k": st,
            "ledger_by_account_usd": ledger_by_account,
            "ledger_entries": len(rows),
            "junk_rows": junk,
        }
        prior = st
    with (out_dir / "chart_of_accounts.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["account", "account_name", "line_key"])
        for acct, (name, line, _share) in ACCOUNTS.items():
            w.writerow([acct, name, line])
    truth["reconciliation_breaks"] = [
        {
            "quarter": "2026Q3",
            "line": "services_revenue",
            "account": "4100",
            "reported_usd": statement(2)["services_revenue"] * 1000,
            "ledger_usd": truth["quarters"]["2026Q3"]["ledger_by_account_usd"]["4100"],
            "difference_usd": UNBOOKED_Q3_SERVICES_INVOICE,
        }
    ]
    (out_dir / "truth.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
    return truth


if __name__ == "__main__":
    import sys

    generate(Path(sys.argv[1] if len(sys.argv) > 1 else "data/sample"))
