"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AnswerText, ApprovalCard, Evidence, StepCard } from "@/components/RunView";
import { api, type Run } from "@/lib/api";

const EXAMPLES = [
  "What was total revenue in Q3?",
  "Gross margin by quarter",
  "Services revenue growth",
  "Top vendors in Q2",
  "How much did we spend on cloud hosting in Q4?",
  "Reconcile the ledger to the reported statements",
];

export default function AskPage() {
  const [question, setQuestion] = useState("");
  const [run, setRun] = useState<Run | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [active, setActive] = useState<string | null>(null);
  const [docs, setDocs] = useState<number | null>(null);

  useEffect(() => { api.health().then((h) => setDocs(h.documents)).catch(() => setDocs(null)); }, []);

  const ask = async (q: string) => {
    if (!q.trim()) return;
    setQuestion(q);
    setBusy(true);
    setErr(null);
    setRun(null);
    setActive(null);
    try {
      const r = await api.ask(q);
      setRun(r);
      setActive(r.steps.length ? r.steps[r.steps.length - 1].id : null);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const step = run?.steps.find((s) => s.id === active) ?? null;
  return (
    <>
      <h1>Ask about the financials</h1>
      <p className="sub">Every number is computed by SQL or sandboxed Python, cites its step, and traces back to a PDF page or ledger row.</p>
      {docs === 0 && (
        <div className="card" style={{ marginBottom: 14 }}>
          No data yet. <Link href="/data">Load the sample company</Link> or upload your own PDFs and ledgers.
        </div>
      )}
      <form className="ask" onSubmit={(e) => { e.preventDefault(); ask(question); }}>
        <input value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="e.g. Reconcile the ledger to the reported statements" />
        <button className="primary" disabled={busy}>{busy ? <span className="spinner" /> : "Ask"}</button>
      </form>
      <div className="chips">
        {EXAMPLES.map((q) => <button key={q} onClick={() => ask(q)} disabled={busy}>{q}</button>)}
      </div>
      {err && <div className="card error" style={{ marginTop: 16 }}>{err}</div>}
      {run && (
        <div className="grid">
          <div>
            <div className="card">
              {run.answer ? <AnswerText text={run.answer.text} active={active} onCite={setActive} /> : <p className="error">{run.error}</p>}
              <div className="meta">
                <span className={`pill ${run.status === "completed" ? "ok" : run.status === "awaiting_approval" ? "warn" : "bad"}`}>{run.status.replace("_", " ")}</span>
                <span className="pill">planner: {run.planner}</span>
                {run.answer && <span className="pill">answer: {run.answer.author}</span>}
                {run.answer && run.answer.rejected_drafts.length > 0 && (
                  <span className="pill warn" title={run.answer.rejected_drafts.flat().map((i) => i.detail).join("\n")}>
                    number guard rejected {run.answer.rejected_drafts.length} draft(s)
                  </span>
                )}
                <Link className="pill" href={`/audit?run=${run.run_id}`}>audit trail · {run.run_id}</Link>
              </div>
              {run.error && run.answer && <p className="muted" style={{ fontSize: 12 }}>{run.error}</p>}
              {run.actions.map((a) => (
                <ApprovalCard key={a.action_id} action={a} onDone={setRun} />
              ))}
            </div>
            <div className="card">
              <h2>How it was computed</h2>
              {run.steps.length === 0 && <p className="muted">No steps were run.</p>}
              {run.steps.map((s) => <StepCard key={s.id} step={s} active={s.id === active} onSelect={() => setActive(s.id)} />)}
            </div>
          </div>
          <div className="card" style={{ alignSelf: "start", position: "sticky", top: 70 }}>
            <Evidence step={step} />
          </div>
        </div>
      )}
    </>
  );
}
