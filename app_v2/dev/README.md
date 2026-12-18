# Developing Snaggit AI (app_v2)

## Where things are
- `server.py` — FastAPI + asyncpg + python-telegram-bot in one process. Telegram initData auth, `app` schema in Postgres, photo storage via its own async HTTP/1.1 client, PDF queue (2 workers) using the legacy generator from `bot.py`, live report progress (in memory).
- `src/` — editable frontend sources. **Never edit `static/index.html` by hand**: run `python3 app_v2/build.py`.
  - `part1.html` head, CSS, helpers, sheets, keyboard/motion code
  - `chunk.js` legacy helpers (PDF code of the prototype)
  - `part3.html` views, zone templates, zone editor, tile sheet
  - `override.js` Mini App API layer (replaces the prototype's local storage), progress pill/sheet, boot
- `DESIGN.md` — design and interaction rules. Read before touching UI.
- `../db/*.sql` — `app` schema, legacy sync (dblink + pg_cron 03:00 Dubai), indexes, hardening.

## Build & check
```
python3 app_v2/build.py
python3 - <<'E'
import re;h=open('app_v2/static/index.html').read();open('/tmp/b.js','w').write(re.findall(r'<script>(.*?)</script>',h,re.S)[-1])
E
node --check /tmp/b.js
```

## UI tests (Playwright + Chrome), run from `dev/ui/`
`TEST_PHOTOS=<folder of jpgs> python3 t13.py` …
- `t10.py` mock API + static server (base for t13/t15/t16/t17)
- `t13` overflow, zone arrows/drag/rename, chips, clear ×
- `t15` Enter-to-next, bars hidden while typing, smooth close
- `t16` first drag animates, single-motion severity scroll, one-motion close
- `t17` Telegram-iOS keyboard simulation (overlay first, late resize) — must show 1 motion, 0 at resize
- `t14` full audit against the real server (needs `dev/stress` stack)
- `t18` PDF progress pill/sheet + Telegram progress messages (real server stack)

## Local real-server stack (`dev/stress/`)
Postgres 16 on a unix socket (port 5544, db `snag`) with `db/001,003,004` applied, then:
- `python3 -m uvicorn fake_storage:app --port 8899` — Supabase Storage stand-in that fails 15% of requests
- `python3 run_server.py` — real `server.py` with fake Telegram + stub PDF generator (`bot.py` here), port 8811
- `python3 load.py` — N inspectors in parallel (same and different units), prints p50/p95 per endpoint
- `python3 edge.py` — permissions and race cases

## Deploy
Push to branch `app-v2` → Railway service builds `app_v2/Dockerfile` and deploys. During the overlap Telegram logs `Conflict: terminated by other getUpdates` for ~30 s — normal.
Don't deploy while a PDF is building (progress is in memory; a killed build is re-queued after 10 min).

## Rules carried over from the legacy bot (don't break)
`sev`/`desc` keys, `clean_unicode`/`trunc`, severity whitelist, HTML-escape error texts, `send_document` with timeout + 3 retries, PDF ≥ 48 MB split ≤ 42 MB, report uploads only to `inspection-reports`, never `json.dumps` before Supabase JSONB, don't touch the bots' tables while reports generate.
