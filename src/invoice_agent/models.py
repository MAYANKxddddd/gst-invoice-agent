"""Data that moves through the workflow."""

from __future__ import annotations

import hashlib
from datetime import date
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
    gst_rate: Number


class Invoice(BaseModel):
    model_config = ConfigDict(extra="ignore")
    supplier_name: Text
    supplier_gstin: Identifier
    buyer_gstin: Identifier
    invoice_number: Annotated[str, Field(min_length=1, max_length=60)]
    invoice_date: date
    place_of_supply: Annotated[str, Field(max_length=60)] = ""  # two-digit state code
    po_number: Annotated[str, Field(max_length=60)] = ""
    bank_account: Identifier = ""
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
