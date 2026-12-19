-- CRM: owner can let the process go on without a document (it still shows as missing); partner invite links
alter table app.crm_docs add column if not exists waived boolean not null default false;
alter table app.crm_partners add column if not exists invite_hash text;
alter table app.crm_partners add column if not exists joined_at timestamptz;
