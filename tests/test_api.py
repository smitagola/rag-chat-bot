from io import BytesIO
from unittest.mock import patch

import docx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    tmp_db = tmp_path_factory.mktemp("db") / "test_support.db"
    settings = get_settings()
    orig_db = settings.db_path
    orig_key = settings.groq_api_key
    settings.db_path = str(tmp_db)
    settings.groq_api_key = ""  # verify missing-key local fallback

    with TestClient(app) as tc:
        yield tc

    settings.db_path = orig_db
    settings.groq_api_key = orig_key


def test_health_and_local_fallback_ready(client: TestClient):
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["models_ready"] is True
    assert data["llm"]["configured"] is True
    assert data["llm"]["provider"] == "local"
    assert data["llm"]["local_fallback_ready"] is True
    assert data["llm"]["local_model_loaded"] is True
    assert data["stats"]["sources"] >= 1
    assert data["stats"]["chunks"] >= 10


@pytest.mark.parametrize(
    "query,expected_phrases",
    [
        ("cant print bil pdf customer waiting", ["download bill"]),
        ("qr code say table missing", ["table not found"]),
        ("blocked subscription expired", ["subscription"]),
        ("how to add food items using printed menu photo", ["menu scanner", "inventory/menu"]),
        ("how waiter take order vs customer scan qr", ["save order", "qr code"]),
    ],
)
def test_fooddesk_local_model_accuracy(client: TestClient, query: str, expected_phrases: list[str]):
    resp = client.post(
        "/api/v1/chat",
        json={"query": query, "session_id": f"acc_{hash(query)}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    ans = data["answer"].lower()
    assert any(p in ans for p in expected_phrases), f"None of {expected_phrases} found in: {data['answer']}"
    assert data["provider_used"].startswith("local:")
    assert data["fallback_used"] is True
    assert len(data["sources"]) >= 1
    assert data["escalated"] is False


def test_groq_error_falls_back_to_local_model(client: TestClient):
    settings = get_settings()
    orig_key = settings.groq_api_key
    settings.groq_api_key = "gsk_simulated_key"

    async def _broken_groq(*_args, **_kwargs):
        raise RuntimeError("Simulated Groq API outage")
        yield  # pragma: no cover

    try:
        with patch("app.services.llm._stream_groq", side_effect=_broken_groq):
            resp = client.post(
                "/api/v1/chat",
                json={
                    "query": "Where can I see analytics revenue charts?",
                    "session_id": "groq_fail_1",
                },
            )
        assert resp.status_code == 200
        data = resp.json()
        assert "analytics" in data["answer"].lower()
        assert data["provider_used"].startswith("local:")
        assert data["fallback_used"] is True
    finally:
        settings.groq_api_key = orig_key


def test_out_of_domain_escalates_and_logs_gap(client: TestClient):
    resp = client.post(
        "/api/v1/chat",
        json={"query": "what is bitcoin price today in Tokyo", "session_id": "ood_1"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["escalated"] is True
    assert data["sources"] == []

    ana = client.get("/api/v1/analytics").json()
    assert any("bitcoin" in g["query"].lower() for g in ana["knowledge_gaps"])


def test_greeting_fast_path(client: TestClient):
    resp = client.post("/api/v1/chat", json={"query": "hello", "session_id": "greet_1"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["escalated"] is False
    assert "FoodDesk" in data["answer"]


def test_semantic_cache_hits_on_paraphrase(client: TestClient):
    r1 = client.post(
        "/api/v1/chat",
        json={"query": "How do I generate a bill for a table?", "session_id": "cache_s1"},
    )
    assert r1.status_code == 200
    assert r1.json()["cached"] is False

    r2 = client.post(
        "/api/v1/chat",
        json={"query": "How do I generate a bill for a table", "session_id": "cache_s2"},
    )
    assert r2.status_code == 200
    assert r2.json()["cached"] is True
    assert r2.json()["latency_ms"] < 250


def test_streaming_endpoint_and_feedback(client: TestClient):
    with client.stream(
        "POST",
        "/api/v1/chat/stream",
        json={"query": "How to add a new table QR code?", "session_id": "stream_1"},
    ) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())
    assert "event: meta" in body
    assert "event: token" in body
    assert "event: done" in body
    assert "Store Management" in body

    sess = client.get("/api/v1/sessions/stream_1").json()
    assistant_msgs = [m for m in sess["messages"] if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    msg_id = assistant_msgs[0]["id"]

    fb = client.post("/api/v1/chat/feedback", json={"message_id": msg_id, "feedback": 1})
    assert fb.status_code == 200
    assert fb.json()["saved"] is True


def test_ingest_text_file_and_ssrf_guard(client: TestClient):
    txt_res = client.post(
        "/api/v1/ingest/text",
        json={
            "title": "Refund Policy Guide",
            "content": "## Refunds\nTo issue a refund in FoodDesk, open Orders, choose Completed Order, and click Issue Refund.",
            "category": "support",
        },
    )
    assert txt_res.status_code == 201
    src_id = txt_res.json()["source_id"]

    chat_res = client.post(
        "/api/v1/chat",
        json={"query": "how to issue refund for completed order", "session_id": "refund_1"},
    )
    assert "issue refund" in chat_res.json()["answer"].lower()

    md_res = client.post(
        "/api/v1/ingest/file",
        files={
            "file": (
                "extra_tips.md",
                b"# Printer Setup\nConnect thermal printer via USB or Bluetooth in Settings.",
                "text/markdown",
            )
        },
    )
    assert md_res.status_code == 201
    md_id = md_res.json()["source_id"]

    ssrf_res = client.post(
        "/api/v1/ingest/url",
        json={"url": "http://127.0.0.1:8080/internal"},
    )
    assert ssrf_res.status_code == 400

    assert client.delete(f"/api/v1/sources/{src_id}").status_code == 200
    assert client.delete(f"/api/v1/sources/{md_id}").status_code == 200


def test_ui_and_widget_served(client: TestClient):
    assert client.get("/").status_code == 200
    w = client.get("/static/widget.js")
    assert w.status_code == 200
    assert "fooddesk-support-widget-root" in w.text


def test_pdf_docx_upload_and_session_lifecycle(client: TestClient):
    d = docx.Document()
    d.add_heading("Kitchen Display Troubleshooting", level=1)
    d.add_paragraph("Open Kitchen view and refresh active tickets if orders pause.")
    tbl = d.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Status"
    tbl.cell(0, 1).text = "Action"
    tbl.cell(1, 0).text = "Preparing"
    tbl.cell(1, 1).text = "Tap order to mark Ready"
    docx_buf = BytesIO()
    d.save(docx_buf)

    r_docx = client.post(
        "/api/v1/ingest/file",
        files={
            "file": (
                "kitchen_guide.docx",
                docx_buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert r_docx.status_code == 201
    docx_id = r_docx.json()["source_id"]

    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text(
        (72, 72),
        "FoodDesk Tax Settings\nGo to Store Management to configure GST and tax rates.",
    )
    pdf_bytes = pdf.tobytes()
    pdf.close()

    r_pdf = client.post(
        "/api/v1/ingest/file",
        files={"file": ("tax_guide.pdf", pdf_bytes, "application/pdf")},
    )
    assert r_pdf.status_code == 201
    pdf_id = r_pdf.json()["source_id"]

    q1 = client.post(
        "/api/v1/chat",
        json={"query": "how to mark order Ready in Kitchen view", "session_id": "s_life"},
    )
    assert "kitchen" in q1.json()["answer"].lower()

    q2 = client.post(
        "/api/v1/chat",
        json={"query": "where to configure GST tax rates", "session_id": "s_life"},
    )
    assert "store management" in q2.json()["answer"].lower()

    assert client.patch("/api/v1/sessions/s_life", json={"title": "Kitchen & Tax Help"}).status_code == 200
    sessions = client.get("/api/v1/sessions").json()["sessions"]
    assert any(
        s["session_id"] == "s_life" and s["title"] == "Kitchen & Tax Help"
        for s in sessions
    )
    assert client.delete("/api/v1/sessions/s_life").status_code == 200

    assert client.delete(f"/api/v1/sources/{docx_id}").status_code == 200
    assert client.delete(f"/api/v1/sources/{pdf_id}").status_code == 200
