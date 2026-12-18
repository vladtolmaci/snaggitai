-- Snaggit CRM v0 — objects (handovers / inspection-only jobs), documents, activity, tasks, partners.
-- Lives in schema "app" next to the inspection app. Touches no existing table.
-- Rollback: drop table app.crm_tasks, app.crm_events, app.crm_docs, app.crm_objects, app.crm_partners cascade;

create table if not exists app.crm_partners (
  id          uuid primary key default gen_random_uuid(),
  name        text not null,
  kind        text not null default 'agent' check (kind in ('agent','agency','client','developer','other')),
  created_at  timestamptz not null default now()
);
create unique index if not exists crm_partners_name on app.crm_partners (lower(name));

create table if not exists app.crm_objects (
  id             uuid primary key default gen_random_uuid(),
  kind           text not null default 'handover' check (kind in ('handover','inspection')),
  stage          int  not null default 1,
  status         text not null default 'active' check (status in ('active','closed','cancelled')),
  -- client (required)
  client_name    text not null,
  client_phone   text not null,
  client_email   text not null,
  client_lang    text not null default 'English',
  -- property (required)
  building       text not null,
  unit           text not null,
  ptype          text not null,
  area           numeric not null check (area > 0),
  area_unit      text not null default 'sqft' check (area_unit in ('sqft','m2')),
  developer      text not null default '',
  -- package
  package        text not null default 'Care' check (package in ('Economy','Care','Care+')),
  package_price  numeric not null default 0 check (package_price >= 0),
  paid           boolean not null default false,
  -- source
  channel        text not null,
  partner_id     uuid references app.crm_partners(id),
  -- control
  owner_id       uuid references app.inspectors(id),
  inspection_date date,
  next_followup  date,
  created_by     uuid references app.inspectors(id),
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now(),
  closed_at      timestamptz
);
create index if not exists crm_objects_status on app.crm_objects (status, stage);
create index if not exists crm_objects_unit on app.crm_objects (lower(unit));
create index if not exists crm_objects_created on app.crm_objects (created_at);

-- one row per checklist item of an object; file optional
create table if not exists app.crm_docs (
  object_id    uuid not null references app.crm_objects(id) on delete cascade,
  kind         text not null,
  done         boolean not null default false,
  path         text,
  filename     text,
  updated_by   uuid references app.inspectors(id),
  updated_at   timestamptz not null default now(),
  primary key (object_id, kind)
);

-- activity: comments, developer follow-ups, stage moves, uploads
create table if not exists app.crm_events (
  id          uuid primary key default gen_random_uuid(),
  object_id   uuid not null references app.crm_objects(id) on delete cascade,
  kind        text not null check (kind in ('comment','followup','stage','doc','system')),
  channel     text,
  body        text not null default '',
  created_by  uuid references app.inspectors(id),
  created_at  timestamptz not null default now()
);
create index if not exists crm_events_obj on app.crm_events (object_id, created_at desc);

create table if not exists app.crm_tasks (
  id           uuid primary key default gen_random_uuid(),
  object_id    uuid references app.crm_objects(id) on delete cascade,
  title        text not null,
  due          date not null,
  assignee_id  uuid references app.inspectors(id),
  done_at      timestamptz,
  created_by   uuid references app.inspectors(id),
  created_at   timestamptz not null default now()
);
create index if not exists crm_tasks_open on app.crm_tasks (due) where done_at is null;

-- server-only access, like the rest of schema app
alter table app.crm_partners enable row level security;
alter table app.crm_objects  enable row level security;
alter table app.crm_docs     enable row level security;
alter table app.crm_events   enable row level security;
alter table app.crm_tasks    enable row level security;
