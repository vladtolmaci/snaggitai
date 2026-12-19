-- Access requests: a declined person who already has history can't be deleted, so they are hidden instead
alter table app.inspectors add column if not exists declined boolean not null default false;
