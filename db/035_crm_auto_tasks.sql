-- Tasks the system sets itself from the project's state (and closes once the condition is met).
alter table app.crm_tasks add column if not exists auto_key text;      -- docs, book, report1, dev1, report2, dev2, handover, pay, close, followup
alter table app.crm_tasks add column if not exists note text;          -- why the task is there (shown under the title)
create unique index if not exists crm_tasks_auto_open on app.crm_tasks (object_id, auto_key) where done_at is null and auto_key is not null;
create table if not exists app.crm_settings (key text primary key, value jsonb not null, updated_at timestamptz not null default now());
alter table app.crm_settings enable row level security;
-- the old generic follow-ups become the system's follow-ups
update app.crm_tasks set auto_key='followup' where kind='followup' and done_at is null
  and id in (select distinct on (object_id) id from app.crm_tasks where kind='followup' and done_at is null order by object_id, due);
