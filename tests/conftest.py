"""Tests run against a real Postgres (set TEST_DATABASE_URL) and a scripted model."""

from __future__ import annotations

import json
import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest

from invoice_agent.graph import Workflow
from invoice_agent.models import Invoice, PurchaseOrder, Vendor
from invoice_agent.store import Store

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres@localhost:5432/postgres")
SUPPLIER, BUYER = "27AAPFU0939F1ZV", "29AAGCB7383J1Z4"
TODAY = date(2026, 12, 27)

GOOD = {
    "supplier_name": "Sample Traders", "supplier_gstin": SUPPLIER, "buyer_gstin": BUYER,
    "invoice_number": "ST/2026/042", "invoice_date": "2026-12-10", "place_of_supply": "29",
    "po_number": "PO-1001", "bank_account": "50100012345678",
    "lines": [{"description": "Steel bracket", "hsn": "7326", "quantity": "10",
               "unit_price": "250.00", "taxable_value": "2500.00", "gst_rate": "18"}],
    "cgst": "0", "sgst": "0", "igst": "450.00", "total": "2950.00",
}  # fmt: skip


def as_text(fields: dict) -> str:
    """A plain document that prints every field."""
    rows = [f"{k}: {v}" for k, v in fields.items() if k != "lines"]
    rows += [" ".join(map(str, line.values())) for line in fields["lines"]]
    return "TAX INVOICE\n" + "\n".join(rows)


def changed(**updates) -> dict:
    fields = json.loads(json.dumps(GOOD))
    line = updates.pop("line", {})
    fields["lines"][0].update(line)
    return fields | updates


def invoice(**updates) -> Invoice:
    return Invoice.model_validate(changed(**updates))


class FakeModel:
    """Answers extraction by looking the document up, and records every request."""

    def __init__(self) -> None:
        self.answers: dict[str, dict | str | Exception] = {}
        self.investigation = [{"content": "Ask the supplier to correct it."}]
        self.requests: list[dict] = []

    def complete(self, messages, *, schema=None, tools=None):
        self.requests.append({"messages": messages, "tools": tools, "schema": schema})
        if schema:
            text = messages[1]["content"]
            answer = next(a for doc, a in self.answers.items() if doc in text)
            if isinstance(answer, Exception):
                raise answer
            return {"content": answer if isinstance(answer, str) else json.dumps(answer)}
        step = min(sum(m["role"] == "tool" for m in messages), len(self.investigation) - 1)
        return self.investigation[step]


@pytest.fixture
def store():
    name = f"test_{uuid4().hex}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
    made = Store(ADMIN_URL.rsplit("/", 1)[0] + f"/{name}")
    made.migrate()
    made.add_vendor(Vendor(gstin=SUPPLIER, name="Sample Traders", bank_account="50100012345678"))
    made.add_purchase_order(
        PurchaseOrder(
            number="PO-1001", vendor_gstin=SUPPLIER, issued_on=date(2026, 11, 1),
            amount=Decimal("5000"),
        )
    )  # fmt: skip
    yield made
    made.close()
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def model():
    return FakeModel()


@pytest.fixture
def workflow(store, model):
    return Workflow(store, model, BUYER, today=lambda: TODAY)


@pytest.fixture
def submit(store, model, workflow):
    def run(fields: dict, answer=None, user="asha") -> dict:
        text = as_text(fields)
        model.answers[text] = answer or fields
        run_id, new = store.create_run(text, text.encode(), user)
        if new:
            workflow.start(run_id)
        row = store.run(run_id)
        return row | {"id": str(row["id"]), "codes": [f["code"] for f in row["findings"]]}

    return run
