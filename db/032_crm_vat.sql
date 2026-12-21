-- VAT is paid every 3 months (quarters Nov–Jan, Feb–Apr, May–Jul, Aug–Oct): which quarters are paid
create table if not exists app.crm_vat_paid (
  quarter  text primary key check (quarter ~ '^\d{4}-\d{2}$'),   -- first month of the quarter
  amount   numeric,
  paid_on  date,
  created_at timestamptz not null default now()
);
alter table app.crm_vat_paid enable row level security;
insert into app.crm_vat_paid (quarter, amount) values ('2026-08', 10020) on conflict do nothing;
