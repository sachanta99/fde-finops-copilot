import pytest

from finops_copilot.figures import check_answer, extract
from finops_copilot.models import StepResult
from finops_copilot.sandbox import run_python
from finops_copilot.sqltool import SQLRejected, lineage_query, run_sql, validate

# ---------- SQL ----------


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM ledger_entries",
        "UPDATE statement_lines SET value_usd = 0",
        "DROP TABLE runs",
        "SELECT * FROM audit_log",
        "SELECT * FROM actions",
        "SELECT * FROM read_csv('secrets.csv')",
        "SELECT * FROM main.ledger_entries",
        "SELECT 1; SELECT 2",
        "ATTACH 'other.db'",
        "COPY ledger_entries TO 'out.csv'",
        "INSTALL httpfs",
    ],
)
def test_sql_guard_rejects(store, sql):
    with pytest.raises(SQLRejected):
        run_sql(store, sql)


def test_sql_result_and_lineage_to_pdf_pages(store):
    r = run_sql(
        store, "SELECT period, value_usd FROM statement_lines WHERE line_key = 'net_income' ORDER BY period"
    )
    assert [row[0] for row in r.rows] == ["2026Q1", "2026Q2", "2026Q3", "2026Q4"]
    pages = {(x["doc_id"], x["page"]) for x in r.lineage["statement_lines"]}
    assert ("northwind_2026Q3_earnings", 2) in pages and len(pages) == 4


def test_lineage_through_joins_and_aggregates(store):
    r = run_sql(
        store,
        "SELECT round(sum(l.amount_usd), 2) AS usd FROM ledger_entries l "
        "JOIN account_map m ON m.account = l.account "
        "WHERE m.line_key = 'services_revenue' AND l.period = '2026Q3'",
    )
    assert r.rows == [[13_659_000.0]]
    rows = r.lineage["ledger_entries"]
    assert len(rows) == 12 and all(x["doc_id"] == "northwind_gl_2026Q3" for x in rows)


def test_lineage_not_derived_for_ctes(store):
    r = run_sql(store, "WITH t AS (SELECT * FROM statement_lines) SELECT count(*) FROM t")
    assert r.lineage == {} and "not derived" in r.lineage_note
    assert lineage_query(validate("SELECT 1")) is None


def test_failed_query_reports_error(store):
    with pytest.raises(SQLRejected, match="Query failed"):
        run_sql(store, "SELECT no_such_column FROM ledger_entries")


# ---------- sandbox ----------


def test_sandbox_computes_with_inputs():
    out = run_python(
        "from decimal import Decimal\nresult = float(sum(Decimal(str(r['x'])) for r in data['S1']))",
        {"S1": [{"x": 0.1}, {"x": 0.2}]},
    )
    assert out.ok and out.result == pytest.approx(0.3) and out.backend == "process"


@pytest.mark.parametrize(
    ("code", "needle"),
    [
        ("import os\nresult = 1", "import os"),
        ("import subprocess\nresult = 1", "import subprocess"),
        ("from pathlib import Path\nresult = 1", "pathlib"),
        ("result = open('x').read()", "open"),
        ("result = eval('1+1')", "eval"),
        ("result = ().__class__.__mro__", "attribute __"),
        ("result = getattr(1, 'real')", "getattr"),
        ("x = 1", "assign its answer"),
        ("result = 1 / 0", "ZeroDivisionError"),
    ],
)
def test_sandbox_rejects(code, needle):
    out = run_python(code)
    assert not out.ok and needle in out.error


def test_sandbox_times_out():
    out = run_python("while True:\n    pass", timeout=1.5)
    assert not out.ok and "Timed out" in out.error


# ---------- number guard ----------


def _step(value=None, rows=None, columns=None, sid="S1"):
    return StepResult(
        id=sid,
        kind="python" if value is not None else "sql",
        purpose="p",
        code="c",
        ok=True,
        value=value,
        rows=rows or [],
        columns=columns or [],
    )


def test_guard_accepts_grounded_cited_figures():
    steps = [_step(rows=[[58_547_000.0, 0.5846]], columns=["usd", "margin"])]
    assert check_answer("Revenue was $58.55M [S1] and margin 58.5% [S1].", steps) == []
    assert check_answer("Revenue was $58,547,000 [S1].", steps) == []


def test_guard_catches_ungrounded_uncited_and_unknown():
    steps = [_step(value={"total": 13_659_000.0})]
    kinds = {
        i.kind
        for i in check_answer(
            "Services were $13.7M [S1]. Margins hit 61.2% [S1]. Revenue was $13.66M. See [S9].", steps
        )
    }
    assert kinds == {"ungrounded_number", "uncited", "unknown_step"}


def test_guard_ignores_periods_pages_rows_and_accounts():
    text = "In 2026Q3 (Q3 FY2026), page 2 of northwind_2026Q3_earnings, rows 4-9, account 4100 [S1]."
    assert extract(text) == []
