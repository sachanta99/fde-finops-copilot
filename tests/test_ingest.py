from pathlib import Path

import pytest

from finops_copilot.ingest import ingest_path
from finops_copilot.ingest.ledger import ParseError, map_headers, normalise_vendor, parse_date, parse_money
from finops_copilot.ingest.pdf import parse_number
from finops_copilot.sample_data import QUARTERS, statement, write_pdf
from finops_copilot.store import Store


def test_every_statement_line_matches_ground_truth(store, truth):
    rows = store.query("SELECT period, line_key, value_usd, unit FROM statement_lines")
    assert len(rows) == 4 * 15
    for r in rows:
        expected = truth["quarters"][r["period"]]["statement_k"][r["line_key"]]
        scale = 1 if r["unit"] == "USD/share" else 1000
        assert r["value_usd"] == pytest.approx(expected * scale), (r["period"], r["line_key"])


def test_statement_split_across_pages_keeps_page_numbers(store):
    pages = dict(
        store.query("SELECT line_key, page FROM statement_lines WHERE period = '2026Q3'")
        and [
            (r["line_key"], r["page"])
            for r in store.query("SELECT line_key, page FROM statement_lines WHERE period = '2026Q3'")
        ]
    )
    assert pages["total_revenue"] == 1 and pages["net_income"] == 2


def test_ledger_totals_match_ground_truth_to_the_cent(store, truth):
    rows = store.query(
        "SELECT period, account, round(sum(amount_usd), 2) AS usd FROM ledger_entries GROUP BY 1, 2"
    )
    assert len(rows) == 4 * 10
    for r in rows:
        assert r["usd"] == pytest.approx(
            truth["quarters"][r["period"]]["ledger_by_account_usd"][r["account"]], abs=0.005
        )


def test_messy_ledger_problems_are_logged_not_hidden(store, truth):
    issues = store.query("SELECT doc_id, severity, issue FROM ingest_issues")
    by = [(i["severity"], i["issue"]) for i in issues]
    assert by.count(("warning", "Exact duplicate row skipped")) == truth["quarters"]["2026Q2"]["junk_rows"]
    assert ("error", "Row skipped: unparseable amount 'N/A'") in by
    assert any("cp1252" in i for _, i in by)
    assert any("Signed 'Amount'" in i for _, i in by)
    loaded = store.scalar("SELECT count(*) FROM ledger_entries")
    assert loaded == sum(q["ledger_entries"] for q in truth["quarters"].values())


def test_vendor_names_are_normalised(store):
    vendors = {
        r["vendor"] for r in store.query("SELECT DISTINCT vendor FROM ledger_entries WHERE account = '6150'")
    }
    assert vendors == {"Amazon Web Services", "Google Cloud"}
    raw = {
        r["vendor_raw"]
        for r in store.query("SELECT DISTINCT vendor_raw FROM ledger_entries WHERE account = '6150'")
    }
    assert {"AWS", "aws"} <= raw  # spellings kept as exported (whitespace trimmed) for traceability


def test_reingesting_identical_files_is_a_no_op(store, sample_dir):
    assert ingest_path(store, sample_dir) == {"pdf": 0, "ledger": 0, "skipped": 8}


def test_subtotal_that_does_not_foot_is_flagged(tmp_path: Path):
    st = statement(0)
    st["total_revenue"] += 7  # a typo in the release
    write_pdf(tmp_path / "bad_2026Q1.pdf", 0, QUARTERS[0], st, None)
    s = Store(":memory:")
    ingest_path(s, tmp_path)
    issues = [r["issue"] for r in s.query("SELECT issue FROM ingest_issues")]
    assert any("total_revenue does not foot" in i for i in issues)


@pytest.mark.parametrize(("text", "value"), [("1,234", 1234), ("(310)", -310), ("—", 0), ("$0.17", 0.17)])
def test_parse_number(text, value):
    assert parse_number(text) == pytest.approx(value)


@pytest.mark.parametrize(("text", "value"), [("$1,234.50", 1234.5), ("(99.10)", -99.1), ("", 0), ("-5", -5)])
def test_parse_money(text, value):
    assert parse_money(text) == pytest.approx(value)


def test_parse_errors():
    with pytest.raises(ParseError):
        parse_money("N/A")
    with pytest.raises(ParseError):
        parse_date("31st of June")
    assert str(parse_date("15-Jan-2026")) == "2026-01-15"
    assert normalise_vendor("  aws ") == "Amazon Web Services"
    assert map_headers(["Posting Date", "GL Acct", "Amount"]) == {
        "date": "Posting Date",
        "account": "GL Acct",
        "amount": "Amount",
    }


def test_ledger_missing_columns_is_rejected(tmp_path: Path):
    (tmp_path / "broken.csv").write_text("When,What\n2026-01-01,x\n", encoding="utf-8")
    s = Store(":memory:")
    with pytest.raises(ParseError):
        ingest_path(s, tmp_path)
    assert s.scalar("SELECT count(*) FROM ingest_issues WHERE severity = 'error'") == 1
