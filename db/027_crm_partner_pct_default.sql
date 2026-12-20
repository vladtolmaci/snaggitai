-- new partners start at the standard 15% on their own clients
alter table app.crm_partners alter column pct set default 15;
