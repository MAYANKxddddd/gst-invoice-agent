"""Every rule that can stop an invoice. Pure functions: the model has no say in the outcome."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

from invoice_agent.gst import (
    HSN,
    INVOICE_NUMBER,
    NEW_RATES_FROM,
    STATES,
    gstin_problem,
    money,
    rates_on,
)
from invoice_agent.models import Finding, History, Invoice, Severity

# Suppliers round per line or per invoice, so allow a small difference.
LINE_TOLERANCE = Decimal("0.05")
TAX_TOLERANCE = Decimal("1.00")
ROUND_OFF = Decimal("1.00")
PO_TOLERANCE = Decimal("1.02")
BLOCK, REVIEW = Severity.BLOCK, Severity.REVIEW


def run_checks(
    invoice: Invoice, source: str, history: History, *, our_gstin: str, today: date
) -> list[Finding]:
    found = [
        *_grounding(invoice, source),
        *_identity(invoice, our_gstin, today),
        *_arithmetic(invoice),
        *_tax(invoice),
        *_history(invoice, history),
    ]
    return sorted(found, key=lambda f: (f.severity != BLOCK, f.code))


def _grounding(invoice: Invoice, source: str) -> Iterator[Finding]:
    """Every value that matters must be printed in the document, or the model invented it."""
    squeezed = re.sub(r"\s+", "", source).upper()
    numbers = {Decimal(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", source)}
    texts = {
        "supplier GSTIN": invoice.supplier_gstin, "buyer GSTIN": invoice.buyer_gstin,
        "invoice number": invoice.invoice_number, "PO number": invoice.po_number,
    }  # fmt: skip
    for label, value in texts.items():
        if value and re.sub(r"\s+", "", value).upper() not in squeezed:
            yield Finding(
                code="not-in-document", severity=BLOCK,
                message=f"The {label} '{value}' was read by the model but is not in the document",
            )  # fmt: skip
    account = invoice.bank_account
    if account and account not in re.sub(r"[ -]", "", source):
        yield Finding(
            code="not-in-document", severity=BLOCK,
            message=f"The bank account '{account}' is not in the document",
        )  # fmt: skip
    amounts = {
        "total": invoice.total,
        "CGST": invoice.cgst,
        "SGST": invoice.sgst,
        "IGST": invoice.igst,
    } | {f"line {i} taxable value": line.taxable_value for i, line in enumerate(invoice.lines, 1)}
    for label, amount in amounts.items():
        if amount and amount not in numbers:
            yield Finding(
                code="not-in-document", severity=BLOCK,
                message=f"The {label} {amount} was read by the model but is not in the document",
            )  # fmt: skip


def _identity(invoice: Invoice, our_gstin: str, today: date) -> Iterator[Finding]:
    problem = gstin_problem(invoice.supplier_gstin)
    if problem:
        yield Finding(
            code="supplier-gstin", severity=BLOCK,
            message=f"Supplier GSTIN {invoice.supplier_gstin or '(missing)'} {problem}",
        )  # fmt: skip
    if invoice.buyer_gstin != our_gstin:
        yield Finding(
            code="wrong-buyer", severity=BLOCK,
            message=f"Billed to GSTIN {invoice.buyer_gstin or '(missing)'}, not to {our_gstin}",
        )  # fmt: skip
    if not INVOICE_NUMBER.match(invoice.invoice_number):
        yield Finding(
            code="invoice-number", severity=REVIEW,
            message="Invoice number breaks Rule 46(b): at most 16 letters, digits, '-' or '/'",
        )  # fmt: skip
    if invoice.invoice_date > today:
        yield Finding(
            code="future-date", severity=BLOCK,
            message=f"Invoice date {invoice.invoice_date} is in the future",
        )  # fmt: skip
    for number, line in enumerate(invoice.lines, 1):
        if not HSN.match(line.hsn):
            yield Finding(
                code="hsn", severity=REVIEW,
                message=f"Line {number} HSN/SAC '{line.hsn}' is not 4, 6 or 8 digits",
            )  # fmt: skip


def _arithmetic(invoice: Invoice) -> Iterator[Finding]:
    for number, line in enumerate(invoice.lines, 1):
        expected = money(line.quantity * line.unit_price)
        # A lower value can be a discount; a higher one cannot be explained.
        if line.taxable_value > expected + LINE_TOLERANCE:
            yield Finding(
                code="line-total", severity=BLOCK,
                message=f"Line {number} says {line.taxable_value}, but "
                f"{line.quantity} x {line.unit_price} is {expected}",
            )  # fmt: skip
        elif line.taxable_value < expected - LINE_TOLERANCE:
            yield Finding(
                code="line-discount", severity=REVIEW,
                message=f"Line {number} is {expected - line.taxable_value} below quantity x price",
            )  # fmt: skip
    expected = sum((line.taxable_value for line in invoice.lines), Decimal(0))
    expected += invoice.cgst + invoice.sgst + invoice.igst
    if abs(invoice.total - expected) > ROUND_OFF:
        yield Finding(
            code="total", severity=BLOCK,
            message=f"Total is {invoice.total}, but the lines and taxes add up to {expected}",
        )  # fmt: skip


def _tax(invoice: Invoice) -> Iterator[Finding]:
    due = sum((x.taxable_value * x.gst_rate / 100 for x in invoice.lines), Decimal(0))
    charged = invoice.cgst + invoice.sgst + invoice.igst
    if abs(charged - due) > TAX_TOLERANCE:
        yield Finding(
            code="tax-amount", severity=BLOCK,
            message=f"Tax charged is {charged}, but the stated rates give {money(due)}",
        )  # fmt: skip
    allowed = rates_on(invoice.invoice_date)
    for rate in sorted({line.gst_rate for line in invoice.lines} - allowed):
        since = f" since {NEW_RATES_FROM}" if invoice.invoice_date >= NEW_RATES_FROM else ""
        yield Finding(
            code="tax-rate", severity=REVIEW,
            message=f"{rate.normalize():f}% is not a standard GST rate{since}",
        )  # fmt: skip
    supplier, place = invoice.supplier_gstin[:2], _state_code(invoice.place_of_supply)
    if place is None:
        yield Finding(
            code="place-of-supply", severity=REVIEW,
            message="Place of supply is missing or unclear, so the buyer's state was used",
        )  # fmt: skip
        place = invoice.buyer_gstin[:2]
    if not charged:
        return
    if supplier == place:
        if invoice.igst:
            yield Finding(
                code="tax-type", severity=BLOCK,
                message="IGST was charged on a supply within one state; CGST and SGST apply",
            )  # fmt: skip
        elif abs(invoice.cgst - invoice.sgst) > LINE_TOLERANCE:
            yield Finding(
                code="tax-split", severity=BLOCK,
                message=f"CGST {invoice.cgst} and SGST {invoice.sgst} must be equal",
            )  # fmt: skip
    elif invoice.cgst or invoice.sgst:
        yield Finding(
            code="tax-type", severity=BLOCK,
            message=f"CGST/SGST was charged on a supply from {STATES.get(supplier, supplier)} to "
            f"{STATES.get(place, place)}; IGST applies",
        )  # fmt: skip


def _state_code(text: str) -> str | None:
    digits = re.search(r"\d{2}", text)
    if digits and digits.group() in STATES:
        return digits.group()
    return next((c for c, n in STATES.items() if n.lower() == text.strip().lower()), None)


def _history(invoice: Invoice, history: History) -> Iterator[Finding]:
    if history.same_number:
        yield Finding(
            code="duplicate", severity=BLOCK,
            message=f"This supplier's invoice {invoice.invoice_number} is already recorded",
        )  # fmt: skip
    elif history.same_amount:
        yield Finding(
            code="possible-duplicate", severity=REVIEW,
            message="This supplier billed the same total within a week, under another number",
        )  # fmt: skip
    vendor = history.vendor
    if vendor is None:
        yield Finding(
            code="unknown-vendor", severity=BLOCK, message="The supplier is not in the vendor list"
        )
    elif invoice.bank_account and invoice.bank_account != vendor.bank_account:
        yield Finding(
            code="bank-changed", severity=BLOCK,
            message=f"Bank account ends in {invoice.bank_account[-4:]}, but the vendor list has "
            f"{vendor.bank_account[-4:]}. Confirm by phone with a known contact",
        )  # fmt: skip
    order = history.purchase_order
    if order is None:
        label = f"PO {invoice.po_number} was not found" if invoice.po_number else "No PO number"
        yield Finding(code="no-po", severity=REVIEW, message=label)
        return
    if order.vendor_gstin != invoice.supplier_gstin:
        yield Finding(
            code="po-vendor", severity=BLOCK,
            message=f"PO {order.number} belongs to another supplier",
        )  # fmt: skip
        return
    if invoice.invoice_date < order.issued_on:
        yield Finding(code="before-po", severity=REVIEW, message="The invoice is older than its PO")
    billed = order.billed + sum((x.taxable_value for x in invoice.lines), Decimal(0))
    if billed > order.amount * PO_TOLERANCE:
        yield Finding(
            code="over-po", severity=BLOCK,
            message=f"This brings PO {order.number} to {billed}, above its {order.amount}",
        )  # fmt: skip
