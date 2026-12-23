-- what partners brought before the CRM (the "Партнёры" tab of the snaggit sheet): added to their totals and last-client date
create table if not exists app.crm_partner_history (
  partner_id  uuid primary key references app.crm_partners(id) on delete cascade,
  leads       int,
  closed      int not null default 0,
  last_client date,
  gross       numeric not null default 0,   -- incl. VAT, as in the sheet
  net         numeric,
  source      text not null default 'sheet'
);
alter table app.crm_partner_history enable row level security;
