-- CRM: when a visit ends (from the calendar event); the report is only expected after that
alter table app.crm_objects add column if not exists inspection_end text check (inspection_end ~ '^\d{2}:\d{2}$');
alter table app.crm_objects add column if not exists reinspection_end text check (reinspection_end ~ '^\d{2}:\d{2}$');
