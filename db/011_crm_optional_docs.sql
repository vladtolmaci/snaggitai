-- CRM: optional handover items (power of attorney, chiller/AC) can be marked "not needed for this project"
alter table app.crm_docs add column if not exists na boolean not null default false;
