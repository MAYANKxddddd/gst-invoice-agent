"""HTTP API and review page."""

import logging
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from importlib.resources import files
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, File, HTTPException, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from pydantic import BaseModel, Field

from invoice_agent.config import User, token_key
from invoice_agent.extract import MAX_BYTES, DocumentError, read_document
from invoice_agent.graph import Blocked, NotWaiting, Workflow
from invoice_agent.models import Vendor

log = logging.getLogger("invoice_agent")
HIDDEN = {"source", "document_sha256", "vendor_gstin", "normal_number"}


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field("", max_length=1000)


def create_app(workflow: Workflow, users: dict[str, User], workers: int = 2) -> FastAPI:
    store = workflow.store
    pool = ThreadPoolExecutor(workers, thread_name_prefix="run")
    registry = CollectorRegistry()
    outcomes = Counter("invoice_runs_total", "Runs by outcome", ["outcome"], registry=registry)
    flags = Counter("invoice_findings_total", "Findings by code", ["code"], registry=registry)
    seconds = Histogram(
        "invoice_processing_seconds", "Submission to queue", registry=registry,
        buckets=(1, 2, 5, 10, 30, 60, 120, 300),
    )  # fmt: skip

    def process(run_id: str, action: Callable[[str], None]) -> None:
        try:
            with seconds.time():
                action(run_id)
        except Exception:  # a worker must outlive any single bad run
            log.exception("run %s failed", run_id)
            store.fail(run_id, "Internal error; see the server log")
        row = store.run(run_id) or {}
        outcomes.labels(str(row.get("status"))).inc()
        for finding in row.get("findings", []):
            flags.labels(finding["code"]).inc()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        pool.submit(workflow.recover)
        yield
        pool.shutdown(wait=True)

    app = FastAPI(title="GST invoice agent", lifespan=lifespan)
    bearer = HTTPBearer(auto_error=False)

    def current_user(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> User:
        user = users.get(token_key(credentials.credentials)) if credentials else None
        if user is None:
            raise HTTPException(401, "Missing or unknown token", {"WWW-Authenticate": "Bearer"})
        return user

    def approver(user: Annotated[User, Depends(current_user)]) -> User:
        if user.role != "approver":
            raise HTTPException(403, "Only approvers can do this")
        return user

    def find(run_id: UUID) -> dict[str, Any]:
        row = store.run(str(run_id))
        if row is None:
            raise HTTPException(404, "No such invoice")
        return row

    @app.post("/v1/invoices", status_code=202)
    def submit(
        user: Annotated[User, Depends(current_user)], file: Annotated[UploadFile, File()]
    ) -> dict[str, Any]:
        data = file.file.read(MAX_BYTES + 1)
        try:
            source = read_document(data)
        except DocumentError as exc:
            raise HTTPException(422, str(exc)) from exc
        run_id, new = store.create_run(source, data, user.name)
        if new:
            pool.submit(process, run_id, workflow.start)
        elif store.reopen(run_id):
            pool.submit(process, run_id, workflow.retry)
        return {"id": run_id, "already_received": not new}

    @app.get("/v1/invoices")
    def queue(
        _: Annotated[User, Depends(current_user)],
        status: Literal[
            "processing", "waiting_for_approval", "decided", "posted", "rejected", "failed"
        ] = "waiting_for_approval",
    ) -> list[dict[str, Any]]:
        return [
            {k: v for k, v in row.items() if k not in HIDDEN} for row in store.runs(status)
        ]  # fmt: skip

    @app.get("/v1/invoices/{run_id}")
    def detail(run_id: UUID, _: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
        return find(run_id) | {"history": store.audit_entries(str(run_id))}

    @app.post("/v1/invoices/{run_id}/decision", response_model=None)
    def decide(
        run_id: UUID, body: Decision, user: Annotated[User, Depends(approver)]
    ) -> dict[str, Any] | JSONResponse:
        row = find(run_id)
        if row["submitted_by"] == user.name:
            raise HTTPException(403, "Someone other than the submitter has to decide")
        if row["status"] != "waiting_for_approval":
            raise HTTPException(409, f"This invoice is {row['status'].replace('_', ' ')}")
        try:
            workflow.decide(str(run_id), body.fingerprint, body.decision, user.name, body.note)
        except NotWaiting:
            raise HTTPException(409, "It changed or was already decided. Load it again") from None
        except Blocked as exc:
            codes = [f.model_dump(mode="json") for f in exc.findings]
            detail_ = "Blocking findings have to be resolved with the supplier"
            return JSONResponse({"detail": detail_, "findings": codes}, 409)
        outcomes.labels(str(find(run_id)["status"])).inc()
        return {"status": find(run_id)["status"]}

    @app.put("/v1/vendors", status_code=204)
    def save_vendor(vendor: Vendor, _: Annotated[User, Depends(approver)]) -> None:
        store.add_vendor(vendor)

    @app.get("/v1/audit/verify")
    def verify(_: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
        broken = store.broken_audit_entry()
        return {"intact": broken is None, "first_broken_entry": broken}

    @app.get("/healthz")
    def health() -> dict[str, str]:
        with store.pool.connection(timeout=2) as db:
            db.execute("SELECT 1")
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/", response_class=HTMLResponse)
    def home() -> str:
        return files("invoice_agent").joinpath("index.html").read_text(encoding="utf-8")

    return app
