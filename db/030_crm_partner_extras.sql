-- Partner commissions that are not CRM deals (e.g. older rows of the "Snaggit x Velorix" sheet).
-- They show on the partner's page and in payouts; they are not projects and do not go into Finance.
create table if not exists app.crm_partner_extras (
  id          uuid primary key default gen_random_uuid(),
  partner_id  uuid not null references app.crm_partners(id) on delete cascade,
  client      text not null default '',
  broker      text not null default '',     -- who brought the client (the partner's own name = their own client)
  estimate    numeric,
  amount      numeric not null,
  paid_out_at timestamptz,
  note        text not null default '',
  source      text not null default '',
  created_at  timestamptz not null default now()
);
create index if not exists crm_partner_extras_partner on app.crm_partner_extras (partner_id);
alter table app.crm_partner_extras enable row level security;
