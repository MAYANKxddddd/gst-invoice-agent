"""Data that moves through the workflow."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def _clean_number(value: Any) -> Any:
    """Models and invoices write amounts as 'Rs. 1,23,456.00' or '18%'."""
    if isinstance(value, str):
        value = value.replace(",", "").replace("₹", "").replace("%", "").strip()
        for prefix in ("Rs.", "Rs", "INR"):
            value = value.removeprefix(prefix).strip()
        return value or "0"
    return str(value) if isinstance(value, float) else value


def _clean_id(value: Any) -> Any:
    return "".join(value.split()).upper() if isinstance(value, str) else value


def _clean_rate(value: Any) -> Any:
    """Models copy the rate as '18% GST' or '@ 18 %'."""
    found = re.findall(r"\d+(?:\.\d+)?", value) if isinstance(value, str) else []
    return found[0] if len(found) == 1 else value


def _clean_account(value: Any) -> Any:
    """Keep the number out of 'Test Bank, A/c No. 1234 5678 9012'."""
    if not isinstance(value, str):
        return value
    runs = re.findall(r"\d(?:[ -]?\d)+", value)
    return re.sub(r"\D", "", max(runs, key=len)) if runs else ""


def _read_date(value: Any) -> Any:
    """Indian invoices print the day first, in many styles."""
    if not isinstance(value, str):
        return value
    text = re.sub(r"(?<=\d)(st|nd|rd|th)\b", "", value.strip(), flags=re.IGNORECASE)
    text = "-".join(re.split(r"[\s,./-]+", text))
    for style in ("%Y-%m-%d", "%d-%m-%Y", "%d-%m-%y", "%d-%b-%Y", "%d-%B-%Y", "%d-%b-%y",
                  "%b-%d-%Y", "%B-%d-%Y"):  # fmt: skip
        try:
            return datetime.strptime(text, style).date()
        except ValueError:
            continue
    raise ValueError("copy the invoice date as it is printed")


Number = Annotated[Decimal, BeforeValidator(_clean_number), Field(ge=0, le=10**12)]
Identifier = Annotated[str, BeforeValidator(_clean_id), Field(max_length=40)]
Text = Annotated[str, Field(max_length=300)]


class Line(BaseModel):
    model_config = ConfigDict(extra="ignore")
    description: Text = ""
    hsn: Identifier = ""
    quantity: Number
    unit_price: Number
    taxable_value: Number
    gst_rate: Annotated[Number, BeforeValidator(_clean_rate)]


class Invoice(BaseModel):
    model_config = ConfigDict(extra="ignore")
    supplier_name: Text
    supplier_gstin: Identifier
    buyer_gstin: Identifier
    invoice_number: Annotated[str, Field(min_length=1, max_length=60)]
    invoice_date: Annotated[date, BeforeValidator(_read_date)]
    place_of_supply: Annotated[str, Field(max_length=60)] = ""  # two-digit state code
    po_number: Annotated[str, Field(max_length=60)] = ""
    bank_account: Annotated[str, BeforeValidator(_clean_account), Field(max_length=40)] = ""
    lines: Annotated[list[Line], Field(min_length=1, max_length=200)]
    cgst: Number = Decimal(0)
    sgst: Number = Decimal(0)
    igst: Number = Decimal(0)
    total: Number

    def fingerprint(self) -> str:
        """An approval is tied to this value, so it cannot be reused for changed data."""
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class Severity(StrEnum):
    BLOCK = "block"  # cannot be approved until it is resolved with the supplier
    REVIEW = "review"  # a person may accept it


class Finding(BaseModel):
    code: str
    severity: Severity
    message: str


class Status(StrEnum):
    PROCESSING = "processing"
    WAITING = "waiting_for_approval"
    FAILED = "failed"
    POSTED = "posted"
    REJECTED = "rejected"


class Vendor(BaseModel):
    gstin: str
    name: str
    bank_account: str


class PurchaseOrder(BaseModel):
    number: str
    vendor_gstin: str
    issued_on: date
    amount: Decimal  # before tax
    billed: Decimal = Decimal(0)  # before tax, from invoices already posted


class History(BaseModel):
    """What the company already knows, loaded before any rule runs."""

    vendor: Vendor | None = None
    purchase_order: PurchaseOrder | None = None
    same_number: list[str] = []  # run ids
    same_amount: list[str] = []
