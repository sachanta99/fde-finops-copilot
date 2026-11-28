"use client";

import { Fragment, useEffect, useState } from "react";
import { api, fmtCell, pageUrl, type Action, type Run, type Step } from "@/lib/api";

/** Answer text with [S1]-style citations rendered as buttons that select the step. */
export function AnswerText({ text, active, onCite }: { text: string; active: string | null; onCite: (id: string) => void }) {
  const parts = text.split(/(\[S\d+(?:\s*,\s*S\d+)*\]|\*\*[^*]+\*\*|\n)/g);
  return (
    <div className="answer">
      {parts.map((p, i) => {
        const cite = p.match(/^\[(S\d+(?:\s*,\s*S\d+)*)\]$/);
        if (cite)
          return (
            <Fragment key={i}>
              {cite[1].split(/\s*,\s*/).map((id) => (
                <button key={id} className={`cite ${active === id ? "on" : ""}`} onClick={() => onCite(id)} title="Show how this was computed">
                  {id}
                </button>
              ))}
            </Fragment>
          );
        if (p.startsWith("**") && p.endsWith("**")) return <strong key={i}>{p.slice(2, -2)}</strong>;
        if (p === "\n") return <br key={i} />;
        return <Fragment key={i}>{p}</Fragment>;
      })}
    </div>
  );
}

function ResultTable({ step }: { step: Step }) {
  let columns = step.columns;
  let rows = step.rows;
  if (step.kind === "python") {
    const v = step.value as unknown;
    const list = Array.isArray(v)
      ? v
      : v && typeof v === "object"
        ? (Object.values(v as Record<string, unknown>).find((x) => Array.isArray(x) && x.length && typeof x[0] === "object") as unknown[] | undefined)
        : undefined;
    if (list && list.length && typeof list[0] === "object") {
      columns = Object.keys(list[0] as object);
      rows = list.map((r) => columns.map((c) => (r as Record<string, unknown>)[c]));
    } else {
      return <pre className="code">{JSON.stringify(v, null, 1)}</pre>;
    }
    if (v && !Array.isArray(v) && typeof v === "object") {
      const scalars = Object.entries(v as Record<string, unknown>).filter(([, x]) => typeof x !== "object");
      if (scalars.length)
        return (
          <>
            <dl className="kv" style={{ marginBottom: 8 }}>
              {scalars.map(([k, x]) => (
                <Fragment key={k}>
                  <dt>{k}</dt>
                  <dd>{fmtCell(x, k)}</dd>
                </Fragment>
              ))}
            </dl>
            <Table columns={columns} rows={rows} />
          </>
        );
    }
  }
  if (!rows.length) return <p className="muted">No rows.</p>;
  return <Table columns={columns} rows={rows} />;
}

function Table({ columns, rows }: { columns: string[]; rows: unknown[][] }) {
  return (
    <div className="tablewrap">
      <table className="data">
        <thead>
          <tr>{columns.map((c) => <th key={c}>{c}</th>)}</tr>
        </thead>
        <tbody>
          {rows.slice(0, 25).map((r, i) => (
            <tr key={i}>
              {r.map((v, j) => (
                <td key={j} className={typeof v === "number" ? "num" : ""}>{fmtCell(v, columns[j])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > 25 && <p className="muted">{rows.length - 25} more rows not shown.</p>}
    </div>
  );
}

export function StepCard({ step, active, onSelect }: { step: Step; active: boolean; onSelect: () => void }) {
  const [open, setOpen] = useState(active);
  useEffect(() => { if (active) setOpen(true); }, [active]);
  const lineage = Object.entries(step.lineage).map(([t, v]) => `${v.length} ${t === "statement_lines" ? "PDF line(s)" : "ledger row(s)"}`);
  return (
    <div className={`step ${active ? "on" : ""}`}>
      <div className="head" onClick={() => { setOpen(!open); onSelect(); }}>
        <span className="id">{step.id}</span>
        <span className={`pill ${step.kind === "python" ? "brand" : ""}`}>{step.kind === "python" ? `python · ${step.backend}` : "sql · read-only"}</span>
        <span style={{ flex: 1 }}>{step.purpose}</span>
        {step.ok ? <span className="pill ok">ok</span> : <span className="pill bad">failed</span>}
        <span className="muted" style={{ fontSize: 12 }}>{Math.round(step.elapsed_ms)} ms</span>
      </div>
      {open && (
        <div className="body">
          <pre className="code">{step.code}</pre>
          {step.ok ? <ResultTable step={step} /> : <p className="error">{step.error}</p>}
          <p className="muted" style={{ margin: "8px 0 0", fontSize: 12 }}>
            {lineage.length ? `Source: ${lineage.join(", ")}` : step.lineage_note ?? "No source rows (computed from inputs)."}
            {step.inputs.length > 0 && ` · inputs: ${step.inputs.join(", ")}`}
          </p>
        </div>
      )}
    </div>
  );
}

/** PDF page images and ledger rows behind the selected step. */
export function Evidence({ step }: { step: Step | null }) {
  const [ledger, setLedger] = useState<{ doc: string; rows: Record<string, unknown>[] }[]>([]);
  const pages = Array.from(
    new Map((step?.lineage.statement_lines ?? []).map((l) => [`${l.doc_id}#${l.page}`, l])).values(),
  ).slice(0, 4);
  useEffect(() => {
    setLedger([]);
    const entries = step?.lineage.ledger_entries ?? [];
    const byDoc = new Map<string, number[]>();
    entries.forEach((e) => byDoc.set(e.doc_id, [...(byDoc.get(e.doc_id) ?? []), e.source_row]));
    Promise.all(
      Array.from(byDoc.entries()).slice(0, 4).map(([doc, rows]) => api.ledgerRows(doc, rows.slice(0, 50)).then((r) => ({ doc, rows: r }))),
    ).then(setLedger).catch(() => setLedger([]));
  }, [step]);
  if (!step) return <p className="muted">Click a citation like <span className="cite">S1</span> to see where its numbers came from.</p>;
  const total = step.lineage.ledger_entries?.length ?? 0;
  return (
    <div className="evidence">
      <h2>Evidence for {step.id}</h2>
      {!pages.length && !total && <p className="muted">{step.lineage_note ?? "This step has no direct source rows."}</p>}
      {pages.map((p) => (
        <div key={`${p.doc_id}${p.page}`} style={{ marginBottom: 14 }}>
          <p style={{ margin: "0 0 6px" }}><strong>{p.doc_id}</strong> · page {p.page}</p>
          <img src={pageUrl(p.doc_id, p.page)} alt={`${p.doc_id} page ${p.page}`} />
        </div>
      ))}
      {total > 0 && <p className="muted">{total} ledger row(s) feed this result{total > 50 ? "; first 50 per file shown" : ""}.</p>}
      {ledger.map(({ doc, rows }) => (
        <div key={doc} style={{ marginBottom: 12 }}>
          <p style={{ margin: "0 0 6px" }}><strong>{doc}</strong>.csv</p>
          <Table columns={rows.length ? Object.keys(rows[0]) : []} rows={rows.map((r) => Object.values(r))} />
        </div>
      ))}
    </div>
  );
}

export function ApprovalCard({ action, onDone }: { action: Action; onDone: (run: Run) => void }) {
  const [reviewer, setReviewer] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const p = action.payload;
  const decide = async (d: "approve" | "reject") => {
    setBusy(true);
    setErr(null);
    try {
      onDone(await api.decide(action.action_id, d, reviewer, note));
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  if (action.status !== "pending")
    return (
      <div className="approval" style={{ background: action.status === "approved" ? "#f0fdf4" : "#fef2f2", borderColor: "#e5e7eb" }}>
        <strong>{action.action_id}</strong> {action.status} by {action.reviewer}
        {action.note ? ` — "${action.note}"` : ""}: {fmtCell(p.amount_usd, "amount_usd")} to account {p.account} for {p.period}.
      </div>
    );
  return (
    <div className="approval">
      <strong>Approval needed · {action.action_id}</strong>
      <p style={{ margin: "6px 0" }}>Post a reconciling journal entry of <strong>{fmtCell(p.amount_usd, "amount_usd")}</strong> to account <strong>{p.account}</strong> ({p.line_key}) for <strong>{p.period}</strong>.</p>
      <dl className="kv">
        <dt>Reported</dt><dd>{fmtCell(p.reported_usd, "usd")} {p.evidence ? `(${p.evidence})` : ""}</dd>
        <dt>Ledger</dt><dd>{fmtCell(p.ledger_usd, "usd")}</dd>
        <dt>Memo</dt><dd>{p.memo}</dd>
      </dl>
      <div className="row">
        <input placeholder="Your name (required)" value={reviewer} onChange={(e) => setReviewer(e.target.value)} />
        <input placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)} style={{ flex: 1, minWidth: 160 }} />
        <button className="primary" disabled={busy || !reviewer.trim()} onClick={() => decide("approve")}>Approve</button>
        <button className="danger" disabled={busy || !reviewer.trim()} onClick={() => decide("reject")}>Reject</button>
      </div>
      {err && <p className="error">{err}</p>}
    </div>
  );
}
