import io
import time

import pytest
from conftest import SUPPLIER, as_text, changed
from fastapi.testclient import TestClient
from mcp import Client
from reportlab.pdfgen.canvas import Canvas

from invoice_agent.api import create_app
from invoice_agent.config import parse_users
from invoice_agent.extract import DocumentError, read_document
from invoice_agent.mcp_server import build_server

USERS = "asha:submitter:token-of-asha-1234,ravi:approver:token-of-ravi-1234"
ASHA = {"Authorization": "Bearer token-of-asha-1234"}
RAVI = {"Authorization": "Bearer token-of-ravi-1234"}


@pytest.fixture
def http(workflow):
    with TestClient(create_app(workflow, parse_users(USERS))) as client:
        yield client


def send(http, model, fields, headers=ASHA):
    text = as_text(fields)
    model.answers[text] = fields
    sent = http.post("/v1/invoices", files={"file": ("i.txt", text)}, headers=headers)
    assert sent.status_code == 202
    for _ in range(100):
        row = http.get(f"/v1/invoices/{sent.json()['id']}", headers=headers).json()
        if row["status"] != "processing":
            return row
        time.sleep(0.05)
    raise AssertionError("still processing")


def decide(http, row, headers, decision="approve"):
    body = {"decision": decision, "fingerprint": row["fingerprint"]}
    return http.post(f"/v1/invoices/{row['id']}/decision", json=body, headers=headers)


def test_submit_review_approve(http, model):
    row = send(http, model, changed())
    assert [r["id"] for r in http.get("/v1/invoices", headers=RAVI).json()] == [row["id"]]
    assert decide(http, row, RAVI).json() == {"status": "posted"}
    assert decide(http, row, RAVI).status_code == 409
    assert http.get("/v1/audit/verify", headers=ASHA).json()["intact"]
    assert 'invoice_runs_total{outcome="posted"} 1.0' in http.get("/metrics").text


def test_who_may_do_what(http, model):
    assert http.get("/v1/invoices").status_code == 401
    assert http.get("/v1/invoices", headers={"Authorization": "Bearer no"}).status_code == 401
    row = send(http, model, changed())
    assert decide(http, row, ASHA).status_code == 403  # not an approver
    own = send(http, model, changed(invoice_number="N-2"), headers=RAVI)
    assert decide(http, own, RAVI).status_code == 403  # approver, but sent it in


def test_blocking_findings_are_returned(http, model):
    answer = decide(http, send(http, model, changed(total="9999.00")), RAVI)
    assert answer.status_code == 409
    assert "total" in {f["code"] for f in answer.json()["findings"]}


@pytest.mark.parametrize("data", [b"", b"%PDF-1.7 broken", b"\xff\xfe\x00binary", b"x" * 40_000])
def test_bad_uploads_are_refused(http, data):
    sent = http.post("/v1/invoices", files={"file": ("x", data)}, headers=ASHA)
    assert sent.status_code == 422


def test_pdf_text_is_read():
    buffer = io.BytesIO()
    canvas = Canvas(buffer)
    canvas.drawString(72, 700, f"Tax invoice from {SUPPLIER} for ten steel brackets")
    canvas.save()
    assert SUPPLIER in read_document(buffer.getvalue())
    blank = io.BytesIO()
    canvas = Canvas(blank)
    canvas.showPage()
    canvas.save()
    with pytest.raises(DocumentError, match="OCR"):
        read_document(blank.getvalue())


def test_weak_or_malformed_users_are_refused():
    for text in ("ravi:approver:short", "ravi:boss:token-of-ravi-1234", "nonsense"):
        with pytest.raises(SystemExit):
            parse_users(text)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_mcp_server_cannot_approve(store, submit):
    submit(changed())
    async with Client(build_server(store)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == {"validate_gstin", "list_waiting_invoices"}
        listed = await client.call_tool("list_waiting_invoices", {})
        assert listed.structured_content["invoices"][0]["total"] == "2950.00"
        checked = await client.call_tool("validate_gstin", {"gstin": SUPPLIER.lower()})
        assert checked.structured_content["state"] == "Maharashtra"
