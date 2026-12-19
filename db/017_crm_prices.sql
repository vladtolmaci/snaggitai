-- CRM: standard price list (package × property type); the club (2nd level) commission is counted on it
create table if not exists app.crm_prices (
  package text not null,
  ptype   text not null,
  price   numeric not null check (price >= 0),   -- without VAT, as in the price sheets
  primary key (package, ptype)
);
alter table app.crm_prices enable row level security;
alter table app.crm_commissions add column if not exists standard boolean not null default false;
