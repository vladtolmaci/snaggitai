-- invoices made in Zoho Books for CRM projects (the PDF itself lives in the project's invoice document slot)
create table if not exists app.crm_zoho_invoices (
  invoice_id text primary key,
  object_id uuid not null references app.crm_objects(id) on delete cascade,
  number text,
  total numeric(12,2),
  balance numeric(12,2),
  status text,
  date date,
  doc_kind text,
  paid_at timestamptz,
  created_by uuid,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists crm_zoho_invoices_obj on app.crm_zoho_invoices (object_id);
alter table app.crm_zoho_invoices enable row level security;
-- the "To close" column: Care gets its own step, so its "Closed" moves from step 5 to step 6
update app.crm_objects set stage=6 where kind='care' and stage=5 and status='closed';
