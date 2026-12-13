-- access approval, report dedupe + crash recovery
alter table app.inspectors add column if not exists approved boolean not null default true;  -- rows from the old-bot sync are trusted; new app sign-ups are inserted with false
update app.inspectors set approved = true;                       -- everyone known today (old-bot inspectors + current users)
alter table app.reports add column if not exists started_at timestamptz;
-- keep only one open report per inspection, then forbid duplicates
update app.reports r set status='failed', error='duplicate', finished_at=now()
 where status in ('queued','running') and exists (select 1 from app.reports o where o.inspection_id=r.inspection_id
   and o.status in ('queued','running') and (o.created_at, o.id) < (r.created_at, r.id));
create unique index if not exists reports_one_open on app.reports (inspection_id) where status in ('queued','running');
