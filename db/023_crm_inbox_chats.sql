-- Telegram groups where the bot files documents (turned on by the owner with /inbox in the group)
create table if not exists app.crm_inbox_chats (chat_id bigint primary key, title text, added_at timestamptz default now());
alter table app.crm_inbox_chats enable row level security;
