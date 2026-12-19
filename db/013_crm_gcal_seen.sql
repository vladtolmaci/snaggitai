-- CRM: calendar events created by hand that could not be matched to a project (so the team is told once)
create table if not exists app.crm_gcal_seen (event_id text primary key, summary text, seen_at timestamptz not null default now());
alter table app.crm_gcal_seen enable row level security;
