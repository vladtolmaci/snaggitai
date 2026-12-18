-- CRM: private calendar feed (ICS) per person, for Google Calendar / Apple Calendar subscriptions
create table if not exists app.crm_cal_tokens (
  inspector_id uuid primary key references app.inspectors(id) on delete cascade,
  token        text not null unique,
  created_at   timestamptz not null default now()
);
alter table app.crm_cal_tokens enable row level security;
