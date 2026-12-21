-- One row per runner attempt, written in shadow and live mode alike. The audit routine reads it
-- and records its own verdict in the audit_* columns. Nothing in the ledger reads this table.
create table if not exists runner_audit (
  id bigint generated always as identity primary key,
  run_ref text not null,
  mode text not null,
  data_date date,
  status text not null check (status in ('succeeded', 'partial', 'failed')),
  coverage numeric,
  report jsonb not null,
  created_at timestamptz not null default now(),
  audit_verdict text check (audit_verdict in ('clean', 'not_clean')),
  audit_report jsonb,
  audited_at timestamptz
);
create index if not exists runner_audit_recent on runner_audit (mode, data_date desc);
-- Supabase exposes public tables over its API: with no policy, only the owner role can use it.
alter table runner_audit enable row level security;
