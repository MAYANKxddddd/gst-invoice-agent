CREATE TABLE IF NOT EXISTS vendors (
  gstin text PRIMARY KEY,
  name text NOT NULL,
  bank_account text NOT NULL
);

CREATE TABLE IF NOT EXISTS purchase_orders (
  number text PRIMARY KEY,
  vendor_gstin text NOT NULL REFERENCES vendors,
  issued_on date NOT NULL,
  amount numeric(14, 2) NOT NULL CHECK (amount > 0)
);

CREATE TABLE IF NOT EXISTS runs (
  id uuid PRIMARY KEY,
  document_sha256 text NOT NULL UNIQUE,  -- the same file sent twice is one run
  source text NOT NULL,
  submitted_by text NOT NULL,
  submitted_at timestamptz NOT NULL DEFAULT now(),
  status text NOT NULL CHECK (status IN
    ('processing', 'waiting_for_approval', 'decided', 'posted', 'rejected', 'failed')),
  invoice jsonb,
  fingerprint text,
  findings jsonb NOT NULL DEFAULT '[]',
  note text NOT NULL DEFAULT '',
  error text NOT NULL DEFAULT '',
  vendor_gstin text,
  normal_number text,
  financial_year text,
  invoice_date date,
  total numeric(14, 2),
  decision text CHECK (decision IN ('approve', 'reject')),
  decided_by text,
  decided_at timestamptz,
  decision_note text NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS runs_status ON runs (status, submitted_at);
CREATE INDEX IF NOT EXISTS runs_number ON runs (vendor_gstin, normal_number, financial_year);

-- The last line of defence against paying twice, whatever the code above it does.
CREATE TABLE IF NOT EXISTS ledger (
  run_id uuid PRIMARY KEY REFERENCES runs,
  vendor_gstin text NOT NULL REFERENCES vendors,
  normal_number text NOT NULL,
  financial_year text NOT NULL,
  po_number text REFERENCES purchase_orders,
  taxable_value numeric(14, 2) NOT NULL,
  total numeric(14, 2) NOT NULL,
  posted_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (vendor_gstin, normal_number, financial_year)
);

CREATE TABLE IF NOT EXISTS audit_log (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id uuid NOT NULL,
  at timestamptz NOT NULL,
  actor text NOT NULL,
  action text NOT NULL,
  detail jsonb NOT NULL,
  previous_hash text NOT NULL,
  hash text NOT NULL
);

CREATE OR REPLACE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only';
END $$;
CREATE OR REPLACE TRIGGER audit_log_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
