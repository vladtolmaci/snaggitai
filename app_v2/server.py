"""
Snaggit AI v2 — Telegram Mini App backend + PDF worker (test bot @snaggit_report_appbot).

One process:
  * FastAPI  — serves the Mini App (static/index.html) and the JSON API on schema "app"
  * PTB bot  — /start replies with an "Open app" button
  * worker   — takes queued reports, builds the PDF with the SAME generator as the production bot
               (bot._build_pdf + bot.generate_ai_texts), uploads to Storage, sends to every member.

Env: BOT_TOKEN, DATABASE_URL (Postgres session-pooler URI of the main project), SUPABASE_URL,
     SUPABASE_KEY (service_role), ANTHROPIC_KEY, WEBAPP_URL (public https URL of this service),
     MANAGER_IDS (comma-separated Telegram ids with manager rights), PORT.
Regression rules kept: sev/desc keys, clean_unicode/trunc, no json.dumps before JSONB,
send_document timeout + 3 retries, PDF >= 48 MB split into <= 42 MB parts, uploads only to inspection-reports.
"""
import asyncio, concurrent.futures, hashlib, unicodedata, hmac, json, logging, os, random, re, sys, tempfile, time, uuid
from datetime import datetime, timezone, date
from urllib.parse import parse_qsl

import asyncpg
from fastapi import FastAPI, Request, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo, MenuButtonWebApp
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes

sys.path.insert(0, os.environ.get("ASSETS_DIR", "/app"))
import bot as legacy  # reuse: generate_ai_texts, _build_pdf, split_pdf_by_size, upload_pdf_to_storage, trunc, clean_unicode

log = logging.getLogger("app_v2")
logging.getLogger("httpx").setLevel(logging.WARNING)  # httpx logs full URLs, which contain the bot token
BOT_TOKEN   = os.environ["BOT_TOKEN"]
DB_URL      = os.environ["DATABASE_URL"]
WEBAPP_URL  = os.environ.get("WEBAPP_URL", "")
MANAGERS    = {int(x) for x in os.environ.get("MANAGER_IDS", "").replace(" ", "").split(",") if x}
PHOTOS_BKT  = os.environ.get("PHOTOS_BUCKET", "inspection-photos")
LEGACY_TOKENS = [t.strip() for t in os.environ.get("LEGACY_BOT_TOKENS", "").split(",") if t.strip()]  # old bots: their Telegram file ids
STATIC      = os.path.join(os.path.dirname(__file__), "static")
SEV         = ("Critical", "Medium", "Minor", "Compliant")
IDLE_MS     = 10_000
REPORT_WORKERS = int(os.environ.get("REPORT_WORKERS", "2"))
DAY = "(now() at time zone 'Asia/Dubai')::date"  # inspectors' calendar day, not UTC

app = FastAPI()
pool: asyncpg.Pool | None = None
tg = None  # telegram Application


# ─────────────────────────────── auth (Telegram initData) ───────────────────────────────
def verify_init_data(raw: str) -> dict:
    data = dict(parse_qsl(raw, keep_blank_values=True))
    got = data.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    if not got or not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), got):
        raise HTTPException(401, "bad init data")
    if time.time() - int(data.get("auth_date", "0")) > 7 * 86400:
        raise HTTPException(401, "init data expired")
    return json.loads(data.get("user", "{}"))


_me_cache: dict = {}  # telegram id -> (row, expires): no DB write on every 5-second poll


async def me(req: Request, need_approved: bool = True) -> dict:
    u = verify_init_data(req.headers.get("x-init-data", ""))
    hit = _me_cache.get(int(u["id"]))
    if hit and hit[1] > time.time():
        row = hit[0]
    else:
        row = await _me_db(u)
        _me_cache[int(u["id"])] = (row, time.time() + 60)
    if need_approved and not row["approved"]:
        raise HTTPException(403, "Access pending: ask your manager to approve you in Snaggit AI → Inspectors.")
    return row


async def _me_db(u: dict) -> dict:
    name = legacy.clean_unicode(" ".join(x for x in (u.get("first_name"), u.get("last_name")) if x).strip() or u.get("username") or str(u["id"]))[:60]
    role = "manager" if int(u["id"]) in MANAGERS else "inspector"
    row = await pool.fetchrow(
        """insert into app.inspectors (telegram_id, name, role, approved) values ($1,$2,$3,$4)
           on conflict (telegram_id) do update set role = case when excluded.role='manager' then 'manager' else app.inspectors.role end,
                                                  approved = app.inspectors.approved or excluded.approved
           returning id, telegram_id, name, role, approved""", int(u["id"]), name, role, role == "manager")
    return dict(row)


def shown_name(name, tg_id=None):
    """Telegram names can be invisible characters only (e.g. U+3164): show something a person can recognise."""
    n = (name or "").strip()
    seen = "".join(ch for ch in n if ch not in "\u3164\u115f\u1160\uffa0\u2800" and unicodedata.category(ch) not in ("Cf", "Zs", "Cc"))
    return n if re.search(r"\w", seen) else (f"Telegram user {tg_id}" if tg_id else "No name")


def need_manager(u):
    if u["role"] != "manager":
        raise HTTPException(403, "managers only")


async def app_insp(iid, c=None):
    """Old-bot inspections are read-only (the nightly sync owns them)."""
    r = await (c or pool).fetchrow("select source, created_by from app.inspections where id=$1", iid)
    if not r:
        raise HTTPException(404, "inspection not found")
    if r["source"] != "app":
        raise HTTPException(409, "old-bot inspections are read-only")
    return r


def clean(s, n=1000):
    return legacy.clean_unicode(str(s or "")).strip()[:n]


def code6():
    return "".join(random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))


def ms(ts):
    return int(ts.timestamp() * 1000) if ts else None


# ─────────────────────────────── storage helpers ───────────────────────────────
def sb():
    return legacy._sb()


# Photos go through our own async HTTP/1.1 client. The SDK client is one shared HTTP/2 connection used from many threads:
# when the storage edge drops it, every photo in flight fails at once ("Broken pipe" / "Connection reset by peer").
import httpx
_SUPA = os.environ.get("SUPABASE_URL", "").rstrip("/")
_SKEY = os.environ.get("SUPABASE_KEY", "")
_http: httpx.AsyncClient | None = None


def http() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(http2=False, timeout=httpx.Timeout(60, connect=10),
                                  limits=httpx.Limits(max_connections=24, max_keepalive_connections=12, keepalive_expiry=8),
                                  headers={"Authorization": f"Bearer {_SKEY}", "apikey": _SKEY})
    return _http


async def storage_call(method: str, url: str, tries: int = 5, **kw) -> httpx.Response:
    for attempt in range(tries):
        try:
            r = await http().request(method, f"{_SUPA}/storage/v1/{url}", **kw)
            if r.status_code < 500 and r.status_code not in (408, 429):
                return r
            err = f"HTTP {r.status_code} {r.text[:120]}"
        except httpx.TransportError as e:   # broken/stale connection: httpx drops it, next try opens a fresh one
            err = repr(e)
        if attempt == tries - 1:
            raise RuntimeError(err)
        log.warning(f"storage {method} retry {attempt + 1}: {err}")
        await asyncio.sleep(min(0.4 * 2 ** attempt, 4) + random.random() * 0.3)


async def put_photo(path: str, raw: bytes):
    r = await storage_call("POST", f"object/{PHOTOS_BKT}/{path}", content=raw,
                           headers={"content-type": "image/jpeg", "x-upsert": "true", "cache-control": "max-age=31536000"})
    if r.status_code >= 300:
        raise RuntimeError(f"upload HTTP {r.status_code} {r.text[:120]}")


async def remove_photos(paths: list[str]):
    for k in range(0, len(paths), 500):
        await storage_call("DELETE", f"object/{PHOTOS_BKT}", json={"prefixes": paths[k:k + 500]})


_url_cache: dict = {}  # path -> (url, expires_at): stable URLs so phones keep photos in their cache


async def signed_urls(paths: list[str]) -> dict:
    paths = list(dict.fromkeys(p for p in paths if p and not p.startswith("tg:")))
    now = time.time()
    need = [p for p in paths if p not in _url_cache or _url_cache[p][1] < now + 600]
    if need:
        try:
            for k in range(0, len(need), 200):
                r = await storage_call("POST", f"object/sign/{PHOTOS_BKT}", json={"expiresIn": 86400, "paths": need[k:k + 200]})
                for x in (r.json() if r.status_code < 300 else []):
                    u = x.get("signedURL") or x.get("signedUrl")
                    if u and x.get("path") and not x.get("error"):
                        _url_cache[x["path"]] = (u if u.startswith("http") else f"{_SUPA}/storage/v1{u}", now + 86400)
        except Exception as e:
            log.warning(f"signed urls failed: {e!r}")
    return {p: _url_cache[p][0] for p in paths if p in _url_cache}


def thumb_path(p: str) -> str:
    return p.rsplit("/", 1)[0] + "/t.jpg" if p.startswith("app/") else p


# ─────────────────────────────── serialisation ───────────────────────────────
async def insp_rows(where: str, *args, me_id=None):
    rows = await pool.fetch(f"""
        select i.*, s.defects, s.critical, s.medium, s.minor, s.compliant, s.to_review, s.photos, s.zones_done, s.active_ms,
               (select coalesce(json_agg(json_build_object('id', replace(z.id::text, '-', ''), 'name', z.name) order by z.position), '[]') from app.zones z where z.inspection_id = i.id) zones,
               (select coalesce(json_agg(x.name order by m.joined_at), '[]') from app.members m join app.inspectors x on x.id = m.inspector_id where m.inspection_id = i.id) members
        from app.inspections i
        cross join lateral (
            select count(*) filter (where t.sev in ('Critical','Medium','Minor')) defects,
                   count(*) filter (where t.sev = 'Critical') critical, count(*) filter (where t.sev = 'Medium') medium,
                   count(*) filter (where t.sev = 'Minor') minor, count(*) filter (where t.sev = 'Compliant') compliant,
                   count(*) filter (where t.sev = '') to_review, coalesce(sum(cardinality(t.photos)), 0) photos,
                   (select count(*) from app.zones z where z.inspection_id = i.id
                      and exists (select 1 from app.items x where x.zone_id = z.id)
                      and not exists (select 1 from app.items x where x.zone_id = z.id and x.sev = '')) zones_done,
                   (select coalesce(sum(a.ms), 0) from app.activity a where a.inspection_id = i.id) active_ms
            from app.items t where t.inspection_id = i.id) s
        where {where} order by i.updated_at desc limit 1000""", *args)
    out = []
    for r in rows:
        out.append({
            "id": r["id"].hex, "code": r["code"], "status": r["status"], "kind": r["kind"], "parent": r["parent_code"],
            "source": r["source"], "meta": dict(r["meta"]) if not isinstance(r["meta"], str) else json.loads(r["meta"]),
            "zones": json.loads(r["zones"]) if isinstance(r["zones"], str) else r["zones"],
            "members": json.loads(r["members"]) if isinstance(r["members"], str) else r["members"],
            "created": ms(r["created_at"]), "updated": ms(r["updated_at"]), "doneAt": ms(r["done_at"]),
            "n": r["defects"], "c": {"Critical": r["critical"], "Medium": r["medium"], "Minor": r["minor"], "Compliant": r["compliant"]},
            "u": r["to_review"], "zf": r["zones_done"], "ph": r["photos"], "activeMs": r["active_ms"], "tpl": r["template"],
            "rep": PROG[r["id"].hex].public() if r["id"].hex in PROG else None,
        })
    return out


async def activity_rows(where: str, *args):
    rows = await pool.fetch(f"""select a.inspection_id, x.name, a.day, a.ms, a.last_at from app.activity a
                                join app.inspectors x on x.id = a.inspector_id where {where}""", *args)
    acc = {}
    for r in rows:
        k = f"{r['inspection_id'].hex}-{r['name']}"
        t = acc.setdefault(k, {"id": k, "insp": r["inspection_id"].hex, "name": r["name"], "ms": 0, "last": 0, "days": {}})
        t["ms"] += r["ms"]; t["days"][r["day"].isoformat()] = t["days"].get(r["day"].isoformat(), 0) + r["ms"]
        t["last"] = max(t["last"], ms(r["last_at"]) or 0)
    return list(acc.values())


# ─────────────────────────────── old-bot photos (Telegram file ids) ───────────────────────────────
_tg_cache: dict = {}


def tg_sig(fid: str) -> str:
    return hmac.new(BOT_TOKEN.encode(), fid.encode(), hashlib.sha256).hexdigest()[:20]


async def fetch_tg_file(fid: str) -> bytes | None:
    if fid in _tg_cache:
        return _tg_cache[fid]
    import httpx
    async with httpx.AsyncClient(timeout=30) as h:
        for tok in LEGACY_TOKENS:  # a file id only works with the bot that received it
            try:
                r = await h.get(f"https://api.telegram.org/bot{tok}/getFile", params={"file_id": fid})
                j = r.json()
                if not j.get("ok"):
                    continue
                f = await h.get(f"https://api.telegram.org/file/bot{tok}/{j['result']['file_path']}")
                if f.status_code == 200:
                    if len(_tg_cache) > 300:
                        _tg_cache.pop(next(iter(_tg_cache)))
                    _tg_cache[fid] = f.content
                    return f.content
            except Exception as e:
                log.warning(f"tg file fetch failed: {type(e).__name__}")
    return None


@app.get("/api/tgphoto/{fid}")
async def tg_photo(fid: str, s: str = ""):
    if not hmac.compare_digest(tg_sig(fid), s):
        raise HTTPException(403)
    raw = await fetch_tg_file(fid)
    if not raw:
        raise HTTPException(404)
    from fastapi.responses import Response
    return Response(raw, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


# ─────────────────────────────── API ───────────────────────────────
@app.get("/api/state")
async def state(req: Request, all: int = 0):
    u = await me(req)
    insp = await insp_rows("true" if all else "i.source = 'app'")
    act = await activity_rows("a.inspection_id in (select id from app.inspections where source='app')")
    pend = []
    if u["role"] == "manager":
        pend = [{"id": r["id"].hex, "name": shown_name(r["name"], r["telegram_id"]), "since": ms(r["created_at"])} for r in
                await pool.fetch("""select x.id, x.name, x.telegram_id, x.created_at from app.inspectors x where not approved and not declined
                                    and not exists (select 1 from app.crm_partners p where p.user_id=x.id)  -- CRM partners aren't inspectors
                                    order by created_at desc limit 50""")]
    return {"me": {"name": u["name"], "role": u["role"]}, "insp": insp, "time": act, "pending": pend, "now": int(time.time() * 1000)}


@app.post("/api/inspectors/{xid}/approve")
async def approve(xid: uuid.UUID, req: Request):
    u = await me(req); need_manager(u); b = await req.json()
    if b.get("ok"):
        await pool.execute("update app.inspectors set approved=true, declined=false where id=$1", xid)
    else:  # people with inspection history can't be deleted: hide the request instead
        n = await pool.execute("delete from app.inspectors x where id=$1 and not approved and not exists (select 1 from app.members m where m.inspector_id=x.id)", xid)
        if n.endswith(" 0"):
            await pool.execute("update app.inspectors set declined=true where id=$1 and not approved", xid)
    _me_cache.clear()
    return {"ok": True}


@app.get("/api/inspections/{iid}")
async def get_insp(iid: uuid.UUID, req: Request):
    await me(req)
    rows = await insp_rows("i.id = $1", iid)
    if not rows:
        raise HTTPException(404, "not found")
    items = await pool.fetch("""select t.*, x.name by_name from app.items t left join app.inspectors x on x.id = t.created_by
                                where t.inspection_id = $1 order by t.created_at""", iid)
    urls = await signed_urls([q for r in items for p in r["photos"] for q in (p, thumb_path(p))])
    defs = [{"id": r["id"].hex, "insp": iid.hex, "zone": r["zone_id"].hex, "sev": r["sev"], "desc": r["desc"],
             "photos": [{"d": urls.get(p), "t": urls.get(thumb_path(p)) or urls.get(p), "path": p} for p in r["photos"] if urls.get(p)]
                       + [{"d": f"/api/tgphoto/{p[3:]}?s={tg_sig(p[3:])}", "t": f"/api/tgphoto/{p[3:]}?s={tg_sig(p[3:])}", "path": p} for p in r["photos"] if p.startswith("tg:") and LEGACY_TOKENS],
             "by": r["by_name"] or "",
             "ts": ms(r["created_at"])} for r in items]
    return {"insp": rows[0], "defs": defs, "time": await activity_rows("a.inspection_id = $1", iid)}


@app.post("/api/inspections")
async def create_insp(req: Request):
    u = await me(req); b = await req.json()
    meta = {k: clean(v, 200) for k, v in (b.get("meta") or {}).items() if clean(v, 200)}
    if not meta.get("project") or not meta.get("unit"):
        raise HTTPException(400, "project and unit are required")
    zones = [clean(z.get("name") if isinstance(z, dict) else z, 80) for z in (b.get("zones") or [])]
    zones = [z for z in zones if z]
    if not zones:
        raise HTTPException(400, "add at least one zone")
    async with pool.acquire() as c, c.transaction():
        for _ in range(10):
            code = code6()
            if not await c.fetchval("select 1 from app.inspections where code=$1", code):
                break
        kind = "desnag" if b.get("kind") == "desnag" else "snag"
        iid = await c.fetchval("""insert into app.inspections (code, kind, parent_code, template, meta, created_by)
                                  values ($1,$2,$3,$4,$5,$6) returning id""",
                               code, kind, clean(b.get("parent"), 20) or None, clean(b.get("tpl"), 20) or None, meta, u["id"])
        await c.executemany("insert into app.zones (inspection_id, position, name) values ($1,$2,$3)",
                            [(iid, k + 1, n) for k, n in enumerate(zones)])
        await c.execute("insert into app.members (inspection_id, inspector_id, role) values ($1,$2,'lead')", iid, u["id"])
    await _crm.on_inspection_created(iid, meta, kind, code, u["id"])
    return {"id": iid.hex, "code": code}


@app.patch("/api/inspections/{iid}")
async def patch_insp(iid: uuid.UUID, req: Request):
    await me(req); b = await req.json()
    await app_insp(iid)
    async with pool.acquire() as c, c.transaction():
        if "meta" in b:
            meta = {k: clean(v, 200) for k, v in (b["meta"] or {}).items() if clean(v, 200)}
            await c.execute("update app.inspections set meta=$2, updated_at=now() where id=$1", iid, meta)
        if "status" in b and b["status"] in ("active", "stopped", "complete"):
            await c.execute("""update app.inspections set status=$2, updated_at=now(),
                               done_at = case when $2='complete' then coalesce(done_at, now()) when $2='active' then null else done_at end,
                               stopped_at = case when $2='stopped' then now() else null end where id=$1""", iid, b["status"])
        if "zones" in b:
            want = [(z.get("id"), clean(z.get("name"), 80)) for z in b["zones"] if clean(z.get("name"), 80)]
            have = {r["id"].hex for r in await c.fetch("select id from app.zones where inspection_id=$1", iid)}
            keep = {zid for zid, _ in want if zid in have}
            gone = have - keep
            if gone and await c.fetchval("select count(*) from app.items where zone_id = any($1::uuid[])", list(gone)):
                raise HTTPException(409, "a zone with items cannot be removed")
            if gone:
                await c.execute("delete from app.zones where id = any($1::uuid[])", list(gone))
            for pos, (zid, name) in enumerate(want, 1):
                if zid in have:
                    await c.execute("update app.zones set position=$2, name=$3 where id=$1", uuid.UUID(zid), pos, name)
                else:
                    await c.execute("insert into app.zones (inspection_id, position, name) values ($1,$2,$3)", iid, pos, name)
            await c.execute("update app.inspections set updated_at=now() where id=$1", iid)
    if b.get("status") == "complete":
        await _crm.on_inspection_status(iid, "complete", (await me(req))["id"])
    return {"ok": True}


@app.delete("/api/inspections/{iid}")
async def delete_insp(iid: uuid.UUID, req: Request):
    u = await me(req)
    r = await app_insp(iid)
    if u["role"] != "manager" and r["created_by"] != u["id"]:
        raise HTTPException(403, "only the inspector who started it or a manager can delete it")
    paths = [p for r in await pool.fetch("select photos from app.items where inspection_id=$1", iid) for p in r["photos"] if not p.startswith("tg:")]
    await pool.execute("delete from app.inspections where id=$1 and source='app'", iid)
    if paths:
        try:
            await remove_photos(paths)
        except Exception as e:
            log.warning(f"photo cleanup failed: {e!r}")
    return {"ok": True}


@app.post("/api/join")
async def join(req: Request):
    u = await me(req); b = await req.json()
    r = await pool.fetchrow("select id, status from app.inspections where code=$1 and source='app'", clean(b.get("code"), 6).upper())
    if not r:
        raise HTTPException(404, "code not found")
    if r["status"] != "active":
        raise HTTPException(409, "inspection is " + r["status"])
    await pool.execute("insert into app.members (inspection_id, inspector_id) values ($1,$2) on conflict do nothing", r["id"], u["id"])
    return {"id": r["id"].hex}


@app.post("/api/inspections/{iid}/photos")
async def add_photos(iid: uuid.UUID, req: Request, zone_id: str = Form(...), files: list[UploadFile] = File(...),
                     thumbs: list[UploadFile] = File(default=[])):
    u = await me(req)
    zid = uuid.UUID(zone_id)
    await app_insp(iid)
    if not await pool.fetchval("select 1 from app.zones where id=$1 and inspection_id=$2", zid, iid):
        raise HTTPException(409, "this zone was removed — reopen the inspection")
    raws = [await f.read() for f in files]
    traws = [await f.read() for f in thumbs]
    base = time.time()

    async def one(k, raw):
        if not raw or len(raw) > 5 * 1024 * 1024:
            return None
        item_id = uuid.uuid4()
        path = f"app/{iid.hex}/{item_id.hex}/1.jpg"
        try:
            await put_photo(path, raw)
        except Exception as e:
            log.warning(f"photo upload failed after retries: {e}")
            return None
        if k < len(traws) and traws[k]:
            try:
                await put_photo(thumb_path(path), traws[k])
            except Exception as e:
                log.warning(f"thumb upload failed: {e}")  # tile falls back to the full photo
        try:
            await pool.execute("""insert into app.items (id, inspection_id, zone_id, sev, "desc", photos, created_by, created_at)
                                  values ($1,$2,$3,'','',$4,$5, to_timestamp($6))""", item_id, iid, zid, [path], u["id"], base + k / 1000)
        except asyncpg.ForeignKeyViolationError:  # zone or inspection deleted meanwhile
            await remove_photos([path, thumb_path(path)])
            return "gone"
        return item_id.hex

    out = await asyncio.gather(*(one(k, r) for k, r in enumerate(raws)))
    if "gone" in out:
        raise HTTPException(409, "the zone or inspection was removed while uploading")
    ok = [x for x in out if x]
    return {"items": ok, "failed": len(raws) - len(ok)}


@app.post("/api/inspections/{iid}/items")
async def add_blank(iid: uuid.UUID, req: Request):
    u = await me(req); b = await req.json()
    await app_insp(iid)
    try:
        item_id = uuid.UUID(b.get("id") or "")
    except ValueError:
        item_id = uuid.uuid4()
    await pool.execute("""insert into app.items (id, inspection_id, zone_id, created_by) values ($1,$2,$3,$4)
                          on conflict (id) do nothing""", item_id, iid, uuid.UUID(b["zone_id"]), u["id"])
    return {"id": item_id.hex}


@app.patch("/api/items/{item_id}")
async def patch_item(item_id: uuid.UUID, req: Request):
    await me(req); b = await req.json()
    sev = b.get("sev") if b.get("sev") in SEV else None  # whitelist (regression rule 10)
    if sev is None:
        raise HTTPException(400, "bad status")
    n = await pool.execute("""update app.items t set sev=$2, "desc"=$3, updated_at=now() from app.inspections i
                              where t.id=$1 and i.id=t.inspection_id and i.source='app'""", item_id, sev, clean(b.get("desc"), 1000))
    if n.endswith(" 0"):
        raise HTTPException(409, "item not found or read-only")
    return {"ok": True}


@app.delete("/api/items/{item_id}")
async def delete_item(item_id: uuid.UUID, req: Request):
    await me(req)
    r = await pool.fetchrow("""delete from app.items t using app.inspections i where t.id=$1 and i.id=t.inspection_id and i.source='app'
                               returning t.photos""", item_id)
    paths = [p for p in (r["photos"] if r else []) if not p.startswith("tg:")]
    if paths:
        try:
            await remove_photos(paths)
        except Exception:
            pass
    return {"ok": True}


@app.post("/api/activity")
async def activity(req: Request):
    u = await me(req); b = await req.json()
    iid = uuid.UUID(b["inspection_id"])
    # each action opens a 10 s window; overlapping windows merge; idle time is not counted
    await pool.execute(f"""
        insert into app.activity (inspection_id, inspector_id, day, ms, last_at) values ($1,$2,{DAY},0,now())
        on conflict (inspection_id, inspector_id, day) do update
           set ms = app.activity.ms + least(extract(epoch from now() - app.activity.last_at) * 1000, $3)::bigint,
               last_at = now()""", iid, u["id"], IDLE_MS)
    return {"ok": True}


@app.get("/api/desnag")
async def desnag(unit: str, req: Request):
    """Unit numbers repeat across buildings (e.g. 506 in 5 projects): one row per project+unit, latest inspection,
    exact unit match before substring; extra words narrow by project ("506 golf")."""
    await me(req)
    words = clean(unit, 80).lower().replace("#", " ").split()
    if not words:
        return {"hits": []}
    u = next((w for w in words if any(ch.isdigit() for ch in w)), words[0])
    proj = " ".join(w for w in words if w != u)
    rows = await pool.fetch("""
        with c as (select i.*, lower(ltrim(trim(i.meta->>'unit'), '#')) un, lower(trim(coalesce(i.meta->>'project', ''))) pr
                   from app.inspections i
                   where lower(i.meta->>'unit') like '%' || $1 || '%'
                     and ($2 = '' or lower(coalesce(i.meta->>'project', '')) like '%' || $2 || '%'))
        select distinct on (pr, un) c.id, c.code, c.source, c.status, c.meta, c.created_at, (un = $1) exact,
               count(*) over (partition by pr, un) n,
               (select coalesce(json_agg(z.name order by z.position), '[]') from app.zones z where z.inspection_id = c.id) zones
        from c order by pr, un, c.created_at desc""", u, proj)
    exact = [r for r in rows if r["exact"]]
    use = sorted(exact or rows, key=lambda r: r["created_at"], reverse=True)[:30]
    return {"unit": u, "project": proj, "hits": [{
        "code": r["code"], "src": {"app": "app", "legacy_main": "main", "legacy_mirror": "mirror"}[r["source"]],
        "meta": json.loads(r["meta"]) if isinstance(r["meta"], str) else dict(r["meta"]),
        "zones": json.loads(r["zones"]) if isinstance(r["zones"], str) else r["zones"],
        "date": r["created_at"].date().isoformat(), "status": r["status"], "count": r["n"]} for r in use]}


@app.post("/api/inspections/{iid}/report")
async def request_report(iid: uuid.UUID, req: Request):
    u = await me(req)
    new = await pool.fetchval("""insert into app.reports (inspection_id, requested_by) values ($1,$2)
                          on conflict (inspection_id) where status in ('queued','running') do nothing returning id""", iid, u["id"])
    pr = PROG.get(iid.hex)
    if new and not (pr and pr.state in ("queued", "running")):
        i = await pool.fetchrow("select meta from app.inspections where id=$1", iid)
        meta = dict(i["meta"]) if not isinstance(i["meta"], str) else json.loads(i["meta"])
        pr = Prog(iid, f"{meta.get('project', '?')} {meta.get('unit', '')}".strip(), u["name"])
        pr.total = await pool.fetchval("select count(*) from app.items where inspection_id=$1 and sev<>''", iid) or 0
        pr.recipients = await prog_recipients(iid)
        PROG[iid.hex] = pr
        asyncio.create_task(prog_push(pr, force=True))
        asyncio.create_task(prog_ticker(pr))
    pos = await pool.fetchval("select count(*) from app.reports where status in ('queued','running')")
    return {"queued": True, "position": pos, "rep": pr.public() if pr else None}


@app.get("/api/inspectors")
async def inspectors(req: Request):
    await me(req)
    return {"time": await activity_rows("true")}


from . import crm as _crm  # CRM routes must come before the static catch-all below
from . import inbox as _inbox
app.include_router(_crm.router)


@app.get("/")
async def index():
    return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})


@app.get("/{path:path}")
async def assets(path: str):
    full = os.path.normpath(os.path.join(STATIC, path))
    if not full.startswith(STATIC) or not os.path.isfile(full):
        raise HTTPException(404)
    return FileResponse(full)


# ─────────────────────────────── report progress (in memory; one process) ───────────────────────────────
import html as _html
STAGES = [("In queue", 0, 5), ("Preparing photos", 5, 55), ("Writing summary (AI)", 55, 75), ("Building PDF", 75, 92), ("Sending to team", 92, 100)]
PROG: dict = {}   # inspection hex -> Prog


class Prog:
    def __init__(self, iid: uuid.UUID, title: str, by: str):
        self.iid, self.title, self.by = iid, title, by
        self.state, self.k, self.t0, self.exp = "queued", 0, time.time(), 20.0
        self.n, self.total, self.parts, self.size = 0, 0, 0, 0
        self.msgs: dict = {}          # chat id -> telegram message id
        self.last_text, self.last_edit, self.started, self.ended = "", 0.0, time.time(), None
        self.recipients: list = []
        self.error = ""

    def stage(self, k: int, exp: float):
        self.k, self.t0, self.exp, self.state = k, time.time(), max(exp, 1.0), "running"

    def pct(self) -> int:
        if self.state == "done":
            return 100
        lo, hi = STAGES[self.k][1], STAGES[self.k][2]
        if self.k == 1 and self.total:
            f = self.n / self.total
        else:
            f = min(0.95, (time.time() - self.t0) / self.exp)
        return int(round(lo + (hi - lo) * f))

    def eta(self) -> int:
        if self.state in ("done", "failed"):
            return 0
        left = max(0.0, self.exp - (time.time() - self.t0))
        if self.k == 1 and self.total and self.n:
            left = (time.time() - self.t0) / self.n * (self.total - self.n)
        tot = self.total or 120
        exp = [10, 0.6 * tot, 60, 0.9 * tot, 20]          # rough seconds per stage
        later = exp[self.k + 1:]
        return int(left + sum(later))

    def public(self) -> dict:
        return {"state": self.state, "k": self.k, "pct": self.pct(), "n": self.n, "total": self.total, "eta": self.eta(),
                "by": self.by, "error": self.error[:200], "started": int(self.started * 1000),
                "ended": int(self.ended * 1000) if self.ended else None, "to": len(self.recipients), "size": self.size}

    def text(self) -> str:
        t = _html.escape(self.title)
        if self.state == "failed":
            return f"❌ <b>PDF failed</b>\n{t}\n{_html.escape(self.error[:200])}\nYour data is safe — tap Build PDF to retry."
        if self.state == "done":
            return f"✅ <b>PDF ready — sent below</b>\n{t} · started by {_html.escape(self.by)}\n<code>■■■■■■■■■■</code> 100%"
        p = self.pct(); n = p // 10
        lines = []
        for i, (name, _, _) in enumerate(STAGES):
            label = f"Photos {self.n}/{self.total}" if i == 1 and self.total else name
            mark = "✓" if i < self.k else ("›" if i == self.k else "·")
            lines.append(f"{mark} {label}" if i != self.k else f"{mark} <b>{label}</b>")
        mins = max(1, round(self.eta() / 60))
        return (f"⏳ <b>Building PDF…</b>\n{t} · started by {_html.escape(self.by)}\n<code>{'■' * n}{'□' * (10 - n)}</code> {p}%\n\n"
                + "\n".join(lines) + f"\n\nAbout {mins} min left · you can keep working")


async def prog_recipients(iid: uuid.UUID) -> list:
    rows = await pool.fetch("""select distinct x.telegram_id from app.members m join app.inspectors x on x.id=m.inspector_id
                               where m.inspection_id=$1 and x.telegram_id is not null""", iid)
    return list(dict.fromkeys([r["telegram_id"] for r in rows] + sorted(MANAGERS)))


async def prog_push(pr: Prog, force: bool = False):
    """One Telegram message per person, edited in place (throttled: Telegram limits edits)."""
    txt = pr.text()
    if not force and (txt == pr.last_text or time.time() - pr.last_edit < 4):
        return
    pr.last_text, pr.last_edit = txt, time.time()
    for chat in pr.recipients:
        try:
            if chat in pr.msgs:
                await tg.bot.edit_message_text(chat_id=chat, message_id=pr.msgs[chat], text=txt, parse_mode="HTML")
            else:
                m = await tg.bot.send_message(chat_id=chat, text=txt, parse_mode="HTML", disable_notification=False)
                pr.msgs[chat] = m.message_id
        except Exception as e:
            if "not modified" not in str(e).lower():
                log.warning(f"progress message to {chat}: {e!r}")


async def prog_ticker(pr: Prog):
    while pr.state in ("queued", "running"):
        await asyncio.sleep(5)
        await prog_push(pr)


# ─────────────────────────────── PDF worker ───────────────────────────────
def fmt_date(s: str) -> str:
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)$", s or "")
    return f"{m[3]}.{m[2]}.{m[1]}" if m else (s or datetime.now().strftime("%d.%m.%Y"))


async def build_and_send(rep):
    iid = rep["inspection_id"]
    i = await pool.fetchrow("select * from app.inspections where id=$1", iid)
    meta = dict(i["meta"]) if not isinstance(i["meta"], str) else json.loads(i["meta"])
    meta_bot = {**meta, "type": meta.get("ptype", ""), "date": fmt_date(meta.get("date", ""))}
    meta_bot.pop("ptype", None)
    for k in ("date", "unit", "project", "type", "client", "email", "reason", "inspector", "address",
              "developer", "area", "floor", "rooms", "furnished", "year"):  # generator expects every field
        meta_bot[k] = legacy.trunc(meta_bot.get(k) or "-", 120)
    zones = await pool.fetch("select * from app.zones where inspection_id=$1 order by position", iid)
    items = await pool.fetch("select * from app.items where inspection_id=$1 and sev <> '' order by created_at", iid)
    work = tempfile.mkdtemp(prefix=f"rep_{iid}_")
    pr = PROG.get(iid.hex)
    if not pr:   # queued before a restart: rebuild the progress card
        by = await pool.fetchval("select name from app.inspectors where id=$1", rep["requested_by"]) or "—"
        pr = Prog(iid, f"{meta.get('project', '?')} {meta.get('unit', '')}".strip(), by)
        pr.recipients = await prog_recipients(iid)
        PROG[iid.hex] = pr
        asyncio.create_task(prog_ticker(pr))
    pr.total, pr.n = len(items), 0
    pr.stage(1, 0.6 * max(1, len(items)))
    await prog_push(pr, force=True)
    sem = asyncio.Semaphore(8)   # 8 photos at a time instead of one by one

    async def fetch(t):
        async with sem:
            local = ""
            for p in t["photos"]:
                try:
                    if p.startswith("tg:"):
                        raw = await fetch_tg_file(p[3:])
                        if not raw:
                            continue
                    else:
                        rr = await storage_call("GET", f"object/authenticated/{PHOTOS_BKT}/{p}")
                        if rr.status_code >= 300:
                            raise RuntimeError(f"download HTTP {rr.status_code}")
                        raw = rr.content
                    local = os.path.join(work, f"{t['id']}.jpg")
                    with open(local, "wb") as fh:
                        fh.write(raw)
                    break
                except Exception as e:
                    log.warning(f"photo download failed {p}: {e!r}")
            pr.n += 1
            return t["id"], local

    local_of = dict(await asyncio.gather(*(fetch(t) for t in items)))
    zones_bot = []
    for k, z in enumerate(zones, 1):
        defects = [{"severity": t["sev"].lower(), "description": legacy.trunc(t["desc"], 100), "photo_path": local_of.get(t["id"], "")}
                   for t in items if t["zone_id"] == z["id"]]
        zones_bot.append({"zone_number": k, "name": z["name"], "type": "regular", "defects": defects})
    counts = {s: sum(1 for z in zones_bot for d in z["defects"] if d["severity"] == s) for s in ("critical", "medium", "minor", "compliant")}
    total = counts["critical"] + counts["medium"] + counts["minor"]
    pr.stage(2, 60); await prog_push(pr, force=True)
    ai = await legacy.generate_ai_texts(meta_bot, zones_bot)
    pr.stage(3, 0.9 * max(1, len(items))); await prog_push(pr, force=True)
    pdf = await legacy._build_pdf(meta_bot, zones_bot, counts, total, ai)
    size_mb = os.path.getsize(pdf) / 1048576
    parts = await asyncio.to_thread(legacy.split_pdf_by_size, pdf, max_bytes=42 * 1024 * 1024) if size_mb >= 48 else [pdf]
    urls = [await asyncio.to_thread(legacy.upload_pdf_to_storage, p, str(iid), f"{meta.get('unit', 'report')}_part{n}of{len(parts)}" if len(parts) > 1 else meta.get("unit", "report"))
            for n, p in enumerate(parts, 1)]
    pr.size = os.path.getsize(pdf)
    pr.recipients = await prog_recipients(iid)   # anyone who joined meanwhile, plus managers
    pr.stage(4, 12 * len(pr.recipients) * len(parts)); await prog_push(pr, force=True)
    members = [{"telegram_id": c} for c in pr.recipients]
    caption = (f"✅ <b>Inspection report</b>\n\n🏗 {legacy.trunc(meta.get('project', '?'), 60)} — Unit {legacy.trunc(meta.get('unit', '?'), 20)}\n"
               f"📊 {counts['critical']} critical | {counts['medium']} medium | {counts['minor']} minor | {counts['compliant']} compliant")
    for m in members:
        for n, p in enumerate(parts, 1):
            cap = caption + (f"\n\n📄 Part {n} of {len(parts)}" if len(parts) > 1 else "")
            for attempt in range(3):  # regression rule 9: timeout + 3 retries
                try:
                    with open(p, "rb") as fh:
                        await tg.bot.send_document(chat_id=m["telegram_id"], document=fh, filename=os.path.basename(p), caption=cap,
                                                   parse_mode="HTML", read_timeout=180, write_timeout=180, connect_timeout=30)
                    log.info(f"report {iid.hex[:8]}: part {n}/{len(parts)} sent to {m['telegram_id']}")
                    break
                except Exception as e:
                    log.warning(f"send part {n} to {m['telegram_id']} attempt {attempt + 1}: {e!r}")
                    await asyncio.sleep(2)
            else:
                if urls[n - 1]:
                    await tg.bot.send_message(chat_id=m["telegram_id"], text=f"📄 Part {n}/{len(parts)}: {urls[n - 1]}")
    return [u for u in urls if u]


async def worker():
    while True:
        try:
            rep = await pool.fetchrow("""update app.reports set status='running', started_at=now() where id = (
                                           select id from app.reports where status='queued' order by created_at for update skip locked limit 1)
                                         returning *""")
            if not rep:
                await asyncio.sleep(4)
                continue
            try:
                urls = await build_and_send(rep)
                await pool.execute("update app.reports set status='done', parts=$2, finished_at=now() where id=$1", rep["id"], urls)
                await _crm.on_report_done(rep["inspection_id"], urls, rep["requested_by"])
                pr = PROG.get(rep["inspection_id"].hex)
                if pr:
                    pr.state, pr.ended = "done", time.time()
                    await prog_push(pr, force=True)
            except Exception as e:
                log.error(f"report {rep['id']} failed: {e!r}", exc_info=True)
                pr = PROG.get(rep["inspection_id"].hex)
                if pr:
                    pr.state, pr.ended, pr.error = "failed", time.time(), str(e)
                    await prog_push(pr, force=True)
                await pool.execute("update app.reports set status='failed', error=$2, finished_at=now() where id=$1", rep["id"], str(e)[:500])
                req = await pool.fetchval("select x.telegram_id from app.inspectors x where x.id=$1", rep["requested_by"])
                if req and not pr:
                    msg = str(e).replace("<", "&lt;").replace(">", "&gt;")[:300]  # regression rule 8
                    await tg.bot.send_message(chat_id=req, text=f"❌ PDF failed: {msg}\nYour data is safe; tap Build PDF to retry.")
        except Exception as e:
            log.error(f"worker loop: {e!r}")
            await asyncio.sleep(5)


# ─────────────────────────────── bot ───────────────────────────────
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Open Snaggit AI", web_app=WebAppInfo(url=WEBAPP_URL))]])
    await update.message.reply_text("Snaggit AI — inspections, photos and PDF reports.\nTap the button to open the app.", reply_markup=kb)


async def jsonb_codec(conn):
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


@app.on_event("startup")
async def startup():
    global pool, tg
    asyncio.get_running_loop().set_default_executor(concurrent.futures.ThreadPoolExecutor(64))  # storage SDK is sync: 6 default threads queue every upload
    pool = await asyncpg.create_pool(DB_URL, min_size=1, max_size=8, init=jsonb_codec, statement_cache_size=0)
    tg = ApplicationBuilder().token(BOT_TOKEN).build()
    tg.add_handler(CommandHandler("start", cmd_start))
    tg.add_handler(CommandHandler("crm", _crm.cmd_crm))
    _inbox.register(tg)
    await tg.initialize(); await tg.start()
    await tg.updater.start_polling(drop_pending_updates=True)
    if WEBAPP_URL:
        try:
            await tg.bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Open app", web_app=WebAppInfo(url=WEBAPP_URL)))
        except Exception as e:
            log.warning(f"menu button: {e!r}")
    # a deploy/restart kills reports mid-build: put them back in the queue
    await pool.execute("update app.reports set status='queued' where status='running' and coalesce(started_at, created_at) < now() - interval '10 minutes'")
    for _ in range(REPORT_WORKERS):
        asyncio.create_task(worker())
    asyncio.create_task(_crm.digest_loop())
    asyncio.create_task(_crm.report_loop())
    asyncio.create_task(_crm.advance_all())
    asyncio.create_task(_crm.gcal.loop())
    asyncio.create_task(_crm.zoho_loop())
    log.info("Snaggit AI v2 started")


@app.on_event("shutdown")
async def shutdown():
    await tg.updater.stop(); await tg.stop(); await tg.shutdown()
    await pool.close()
