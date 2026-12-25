"""
CRM ↔ the team's shared Google Calendar, through a Google service account.

Env (set in Railway, never in code or chat):
  GOOGLE_SA_JSON  the service account key (whole JSON)
  GCAL_ID         the shared calendar's ID (Google Calendar → calendar settings → "Calendar ID")
The calendar must be shared with the service account's e-mail with "Make changes to events".

Push: every change of a project's inspection / re-inspection date, time, inspector or address updates its event.
Pull: every 2 minutes the calendar's changes are read (incremental sync token); an event of a CRM project that was
moved in Google moves the date in the CRM, an event deleted in Google clears the date. Only events the CRM made are touched.
"""
import asyncio, json, os, re, time, uuid
from datetime import date, datetime, timedelta, timezone

import httpx

from . import server as S

SA = os.environ.get("GOOGLE_SA_JSON", "")
CAL = os.environ.get("GCAL_ID", "")
CLIENT_ID = os.environ.get("GCAL_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("GCAL_CLIENT_SECRET", "")
TOKEN_URL = os.environ.get("GCAL_TOKEN_URL", "https://oauth2.googleapis.com/token")
CFG = {"rt": "", "cal": "", "name": "", "account": ""}  # set by "Connect Google Calendar" (stored in app.crm_gcal_state)
API = os.environ.get("GCAL_API", "https://www.googleapis.com/calendar/v3").rstrip("/")
DUBAI = timezone(timedelta(hours=4))
VISIT_HOURS = 2
_tok = ("", 0.0)
_locks: dict = {}
HEALTH = {"ok": True, "error": "", "since": 0.0}  # last Google answer; a revoked sign-in shows in the CRM as "Reconnect"
pending: set = set()  # projects whose change did not reach Google; pushed again once it works


def oauth_ready() -> bool:
    return bool(CLIENT_ID and CLIENT_SECRET)


def calendar_id() -> str:
    return CAL if SA else CFG["cal"]


def enabled() -> bool:
    return bool(SA and CAL) or bool(oauth_ready() and CFG["rt"] and CFG["cal"])


async def load():
    r = await S.pool.fetchrow("select refresh_token, calendar_id, calendar_name, account from app.crm_gcal_state where id=1")
    if r:
        CFG.update(rt=r["refresh_token"] or "", cal=r["calendar_id"] or "", name=r["calendar_name"] or "", account=r["account"] or "")


def sa_email() -> str:
    try:
        return json.loads(SA).get("client_email", "")
    except Exception:
        return ""


async def _token() -> str:
    global _tok
    if _tok[0] and _tok[1] > time.time() + 120:
        return _tok[0]
    if os.environ.get("GCAL_FAKE_TOKEN"):  # local tests against a fake Calendar API
        _tok = ("fake", time.time() + 3600)
        return _tok[0]
    if not SA:  # signed in with Google: refresh token -> access token
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(TOKEN_URL, data={"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                                               "refresh_token": CFG["rt"], "grant_type": "refresh_token"})
        if r.status_code >= 300:
            if HEALTH["ok"]:
                HEALTH.update(since=time.time())
            HEALTH.update(ok=False, error="revoked" if "invalid_grant" in r.text else f"token HTTP {r.status_code}")
            raise RuntimeError(f"token HTTP {r.status_code} {r.text[:200]}")
        j = r.json()
        _tok = (j["access_token"], time.time() + int(j.get("expires_in", 3600)))
        HEALTH.update(ok=True, error="")
        return _tok[0]
    from google.oauth2 import service_account
    import google.auth.transport.requests as gr
    cr = service_account.Credentials.from_service_account_info(json.loads(SA), scopes=["https://www.googleapis.com/auth/calendar"])
    await asyncio.get_running_loop().run_in_executor(None, cr.refresh, gr.Request())
    exp = cr.expiry.replace(tzinfo=timezone.utc).timestamp() if cr.expiry else time.time() + 3000
    _tok = (cr.token, exp)
    return cr.token


async def _call(method, path, **kw) -> httpx.Response:
    for attempt in range(4):
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.request(method, path if path.startswith("http") else f"{API}/calendars/{_q(calendar_id())}{path}",
                                    headers={"Authorization": f"Bearer {await _token()}"}, **kw)
            if r.status_code in (429, 500, 502, 503) or (r.status_code == 403 and "rateLimit" in r.text):
                raise RuntimeError(f"HTTP {r.status_code}")
            return r
        except (httpx.TransportError, RuntimeError) as e:
            if attempt == 3:
                raise
            await asyncio.sleep(1.5 * 2 ** attempt)


def _q(s):
    from urllib.parse import quote
    return quote(s, safe="")


# ─────────────────────────────── push ───────────────────────────────
def _body(o, k):
    d = o["inspection_date"] if k == "snag" else o["reinspection_date"]
    tm = o["inspection_time"] if k == "snag" else o["reinspection_time"]
    if tm:
        st = datetime.fromisoformat(f"{d.isoformat()}T{tm}:00")
        fe = o["inspection_end"] if k == "snag" else o["reinspection_end"]
        fin = datetime.fromisoformat(f"{d.isoformat()}T{fe}:00") if fe else None
        if not fin or fin <= st:
            fin = st + timedelta(hours=VISIT_HOURS)
        # PATCH merges fields: clear "date" so an all-day event can become a timed one (else Google says "Invalid start time")
        start = {"dateTime": st.isoformat(), "timeZone": "Asia/Dubai", "date": None}
        end = {"dateTime": fin.isoformat(), "timeZone": "Asia/Dubai", "date": None}
    else:
        start = {"date": d.isoformat(), "dateTime": None, "timeZone": None}
        end = {"date": (d + timedelta(days=1)).isoformat(), "dateTime": None, "timeZone": None}
    from . import crm
    what = "Re-inspection" if k == "desnag" else "Inspection"
    area = f"{float(o['area']):,.0f} {'m²' if o['area_unit'] == 'm2' else 'sq ft'}" if o["area"] is not None else "area ?"
    desc = (f"{o['ptype'] or 'type ?'} · {area} · {o['package']}\n"
            f"Client: {o['client_name']} · {o['client_phone']}\n"
            f"Inspector: {o['inspector_name'] or 'not assigned'}\n\n"
            f"Start in Snaggit AI: {crm.start_link(o['id'], k)}\n"
            f"CRM: {crm.crm_link()}#object/{o['id'].hex}")
    return {"summary": f"{what} · {o['building']} {o['unit']}" + (f" · {o['inspector_name']}" if o["inspector_name"] else ""),
            "description": desc, "location": f"{o['building']}, unit {o['unit']}", "start": start, "end": end,
            "extendedProperties": {"private": {"crm": o["id"].hex, "kind": k}}}


async def sync_object(oid):
    """Make the calendar match the project. Safe to call after any change; errors are logged, never raised."""
    if not enabled():
        return
    lock = _locks.setdefault(oid, asyncio.Lock())
    async with lock:
        try:
            o = await S.pool.fetchrow("""select o.*, x.name inspector_name from app.crm_objects o
                                         left join app.inspectors x on x.id=o.inspector_id where o.id=$1""", oid)
            links = {r["kind"]: r for r in await S.pool.fetch("select * from app.crm_gcal where object_id=$1", oid)}
            for k in ("snag", "desnag"):
                want = o is not None and o["status"] != "cancelled" and bool(o["inspection_date"] if k == "snag" else o["reinspection_date"])
                link = links.get(k)
                if want:
                    body = _body(o, k)
                    r = None
                    if link:
                        r = await _call("PATCH", f"/events/{link['event_id']}", json=body)
                        if r.status_code in (404, 410) or (r.status_code < 300 and r.json().get("status") == "cancelled"):
                            r = None
                    if r is None:  # a new event: no null fields
                        clean = dict(body, start={k: v for k, v in body["start"].items() if v is not None},
                                     end={k: v for k, v in body["end"].items() if v is not None})
                        r = await _call("POST", "/events", json=clean)
                    if r.status_code >= 300:
                        S.log.warning(f"gcal push {oid} {k}: HTTP {r.status_code} {r.text[:200]}"); continue
                    ev = r.json()
                    await S.pool.execute("""insert into app.crm_gcal (object_id, kind, event_id, updated) values ($1,$2,$3,$4)
                                            on conflict (object_id, kind) do update set event_id=excluded.event_id, updated=excluded.updated""",
                                         oid, k, ev["id"], ev.get("updated"))
                elif link:
                    r = await _call("DELETE", f"/events/{link['event_id']}")
                    if r.status_code < 300 or r.status_code in (404, 410):
                        await S.pool.execute("delete from app.crm_gcal where object_id=$1 and kind=$2", oid, k)
        except Exception as e:
            pending.add(oid)
            S.log.warning(f"gcal push {oid}: {e!r}")


async def remove_project(oid):
    """A project was deleted: take its visits off Google Calendar — the linked events, and any event the CRM made for it."""
    if not enabled():
        return 0
    n = 0
    try:
        ids = {r["event_id"] for r in await S.pool.fetch("select event_id from app.crm_gcal where object_id=$1", oid)}
        r = await _call("GET", "/events", params={"privateExtendedProperty": f"crm={oid.hex}", "maxResults": 50})
        if r.status_code < 300:
            ids |= {e["id"] for e in r.json().get("items", []) if e.get("status") != "cancelled"}
        for eid in ids:
            d = await _call("DELETE", f"/events/{eid}")
            if d.status_code < 300 or d.status_code in (404, 410):
                n += 1
            else:
                S.log.warning(f"gcal remove {oid}: HTTP {d.status_code} {d.text[:120]}")
        await S.pool.execute("delete from app.crm_gcal where object_id=$1", oid)
    except Exception as e:
        S.log.warning(f"gcal remove {oid}: {e!r}")
    return n


async def cleanup_deleted():
    """Once at start: visits of projects deleted before this fix are still on the calendar."""
    rows = await S.pool.fetch("""select o.id from app.crm_objects o where o.status='cancelled'
                                 and exists (select 1 from app.crm_events e where e.object_id=o.id and e.body='Project deleted')
                                 and o.updated_at > now() - interval '60 days'""")
    n = 0
    for r in rows:
        n += await remove_project(r["id"])
    if n:
        S.log.info(f"gcal: removed {n} events of deleted projects")


def push(oid):
    if enabled():
        if not HEALTH["ok"]:
            pending.add(oid)  # Google is not answering: keep it for later instead of failing quietly
            return
        asyncio.create_task(sync_object(oid))


async def resync_upcoming():
    """After a reconnect: make every upcoming visit in Google match the CRM (updates, re-creates deleted ones)."""
    pending.clear()
    for r in await S.pool.fetch("""select id from app.crm_objects where status<>'cancelled'
                                   and (inspection_date >= current_date - 1 or reinspection_date >= current_date - 1)"""):
        await sync_object(r["id"])
    await resync_all()
    S.log.info("gcal: upcoming visits resynced")


# ─────────────────────────────── pull ───────────────────────────────
def _when(ev):
    s = ev.get("start") or {}
    if s.get("date"):
        return date.fromisoformat(s["date"]), None
    if s.get("dateTime"):
        t = datetime.fromisoformat(s["dateTime"].replace("Z", "+00:00")).astimezone(DUBAI)
        return t.date(), t.strftime("%H:%M")
    return None, None


def _end(ev):
    e = (ev.get("end") or {}).get("dateTime")
    return datetime.fromisoformat(e.replace("Z", "+00:00")).astimezone(DUBAI).strftime("%H:%M") if e else None


async def pull_once():
    tok = await S.pool.fetchval("select sync_token from app.crm_gcal_state where id=1")
    params = {"maxResults": 250, "showDeleted": "true"}
    if tok:
        params["syncToken"] = tok
    changed, page, nxt = [], None, None
    while True:
        if page:
            params["pageToken"] = page
        r = await _call("GET", "/events", params=params)
        if r.status_code == 410:  # token expired: take a fresh one next time
            await S.pool.execute("update app.crm_gcal_state set sync_token=null where id=1")
            return 0
        if r.status_code >= 300:
            raise RuntimeError(f"list HTTP {r.status_code} {r.text[:200]}")
        j = r.json()
        changed += j.get("items", [])
        page = j.get("nextPageToken")
        if not page:
            nxt = j.get("nextSyncToken")
            break
    n = 0
    if tok:  # the first, full listing only gives us the starting point
        for ev in changed:
            try:
                p = (ev.get("extendedProperties") or {}).get("private") or {}
                if p.get("crm") and p.get("kind") in ("snag", "desnag"):
                    n += await _apply(ev, uuid.UUID(p["crm"]), p["kind"])
                    continue
                link = await S.pool.fetchrow("select object_id, kind from app.crm_gcal where event_id=$1", ev.get("id"))
                if link:  # an event the team made by hand that is already tied to a project
                    n += await _apply(ev, link["object_id"], link["kind"])
                elif ev.get("status") != "cancelled":
                    n += await _adopt(ev)
            except Exception as e:
                S.log.warning(f"gcal pull {ev.get('id')}: {e!r}")
    await S.pool.execute("""insert into app.crm_gcal_state (id, sync_token, updated_at) values (1,$1,now())
                            on conflict (id) do update set sync_token=excluded.sync_token, updated_at=now()""", nxt)
    return n


async def _apply(ev, oid, k):
    from . import crm
    link = await S.pool.fetchrow("select * from app.crm_gcal where object_id=$1 and kind=$2", oid, k)
    if not link or link["event_id"] != ev["id"] or link["updated"] == ev.get("updated"):
        return 0  # not our current event, or our own write
    dcol, tcol = ("inspection_date", "inspection_time") if k == "snag" else ("reinspection_date", "reinspection_time")
    ecol = "inspection_end" if k == "snag" else "reinspection_end"
    what = "Re-inspection" if k == "desnag" else "Inspection"
    async with S.pool.acquire() as c, c.transaction():
        o = await c.fetchrow(f"select {dcol} d, {tcol} t from app.crm_objects where id=$1 for update", oid)
        if not o:
            return 0
        if ev.get("status") == "cancelled":
            await c.execute(f"update app.crm_objects set {dcol}=null, {tcol}=null, updated_at=now() where id=$1", oid)
            await c.execute("delete from app.crm_gcal where object_id=$1 and kind=$2", oid, k)
            await crm.log_event(c, oid, "system", f"{what} removed in Google Calendar — date cleared", None)
            return 1
        d, t = _when(ev)
        await c.execute("update app.crm_gcal set updated=$3 where object_id=$1 and kind=$2", oid, k, ev.get("updated"))
        await c.execute(f"update app.crm_objects set {ecol}=$2 where id=$1", oid, _end(ev) if t else None)
        if d and (d != o["d"] or t != o["t"]):
            await c.execute(f"update app.crm_objects set {dcol}=$2, {tcol}=$3, updated_at=now() where id=$1", oid, d, t)
            await crm.log_event(c, oid, "system", f"{what} moved in Google Calendar to {d.strftime('%d %b')}" + (f" {t}" if t else ""), None)
            changed = True
        else:
            changed = False
    if changed:
        await crm.advance(oid)
        return 1
    return 0


# ─────────────────────────────── events the team adds by hand ───────────────────────────────
VISIT_WORDS = re.compile(r"snag|inspection|инспекц|приёмк|приемк", re.I)
DESNAG = re.compile(r"de[\s\-]*snag|desnag|re[\s\-]*inspection|повторн", re.I)
GENERIC = {"the", "tower", "towers", "residence", "residences", "building", "by", "at", "park", "bay", "house", "and"}
ALIASES = {"p4": ["peninsula four", "peninsula 4"], "p2": ["peninsula two", "peninsula 2"]}


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def _match(title, projects):
    """Projects whose unit and building both appear in the event title."""
    low = title.lower()
    words = re.findall(r"[a-z0-9]+(?:[-/][a-z0-9]+)*", low)
    toks = {_norm(w) for w in words}
    for i in range(len(words) - 2):  # "B 3 320" → b3320
        toks.add(_norm("".join(words[i:i + 3]))); toks.add(_norm("".join(words[i:i + 2])))
    out = []
    for o in projects:
        if _norm(o["unit"]) not in toks:
            continue
        b = o["building"].lower()
        names = [b] + ALIASES.get(_norm(b), [])
        if any(all(w in low for w in re.findall(r"[a-z0-9]+", n) if w not in GENERIC) and re.findall(r"[a-z0-9]+", n) for n in names):
            out.append(o)
    return out


async def _adopt(ev):
    """A visit the team put on the calendar by hand: tie it to its project, or tell the team once that it could not."""
    title = (ev.get("summary") or "").strip()
    if not VISIT_WORDS.search(title):
        return 0
    from . import crm
    k = "desnag" if DESNAG.search(title) else "snag"
    d, t = _when(ev)
    if not d:
        return 0
    projects = await S.pool.fetch("select id, building, unit, kind, stage from app.crm_objects where status='active'")
    hits = _match(title, projects)
    if len(hits) == 1:
        o = hits[0]
        if k == "desnag" and o["kind"] not in ("handover", "care"):
            k = "snag"
        dcol, tcol = ("inspection_date", "inspection_time") if k == "snag" else ("reinspection_date", "reinspection_time")
        ecol = "inspection_end" if k == "snag" else "reinspection_end"
        what = "Re-inspection" if k == "desnag" else "Inspection"
        async with S.pool.acquire() as c, c.transaction():
            if await c.fetchval("select 1 from app.crm_gcal where object_id=$1 and kind=$2", o["id"], k):
                hits = []  # already booked from another event: let a person decide
            else:
                await c.execute(f"update app.crm_objects set {dcol}=$2, {tcol}=$3, {ecol}=$4, updated_at=now() where id=$1",
                                o["id"], d, t, _end(ev) if t else None)
                await c.execute("insert into app.crm_gcal (object_id, kind, event_id, updated) values ($1,$2,$3,$4)",
                                o["id"], k, ev["id"], ev.get("updated"))
                await crm.log_event(c, o["id"], "system", f"{what} booked from Google Calendar: {d.strftime('%d %b')}"
                                    + (f" {t}" if t else "") + f" («{title[:80]}»)", None)
        if hits:
            await crm.advance(o["id"])
            S.log.info(f"gcal adopt {ev['id']} → {o['id']} {k}")
            return 1
    if await S.pool.fetchval("insert into app.crm_gcal_seen (event_id, summary) values ($1,$2) on conflict do nothing returning 1",
                             ev["id"], title[:200]):
        esc = S._html.escape
        why = ("matches several projects" if len(_match(title, projects)) > 1 else
               "is already booked from another event" if _match(title, projects) else "has no project with this building and unit")
        text = (f"📅 Calendar event not linked to the CRM\n<b>{esc(title[:120])}</b> · {d.strftime('%d %b')}" + (f" {t}" if t else "")
                + f"\n\nIt {why}. Name it like <i>Snagging Pelagos 1502</i> or <i>De-snagging Pelagos 1502</i>, "
                  "or create the project in the CRM.")
        for r in await S.pool.fetch("select telegram_id, role from app.inspectors where telegram_id is not null and approved"):
            if int(r["telegram_id"]) in crm.OWNERS or r["role"] == "manager":
                await crm.send(r["telegram_id"], text, ("Open CRM", crm.crm_link()))
    return 0


async def loop():
    try:
        await load()
    except Exception as e:
        S.log.warning(f"gcal load: {e!r}")
    try:
        if enabled():
            await cleanup_deleted()
    except Exception as e:
        S.log.warning(f"gcal cleanup: {e!r}")
    if enabled():
        S.log.info("Google Calendar sync on")
        try:
            await resync_all()
        except Exception as e:
            S.log.warning(f"gcal resync: {e!r}")
    while True:
        if enabled():
            try:
                was_ok = HEALTH["ok"]
                await pull_once()
                if pending and HEALTH["ok"]:
                    for oid in list(pending):
                        pending.discard(oid)
                        await sync_object(oid)
            except Exception as e:
                if HEALTH["ok"] or was_ok:
                    S.log.warning(f"gcal pull: {e!r}")
        await asyncio.sleep(120)


async def calendars():
    """Calendars the signed-in account can write to."""
    r = await _call("GET", f"{API}/users/me/calendarList", params={"minAccessRole": "writer", "maxResults": 250})
    if r.status_code >= 300:
        raise RuntimeError(f"calendarList HTTP {r.status_code} {r.text[:200]}")
    return [{"id": c["id"], "name": c.get("summaryOverride") or c.get("summary") or c["id"], "primary": bool(c.get("primary"))}
            for c in r.json().get("items", [])]


async def resync_all():
    """Put on the calendar every project with a recent visit date that has no event yet.
    Projects already linked to an event (ours, or one the team created by hand) are left as they are."""
    for r in await S.pool.fetch("""select o.id from app.crm_objects o where o.status<>'cancelled' and (
                                     (o.inspection_date >= current_date - 30 and not exists (select 1 from app.crm_gcal g where g.object_id=o.id and g.kind='snag'))
                                  or (o.reinspection_date >= current_date - 30 and not exists (select 1 from app.crm_gcal g where g.object_id=o.id and g.kind='desnag')))"""):
        await sync_object(r["id"])
    for r in await S.pool.fetch("""select distinct g.object_id from app.crm_gcal g join app.crm_objects o on o.id=g.object_id
                                   where (g.kind='snag' and o.inspection_date is null) or (g.kind='desnag' and o.reinspection_date is null)"""):
        await sync_object(r["object_id"])  # date cleared while the sync was off: take the event off the calendar
