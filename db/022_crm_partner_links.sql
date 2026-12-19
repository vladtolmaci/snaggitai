-- Partners open the CRM only through a personal link (no Telegram). Sheet months: gross now includes top-ups,
-- and top-ups become an ordinary expense (net profit is unchanged).
alter table app.crm_partners add column if not exists access_hash text unique;
alter table app.crm_partners add column if not exists access_created_at timestamptz;
alter table app.crm_partners add column if not exists last_seen_at timestamptz;
update app.crm_history h set gross = h.gross + e.amount
from app.crm_expenses e where e.month = h.month and e.category = 'Top-ups' and h.gross is not null and h.month < '2027-01';
