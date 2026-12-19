-- CRM: one partner can be both a broker (own clients) and a club (2nd level for other brokers); fixed per-deal payouts
alter table app.crm_partners add column if not exists club_pct numeric not null default 0 check (club_pct >= 0 and club_pct <= 100);
update app.crm_partners set club_pct = pct, pct = 0, kind = 'agent' where kind = 'community';
alter table app.crm_objects add column if not exists custom_commission numeric check (custom_commission >= 0);
alter table app.crm_commissions add column if not exists custom boolean not null default false;
