// Typed client for the FastAPI backend (proxied at /api by next.config.mjs).

export type Lineage = {
  statement_lines?: { doc_id: string; page: number; line_id: number }[];
  ledger_entries?: { doc_id: string; source_row: number; entry_id: number }[];
};

export type Step = {
  id: string;
  kind: "sql" | "python";
  purpose: string;
  code: string;
  inputs: string[];
  ok: boolean;
  columns: string[];
  rows: unknown[][];
  value: unknown;
  error: string | null;
  elapsed_ms: number;
  backend: string | null;
  lineage: Lineage;
  lineage_note: string | null;
};

export type Action = {
  action_id: string;
  run_id: string;
  kind: string;
  status: "pending" | "approved" | "rejected";
  payload: {
    period: string;
    account: string;
    line_key: string;
    amount_usd: number;
    reported_usd?: number;
    ledger_usd?: number;
    memo: string;
    evidence?: string;
  };
  reviewer: string | null;
  note: string | null;
};

export type Run = {
  run_id: string;
  question: string;
  status: "completed" | "awaiting_approval" | "failed";
  planner: string;
  steps: Step[];
  answer: { text: string; author: string; attempts: number; rejected_drafts: { kind: string; detail: string }[][] } | null;
  actions: Action[];
  error: string | null;
};

export type Health = { planner: string; composer: string; model: string | null; sandbox: string; documents: number };

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, {
    ...init,
    headers: init?.body && !(init.body instanceof FormData) ? { "Content-Type": "application/json" } : undefined,
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => call<Health>("/health"),
  ask: (question: string) => call<Run>("/ask", { method: "POST", body: JSON.stringify({ question }) }),
  run: (id: string) => call<Run>(`/runs/${id}`),
  runs: () => call<{ run_id: string; question: string; status: string; planner: string; created_at: string }[]>("/runs"),
  pending: () => call<Action[]>("/actions"),
  decide: (id: string, decision: "approve" | "reject", reviewer: string, note: string) =>
    call<Run>(`/actions/${id}/decision`, { method: "POST", body: JSON.stringify({ decision, reviewer, note }) }),
  adjustments: () => call<Record<string, unknown>[]>("/adjustments"),
  documents: () => call<Record<string, unknown>[]>("/documents"),
  issues: () => call<{ doc_id: string; location: string; severity: string; issue: string; raw: string }[]>("/issues"),
  ingestSample: () => call<Record<string, number>>("/ingest/sample", { method: "POST" }),
  upload: (files: FileList) => {
    const fd = new FormData();
    Array.from(files).forEach((f) => fd.append("files", f));
    return call<Record<string, number>>("/ingest", { method: "POST", body: fd });
  },
  ledgerRows: (docId: string, rows: number[]) =>
    call<Record<string, unknown>[]>(`/ledger/rows?doc_id=${encodeURIComponent(docId)}&rows=${rows.join(",")}`),
  audit: (runId?: string) =>
    call<{ seq: number; ts: string; run_id: string | null; event: string; payload: Record<string, unknown>; hash: string }[]>(
      `/audit${runId ? `?run_id=${runId}` : ""}`,
    ),
  verify: () => call<{ ok: boolean; events: number; broken_at: number | null; head?: string }>("/audit/verify"),
};

export const pageUrl = (docId: string, page: number) => `/api/documents/${encodeURIComponent(docId)}/pages/${page}.png`;

export function fmtCell(v: unknown, column = ""): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "number") {
    if (/usd|amount|spend/i.test(column) && Math.abs(v) >= 1000)
      return v.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 });
    return v.toLocaleString("en-US", { maximumFractionDigits: 4 });
  }
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}
