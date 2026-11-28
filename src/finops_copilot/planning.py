"""Planners and composers.

The rule-based planner recognises a handful of finance questions and writes the same kind of
plan Claude would: SQL steps to fetch facts, Python steps for every calculation. It lets the
copilot run (and be tested) with no model at all. The template composer fills a plan's answer
template from step results, so even offline answers cite their steps.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Protocol

from .models import AnswerDraft, Plan, Step, StepResult
from .store import Store


class Planner(Protocol):
    name: str

    def plan(self, question: str, schema: str, feedback: str | None = None) -> Plan: ...


class Composer(Protocol):
    name: str

    def compose(
        self, question: str, plan: Plan, steps: list[StepResult], feedback: str | None = None
    ) -> AnswerDraft: ...


# ---------- formatting used by templates ----------


def fmt_usd(v: float) -> str:
    a = abs(v)
    sign = "-" if v < 0 else ""
    if a >= 1e9:
        return f"{sign}${a / 1e9:.2f}B"
    if a >= 1e6:
        return f"{sign}${a / 1e6:.2f}M"
    if a >= 1000:
        return f"{sign}${a:,.0f}"
    return f"{sign}${a:,.2f}"


FORMATS: dict[str, Callable[[float], str]] = {
    "usd": fmt_usd,
    "pct": lambda v: f"{v * 100:.1f}%",  # value is a fraction
    "pctv": lambda v: f"{v:.1f}%",  # value is already in percent
    "num": lambda v: f"{v:,.0f}",
    "raw": str,
}
PLACEHOLDER = re.compile(r"\{(S\d+(?:\.[\w\-]+)*)(?:\|(\w+))?\}")


def resolve(path: str, steps: dict[str, StepResult]) -> Any:
    parts = path.split(".")
    cur: Any = steps[parts[0]].data()
    for p in parts[1:]:
        if isinstance(cur, list):
            if re.fullmatch(r"-?\d+", p):
                cur = cur[int(p)]
                continue
            cur = cur[0]
        cur = cur[p]
    if isinstance(cur, list) and cur and isinstance(cur[0], dict):
        cur = cur[0]
    return cur


def render_template(template: str, steps: list[StepResult]) -> str:
    by_id = {s.id: s for s in steps}

    def sub(m: re.Match[str]) -> str:
        value = resolve(m.group(1), by_id)
        fmt = FORMATS.get(m.group(2) or "raw", str)
        return fmt(value) if isinstance(value, int | float) and not isinstance(value, bool) else str(value)

    return PLACEHOLDER.sub(sub, template)


# ---------- rule-based planner ----------

LINES = [  # (phrase, line_key, display name) - longest phrases first
    ("services revenue", "services_revenue", "Services revenue"),
    ("product revenue", "product_revenue", "Product revenue"),
    ("total revenue", "total_revenue", "Total revenue"),
    ("cost of revenue", "cost_of_revenue", "Cost of revenue"),
    ("sales and marketing", "sales_marketing", "Sales and marketing expense"),
    ("research and development", "research_development", "R&D expense"),
    ("general and administrative", "general_administrative", "G&A expense"),
    ("operating expenses", "total_operating_expenses", "Total operating expenses"),
    ("operating income", "operating_income", "Operating income"),
    ("earnings per share", "eps_diluted", "Diluted EPS"),
    ("gross profit", "gross_profit", "Gross profit"),
    ("net income", "net_income", "Net income"),
    ("income tax", "income_tax", "Income tax"),
    ("services", "services_revenue", "Services revenue"),
    ("revenue", "total_revenue", "Total revenue"),
    ("sales", "total_revenue", "Total revenue"),
    ("cogs", "cost_of_revenue", "Cost of revenue"),
    ("r&d", "research_development", "R&D expense"),
    ("g&a", "general_administrative", "G&A expense"),
    ("opex", "total_operating_expenses", "Total operating expenses"),
    ("eps", "eps_diluted", "Diluted EPS"),
    ("profit", "net_income", "Net income"),
]
MARGINS = {
    "gross": ("gross_profit", "Gross margin"),
    "operating": ("operating_income", "Operating margin"),
    "net": ("net_income", "Net margin"),
}
PERIOD = re.compile(r"\bq([1-4])(?:\s*(?:fy)?\s*'?(\d{2,4}))?\b", re.I)
RECONCILE = re.compile(
    r"reconcil|tie[sd]? (?:out|to)|ledger (?:vs|versus|against|match)|match(?:es)? the ledger|tie out", re.I
)
SPEND = re.compile(r"\b(spend|spent|spending|vendor|vendors|supplier|paid|cost us)\b", re.I)
GROWTH = re.compile(r"\b(growth|grow|grew|qoq|quarter[- ]over[- ]quarter|trend|change)\b", re.I)

HELP = (
    'Offline mode understands questions like: "What was total revenue in Q3?", '
    '"Gross margin by quarter", "Services revenue growth", "Top vendors in Q2", '
    '"How much did we spend on cloud hosting in Q4?", and "Reconcile the ledger to the reported '
    'statements". With an Anthropic API key, Claude plans any question over the same data.'
)


def period_of(q: str) -> str | None:
    m = PERIOD.search(q)
    if not m:
        return None
    year = m.group(2) or "2026"
    year = f"20{year}" if len(year) == 2 else year
    return f"{year}Q{m.group(1)}"


def line_of(q: str) -> tuple[str, str] | None:
    low = q.lower()
    for phrase, key, name in LINES:
        if re.search(rf"(?<![\w&]){re.escape(phrase)}(?![\w&])", low):
            return key, name
    return None


def sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


class RulePlanner:
    name = "rules (offline)"

    def __init__(self, store: Store) -> None:
        self.store = store

    def plan(self, question: str, schema: str, feedback: str | None = None) -> Plan:
        q = question.strip()
        period = period_of(q)
        pwhere = f" AND period = {sql_str(period)}" if period else ""
        low = q.lower()

        if RECONCILE.search(q):
            return self._reconcile(period)

        if m := re.search(r"\b(gross|operating|net) margin", low):
            num_key, name = MARGINS[m.group(1)]
            field = f"{m.group(1)}_margin_pct"
            return Plan(
                planner=self.name,
                steps=[
                    Step(
                        id="S1",
                        kind="sql",
                        purpose=f"Reported {num_key} and total revenue by quarter",
                        code="SELECT period, line_key, value_usd, doc_id, page FROM statement_lines "
                        f"WHERE line_key IN ('{num_key}', 'total_revenue'){pwhere} ORDER BY period, line_key",
                    ),
                    Step(
                        id="S2",
                        kind="python",
                        purpose=f"{name} per quarter",
                        inputs=["S1"],
                        code=(
                            "by = {}\n"
                            "for r in data['S1']:\n"
                            "    by.setdefault(r['period'], {})[r['line_key']] = r['value_usd']\n"
                            f"result = [{{'period': p, '{field}': round(v['{num_key}'] / v['total_revenue'] * 100, 2)}}\n"
                            "          for p, v in sorted(by.items()) if v.get('total_revenue')]\n"
                        ),
                    ),
                ],
                template=f"{name} was {{S2.-1.{field}|pctv}} in {{S2.-1.period}}, computed in Python "
                "from the reported statement lines [S1][S2]. Each quarter is in the table below.",
            )

        line = line_of(q)
        if line and GROWTH.search(q) and not SPEND.search(q):
            key, name = line
            return Plan(
                planner=self.name,
                steps=[
                    Step(
                        id="S1",
                        kind="sql",
                        purpose=f"Reported {key} by quarter",
                        code="SELECT period, value_usd, doc_id, page FROM statement_lines "
                        f"WHERE line_key = '{key}' ORDER BY period",
                    ),
                    Step(
                        id="S2",
                        kind="python",
                        purpose=f"Quarter-over-quarter growth of {key}",
                        inputs=["S1"],
                        code=(
                            "rows = data['S1']\n"
                            "result = [{'period': b['period'], 'value_usd': b['value_usd'],\n"
                            "           'growth_pct': round((b['value_usd'] / a['value_usd'] - 1) * 100, 2)}\n"
                            "          for a, b in zip(rows, rows[1:]) if a['value_usd']]\n"
                        ),
                    ),
                ],
                template=f"{name} grew {{S2.-1.growth_pct|pctv}} quarter over quarter in {{S2.-1.period}}, "
                "to {S2.-1.value_usd|usd} [S2], computed in Python from the reported lines [S1].",
            )

        if SPEND.search(q) or re.search(r"\btop\b", low):
            return self._spend(q, period, pwhere)

        if line:
            key, name = line
            if period:
                return Plan(
                    planner=self.name,
                    steps=[
                        Step(
                            id="S1",
                            kind="sql",
                            purpose=f"Reported {key} for {period}",
                            code="SELECT period, line_key, label, value_usd, value_reported, scale, doc_id, page "
                            f"FROM statement_lines WHERE line_key = '{key}' AND period = '{period}'",
                        ),
                    ],
                    template=f"{name} for {{S1.period}} was {{S1.value_usd|usd}} [S1], as reported on "
                    "page {S1.page} of {S1.doc_id}.",
                )
            return Plan(
                planner=self.name,
                steps=[
                    Step(
                        id="S1",
                        kind="sql",
                        purpose=f"Reported {key} by quarter",
                        code="SELECT period, value_usd, doc_id, page FROM statement_lines "
                        f"WHERE line_key = '{key}' ORDER BY period",
                    ),
                ],
                template=f"{name} by quarter is in the table below [S1]; the latest, {{S1.-1.period}}, "
                "was {S1.-1.value_usd|usd} [S1].",
            )

        return Plan(planner=self.name, steps=[], note=HELP)

    def _spend(self, q: str, period: str | None, pwhere: str) -> Plan:
        low = q.lower()
        accounts = self.store.query(
            "SELECT account, account_name FROM account_map WHERE account NOT LIKE '4%'"
        )
        vendors = [r["vendor"] for r in self.store.query("SELECT DISTINCT vendor FROM ledger_entries")]
        term_sql, term = None, None
        for a in accounts:
            if a["account_name"].lower() in low:
                term_sql, term = f"account = '{a['account']}'", a["account_name"].lower()
                break
        if term_sql is None:
            for v in sorted(vendors, key=len, reverse=True):
                if len(v) > 2 and v.lower() in low:
                    term_sql, term = f"vendor = {sql_str(v)}", v
                    break
        when = f" in {period}" if period else " across all quarters"
        if term_sql:
            return Plan(
                planner=self.name,
                steps=[
                    Step(
                        id="S1",
                        kind="sql",
                        purpose=f"Ledger spend on {term}{when}",
                        code="SELECT count(*) AS entries, round(sum(amount_usd), 2) AS spend_usd FROM ledger_entries "
                        f"WHERE {term_sql} AND account NOT LIKE '4%'{pwhere}",
                    ),
                ],
                template=f"Spend on {term}{when} was {{S1.spend_usd|usd}} across {{S1.entries|num}} ledger "
                "entries [S1].",
            )
        return Plan(
            planner=self.name,
            steps=[
                Step(
                    id="S1",
                    kind="sql",
                    purpose=f"Top vendors by spend{when}",
                    code="SELECT vendor, count(*) AS entries, round(sum(amount_usd), 2) AS spend_usd "
                    f"FROM ledger_entries WHERE account NOT LIKE '4%'{pwhere} "
                    "GROUP BY vendor ORDER BY spend_usd DESC LIMIT 10",
                ),
            ],
            template=f"The largest vendor{when} was {{S1.vendor}} with {{S1.spend_usd|usd}} across "
            "{S1.entries|num} entries [S1]. The top ten are in the table below.",
        )

    def _reconcile(self, period: str | None) -> Plan:
        keys = [
            r["line_key"] for r in self.store.query("SELECT DISTINCT line_key FROM account_map ORDER BY 1")
        ]
        key_list = ", ".join(sql_str(k) for k in keys) or "''"
        pwhere_s = f" AND s.period = {sql_str(period)}" if period else ""
        pwhere_l = f" WHERE l.period = {sql_str(period)}" if period else ""
        pwhere_j = f" WHERE j.period = {sql_str(period)}" if period else ""
        return Plan(
            planner=self.name,
            propose_adjustments_from="S4",
            steps=[
                Step(
                    id="S1",
                    kind="sql",
                    purpose="Reported statement lines that map to ledger accounts",
                    code="SELECT s.period, s.line_key, s.value_usd AS reported_usd, s.doc_id, s.page "
                    f"FROM statement_lines s WHERE s.line_key IN ({key_list}){pwhere_s} ORDER BY 1, 2",
                ),
                Step(
                    id="S2",
                    kind="sql",
                    purpose="Ledger totals per quarter and statement line",
                    code="SELECT l.period, m.line_key, min(l.account) AS account, count(*) AS entries, "
                    "round(sum(l.amount_usd), 2) AS ledger_usd FROM ledger_entries l "
                    f"JOIN account_map m ON m.account = l.account{pwhere_l} GROUP BY 1, 2 ORDER BY 1, 2",
                ),
                Step(
                    id="S3",
                    kind="sql",
                    purpose="Previously approved journal adjustments",
                    code="SELECT j.period, m.line_key, round(sum(j.amount_usd), 2) AS adjustments_usd "
                    f"FROM journal_adjustments j JOIN account_map m ON m.account = j.account{pwhere_j} "
                    "GROUP BY 1, 2",
                ),
                Step(
                    id="S4",
                    kind="python",
                    purpose="Compare reported vs ledger (plus adjustments)",
                    inputs=["S1", "S2", "S3"],
                    code=(
                        "rep = {(r['period'], r['line_key']): r for r in data['S1']}\n"
                        "led = {(r['period'], r['line_key']): r for r in data['S2']}\n"
                        "adj = {(r['period'], r['line_key']): r['adjustments_usd'] for r in data['S3']}\n"
                        "breaks, checked = [], 0\n"
                        "for key in sorted(rep):\n"
                        "    if key not in led:\n"
                        "        continue\n"
                        "    checked += 1\n"
                        "    ledger = round(led[key]['ledger_usd'] + adj.get(key, 0.0), 2)\n"
                        "    diff = round(rep[key]['reported_usd'] - ledger, 2)\n"
                        "    if abs(diff) >= 0.01:\n"
                        "        breaks.append({'period': key[0], 'line_key': key[1], 'account': led[key]['account'],\n"
                        "                       'reported_usd': rep[key]['reported_usd'], 'ledger_usd': ledger,\n"
                        "                       'difference_usd': diff,\n"
                        "                       'source': rep[key]['doc_id'] + ' page ' + str(rep[key]['page']),\n"
                        "                       'memo': 'Reconciling entry for ' + key[1] + ' ' + key[0]})\n"
                        "result = {'checked': checked, 'break_count': len(breaks), 'breaks': breaks}\n"
                    ),
                ),
            ],
            template="I compared {S4.checked|num} reported statement lines with the general ledger, "
            "including approved adjustments, and {S4.break_count|num} did not tie [S4]. "
            "Each break is listed below; a reconciling journal entry is proposed for each and "
            "needs human approval before it is posted.",
            template_no_breaks="I compared {S4.checked|num} reported statement lines with the general "
            "ledger, including approved adjustments, and every one ties [S4]. "
            "No adjustments are needed.",
        )


class TemplateComposer:
    name = "template"

    def compose(
        self, question: str, plan: Plan, steps: list[StepResult], feedback: str | None = None
    ) -> AnswerDraft:
        if not steps:
            return AnswerDraft(text=plan.note or HELP)
        failed = [s for s in steps if not s.ok]
        if failed:
            return AnswerDraft(
                text=f"I could not complete the analysis: step {failed[0].id} failed "
                f"({(failed[0].error or '')[:200]})."
            )
        template = plan.template
        if plan.template_no_breaks and plan.propose_adjustments_from:
            src = next((s for s in steps if s.id == plan.propose_adjustments_from), None)
            if src and isinstance(src.value, dict) and not src.value.get("breaks"):
                template = plan.template_no_breaks
        if template:
            try:
                return AnswerDraft(text=render_template(template, steps))
            except (KeyError, IndexError, TypeError):
                pass
        return AnswerDraft(text=f"The results are in the table below [{steps[-1].id}].")
