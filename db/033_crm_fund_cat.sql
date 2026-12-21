-- what the amortization fund pays for: insurance, IDs/visas, licenses, end-of-service gratuity
alter table app.crm_fund_spend add column if not exists category text not null default 'Other';
update app.crm_fund_spend set what='From the sheet (not itemised)' where what='Equipment (from the sheet)';
