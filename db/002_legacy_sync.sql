-- Snaggit AI v2 — one-way sync: old bot tables (public, and the mirror project via dblink) -> app schema.
-- Reads only from public / mirror. Writes only to app. Safe to re-run (idempotent upserts).

-- 1. legacy rows can share codes with future app codes: code is unique only for app-made inspections
alter table app.inspections drop constraint if exists inspections_code_key;
create unique index if not exists inspections_code_app_uq on app.inspections (code) where source = 'app';
create unique index if not exists inspections_legacy_uq   on app.inspections (source, legacy_id);
alter table app.inspections add column if not exists legacy_status text;
alter table app.zones       add column if not exists legacy boolean not null default false;

create table if not exists app.sync_state (
  source    text primary key,
  last_run  timestamptz,
  last_ok   timestamptz,
  rows_insp int, rows_zones int, rows_items int,
  note      text
);
alter table app.sync_state enable row level security;
grant all on app.sync_state to service_role;

-- 2. item trigger must not rewrite updated_at while syncing history
create or replace function app.touch_inspection() returns trigger language plpgsql set search_path = '' as $$
begin
  if coalesce(current_setting('app.syncing', true), '') = 'on' then return null; end if;
  update app.inspections set updated_at = now()
   where id = coalesce(new.inspection_id, old.inspection_id);
  return null;
end $$;

-- 3. common ingest from temp staging tables (_li inspections, _lz zones, _lm members)
create or replace function app._ingest(p_source text) returns jsonb
language plpgsql set search_path = '' as $$
declare n_i int; n_z int; n_t int;
begin
  perform set_config('app.syncing', 'on', true);

  -- inspectors (by telegram id; newest non-empty name wins)
  insert into app.inspectors (telegram_id, name)
  select distinct on (tg) tg, nm from (
    select nullif(regexp_replace(user_id, '\D', '', 'g'), '')::bigint tg, coalesce(nullif(trim(name), ''), 'Inspector ' || user_id) nm, joined_at
    from pg_temp._lm) s
  where tg is not null
  order by tg, joined_at desc nulls last
  on conflict (telegram_id) do nothing;

  -- inspections (meta: double-JSON unwrapped, bot key "type" -> app key "ptype")
  insert into app.inspections (code, status, kind, meta, created_by, created_at, updated_at, done_at, source, legacy_id, legacy_status)
  select l.code,
         case when l.status = 'complete' then 'complete' else 'stopped' end,
         case when (m->>'reason') ilike 'de-snag%' then 'desnag' else 'snag' end,
         (m - 'type') || case when m ? 'type' then jsonb_build_object('ptype', m->'type') else '{}'::jsonb end,
         (select id from app.inspectors x where x.telegram_id = nullif(regexp_replace(l.created_by, '\D', '', 'g'), '')::bigint),
         l.created_at, l.updated_at,
         case when l.status = 'complete' then l.updated_at end,
         p_source, l.id, l.status
  from pg_temp._li l,
  lateral (select case jsonb_typeof(l.meta) when 'object' then l.meta
                                            when 'string' then coalesce((l.meta #>> '{}')::jsonb, '{}'::jsonb)
                                            else '{}'::jsonb end m) mm
  on conflict (source, legacy_id) do update
     set status = excluded.status, kind = excluded.kind, meta = excluded.meta,
         updated_at = excluded.updated_at, done_at = excluded.done_at, legacy_status = excluded.legacy_status;
  get diagnostics n_i = row_count;

  -- zones (keep the bot's zone uuid)
  insert into app.zones (id, inspection_id, position, name, observation, legacy)
  select z.id, i.id, z.zone_number, coalesce(nullif(trim(z.name), ''), 'Zone ' || z.zone_number), z.observation, true
  from pg_temp._lz z join app.inspections i on i.source = p_source and i.legacy_id = z.inspection_id
  on conflict (id) do update set position = excluded.position, name = excluded.name, observation = excluded.observation;
  get diagnostics n_z = row_count;

  -- items: rebuild for the synced zones (one row per defect; Telegram photo kept as tg:<file_id>)
  delete from app.items t using pg_temp._lz z where t.zone_id = z.id;
  insert into app.items (id, inspection_id, zone_id, sev, "desc", photos, created_at, updated_at)
  select md5(p_source || z.id::text || coalesce(d->>'id', '') || o::text)::uuid,
         i.id, z.id,
         case lower(coalesce(d->>'severity', d->>'sev', ''))
              when 'critical' then 'Critical' when 'medium' then 'Medium' when 'major' then 'Medium'
              when 'minor' then 'Minor' when 'compliant' then 'Compliant' else '' end,
         coalesce(d->>'description', d->>'desc', ''),
         array_remove(array[
           case when coalesce(d->>'photo_path', '') <> '' then d->>'photo_path' end,
           case when coalesce(d->>'photo_file_id', '') <> '' then 'tg:' || (d->>'photo_file_id') end], null),
         coalesce(case when d->>'timestamp' ~ '^\d{4}-\d\d-\d\d' then (d->>'timestamp')::timestamptz end, z.updated_at), coalesce(case when d->>'timestamp' ~ '^\d{4}-\d\d-\d\d' then (d->>'timestamp')::timestamptz end, z.updated_at)
  from pg_temp._lz z
  join app.inspections i on i.source = p_source and i.legacy_id = z.inspection_id
  cross join lateral jsonb_array_elements(case jsonb_typeof(z.defects) when 'array' then z.defects
                                               when 'string' then coalesce((z.defects #>> '{}')::jsonb, '[]'::jsonb)
                                               else '[]'::jsonb end) with ordinality as e(d, o)
  where jsonb_typeof(d) = 'object';
  get diagnostics n_t = row_count;

  -- members
  insert into app.members (inspection_id, inspector_id, role, joined_at)
  select i.id, x.id, coalesce(m.role, 'inspector'), coalesce(m.joined_at, i.created_at)
  from pg_temp._lm m
  join app.inspections i on i.source = p_source and i.legacy_id = m.inspection_id
  join app.inspectors x on x.telegram_id = nullif(regexp_replace(m.user_id, '\D', '', 'g'), '')::bigint
  on conflict do nothing;

  insert into app.sync_state (source, last_run, last_ok, rows_insp, rows_zones, rows_items, note)
  values (p_source, now(), now(), n_i, n_z, n_t, null)
  on conflict (source) do update set last_run = now(), last_ok = now(), rows_insp = n_i, rows_zones = n_z, rows_items = n_t, note = null;
  return jsonb_build_object('source', p_source, 'inspections', n_i, 'zones', n_z, 'items', n_t);
end $$;

-- 4. main project: stage from public (only inspections changed since the last run, minus 1 day margin)
create or replace function app.sync_legacy_main(p_full boolean default false) returns jsonb
language plpgsql set search_path = '' as $$
declare since timestamptz;
begin
  select case when p_full then null else last_ok - interval '1 day' end into since from app.sync_state where source = 'legacy_main';
  drop table if exists pg_temp._li, pg_temp._lz, pg_temp._lm;
  create temp table _li on commit drop as
    select id, code, status, meta, created_by, created_at, updated_at from public.inspections
    where since is null or updated_at >= since
       or id in (select inspection_id from public.inspection_zones where updated_at >= since);
  create temp table _lz on commit drop as
    select id, inspection_id, zone_number, name, defects, observation, updated_at from public.inspection_zones
    where inspection_id in (select id from pg_temp._li);
  create temp table _lm on commit drop as
    select inspection_id, user_id, name, role, joined_at from public.inspection_members
    where inspection_id in (select id from pg_temp._li);
  return app._ingest('legacy_main');
end $$;

-- 5. mirror project via dblink. Needs a Vault secret named mirror_db_url
--    (session-pooler connection string of the mirror project). Skips quietly without it.
create extension if not exists dblink with schema extensions;

create or replace function app.sync_legacy_mirror(p_full boolean default false) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare conn text; since timestamptz; w text;
begin
  select decrypted_secret into conn from vault.decrypted_secrets where name = 'mirror_db_url' limit 1;
  if conn is null then
    insert into app.sync_state (source, last_run, note) values ('legacy_mirror', now(), 'waiting for Vault secret mirror_db_url')
    on conflict (source) do update set last_run = now(), note = 'waiting for Vault secret mirror_db_url';
    return jsonb_build_object('source', 'legacy_mirror', 'skipped', 'no vault secret mirror_db_url');
  end if;
  select case when p_full then null else last_ok - interval '1 day' end into since from app.sync_state where source = 'legacy_mirror';
  drop table if exists pg_temp._li, pg_temp._lz, pg_temp._lm;
  w := case when since is null then 'true'
            else format('i.updated_at >= %L or i.id in (select inspection_id from inspection_zones where updated_at >= %L)', since, since) end;
  create temp table _li on commit drop as
    select * from extensions.dblink(conn, 'select i.id, i.code, i.status, i.meta, i.created_by, i.created_at, i.updated_at from public.inspections i where ' || w)
      as t(id uuid, code text, status text, meta jsonb, created_by text, created_at timestamptz, updated_at timestamptz);
  create temp table _lz on commit drop as
    select * from extensions.dblink(conn, 'select z.id, z.inspection_id, z.zone_number, z.name, z.defects, z.observation, z.updated_at from public.inspection_zones z join public.inspections i on i.id = z.inspection_id where ' || w)
      as t(id uuid, inspection_id uuid, zone_number int, name text, defects jsonb, observation text, updated_at timestamptz);
  create temp table _lm on commit drop as
    select * from extensions.dblink(conn, 'select m.inspection_id, m.user_id, m.name, m.role, m.joined_at from public.inspection_members m join public.inspections i on i.id = m.inspection_id where ' || w)
      as t(inspection_id uuid, user_id text, name text, role text, joined_at timestamptz);
  return app._ingest('legacy_mirror');
exception when others then
  insert into app.sync_state (source, last_run, note) values ('legacy_mirror', now(), 'error: ' || sqlerrm)
  on conflict (source) do update set last_run = now(), note = 'error: ' || sqlerrm;
  return jsonb_build_object('source', 'legacy_mirror', 'error', sqlerrm);
end $$;

revoke all on function app._ingest(text), app.sync_legacy_main(boolean), app.sync_legacy_mirror(boolean) from public, anon, authenticated;

-- 6. nightly at 23:00 UTC = 03:00 Dubai (no reports are built at that hour)
create extension if not exists pg_cron;
select cron.schedule('app-sync-legacy', '0 23 * * *', $$select app.sync_legacy_main(); select app.sync_legacy_mirror();$$);
