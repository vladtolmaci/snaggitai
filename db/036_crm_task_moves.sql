-- why a task was pushed to a later day (a move without a reason is refused by the API)
alter table app.crm_tasks add column if not exists moved int not null default 0;
alter table app.crm_tasks add column if not exists move_reason text;
