-- A deal counts in the month it was paid (owner switches "paid"). Earlier paid deals: their creation date until set by hand.
alter table app.crm_objects add column if not exists paid_at timestamptz;
update app.crm_objects set paid_at = created_at where paid and paid_at is null;
