-- Snaggit AI v2 — indexes for dashboard stats (4.1 s -> 43 ms on 323 inspections / 50k items)
create index if not exists items_zone_idx on app.items (zone_id);
create index if not exists items_pending_idx on app.items (zone_id) where sev = '';
create index if not exists activity_insp_idx on app.activity (inspection_id);
