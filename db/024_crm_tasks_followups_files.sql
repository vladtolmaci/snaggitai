-- Developer follow-ups become tasks (with a result when done); comments can carry files.
alter table app.crm_events add column if not exists files jsonb not null default '[]'::jsonb;
alter table app.crm_tasks add column if not exists kind text not null default 'task';
alter table app.crm_tasks drop constraint if exists crm_tasks_kind_check;
alter table app.crm_tasks add constraint crm_tasks_kind_check check (kind in ('task','followup'));
alter table app.crm_tasks add column if not exists result text;
alter table app.crm_tasks add column if not exists channel text;
alter table app.crm_tasks add column if not exists done_by uuid references app.inspectors(id);
insert into app.crm_tasks (object_id, title, due, assignee_id, kind)
select o.id, 'Developer follow-up', o.next_followup, o.owner_id, 'followup' from app.crm_objects o
where o.status='active' and o.next_followup is not null
  and not exists (select 1 from app.crm_tasks t where t.object_id=o.id and t.kind='followup' and t.done_at is null);
