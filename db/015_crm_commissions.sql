-- CRM: partner commissions (two levels), VAT-aware finance, partner logins
alter table app.crm_partners drop constraint if exists crm_partners_kind_check;
alter table app.crm_partners add constraint crm_partners_kind_check check (kind in ('agent','agency','client','developer','other','community'));
alter table app.crm_partners add column if not exists pct numeric not null default 0 check (pct >= 0 and pct <= 100);
alter table app.crm_partners add column if not exists parent_id uuid references app.crm_partners(id) on delete set null;
alter table app.crm_partners add column if not exists user_id uuid references app.inspectors(id) on delete set null;
create unique index if not exists crm_partners_user on app.crm_partners (user_id) where user_id is not null;
create table if not exists app.crm_commissions (
  object_id   uuid not null references app.crm_objects(id) on delete cascade,
  level       int  not null check (level in (1, 2)),
  partner_id  uuid not null references app.crm_partners(id),
  pct         numeric not null,
  base        numeric not null,          -- deal price without VAT
  amount      numeric not null,
  paid_out_at timestamptz,
  paid_out_by uuid references app.inspectors(id),
  primary key (object_id, level)
);
create index if not exists crm_commissions_partner on app.crm_commissions (partner_id);
alter table app.crm_commissions enable row level security;
