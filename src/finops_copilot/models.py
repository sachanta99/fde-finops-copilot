"""Typed objects that flow through the copilot: plans, step results, answers, actions."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Step(BaseModel):
    id: str = Field(description="Step id, e.g. 'S1'. Cite it in the answer as [S1].")
    kind: Literal["sql", "python"]
    purpose: str = Field(description="One line: what this step establishes.")
    code: str = Field(description="A single DuckDB SELECT, or Python that assigns `result`.")
    inputs: list[str] = Field(
        default_factory=list,
        description="Python only: ids of earlier steps; each is available as data['S1'] "
        "(a list of row dicts for SQL steps, the result value for Python steps).",
    )


class Plan(BaseModel):
    steps: list[Step] = Field(max_length=8)
    propose_adjustments_from: str | None = Field(
        default=None,
        description="Id of a Python step whose result has a 'breaks' list of "
        "{period, account, line_key, difference_usd, memo}. Each break becomes a journal "
        "adjustment that a human must approve. Leave null unless the user asked to reconcile.",
    )
    template: str | None = Field(default=None, exclude=True)
    template_no_breaks: str | None = Field(default=None, exclude=True)
    planner: str = Field(default="", exclude=True)
    note: str | None = Field(default=None, exclude=True)


class StepResult(BaseModel):
    id: str
    kind: Literal["sql", "python"]
    purpose: str
    code: str
    inputs: list[str] = Field(default_factory=list)
    ok: bool
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    value: Any = None
    error: str | None = None
    elapsed_ms: float = 0.0
    backend: str | None = None
    lineage: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    lineage_note: str | None = None

    def records(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, r, strict=True)) for r in self.rows]

    def data(self) -> Any:
        """What a later Python step sees as data[id]."""
        return self.records() if self.kind == "sql" else self.value


class AnswerDraft(BaseModel):
    text: str = Field(
        description="Markdown answer. Every figure must be copied from a step result and the "
        "sentence must cite that step, e.g. 'Q3 revenue was $58.5M [S1].'"
    )


class GuardIssue(BaseModel):
    kind: Literal["uncited", "ungrounded_number", "unknown_step"]
    detail: str


class Answer(BaseModel):
    text: str
    author: str
    attempts: int = 1
    rejected_drafts: list[list[GuardIssue]] = Field(default_factory=list)


class ActionView(BaseModel):
    action_id: str
    run_id: str
    kind: str
    status: Literal["pending", "approved", "rejected"]
    payload: dict[str, Any]
    reviewer: str | None = None
    note: str | None = None


class RunView(BaseModel):
    run_id: str
    question: str
    status: Literal["completed", "awaiting_approval", "failed"]
    planner: str
    steps: list[StepResult]
    answer: Answer | None
    actions: list[ActionView] = Field(default_factory=list)
    error: str | None = None
