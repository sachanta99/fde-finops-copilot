"""The model (Claude by default, or OpenAI) as planner and composer, via PydanticAI agents with typed (Pydantic) output.

The planner writes SQL and Python steps; it never sees or produces final numbers. The composer
sees the step results and writes the answer, which the number guard then checks.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.models import Model

from .models import AnswerDraft, Plan, StepResult

PLANNER_INSTRUCTIONS = """\
You are the planning agent of a financial-operations copilot. Turn the user's question into a
short plan of steps that run against a DuckDB database. You never answer with numbers yourself.

Rules:
- SQL steps: exactly one read-only DuckDB SELECT over the tables listed. Prefer simple SELECTs
  with joins and filters (no CTEs or subqueries) so the system can trace each result back to its
  source PDF page or ledger row. Use round(sum(x), 2) for money sums.
- Reported figures (revenue, net income, EPS...) come from statement_lines. Transactions,
  vendors and spend come from ledger_entries. Ledger amounts are dollars; statement_lines.value_usd
  is already scaled to dollars.
- ALL arithmetic beyond SQL aggregation (ratios, growth, margins, differences) goes in a Python
  step. Python steps receive earlier results as data['S1'] etc. (SQL results are lists of row
  dicts) and must assign the answer to `result`. Only math, statistics, decimal, fractions,
  datetime, itertools and collections can be imported. No files, no network.
- Number steps S1, S2, ... in order. At most 8 steps.
- Only if the user asks to reconcile or tie out the ledger: end with a Python step whose result
  is {"checked": n, "break_count": k, "breaks": [{period, account, line_key, reported_usd,
  ledger_usd, difference_usd, memo}]}, include approved journal_adjustments in the ledger side,
  and set propose_adjustments_from to that step's id. Breaks are proposals a human must approve.
"""

COMPOSER_INSTRUCTIONS = """\
You are the answer-writing agent of a financial-operations copilot. Write a concise, direct
answer (Markdown, a few sentences) to the user's question using ONLY the step results given.

Rules:
- Every figure must be copied from a step result (you may present 58547000.0 as $58.55M or
  $58,547,000, and 0.3301 as 33.0%). Never compute, estimate or round to a new value.
- Every sentence that contains a figure must cite the step(s) it came from, like [S2].
- Mention the source PDF page or ledger when the step result includes doc_id/page.
- If a step failed or data is missing, say so plainly.
- If reconciliation breaks were found, say a reconciling entry is proposed and awaits approval.
"""


def make_model(provider: str, api_key: str, model_name: str) -> Model:
    """Claude by default; OpenAI also supported. Both via PydanticAI, same typed outputs."""
    if provider == "openai":
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider

        return OpenAIChatModel(model_name, provider=OpenAIProvider(api_key=api_key))
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    return AnthropicModel(model_name, provider=AnthropicProvider(api_key=api_key))


def describe_error(exc: BaseException) -> str:
    text = re.sub(r"sk-[A-Za-z0-9_\-]+", "sk-***", str(exc)).replace("\n", " ")
    return f"{type(exc).__name__}: {text[:300]}"


class LLMPlanner:
    def __init__(self, model: Model | str, label: str) -> None:
        self.name = label
        self._agent: Agent[None, Plan] = Agent(
            model, output_type=Plan, instructions=PLANNER_INSTRUCTIONS, retries=2
        )

    def plan(self, question: str, schema: str, feedback: str | None = None) -> Plan:
        prompt = f"Database tables:\n{schema}\n\nQuestion: {question}"
        if feedback:
            prompt += f"\n\nYour previous plan failed. Fix it:\n{feedback}"
        plan = self._agent.run_sync(prompt).output
        plan.planner = self.name
        return plan


def results_for_prompt(steps: list[StepResult], max_rows: int = 40) -> str:
    parts = []
    for s in steps:
        head = f"[{s.id}] {s.kind.upper()} - {s.purpose}"
        if not s.ok:
            parts.append(f"{head}\nFAILED: {s.error}")
            continue
        body: Any = s.records()[:max_rows] if s.kind == "sql" else s.value
        more = (
            f" (first {max_rows} of {len(s.rows)} rows)" if s.kind == "sql" and len(s.rows) > max_rows else ""
        )
        parts.append(f"{head}{more}\n{json.dumps(body, default=str)[:6000]}")
    return "\n\n".join(parts)


class LLMComposer:
    def __init__(self, model: Model | str, label: str) -> None:
        self.name = label
        self._agent: Agent[None, AnswerDraft] = Agent(
            model, output_type=AnswerDraft, instructions=COMPOSER_INSTRUCTIONS, retries=2
        )

    def compose(
        self, question: str, plan: Plan, steps: list[StepResult], feedback: str | None = None
    ) -> AnswerDraft:
        prompt = f"Question: {question}\n\nStep results:\n{results_for_prompt(steps)}"
        if feedback:
            prompt += (
                f"\n\nYour previous answer was rejected by the number guard. Fix exactly these:\n{feedback}"
            )
        return self._agent.run_sync(prompt).output
