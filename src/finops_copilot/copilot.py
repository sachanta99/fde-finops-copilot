"""The copilot workflow (LangGraph) and the service the API and CLI call.

    plan -> execute -> (repair -> execute) -> compose -> propose -> review (human) -> done

- execute: SQL through the read-only guard, Python in the sandbox; lineage per step.
- repair: if a step fails and Claude is planning, it re-plans once with the error.
- compose: the answer must pass the number guard; one retry, then a template fallback.
- propose/review: reconciliation breaks become journal adjustments. The graph pauses with
  LangGraph's interrupt() until a human approves or rejects each one; only then is anything
  written to journal_adjustments.
Every step is written to the hash-chained audit log.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import audit
from .figures import check_answer
from .llm import describe_error
from .models import ActionView, Answer, AnswerDraft, GuardIssue, Plan, RunView, StepResult
from .planning import Composer, Planner, RulePlanner, TemplateComposer
from .sandbox import run_python
from .sqltool import SQLRejected, run_sql
from .store import Store

MAX_REPAIRS = 1
MODEL_COOLDOWN_S = 300.0


class State(TypedDict, total=False):
    run_id: str
    question: str
    plan: Plan
    steps: list[StepResult]
    answer: Answer
    action_ids: list[str]
    repairs: int
    errors: list[str]


def execute_plan(store: Store, plan: Plan, run_id: str) -> list[StepResult]:
    results: dict[str, StepResult] = {}
    out: list[StepResult] = []
    for step in plan.steps:
        base: dict[str, Any] = {
            "id": step.id,
            "kind": step.kind,
            "purpose": step.purpose,
            "code": step.code,
            "inputs": step.inputs,
        }
        if step.kind == "sql":
            try:
                r = run_sql(store, step.code)
                res = StepResult(
                    **base,
                    ok=True,
                    columns=r.columns,
                    rows=r.rows,
                    elapsed_ms=r.elapsed_ms,
                    lineage=r.lineage,
                    lineage_note=r.lineage_note,
                )
            except SQLRejected as exc:
                res = StepResult(**base, ok=False, error=str(exc))
        else:
            missing = [i for i in step.inputs if i not in results or not results[i].ok]
            if missing:
                res = StepResult(**base, ok=False, error=f"Inputs unavailable: {', '.join(missing)}")
            else:
                sb = run_python(step.code, {i: results[i].data() for i in step.inputs})
                lineage: dict[str, list[dict[str, Any]]] = {}
                for i in step.inputs:
                    for table, items in results[i].lineage.items():
                        lineage.setdefault(table, []).extend(items)
                res = StepResult(
                    **base,
                    ok=sb.ok,
                    value=sb.result,
                    error=sb.error,
                    elapsed_ms=sb.elapsed_ms,
                    backend=sb.backend,
                    lineage=lineage,
                    lineage_note="Inherited from input steps." if lineage else None,
                )
        results[step.id] = res
        out.append(res)
        audit.append(
            store,
            "step_executed",
            run_id,
            step=step.id,
            kind=step.kind,
            purpose=step.purpose,
            code=step.code,
            ok=res.ok,
            error=res.error,
            rows=len(res.rows),
            value=res.value if step.kind == "python" else None,
            lineage={t: len(v) for t, v in res.lineage.items()},
            elapsed_ms=round(res.elapsed_ms, 1),
        )
    return out


class Copilot:
    def __init__(self, store: Store, planner: Planner, composer: Composer) -> None:
        self.store = store
        self.planner = planner
        self.composer = composer
        self.template = TemplateComposer()
        self.fallback = RulePlanner(store)
        self._model_down_until = 0.0
        self.graph = self._build()

    @property
    def uses_model(self) -> bool:
        return not isinstance(self.planner, RulePlanner)

    def model_available(self) -> bool:
        return self.uses_model and time.monotonic() >= self._model_down_until

    def _model_failed(self, exc: BaseException) -> None:
        """Errors that will not fix themselves (no credit, bad key) pause model calls for a while,
        so every question does not wait on a call that is bound to fail."""
        text = f"{type(exc).__name__} {exc}".lower()
        if any(k in text for k in ("quota", "credit balance", "401", "403", "authentication", "permission")):
            self._model_down_until = time.monotonic() + MODEL_COOLDOWN_S

    # ----- graph -----

    def _build(self) -> Any:
        store = self.store

        def plan_node(state: State) -> State:
            feedback = None
            if state.get("steps"):
                bad = [s for s in state["steps"] if not s.ok]
                feedback = "\n".join(f"{s.id} ({s.kind}) failed: {s.error}\nCode:\n{s.code}" for s in bad)
            errors = list(state.get("errors", []))
            plan: Plan | None = None
            if self.uses_model and not self.model_available() and not feedback:
                errors.append(
                    "planner: model unavailable (recent quota or authentication error); "
                    "using the offline planner"
                )
            else:
                try:
                    plan = self.planner.plan(state["question"], store.describe(), feedback)
                except Exception as exc:  # model or network failure
                    errors.append(f"planner: {describe_error(exc)}")
                    self._model_failed(exc)
            if plan is None:
                if feedback and state.get("plan"):
                    plan = state["plan"]  # a failed repair keeps the original plan and its errors
                else:
                    plan = self.fallback.plan(state["question"], store.describe())
                    plan.planner = f"{self.fallback.name} - fallback" if self.uses_model else plan.planner
            audit.append(
                store,
                "plan_created",
                state["run_id"],
                planner=plan.planner or self.planner.name,
                repair=bool(feedback),
                steps=[s.model_dump() for s in plan.steps],
                propose_adjustments_from=plan.propose_adjustments_from,
                errors=errors[-1:],
            )
            return {
                "plan": plan,
                "errors": errors,
                "repairs": state.get("repairs", 0) + (1 if feedback else 0),
            }

        def execute_node(state: State) -> State:
            return {"steps": execute_plan(store, state["plan"], state["run_id"])}

        def after_execute(state: State) -> Literal["plan", "compose"]:
            failed = any(not s.ok for s in state["steps"])
            can_repair = (
                self.model_available()
                and state["plan"].planner == self.planner.name
                and state.get("repairs", 0) < MAX_REPAIRS
            )
            return "plan" if failed and can_repair else "compose"

        def compose_node(state: State) -> State:
            q, plan, steps = state["question"], state["plan"], state["steps"]
            errors = list(state.get("errors", []))
            rejected: list[list[GuardIssue]] = []
            attempts = 0
            feedback = None
            use_model = not isinstance(self.composer, TemplateComposer) and self.model_available()
            if use_model and steps and not (plan.template and plan.planner != self.planner.name):
                for _ in range(2):
                    attempts += 1
                    try:
                        draft = self.composer.compose(q, plan, steps, feedback)
                    except Exception as exc:
                        errors.append(f"composer: {describe_error(exc)}")
                        self._model_failed(exc)
                        break
                    issues = check_answer(draft.text, steps)
                    if not issues:
                        answer = Answer(
                            text=draft.text,
                            author=self.composer.name,
                            attempts=attempts,
                            rejected_drafts=rejected,
                        )
                        audit.append(
                            store,
                            "answer_composed",
                            state["run_id"],
                            author=answer.author,
                            attempts=attempts,
                            rejected=len(rejected),
                            text=answer.text,
                        )
                        return {"answer": answer, "errors": errors}
                    rejected.append(issues)
                    feedback = "\n".join(f"- {i.kind}: {i.detail}" for i in issues)
            draft = self.template.compose(q, plan, steps)
            issues = check_answer(draft.text, steps)
            if issues:  # never show an unverified figure, even from a template
                draft = AnswerDraft(
                    text="The results are in the step tables below; I could not write a "
                    "summary that passed the number check."
                )
            answer = Answer(
                text=draft.text, author="template", attempts=attempts + 1, rejected_drafts=rejected
            )
            audit.append(
                store,
                "answer_composed",
                state["run_id"],
                author="template",
                attempts=answer.attempts,
                rejected=len(rejected),
                text=answer.text,
            )
            return {"answer": answer, "errors": errors}

        def propose_node(state: State) -> State:
            plan, steps = state["plan"], state["steps"]
            src = plan.propose_adjustments_from
            step = next((s for s in steps if s.id == src and s.ok), None)
            breaks = step.value.get("breaks", []) if step and isinstance(step.value, dict) else []
            ids = []
            for b in breaks:
                try:
                    payload = {
                        "period": str(b["period"]),
                        "account": str(b["account"]),
                        "line_key": str(b.get("line_key", "")),
                        "amount_usd": round(float(b["difference_usd"]), 2),
                        "reported_usd": b.get("reported_usd"),
                        "ledger_usd": b.get("ledger_usd"),
                        "memo": str(b.get("memo") or "Reconciling entry")[:200],
                        "source_step": src,
                        "evidence": b.get("source"),
                    }
                except (KeyError, TypeError, ValueError):
                    continue
                aid = f"A-{uuid.uuid4().hex[:8]}"
                store.execute(
                    "INSERT INTO actions (action_id, run_id, kind, status, payload) VALUES (?, ?, ?, ?, ?)",
                    [aid, state["run_id"], "journal_adjustment", "pending", json.dumps(payload)],
                )
                audit.append(store, "action_proposed", state["run_id"], action_id=aid, **payload)
                ids.append(aid)
            return {"action_ids": ids}

        def after_propose(state: State) -> Literal["review", "__end__"]:
            return "review" if state.get("action_ids") else "__end__"

        def review_node(state: State) -> State:
            decisions = interrupt({"action_ids": state["action_ids"]})
            apply_decisions(store, state["run_id"], decisions)
            return {}

        g = StateGraph(State)
        g.add_node("plan", plan_node)
        g.add_node("execute", execute_node)
        g.add_node("compose", compose_node)
        g.add_node("propose", propose_node)
        g.add_node("review", review_node)
        g.add_edge(START, "plan")
        g.add_edge("plan", "execute")
        g.add_conditional_edges("execute", after_execute, {"plan": "plan", "compose": "compose"})
        g.add_edge("compose", "propose")
        g.add_conditional_edges("propose", after_propose, {"review": "review", END: END})
        g.add_edge("review", END)
        serde = JsonPlusSerializer(
            allowed_msgpack_modules=[
                ("finops_copilot.models", "Plan"),
                ("finops_copilot.models", "Step"),
                ("finops_copilot.models", "StepResult"),
                ("finops_copilot.models", "Answer"),
                ("finops_copilot.models", "GuardIssue"),
            ]
        )
        return g.compile(checkpointer=InMemorySaver(serde=serde))

    # ----- service API -----

    def ask(self, question: str) -> RunView:
        run_id = f"R-{uuid.uuid4().hex[:10]}"
        self.store.execute(
            "INSERT INTO runs (run_id, question, status, planner) VALUES (?, ?, 'running', ?)",
            [run_id, question, self.planner.name],
        )
        audit.append(
            self.store,
            "question_received",
            run_id,
            question=question,
            planner=self.planner.name,
            composer=self.composer.name,
        )
        config = {"configurable": {"thread_id": run_id}}
        try:
            state = self.graph.invoke({"run_id": run_id, "question": question}, config)
        except Exception as exc:
            self._save(run_id, "failed", None, error=describe_error(exc))
            audit.append(self.store, "run_failed", run_id, error=describe_error(exc))
            raise
        status = "awaiting_approval" if self.graph.get_state(config).next else "completed"
        self._save(run_id, status, state)
        if status == "completed":
            audit.append(self.store, "run_completed", run_id)
        return self.get_run(run_id)

    def decide(
        self, action_id: str, decision: Literal["approve", "reject"], reviewer: str, note: str = ""
    ) -> RunView:
        if not reviewer.strip():
            raise ValueError("A reviewer name is required.")
        row = self.store.query("SELECT run_id, status FROM actions WHERE action_id = ?", [action_id])
        if not row:
            raise KeyError(action_id)
        if row[0]["status"] != "pending":
            raise ValueError(f"{action_id} was already {row[0]['status']}.")
        run_id = row[0]["run_id"]
        status = "approved" if decision == "approve" else "rejected"
        self.store.execute(
            "UPDATE actions SET status = ?, reviewer = ?, note = ?, decided_at = now() WHERE action_id = ?",
            [status, reviewer.strip(), note, action_id],
        )
        audit.append(
            self.store,
            "action_decided",
            run_id,
            action_id=action_id,
            decision=status,
            reviewer=reviewer.strip(),
            note=note,
        )
        pending = self.store.scalar(
            "SELECT count(*) FROM actions WHERE run_id = ? AND status = 'pending'", [run_id]
        )
        if pending == 0:
            config = {"configurable": {"thread_id": run_id}}
            decisions = {
                a["action_id"]: a["status"]
                for a in self.store.query("SELECT action_id, status FROM actions WHERE run_id = ?", [run_id])
            }
            if self.graph.get_state(config).next:
                state = self.graph.invoke(Command(resume=decisions), config)
            else:  # server restarted since the run paused: apply directly, same rules
                apply_decisions(self.store, run_id, decisions)
                state = None
            self._save(run_id, "completed", state, keep_existing=state is None)
            audit.append(self.store, "run_completed", run_id)
        return self.get_run(run_id)

    def _save(
        self,
        run_id: str,
        status: str,
        state: State | None,
        error: str | None = None,
        keep_existing: bool = False,
    ) -> None:
        if keep_existing:
            self.store.execute("UPDATE runs SET status = ? WHERE run_id = ?", [status, run_id])
            return
        body = {
            "planner": state["plan"].planner if state and "plan" in state else self.planner.name,
            "steps": [s.model_dump(mode="json") for s in state.get("steps", [])] if state else [],
            "answer": state["answer"].model_dump(mode="json") if state and "answer" in state else None,
            "errors": (state.get("errors", []) if state else []) + ([error] if error else []),
        }
        self.store.execute(
            "UPDATE runs SET status = ?, planner = ?, result = ? WHERE run_id = ?",
            [status, body["planner"], json.dumps(body, default=str), run_id],
        )

    def get_run(self, run_id: str) -> RunView:
        row = self.store.query(
            "SELECT run_id, question, status, planner, result FROM runs WHERE run_id = ?", [run_id]
        )
        if not row:
            raise KeyError(run_id)
        r = row[0]
        body = json.loads(r["result"] or "{}")
        actions = [
            ActionView(
                action_id=a["action_id"],
                run_id=a["run_id"],
                kind=a["kind"],
                status=a["status"],
                payload=json.loads(a["payload"]),
                reviewer=a["reviewer"],
                note=a["note"],
            )
            for a in self.store.query("SELECT * FROM actions WHERE run_id = ? ORDER BY proposed_at", [run_id])
        ]
        errors = body.get("errors") or []
        return RunView(
            run_id=r["run_id"],
            question=r["question"],
            status=r["status"] if r["status"] != "running" else "failed",
            planner=r["planner"],
            steps=[StepResult(**s) for s in body.get("steps", [])],
            answer=Answer(**body["answer"]) if body.get("answer") else None,
            actions=actions,
            error="; ".join(errors) or None,
        )

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.store.query(
            "SELECT run_id, question, status, planner, created_at FROM runs ORDER BY created_at DESC LIMIT ?",
            [limit],
        )

    def pending_actions(self) -> list[ActionView]:
        return [
            ActionView(
                action_id=a["action_id"],
                run_id=a["run_id"],
                kind=a["kind"],
                status=a["status"],
                payload=json.loads(a["payload"]),
                reviewer=a["reviewer"],
                note=a["note"],
            )
            for a in self.store.query("SELECT * FROM actions WHERE status = 'pending' ORDER BY proposed_at")
        ]


def apply_decisions(store: Store, run_id: str, decisions: dict[str, str]) -> None:
    """Post approved adjustments. Idempotent: an action is posted at most once."""
    for aid, status in decisions.items():
        if status != "approved":
            continue
        if store.scalar("SELECT count(*) FROM journal_adjustments WHERE action_id = ?", [aid]):
            continue
        a = store.query(
            "SELECT payload, reviewer FROM actions WHERE action_id = ? AND status = 'approved'", [aid]
        )
        if not a:
            continue
        p = json.loads(a[0]["payload"])
        adj_id = int(store.scalar("SELECT coalesce(max(adjustment_id), 0) + 1 FROM journal_adjustments"))
        store.execute(
            "INSERT INTO journal_adjustments (adjustment_id, action_id, period, account, amount_usd, memo, approved_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [adj_id, aid, p["period"], p["account"], p["amount_usd"], p["memo"], a[0]["reviewer"]],
        )
        audit.append(
            store,
            "adjustment_posted",
            run_id,
            action_id=aid,
            adjustment_id=adj_id,
            period=p["period"],
            account=p["account"],
            amount_usd=p["amount_usd"],
            approved_by=a[0]["reviewer"],
        )
