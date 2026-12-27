"""The workflow: extract, check, investigate, wait for a person, post.

LangGraph saves the state in Postgres after every step, so a run survives restarts and can wait for
days. Nodes may run again after a crash, so each one is safe to repeat.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import START, StateGraph
from langgraph.types import Command, interrupt

from invoice_agent.checks import run_checks
from invoice_agent.extract import extract_invoice
from invoice_agent.investigate import investigate
from invoice_agent.llm import Chat, ModelError
from invoice_agent.models import Finding, Invoice, Severity
from invoice_agent.store import Db, Store


class State(TypedDict, total=False):
    run_id: str
    invoice: dict[str, Any]
    findings: list[dict[str, Any]]
    note: str


class Blocked(Exception):
    def __init__(self, findings: list[Finding]) -> None:
        super().__init__("The invoice has blocking findings")
        self.findings = findings


class NotWaiting(Exception):
    """Someone else decided first, or the invoice changed."""


class Workflow:
    def __init__(
        self, store: Store, chat: Chat, our_gstin: str, today: Callable[[], date] = date.today
    ) -> None:
        self.store, self.chat, self.our_gstin, self.today = store, chat, our_gstin, today
        saver = PostgresSaver(store.pool)
        saver.setup()
        graph = StateGraph(State)
        graph.add_node("extract", self._extract)
        graph.add_node("check", self._check)
        graph.add_node("investigate", self._investigate)
        graph.add_node("queue", self._queue)
        graph.add_node("wait", self._wait)
        graph.add_node("post", self._post)
        graph.add_node("reject", self._reject)
        graph.add_edge(START, "extract")
        graph.add_edge("extract", "check")
        graph.add_edge("check", "investigate")
        graph.add_edge("investigate", "queue")
        graph.add_edge("queue", "wait")
        graph.set_finish_point("reject")
        self.graph = graph.compile(checkpointer=saver)

    # -- entry points --------------------------------------------------------------------------

    def start(self, run_id: str) -> None:
        self._drive(run_id, {"run_id": run_id})

    def decide(
        self, run_id: str, fingerprint: str, decision: Literal["approve", "reject"], user: str,
        note: str = "",
    ) -> None:  # fmt: skip
        """Record a person's decision and continue. Raises Blocked or NotWaiting."""
        if decision == "approve":
            # The world may have moved on since the checks ran, so look again first.
            with self.store.transaction() as db:
                findings = self._run_checks(db, run_id)
                self.store.save_findings(db, run_id, findings)
            if blocking(findings):
                raise Blocked(findings)
        if not self.store.decide(run_id, fingerprint, decision, user, note):
            raise NotWaiting
        self._drive(run_id, Command(resume=decision))

    def recover(self) -> int:
        """Continue runs that a crash left between steps. Called once at start-up."""
        stuck = self.store.runs("processing", "decided")
        for row in stuck:
            run_id = str(row["id"])
            saved = self.graph.get_state(self._config(run_id))
            if not saved.created_at:
                self.start(run_id)
            elif row["status"] == "decided" and saved.interrupts:
                self._drive(run_id, Command(resume=row["decision"]))
            else:
                self._drive(run_id, None)
        return len(stuck)

    def retry(self, run_id: str) -> None:
        """Pick a failed run up at the step that failed."""
        saved = self.graph.get_state(self._config(run_id)).created_at
        self._drive(run_id, None if saved else {"run_id": run_id})

    @staticmethod
    def _config(run_id: str) -> Any:
        return {"configurable": {"thread_id": run_id}, "recursion_limit": 25}

    def _drive(self, run_id: str, value: Any) -> None:
        try:
            self.graph.invoke(value, self._config(run_id), durability="sync")
        except ModelError as exc:
            self.store.fail(run_id, str(exc))

    # -- nodes ---------------------------------------------------------------------------------

    def _extract(self, state: State) -> State:
        run_id = state["run_id"]
        invoice = extract_invoice(self.chat, self._row(run_id)["source"], self.our_gstin)
        with self.store.transaction() as db:
            self.store.save_invoice(db, run_id, invoice)
        return {"invoice": invoice.model_dump(mode="json")}

    def _check(self, state: State) -> State:
        with self.store.transaction() as db:
            findings = self._run_checks(db, state["run_id"])
            self.store.save_findings(db, state["run_id"], findings)
        return {"findings": [f.model_dump(mode="json") for f in findings]}

    def _investigate(self, state: State) -> State:
        invoice = Invoice.model_validate(state["invoice"])
        findings = [Finding.model_validate(f) for f in state["findings"]]
        gstin = invoice.supplier_gstin
        note, _ = investigate(
            self.chat, invoice, findings,
            {
                "list_purchase_orders": lambda: self.store.supplier_orders(gstin),
                "list_past_invoices": lambda: self.store.supplier_invoices(gstin),
            },
        )  # fmt: skip
        return {"note": note}

    def _queue(self, state: State) -> State:
        with self.store.transaction() as db:
            self.store.set_waiting(db, state["run_id"], state.get("note", ""))
            codes = [f["code"] for f in state["findings"]]
            self.store.audit(db, state["run_id"], "agent", "queued", {"findings": codes})
        return {}

    def _wait(self, state: State) -> Command[Literal["post", "reject"]]:
        decision = interrupt({"run_id": state["run_id"]})
        return Command(goto="post" if decision == "approve" else "reject")

    def _post(self, state: State) -> Command[Literal["queue", "__end__"]]:
        """Check once more under a lock, then record the invoice in the same transaction."""
        run_id = state["run_id"]
        invoice = self._invoice(run_id)
        with self.store.transaction() as db:
            self.store.lock_supplier(db, invoice.supplier_gstin)
            row = self._row(run_id)
            if row["status"] == "posted":
                return Command(goto="__end__")
            findings = self._run_checks(db, run_id)
            # The database, and not the workflow state, says whether a person approved.
            approved = row["status"] == "decided" and row["decision"] == "approve"
            if approved and not blocking(findings):
                history = self.store.history(db, run_id, invoice)
                self.store.post(db, run_id, invoice, history)
                return Command(goto="__end__")
            self.store.save_findings(db, run_id, findings)
        saved = [f.model_dump(mode="json") for f in findings]
        return Command(goto="queue", update={"findings": saved})

    def _reject(self, state: State) -> State:
        with self.store.transaction() as db:
            self.store.reject(db, state["run_id"])
        return {}

    # -- helpers -------------------------------------------------------------------------------

    def _row(self, run_id: str) -> dict[str, Any]:
        row = self.store.run(run_id)
        if row is None:
            raise LookupError(run_id)
        return row

    def _invoice(self, run_id: str) -> Invoice:
        return Invoice.model_validate(self._row(run_id)["invoice"])

    def _run_checks(self, db: Db, run_id: str) -> list[Finding]:
        row, invoice = self._row(run_id), self._invoice(run_id)
        history = self.store.history(db, run_id, invoice)
        return run_checks(
            invoice, row["source"], history, our_gstin=self.our_gstin, today=self.today()
        )


def blocking(findings: list[Finding]) -> bool:
    return any(f.severity is Severity.BLOCK for f in findings)
