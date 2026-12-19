-- CRM finance: monthly expenses by category, 2027 plan, and month totals from before the CRM (from the Google Sheet)
create table if not exists app.crm_expenses (
  month    text not null check (month ~ '^\d{4}-\d{2}$'),
  category text not null,
  amount   numeric not null,
  primary key (month, category)
);
create table if not exists app.crm_plan (
  month       text primary key check (month ~ '^\d{4}-\d{2}$'),
  deals       numeric, remote numeric, inspections numeric, gross numeric, net numeric
);
create table if not exists app.crm_history (   -- months before the CRM: figures as kept in the sheet
  month    text primary key check (month ~ '^\d{4}-\d{2}$'),
  leads    numeric, deals numeric, gross numeric, remote numeric, inspections numeric, inspectors numeric
);
alter table app.crm_expenses enable row level security;
alter table app.crm_plan enable row level security;
alter table app.crm_history enable row level security;
alter table app.crm_commissions add column if not exists standard_amount numeric;  -- what the partner's % would have paid (custom deals)
-- lines written before this migration: standard = what the partner's % would have paid
update app.crm_commissions m set standard_amount = case when m.custom then round(m.base * p.pct / 100, 2) else m.amount end
from app.crm_partners p where p.id = m.partner_id and m.standard_amount is null;
