from fastapi.testclient import TestClient

from finops_copilot.api import create_app
from finops_copilot.config import Settings
from finops_copilot.copilot import Copilot
from finops_copilot.planning import RulePlanner, TemplateComposer
from finops_copilot.store import Store


def client() -> TestClient:
    store = Store(":memory:")
    cp = Copilot(store, RulePlanner(store), TemplateComposer())
    return TestClient(create_app(Settings(db_path=":memory:"), copilot=cp))


def test_full_flow_over_http():
    with client() as c:
        assert c.get("/api/health").json()["planner"] == "rules (offline)"
        assert c.post("/api/ingest/sample").json() == {"pdf": 4, "ledger": 4, "skipped": 0}
        docs = c.get("/api/documents").json()
        assert len(docs) == 8
        assert any(i["severity"] == "error" for i in c.get("/api/issues").json())

        png = c.get("/api/documents/northwind_2026Q3_earnings/pages/2.png")
        assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
        assert c.get("/api/documents/northwind_2026Q3_earnings/pages/9.png").status_code == 404

        run = c.post("/api/ask", json={"question": "Reconcile the ledger"}).json()
        assert run["status"] == "awaiting_approval"
        rows = run["steps"][1]["lineage"]["ledger_entries"][:3]
        doc = rows[0]["doc_id"]
        nums = ",".join(str(r["source_row"]) for r in rows if r["doc_id"] == doc)
        assert c.get("/api/ledger/rows", params={"doc_id": doc, "rows": nums}).json()

        pending = c.get("/api/actions").json()
        assert len(pending) == 1
        aid = pending[0]["action_id"]
        bad = c.post(f"/api/actions/{aid}/decision", json={"decision": "approve", "reviewer": ""})
        assert bad.status_code == 422
        ok = c.post(f"/api/actions/{aid}/decision", json={"decision": "approve", "reviewer": "controller"})
        assert ok.json()["status"] == "completed"
        again = c.post(f"/api/actions/{aid}/decision", json={"decision": "reject", "reviewer": "x"})
        assert again.status_code == 409
        assert c.get("/api/adjustments").json()[0]["amount_usd"] == 240000.0

        assert c.get(f"/api/runs/{run['run_id']}").json()["status"] == "completed"
        assert c.get("/api/runs/R-nope").status_code == 404
        assert c.get("/api/audit/verify").json()["ok"]
        assert c.get("/api/audit", params={"run_id": run["run_id"]}).json()


def test_upload_rejects_other_file_types():
    with client() as c:
        r = c.post("/api/ingest", files={"files": ("notes.txt", b"hello", "text/plain")})
        assert r.status_code == 400
        assert c.post("/api/ask", json={"question": "x"}).status_code == 422


def test_parallel_page_renders_do_not_crash(tmp_path):
    """PDFium is not thread-safe: concurrent renders used to kill the server process."""
    from concurrent.futures import ThreadPoolExecutor

    from finops_copilot.api import render_page
    from finops_copilot.sample_data import generate

    generate(tmp_path)
    pdfs = sorted(tmp_path.glob("*.pdf"))
    jobs = [(p, 1) for p in pdfs] * 6 + [(pdfs[2], 2)] * 6
    with ThreadPoolExecutor(max_workers=12) as pool:
        out = list(pool.map(lambda a: render_page(*a), jobs))
    assert all(png[:4] == b"\x89PNG" for png in out)
