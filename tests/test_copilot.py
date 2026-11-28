import pytest

from finops_copilot import audit
from finops_copilot.copilot import Copilot
from finops_copilot.figures import check_answer
from finops_copilot.planning import RulePlanner, TemplateComposer, fmt_usd


@pytest.mark.parametrize(
    ("question", "line", "period"),
    [
        ("What was total revenue in Q3?", "total_revenue", "2026Q3"),
        ("Net income for Q1 FY2026", "net_income", "2026Q1"),
        ("What was services revenue in q4?", "services_revenue", "2026Q4"),
        ("Diluted EPS for Q2", "eps_diluted", "2026Q2"),
    ],
)
def test_line_lookups_match_truth_and_cite_the_page(copilot, truth, question, line, period):
    run = copilot.ask(question)
    st = truth["quarters"][period]["statement_k"][line]
    expected = st if line == "eps_diluted" else st * 1000
    assert run.status == "completed" and run.steps[0].rows[0][3] == pytest.approx(expected)
    assert fmt_usd(expected) in run.answer.text and "[S1]" in run.answer.text and "page" in run.answer.text
    assert check_answer(run.answer.text, run.steps) == []


def test_margin_is_computed_in_python_from_reported_lines(copilot, truth):
    run = copilot.ask("Gross margin by quarter")
    s2 = run.steps[1]
    assert s2.kind == "python" and s2.backend == "process"
    q4 = truth["quarters"]["2026Q4"]["statement_k"]
    assert s2.value[-1]["gross_margin_pct"] == pytest.approx(
        round(q4["gross_profit"] / q4["total_revenue"] * 100, 2)
    )
    assert "statement_lines" in s2.lineage  # inherited from S1


def test_spend_questions(copilot, truth):
    run = copilot.ask("How much did we spend on cloud hosting in Q4?")
    assert run.steps[0].rows[0][1] == pytest.approx(
        truth["quarters"]["2026Q4"]["ledger_by_account_usd"]["6150"]
    )
    top = copilot.ask("Top vendors in Q2")
    spend = [r[2] for r in top.steps[0].rows]
    assert spend == sorted(spend, reverse=True) and len(spend) <= 10


def test_unknown_question_gets_help_not_a_guess(copilot):
    run = copilot.ask("Tell me a joke")
    assert run.steps == [] and "Offline mode understands" in run.answer.text


def test_reconciliation_proposes_then_posts_only_after_approval(copilot, store, truth):
    brk = truth["reconciliation_breaks"][0]
    run = copilot.ask("Reconcile the ledger to the reported statements")
    assert run.status == "awaiting_approval" and len(run.actions) == 1
    p = run.actions[0].payload
    assert (p["period"], p["account"], p["amount_usd"]) == (
        brk["quarter"],
        brk["account"],
        brk["difference_usd"],
    )
    assert store.scalar("SELECT count(*) FROM journal_adjustments") == 0  # nothing posted yet

    done = copilot.decide(run.actions[0].action_id, "approve", "controller", "invoice found")
    assert done.status == "completed" and done.actions[0].status == "approved"
    assert store.query("SELECT account, amount_usd, approved_by FROM journal_adjustments") == [
        {"account": "4100", "amount_usd": 240000.0, "approved_by": "controller"}
    ]

    again = copilot.ask("Reconcile the ledger to the reported statements")
    assert again.status == "completed" and again.actions == [] and "every one ties" in again.answer.text


def test_rejection_posts_nothing_and_decisions_are_final(copilot, store):
    run = copilot.ask("Reconcile the ledger")
    aid = run.actions[0].action_id
    copilot.decide(aid, "reject", "controller", "needs more evidence")
    assert store.scalar("SELECT count(*) FROM journal_adjustments") == 0
    with pytest.raises(ValueError, match="already rejected"):
        copilot.decide(aid, "approve", "someone")
    with pytest.raises(ValueError, match="reviewer"):
        copilot.decide("A-unknown", "approve", " ")
    with pytest.raises(KeyError):
        copilot.decide("A-unknown", "approve", "x")


def test_approval_after_restart_still_posts_exactly_once(copilot, store):
    run = copilot.ask("Reconcile the ledger")
    fresh = Copilot(store, RulePlanner(store), TemplateComposer())  # new process: no checkpoint
    fresh.decide(run.actions[0].action_id, "approve", "controller")
    assert store.scalar("SELECT count(*) FROM journal_adjustments") == 1
    assert fresh.get_run(run.run_id).status == "completed"


def test_audit_log_records_the_run_and_detects_tampering(copilot, store):
    run = copilot.ask("Reconcile the ledger")
    copilot.decide(run.actions[0].action_id, "approve", "controller")
    events = [e["event"] for e in reversed(audit.events(store, run.run_id))]
    assert events[0] == "question_received" and events[-1] == "run_completed"
    for e in (
        "plan_created",
        "step_executed",
        "answer_composed",
        "action_proposed",
        "action_decided",
        "adjustment_posted",
    ):
        assert e in events
    assert audit.verify(store)["ok"]
    store.execute("UPDATE audit_log SET payload = '{\"amount_usd\": 1}' WHERE event = 'adjustment_posted'")
    result = audit.verify(store)
    assert not result["ok"] and result["broken_at"] is not None


def test_failed_step_is_reported_not_papered_over(copilot, monkeypatch):
    from finops_copilot import copilot as mod

    def broken(*a, **k):
        raise mod.SQLRejected("Query failed: boom")

    monkeypatch.setattr(mod, "run_sql", broken)
    run = copilot.ask("What was total revenue in Q3?")
    assert not run.steps[0].ok and "could not complete" in run.answer.text
