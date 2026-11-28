"""FastAPI backend for the web app.

uv run finops serve        # http://localhost:8000, docs at /docs
"""

from __future__ import annotations

import io
import tempfile
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import audit
from .config import Settings, build_copilot
from .copilot import Copilot
from .ingest import ingest_path
from .models import ActionView, RunView
from .sample_data import generate
from .sandbox import backend_name

_PDFIUM_LOCK = threading.Lock()  # PDFium is not thread-safe; concurrent renders crash the process
_PAGE_CACHE: dict[tuple[str, float, int], bytes] = {}


def render_page(path: Path, page: int) -> bytes:
    key = (str(path), path.stat().st_mtime, page)
    with _PDFIUM_LOCK:
        if key not in _PAGE_CACHE:
            import pypdfium2 as pdfium

            pdf = pdfium.PdfDocument(str(path))
            try:
                img = pdf[page - 1].render(scale=1.6).to_pil()
            finally:
                pdf.close()
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            _PAGE_CACHE[key] = buf.getvalue()
        return _PAGE_CACHE[key]


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    reviewer: str = Field(min_length=1, max_length=100)
    note: str = Field(default="", max_length=500)


def create_app(settings: Settings | None = None, copilot: Copilot | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    state: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        state["copilot"] = copilot or build_copilot(settings)
        yield
        if copilot is None:
            state["copilot"].store.close()

    app = FastAPI(title="fde-finops-copilot", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def cp() -> Copilot:
        return state["copilot"]  # type: ignore[no-any-return]

    def files_dir() -> Path:
        return (
            Path(settings.db_path).parent / "files"
            if settings.db_path != ":memory:"
            else Path(tempfile.gettempdir()) / "finops-files"
        )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        c = cp()
        return {
            "planner": c.planner.name,
            "composer": c.composer.name,
            "model": settings.model if settings.llm_enabled else None,
            "sandbox": backend_name(),
            "documents": c.store.scalar("SELECT count(*) FROM documents"),
        }

    @app.post("/api/ingest/sample")
    async def ingest_sample() -> dict[str, int]:
        def work() -> dict[str, int]:
            with tempfile.TemporaryDirectory() as tmp:
                generate(Path(tmp))
                counts = ingest_path(cp().store, Path(tmp), files_dir())
            audit.append(cp().store, "data_ingested", None, source="sample", **counts)
            return counts

        return await run_in_threadpool(work)

    @app.post("/api/ingest")
    async def ingest_upload(files: list[UploadFile] = File(...)) -> dict[str, int]:  # noqa: B008
        with tempfile.TemporaryDirectory() as tmp:
            for f in files:
                name = Path(f.filename or "upload").name
                if Path(name).suffix.lower() not in (".pdf", ".csv"):
                    raise HTTPException(400, f"{name}: only .pdf and .csv files are accepted")
                (Path(tmp) / name).write_bytes(await f.read())
            counts = await run_in_threadpool(ingest_path, cp().store, Path(tmp), files_dir())
        audit.append(
            cp().store, "data_ingested", None, source="upload", files=[f.filename for f in files], **counts
        )
        return counts

    @app.get("/api/documents")
    def documents() -> list[dict[str, Any]]:
        return cp().store.query(
            "SELECT doc_id, kind, filename, period, pages, rows_loaded, CAST(ingested_at AS VARCHAR) AS ingested_at "
            "FROM documents ORDER BY kind, period"
        )

    @app.get("/api/issues")
    def issues() -> list[dict[str, Any]]:
        return cp().store.query("SELECT * FROM ingest_issues ORDER BY doc_id, severity")

    @app.get("/api/documents/{doc_id}/pages/{page}.png")
    def page_png(doc_id: str, page: int) -> Response:
        rows = cp().store.query(
            "SELECT filename, pages FROM documents WHERE doc_id = ? AND kind = 'pdf'", [doc_id]
        )
        if not rows or not 1 <= page <= (rows[0]["pages"] or 0):
            raise HTTPException(404, "No such PDF page")
        path = files_dir() / rows[0]["filename"]
        if not path.is_file():
            raise HTTPException(404, "PDF file is not available on this server")
        return Response(
            render_page(path, page), media_type="image/png", headers={"Cache-Control": "max-age=3600"}
        )

    @app.get("/api/ledger/rows")
    def ledger_rows(doc_id: str, rows: str) -> list[dict[str, Any]]:
        nums = [int(x) for x in rows.split(",") if x.strip().isdigit()][:200]
        if not nums:
            return []
        marks = ",".join("?" for _ in nums)
        return cp().store.query(
            f"SELECT source_row, CAST(entry_date AS VARCHAR) AS entry_date, account, account_name, vendor, "
            f"vendor_raw, memo, amount_usd FROM ledger_entries WHERE doc_id = ? AND source_row IN ({marks}) "
            "ORDER BY source_row",
            [doc_id, *nums],
        )

    @app.post("/api/ask")
    async def ask(req: AskRequest) -> RunView:
        return await run_in_threadpool(cp().ask, req.question)

    @app.get("/api/runs")
    def runs() -> list[dict[str, Any]]:
        return [{**r, "created_at": str(r["created_at"])} for r in cp().list_runs()]

    @app.get("/api/runs/{run_id}")
    def run(run_id: str) -> RunView:
        try:
            return cp().get_run(run_id)
        except KeyError as exc:
            raise HTTPException(404, "No such run") from exc

    @app.get("/api/actions")
    def actions() -> list[ActionView]:
        return cp().pending_actions()

    @app.post("/api/actions/{action_id}/decision")
    async def decide(action_id: str, req: DecisionRequest) -> RunView:
        try:
            return await run_in_threadpool(cp().decide, action_id, req.decision, req.reviewer, req.note)
        except KeyError as exc:
            raise HTTPException(404, "No such action") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/adjustments")
    def adjustments() -> list[dict[str, Any]]:
        return cp().store.query(
            "SELECT adjustment_id, action_id, period, account, amount_usd, memo, approved_by, "
            "CAST(applied_at AS VARCHAR) AS applied_at FROM journal_adjustments ORDER BY adjustment_id"
        )

    @app.get("/api/audit")
    def audit_events(run_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        return audit.events(cp().store, run_id, min(limit, 1000))

    @app.get("/api/audit/verify")
    def audit_verify() -> dict[str, Any]:
        return audit.verify(cp().store)

    return app
