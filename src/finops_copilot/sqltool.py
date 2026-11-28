"""Read-only SQL over the store, plus lineage: which PDF pages or ledger rows fed a result.

Guarded in layers: sqlglot parses the query and only a single SELECT over allow-listed tables
passes; execution happens on its own cursor inside a READ ONLY transaction with a row cap.
"""

from __future__ import annotations

import contextlib
import time
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp

from .store import QUERYABLE, Store

MAX_ROWS = 500
BLOCKED_FUNCS = {
    "read_csv",
    "read_csv_auto",
    "read_parquet",
    "read_json",
    "read_json_auto",
    "read_text",
    "read_blob",
    "glob",
    "httpfs",
    "attach",
    "copy",
    "load",
    "install",
}

# Columns that identify the source of each row, per table.
SOURCE_COLUMNS = {
    "statement_lines": ["doc_id", "page", "line_id"],
    "ledger_entries": ["doc_id", "source_row", "entry_id"],
}


class SQLRejected(ValueError):
    pass


@dataclass
class SQLResult:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool
    elapsed_ms: float
    lineage: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    lineage_note: str | None = None


def validate(sql: str) -> exp.Expression:
    try:
        statements = sqlglot.parse(sql, read="duckdb")
    except sqlglot.errors.ParseError as exc:
        raise SQLRejected(f"Could not parse SQL: {str(exc)[:200]}") from exc
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise SQLRejected("Exactly one SQL statement is allowed.")
    tree = statements[0]
    if not isinstance(tree, exp.Select | exp.Union | exp.With) and not (isinstance(tree, exp.Subquery)):
        raise SQLRejected("Only SELECT queries are allowed.")
    for node in tree.walk():
        if isinstance(
            node,
            exp.Insert | exp.Update | exp.Delete | exp.Create | exp.Drop | exp.Alter | exp.Command | exp.Copy,
        ):
            raise SQLRejected(f"{type(node).__name__} is not allowed.")
        if isinstance(node, exp.Func):
            name = (node.sql_name() or "").lower()
            if name in BLOCKED_FUNCS or (
                isinstance(node, exp.Anonymous) and str(node.this).lower() in BLOCKED_FUNCS
            ):
                raise SQLRejected(f"Function {name or node.this} is not allowed.")
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        if name in ctes:
            continue
        if t.args.get("db") or t.args.get("catalog") or name not in QUERYABLE:
            raise SQLRejected(f"Table {t.sql()} is not queryable. Allowed: {', '.join(sorted(QUERYABLE))}.")
    return tree


def lineage_query(tree: exp.Expression) -> str | None:
    """Same FROM/JOIN/WHERE as the query, selecting source columns instead of the result.

    Works for a plain SELECT (joins and filters included); returns None for CTEs, unions and
    subqueries, whose lineage is not derived automatically.
    """
    if not isinstance(tree, exp.Select) or tree.find(exp.CTE) or tree.find(exp.Subquery):
        return None
    tables = [t for t in tree.find_all(exp.Table) if t.name.lower() in SOURCE_COLUMNS]
    if not tables:
        return None
    cols = []
    for t in tables:
        ref = t.alias_or_name
        cols += [
            exp.column(c, table=ref).as_(f"{t.name.lower()}__{c}") for c in SOURCE_COLUMNS[t.name.lower()]
        ]
    q = tree.copy()
    for key in ("group", "having", "order", "limit", "offset", "qualify", "distinct"):
        q.set(key, None)
    q.set("expressions", cols)
    return q.sql(dialect="duckdb")


def run_sql(store: Store, sql: str, max_rows: int = MAX_ROWS) -> SQLResult:
    tree = validate(sql)
    cur = store.cursor()
    t0 = time.perf_counter()
    try:
        cur.execute("BEGIN TRANSACTION READ ONLY")
        res = cur.execute(tree.sql(dialect="duckdb"))
        columns = [d[0] for d in res.description or []]
        rows = res.fetchmany(max_rows + 1)
        elapsed = (time.perf_counter() - t0) * 1000
        result = SQLResult(columns, [list(r) for r in rows[:max_rows]], len(rows) > max_rows, elapsed)
        lq = lineage_query(tree)
        if lq is None:
            result.lineage_note = "Lineage not derived for CTEs, unions or subqueries."
        else:
            lres = cur.execute(lq)
            lcols = [d[0] for d in lres.description or []]
            lrows = lres.fetchmany(2000)
            for table in SOURCE_COLUMNS:
                keys = [c for c in lcols if c.startswith(f"{table}__")]
                if not keys:
                    continue
                seen, items = set(), []
                for r in lrows:
                    rec = {k.split("__", 1)[1]: r[lcols.index(k)] for k in keys}
                    ident = tuple(rec.values())
                    if ident not in seen and None not in ident:
                        seen.add(ident)
                        items.append(rec)
                result.lineage[table] = items
        cur.execute("ROLLBACK")
    except SQLRejected:
        raise
    except Exception as exc:
        with contextlib.suppress(Exception):
            cur.execute("ROLLBACK")
        raise SQLRejected(f"Query failed: {str(exc)[:300]}") from exc
    finally:
        cur.close()
    return result
