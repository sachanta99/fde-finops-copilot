"use client";

import { useCallback, useEffect, useState } from "react";
import { api, fmtCell } from "@/lib/api";

export default function DataPage() {
  const [docs, setDocs] = useState<Record<string, unknown>[]>([]);
  const [issues, setIssues] = useState<Awaited<ReturnType<typeof api.issues>>>([]);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api.documents().then(setDocs).catch(() => setDocs([]));
    api.issues().then(setIssues).catch(() => setIssues([]));
  }, []);
  useEffect(load, [load]);

  const run = async (f: () => Promise<Record<string, number>>) => {
    setBusy(true);
    setMsg(null);
    try {
      const c = await f();
      setMsg(`Ingested ${c.pdf} PDF(s) and ${c.ledger} ledger(s); ${c.skipped} unchanged file(s) skipped.`);
      load();
    } catch (e) {
      setMsg((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h1>Data</h1>
      <p className="sub">Earnings PDFs and general-ledger exports, as ingested. Problems are logged, never silently dropped.</p>
      <div className="card" style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
        <button className="primary" disabled={busy} onClick={() => run(api.ingestSample)}>Load sample company</button>
        <label className="muted">
          or upload PDFs / CSVs:{" "}
          <input type="file" multiple accept=".pdf,.csv" disabled={busy} onChange={(e) => e.target.files?.length && run(() => api.upload(e.target.files!))} />
        </label>
        {busy && <span className="spinner" />}
        {msg && <span>{msg}</span>}
      </div>
      <div className="card">
        <h2>Documents ({docs.length})</h2>
        {docs.length === 0 ? <p className="muted">Nothing ingested yet.</p> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr>{Object.keys(docs[0]).map((k) => <th key={k}>{k}</th>)}</tr></thead>
              <tbody>{docs.map((d, i) => <tr key={i}>{Object.entries(d).map(([k, v]) => <td key={k}>{fmtCell(v, k)}</td>)}</tr>)}</tbody>
            </table>
          </div>
        )}
      </div>
      <div className="card">
        <h2>Ingest issues ({issues.length})</h2>
        {issues.length === 0 ? <p className="muted">No issues.</p> : (
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>severity</th><th>document</th><th>where</th><th>issue</th><th>raw</th></tr></thead>
              <tbody>
                {issues.map((x, i) => (
                  <tr key={i}>
                    <td><span className={`pill ${x.severity === "error" ? "bad" : x.severity === "warning" ? "warn" : ""}`}>{x.severity}</span></td>
                    <td>{x.doc_id}</td><td>{x.location}</td><td>{x.issue}</td>
                    <td className="muted" style={{ maxWidth: 380, overflow: "hidden", textOverflow: "ellipsis" }}>{x.raw}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}
