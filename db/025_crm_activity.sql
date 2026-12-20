-- time spent working in the CRM, the same way as in the inspection app: each action opens a 10 s window, idle time is not counted
create table if not exists app.crm_activity (
  inspector_id uuid not null references app.inspectors(id) on delete cascade,
  day          date not null,
  ms           bigint not null default 0,
  last_at      timestamptz,
  primary key (inspector_id, day)
);
alter table app.crm_activity enable row level security;
