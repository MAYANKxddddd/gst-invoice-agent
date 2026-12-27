"""Command line entry point."""

from __future__ import annotations

import argparse
import logging
from datetime import date
from decimal import Decimal

from invoice_agent.config import Settings
from invoice_agent.graph import Workflow
from invoice_agent.llm import OpenAICompatible
from invoice_agent.models import PurchaseOrder, Vendor
from invoice_agent.store import Store


def main() -> None:
    parser = argparse.ArgumentParser(prog="invoice-agent", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="run the API and review page")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    commands.add_parser("mcp", help="run the read-only MCP server over stdio")
    commands.add_parser("demo-data", help="add a sample supplier and purchase order")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    store = Store(settings.database_url)
    store.migrate()
    try:
        if args.command == "serve":
            import uvicorn

            from invoice_agent.api import create_app

            chat = OpenAICompatible(
                settings.llm_base_url, settings.llm_model, settings.llm_api_key
            )  # fmt: skip
            workflow = Workflow(store, chat, settings.our_gstin)
            uvicorn.run(create_app(workflow, settings.users), host=args.host, port=args.port)
        elif args.command == "mcp":
            from invoice_agent.mcp_server import build_server

            build_server(store).run("stdio")
        else:
            gstin = "27AAPFU0939F1ZV"
            store.add_vendor(
                Vendor(gstin=gstin, name="Sample Traders", bank_account="50100012345678")
            )
            store.add_purchase_order(
                PurchaseOrder(
                    number="PO-1001", vendor_gstin=gstin, issued_on=date(2026, 11, 1),
                    amount=Decimal("100000"),
                )
            )  # fmt: skip
    finally:
        store.close()


if __name__ == "__main__":
    main()
