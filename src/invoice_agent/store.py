"""Postgres access. Business decisions stay in checks.py and graph.py."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from importlib.resources import files
from typing import Any, cast
from uuid import uuid4

from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from invoice_agent.gst import financial_year, normal_number
from invoice_agent.models import Finding, History, Invoice, PurchaseOrder, Vendor

Db = Connection[DictRow]
AUDIT_LOCK, SCHEMA_LOCK = 7001, 7002


class Store:
    def __init__(self, url: str) -> None:
        # Autocommit suits the LangGraph checkpointer; our own writes open explicit transactions.
        self.pool = cast(
            "ConnectionPool[Db]",
            ConnectionPool(
                url, min_size=1, max_size=10, open=True,
                kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
            ),
        )  # fmt: skip

    def close(self) -> None:
        self.pool.close()

    def migrate(self) -> None:
        with self.transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK,))
            db.execute(files("invoice_agent").joinpath("schema.sql").read_bytes(), prepare=False)

    @contextmanager
    def transaction(self) -> Iterator[Db]:
        with self.pool.connection() as db, db.transaction():
            yield db

    # -- reference data ----------------------------------------------------------------------

    def add_vendor(self, vendor: Vendor) -> None:
        with self.transaction() as db:
            db.execute(
                "INSERT INTO vendors VALUES (%s, %s, %s) ON CONFLICT (gstin) DO UPDATE "
                "SET name = excluded.name, bank_account = excluded.bank_account",
                (vendor.gstin, vendor.name, vendor.bank_account),
            )

    def add_purchase_order(self, order: PurchaseOrder) -> None:
        with self.transaction() as db:
            db.execute(
                "INSERT INTO purchase_orders VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (order.number, order.vendor_gstin, order.issued_on, order.amount),
            )

    def history(self, db: Db, run_id: str, invoice: Invoice) -> History:
        """Facts about this supplier and order, leaving out the run being checked."""
        gstin = invoice.supplier_gstin
        vendor = db.execute("SELECT * FROM vendors WHERE gstin = %s", (gstin,)).fetchone()
        order = db.execute(
            "SELECT p.*, coalesce((SELECT sum(taxable_value) FROM ledger WHERE po_number = "
            "p.number), 0) AS billed FROM purchase_orders p WHERE upper(number) = upper(%s)",
            (invoice.po_number.strip(),),
        ).fetchone()
        # Of two copies in the queue, only the later one is the duplicate.
        earlier = (
            "FROM runs WHERE vendor_gstin = %(gstin)s AND id <> %(run)s AND (status = 'posted' OR "
            "(status IN ('waiting_for_approval', 'decided') AND submitted_at < "
            "(SELECT submitted_at FROM runs WHERE id = %(run)s)))"
        )
        params: dict[str, Any] = {
            "gstin": gstin, "run": run_id, "number": normal_number(invoice.invoice_number),
            "year": financial_year(invoice.invoice_date), "total": invoice.total,
            "from": invoice.invoice_date - timedelta(days=7),
            "to": invoice.invoice_date + timedelta(days=7),
        }  # fmt: skip
        same_number = db.execute(
            f"SELECT id {earlier} AND normal_number = %(number)s AND financial_year = %(year)s",  # noqa: S608
            params,
        ).fetchall()
        same_amount = db.execute(
            f"SELECT id {earlier} AND total = %(total)s "  # noqa: S608
            "AND invoice_date BETWEEN %(from)s AND %(to)s",
            params,
        ).fetchall()
        return History(
            vendor=Vendor(**vendor) if vendor else None,
            purchase_order=PurchaseOrder(**order) if order else None,
            same_number=[str(r["id"]) for r in same_number],
            same_amount=[str(r["id"]) for r in same_amount],
        )

    def supplier_orders(self, gstin: str) -> list[dict[str, Any]]:
        with self.pool.connection() as db:
            return db.execute(
                "SELECT number, issued_on, amount, coalesce((SELECT sum(taxable_value) FROM ledger "
                "WHERE po_number = p.number), 0) AS billed FROM purchase_orders p "
                "WHERE vendor_gstin = %s ORDER BY issued_on DESC LIMIT 20",
                (gstin,),
            ).fetchall()

    def supplier_invoices(self, gstin: str) -> list[dict[str, Any]]:
        with self.pool.connection() as db:
            return db.execute(
                "SELECT invoice_date, total, status FROM runs WHERE vendor_gstin = %s "
                "AND invoice IS NOT NULL ORDER BY submitted_at DESC LIMIT 20",
                (gstin,),
            ).fetchall()

    # -- runs --------------------------------------------------------------------------------

    def create_run(self, source: str, document: bytes, user: str) -> tuple[str, bool]:
        """Returns the run id and whether it is new."""
        digest, run_id = hashlib.sha256(document).hexdigest(), str(uuid4())
        with self.transaction() as db:
            made = db.execute(
                "INSERT INTO runs (id, document_sha256, source, submitted_by, status) "
                "VALUES (%s, %s, %s, %s, 'processing') ON CONFLICT DO NOTHING RETURNING id",
                (run_id, digest, source, user),
            ).fetchone()
            if made:
                self.audit(db, run_id, user, "submitted", {"document_sha256": digest})
                return run_id, True
            row = db.execute("SELECT id FROM runs WHERE document_sha256 = %s", (digest,)).fetchone()
            assert row is not None  # noqa: S101 - the conflict proves that it exists
            return str(row["id"]), False

    def run(self, run_id: str) -> dict[str, Any] | None:
        with self.pool.connection() as db:
            return db.execute("SELECT * FROM runs WHERE id = %s", (run_id,)).fetchone()

    def runs(self, *statuses: str, limit: int = 100) -> list[dict[str, Any]]:
        with self.pool.connection() as db:
            return db.execute(
                "SELECT * FROM runs WHERE status = ANY(%s) ORDER BY submitted_at LIMIT %s",
                (list(statuses), limit),
            ).fetchall()

    def save_invoice(self, db: Db, run_id: str, invoice: Invoice) -> None:
        db.execute(
            "UPDATE runs SET invoice = %s, fingerprint = %s, vendor_gstin = %s, "
            "normal_number = %s, financial_year = %s, invoice_date = %s, total = %s WHERE id = %s",
            (
                Jsonb(invoice.model_dump(mode="json")), invoice.fingerprint(),
                invoice.supplier_gstin, normal_number(invoice.invoice_number),
                financial_year(invoice.invoice_date), invoice.invoice_date, invoice.total, run_id,
            ),
        )  # fmt: skip

    def save_findings(self, db: Db, run_id: str, findings: list[Finding]) -> None:
        db.execute(
            "UPDATE runs SET findings = %s WHERE id = %s",
            (Jsonb([f.model_dump(mode="json") for f in findings]), run_id),
        )

    def set_waiting(self, db: Db, run_id: str, note: str) -> None:
        db.execute(
            "UPDATE runs SET status = 'waiting_for_approval', note = %s, decision = NULL, "
            "decided_by = NULL, decided_at = NULL, decision_note = '' WHERE id = %s",
            (note, run_id),
        )

    def fail(self, run_id: str, error: str) -> None:
        with self.transaction() as db:
            db.execute(
                "UPDATE runs SET status = 'failed', error = %s WHERE id = %s", (error, run_id)
            )
            self.audit(db, run_id, "agent", "failed", {"error": error})

    def reopen(self, run_id: str) -> bool:
        with self.transaction() as db:
            row = db.execute(
                "UPDATE runs SET status = 'processing', error = '' "
                "WHERE id = %s AND status = 'failed' RETURNING id",
                (run_id,),
            ).fetchone()
            return row is not None

    def decide(
        self, run_id: str, fingerprint: str, decision: str, user: str, note: str
    ) -> bool:  # fmt: skip
        """Compare-and-set, so of two people clicking at once exactly one succeeds."""
        with self.transaction() as db:
            row = db.execute(
                "UPDATE runs SET status = 'decided', decision = %s, decided_by = %s, "
                "decided_at = now(), decision_note = %s WHERE id = %s "
                "AND status = 'waiting_for_approval' AND fingerprint = %s RETURNING id",
                (decision, user, note, run_id, fingerprint),
            ).fetchone()
            if row:
                self.audit(
                    db, run_id, user, decision, {"note": note, "fingerprint": fingerprint}
                )  # fmt: skip
            return row is not None

    def lock_supplier(self, db: Db, gstin: str) -> None:
        """Serialises posting per supplier, so two approvals cannot both pass the checks."""
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (gstin,))

    def post(self, db: Db, run_id: str, invoice: Invoice, history: History) -> None:
        order = history.purchase_order
        taxable = sum((line.taxable_value for line in invoice.lines), Decimal(0))
        made = db.execute(
            "INSERT INTO ledger (run_id, vendor_gstin, normal_number, financial_year, po_number, "
            "taxable_value, total) VALUES (%s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (run_id) DO NOTHING RETURNING run_id",
            (run_id, invoice.supplier_gstin, normal_number(invoice.invoice_number),
             financial_year(invoice.invoice_date), order.number if order else None, taxable,
             invoice.total),
        ).fetchone()  # fmt: skip
        db.execute("UPDATE runs SET status = 'posted' WHERE id = %s", (run_id,))
        if made:  # a retry after a crash finds the entry and adds nothing
            self.audit(db, run_id, "agent", "posted", {"total": str(invoice.total)})

    def reject(self, db: Db, run_id: str) -> None:
        db.execute("UPDATE runs SET status = 'rejected' WHERE id = %s", (run_id,))

    # -- audit -------------------------------------------------------------------------------

    def audit(self, db: Db, run_id: str, actor: str, action: str, detail: dict[str, Any]) -> None:
        """Append an entry whose hash covers the one before it, so edits can be detected."""
        db.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        last = db.execute("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        previous, at = last["hash"] if last else "", datetime.now(UTC)
        digest = _entry_hash(previous, run_id, at, actor, action, detail)
        db.execute(
            "INSERT INTO audit_log (run_id, at, actor, action, detail, previous_hash, hash) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (run_id, at, actor, action, Jsonb(detail), previous, digest),
        )

    def audit_entries(self, run_id: str) -> list[dict[str, Any]]:
        with self.pool.connection() as db:
            return db.execute(
                "SELECT id, at, actor, action, detail FROM audit_log WHERE run_id = %s ORDER BY id",
                (run_id,),
            ).fetchall()

    def broken_audit_entry(self) -> int | None:
        """Id of the first entry that does not match the chain, or None when it is intact."""
        previous = ""
        with self.pool.connection() as db:
            for row in db.execute("SELECT * FROM audit_log ORDER BY id"):
                digest = _entry_hash(
                    previous, str(row["run_id"]), row["at"], row["actor"], row["action"],
                    row["detail"],
                )  # fmt: skip
                if row["previous_hash"] != previous or row["hash"] != digest:
                    return int(row["id"])
                previous = row["hash"]
        return None


def _entry_hash(
    previous: str, run_id: str, at: datetime, actor: str, action: str, detail: dict[str, Any]
) -> str:
    stamp = at.astimezone(UTC).isoformat()
    body = json.dumps([previous, run_id, stamp, actor, action, detail], sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()
