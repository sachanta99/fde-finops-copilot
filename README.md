# fde-finops-copilot

A **financial-operations and 10-K copilot** built the way it would have to be deployed inside a
finance team: it ingests messy earnings PDFs and general-ledger exports into one DuckDB store,
answers questions with **SQL and sandboxed Python instead of model arithmetic**, links every
number to the **PDF page or ledger rows** it came from, holds any ledger change for **human
approval**, and records everything in a **tamper-evident audit log**.

![Asking for Q3 revenue: the answer cites step S1, the step shows its SQL and result, and the evidence panel shows the PDF page the figure came from](docs/ask-revenue.png)

## What it does

| | |
| --- | --- |
| **Messy data in** | Earnings PDFs with "(in thousands)" scaling, parenthesised negatives, em-dash zeros, footnote markers, line names that change between quarters, statements split across pages. Ledger CSVs from different export tools: mixed date formats, `$1,234.50` and `(1,234.50)` amounts, signed vs debit/credit columns, duplicate rows, inconsistent vendor spellings, a cp1252 file, an unparseable row. Every value keeps its source page or row; every problem lands in `ingest_issues` instead of being dropped. Subtotals are re-added and mismatches flagged. |
| **No model arithmetic** | A planner (Claude, OpenAI, or an offline rule-based planner) writes **steps**: read-only SQL for facts, Python for every calculation. SQL goes through a parser-based allow-list and a READ ONLY transaction. Python runs in a separate locked-down process (AST allow-list, no files, no network, no imports beyond math/statistics/decimal..., time limit), or in a Docker container with no network when available. |
| **Citations to the source** | For each SQL step the system derives **lineage**: it re-runs the query's FROM/JOIN/WHERE to list exactly which statement lines (document, page) or ledger rows (file, row number) fed the result. Python steps inherit their inputs' lineage. The UI shows the PDF page image or the ledger rows behind any cited step. |
| **Number guard** | Every figure in the answer must match a step result at its displayed precision and sit in a sentence that cites the step. A failing draft is sent back once with the exact issues, then replaced by a safe template. Unverified figures never reach the reader. |
| **Human in the loop** | Reconciliation breaks become proposed journal adjustments. The LangGraph workflow **pauses** (`interrupt()`) until a named reviewer approves or rejects each one; only then is anything written. Decisions are final, and posting is idempotent; it also works after a server restart. |
| **Audit log** | Append-only and hash-chained: each event stores `sha256(previous hash + event)`. Questions, plans (with code), every step (code, row counts, lineage size, timing), answers, proposals, decisions and postings are logged. `verify` pinpoints the first edited event. |

## The workflow

```mermaid
flowchart LR
  q([question]) --> plan["Plan<br/>SQL + Python steps<br/>(Claude / OpenAI / rules)"]
  plan --> exec["Execute<br/>read-only SQL + lineage<br/>sandboxed Python"]
  exec -- a step failed --> plan
  exec --> compose["Compose<br/>number guard on<br/>every figure"]
  compose --> propose{"Breaks to<br/>adjust?"}
  propose -- no --> done([answer + citations])
  propose -- yes --> review["Human review<br/>LangGraph interrupt()"]
  review -- approve / reject --> post["Post approved<br/>journal adjustments"] --> done
  plan -.-> audit[(hash-chained<br/>audit log)]
  exec -.-> audit
  compose -.-> audit
  review -.-> audit
```

## Reconcile, approve, re-check

The sample company's Q3 ledger is missing a $240,000 services invoice. Asking to reconcile the
ledger compares 24 reported statement lines with ledger totals (in Python), finds the break, and
proposes a reconciling entry. The evidence panel shows the exact ledger rows behind the totals.

![Reconciliation: one break found, an approval card with reported vs ledger amounts, the step's SQL and results, and the ledger rows behind it](docs/reconcile.png)

After a named reviewer approves, the adjustment is posted and logged; reconciling again ties out.

![The audit log: every question, plan, step, answer, proposal, decision and posting, with a verified hash chain](docs/audit.png)

## Quick start

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/) and Node 20+.

```bash
git clone https://github.com/sachanta99/fde-finops-copilot
cd fde-finops-copilot
uv sync
uv run finops ingest data/sample               # 4 earnings PDFs + 4 ledger exports
uv run finops ask "Reconcile the ledger to the reported statements"
uv run finops actions                          # the proposed adjustment
uv run finops decide A-xxxxxxxx approve --reviewer "Your Name" --note "Invoice confirmed"
uv run finops audit --verify
```

### Web app

```bash
uv run finops serve                  # API on http://127.0.0.1:8000 (docs at /docs)
cd web && npm install && npm run build && npm start   # UI on http://localhost:3000
```

Open **Data → Load sample company**, then ask questions on **Ask**. Pending adjustments also
appear under **Approvals**.

### With a model

```bash
cp .env.example .env    # set ANTHROPIC_API_KEY (or FINOPS_MODEL=openai:<model> and OPENAI_API_KEY)
```

The model then plans any question over the same tables and writes the answer, through PydanticAI
agents with typed (Pydantic) output. Without a key, the offline planner handles common questions:
line items by quarter, margins, growth, vendor spend, and reconciliation.

## Data model (DuckDB)

| Table | Contents |
| --- | --- |
| `documents` | Each ingested file: kind, period, pages, rows loaded, sha256 (re-ingest is a no-op) |
| `statement_lines` | Parsed statement lines: `line_key`, `value_usd` (scaled), `value_reported`, `scale`, `doc_id`, `page` |
| `ledger_entries` | Cleaned ledger rows: `amount_usd`, account, vendor (normalised) and `vendor_raw`, `doc_id`, `source_row`, raw JSON |
| `account_map` | Chart of accounts: ledger account to statement `line_key` |
| `ingest_issues` | Duplicates, unparseable values, encodings, subtotal mismatches, unmapped lines |
| `journal_adjustments` | Adjustments a reviewer approved |
| `actions`, `runs`, `audit_log` | Workflow state and the hash-chained log (not queryable by the copilot) |

## Sample data

`data/sample/` holds a **fictional** company's four quarterly earnings PDFs and GL exports,
generated by `finops sample` from a known ground truth (`truth.json`). The tests check every
parsed statement line and every ledger total against it, to the cent.

## Development

```bash
uv run pytest            # 68 tests: ingestion vs ground truth, SQL guard, sandbox escapes,
                         # number guard, approvals, restart path, audit tampering, API, model path
uv run ruff check . && uv run ruff format --check . && uv run mypy
cd web && npx tsc --noEmit && npx next build
```

The model path is tested with PydanticAI's `TestModel` and `FunctionModel`: fabricated figures
are rejected and retried, a failing SQL step triggers one re-plan, an outage is recorded with the
key redacted and answered by the offline planner, and a no-credit or bad-key error pauses model
calls for five minutes. CI runs everything on Python 3.11 to 3.13 plus the web build.

## Limitations

- The PDF parser targets text-based statements like the sample's; scanned PDFs would need OCR.
- Lineage is derived for plain SELECTs with joins and filters; CTEs, unions and subqueries are
  executed but marked "lineage not derived".
- The process sandbox blocks imports, file and network access at the language level; for
  untrusted multi-tenant use, run with `FINOPS_SANDBOX=docker` (no network, read-only, limits).
- Paused workflows live in memory; after a restart, approvals are applied directly under the same
  rules.

## License

Apache-2.0
