"""MCP server for assistants. It can look and explain; it has no tool that approves or pays."""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from invoice_agent.gst import STATES, gstin_problem
from invoice_agent.store import Store

READ_ONLY = ToolAnnotations(read_only_hint=True)


def build_server(store: Store) -> MCPServer:
    server = MCPServer("gst-invoice-agent", log_level="WARNING")

    @server.tool(annotations=READ_ONLY)
    def validate_gstin(gstin: str) -> dict[str, Any]:
        """Check the format and check character of a GSTIN. It does not prove registration."""
        value = gstin.strip().upper()
        problem = gstin_problem(value)
        return {"valid": problem is None, "problem": problem, "state": STATES.get(value[:2])}

    @server.tool(annotations=READ_ONLY)
    def list_waiting_invoices() -> dict[str, Any]:
        """Invoices that wait for a person, with the codes of their findings."""
        return {
            "invoices": [
                {"id": str(r["id"]), "total": str(r["total"]), "date": str(r["invoice_date"]),
                 "findings": [f["code"] for f in r["findings"]]}
                for r in store.runs("waiting_for_approval")
            ]
        }  # fmt: skip

    return server
