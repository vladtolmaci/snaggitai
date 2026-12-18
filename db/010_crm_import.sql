-- CRM: projects imported from Trello (details may be missing until filled in), Google Drive folder link
alter table app.crm_objects alter column area drop not null;
alter table app.crm_objects add column if not exists drive_url text;
alter table app.crm_objects add column if not exists trello_url text;
create unique index if not exists crm_objects_trello on app.crm_objects (trello_url) where trello_url is not null;
