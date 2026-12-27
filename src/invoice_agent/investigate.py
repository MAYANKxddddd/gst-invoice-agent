"""A small tool-using agent that looks into findings and writes a note for the reviewer.

It never sees the document. It gets finding codes and validated numbers, and its tools are
read-only and tied to one supplier by the server. Its note is advice: it cannot approve, post,
change a finding or message anyone.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from invoice_agent.gst import INVOICE_NUMBER
from invoice_agent.llm import Chat, ModelError
from invoice_agent.models import Finding, Invoice

MAX_STEPS = 4
MAX_NOTE = 1200
SYSTEM = """You help an accounts-payable reviewer in India. Automatic checks flagged an invoice.
Look up facts with the tools when they could explain a flag. Then write a short note in plain
English: what is wrong, what the records show, and what to ask the supplier. Use only facts from
the flags and the tools. Do not say that the invoice is approved or safe to pay."""


def _tool(name: str, description: str) -> dict[str, Any]:
    empty = {"type": "object", "properties": {}, "additionalProperties": False}
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": empty},
    }


TOOLS = [
    _tool("list_purchase_orders", "Purchase orders of this supplier with amounts billed so far"),
    _tool("list_past_invoices", "Dates, totals and status of this supplier's recent invoices"),
]


def facts(invoice: Invoice, findings: list[Finding]) -> dict[str, Any]:
    """Only values that cannot carry instructions: codes, numbers, dates and strict patterns."""

    def plain(text: str) -> str:
        return text if INVOICE_NUMBER.match(text) else "(not a normal number)"

    return {
        "flags": [{"code": f.code, "severity": f.severity.value} for f in findings],
        "invoice_number": plain(invoice.invoice_number),
        "po_number": plain(invoice.po_number) if invoice.po_number else "",
        "invoice_date": invoice.invoice_date.isoformat(),
        "taxable_value": str(sum(line.taxable_value for line in invoice.lines)),
        "cgst": str(invoice.cgst), "sgst": str(invoice.sgst), "igst": str(invoice.igst),
        "total": str(invoice.total),
    }  # fmt: skip


def investigate(
    chat: Chat, invoice: Invoice, findings: list[Finding],
    lookups: dict[str, Callable[[], list[dict[str, Any]]]],
) -> tuple[str, list[str]]:  # fmt: skip
    """Returns the note and the tools that were used. A model failure only costs the note."""
    if not findings:
        return "", []
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(facts(invoice, findings))},
    ]
    used: list[str] = []
    try:
        for step in range(MAX_STEPS):
            last = step == MAX_STEPS - 1
            answer = chat.complete(messages, tools=None if last else TOOLS)
            calls = [] if last else answer.get("tool_calls") or []
            if not calls:
                return str(answer.get("content") or "").strip()[:MAX_NOTE], used
            messages.append(
                {"role": "assistant", "content": answer.get("content") or "", "tool_calls": calls}
            )
            for call in calls[:4]:
                name = str(call.get("function", {}).get("name", ""))
                lookup = lookups.get(name)
                result: Any = lookup() if lookup else {"error": "There is no such tool"}
                used.append(name)
                messages.append(
                    {"role": "tool", "tool_call_id": call.get("id", ""),
                     "content": json.dumps(result, default=str)[:6000]}
                )  # fmt: skip
    except ModelError:
        return "", used
    return "", used
