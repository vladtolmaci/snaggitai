-- CRM: who inspects, re-inspection date, link to Snaggit AI inspections
alter table app.crm_objects add column if not exists inspector_id uuid references app.inspectors(id);
alter table app.crm_objects add column if not exists reinspection_date date;
create index if not exists inspections_crm on app.inspections ((meta->>'crm'));
