-- a few partners (e.g. a club owner) also get their club % on deals they bring themselves: 15% + 10% = 25%
alter table app.crm_partners add column if not exists self_club boolean not null default false;
