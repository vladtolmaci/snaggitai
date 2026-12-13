-- Snaggit AI v2 — new schema "app", alongside the bots' tables in "public".
-- Touches nothing in "public". Full rollback: drop schema app cascade;

create schema if not exists app;

create table app.inspectors (
  id           uuid primary key default gen_random_uuid(),
  telegram_id  bigint unique,
  name         text not null,
  role         text not null default 'inspector' check (role in ('inspector','manager')),
  created_at   timestamptz not null default now()
);

create table app.inspections (
  id          uuid primary key default gen_random_uuid(),
  code        text not null unique,
  status      text not null default 'active' check (status in ('active','stopped','complete')),
  kind        text not null default 'snag'   check (kind in ('snag','desnag')),
  parent_code text,
  template    text,
  meta        jsonb not null default '{}'::jsonb,
  created_by  uuid references app.inspectors(id),
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  done_at     timestamptz,
  stopped_at  timestamptz,
  source      text not null default 'app' check (source in ('app','legacy_main','legacy_mirror')),
  legacy_id   uuid
);
create index on app.inspections (status, updated_at desc);
create index on app.inspections ((meta->>'unit'));

create table app.zones (
  id            uuid primary key default gen_random_uuid(),
  inspection_id uuid not null references app.inspections(id) on delete cascade,
  position      int  not null,
  name          text not null,
  observation   text
);
create index on app.zones (inspection_id, position);

-- one row per defect / compliant check: parallel inspectors never write the same row
create table app.items (
  id            uuid primary key,                 -- generated on the client => idempotent retries
  inspection_id uuid not null references app.inspections(id) on delete cascade,
  zone_id       uuid not null references app.zones(id) on delete cascade,
  sev           text not null default '' check (sev in ('','Critical','Medium','Minor','Compliant')),
  "desc"        text not null default '',
  photos        text[] not null default '{}',     -- storage paths in inspection-photos
  created_by    uuid references app.inspectors(id),
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);
create index on app.items (inspection_id, zone_id, created_at);

create table app.members (
  inspection_id uuid not null references app.inspections(id) on delete cascade,
  inspector_id  uuid not null references app.inspectors(id),
  role          text not null default 'inspector',
  joined_at     timestamptz not null default now(),
  primary key (inspection_id, inspector_id)
);

-- active time: 10 s window per action, summed per inspector per day
create table app.activity (
  inspection_id uuid not null references app.inspections(id) on delete cascade,
  inspector_id  uuid not null references app.inspectors(id),
  day           date not null,
  ms            bigint not null default 0,
  last_at       timestamptz,
  primary key (inspection_id, inspector_id, day)
);

-- PDF queue: one worker builds reports in order
create table app.reports (
  id            uuid primary key default gen_random_uuid(),
  inspection_id uuid not null references app.inspections(id) on delete cascade,
  status        text not null default 'queued' check (status in ('queued','running','done','failed')),
  parts         text[] not null default '{}',     -- storage paths in inspection-reports
  error         text,
  requested_by  uuid references app.inspectors(id),
  created_at    timestamptz not null default now(),
  finished_at   timestamptz
);
create index on app.reports (status, created_at);

-- dashboard numbers computed by the database, not by clients
create view app.inspection_stats with (security_invoker = true) as
select i.id as inspection_id,
       count(it.*) filter (where it.sev in ('Critical','Medium','Minor'))           as defects,
       count(it.*) filter (where it.sev = 'Critical')                               as critical,
       count(it.*) filter (where it.sev = 'Medium')                                 as medium,
       count(it.*) filter (where it.sev = 'Minor')                                  as minor,
       count(it.*) filter (where it.sev = 'Compliant')                              as compliant,
       count(it.*) filter (where it.sev = '')                                       as to_review,
       coalesce(sum(cardinality(it.photos)),0)                                      as photos,
       (select count(*) from app.zones z where z.inspection_id = i.id)              as zones,
       (select count(*) from app.zones z where z.inspection_id = i.id
          and exists (select 1 from app.items x where x.zone_id = z.id)
          and not exists (select 1 from app.items x where x.zone_id = z.id and x.sev = '')) as zones_done,
       (select coalesce(sum(a.ms),0) from app.activity a where a.inspection_id = i.id) as active_ms
from app.inspections i
left join app.items it on it.inspection_id = i.id
group by i.id;

-- keep updated_at fresh on any item change
create function app.touch_inspection() returns trigger language plpgsql set search_path = '' as $$
begin
  update app.inspections set updated_at = now()
   where id = coalesce(new.inspection_id, old.inspection_id);
  return null;
end $$;
create trigger items_touch after insert or update or delete on app.items
  for each row execute function app.touch_inspection();

-- locked down: only service_role (server) can read/write until Mini App auth is in place
alter table app.inspectors  enable row level security;
alter table app.inspections enable row level security;
alter table app.zones       enable row level security;
alter table app.items       enable row level security;
alter table app.members     enable row level security;
alter table app.activity    enable row level security;
alter table app.reports     enable row level security;
revoke all on schema app from anon, authenticated;
grant usage on schema app to service_role;
grant all on all tables in schema app to service_role;
grant all on all sequences in schema app to service_role;
