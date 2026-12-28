-- payments on Zoho Books invoices, with the acquiring / bank fee (Stripe etc.) that goes to Finance → Fees / bank
create table if not exists app.crm_zoho_payments (
  payment_id text primary key,
  invoice_id text not null,
  object_id uuid references app.crm_objects(id) on delete set null,
  date date not null,
  amount numeric(12,2) not null default 0,
  fee numeric(12,2) not null default 0,
  mode text,
  account text,
  created_at timestamptz not null default now()
);
create index if not exists crm_zoho_payments_date on app.crm_zoho_payments (date);
alter table app.crm_zoho_payments enable row level security;
