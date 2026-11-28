"use client";

import { useCallback, useEffect, useState } from "react";
import { ApprovalCard } from "@/components/RunView";
import { api, fmtCell, type Action } from "@/lib/api";

export default function ApprovalsPage() {
  const [pending, setPending] = useState<Action[]>([]);
  const [posted, setPosted] = useState<Record<string, unknown>[]>([]);
  const load = useCallback(() => {
    api.pending().then(setPending).catch(() => setPending([]));
    api.adjustments().then(setPosted).catch(() => setPosted([]));
  }, []);
  useEffect(load, [load]);

  return (
    <>
      <h1>Approvals</h1>
      <p className="sub">Nothing is posted to the ledger until a named reviewer approves it. Every decision is written to the audit log.</p>
      <div className="card">
        <h2>Waiting for a decision</h2>
        {pending.length === 0 && <p className="muted">No adjustments are waiting. Ask the copilot to reconcile the ledger to create some.</p>}
        {pending.map((a) => <ApprovalCard key={a.action_id} action={a} onDone={load} />)}
      </div>
      <div className="card">
        <h2>Posted journal adjustments</h2>
        {posted.length === 0 ? <p className="muted">None yet.</p> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr>{Object.keys(posted[0]).map((k) => <th key={k}>{k}</th>)}</tr></thead>
              <tbody>
                {posted.map((r, i) => (
                  <tr key={i}>{Object.entries(r).map(([k, v]) => <td key={k} className={typeof v === "number" ? "num" : ""}>{fmtCell(v, k)}</td>)}</tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}
