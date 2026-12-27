"""GST facts: GSTIN structure, states, rates by date. No I/O and no model calls."""

from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

PAISA = Decimal("0.01")
ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# State code, PAN (5 letters, 4 digits, 1 letter), entity number, "Z", check character.
GSTIN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
INVOICE_NUMBER = re.compile(r"^[A-Za-z0-9/-]{1,16}$")  # CGST Rule 46(b)
HSN = re.compile(r"^(\d{4}|\d{6}|\d{8})$")

STATES = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan",
    "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh",
    "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura", "17": "Meghalaya",
    "18": "Assam", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh",
    "23": "Madhya Pradesh", "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu", "27": "Maharashtra", "29": "Karnataka",
    "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman and Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh",
    "38": "Ladakh", "97": "Other Territory",
}  # fmt: skip

# The 12% and 28% slabs were folded into 5%, 18% and 40% on this date. 28% stayed for some tobacco
# products, so a leftover 28% is reported for review and not as a certain error.
NEW_RATES_FROM = date(2025, 9, 22)
_SPECIAL = {"0", "0.25", "1", "1.5", "3", "5", "18"}
RATES_BEFORE = {Decimal(r) for r in _SPECIAL | {"12", "28"}}
RATES_AFTER = {Decimal(r) for r in _SPECIAL | {"40"}}


def gstin_check_character(first14: str) -> str:
    """Base-36 weighted checksum: weights alternate 1, 2 and each product's digits are added."""
    total = 0
    for position, char in enumerate(first14):
        product = ALPHABET.index(char) * (2 if position % 2 else 1)
        total += product // 36 + product % 36
    return ALPHABET[(36 - total % 36) % 36]


def gstin_problem(value: str) -> str | None:
    """Why a GSTIN cannot be real, or None. Passing does not prove that it is registered."""
    if not GSTIN.match(value):
        return "does not have the 15-character GSTIN format"
    if value[:2] not in STATES:
        return f"starts with unknown state code {value[:2]}"
    if value[14] != gstin_check_character(value[:14]):
        return "fails the GSTIN check character, so it was mistyped or made up"
    return None


def money(value: Decimal) -> Decimal:
    return value.quantize(PAISA, ROUND_HALF_UP)


def rates_on(day: date) -> set[Decimal]:
    return RATES_AFTER if day >= NEW_RATES_FROM else RATES_BEFORE


def financial_year(day: date) -> str:
    """April to March: 2026-02-10 falls in 2025-26."""
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def normal_number(number: str) -> str:
    """Invoice number without punctuation, case or leading zeros, to catch re-typed duplicates."""
    parts = re.findall(r"\d+|[A-Z]+", number.upper())
    return "-".join(p.lstrip("0") or "0" if p.isdigit() else p for p in parts)
