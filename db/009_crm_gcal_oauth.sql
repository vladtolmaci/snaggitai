-- CRM ↔ Google Calendar via the owner's Google sign-in ("Connect Google Calendar"): refresh token + chosen calendar
alter table app.crm_gcal_state add column if not exists refresh_token text;
alter table app.crm_gcal_state add column if not exists calendar_id text;
alter table app.crm_gcal_state add column if not exists calendar_name text;
alter table app.crm_gcal_state add column if not exists account text;
