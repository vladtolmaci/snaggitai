-- CRM ↔ shared Google Calendar (service account): visit times, event links, incremental sync state
alter table app.crm_objects add column if not exists inspection_time text check (inspection_time ~ '^\d{2}:\d{2}$');
alter table app.crm_objects add column if not exists reinspection_time text check (reinspection_time ~ '^\d{2}:\d{2}$');
create table if not exists app.crm_gcal (
  object_id  uuid not null references app.crm_objects(id) on delete cascade,
  kind       text not null check (kind in ('snag','desnag')),
  event_id   text not null,
  updated    text,                       -- event.updated of our last write: changes we made ourselves are skipped on pull
  primary key (object_id, kind)
);
create table if not exists app.crm_gcal_state (id int primary key default 1 check (id = 1), sync_token text, updated_at timestamptz default now());
alter table app.crm_gcal enable row level security;
alter table app.crm_gcal_state enable row level security;
