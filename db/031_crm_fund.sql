-- Amortization fund (as in the "фонд амортизаций" sheet): each month the "Amortization" expense goes into the fund,
-- equipment bought is taken out of it; plus the inspector kits and what is in them.
create table if not exists app.crm_fund_spend (
  id      uuid primary key default gen_random_uuid(),
  month   text not null check (month ~ '^\d{4}-\d{2}$'),
  amount  numeric not null,
  what    text not null default '',
  created_at timestamptz not null default now()
);
create table if not exists app.crm_kits (
  id     uuid primary key default gen_random_uuid(),
  kit    text not null,
  item   text not null,
  price  numeric,
  pos    int not null default 0
);
alter table app.crm_fund_spend enable row level security;
alter table app.crm_kits enable row level security;
