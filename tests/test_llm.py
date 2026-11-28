"""The model-driven path, with PydanticAI's TestModel / FunctionModel standing in for the API."""

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from finops_copilot import audit
from finops_copilot.config import Settings, build_copilot
from finops_copilot.copilot import Copilot
from finops_copilot.llm import LLMComposer, LLMPlanner

PLAN = {
    "steps": [
        {
            "id": "S1",
            "kind": "sql",
            "purpose": "Q3 revenue",
            "code": "SELECT value_usd, doc_id, page FROM statement_lines WHERE line_key = 'total_revenue' AND period = '2026Q3'",
            "inputs": [],
        },
    ],
    "propose_adjustments_from": None,
}


def scripted(*outputs: dict) -> FunctionModel:
    """A model that returns the given structured outputs in turn (last one repeats)."""
    calls = {"n": 0}

    def fn(messages, info: AgentInfo) -> ModelResponse:
        out = outputs[min(calls["n"], len(outputs) - 1)]
        calls["n"] += 1
        tool = info.output_tools[0].name
        return ModelResponse(parts=[ToolCallPart(tool, out)])

    return FunctionModel(fn)


def test_llm_plan_and_grounded_answer(store):
    c = Copilot(
        store,
        LLMPlanner(TestModel(custom_output_args=PLAN), "test"),
        LLMComposer(scripted({"text": "Q3 revenue was $58.55M [S1], from page 1."}), "test"),
    )
    run = c.ask("What was revenue in Q3?")
    assert run.answer.author == "test" and run.answer.attempts == 1 and "$58.55M" in run.answer.text


def test_fabricated_figure_is_rejected_then_fixed(store):
    composer = LLMComposer(
        scripted({"text": "Q3 revenue was $61.2M [S1]."}, {"text": "Q3 revenue was $58.55M [S1]."}), "test"
    )
    c = Copilot(store, LLMPlanner(TestModel(custom_output_args=PLAN), "test"), composer)
    run = c.ask("What was revenue in Q3?")
    assert run.answer.attempts == 2 and run.answer.rejected_drafts[0][0].kind == "ungrounded_number"
    assert "$61.2M" not in run.answer.text


def test_two_bad_drafts_fall_back_to_safe_text(store):
    composer = LLMComposer(scripted({"text": "Revenue was huge: $99.9M."}), "test")
    c = Copilot(store, LLMPlanner(TestModel(custom_output_args=PLAN), "test"), composer)
    run = c.ask("What was revenue in Q3?")
    assert run.answer.author == "template" and "$99.9M" not in run.answer.text
    assert len(run.answer.rejected_drafts) == 2


def test_failed_step_triggers_one_repair(store):
    bad = {
        "steps": [
            {
                "id": "S1",
                "kind": "sql",
                "purpose": "x",
                "code": "SELECT nope FROM ledger_entries",
                "inputs": [],
            }
        ]
    }
    planner = LLMPlanner(scripted(bad, PLAN), "test")
    c = Copilot(store, planner, LLMComposer(scripted({"text": "Q3 revenue was $58.55M [S1]."}), "test"))
    run = c.ask("What was revenue in Q3?")
    assert run.steps[0].ok
    plans = [e for e in audit.events(store, run.run_id) if e["event"] == "plan_created"]
    assert len(plans) == 2 and any(p["payload"]["repair"] for p in plans)


def test_model_outage_is_recorded_and_answered_safely(store):
    def down(messages, info):
        raise RuntimeError("upstream 529 overloaded sk-ant-api03-secret")

    c = Copilot(store, LLMPlanner(FunctionModel(down), "test"), LLMComposer(FunctionModel(down), "test"))
    run = c.ask("What was revenue in Q3?")
    assert run.steps == [] and "planner: RuntimeError" in (run.error or "")
    assert "secret" not in (run.error or "")


def test_settings_choose_provider(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for k in ("FINOPS_MODEL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "FINOPS_OFFLINE"):
        monkeypatch.delenv(k, raising=False)
    s = Settings.from_env()
    assert s.provider == "anthropic" and not s.llm_enabled
    monkeypatch.setenv("ANTHROPIC_API_KEY", "paste-here")
    assert not Settings.from_env().llm_enabled  # placeholder is not a key
    monkeypatch.setenv("FINOPS_MODEL", "openai:gpt-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    s = Settings.from_env()
    assert s.provider == "openai" and s.model_name == "gpt-test" and s.llm_enabled
    assert not Settings.from_env(offline=True).llm_enabled
    c = build_copilot(s, store=None if False else __import__("finops_copilot.store").store.Store(":memory:"))
    assert c.planner.name == "openai:gpt-test"


def _unused() -> None:  # keep imports used by type checkers
    _ = (TextPart,)
