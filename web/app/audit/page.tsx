"use client";

import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { api } from "@/lib/api";

type Event = Awaited<ReturnType<typeof api.audit>>[number];

function AuditInner() {
  const params = useSearchParams();
  const run = params.get("run") ?? undefined;
  const [events, setEvents] = useState<Event[]>([]);
  const [verify, setVerify] = useState<Awaited<ReturnType<typeof api.verify>> | null>(null);
  const [open, setOpen] = useState<number | null>(null);

  useEffect(() => {
    api.audit(run).then(setEvents).catch(() => setEvents([]));
    api.verify().then(setVerify).catch(() => setVerify(null));
  }, [run]);

  return (
    <>
      <h1>Audit log</h1>
      <p className="sub">
        Append-only and hash-chained: each event includes the hash of the one before, so editing or deleting history breaks the chain.
      </p>
      <div className="card" style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
        {verify && (verify.ok
          ? <span className="pill ok">Chain verified · {verify.events} events</span>
          : <span className="pill bad">Chain broken at event {verify.broken_at}</span>)}
        {verify?.head && <span className="hash">head {verify.head.slice(0, 24)}…</span>}
        {run && <span className="pill brand">filtered to run {run}</span>}
      </div>
      <div className="card">
        <div className="tablewrap">
          <table className="data">
            <thead><tr><th>#</th><th>time (UTC)</th><th>event</th><th>run</th><th>details</th><th>hash</th></tr></thead>
            <tbody>
              {events.map((e) => (
                <tr key={e.seq} onClick={() => setOpen(open === e.seq ? null : e.seq)} style={{ cursor: "pointer", verticalAlign: "top" }}>
                  <td className="num">{e.seq}</td>
                  <td>{e.ts.slice(0, 19).replace("T", " ")}</td>
                  <td><strong>{e.event}</strong></td>
                  <td className="muted">{e.run_id ?? ""}</td>
                  <td style={{ whiteSpace: open === e.seq ? "pre-wrap" : "nowrap", maxWidth: 520, overflow: "hidden", textOverflow: "ellipsis" }}>
                    {open === e.seq ? JSON.stringify(e.payload, null, 1) : JSON.stringify(e.payload)}
                  </td>
                  <td className="hash">{e.hash.slice(0, 10)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}

export default function AuditPage() {
  return <Suspense><AuditInner /></Suspense>;
}
