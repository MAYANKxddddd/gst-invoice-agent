# GST invoice agent

An agent that reads supplier invoices, checks them against Indian GST rules, purchase orders and
past invoices, and explains what is wrong. A person approves or rejects. Nothing is recorded before
that, and every step is kept in an audit log.

![Reviewing an invoice with a changed bank account and a wrong total](docs/review.png)

## How it works

```mermaid
flowchart LR
  D[PDF or text] --> E[Model reads the fields] --> C[Rules check them]
  C --> N[Agent looks up orders and past invoices, writes a note] --> H{Person decides}
  H -- approve --> P[Check again, then record]
  H -- reject --> R[Rejected]
```

- **The model reads; code decides.** A language model turns the document into fields. Plain Python
  then runs 22 checks: GSTIN check character, tax rates by date, CGST/SGST or IGST by state, sums,
  duplicates, bank account changes, purchase order limits and more. The model cannot remove a finding.
- **An invoice cannot give orders.** The model that sees the document has no tools. The agent that
  has tools sees only checked values, never the supplier's free text. Its tools only read.
- **Made-up values are caught.** Every amount and identifier must be printed in the document.
- **Two people.** The submitter cannot approve their own invoice, and an approval is tied to the
  exact data that was shown. An invoice with a blocking finding can only be rejected.
- **It survives crashes.** LangGraph saves every step in Postgres. Recording an invoice happens in
  one transaction with a unique constraint, so a retry or a double click cannot record it twice.
- **Changes to history show.** Audit entries can only be added, and each contains the hash of the one
  before.

The tests cover each of these against a real Postgres, including a crash between approval and
recording, six approvals at the same moment, and an edited audit log.

## Run it

```console
$ docker compose up -d --build
$ docker compose exec ollama ollama pull qwen2.5:7b
$ docker compose exec app invoice-agent demo-data
```

Open http://localhost:8000. Upload `docs/sample-invoice.pdf`, which has a wrong total and a new bank
account, with the token `demo-submitter-token`. Then
review it with `demo-approver-token`. The demo tokens are in `compose.yaml`; replace them for
anything real.

Any OpenAI-compatible model server works. Set `INVOICE_AGENT_LLM_URL`, `INVOICE_AGENT_LLM_MODEL` and
`INVOICE_AGENT_LLM_KEY` to use one instead of the local model.

The HTTP API is documented at `/docs`, and Prometheus metrics are at `/metrics`.
`invoice-agent mcp` starts a read-only MCP server with `validate_gstin` and
`list_waiting_invoices`. Approval is left out of it on purpose.

## Limits

- The test invoices are synthetic. Real ones are messier, so measure on your own before trusting it.
- Scanned images need OCR first. Only PDFs with text, and text files, are accepted.
- It covers common domestic invoices: no reverse charge, cess, exports, credit notes or
  e-invoice portal checks. The rate list is 5, 18 and 40% from 22 September 2025, plus older rates
  for older dates. It is not tax advice.
- Run one app process. Crash recovery at start-up assumes no other copy is working.
- Tokens come from the environment. A company would use its own sign-in.

## Development

```console
$ uv venv && uv pip install -e ".[dev]"
$ TEST_DATABASE_URL=postgresql://postgres@localhost:5432/postgres pytest -q
$ INVOICE_AGENT_LLM_URL=http://localhost:11434/v1 INVOICE_AGENT_LLM_MODEL=qwen2.5:7b python evals/run.py
```
