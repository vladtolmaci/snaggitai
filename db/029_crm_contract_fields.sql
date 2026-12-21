-- details only the client agreement needs (passport, Emirates ID, address, Oqood, developer's legal name…).
-- Personal data: shown to owner/admin only, never logged.
alter table app.crm_objects add column if not exists contract jsonb not null default '{}'::jsonb;
