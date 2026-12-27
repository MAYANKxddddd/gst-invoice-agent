from datetime import date
from decimal import Decimal

import pytest
from conftest import BUYER, SUPPLIER, TODAY, as_text, changed, invoice

from invoice_agent.checks import run_checks
from invoice_agent.gst import financial_year, gstin_problem, normal_number
from invoice_agent.models import History, Invoice, PurchaseOrder, Vendor

VENDOR = Vendor(gstin=SUPPLIER, name="Sample Traders", bank_account="50100012345678")
ORDER = PurchaseOrder(
    number="PO-1001", vendor_gstin=SUPPLIER, issued_on=date(2026, 11, 1), amount=Decimal("5000")
)


def codes(fields, source=None, **history):
    known = {"vendor": VENDOR, "purchase_order": ORDER} | history
    found = run_checks(
        Invoice.model_validate(fields), source or as_text(fields), History(**known),
        our_gstin=BUYER, today=TODAY,
    )  # fmt: skip
    return {f.code for f in found}


def test_a_correct_invoice_has_no_findings():
    assert codes(changed()) == set()


@pytest.mark.parametrize(
    ("updates", "expected"),
    [
        ({"supplier_gstin": "27AAPFU0939F1ZX"}, "supplier-gstin"),
        ({"buyer_gstin": "24AAACC1206D1ZM"}, "wrong-buyer"),
        ({"invoice_number": "A-VERY-LONG-NUMBER-1"}, "invoice-number"),
        ({"invoice_date": "2027-01-05"}, "future-date"),
        ({"invoice_date": "2026-10-01"}, "before-po"),
        ({"line": {"hsn": "73"}}, "hsn"),
        ({"line": {"quantity": "9"}}, "line-total"),
        ({"line": {"quantity": "11"}}, "line-discount"),
        ({"total": "3950.00"}, "total"),
        ({"igst": "500.00", "total": "3000.00"}, "tax-amount"),
        ({"line": {"gst_rate": "12"}, "igst": "300.00", "total": "2800.00"}, "tax-rate"),
        ({"cgst": "225.00", "sgst": "225.00", "igst": "0"}, "tax-type"),
        ({"place_of_supply": "27"}, "tax-type"),
        (
            {"place_of_supply": "27", "cgst": "200.00", "sgst": "250.00", "igst": "0"},
            "tax-split",
        ),
        ({"place_of_supply": ""}, "place-of-supply"),
        ({"bank_account": "99999"}, "bank-changed"),
    ],
)
def test_each_fault_is_reported_once_and_alone(updates, expected):
    implied = {"po-vendor"} if expected == "supplier-gstin" else set()
    assert codes(changed(**updates)) == {expected} | implied


def test_history_rules():
    assert codes(changed(), vendor=None) == {"unknown-vendor"}
    assert codes(changed(), purchase_order=None) == {"no-po"}
    assert codes(changed(), same_number=["x"], same_amount=["x"]) == {"duplicate"}
    assert codes(changed(), same_amount=["x"]) == {"possible-duplicate"}
    other = ORDER.model_copy(update={"vendor_gstin": BUYER})
    assert codes(changed(), purchase_order=other) == {"po-vendor"}
    used = ORDER.model_copy(update={"billed": Decimal("3000")})
    assert codes(changed(), purchase_order=used) == {"over-po"}


def test_values_missing_from_the_document_are_blocked():
    assert codes(changed(total="2951.00"), source=as_text(changed())) == {"not-in-document"}
    assert codes(changed(bank_account=""), source=as_text(changed())) == set()


def test_rates_depend_on_the_invoice_date():
    twelve = {"line": {"gst_rate": "12"}, "igst": "300.00", "total": "2800.00"}
    order = ORDER.model_copy(update={"issued_on": date(2025, 1, 1)})
    old = changed(invoice_date="2025-09-21", **twelve)
    new = changed(invoice_date="2025-09-22", **twelve)
    assert codes(old, purchase_order=order) == set()
    assert codes(new, purchase_order=order) == {"tax-rate"}


def test_gstin_check_character_catches_every_single_character_slip():
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    for position in range(15):
        for char in alphabet:
            if char != SUPPLIER[position]:
                assert gstin_problem(SUPPLIER[:position] + char + SUPPLIER[position + 1 :])


def test_number_and_year_helpers():
    assert normal_number("ST/2026/042") == normal_number("st-2026-42")
    assert normal_number("ST/2026/42") != normal_number("ST/2026/420")
    assert financial_year(date(2026, 3, 31)) == "2025-26"
    assert financial_year(date(2026, 4, 1)) == "2026-27"


def test_indian_number_formats_are_read():
    parsed = invoice(total="Rs. 1,23,456.50", line={"gst_rate": "18%"})
    assert (parsed.total, parsed.lines[0].gst_rate) == (Decimal("123456.50"), Decimal(18))


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-09",
        "09.12.2026",
        "9/12/26",
        "09-Dec-2026",
        "9th December, 2026",
        "December 9, 2026",
    ],
)
def test_printed_dates_are_read_day_first(text):
    assert invoice(invoice_date=text).invoice_date == date(2026, 12, 9)


@pytest.mark.parametrize("text", ["A/C No. 134235916830", "Test Bank, A/c 1342 3591 6830"])
def test_only_the_number_of_a_bank_account_is_kept(text):
    assert invoice(bank_account=text).bank_account == "134235916830"


@pytest.mark.parametrize("text", ["18% GST", "@ 18 %", "18.00", "18"])
def test_rate_styles(text):
    assert invoice(line={"gst_rate": text}).lines[0].gst_rate == 18


def test_unclear_rate_is_refused():
    with pytest.raises(ValueError, match="decimal"):
        invoice(line={"gst_rate": "9% + 9%"})
