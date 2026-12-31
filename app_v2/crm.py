"""
Snaggit CRM v0 — web panel for the owner and the operations team, on the same database and bot as Snaggit AI.

Routes live under /api/crm and the page is /crm. Sign-in: inside Telegram (Mini App initData, same as the app)
or in a normal browser with the Telegram Login Widget (needs /setdomain for this host in BotFather).

Roles: owner   = Telegram ids in OWNER_IDS (falls back to MANAGER_IDS) — everything, plus metrics, export, users
       admin   = app.inspectors.role 'manager' — all objects, stages, documents, tasks
       inspector = only objects they own or have tasks on; no prices
"""
import asyncio, asyncpg, httpx, hashlib, hmac, io, json, os, re, time, urllib.parse, uuid, zipfile
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Request, HTTPException, UploadFile, File
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse

from . import server as S
from . import gcal
from . import zoho

router = APIRouter()
OWNERS = {int(x) for x in (os.environ.get("OWNER_IDS") or os.environ.get("MANAGER_IDS", "")).replace(" ", "").split(",") if x}
DUBAI = timezone(timedelta(hours=4))
FOLLOWUP_DAYS = 10

STAGES = {
    # one vocabulary for all packages: Booking → Inspection → … → To close → Closed. Every package ends in the same
    # "To close" column: the work is done, the project waits for its last papers (and payment) before it is closed.
    "handover": ["Documents & contract", "Booking", "Inspection", "Defect rectification",
                 "Re-inspection", "To close", "Closed"],
    "inspection": ["Booking", "Inspection", "To close", "Closed"],
    "care": ["Booking", "Inspection", "Defect rectification", "Re-inspection", "To close", "Closed"],
}
DOCS = {  # kind -> label
    "passport": "Passport", "eid": "Emirates ID", "oqood": "Oqood / title deed", "contact": "Email + phone",
    "payment": "Payment", "contract": "Signed contract", "report_primary": "Primary inspection report",
    "report_desnag": "Re-inspection report", "dewa": "DEWA", "chiller": "Chiller / AC", "service_charge": "Service charge",
    "handover": "Handover appointment", "poa": "Power of attorney",
    "sent_primary": "Report sent to client (screenshot)", "dev_primary": "Logged in developer's system",
    "sent_desnag": "Re-inspection report sent to client (screenshot)", "dev_desnag": "Re-inspection logged in developer's system",
    "details": "Client phone, e-mail, type and area",
    "invoice": "Invoice / payment receipt", "invoice_2": "Second invoice / receipt",
    "contract_draft": "Agreement (to sign)",
}
GROUPS = {  # what the object card shows, in order
    "handover": [("Documents", ["passport", "eid", "oqood", "contact", "contract_draft", "contract"]),
                 ("Reports", ["report_primary", "dev_primary", "report_desnag", "dev_desnag"]),
                 ("Handover prep", ["dewa", "chiller", "service_charge", "poa", "handover"]),
                 ("Invoices & payments", ["invoice", "invoice_2"])],
    "inspection": [("Documents", ["contact", "contract_draft", "contract"]), ("Reports", ["report_primary", "dev_primary"]),
                   ("Invoices & payments", ["invoice", "invoice_2"])],
    "care": [("Documents", ["contact", "contract_draft", "contract"]),
             ("Reports", ["report_primary", "dev_primary", "report_desnag", "dev_desnag"]),
             ("Invoices & payments", ["invoice", "invoice_2"])],
}
GATES = {  # to leave stage N you need these done (and "date" = inspection date set)
    "handover": {1: ["passport", "eid", "oqood", "contact", "contract"], 2: ["date"],
                 3: ["report_primary", "dev_primary"],
                 5: ["report_desnag", "dev_desnag"], 6: ["dewa", "chiller", "service_charge", "poa", "handover"]},
    "inspection": {1: ["contact", "contract", "date"], 2: ["report_primary", "dev_primary"]},
    "care": {1: ["contact", "contract", "date"], 2: ["report_primary", "dev_primary"],
             4: ["report_desnag", "dev_desnag"]},
}
OPTIONAL = ["eid", "chiller", "poa", "dev_primary", "dev_desnag"]  # can be marked "not needed for this project"
NA_LABEL = {"eid": "Not a resident", "dev_primary": "Not required", "dev_desnag": "Not required"}  # wording of the "not needed" switch
UPLOAD_ONLY = [k for k in DOCS if k not in ("contact", "details")]  # a document counts only when its file is in the CRM
FROM_DETAILS = ["contact"]  # done when the client phone and e-mail are filled in
CHANNELS = ["Agent / broker", "Repeat client / referral", "Instagram / TikTok", "Website", "Developer", "Other"]
PTYPES = ["Studio", "1BR", "2BR", "2BR + maids", "3BR", "4BR+", "Townhouse", "Villa", "Large villa"]
PACKAGES = ["Economy", "Care", "Care+"]


def kind_of(package: str) -> str:
    """Care+ includes the handover service; Economy and Care are inspections only."""
    return {"Care+": "handover", "Care": "care"}.get(package, "inspection")


DEFECT_STAGE = {"handover": 4, "care": 3}   # developer fixing defects: follow up every FOLLOWUP_DAYS
REINSP_STAGE = {"handover": 5, "care": 4}   # re-inspection


# ─────────────────────────────── auth ───────────────────────────────
def _verify_login_widget(raw: str) -> dict:
    try:
        data = json.loads(raw if raw.lstrip().startswith("{") else urllib.parse.unquote(raw))
    except Exception:
        raise HTTPException(401, "bad login")
    got = str(data.pop("hash", ""))
    check = "\n".join(f"{k}={data[k]}" for k in sorted(data) if data[k] is not None)
    secret = hashlib.sha256(S.BOT_TOKEN.encode()).digest()
    if not got or not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), got):
        raise HTTPException(401, "bad login")
    if time.time() - int(data.get("auth_date", 0)) > 30 * 86400:
        raise HTTPException(401, "login expired")
    return {"id": int(data["id"]), "first_name": data.get("first_name"), "last_name": data.get("last_name"), "username": data.get("username")}


async def who(req: Request) -> dict:
    key = req.headers.get("x-partner-key")
    if key:  # a partner's personal link: the only way partners get in
        p = await S.pool.fetchrow("select id, kind, name, last_seen_at from app.crm_partners where access_hash=$1",
                                  hashlib.sha256(key.encode()).hexdigest())
        if not p:
            raise HTTPException(401, "This link is not valid any more. Ask Snaggit for a new one.")
        if req.method != "GET" or not any(re.fullmatch(x, req.url.path) for x in PARTNER_PATHS["broker"]):
            raise HTTPException(403, "not allowed")
        if not p["last_seen_at"] or (datetime.now(DUBAI) - p["last_seen_at"]).total_seconds() > 600:
            await S.pool.execute("update app.crm_partners set last_seen_at=now() where id=$1", p["id"])
        return {"id": p["id"], "name": p["name"], "telegram_id": 0, "role": "partner", "approved": True, "crm": "partner",
                "partner_id": p["id"], "partner_kind": p["kind"], "partner_name": p["name"]}
    if req.headers.get("x-init-data"):
        row = dict(await S.me(req, need_approved=False))
    elif req.headers.get("x-tg-login"):
        u = _verify_login_widget(req.headers["x-tg-login"])
        hit = S._me_cache.get(u["id"])
        row = dict(hit[0]) if hit and hit[1] > time.time() else await S._me_db(u)
        S._me_cache[u["id"]] = (row, time.time() + 60)
    else:
        raise HTTPException(401, "sign in")
    row["crm"] = "owner" if int(row["telegram_id"]) in OWNERS else ("admin" if row["role"] == "manager" else "inspector")
    p = None
    if row["crm"] != "owner":
        p = await S.pool.fetchrow("select id, kind, name from app.crm_partners where user_id=$1", row["id"])
    if p:  # partners don't sign in with Telegram: only their personal link opens their page
        raise HTTPException(403, "Partners open Snaggit through their personal link.")
    if not row["approved"]:
        raise HTTPException(403, "Access pending: ask the owner to approve you.")
    return row


PARTNER_PATHS = {  # what a partner login may open (GET only)
    "community": [r"/api/crm/me", r"/api/crm/partner/summary"],
    "broker": [r"/api/crm/me", r"/api/crm/partner/summary", r"/api/crm/objects", r"/api/crm/objects/[0-9a-fA-F-]{32,36}",
               r"/api/crm/objects/[0-9a-fA-F-]{32,36}/docs/\w+/file", r"/api/crm/tasks"],
}


def need(u, *roles):
    if u["crm"] not in roles:
        raise HTTPException(403, "not allowed")


def clean(s, n=300):
    return S.clean(s, n)


def today():
    return datetime.now(DUBAI).date()


def workday(d):
    """No tasks on Sunday: they go to Monday."""
    return d + timedelta(days=1) if d and d.weekday() == 6 else d


def iso(d):
    return d.isoformat() if d else None


async def can_see(u, oid, c=None):
    if u["crm"] == "partner":
        if not await (c or S.pool).fetchval("select 1 from app.crm_objects where id=$1 and partner_id=$2", oid, u["partner_id"]):
            raise HTTPException(404, "object not found")
        return
    if u["crm"] != "inspector":
        return
    ok = await (c or S.pool).fetchval("""select 1 from app.crm_objects o where o.id=$1 and (o.owner_id=$2 or o.inspector_id=$2
                                         or exists (select 1 from app.crm_tasks t where t.object_id=o.id and t.assignee_id=$2))""", oid, u["id"])
    if not ok:
        raise HTTPException(404, "object not found")


async def log_event(c, oid, kind, body, uid, channel=None):
    await c.execute("insert into app.crm_events (object_id, kind, channel, body, created_by) values ($1,$2,$3,$4,$5)",
                    oid, kind, channel, body, uid)
    await c.execute("update app.crm_objects set updated_at=now() where id=$1", oid)


# ─────────────────────────────── page + config ───────────────────────────────
@router.get("/crm")
async def page():
    return FileResponse(os.path.join(S.STATIC, "crm.html"), headers={"Cache-Control": "no-cache"})


@router.get("/privacy")
async def privacy_page():  # public: Google's OAuth consent screen links here
    return FileResponse(os.path.join(S.STATIC, "privacy.html"), headers={"Cache-Control": "public, max-age=3600"})


@router.get("/api/crm/config")
async def config():
    bot = getattr(getattr(S.tg, "bot", None), "username", None)
    return {"bot": bot, "gcal": gcal.enabled(), "stages": STAGES, "docs": DOCS, "groups": GROUPS, "optional": OPTIONAL, "naLabel": NA_LABEL, "uploadOnly": UPLOAD_ONLY, "fromDetails": FROM_DETAILS, "channels": CHANNELS, "ptypes": PTYPES,
            "packages": PACKAGES, "followupDays": FOLLOWUP_DAYS}


@router.get("/api/crm/me")
async def me(req: Request):
    u = await who(req)
    r = {"id": u["id"].hex, "name": u["name"], "role": u["crm"]}
    if u["crm"] == "partner":
        own = await S.pool.fetchval("select count(*) from app.crm_objects where partner_id=$1 and status<>'cancelled'", u["partner_id"])
        club = await S.pool.fetchval("select count(*) from app.crm_partners where parent_id=$1", u["partner_id"])
        r["partner"] = {"name": u["partner_name"], "own": own > 0, "club": club > 0}
    return r


# ─────────────────────────────── objects ───────────────────────────────
OBJ_SQL = """
select o.*, p.name partner, x.name owner_name, xi.name inspector_name,
       (select max(e.created_at) from app.crm_events e where e.object_id=o.id) last_event,
       (select coalesce(json_object_agg(d.kind, d.na or d.path is not null), '{}')
          from app.crm_docs d where d.object_id=o.id) docs,
       (select coalesce(json_agg(d.kind), '[]') from app.crm_docs d where d.object_id=o.id and d.na) docs_na,
       (select coalesce(json_agg(d.kind), '[]') from app.crm_docs d where d.object_id=o.id and d.waived and d.path is null and not d.na) docs_waived,
       (select coalesce(json_agg(json_build_object('level', m.level, 'partnerId', m.partner_id, 'partner', mp.name, 'pct', m.pct,
                                                   'amount', m.amount, 'custom', m.custom, 'standard', m.standard, 'base', m.base,
                                                   'paidOut', m.paid_out_at is not null) order by m.level), '[]')
          from app.crm_commissions m join app.crm_partners mp on mp.id=m.partner_id where m.object_id=o.id) comms
from app.crm_objects o
left join app.crm_partners p on p.id=o.partner_id
left join app.inspectors x on x.id=o.owner_id
left join app.inspectors xi on xi.id=o.inspector_id
"""


def docs_of(o: dict) -> dict:
    """Done = file uploaded (or marked not needed); the contact item comes from the client details."""
    docs = dict(o["docs"] if isinstance(o["docs"], dict) else json.loads(o["docs"] or "{}"))
    docs.pop("inspection_date", None)
    docs["contact"] = bool(o["client_phone"] and o["client_email"])
    return docs


VISIT_HOURS = 2


def visit_over(o: dict, k: str) -> bool:
    """Has the (re-)inspection already taken place? Until then its report is not expected."""
    d = o.get("inspection_date" if k == "snag" else "reinspection_date")
    if not d:
        return False
    tm = o.get("inspection_time" if k == "snag" else "reinspection_time")
    end = o.get("inspection_end" if k == "snag" else "reinspection_end")
    now = datetime.now(DUBAI)
    if not tm:
        return now.date() > d
    start = datetime.fromisoformat(f"{d.isoformat()}T{tm}:00").replace(tzinfo=DUBAI)
    fin = datetime.fromisoformat(f"{d.isoformat()}T{end}:00").replace(tzinfo=DUBAI) if end else None
    if not fin or fin <= start:
        fin = start + timedelta(hours=VISIT_HOURS)
    return now >= fin


def missing(o: dict) -> list:
    """Required items still missing for the current stage and every stage before it.
    A report only counts as missing once its visit is over."""
    docs = docs_of(o)
    out = []
    if not (o["client_phone"] and o["client_email"] and o["area"] and o["ptype"]):
        out.append("details")
    for st, need_ in GATES[o["kind"]].items():
        if st > o["stage"]:
            continue
        for k in need_:
            if k == "date":
                if not o["inspection_date"]:
                    out.append("date")
            elif not docs.get(k):
                if (k in ("report_primary", "sent_primary", "dev_primary") and not visit_over(o, "snag")) or \
                        (k in ("report_desnag", "sent_desnag", "dev_desnag") and not visit_over(o, "desnag")):
                    continue
                out.append(k)
    return out


def ser(o, u) -> dict:
    o = dict(o)
    docs = docs_of(o)
    last = o["last_event"] or o["created_at"]
    r = {
        "id": o["id"].hex, "kind": o["kind"], "stage": o["stage"], "stageName": STAGES[o["kind"]][o["stage"] - 1],
        "stages": len(STAGES[o["kind"]]), "status": o["status"],
        "client": {"name": o["client_name"], "phone": o["client_phone"], "email": o["client_email"], "lang": o["client_lang"]},
        "building": o["building"], "unit": o["unit"], "ptype": o["ptype"], "area": float(o["area"]) if o["area"] is not None else None, "areaUnit": o["area_unit"],
        "driveUrl": o["drive_url"], "imported": bool(o["trello_url"]),
        "developer": o["developer"], "package": o["package"], "channel": o["channel"],
        "partner": o["partner"] if u["crm"] == "owner" else None,  # who brought the deal: owner only
        "owner": o["owner_name"], "ownerId": o["owner_id"].hex if o["owner_id"] else None,
        "inspectionDate": iso(o["inspection_date"]), "reinspectionDate": iso(o["reinspection_date"]),
        "inspectionTime": o["inspection_time"], "reinspectionTime": o["reinspection_time"], "nextFollowup": iso(o["next_followup"]),
        "inspector": o["inspector_name"], "inspectorId": o["inspector_id"].hex if o["inspector_id"] else None,
        "docs": docs, "na": o["docs_na"] if isinstance(o["docs_na"], list) else json.loads(o["docs_na"] or "[]"), "missing": missing({**o, "docs": docs}),
        "waived": waived_of(o) if u["crm"] == "owner" else [],
        "toClose": [miss_label(k) for k in close_missing(o)] if o["stage"] == len(STAGES[o["kind"]]) - 1 and o["status"] == "active" else None,
        "created": iso(o["created_at"].astimezone(DUBAI).date()), "lastActivity": iso(last.astimezone(DUBAI).date()),
        "idleDays": (today() - last.astimezone(DUBAI).date()).days,
    }
    if u["crm"] in ("owner", "admin", "partner"):
        r["paid"] = o["paid"]
        r["paidAt"] = iso(o["paid_at"].astimezone(DUBAI).date()) if o.get("paid_at") else None
    if u["crm"] == "owner":
        r["price"] = float(o["package_price"])
    if u["crm"] in ("owner", "partner"):
        comms = o["comms"] if isinstance(o["comms"], list) else json.loads(o["comms"] or "[]")
        net, vat = split_vat(o["package_price"])
        r["customCommission"] = float(o["custom_commission"]) if o["custom_commission"] is not None and u["crm"] == "owner" else None
        if u["crm"] == "partner":  # a broker sees their own commission only
            comms = [m for m in comms if m["partnerId"] == str(u["partner_id"]) and m["level"] == 1]
            r["finance"] = {"commission": sum(float(m["amount"]) for m in comms), "status": comm_status(o["paid"], comms)}
            r["client"] = {"name": o["client_name"], "phone": o["client_phone"], "email": o["client_email"], "lang": o["client_lang"]}
        else:
            total = sum(float(m["amount"]) for m in comms)
            r["finance"] = {"price": float(o["package_price"]), "vat": vat, "net": net, "commissions": [
                {"level": m["level"], "partner": m["partner"], "pct": float(m["pct"]), "amount": float(m["amount"]), "paidOut": m["paidOut"],
                 "custom": bool(m.get("custom")), "standard": bool(m.get("standard")), "base": float(m.get("base") or 0),
                 "status": comm_status(o["paid"], [m])} for m in comms], "profit": round(net - total, 2)}
    return r


@router.get("/api/crm/objects")
async def list_objects(req: Request, status: str = "active", _u: dict = None):
    u = _u or await who(req)
    where, args = ["o.status = $1"], [status if status in ("active", "closed", "cancelled") else "active"]
    if u["crm"] == "inspector":
        args.append(u["id"])
        where.append(f"(o.owner_id=${len(args)} or o.inspector_id=${len(args)} or exists (select 1 from app.crm_tasks t where t.object_id=o.id and t.assignee_id=${len(args)}))")
    if u["crm"] == "partner":
        args.append(u["partner_id"]); where.append(f"o.partner_id=${len(args)}")
    rows = await S.pool.fetch(OBJ_SQL + " where " + " and ".join(where) + " order by o.updated_at desc limit 2000", *args)
    return {"objects": [ser(r, u) for r in rows]}


PARTNER_PCT = 15  # standard commission of a new partner on their own clients, % of the price without VAT


async def partner_id(c, name):
    name = clean(name, 120)
    if not name:
        return None
    pid = await c.fetchval("select id from app.crm_partners where lower(name)=lower($1)", name)
    return pid or await c.fetchval("insert into app.crm_partners (name, pct) values ($1, $2) returning id", name, PARTNER_PCT)


@router.post("/api/crm/objects")
async def create_object(req: Request):
    u = await who(req); need(u, "owner", "admin")
    return await do_create_object(await req.json(), u)


async def do_create_object(b: dict, u: dict):
    cl, pr = b.get("client") or {}, b.get("property") or {}
    f = {"client_name": clean(cl.get("name"), 120), "client_phone": clean(cl.get("phone"), 40), "client_email": clean(cl.get("email"), 120),
         "building": clean(pr.get("building"), 120), "unit": clean(pr.get("unit"), 40), "ptype": clean(pr.get("ptype"), 40),
         "channel": clean(b.get("channel"), 60)}
    # only the client's name is needed to start; the rest can be filled in one by one later (the card shows what is missing)
    if not f["client_name"]:
        raise HTTPException(400, "Required: client name")
    f["channel"] = f["channel"] or "Other"
    try:
        area = float(str(pr.get("area") or "").replace(",", "")) or None
    except ValueError:
        area = None
    if area is not None and area <= 0:
        area = None
    pkg = b.get("package") if b.get("package") in PACKAGES else "Care"
    kind = kind_of(pkg)
    try:
        price = max(0.0, float(str(b.get("price") or 0).replace(",", "")))
    except ValueError:
        raise HTTPException(400, "Package price must be a number")
    custom = None
    if str(b.get("customCommission") or "").strip():
        try:
            custom = max(0.0, float(str(b["customCommission"]).replace(",", "")))
        except ValueError:
            raise HTTPException(400, "Custom commission must be a number")
    async with S.pool.acquire() as c, c.transaction():
        pid = await partner_id(c, b.get("partner") if u["crm"] == "owner" else None)
        oid = await c.fetchval("""insert into app.crm_objects (kind, client_name, client_phone, client_email, client_lang, building, unit, ptype,
                                  area, area_unit, developer, package, package_price, channel, partner_id, owner_id, created_by, next_followup)
                                  values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,null) returning id""",
                               kind, f["client_name"], f["client_phone"], f["client_email"], clean(cl.get("lang"), 20) or "English",
                               f["building"], f["unit"], f["ptype"], area, "m2" if pr.get("areaUnit") == "m2" else "sqft",
                               clean(pr.get("developer"), 120), pkg, price, f["channel"], pid,
                               uuid.UUID(b["ownerId"]) if b.get("ownerId") else u["id"], u["id"])
        if custom is not None:
            await c.execute("update app.crm_objects set custom_commission=$1 where id=$2", custom, oid)
        await c.execute("insert into app.crm_docs (object_id, kind, done, updated_by) values ($1,'contact',true,$2)", oid, u["id"])
        await log_event(c, oid, "system", "Project created", u["id"])
        await recalc(oid, c)
    gcal.push(oid)
    asyncio.create_task(sync_reports())  # reports of inspections already done for this unit
    return {"id": oid.hex}


@router.get("/api/crm/objects/{oid}")
async def get_object(oid: uuid.UUID, req: Request):
    u = await who(req); await can_see(u, oid)
    r = await S.pool.fetchrow(OBJ_SQL + " where o.id=$1", oid)
    if not r:
        raise HTTPException(404, "object not found")
    o = ser(r, u)
    files = await S.pool.fetch("select kind, filename, updated_at from app.crm_docs where object_id=$1 and path is not null", oid)
    o["files"] = {f["kind"]: {"name": f["filename"], "at": iso(f["updated_at"].astimezone(DUBAI).date())} for f in files}
    ev = await S.pool.fetch("""select e.*, x.name from app.crm_events e left join app.inspectors x on x.id=e.created_by
                               where e.object_id=$1 order by e.created_at desc limit 200""", oid)
    o["events"] = [{"id": e["id"].hex, "kind": e["kind"], "channel": e["channel"], "body": e["body"], "by": e["name"], "at": ms_(e["created_at"]),
                    "files": [{"name": f.get("name"), "image": (f.get("type") or "").startswith("image/")} for f in (e["files"] or [])]} for e in ev]
    if u["crm"] == "partner":  # other partners' money is not theirs to see
        o["events"] = [e for e in o["events"] if not (e["body"] or "").startswith("Commission ") or u["partner_name"] in e["body"]]
    tk = await S.pool.fetch("""select t.*, x.name from app.crm_tasks t left join app.inspectors x on x.id=t.assignee_id
                               where t.object_id=$1 order by t.done_at nulls first, t.due""", oid)
    o["tasks"] = [task_ser(t) for t in tk]
    ins = await S.pool.fetch("""select id, code, kind, status, created_at, done_at from app.inspections
                                where meta->>'crm' = $2 or (lower(meta->>'unit') = lower($1) and lower(meta->>'project') = lower($3))
                                order by created_at desc limit 20""", r["unit"], oid.hex, r["building"])
    o["inspections"] = [{"id": i["id"].hex, "code": i["code"], "kind": i["kind"], "status": i["status"],
                         "date": iso(i["created_at"].astimezone(DUBAI).date())} for i in ins]
    return o


def ms_(ts):
    return int(ts.timestamp() * 1000)


EDITABLE = {"client_name": 120, "client_phone": 40, "client_email": 120, "client_lang": 20, "building": 120, "unit": 40,
            "ptype": 40, "developer": 120, "channel": 60, "drive_url": 500}


@router.patch("/api/crm/objects/{oid}")
async def patch_object(oid: uuid.UUID, req: Request):
    u = await who(req); need(u, "owner", "admin")
    return await do_patch_object(oid, await req.json(), u)


async def do_patch_object(oid: uuid.UUID, b: dict, u: dict):
    """Edit a project. Also used by the Telegram assistant (u = the manager who asked)."""
    sets, args = [], []
    for k, n in EDITABLE.items():
        if k in b:
            v = clean(b[k], n)
            if not v and k == "client_name":
                raise HTTPException(400, "client name can't be empty")
            args.append(v); sets.append(f"{k}=${len(args)}")
    if "area" in b:
        try:
            a = float(str(b["area"] or "").replace(",", "")) if str(b["area"] or "").strip() else None
        except ValueError:
            raise HTTPException(400, "area must be a number")
        if a is not None and a <= 0:
            raise HTTPException(400, "area must be > 0")
        args.append(a); sets.append(f"area=${len(args)}")
    if "areaUnit" in b:
        args.append("m2" if b["areaUnit"] == "m2" else "sqft"); sets.append(f"area_unit=${len(args)}")
    if "package" in b:
        if b["package"] not in PACKAGES:
            raise HTTPException(400, "bad package")
        args.append(b["package"]); sets.append(f"package=${len(args)}")
        k = kind_of(b["package"])
        args.append(k); sets.append(f"kind=${len(args)}")
        # switching pipeline: keep the stage if it exists there, never land on "Closed" by accident
        sets.append(f"stage=case when kind<>${len(args)} then least(stage, {len(STAGES[k]) - 1}) else stage end")
    if "price" in b and u["crm"] != "owner":
        b.pop("price")
    if "partner" in b and u["crm"] != "owner":
        b.pop("partner")
    if "customCommission" in b and u["crm"] != "owner":
        b.pop("customCommission")
    if "price" in b:
        try:
            args.append(max(0.0, float(str(b["price"] or 0).replace(",", "") or 0)))
        except ValueError:
            raise HTTPException(400, "Package price must be a number")
        sets.append(f"package_price=${len(args)}")
    if "paid" in b:  # the deal counts in the month it is paid
        args.append(bool(b["paid"])); sets.append(f"paid=${len(args)}")
        if not b.get("paidAt"):
            sets.append(f"paid_at=case when ${len(args)} then coalesce(paid_at, now()) end")
    if b.get("paidAt"):  # the day the money came in: the deal counts in that month
        args.append(datetime.combine(date.fromisoformat(b["paidAt"]), datetime.min.time().replace(hour=12), DUBAI))
        sets.append(f"paid_at=${len(args)}")
    if "customCommission" in b:  # empty = back to the partner's standard %
        v = str(b["customCommission"] if b["customCommission"] is not None else "").strip()
        try:
            args.append(max(0.0, float(v.replace(",", ""))) if v else None)
        except ValueError:
            raise HTTPException(400, "Custom commission must be a number")
        sets.append(f"custom_commission=${len(args)}")
    nfu = b.pop("nextFollowup", "-")
    for k, col in (("inspectionDate", "inspection_date"), ("reinspectionDate", "reinspection_date")):
        if k in b:
            args.append(date.fromisoformat(b[k]) if b[k] else None); sets.append(f"{col}=${len(args)}")
    if "ownerId" in b:
        args.append(uuid.UUID(b["ownerId"]) if b["ownerId"] else None); sets.append(f"owner_id=${len(args)}")
    for k, col in (("inspectionTime", "inspection_time"), ("reinspectionTime", "reinspection_time")):
        if k in b:
            v = (b[k] or "").strip()[:5] or None
            if v and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
                raise HTTPException(400, "time must be HH:MM")
            args.append(v); sets.append(f"{col}=${len(args)}")
    for keys, col in ((("inspectionDate", "inspectionTime"), "inspection_end"), (("reinspectionDate", "reinspectionTime"), "reinspection_end")):
        if any(k in b for k in keys):
            sets.append(f"{col}=null")  # booked in the CRM: the visit lasts the standard time
    if "inspectorId" in b:
        args.append(uuid.UUID(b["inspectorId"]) if b["inspectorId"] else None); sets.append(f"inspector_id=${len(args)}")
    async with S.pool.acquire() as c, c.transaction():
        if nfu != "-":
            if nfu:
                await new_followup(c, oid, date.fromisoformat(nfu))
            else:
                await c.execute("delete from app.crm_tasks where object_id=$1 and kind='followup' and done_at is null", oid)
            await sync_followup(c, oid)
        if "partner" in b:
            args.append(await partner_id(c, b["partner"])); sets.append(f"partner_id=${len(args)}")
        if not sets:
            return {"ok": True}
        args.append(oid)
        n = await c.execute(f"update app.crm_objects set {', '.join(sets)}, updated_at=now() where id=${len(args)}", *args)
        if n.endswith(" 0"):
            raise HTTPException(404, "object not found")
        if "price" in b or "partner" in b or "customCommission" in b or "package" in b or "ptype" in b:
            await recalc(oid, c)
        if "inspectionDate" in b:
            await c.execute("""insert into app.crm_docs (object_id, kind, done, updated_by) values ($1,'inspection_date',$2,$3)
                               on conflict (object_id, kind) do update set done=excluded.done, updated_at=now()""", oid, bool(b["inspectionDate"]), u["id"])
    if b.get("inspectorId") or b.get("inspectionDate") or b.get("reinspectionDate"):
        asyncio.create_task(notify_visit(oid))
    if "unit" in b or "building" in b:  # the unit is known now: pick up its inspection reports
        asyncio.create_task(sync_reports())
    gcal.push(oid)
    if any(k in b for k in ("client", "price", "package", "building", "unit", "ptype")):  # Care+ agreement follows the deal
        await auto_agreement(oid, u["id"])
    await advance(oid, u["id"])
    return {"ok": True}


def waived_of(o: dict) -> list:
    w = o.get("docs_waived")
    return w if isinstance(w, list) else json.loads(w or "[]")


def close_missing(o: dict) -> list:
    """What still keeps the project from closing: every required paper of every step (waived ones excepted) and the payment."""
    out = gaps(o, 1, len(STAGES[o["kind"]]))
    if not o["paid"]:
        out.append("paid")
    return list(dict.fromkeys(out))


def miss_label(k):
    return {"date": "Inspection date", "paid": "Payment"}.get(k) or DOCS.get(k, k)


def gaps(o: dict, frm: int, to: int) -> list:
    """Required items missing to go from stage frm to stage to. Items the owner waived let the process go on."""
    docs = docs_of(o)
    for k in waived_of(o):
        docs[k] = True
    out = []
    for st in range(frm, to):
        out += [k for k in GATES[o["kind"]].get(st, []) if (not o["inspection_date"] if k == "date" else not docs.get(k))]
    return list(dict.fromkeys(out))


async def set_stage(c, o: dict, to: int, uid, note: str = ""):
    last = len(STAGES[o["kind"]])
    ds = DEFECT_STAGE.get(o["kind"])
    await c.execute("""update app.crm_objects set stage=$1::int, status=$2, closed_at=$3, updated_at=now() where id=$4""",
                    to, "closed" if to == last else "active", datetime.now(timezone.utc) if to == last else None, o["id"])
    if ds and to != ds:  # left that stage: open follow-ups are no longer needed (the rules open them in that stage)
        await c.execute("delete from app.crm_tasks where object_id=$1 and kind='followup' and done_at is null", o["id"])
    await sync_followup(c, o["id"])
    await log_event(c, o["id"], "stage", f"{STAGES[o['kind']][o['stage'] - 1]} → {STAGES[o['kind']][to - 1]}" + note, uid)


async def new_followup(c, oid, due, assignee=None):
    """One open developer follow-up per project: move it if there is one, else add it."""
    due = workday(due)
    n = await c.execute("update app.crm_tasks set due=$2 where object_id=$1 and kind='followup' and done_at is null", oid, due)
    if n.endswith(" 0"):
        await c.execute("""insert into app.crm_tasks (object_id, title, due, assignee_id, kind, auto_key)
                           values ($1, 'Chase the developer on the defects', $2, coalesce($3, (select owner_id from app.crm_objects where id=$1)), 'followup', 'followup')
                           on conflict do nothing""", oid, due, assignee)


async def sync_followup(c, oid):
    """objects.next_followup mirrors the open follow-up task (dashboard, board, calendar and digest read it)."""
    await c.execute("""update app.crm_objects set next_followup=(select min(due) from app.crm_tasks
                       where object_id=$1 and kind='followup' and done_at is null) where id=$1""", oid)


# What moves a project on by itself (never into the last stage: closing stays a person's call).
AUTO = {"handover": {1: "docs", 2: "date", 3: "report_primary", 4: "reinspection", 5: "report_desnag"},
        "inspection": {1: "docs", 2: "report_primary"},
        "care": {1: "docs", 2: "report_primary", 3: "reinspection", 4: "report_desnag"}}


async def advance(oid, uid=None):
    """Move the project forward while the step it is on is complete: documents in → booking; booked → inspection;
    report in → next column; re-inspection booked → re-inspection. Errors are logged, never raised."""
    try:
        for _ in range(6):
            async with S.pool.acquire() as c, c.transaction():
                r = await c.fetchrow(OBJ_SQL + " where o.id=$1 for update of o", oid)
                if not r or r["status"] != "active":
                    return
                o = dict(r)
                step = AUTO[o["kind"]].get(o["stage"])
                if not step or o["stage"] + 1 >= len(STAGES[o["kind"]]):
                    return
                if step == "reinspection":
                    ok = bool(o["reinspection_date"])
                else:
                    ok = not gaps(o, o["stage"], o["stage"] + 1)
                if not ok:
                    return
                await set_stage(c, o, o["stage"] + 1, uid, " · automatically")
    except Exception as e:
        S.log.warning(f"crm advance {oid}: {e!r}")
    finally:
        await auto_tasks(oid)


# ─────────────────────────────── tasks the system sets itself ───────────────────────────────
# Each rule looks at a project and says what has to be done next, by whom and why. The task is opened once,
# kept while the condition holds (with its due date and any reassignment), and closed by itself once it is met.
CLIENT_DOCS = ["passport", "eid", "oqood", "contact", "contract", "details"]
HANDOVER_DOCS = ["dewa", "chiller", "service_charge", "poa", "handover"]


async def setting(key, default=None):
    v = await S.pool.fetchval("select value from app.crm_settings where key=$1", key)
    return (json.loads(v) if isinstance(v, str) else v) if v is not None else default


async def default_manager():
    """Who gets a project's tasks when nobody owns it: the manager chosen in settings, else the only active admin."""
    m = await setting("default_manager")
    if m:
        return uuid.UUID(m)
    return await S.pool.fetchval("""select id from app.inspectors where approved and role='manager' and telegram_id <> all($1::bigint[])
                                    order by created_at limit 1""", list(S.MANAGERS) or [0])


PAY_BEFORE = 2          # days before the inspection the payment task appears
FIRST_CHASE_DAYS = 21   # first developer follow-up: 3 weeks after the first inspection


def first_chase(o):
    return max(today(), (o["inspection_date"] or today()) + timedelta(days=FIRST_CHASE_DAYS))


def wanted_tasks(o: dict) -> dict:
    """auto_key -> (title, note, assignee: 'owner' | 'inspector', due) for what this project needs now."""
    if o["status"] != "active":
        return {}
    kind, st = o["kind"], o["stage"]
    obj = " · ".join(x for x in [o["building"], o["unit"]] if x) or (o["client_name"] or "project")
    miss = set(missing(o)) - set(waived_of(o))
    docs = docs_of(o)
    w = {}
    cl = [k for k in CLIENT_DOCS if k in miss]
    if cl:
        names = ", ".join(DOCS[k] if k != "details" else ("type / area" if "contact" in cl else "phone / e-mail / type / area") for k in cl)
        now_gate = set(GATES[kind].get(st, [])) | ({"details"} if st == 1 else set())
        urgent = any(k in now_gate for k in cl)  # holds the project at this step; else missing from a step it already passed
        w["docs"] = (f"Get from the client: {names}",
                     f"{o['client_name'] or 'Client'} · " + ("needed to move on" if urgent else "missing from an earlier step, file it when you can"),
                     "owner", today() if urgent else today() + timedelta(days=7))
    book_stage = {"handover": 2, "care": 1, "inspection": 1}[kind]
    if st == book_stage and not o["inspection_date"]:
        w["book"] = (f"Book the inspection", "Agree a date with the client and the inspector", "owner", today())
    if o["inspection_date"] and visit_over(o, "snag") and not docs.get("report_primary"):
        w["report1"] = (f"Attach the inspection report", f"Inspection was on {o['inspection_date']:%-d %b}", "inspector",
                        o["inspection_date"] + timedelta(days=1))
    if docs.get("report_primary") and not docs.get("dev_primary"):
        w["dev1"] = (f"Log the defects in {o['developer'] or 'the developer'}'s system", "The report is in; the developer needs the snag list", "owner", today())
    ds = DEFECT_STAGE.get(kind)
    if o["reinspection_date"] and visit_over(o, "desnag") and not docs.get("report_desnag"):
        w["report2"] = (f"Attach the re-inspection report", f"Re-inspection was on {o['reinspection_date']:%-d %b}", "inspector",
                        o["reinspection_date"] + timedelta(days=1))
    if docs.get("report_desnag") and not docs.get("dev_desnag") and kind in ("handover", "care"):
        w["dev2"] = (f"Log the re-inspection in {o['developer'] or 'the developer'}'s system", "Re-inspection report is in", "owner", today())
    if st == len(STAGES[kind]) - 1:  # the "To close" column: get the last papers, then close
        cm = [k for k in close_missing(o) if k != "paid"]  # payment has its own task
        hd = [k for k in cm if k in HANDOVER_DOCS]
        if hd:
            w["handover"] = (f"Handover prep: {', '.join(DOCS[k] for k in hd)}", "Needed before the keys", "owner", today())
        elif cm:
            w["handover"] = (f"To close: {', '.join(miss_label(k) for k in cm)}", "The work is done; these keep the project from closing", "owner", today())
        elif o["paid"]:
            w["close"] = ("Everything is in — close the project", "All papers and the payment are in", "owner", today())
    if not o["paid"]:
        ins = o["inspection_date"]
        if ins and ins - timedelta(days=PAY_BEFORE) <= today():  # money is asked for 2 days before the visit, not weeks ahead
            w["pay"] = (f"Collect the payment", f"{o['client_name'] or 'Client'} has not paid yet · inspection {ins:%-d %b}", "owner",
                        ins - timedelta(days=PAY_BEFORE))
        elif not ins and st > book_stage:
            w["pay"] = (f"Collect the payment", f"{o['client_name'] or 'Client'} has not paid yet", "owner", today())
    if ds and st == ds:
        dev = o["developer"] or "the developer"
        w["followup"] = (f"Chase {dev} on the defects", f"Every {FOLLOWUP_DAYS} days until the re-inspection is booked", "owner", None)
    return w


async def auto_tasks(oid):
    """Bring the project's system tasks in line with its state. Never raises."""
    try:
        r = await S.pool.fetchrow(OBJ_SQL + " where o.id=$1", oid)
        if not r:
            return
        o = dict(r)
        want = wanted_tasks(o)
        mgr = None
        async with S.pool.acquire() as c, c.transaction():
            open_ = {t["auto_key"]: t for t in await c.fetch(
                "select * from app.crm_tasks where object_id=$1 and auto_key is not null and done_at is null for update", oid)}
            # stale generic follow-ups (made before the rules) on projects that left the defect stage
            if "followup" not in want:
                await c.execute("delete from app.crm_tasks where object_id=$1 and kind='followup' and done_at is null", oid)
                open_.pop("followup", None)
            for k, t in open_.items():
                if k == "pay" and k not in want and not o["paid"]:  # not paid, just too early to ask: take it away, do not mark it done
                    await c.execute("delete from app.crm_tasks where id=$1", t["id"])
                elif k not in want:  # the condition is met: done by itself
                    await c.execute("update app.crm_tasks set done_at=now(), result=coalesce(result, 'Done · checked by the CRM') where id=$1", t["id"])
            for k, (title, note, who_, due) in want.items():
                if k in open_:
                    if not open_[k]["assignee_id"]:
                        mgr = mgr or await default_manager()
                    await c.execute("update app.crm_tasks set title=$2, note=$3, assignee_id=coalesce(assignee_id, $4) where id=$1",
                                    open_[k]["id"], title, note, o["owner_id"] or mgr)
                    if k == "followup" and not await c.fetchval("""select 1 from app.crm_tasks where object_id=$1 and auto_key='followup'
                                                                      and done_at is not null and done_by is not null limit 1""", oid):
                        fc = workday(first_chase(o))  # never chased yet: the first chase is 3 weeks after the inspection
                        if open_[k]["due"] < fc and open_[k]["moved"] == 0:
                            await c.execute("update app.crm_tasks set due=$2 where id=$1", open_[k]["id"], fc)
                    elif k == "pay" and due and open_[k]["due"] != due and open_[k]["moved"] == 0:
                        await c.execute("update app.crm_tasks set due=$2 where id=$1", open_[k]["id"], workday(due))
                    continue
                last = await c.fetchrow("""select done_at, done_by from app.crm_tasks where object_id=$1 and auto_key=$2 and done_at is not null
                                           order by done_at desc limit 1""", oid, k)
                if k == "followup":  # next chase FOLLOWUP_DAYS after the last one
                    due = last["done_at"].astimezone(DUBAI).date() + timedelta(days=FOLLOWUP_DAYS) if last else first_chase(o)
                elif last and last["done_by"]:  # a person ticked it off but it is still not true: ask again in 2 days
                    due = max(due, last["done_at"].astimezone(DUBAI).date() + timedelta(days=2))
                aid = o["inspector_id"] if who_ == "inspector" and o["inspector_id"] else o["owner_id"]
                if not aid:
                    mgr = mgr or await default_manager()
                    aid = mgr
                await c.execute("""insert into app.crm_tasks (object_id, title, note, due, assignee_id, kind, auto_key)
                                   values ($1,$2,$3,$4,$5,$6,$7) on conflict do nothing""",
                                oid, title, note, workday(due), aid, "followup" if k == "followup" else "task", k)
            # no work on Sunday: anything that landed there moves to Monday
            await c.execute("update app.crm_tasks set due=due+1 where object_id=$1 and done_at is null and extract(dow from due)=0", oid)
            await sync_followup(c, oid)
    except Exception as e:
        S.log.warning(f"auto tasks {oid}: {e!r}")


async def auto_tasks_all():
    for r in await S.pool.fetch("select id from app.crm_objects where status in ('active','closed') and updated_at > now() - interval '120 days'"):
        await auto_tasks(r["id"])


async def advance_all():
    """Once at start: catch up projects whose step was completed while the server was down or by an import."""
    await asyncio.sleep(25)
    for r in await S.pool.fetch("select id from app.crm_objects where status='active'"):
        await advance(r["id"])


@router.delete("/api/crm/objects/{oid}")
async def delete_object(oid: uuid.UUID, req: Request):
    """Owner: remove a project from the CRM (board, lists, numbers, calendar). Kept in the database, so it can be restored."""
    u = await who(req); need(u, "owner")
    async with S.pool.acquire() as c, c.transaction():
        n = await c.execute("update app.crm_objects set status='cancelled', updated_at=now() where id=$1 and status<>'cancelled'", oid)
        if n.endswith(" 0"):
            raise HTTPException(404, "project not found")
        await c.execute("delete from app.crm_tasks where object_id=$1 and done_at is null", oid)
        await log_event(c, oid, "system", "Project deleted", u["id"])
    n = await gcal.remove_project(oid)  # its visits go off Google Calendar too
    inv = await zoho_remove_project(oid, u["id"])  # and its unpaid invoices off Zoho Books
    return {"ok": True, "calendarRemoved": n, "invoicesRemoved": inv["removed"], "invoicesKept": inv["kept"]}


@router.post("/api/crm/objects/{oid}/stage")
async def move_stage(oid: uuid.UUID, req: Request):
    u = await who(req); need(u, "owner", "admin")
    b = await req.json()
    force = False  # no override: the owner waives single items instead
    async with S.pool.acquire() as c, c.transaction():
        r = await c.fetchrow(OBJ_SQL + " where o.id=$1 for update of o", oid)
        if not r:
            raise HTTPException(404, "object not found")
        o = dict(r); o["docs"] = o["docs"] if isinstance(o["docs"], dict) else json.loads(o["docs"] or "{}")
        last = len(STAGES[o["kind"]])
        to = int(b["to"]) if b.get("to") else o["stage"] + (1 if b.get("dir", 1) > 0 else -1)
        if to < 1 or to > last or to == o["stage"]:
            raise HTTPException(400, "no such stage")
        note = ""
        if to > o["stage"]:  # moving forward: every stage passed must be complete, unless the owner overrides
            gap = close_missing(o) if to == last else gaps(o, o["stage"], to)
            label = miss_label
            if gap and not force:
                raise HTTPException(409, "Missing: " + ", ".join(label(k) for k in gap))
            if gap:
                note = " · OVERRIDE by owner, missing: " + ", ".join(label(k) for k in gap)
        await set_stage(c, o, to, u["id"], note)
    return {"ok": True, "stage": to}


# ─────────────────────────────── documents ───────────────────────────────
MAX_FILE = 25 * 1024 * 1024
DOC_BKT = os.environ.get("CRM_BUCKET", "crm-documents")  # private bucket: passports, contracts, receipts


@router.post("/api/crm/objects/{oid}/docs/{kind}")
async def set_doc(oid: uuid.UUID, kind: str, req: Request):
    u = await who(req); await can_see(u, oid)
    if kind not in DOCS:
        raise HTTPException(400, "unknown document")
    ctype = req.headers.get("content-type", "")
    path = fname = None
    if ctype.startswith("multipart/"):
        form = await req.form()
        f = form.get("file")
        raw = await f.read()
        if not raw:
            raise HTTPException(400, "empty file")
        if len(raw) > MAX_FILE:
            raise HTTPException(413, "file over 25 MB")
        fname = re.sub(r"[\x00-\x1f/\\]+", "_", f.filename or "file").strip()[-120:] or "file"
        ext = re.sub(r"[^a-z0-9]", "", os.path.splitext(fname)[1].lower())[:8]
        path = f"{oid.hex}/{kind}/{uuid.uuid4().hex}" + (f".{ext}" if ext else "")  # storage keys must be plain ASCII
        r = await S.storage_call("POST", f"object/{DOC_BKT}/{path}", content=raw,
                                 headers={"content-type": f.content_type or "application/octet-stream", "x-upsert": "true"})
        if r.status_code >= 300:
            S.log.warning(f"crm upload {oid} {kind}: HTTP {r.status_code} {r.text[:200]}")
            raise HTTPException(502, f"Upload failed, try again ({r.status_code})")
        done = True
    else:
        b = await req.json()
        if "waive" in b:  # owner: let the process continue as if the item were there; it still shows as missing
            need(u, "owner")
            w = bool(b["waive"])
            async with S.pool.acquire() as c, c.transaction():
                await c.execute("""insert into app.crm_docs (object_id, kind, waived, updated_by) values ($1,$2,$3,$4)
                                   on conflict (object_id, kind) do update set waived=excluded.waived, updated_by=excluded.updated_by, updated_at=now()""",
                                oid, kind, w, u["id"])
                await log_event(c, oid, "doc", f"{DOCS[kind]}: " + ("waived by owner" if w else "waive removed, required again"), u["id"])
            await advance(oid, u["id"])
            return {"ok": True}
        if "na" in b:
            if kind not in OPTIONAL:
                raise HTTPException(400, "this item is required")
            na = bool(b["na"])
            async with S.pool.acquire() as c, c.transaction():
                await c.execute("""insert into app.crm_docs (object_id, kind, na, updated_by) values ($1,$2,$3,$4)
                                   on conflict (object_id, kind) do update set na=excluded.na, updated_by=excluded.updated_by, updated_at=now()""",
                                oid, kind, na, u["id"])
                await log_event(c, oid, "doc", f"{DOCS[kind]}: " + ((NA_LABEL.get(kind, "not needed").lower() + (" — no Emirates ID" if kind == "eid" else " for this project")) if na else "needed"), u["id"])
            await advance(oid, u["id"])
            return {"ok": True}
        done = bool(b.get("done"))
        if kind in UPLOAD_ONLY and done:
            raise HTTPException(400, f"{DOCS[kind]}: upload the file to the CRM")
        if kind in FROM_DETAILS:
            raise HTTPException(400, "Fill in the client phone and e-mail (Edit)")
    async with S.pool.acquire() as c, c.transaction():
        if kind in UPLOAD_ONLY and not path and not done:
            await c.execute("update app.crm_docs set done=false, path=null, filename=null, updated_by=$3, updated_at=now() where object_id=$1 and kind=$2",
                            oid, kind, u["id"])
            await log_event(c, oid, "doc", f"{DOCS[kind]}: file removed", u["id"])
            return {"ok": True}
        if path:
            await c.execute("""insert into app.crm_docs (object_id, kind, done, path, filename, updated_by) values ($1,$2,true,$3,$4,$5)
                               on conflict (object_id, kind) do update set done=true, path=excluded.path, filename=excluded.filename,
                               updated_by=excluded.updated_by, updated_at=now()""", oid, kind, path, fname, u["id"])
        else:
            await c.execute("""insert into app.crm_docs (object_id, kind, done, updated_by) values ($1,$2,$3,$4)
                               on conflict (object_id, kind) do update set done=excluded.done, updated_by=excluded.updated_by, updated_at=now()""",
                            oid, kind, done, u["id"])
        await log_event(c, oid, "doc", f"{DOCS[kind]}: " + (f"uploaded {fname}" if path else ("done" if done else "unchecked")), u["id"])
    read = []
    if path and kind in READ_FROM:  # passport / EID / Oqood: read it for the agreement
        mime = f.content_type or ("application/pdf" if fname.lower().endswith(".pdf") else "image/jpeg")
        read = await read_and_fill(oid, kind, raw, mime, u["id"])
    await advance(oid, u["id"])
    return {"ok": True, "read": read}


@router.get("/api/crm/objects/{oid}/docs/{kind}/file")
async def get_doc(oid: uuid.UUID, kind: str, req: Request):
    u = await who(req); await can_see(u, oid)
    d = await S.pool.fetchrow("select path, filename from app.crm_docs where object_id=$1 and kind=$2", oid, kind)
    p = d["path"] if d else None
    if not p:
        raise HTTPException(404, "no file")
    if p.startswith("url:"):
        links = p[4:].split("\n")
        return {"url": links[0], "urls": links}
    r = await S.storage_call("POST", f"object/sign/{DOC_BKT}", json={"expiresIn": 600, "paths": [p]})
    x = (r.json() or [{}])[0] if r.status_code < 300 else {}
    url = x.get("signedURL") or x.get("signedUrl")
    if not url:
        raise HTTPException(502, "storage")
    url = url if url.startswith("http") else f"{S._SUPA}/storage/v1{url}"
    if req.query_params.get("download"):  # storage sends it as an attachment with this name
        url += ("&" if "?" in url else "?") + "download=" + urllib.parse.quote(d["filename"] or "file")
    return {"url": url, "name": d["filename"]}


# ─────────────────────────────── activity ───────────────────────────────
@router.post("/api/crm/objects/{oid}/events")
async def add_event(oid: uuid.UUID, req: Request):
    """A comment (optionally with photos / files) or a logged follow-up."""
    u = await who(req); await can_see(u, oid)
    files = []
    if req.headers.get("content-type", "").startswith("multipart/"):
        form = await req.form()
        b = {"body": form.get("body") or "", "kind": form.get("kind") or "comment", "channel": form.get("channel")}
        ups = [f for f in form.getlist("files") if getattr(f, "filename", None)][:10]
        for f in ups:
            raw = await f.read()
            if not raw:
                continue
            if len(raw) > MAX_FILE:
                raise HTTPException(413, f"{f.filename}: file over 25 MB")
            name = re.sub(r"[\x00-\x1f/\\]+", "_", f.filename or "file").strip()[-120:] or "file"
            ext = re.sub(r"[^a-z0-9]", "", os.path.splitext(name)[1].lower())[:8]
            path = f"{oid.hex}/comments/{uuid.uuid4().hex}" + (f".{ext}" if ext else "")
            r = await S.storage_call("POST", f"object/{DOC_BKT}/{path}", content=raw,
                                     headers={"content-type": f.content_type or "application/octet-stream", "x-upsert": "true"})
            if r.status_code >= 300:
                raise HTTPException(502, f"Upload failed, try again ({r.status_code})")
            files.append({"path": path, "name": name, "type": f.content_type or ""})
    else:
        b = await req.json()
    body = clean(b.get("body"), 2000)
    kind = "followup" if b.get("kind") == "followup" else "comment"
    if not body and not files:
        raise HTTPException(400, "empty")
    ch = clean(b.get("channel"), 20) if kind == "followup" else None
    async with S.pool.acquire() as c, c.transaction():
        await c.execute("insert into app.crm_events (object_id, kind, channel, body, created_by, files) values ($1,$2,$3,$4,$5,$6)",
                        oid, kind, ch, body, u["id"], files)
        await c.execute("update app.crm_objects set updated_at=now() where id=$1", oid)
    return {"ok": True}


# ─────────────────────────────── client agreement (PDF from the deal card) ───────────────────────────────
CONTRACT_FIELDS = ["name", "passport_no", "emirates_id", "address", "community", "tower", "emirate", "developer_legal",
                   "title_deed", "handover_date", "signatory"]
# which document each detail is read from (the manager only uploads the documents)
READ_FROM = {"passport": ["name", "passport_no"], "eid": ["emirates_id", "name"],
             "oqood": ["title_deed", "developer_legal", "community", "tower", "emirate", "name"]}


async def contract_data(oid) -> dict:
    """What the agreement will say: the deal's details plus what was typed for the agreement (overrides)."""
    o = await S.pool.fetchrow("select * from app.crm_objects where id=$1", oid)
    if not o:
        raise HTTPException(404, "project not found")
    k = o["contract"] or {}
    if isinstance(k, str):
        k = json.loads(k)
    from . import contract_pdf as C
    g = lambda f, dflt="": (k.get(f) if k.get(f) not in (None, "") else dflt)
    return {
        "package": C.PKG.get(o["package"], "care"), "kind": o["kind"], "price": float(o["package_price"] or 0),
        "name": g("name", C.latin(o["client_name"] or "")), "phone": C.phone(o["client_phone"]), "email": C.email(o["client_email"]),
        "passport_no": g("passport_no"), "emirates_id": g("emirates_id"), "address": g("address"),
        "building": o["building"] or "", "unit": o["unit"] or "", "ptype": o["ptype"] or "",
        "community": g("community"), "tower": g("tower"),
        "emirate": _emirate(g("emirate"), " ".join(x or "" for x in (o["building"], g("community"), g("tower"), o["developer"], g("developer_legal")))),
        "developer": o["developer"] or "", "developer_legal": g("developer_legal"), "title_deed": g("title_deed"),
        "handover_date": _month_ahead(), "signatory": g("signatory"), "date": C.today(),
    }


# where the property is, when nothing says it outright: areas and developers outside Dubai
EMIRATE_HINTS = [
    ("Abu Dhabi", ["abu dhabi", "zayed city", "casares", "bloom living", "aldar", "reeman", "saadiyat", "yas island", "al reem", "reem island",
                   "al raha", "masdar", "al reef", "hudayriyat", "jubail", "al ghadeer", "mamsha", "al shamkha", "al maryah", "ramhan",
                   "fahid", "al jurf", "khalifa city", "mbz city", "al bateen", "imkan", "modon"]),
    ("Sharjah", ["sharjah", "maryam island", "mesk residences", "aljada", "tilal city", "arada", "al zahia", "muwaileh", "hayyan", "al mamsha", "masaar"]),
    ("Ras Al Khaimah", ["ras al khaimah", "rak", "al marjan", "mina al arab"]),
    ("Ajman", ["ajman"]),
    ("Umm Al Quwain", ["umm al quwain", "uaq"]),
    ("Fujairah", ["fujairah"]),
]


def _emirate(saved: str, text: str) -> str:
    """The emirate in the agreement: what was read from the documents, else guessed from the building / area / developer, else Dubai."""
    s = (saved or "").strip()
    if s:
        low = s.lower()
        for name, _ in EMIRATE_HINTS + [("Dubai", [])]:
            if name.lower() in low or low in name.lower():
                return name
        return s.title()
    low = f" {text.lower()} "
    for name, keys in EMIRATE_HINTS:
        if any(re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", low) for k in keys):
            return name
    return "Dubai"


def _month_ahead() -> str:
    """Handover date in the agreement: always one month from today (Dubai)."""
    d = today()
    y, m = (d.year + (d.month == 12), d.month % 12 + 1)
    import calendar
    return f"{date(y, m, min(d.day, calendar.monthrange(y, m)[1])):%-d %b %Y}"


def contract_json(c: dict) -> dict:
    """The package's input (schema.json) from contract_data()."""
    from . import contract_pdf as C
    kind = "Townhouse" if c["ptype"] == "Townhouse" else "Villa" if "villa" in c["ptype"].lower() else "Unit"
    bld = re.sub(r"\s*\(\s*" + re.escape(c["emirate"]) + r"\s*\)", "", c["building"], flags=re.I).strip(" ,")  # "… (Abu Dhabi)" + ", Abu Dhabi"
    line = ", ".join(x for x in [f"{kind} {c['unit']}" if c["unit"] else "", bld, c["community"], c["emirate"]] if x)
    price = c["price"]
    return {"package": c["package"], "fee": round(price / 1.05, 2) if price else None, "total": price or None, "date": c["date"],
            "signatory": c["signatory"],
            "client": {"name": c["name"], "phone": c["phone"], "email": c["email"], "passport_no": c["passport_no"],
                       "emirates_id": c["emirates_id"], "address": c["address"] or c["email"]},
            "property": {"line": line, "project": c["building"], "unit": c["unit"], "tower": c["tower"], "community": c["community"],
                         "developer": _dev(c["developer_legal"] or c["developer"]), "title_deed": c["title_deed"],
                         "handover_date": c["handover_date"]}}


def _dev(s: str) -> str:
    """Developer's legal name without the branch note: "X DEVELOPMENT L.L.C (BR OF Y (L.L.C))" → "X DEVELOPMENT L.L.C"."""
    s = re.sub(r"\s*\(\s*(BR|BRANCH)\b.*$", "", s or "", flags=re.I).strip(" ,")
    return re.sub(r"\s+", " ", s)


async def contract_fill(oid, det, overwrite=False) -> list:
    """Details read from a passport / Emirates ID / Oqood go to the agreement (a new upload of that document replaces them).
    Returns the field names filled (never the values: personal data stays out of logs and chat)."""
    if not isinstance(det, dict):
        return []
    det = {k: clean(str(v), 120) for k, v in det.items() if k in CONTRACT_FIELDS and isinstance(v, str) and v.strip()}
    if not det:
        return []
    cur = await S.pool.fetchval("select contract from app.crm_objects where id=$1", oid) or {}
    if isinstance(cur, str):
        cur = json.loads(cur)
    new = {k: v for k, v in det.items() if overwrite or not (cur.get(k) or "").strip()}
    if new:
        await S.pool.execute("update app.crm_objects set contract = contract || $2::jsonb where id=$1", oid, new)
    names = {"name": "name", "passport_no": "passport No.", "emirates_id": "Emirates ID", "title_deed": "Oqood No.",
             "developer_legal": "developer", "community": "community", "tower": "tower", "emirate": "emirate", "handover_date": "handover date"}
    return [names.get(k, k) for k in new]


async def store_generated(oid, kind: str, raw: bytes, fname: str, uid):
    path = f"{oid.hex}/{kind}-{uuid.uuid4().hex[:8]}.pdf"
    r = await S.storage_call("POST", f"object/{DOC_BKT}/{path}", content=raw,
                             headers={"content-type": "application/pdf", "x-upsert": "true"})
    if r.status_code >= 300:
        raise HTTPException(502, f"Upload failed, try again ({r.status_code})")
    async with S.pool.acquire() as c, c.transaction():
        await c.execute("""insert into app.crm_docs (object_id, kind, done, path, filename, updated_by) values ($1,$2,true,$3,$4,$5)
                           on conflict (object_id, kind) do update set done=true, path=excluded.path, filename=excluded.filename,
                           updated_by=excluded.updated_by, updated_at=now()""", oid, kind, path, fname, uid)
        await log_event(c, oid, "doc", f"{DOCS[kind]}: {fname}", uid)


MISSING_HOW = {"client.name": "client name", "client.phone": "client phone", "client.email": "client e-mail", "fee": "price",
               "property": "building and unit", "client.passport_no": "passport", "client.address": "client e-mail",
               "property.project": "building", "property.unit": "unit", "property.community": "Oqood (area)",
               "property.developer": "Oqood (developer)", "property.title_deed": "Oqood"}


async def make_agreement(oid, uid, quiet=False) -> dict:
    """Build the agreement and store it in the project's documents ("Agreement (to sign)").
    Returns {ok: False, missing: [what to add]} when something is not there yet."""
    from . import contract_pdf as C
    c = await contract_data(oid)
    raw, info = await asyncio.to_thread(C.contract, contract_json(c))
    if not raw:
        miss = list(dict.fromkeys(MISSING_HOW.get(m, m) for m in info["missing"]))
        return {"ok": False, "missing": miss, "package": info["package"]}
    tag = " ".join(x for x in [c["building"], c["unit"]] if x) or c["name"]
    tag = re.sub(r"[-_/\\]+", " ", tag).strip()
    fname = f"Agreement {tag}.pdf"
    await store_generated(oid, "contract_draft", raw, fname, uid)
    asyncio.create_task(auto_invoice(oid, uid))  # the agreement goes out with its invoice
    return {"ok": True, "files": [(fname, raw)], "package": info["package"]}


async def read_and_fill(oid, kind: str, raw: bytes, mime: str, uid) -> list:
    """A passport / Emirates ID / Oqood was uploaded: the model reads it, the agreement details are filled from it,
    and once everything is there the agreement is made by itself. Returns the names of what was read."""
    from . import inbox
    if kind not in READ_FROM or not inbox.enabled():
        return []
    try:
        det = await asyncio.wait_for(inbox.read_details(raw, mime, kind), 60)
    except Exception as e:
        S.log.warning(f"agreement details {kind}: {type(e).__name__}")
        return []
    det = {k: v for k, v in det.items() if k in READ_FROM[kind]}
    if det.get("name", "").isupper():  # IVAN PETROV → Ivan Petrov
        det["name"] = det["name"].title()
    got = await contract_fill(oid, det, overwrite=True)
    if got:
        async with S.pool.acquire() as c:
            await log_event(c, oid, "doc", f"{DOCS[kind]}: read for the agreement — {', '.join(got)}", uid)
    await auto_agreement(oid, uid)
    return got


async def read_unread(oid, uid):
    """Passports / Oqoods uploaded before the agreement existed (or read nothing): read them now."""
    cur = await S.pool.fetchval("select contract from app.crm_objects where id=$1", oid) or {}
    if isinstance(cur, str):
        cur = json.loads(cur)
    marker = {"passport": "passport_no", "eid": "emirates_id", "oqood": "title_deed"}
    rows = await S.pool.fetch("select kind, path, filename from app.crm_docs where object_id=$1 and kind = any($2::text[]) and path is not null",
                              oid, [k for k, f in marker.items() if not (cur.get(f) or "").strip()])
    for r in rows:
        got = await S.storage_call("GET", f"object/authenticated/{DOC_BKT}/{r['path']}")
        if got.status_code >= 300:
            continue
        fn = (r["filename"] or r["path"]).lower()
        mime = "application/pdf" if fn.endswith(".pdf") else "image/png" if fn.endswith(".png") else "image/webp" if fn.endswith(".webp") else "image/jpeg"
        from . import inbox
        if not inbox.enabled():
            return
        try:
            det = await asyncio.wait_for(inbox.read_details(got.content, mime, r["kind"]), 60)
        except Exception as e:
            S.log.warning(f"agreement details {r['kind']}: {type(e).__name__}")
            continue
        det = {k: v for k, v in det.items() if k in READ_FROM[r["kind"]]}
        if det.get("name", "").isupper():
            det["name"] = det["name"].title()
        names = await contract_fill(oid, det, overwrite=True)
        if names:
            async with S.pool.acquire() as c:
                await log_event(c, oid, "doc", f"{DOCS[r['kind']]}: read for the agreement — {', '.join(names)}", uid)


async def auto_agreement(oid, uid):
    """Care+: once the passport and Oqood are read and phone, e-mail and price are in, the agreement is (re)made by itself."""
    if await S.pool.fetchval("select package from app.crm_objects where id=$1", oid) != "Care+":
        return
    if not await S.pool.fetchval("select count(*) = 2 from app.crm_docs where object_id=$1 and kind in ('passport','oqood') and path is not null", oid):
        return
    try:
        await make_agreement(oid, uid, quiet=True)
    except Exception as e:
        S.log.warning(f"auto agreement: {type(e).__name__}")


@router.get("/api/crm/objects/{oid}/contract")
async def get_contract(oid: uuid.UUID, req: Request):
    """What was read from the documents for the agreement (to check or correct), and what is still missing."""
    u = await who(req); need(u, "owner", "admin")
    from . import contract_pdf as C
    c = await contract_data(oid)
    j = contract_json(c)
    miss = list(dict.fromkeys(MISSING_HOW.get(m, m) for m in C.MC.missing(j, c["package"])))
    return {"package": c["package"], "fields": {k: c[k] for k in CONTRACT_FIELDS}, "missing": miss,
            "propertyLine": C.MC.property_line(j["property"])}


@router.post("/api/crm/objects/{oid}/contract")
async def post_contract(oid: uuid.UUID, req: Request):
    """Correct a detail that was read wrong ({fields}), or make the agreement now ({generate: true})."""
    u = await who(req); need(u, "owner", "admin")
    b = await req.json()
    f = {k: clean(str(v), 200) for k, v in (b.get("fields") or {}).items() if k in CONTRACT_FIELDS and v is not None}
    if f:
        await S.pool.execute("update app.crm_objects set contract = contract || $2::jsonb, updated_at=now() where id=$1", oid, f)
    if not b.get("generate"):
        return {"ok": True}
    await read_unread(oid, u["id"])
    try:
        r = await make_agreement(oid, u["id"])
    except HTTPException:
        raise
    except Exception as e:
        S.log.exception("agreement build failed")
        raise HTTPException(500, f"Could not make the agreement ({type(e).__name__}). Tell the owner.")
    r.pop("files", None)
    return r


@router.get("/api/crm/objects/{oid}/events/{eid}/files/{i}")
async def event_file(oid: uuid.UUID, eid: uuid.UUID, i: int, req: Request):
    u = await who(req); await can_see(u, oid)
    fs = await S.pool.fetchval("select files from app.crm_events where id=$1 and object_id=$2", eid, oid)
    if not fs or not (0 <= i < len(fs)):
        raise HTTPException(404, "no file")
    r = await S.storage_call("POST", f"object/sign/{DOC_BKT}", json={"expiresIn": 600, "paths": [fs[i]["path"]]})
    x = (r.json() or [{}])[0] if r.status_code < 300 else {}
    url = x.get("signedURL") or x.get("signedUrl")
    if not url:
        raise HTTPException(502, "storage")
    return {"url": url if url.startswith("http") else f"{S._SUPA}/storage/v1{url}"}


# ─────────────────────────────── tasks + calendar ───────────────────────────────
def task_ser(t):
    return {"id": t["id"].hex, "objectId": t["object_id"].hex if t["object_id"] else None, "title": t["title"], "due": iso(t["due"]),
            "kind": t["kind"], "result": t["result"], "channel": t["channel"], "note": t.get("note") if hasattr(t, "get") else t["note"],
            "auto": t["auto_key"], "created": iso(t["created_at"].astimezone(DUBAI).date()) if t["created_at"] else None,
            "doneAt": iso(t["done_at"].astimezone(DUBAI).date()) if t["done_at"] else None,
            "assignee": t["name"], "assigneeId": t["assignee_id"].hex if t["assignee_id"] else None, "done": bool(t["done_at"]),
            "moved": t["moved"] if "moved" in t.keys() else 0, "moveReason": t["move_reason"] if "move_reason" in t.keys() else None}


@router.get("/api/crm/tasks")
async def tasks(req: Request, mine: int = 0):
    u = await who(req)
    if u["crm"] == "partner":
        rows = await S.pool.fetch("""select t.*, x.name, o.building, o.unit from app.crm_tasks t
                                     left join app.inspectors x on x.id=t.assignee_id join app.crm_objects o on o.id=t.object_id
                                     where t.done_at is null and o.partner_id=$1 and t.auto_key is distinct from 'pay' order by t.due limit 500""", u["partner_id"])
        return {"tasks": [{**task_ser(t), "object": f"{t['building']} · {t['unit']}"} for t in rows]}
    only_me = mine or u["crm"] == "inspector"
    rows = await S.pool.fetch(f"""select t.*, x.name, o.building, o.unit, o.client_name, o.stage, o.kind okind from app.crm_tasks t
                                 left join app.inspectors x on x.id=t.assignee_id left join app.crm_objects o on o.id=t.object_id
                                 where t.done_at is null {"and t.assignee_id=$1" if only_me else ""} order by t.due, t.created_at limit 800""",
                              *([u["id"]] if only_me else []))
    done = await S.pool.fetch(f"""select t.*, x.name, o.building, o.unit from app.crm_tasks t
                                  left join app.inspectors x on x.id=t.done_by left join app.crm_objects o on o.id=t.object_id
                                  where t.done_at > now() - interval '24 hours' {"and t.done_by=$1" if only_me else ""}
                                  order by t.done_at desc limit 50""", *([u["id"]] if only_me else []))
    team = [] if u["crm"] == "inspector" else [{"id": r["id"].hex, "name": r["name"], "role": r["role"]} for r in await S.pool.fetch(
        "select id, name, role from app.inspectors where approved order by role, name")]
    obj = lambda t: f"{t['building']} · {t['unit']}" if t["building"] else None
    return {"tasks": [{**task_ser(t), "object": obj(t), "client": t["client_name"],
                       "stageName": STAGES[t["okind"]][t["stage"] - 1] if t["okind"] else None} for t in rows],
            "doneToday": [{**task_ser(t), "object": obj(t), "doneBy": t["name"], "doneById": t["done_by"].hex if t["done_by"] else None} for t in done], "team": team}


@router.post("/api/crm/assist")
async def assist(req: Request):
    """Quick bar: 'called Emaar, fix by 10 Jan, chase on the 12th' → the changes to confirm. Text in JSON, or a voice recording."""
    u = await who(req); need(u, "owner", "admin", "inspector")
    from . import inbox
    try:
        if (req.headers.get("content-type") or "").startswith("multipart/"):
            f = (await req.form()).get("audio")
            raw = await f.read() if f else b""
            if len(raw) > 20 * 1024 * 1024:
                raise HTTPException(413, "recording is over 20 MB")
            return await inbox.web_plan("", u, raw, getattr(f, "filename", None) or "voice.webm")
        return await inbox.web_plan((await req.json()).get("text", ""), u)
    except RuntimeError as e:
        raise HTTPException(503, str(e))


@router.post("/api/crm/assist/{pid}")
async def assist_apply(pid: str, req: Request):
    u = await who(req); need(u, "owner", "admin", "inspector")
    from . import inbox
    try:
        return await inbox.web_apply(pid, u)
    except KeyError:
        raise HTTPException(410, "This suggestion expired — say it again")


@router.post("/api/crm/tasks")
async def add_task(req: Request):
    u = await who(req)
    return await do_add_task(await req.json(), u)


async def do_add_task(b: dict, u: dict):
    title = clean(b.get("title"), 300)
    if not title or not b.get("due"):
        raise HTTPException(400, "title and due date are required")
    oid = uuid.UUID(b["objectId"]) if b.get("objectId") else None
    if oid:
        await can_see(u, oid)
    aid = uuid.UUID(b["assigneeId"]) if b.get("assigneeId") else u["id"]
    if u["crm"] == "inspector" and aid != u["id"]:
        raise HTTPException(403, "inspectors can only add tasks for themselves")
    due = workday(date.fromisoformat(b["due"]))
    tid = await S.pool.fetchval("insert into app.crm_tasks (object_id, title, due, assignee_id, created_by) values ($1,$2,$3,$4,$5) returning id",
                                oid, title, due, aid, u["id"])
    if aid != u["id"]:
        asyncio.create_task(notify_task(tid))
    return {"id": tid.hex}


@router.patch("/api/crm/tasks/{tid}")
async def patch_task(tid: uuid.UUID, req: Request):
    u = await who(req)
    return await do_patch_task(tid, await req.json(), u)


async def do_patch_task(tid: uuid.UUID, b: dict, u: dict):
    t = await S.pool.fetchrow("select * from app.crm_tasks where id=$1", tid)
    if not t:
        raise HTTPException(404, "task not found")
    if u["crm"] == "inspector" and t["assignee_id"] != u["id"]:
        raise HTTPException(403, "not your task")
    result = clean(b.get("result"), 2000)
    ch = clean(b.get("channel"), 20)
    nxt = workday(date.fromisoformat(b["next"])) if b.get("next") else None
    async with S.pool.acquire() as c, c.transaction():
        if "done" in b:
            await c.execute("""update app.crm_tasks set done_at=case when $1 then now() end, done_by=case when $1 then $3::uuid end,
                               result=case when $1 then $4 end, channel=case when $1 then $5 end where id=$2""",
                            bool(b["done"]), tid, u["id"], result or None, ch or None)
            if t["object_id"] and b["done"]:
                if t["kind"] == "followup":
                    await log_event(c, t["object_id"], "followup", result or "Follow-up done", u["id"], ch or None)
                else:
                    await log_event(c, t["object_id"], "system", f"Task done: {t['title']}" + (f" — {result}" if result else ""), u["id"])
            if b["done"]:
                o = await c.fetchrow("select kind, stage, status from app.crm_objects where id=$1", t["object_id"]) if t["object_id"] else None
                if not nxt and t["kind"] == "followup" and o and o["status"] == "active" and o["stage"] == DEFECT_STAGE.get(o["kind"]):
                    nxt = workday(today() + timedelta(days=FOLLOWUP_DAYS))  # still waiting on the developer: next chase
                if nxt:
                    await c.execute("""insert into app.crm_tasks (object_id, title, note, due, assignee_id, kind, created_by, auto_key)
                                       values ($1,$2,$3,$4,$5,$6,$7,$8) on conflict do nothing""",
                                    t["object_id"], t["title"], t["note"], nxt, t["assignee_id"], t["kind"], u["id"], t["auto_key"])
        if "due" in b:
            nd = workday(date.fromisoformat(b["due"]))
            later = nd > max(t["due"], today())
            reason = clean(b.get("reason"), 300)
            if later and not reason:
                raise HTTPException(400, "Say why it moves")
            if later:
                await c.execute("update app.crm_tasks set due=$1, moved=moved+1, move_reason=$3 where id=$2", nd, tid, reason)
                if t["object_id"]:
                    await log_event(c, t["object_id"], "system", f"Moved «{t['title']}» to {nd.strftime('%d %b')} — {reason}", u["id"])
            else:
                await c.execute("update app.crm_tasks set due=$1 where id=$2", nd, tid)
        if b.get("assigneeId") and u["crm"] in ("owner", "admin"):
            await c.execute("update app.crm_tasks set assignee_id=$1 where id=$2", uuid.UUID(b["assigneeId"]), tid)
        if t["object_id"]:
            await sync_followup(c, t["object_id"])
    if b.get("assigneeId") and u["crm"] in ("owner", "admin") and uuid.UUID(b["assigneeId"]) != u["id"]:
        asyncio.create_task(notify_task(tid))
    if t["object_id"]:
        await auto_tasks(t["object_id"])
    return {"ok": True, "next": iso(nxt) if nxt else None}


# ─────────────────────────────── day plan: what to do when, around the visits ───────────────────────────────
WORK_FROM, WORK_TO = 9 * 60, 19 * 60
TASK_MIN = {"pay": 10, "book": 15, "report1": 20, "report2": 20, "dev1": 25, "dev2": 25, "followup": 10, "docs": 10,
            "handover": 30, "close": 10, None: 15}
PLAN_PRI = {"pay": 0, "book": 1, "report1": 2, "report2": 2, "dev1": 3, "dev2": 3, "followup": 4, "docs": 5, "handover": 5, "close": 6}
_plan_ai = {}  # (person, day, task ids) -> (time, ai text)


def _mins(s):
    try:
        h, m = str(s).strip()[:5].split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return None


def _hm(m):
    return f"{m // 60:02d}:{m % 60:02d}"


async def _plan_explain(person, day, items, visits, overflow):
    """Haiku: one line on the shape of the day, and for each task why now + how to do it fast."""
    from . import inbox
    if not inbox.enabled() or not items:
        return {}
    key = (person, day.isoformat(), tuple(x["id"] for x in items), tuple(x["id"] for x in overflow))
    hit = _plan_ai.get(key)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    items = (items + overflow)[:15]  # explain the first cards of the queue, fitting today or not
    facts = {"visits": [{"from": v["from"], "to": v["to"], "what": v["title"]} for v in visits],
             "plan": [{"id": x["id"], "at": x.get("from"), "task": x["title"], "project": x.get("object"), "note": x.get("note"),
                       "days_late": x["late"], "moved_before": x.get("moved") or 0} for x in items],
             "does_not_fit": [{"task": x["title"], "project": x.get("object")} for x in overflow]}
    tool = {"name": "day_plan", "description": "Explain the day plan", "input_schema": {"type": "object", "properties": {
        "summary": {"type": "string", "description": "1-2 short sentences: the shape of the day and the one thing that matters most"},
        "items": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "why": {"type": "string", "description": "why now, max 80 chars"},
            "tip": {"type": "string", "description": "how to get it done fast: who to call / what to send / what to say, max 120 chars"}},
            "required": ["id", "why", "tip"]}}}, "required": ["summary", "items"]}}
    import httpx
    if inbox._ai is None:
        inbox._ai = httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10))
    try:
        r = await inbox._ai.post("https://api.anthropic.com/v1/messages", json={
            "model": inbox.MODEL, "max_tokens": 1800, "tools": [tool], "tool_choice": {"type": "tool", "name": "day_plan"},
            "messages": [{"role": "user", "content": "You plan the working day of someone at Snaggit, a Dubai property snagging company "
                          "(inspections of new apartments before handover, chasing developers to fix defects, collecting client documents and payments). "
                          "English, plain and short. Never invent facts beyond the JSON.\n" + json.dumps(facts, ensure_ascii=False, default=str)}]},
            headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
        if r.status_code >= 300:
            raise RuntimeError(f"HTTP {r.status_code}")
        out = next((b.get("input") or {} for b in r.json().get("content", []) if b.get("type") == "tool_use"), {})
        res = {"summary": out.get("summary"), "items": {i.get("id"): i for i in out.get("items", []) if i.get("id")}}
        _plan_ai[key] = (time.time(), res)
        if len(_plan_ai) > 200:
            _plan_ai.clear()
        return res
    except Exception as ex:
        S.log.warning(f"plan AI: {ex!r}")
        return {}


WHY = {"pay": "Money first — the client has not paid yet", "book": "Nothing moves until the visit is booked",
       "report1": "The visit is done; the client waits for the report", "report2": "The re-inspection is done; send the report",
       "dev1": "Defects must be in the developer's system before they start", "dev2": "Log the re-inspection so the developer fixes the rest",
       "followup": "Keep the developer moving on the defects", "docs": "Missing papers hold the project", "handover": "Handover is close — papers decide the date",
       "close": "Everything is in — close it and free the pipeline"}


@router.get("/api/crm/plan")
async def day_plan(req: Request, p: str = "me", day: str = "", later: str = ""):
    u = await who(req)
    if u["crm"] not in ("owner", "admin", "inspector"):
        raise HTTPException(403, "not allowed")
    pid = u["id"] if p in ("", "me") or u["crm"] == "inspector" else uuid.UUID(p)
    d = date.fromisoformat(day) if day else today()
    person = await S.pool.fetchrow("select id, name from app.inspectors where id=$1", pid)
    if not person:
        raise HTTPException(404, "no such person")
    now = datetime.now(DUBAI)
    start = max(WORK_FROM, (now.hour * 60 + now.minute + 4) // 5 * 5) if d == now.date() else WORK_FROM
    # busy: their visits (with the drive there and back) and other calendar events
    visits = []
    for r in await S.pool.fetch("""select o.id, o.building, o.unit, o.ptype, v.k, v.t, v.e from app.crm_objects o,
                                     lateral (values ('Inspection', o.inspection_date, o.inspection_time, o.inspection_end),
                                                     ('Re-inspection', o.reinspection_date, o.reinspection_time, o.reinspection_end)) v(k, dd, t, e)
                                   where o.status='active' and o.inspector_id=$1 and v.dd=$2""", pid, d):
        a = _mins(r["t"])
        b = _mins(r["e"])
        if a is None:
            a, b, note = 10 * 60, 13 * 60, "time not set — keeping 10:00–13:00"
        else:
            b, note = b or a + (180 if r["k"] == "Inspection" else 120), None
        visits.append({"id": r["id"].hex, "from": _hm(a), "to": _hm(b), "a": a - 45, "b": b + 30, "title": f"{r['k']} · {r['building']} · {r['unit']}",
                       "ptype": r["ptype"], "note": note, "objectId": r["id"].hex, "type": "visit"})
    busy = sorted(visits, key=lambda x: x["a"])  # only CRM visits; Google Calendar is not read
    # free windows
    free, cur = [], start
    for x in busy:
        if x["a"] > cur:
            free.append([cur, min(x["a"], WORK_TO)])
        cur = max(cur, x["b"])
    if cur < WORK_TO:
        free.append([cur, WORK_TO])
    free = [w for w in free if w[1] - w[0] >= 10]
    # what to do: their open tasks due by that day, most urgent first
    rows = await S.pool.fetch("""select t.*, o.building, o.unit, o.client_name, o.client_phone, o.developer from app.crm_tasks t
                                 left join app.crm_objects o on o.id=t.object_id
                                 where t.done_at is null and t.assignee_id=$1 and t.due <= $2""", pid, d)
    lat = set(x for x in later.split(",") if x)
    rows = sorted(rows, key=lambda r: (r["id"].hex in lat, -min((d - r["due"]).days, 30) // 7, PLAN_PRI.get(r["auto_key"], 2), r["due"]))
    items, overflow = [], []
    wins = [list(w) for w in free]
    for r in rows:
        need = TASK_MIN.get(r["auto_key"], 15)
        w = next((w for w in wins if w[1] - w[0] >= need), None)
        x = {"id": r["id"].hex, "title": r["title"].split(" — ")[0], "note": r["note"], "auto": r["auto_key"], "kind": r["kind"],
             "object": f"{r['building']} · {r['unit']}" if r["building"] else None, "objectId": r["object_id"].hex if r["object_id"] else None,
             "late": (d - r["due"]).days, "mins": need, "moved": r["moved"] if "moved" in r.keys() else 0,
             "moveReason": r["move_reason"] if "move_reason" in r.keys() else None,
             "phone": r["client_phone"] if r["auto_key"] in ("pay", "docs", "book", "handover") else None, "client": r["client_name"]}
        if not w:
            overflow.append(x)
            continue
        x["a"], x["b"] = w[0], w[0] + need
        x["from"], x["to"] = _hm(x["a"]), _hm(x["b"])
        w[0] += need
        items.append(x)
    ai = await _plan_explain(person["id"].hex, d, items, visits, overflow)
    for x in items + overflow:
        e = (ai.get("items") or {}).get(x["id"]) or {}
        x["why"] = e.get("why") or WHY.get(x["auto"], "Due " + ("today" if x["late"] <= 0 else f"{x['late']} d ago"))
        x["tip"] = e.get("tip")
    # timeline: visits, busy, tasks and the free time left
    tl = [dict(v, a=_mins(v["from"]), b=_mins(v["to"])) for v in busy] + [dict(x, type="task") for x in items]
    tl.sort(key=lambda x: x["a"])
    left = sum(w[1] - w[0] for w in wins)
    for w in wins:
        if w[1] - w[0] >= 30:
            tl.append({"type": "free", "a": w[0], "b": w[1], "from": _hm(w[0]), "to": _hm(w[1])})
    tl.sort(key=lambda x: (x["a"], x["type"] != "visit"))
    nowm = now.hour * 60 + now.minute if d == now.date() else -1
    cur_task = next((x for x in items if x["b"] > nowm), None)
    visit_min = sum(_mins(v["to"]) - _mins(v["from"]) for v in visits)
    reason = None
    if overflow:
        reason = (f"No free time left on {d.strftime('%d %b')}: " + (f"{visit_min // 60} h {visit_min % 60:02d} of visits, " if visits else "")
                  + f"{len(items)} more urgent tasks planned first")
    return {"person": {"id": person["id"].hex, "name": person["name"]}, "day": d.isoformat(), "workFrom": _hm(WORK_FROM), "workTo": _hm(WORK_TO),
            "summary": ai.get("summary"), "timeline": tl, "now": cur_task["id"] if cur_task else None,
            "overflow": overflow, "overflowReason": reason, "visitMinutes": visit_min,
            "taskMinutes": sum(x["mins"] for x in items), "freeLeft": left, "ai": bool(ai)}


@router.get("/api/crm/calendar")
async def calendar(req: Request, start: str, end: str, _u: dict = None):
    u = _u or await who(req)
    a, z = date.fromisoformat(start), date.fromisoformat(end)
    insp = u["crm"] == "inspector"
    vis = "and (o.owner_id=$3 or o.inspector_id=$3 or exists (select 1 from app.crm_tasks t where t.object_id=o.id and t.assignee_id=$3))" if insp else ""
    args = [a, z] + ([u["id"]] if insp else [])
    ev = []
    for col, k, label in (("inspection_date", "snag", "Inspection"), ("reinspection_date", "desnag", "Re-inspection")):
        tcol = col.replace("date", "time")
        for r in await S.pool.fetch(f"""select o.id, o.building, o.unit, o.{col} d, o.{tcol} tm, o.ptype, x.name insp from app.crm_objects o
                                        left join app.inspectors x on x.id=o.inspector_id
                                        where o.{col} between $1 and $2 and o.status='active' {vis}""", *args):
            ev.append({"date": iso(r["d"]), "type": "inspection", "title": (f"{r['tm']} " if r["tm"] else "") + f"{label} · {r['building']} {r['unit']} · {r['ptype']}",
                       "who": r["insp"], "objectId": r["id"].hex, "kind": k})
    for r in await S.pool.fetch(f"""select o.id, o.building, o.unit, o.next_followup d from app.crm_objects o
                                    where o.status='active' and o.next_followup between $1 and $2 {vis}""", *args):
        ev.append({"date": iso(r["d"]), "type": "followup", "title": f"Developer follow-up · {r['building']} {r['unit']}", "objectId": r["id"].hex})
    tv = "and t.assignee_id=$3" if insp else ""
    for r in await S.pool.fetch(f"""select t.*, x.name, o.building, o.unit from app.crm_tasks t left join app.inspectors x on x.id=t.assignee_id
                                    left join app.crm_objects o on o.id=t.object_id where t.done_at is null and t.kind='task' and t.due between $1 and $2 {tv}""", *args):
        ev.append({"date": iso(r["due"]), "type": "task", "title": r["title"] + (f" · {r['building']} {r['unit']}" if r["building"] else ""),
                   "who": r["name"], "objectId": r["object_id"].hex if r["object_id"] else None, "taskId": r["id"].hex})
    return {"events": sorted(ev, key=lambda e: e["date"])}


# ─────────────────────────────── calendar feed (Google / Apple Calendar subscription) ───────────────────────────────
import secrets
from fastapi.responses import Response


@router.post("/api/crm/ics-token")
async def ics_token(req: Request):
    """Private feed link for the signed-in person; rotate=true makes the old link stop working."""
    u = await who(req)
    b = await req.json() if req.headers.get("content-type", "").startswith("application/json") else {}
    tok = None if b.get("rotate") else await S.pool.fetchval("select token from app.crm_cal_tokens where inspector_id=$1", u["id"])
    if not tok:
        tok = secrets.token_urlsafe(24)
        await S.pool.execute("""insert into app.crm_cal_tokens (inspector_id, token) values ($1,$2)
                                on conflict (inspector_id) do update set token=excluded.token, created_at=now()""", u["id"], tok)
    base = (S.WEBAPP_URL or str(req.base_url)).rstrip("/")
    return {"url": f"{base}/api/crm/ics/{tok}.ics"}


def _ics_text(s):
    return str(s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


@router.get("/api/crm/ics/{token}.ics")
async def ics_feed(token: str):
    row = await S.pool.fetchrow("""select x.id, x.telegram_id, x.role, x.approved from app.crm_cal_tokens t
                                   join app.inspectors x on x.id=t.inspector_id where t.token=$1""", token)
    if not row or not row["approved"]:
        raise HTTPException(404, "unknown calendar")
    role = "owner" if row["telegram_id"] and int(row["telegram_id"]) in OWNERS else ("admin" if row["role"] == "manager" else "inspector")
    insp = role == "inspector"
    vis = "and (o.owner_id=$1 or o.inspector_id=$1 or exists (select 1 from app.crm_tasks t where t.object_id=o.id and t.assignee_id=$1))" if insp else ""
    a = [row["id"]] if insp else []
    since = today() - timedelta(days=60)
    ev = []
    for col, k, label in (("inspection_date", "snag", "Inspection"), ("reinspection_date", "desnag", "Re-inspection")):
        for r in await S.pool.fetch(f"""select o.id, o.building, o.unit, o.ptype, o.client_name, o.client_phone, o.{col} d, x.name insp
                                        from app.crm_objects o left join app.inspectors x on x.id=o.inspector_id
                                        where o.{col} >= '{since}' and o.status<>'cancelled' {vis}""", *a):
            ev.append((f"{k}-{r['id'].hex}@snaggit", r["d"], f"{label} · {r['building']} {r['unit']}",
                       f"{r['ptype']} · client {r['client_name']} {r['client_phone']}\nInspector: {r['insp'] or 'not assigned'}\n"
                       f"Start in Snaggit AI: {start_link(r['id'], k)}\nCRM: {crm_link()}#object/{r['id'].hex}"))
    for r in await S.pool.fetch(f"""select o.id, o.building, o.unit, o.next_followup d from app.crm_objects o
                                    where o.status='active' and o.next_followup is not null {vis}""", *a):
        ev.append((f"fu-{r['id'].hex}@snaggit", r["d"], f"Developer follow-up · {r['building']} {r['unit']}",
                   f"Call / email the developer and log it in the CRM: {crm_link()}#object/{r['id'].hex}"))
    tv = "and t.assignee_id=$1" if insp else ""
    for r in await S.pool.fetch(f"""select t.id, t.title, t.due, t.object_id, x.name, o.building, o.unit from app.crm_tasks t
                                    left join app.inspectors x on x.id=t.assignee_id left join app.crm_objects o on o.id=t.object_id
                                    where t.done_at is null {tv}""", *a):
        ev.append((f"task-{r['id'].hex}@snaggit", r["due"], f"Task · {r['title']}" + (f" · {r['building']} {r['unit']}" if r["building"] else ""),
                   f"Assignee: {r['name'] or '—'}\n{crm_link()}" + (f"#object/{r['object_id'].hex}" if r["object_id"] else "#tasks")))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Snaggit//CRM//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
           "X-WR-CALNAME:Snaggit CRM", "X-WR-TIMEZONE:Asia/Dubai", "REFRESH-INTERVAL;VALUE=DURATION:PT1H", "X-PUBLISHED-TTL:PT1H"]
    for uid, d, title, desc in ev:
        if not d:
            continue
        out += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{d.strftime('%Y%m%d')}",
                f"DTEND;VALUE=DATE:{(d + timedelta(days=1)).strftime('%Y%m%d')}", f"SUMMARY:{_ics_text(title)}",
                f"DESCRIPTION:{_ics_text(desc)}", "TRANSP:TRANSPARENT", "END:VEVENT"]
    out.append("END:VCALENDAR")
    # RFC 5545: CRLF line ends, lines folded at 75 octets
    def fold(line):
        b = line.encode()
        if len(b) <= 75:
            return line
        parts, cur = [], b""
        for ch in line:
            e = ch.encode()
            if len(cur) + len(e) > (75 if not parts else 74):
                parts.append(cur.decode()); cur = b""
            cur += e
        parts.append(cur.decode())
        return "\r\n ".join(parts)
    return Response("\r\n".join(fold(x) for x in out) + "\r\n", media_type="text/calendar; charset=utf-8",
                    headers={"Cache-Control": "no-cache"})



# ─────────────────────────────── Zoho Books invoices (owner) ───────────────────────────────
ZSTATUS = {"draft": "Draft", "sent": "Sent", "overdue": "Overdue", "paid": "Paid", "partially_paid": "Part paid", "void": "Void", "unpaid": "Unpaid"}


def _zredirect(req: Request):
    base = (S.WEBAPP_URL or str(req.base_url)).rstrip("/")
    return f"{base}/api/crm/zoho/callback"


@router.get("/api/crm/zoho/status")
async def zoho_status(req: Request):
    u = await who(req); need(u, "owner")
    return {"ready": zoho.ready(), "connected": zoho.connected(), "broken": zoho.connected() and not zoho.HEALTH["ok"],
            "org": zoho.CFG["org_name"], "error": zoho.HEALTH["error"], "redirect": _zredirect(req), "dc": zoho.DC}


@router.post("/api/crm/zoho/connect")
async def zoho_connect(req: Request):
    u = await who(req); need(u, "owner")
    if not zoho.ready():
        raise HTTPException(400, "Zoho Books is not set up yet (ZOHO_CLIENT_ID / ZOHO_CLIENT_SECRET in Railway)")
    st = secrets.token_urlsafe(24)
    _oauth_states["z" + st] = (u["id"], time.time() + 900)
    from urllib.parse import urlencode
    q = urlencode({"client_id": zoho.CLIENT_ID, "redirect_uri": _zredirect(req), "response_type": "code", "scope": zoho.SCOPE,
                   "access_type": "offline", "prompt": "consent", "state": st})
    return {"url": f"https://accounts.zoho.{zoho.DC}/oauth/v2/auth?{q}"}


@router.get("/api/crm/zoho/callback")
async def zoho_callback(req: Request, state: str = "", code: str = "", error: str = ""):
    from fastapi.responses import HTMLResponse
    s = _oauth_states.pop("z" + state, None)
    def page(msg, ok):
        return HTMLResponse(f"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
        <body style="font-family:system-ui;padding:40px;text-align:center"><h2 style="color:{'#007E50' if ok else '#C62A2F'}">{S._html.escape(msg)}</h2>
        <p><a href="/crm#objects">Back to Snaggit CRM</a></p><script>setTimeout(()=>location.href='/crm#objects',{1500 if ok else 8000})</script>""")
    if error or not code or not s or s[1] < time.time():
        return page("Zoho sign-in was cancelled or expired. Try Connect again.", False)
    try:
        orgs = await zoho.exchange(code, _zredirect(req), req.query_params.get("accounts-server"))
    except Exception as e:
        S.log.warning(f"zoho oauth: {e!r}")
        return page("Zoho did not give access. Try Connect again.", False)
    if not orgs:
        return page("Connected, but this Zoho account has no Zoho Books organization.", False)
    asyncio.create_task(zoho_import())  # the invoices already in Zoho Books go onto their projects
    return page(f"Zoho Books connected · {zoho.CFG['org_name']}. Invoices are being added to the projects.", True)


def _zinv(r) -> dict:
    return {"id": r["invoice_id"], "number": r["number"], "total": float(r["total"] or 0), "balance": float(r["balance"] or 0),
            "status": r["status"], "statusName": ZSTATUS.get(r["status"], (r["status"] or "").title()), "date": iso(r["date"]),
            "doc": r["doc_kind"], "paidAt": iso(r["paid_at"].astimezone(DUBAI).date()) if r["paid_at"] else None,
            "url": zoho.web_url(r["invoice_id"])}


async def _zsave_pdf(oid, inv, slot=None, uid=None):
    """Keep the invoice PDF in the project's invoice slot (first free one, or the one it already has)."""
    try:
        raw = await zoho.pdf(inv["invoice_id"])
    except Exception as e:
        S.log.warning(f"zoho pdf {inv.get('invoice_id')}: {e!r}")
        return None
    if not slot:  # already filed under one slot: keep it there
        slot = await S.pool.fetchval("""select kind from app.crm_docs where object_id=$1 and kind in ('invoice','invoice_2')
                                        and path like '%/zoho-' || $2 || '.pdf' limit 1""", oid, inv["invoice_id"])
    if not slot:
        used = {r["kind"] for r in await S.pool.fetch("select kind from app.crm_docs where object_id=$1 and kind in ('invoice','invoice_2') and path is not null", oid)}
        taken = {r["doc_kind"] for r in await S.pool.fetch("select doc_kind from app.crm_zoho_invoices where object_id=$1 and doc_kind is not null", oid)}
        slot = next((k for k in ("invoice", "invoice_2") if k not in used and k not in taken), None)
        if not slot:
            return None
    path = f"{oid.hex}/{slot}/zoho-{inv['invoice_id']}.pdf"
    r = await S.storage_call("POST", f"object/{DOC_BKT}/{path}", content=raw, headers={"content-type": "application/pdf", "x-upsert": "true"})
    if r.status_code >= 300:
        S.log.warning(f"zoho pdf upload: HTTP {r.status_code}")
        return None
    await S.pool.execute("""insert into app.crm_docs (object_id, kind, done, path, filename, updated_by) values ($1,$2,true,$3,$4,$5)
                            on conflict (object_id, kind) do update set done=true, path=excluded.path, filename=excluded.filename, updated_at=now()""",
                         oid, slot, path, f"Invoice {inv.get('invoice_number') or ''}.pdf".replace("  ", " "), uid)
    return slot


async def _zstore(oid, inv, slot, uid=None):
    await S.pool.execute("""insert into app.crm_zoho_invoices (invoice_id, object_id, number, total, balance, status, date, doc_kind, created_by)
                            values ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                            on conflict (invoice_id) do update set number=excluded.number, total=excluded.total, balance=excluded.balance,
                              status=excluded.status, doc_kind=coalesce(excluded.doc_kind, app.crm_zoho_invoices.doc_kind), updated_at=now()""",
                         inv["invoice_id"], oid, inv.get("invoice_number"), inv.get("total"), inv.get("balance"), inv.get("status"),
                         date.fromisoformat(inv["date"]) if inv.get("date") else None, slot, uid)


async def _zpayments(oid, inv):
    """Keep the invoice's payments (with their bank / acquiring fee) for Finance → Fees / bank."""
    for p in inv.get("payments") or []:
        if not p.get("payment_id") or not p.get("date"):
            continue
        await S.pool.execute("""insert into app.crm_zoho_payments (payment_id, invoice_id, object_id, date, amount, fee, mode, account)
                                values ($1,$2,$3,$4,$5,$6,$7,$8)
                                on conflict (payment_id) do update set amount=excluded.amount, fee=excluded.fee, date=excluded.date,
                                  mode=excluded.mode, account=excluded.account""",
                             str(p["payment_id"]), inv["invoice_id"], oid, date.fromisoformat(p["date"][:10]),
                             float(p.get("amount") or 0), float(p.get("bank_charges") or 0), p.get("payment_mode"), p.get("account_name"))


async def _zmark_paid(oid, day: date, number, uid=None):
    """The invoice is paid in Zoho Books: the project counts as paid on that day."""
    async with S.pool.acquire() as c, c.transaction():
        n = await c.execute("""update app.crm_objects set paid=true, paid_at=coalesce(paid_at, $2), updated_at=now() where id=$1 and not paid""",
                            oid, datetime.combine(day, datetime.min.time().replace(hour=12), DUBAI))
        await c.execute("update app.crm_zoho_invoices set paid_at=coalesce(paid_at, $2) where object_id=$1 and number=$3",
                        oid, datetime.combine(day, datetime.min.time().replace(hour=12), DUBAI), number)
        if not n.endswith(" 0"):
            await log_event(c, oid, "system", f"Payment received · invoice {number} in Zoho Books · {day:%d %b}", uid)
    await advance(oid, uid)


_zimport_lock = asyncio.Lock()


async def zoho_import():
    if _zimport_lock.locked():  # one import at a time: a second click waits for the first and finds nothing new
        async with _zimport_lock:
            return {"linked": 0, "several": [], "noProject": [], "busy": True}
    async with _zimport_lock:
        return await _zoho_import()


async def _zoho_import():
    """Bring the invoices already in Zoho Books onto the projects: matched by client name
    (and by building/unit in the reference when a client has several projects). Paid flags in the CRM are left as they are."""
    objs = await S.pool.fetch("select id, client_name, building, unit from app.crm_objects where status<>'cancelled' and coalesce(client_name,'')<>''")
    by_name = {}
    for o in objs:
        by_name.setdefault(_norm(o["client_name"]), []).append(o)
    have = {r["invoice_id"] for r in await S.pool.fetch("select invoice_id from app.crm_zoho_invoices")}
    linked, skipped, unmatched = 0, [], []
    for inv in await zoho.all_invoices():
        if inv["invoice_id"] in have or inv.get("status") == "void":
            continue
        cands = by_name.get(_norm(inv.get("customer_name")), [])
        if len(cands) > 1:  # same client, several projects: the reference / unit decides
            ref = _norm(inv.get("reference_number"))
            cands = [o for o in cands if ref and _norm(o["unit"]) and _norm(o["unit"]) in ref] or cands
        if len(cands) != 1:
            (skipped if cands else unmatched).append(f"{inv.get('invoice_number')} · {inv.get('customer_name')}")
            continue
        oid = cands[0]["id"]
        slot = await _zsave_pdf(oid, inv)
        await _zstore(oid, inv, slot)
        async with S.pool.acquire() as c:
            await log_event(c, oid, "doc", f"Invoice {inv.get('invoice_number')} from Zoho Books · {float(inv.get('total') or 0):,.2f} AED · {ZSTATUS.get(inv.get('status'), inv.get('status'))}", None)
        linked += 1
    S.log.info(f"zoho import: {linked} linked, {len(skipped)} with several projects, {len(unmatched)} without a project")
    return {"linked": linked, "several": skipped[:50], "noProject": unmatched[:50]}


def _name_score(a: str, b: str) -> float:
    """How alike two client names are, typos and word order allowed (0..1)."""
    import difflib
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    full = difflib.SequenceMatcher(None, na, nb).ratio()
    ta = sorted(re.findall(r"[a-z0-9]+", str(a).lower())); tb = sorted(re.findall(r"[a-z0-9]+", str(b).lower()))
    tok = difflib.SequenceMatcher(None, "".join(ta), "".join(tb)).ratio() if ta and tb else 0
    # one name inside the other ("Elena" vs "Elena Petrova") counts, but less than a full match
    part = 0.82 if (len(na) >= 4 and na in nb) or (len(nb) >= 4 and nb in na) else 0
    return round(max(full, tok, part), 3)


async def zoho_unlinked(min_score=0.72):
    """Invoices in Zoho Books with no project whose client name is close to a CRM client: likely typos."""
    objs = await S.pool.fetch("""select o.id, o.client_name, o.building, o.unit, o.created_at,
                                   exists (select 1 from app.crm_zoho_invoices z where z.object_id=o.id and coalesce(z.status,'')<>'void') has_inv
                                 from app.crm_objects o where o.status<>'cancelled' and coalesce(o.client_name,'')<>''""")
    have = {r["invoice_id"] for r in await S.pool.fetch("select invoice_id from app.crm_zoho_invoices")}
    out = []
    for inv in await zoho.all_invoices():
        if inv["invoice_id"] in have or inv.get("status") == "void":
            continue
        name = inv.get("customer_name") or ""
        cands = sorted(((_name_score(name, o["client_name"]), o) for o in objs), key=lambda x: (-x[0], x[1]["has_inv"]))
        best = [(s, o) for s, o in cands[:3] if s >= min_score]
        if not best:
            continue
        ref = _norm(inv.get("reference_number"))
        out.append({"invoice": inv["invoice_id"], "number": inv.get("invoice_number"), "customer": name, "date": inv.get("date"),
                    "total": float(inv.get("total") or 0), "status": inv.get("status"), "reference": inv.get("reference_number"),
                    "candidates": [{"id": o["id"].hex, "client": o["client_name"], "obj": f"{o['building']} · {o['unit']}", "score": s,
                                    "hasInvoice": o["has_inv"], "unitInRef": bool(ref and _norm(o["unit"]) and _norm(o["unit"]) in ref)}
                                   for s, o in best]})
    out.sort(key=lambda x: (-x["candidates"][0]["score"], x["number"] or ""))
    return out


@router.get("/api/crm/zoho/unlinked")
async def zoho_unlinked_route(req: Request):
    u = await who(req); need(u, "owner")
    if not zoho.connected():
        raise HTTPException(400, "Connect Zoho Books first")
    try:
        rows = await zoho_unlinked()
    except Exception as e:
        raise HTTPException(502, str(e))
    for x in rows:
        c = x["candidates"][0]
        S.log.info(f"zoho unlinked: {x['number']} '{x['customer']}' {x['total']:.0f} {x['date']} → '{c['client']}' {c['obj']} ({c['score']})")
    return {"invoices": rows}


@router.post("/api/crm/zoho/link")
async def zoho_link(req: Request):
    """Owner: put a Zoho Books invoice on a project by hand (a typo in the client name kept it apart)."""
    u = await who(req); need(u, "owner")
    b = await req.json()
    oid = uuid.UUID(str(b.get("objectId")))
    try:
        inv = await zoho.invoice(str(b.get("invoiceId")))
    except Exception as e:
        raise HTTPException(502, str(e))
    slot = await _zsave_pdf(oid, inv, None, u["id"])
    await _zstore(oid, inv, slot, u["id"])
    await _zpayments(oid, inv)
    async with S.pool.acquire() as c:
        await log_event(c, oid, "doc", f"Invoice {inv.get('invoice_number')} from Zoho Books linked by hand · client in Zoho: {inv.get('customer_name')}", u["id"])
    return {"ok": True}


@router.post("/api/crm/zoho/import")
async def zoho_import_route(req: Request):
    u = await who(req); need(u, "owner")
    if not zoho.connected():
        raise HTTPException(400, "Connect Zoho Books first")
    try:
        return await zoho_import()
    except Exception as e:
        raise HTTPException(502, str(e))


async def auto_invoice(oid, uid=None):
    """Made together with the agreement: one invoice per project, at the package price. Never raises."""
    try:
        if not zoho.connected():
            return
        o = await S.pool.fetchrow("select * from app.crm_objects where id=$1", oid)
        if not o or o["status"] == "cancelled" or not float(o["package_price"] or 0):
            return
        if await S.pool.fetchval("select 1 from app.crm_zoho_invoices where object_id=$1 and coalesce(status,'')<>'void' limit 1", oid):
            return  # it already has one
        inv = await zoho.create_invoice(o, float(o["package_price"]), "", today().isoformat())
        slot = await _zsave_pdf(oid, inv, None, uid)
        await _zstore(oid, inv, slot, uid)
        async with S.pool.acquire() as c:
            await log_event(c, oid, "doc", f"Invoice {inv.get('invoice_number')} created in Zoho Books with the agreement · {float(o['package_price']):,.2f} AED incl. VAT", uid)
    except Exception as e:
        S.log.warning(f"auto invoice {oid}: {e!r}")
        try:
            async with S.pool.acquire() as c:
                await log_event(c, oid, "system", f"Invoice was not made in Zoho Books: {str(e)[:150]}", uid)
        except Exception:
            pass


async def zoho_remove_project(oid, uid=None) -> dict:
    """A deleted project takes its unpaid invoices out of Zoho Books. A paid one stays (money came in on it)."""
    out = {"removed": 0, "kept": []}
    if not zoho.connected():
        return out
    for r in await S.pool.fetch("select * from app.crm_zoho_invoices where object_id=$1 and coalesce(status,'')<>'void'", oid):
        try:
            inv = await zoho.invoice(r["invoice_id"])
            if inv.get("payments") or inv.get("status") in ("paid", "partially_paid"):
                out["kept"].append(r["number"])
                continue
            await zoho.call("DELETE", f"/invoices/{r['invoice_id']}")
            await S.pool.execute("update app.crm_zoho_invoices set status='void', updated_at=now() where invoice_id=$1", r["invoice_id"])
            out["removed"] += 1
        except Exception as e:
            S.log.warning(f"zoho delete {r['invoice_id']}: {e!r}")
            out["kept"].append(r["number"])
    if out["removed"] or out["kept"]:
        async with S.pool.acquire() as c:
            await log_event(c, oid, "system", f"Zoho Books: {out['removed']} invoice(s) deleted with the project"
                            + (f"; kept (paid or could not delete): {', '.join(x for x in out['kept'] if x)}" if out["kept"] else ""), uid)
    return out


@router.get("/api/crm/objects/{oid}/invoices")
async def list_invoices(oid: uuid.UUID, req: Request):
    u = await who(req); need(u, "owner")
    rows = await S.pool.fetch("select * from app.crm_zoho_invoices where object_id=$1 order by created_at", oid)
    return {"connected": zoho.connected(), "ready": zoho.ready(), "org": zoho.CFG["org_name"], "invoices": [_zinv(r) for r in rows]}


@router.post("/api/crm/objects/{oid}/invoices")
async def new_invoice(oid: uuid.UUID, req: Request):
    u = await who(req); need(u, "owner")
    if not zoho.connected():
        raise HTTPException(400, "Connect Zoho Books first")
    b = await req.json()
    o = await S.pool.fetchrow("select * from app.crm_objects where id=$1", oid)
    if not o:
        raise HTTPException(404, "project not found")
    try:
        amount = float(str(b.get("amount") or o["package_price"] or 0).replace(",", ""))
    except ValueError:
        raise HTTPException(400, "Amount must be a number")
    if amount <= 0:
        raise HTTPException(400, "Set the amount (or the package price) first")
    desc = clean(b.get("description"), 100) or zoho.service_line(o)
    try:
        inv = await zoho.create_invoice(o, amount, desc, today().isoformat())
    except Exception as e:
        raise HTTPException(502, str(e))
    slot = await _zsave_pdf(oid, inv, None, u["id"])
    await _zstore(oid, inv, slot, u["id"])
    async with S.pool.acquire() as c:
        await log_event(c, oid, "doc", f"Invoice {inv.get('invoice_number')} created in Zoho Books · {amount:,.2f} AED incl. VAT", u["id"])
    await advance(oid, u["id"])
    return {"ok": True, "number": inv.get("invoice_number")}


@router.get("/api/crm/zoho/payment-options")
async def zoho_payment_options(req: Request):
    u = await who(req); need(u, "owner")
    if not zoho.connected():
        raise HTTPException(400, "Connect Zoho Books first")
    return await zoho.payment_options()


@router.post("/api/crm/invoices/{iid}/paid")
async def invoice_paid(iid: str, req: Request):
    u = await who(req); need(u, "owner")
    r = await S.pool.fetchrow("select * from app.crm_zoho_invoices where invoice_id=$1", iid)
    if not r:
        raise HTTPException(404, "invoice not found")
    b = await req.json()
    day = date.fromisoformat(b.get("date") or today().isoformat())
    mode = clean(b.get("mode"), 100) or "Bank Transfer"
    acct = clean(b.get("account"), 40) or None
    try:
        fee = max(0.0, float(str(b.get("fee") or 0).replace(",", "")))
    except ValueError:
        raise HTTPException(400, "Fee must be a number")
    try:
        inv = await zoho.invoice(iid)
        if inv.get("status") == "draft":
            raise HTTPException(400, "The invoice is still a draft: mark it as sent in Zoho Books first, then record the payment")
        amount = float(b.get("amount") or inv.get("balance") or 0)
        if fee >= amount > 0:
            raise HTTPException(400, "The fee is bigger than the payment")
        if amount > 0:
            await zoho.record_payment(inv, amount, day.isoformat(), mode, acct, fee)
        inv = await zoho.invoice(iid)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, str(e))
    await _zpayments(r["object_id"], inv)
    await _zstore(r["object_id"], inv, r["doc_kind"], u["id"])
    if r["doc_kind"]:
        await _zsave_pdf(r["object_id"], inv, r["doc_kind"], u["id"])  # the PDF now says paid
    if inv.get("status") == "paid":
        await _zmark_paid(r["object_id"], day, inv.get("invoice_number"), u["id"])
    else:
        async with S.pool.acquire() as c:
            await log_event(c, r["object_id"], "system", f"Payment {amount:,.2f} AED recorded on invoice {inv.get('invoice_number')} (balance {float(inv.get('balance') or 0):,.2f})", u["id"])
    return {"ok": True, "status": inv.get("status")}


@router.post("/api/crm/invoices/{iid}/refresh")
async def invoice_refresh(iid: str, req: Request):
    u = await who(req); need(u, "owner")
    await zoho_sync_one(iid)
    return {"ok": True}


async def zoho_sync_one(iid):
    r = await S.pool.fetchrow("select * from app.crm_zoho_invoices where invoice_id=$1", iid)
    if not r:
        return
    inv = await zoho.invoice(iid)
    changed = inv.get("status") != r["status"]
    await _zstore(r["object_id"], inv, r["doc_kind"])
    await _zpayments(r["object_id"], inv)
    if changed and r["doc_kind"]:
        await _zsave_pdf(r["object_id"], inv, r["doc_kind"])
    if inv.get("status") == "paid" and not r["paid_at"]:
        pays = inv.get("payments") or []
        day = date.fromisoformat(pays[-1]["date"]) if pays and pays[-1].get("date") else today()
        await _zmark_paid(r["object_id"], day, inv.get("invoice_number"))


async def zoho_fees_sync():
    """Every payment in Zoho Books since the CRM took over Finance, linked to a project or not: its bank charges
    (Stripe / card acquiring) go to Finance → Fees / bank of the payment's month."""
    since = CRM_START + "-01"
    byinv = {r["invoice_id"]: r["object_id"] for r in await S.pool.fetch("select invoice_id, object_id from app.crm_zoho_invoices")}
    n = 0
    for p in await zoho.payments_since(since):
        invs = [i.get("invoice_id") for i in p.get("invoices") or [] if i.get("invoice_id")]
        iid = invs[0] if invs else ""
        await S.pool.execute("""insert into app.crm_zoho_payments (payment_id, invoice_id, object_id, date, amount, fee, mode, account)
                                values ($1,$2,$3,$4,$5,$6,$7,$8)
                                on conflict (payment_id) do update set amount=excluded.amount, fee=excluded.fee, date=excluded.date,
                                  mode=excluded.mode, account=excluded.account, invoice_id=excluded.invoice_id,
                                  object_id=coalesce(excluded.object_id, app.crm_zoho_payments.object_id)""",
                             str(p["payment_id"]), iid, byinv.get(iid), date.fromisoformat(p["date"][:10]), float(p.get("amount") or 0),
                             float(p.get("bank_charges") or 0), p.get("payment_mode"), p.get("account_name"))
        n += 1
    return n


async def zoho_loop():
    """Pick up invoices paid (or voided) in Zoho Books itself."""
    await asyncio.sleep(40)
    try:
        await zoho.load()
        if zoho.connected():
            S.log.info(f"zoho fees: {await zoho_fees_sync()} payments since {CRM_START} read")
    except Exception as e:
        S.log.warning(f"zoho load: {e!r}")
    while True:
        if zoho.connected():
            for r in await S.pool.fetch("select invoice_id from app.crm_zoho_invoices where coalesce(status,'') not in ('paid','void')"):
                try:
                    await zoho_sync_one(r["invoice_id"])
                except Exception as e:
                    S.log.warning(f"zoho sync {r['invoice_id']}: {e!r}")
                    break
            try:
                await zoho_fees_sync()
            except Exception as e:
                S.log.warning(f"zoho fees: {e!r}")
        await asyncio.sleep(600)


# ─────────────────────────────── Google Calendar connect (owner) ───────────────────────────────
_oauth_states: dict = {}
GSCOPE = "openid email https://www.googleapis.com/auth/calendar"
AUTH_URL = os.environ.get("GCAL_AUTH_URL", "https://accounts.google.com/o/oauth2/v2/auth")


def _redirect_uri(req: Request):
    base = (S.WEBAPP_URL or str(req.base_url)).rstrip("/")
    return f"{base}/api/crm/gcal/callback"


@router.get("/api/crm/gcal/status")
async def gcal_status(req: Request):
    await who(req)
    return {"ready": gcal.oauth_ready() or bool(gcal.SA), "connected": gcal.enabled() and gcal.HEALTH["ok"],
            "broken": gcal.enabled() and not gcal.HEALTH["ok"], "error": gcal.HEALTH["error"], "waiting": len(gcal.pending),
            "signedIn": bool(gcal.CFG["rt"]) or bool(gcal.SA),
            "account": gcal.CFG["account"] or gcal.sa_email(), "calendar": gcal.CFG["name"] or gcal.calendar_id(),
            "redirect": _redirect_uri(req)}


@router.post("/api/crm/gcal/connect")
async def gcal_connect(req: Request):
    u = await who(req); need(u, "owner")
    if not gcal.oauth_ready():
        raise HTTPException(400, "Google sign-in is not set up yet (GCAL_CLIENT_ID / GCAL_CLIENT_SECRET)")
    st = secrets.token_urlsafe(24)
    _oauth_states[st] = (u["id"], time.time() + 900)
    from urllib.parse import urlencode
    q = urlencode({"client_id": gcal.CLIENT_ID, "redirect_uri": _redirect_uri(req), "response_type": "code", "scope": GSCOPE,
                   "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": st})
    return {"url": f"{AUTH_URL}?{q}"}


@router.get("/api/crm/gcal/callback")
async def gcal_callback(req: Request, state: str = "", code: str = "", error: str = ""):
    """Google sends the browser back here after sign-in. The state proves it was the owner who started it."""
    from fastapi.responses import HTMLResponse
    s = _oauth_states.pop(state, None)
    def page(msg, ok):
        return HTMLResponse(f"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
        <body style="font-family:system-ui;padding:40px;text-align:center"><h2 style="color:{'#007E50' if ok else '#C62A2F'}">{S._html.escape(msg)}</h2>
        <p><a href="/crm#calendar">Back to Snaggit CRM</a></p><script>setTimeout(()=>location.href='/crm#calendar',{1500 if ok else 8000})</script>""")
    if error or not code or not s or s[1] < time.time():
        return page("Google sign-in was cancelled or expired. Try Connect again.", False)
    import httpx
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(gcal.TOKEN_URL, data={"code": code, "client_id": gcal.CLIENT_ID, "client_secret": gcal.CLIENT_SECRET,
                                                "redirect_uri": _redirect_uri(req), "grant_type": "authorization_code"})
    if r.status_code >= 300 or not r.json().get("refresh_token"):
        S.log.warning(f"gcal oauth: HTTP {r.status_code} {r.text[:200]}")
        return page("Google did not give access. Try Connect again.", False)
    j = r.json()
    acct = ""
    try:
        import base64
        p = j.get("id_token", "").split(".")[1]
        acct = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("email", "")
    except Exception:
        pass
    await S.pool.execute("""insert into app.crm_gcal_state (id, refresh_token, account, sync_token) values (1,$1,$2,null)
                            on conflict (id) do update set refresh_token=excluded.refresh_token, account=excluded.account, sync_token=null""",
                         j["refresh_token"], acct)
    gcal.CFG.update(rt=j["refresh_token"], account=acct)
    gcal._tok = ("", 0.0)
    gcal.HEALTH.update(ok=True, error="")
    if gcal.CFG["cal"]:
        asyncio.create_task(gcal.resync_upcoming())  # same calendar: push everything that changed while it was cut off
    return page(f"Google Calendar connected ({acct}). Now pick the team calendar in the CRM.", True)


@router.get("/api/crm/gcal/calendars")
async def gcal_calendars(req: Request):
    u = await who(req); need(u, "owner")
    if not gcal.CFG["rt"]:
        raise HTTPException(400, "Connect Google first")
    try:
        return {"calendars": await gcal.calendars()}
    except Exception as e:
        raise HTTPException(502, f"Google: {e}")


@router.post("/api/crm/gcal/calendar")
async def gcal_pick(req: Request):
    u = await who(req); need(u, "owner")
    b = await req.json()
    cid, name = clean(b.get("id"), 300), clean(b.get("name"), 200)
    if not cid:
        raise HTTPException(400, "pick a calendar")
    changed = cid != gcal.CFG["cal"]
    await S.pool.execute("update app.crm_gcal_state set calendar_id=$1, calendar_name=$2, sync_token=case when $3 then null else sync_token end where id=1",
                         cid, name, changed)
    if changed:
        await S.pool.execute("delete from app.crm_gcal")
    gcal.CFG.update(cal=cid, name=name)
    asyncio.create_task(gcal.resync_all())
    return {"ok": True}


@router.post("/api/crm/gcal/disconnect")
async def gcal_disconnect(req: Request):
    u = await who(req); need(u, "owner")
    await S.pool.execute("update app.crm_gcal_state set refresh_token=null, calendar_id=null, calendar_name=null, account=null, sync_token=null where id=1")
    await S.pool.execute("delete from app.crm_gcal")
    gcal.CFG.update(rt="", cal="", name="", account="")
    return {"ok": True}


# ─────────────────────────────── dashboard ───────────────────────────────
async def pulse(u):
    """This week (from Monday) against the same days of last week."""
    t = today()
    a = t - timedelta(days=t.weekday())
    pa, pz = a - timedelta(days=7), t - timedelta(days=7)
    async def one(x, z):
        r = await S.pool.fetchrow("""select
            (select count(*) from app.crm_objects where status<>'cancelled' and (created_at at time zone 'Asia/Dubai')::date between $1 and $2) new,
            (select count(*) from app.crm_objects where status<>'cancelled' and (inspection_date between $1 and $2 or reinspection_date between $1 and $2)) visits,
            (select count(*) from app.crm_events where kind='stage' and body like '%→ Closed%' and (created_at at time zone 'Asia/Dubai')::date between $1 and $2) closed,
            (select coalesce(sum(package_price), 0) from app.crm_objects where paid and status<>'cancelled' and (paid_at at time zone 'Asia/Dubai')::date between $1 and $2) paid,
            (select count(*) from app.crm_tasks where done_by is not null and (done_at at time zone 'Asia/Dubai')::date between $1 and $2) tasks""", x, z)
        return dict(r)
    now, prev = await one(a, t), await one(pa, pz)
    if u["crm"] != "owner":
        now["paid"] = prev["paid"] = None
    return {"from": a.isoformat(), "now": {k: float(v) if v is not None else None for k, v in now.items()},
            "prev": {k: float(v) if v is not None else None for k, v in prev.items()}}


async def alerts():
    """Things that will go wrong unless someone acts — each with who and what to do."""
    t = today()
    out = []
    # visits in the next 2 days that are not ready
    for r in await S.pool.fetch("""select o.id, o.building, o.unit, v.k, v.d, v.tm, o.inspector_id from app.crm_objects o,
                                     lateral (values ('Inspection', o.inspection_date, o.inspection_time), ('Re-inspection', o.reinspection_date, o.reinspection_time)) v(k, d, tm)
                                   where o.status='active' and v.d between $1 and $2 and (o.inspector_id is null or coalesce(v.tm, '') = '')
                                   order by v.d""", t, t + timedelta(days=2)):
        miss = " and ".join(x for x in ["no inspector" if not r["inspector_id"] else "", "no time" if not r["tm"] else ""] if x)
        out.append({"lvl": 3, "icon": "🚗", "id": r["id"].hex, "obj": f"{r['building']} · {r['unit']}",
                    "title": f"{r['k']} {'today' if r['d'] == t else 'tomorrow' if r['d'] == t + timedelta(days=1) else r['d'].strftime('%d %b')} — {miss}",
                    "do": "Set it in the project"})
    # tasks pushed again and again
    for r in await S.pool.fetch("""select t.id, t.title, t.moved, t.move_reason, t.object_id, o.building, o.unit, x.name from app.crm_tasks t
                                   left join app.crm_objects o on o.id=t.object_id left join app.inspectors x on x.id=t.assignee_id
                                   where t.done_at is null and t.moved >= 2 order by t.moved desc limit 8"""):
        out.append({"lvl": 2, "icon": "↪", "id": r["object_id"].hex if r["object_id"] else None,
                    "obj": f"{r['building']} · {r['unit']}" if r["building"] else None,
                    "title": f"{r['title'].split(' — ')[0]} — moved {r['moved']}× by {r['name'] or 'nobody'}",
                    "detail": f"Last reason: {r['move_reason']}" if r["move_reason"] else None, "do": "Decide: do it, give it to someone else, or drop it"})
    # developer not answering
    for r in await S.pool.fetch("""select o.id, o.building, o.unit, o.developer, count(*) n from app.crm_objects o
                                   join lateral (select result from app.crm_tasks d where d.object_id=o.id and d.auto_key='followup' and d.done_at is not null
                                                 and coalesce(d.result, '') not like 'Done · checked%' order by d.done_at desc limit 3) l on true
                                   where o.status='active' and l.result ilike '%no answer%' group by 1,2,3,4 having count(*) >= 2"""):
        out.append({"lvl": 2, "icon": "📵", "id": r["id"].hex, "obj": f"{r['building']} · {r['unit']}",
                    "title": f"{r['developer'] or 'Developer'} did not answer {r['n']} times in a row", "do": "Escalate: email the handover team or visit"})
    # visit done but client has not paid
    up = await S.pool.fetch("""select id, building, unit, client_name, inspection_date from app.crm_objects
                               where status='active' and not paid and inspection_date < $1 order by inspection_date""", t)
    if len(up) == 1:
        r = up[0]
        out.append({"lvl": 3, "icon": "💳", "id": r["id"].hex, "obj": f"{r['building']} · {r['unit']}",
                    "title": f"Inspected {(t - r['inspection_date']).days} d ago, {r['client_name'] or 'client'} has not paid", "do": "Collect before sending more work"})
    elif up:
        r = up[0]
        out.append({"lvl": 3, "icon": "💳", "unpaid": True, "title": f"{len(up)} clients inspected but not paid",
                    "detail": f"oldest: {r['building']} · {r['unit']}, {(t - r['inspection_date']).days} d · " + ", ".join(f"{x['building']} {x['unit']}" for x in up[1:6]) + (" …" if len(up) > 6 else ""),
                    "do": "Collect before sending more work — list below"})
    # people falling behind
    for r in await S.pool.fetch("""select x.id, x.name, count(*) n, max($1 - t.due) worst from app.crm_tasks t join app.inspectors x on x.id=t.assignee_id
                                   where t.done_at is null and t.due < $1 - 3 group by 1,2 having count(*) >= 3 order by n desc""", t):
        out.append({"lvl": 1, "icon": "👤", "person": r["id"].hex, "title": f"{r['name']} has {r['n']} tasks more than 3 days late",
                    "detail": f"oldest {r['worst']} d", "do": "Look at the day plan together"})
    # Google Calendar cut off: visits stop reaching phones
    if gcal.enabled() and not gcal.HEALTH["ok"]:
        out.append({"lvl": 3, "icon": "📅", "cal": True,
                    "title": "Google Calendar is disconnected — new and changed visits are not reaching the calendar" + (f" ({len(gcal.pending)} waiting)" if gcal.pending else ""),
                    "do": "Owner: Calendar → Reconnect Google Calendar"})
    # projects nobody owns
    n = await S.pool.fetchval("select count(*) from app.crm_objects where status='active' and owner_id is null")
    if n:
        out.append({"lvl": 1, "icon": "❔", "title": f"{n} project{'s' if n > 1 else ''} without an owner", "do": "Give them an owner on the board", "board": True})
    out.sort(key=lambda x: -x["lvl"])
    return out


async def feed():
    """What the team did in the last 24 hours: steps, calls, comments, tasks closed by people."""
    rows = await S.pool.fetch("""select e.object_id, e.kind, e.channel, e.body, e.created_at, x.name, o.building, o.unit
                                 from app.crm_events e join app.crm_objects o on o.id=e.object_id left join app.inspectors x on x.id=e.created_by
                                 where e.created_at > now() - interval '24 hours' and e.kind in ('stage','followup','comment','system','doc')
                                   and coalesce(e.body, '') <> '' order by e.created_at desc limit 300""")
    out, docs = [], {}
    for r in rows:
        if r["kind"] == "doc":
            if "uploaded" in r["body"]:
                k = r["name"] or "Telegram"
                docs[k] = docs.get(k, 0) + 1
            continue
        if r["kind"] == "system" and not r["body"].startswith("Task done"):
            if r["body"] != "Project created":
                continue
        out.append({"id": r["object_id"].hex, "obj": f"{r['building']} · {r['unit']}", "kind": r["kind"], "who": r["name"] or "CRM",
                    "text": r["body"].replace("Task done: ", "✓ ")[:160], "at": r["created_at"].astimezone(DUBAI).strftime("%H:%M")})
    return {"items": out[:25], "more": max(0, len(out) - 25), "docs": docs}


@router.get("/api/crm/dashboard")
async def dashboard(req: Request, _u: dict = None):
    u = _u or await who(req)
    objs = (await list_objects(req, "active", u))["objects"]
    t = today()
    attention = []
    for o in objs:
        if o["missing"]:
            attention.append({"id": o["id"], "obj": f"{o['building']} · {o['unit']}", "stage": o["stageName"], "owner": o["owner"],
                              "problem": "Missing: " + ", ".join("Inspection date" if k == "date" else DOCS[k] for k in o["missing"]), "level": 3})
        if o["nextFollowup"] and o["nextFollowup"] < t.isoformat():
            attention.append({"id": o["id"], "obj": f"{o['building']} · {o['unit']}", "stage": o["stageName"], "owner": o["owner"],
                              "problem": f"Follow-up {(t - date.fromisoformat(o['nextFollowup'])).days} days late", "level": 2})
        if o["idleDays"] >= 14:
            attention.append({"id": o["id"], "obj": f"{o['building']} · {o['unit']}", "stage": o["stageName"], "owner": o["owner"],
                              "problem": f"No activity for {o['idleDays']} days", "level": 1})
    attention.sort(key=lambda a: -a["level"])
    pipe = {k: [0] * len(v) for k, v in STAGES.items()}
    for o in objs:
        pipe[o["kind"]][o["stage"] - 1] += 1
    closed_month = await S.pool.fetchval("""select count(*) from app.crm_objects where status='closed'
                                            and date_trunc('month', closed_at at time zone 'Asia/Dubai') = date_trunc('month', now() at time zone 'Asia/Dubai')""")
    week = await calendar(req, t.isoformat(), (t + timedelta(days=7)).isoformat(), u)
    # how long each project has been on its step (last stage change, else when it was made)
    since = {r["object_id"]: r["at"] for r in await S.pool.fetch(
        "select object_id, max(created_at) at from app.crm_events where kind='stage' group by 1")}
    phase_of = {"handover": [0, 1, 2, 3, 4, 5], "care": [1, 2, 3, 4, 5], "inspection": [1, 2, 5]}  # stage -> phase index
    PHASES = ["Documents & contract", "Booking", "Inspection", "Defect rectification", "Re-inspection", "To close"]
    LIMIT = [7, 7, 3, 45, 7, 14]  # days on a step before it counts as stuck
    raw = {r["id"]: r for r in await S.pool.fetch("select id, created_at, paid, package_price, client_name from app.crm_objects where status='active'")}
    flow = [{"name": n, "count": 0, "days": [], "stuck": 0, "limit": LIMIT[i]} for i, n in enumerate(PHASES)]
    stuck = []
    for o in objs:
        ph = phase_of[o["kind"]][o["stage"] - 1] if o["stage"] - 1 < len(phase_of[o["kind"]]) else None
        if ph is None:
            continue
        oid = uuid.UUID(o["id"])
        st = since.get(oid) or raw[oid]["created_at"]
        days = (datetime.now(DUBAI) - st.astimezone(DUBAI)).days
        f = flow[ph]; f["count"] += 1; f["days"].append(days)
        if days > LIMIT[ph]:
            f["stuck"] += 1
            stuck.append({"id": o["id"], "obj": f"{o['building']} · {o['unit']}", "stage": o["stageName"], "days": days,
                          "over": days - LIMIT[ph], "owner": o["owner"], "why": ", ".join("Inspection date" if k == "date" else DOCS.get(k, k) for k in [m for m in o["missing"] if m != "details"][:3])})
    for f in flow:
        f["avg"] = round(sum(f["days"]) / len(f["days"])) if f["days"] else 0
        f["max"] = max(f["days"]) if f["days"] else 0
        del f["days"]
    stuck.sort(key=lambda x: -x["over"])
    tk = await S.pool.fetch("""select x.id, x.name, x.role,
                                 count(t.id) filter (where t.done_at is null) open,
                                 count(t.id) filter (where t.done_at is null and t.due < (now() at time zone 'Asia/Dubai')::date) late,
                                 (select count(*) from app.crm_tasks d where d.done_by=x.id and d.done_at > now() - interval '7 days') done7
                               from app.inspectors x left join app.crm_tasks t on t.assignee_id=x.id
                               where x.approved group by x.id order by late desc, open desc""")
    # money still to come in, oldest first
    collect_list = sorted(({"id": o["id"], "obj": f"{o['building']} · {o['unit']}", "client": (o.get("client") or {}).get("name"), "stage": o["stageName"],
                            "aed": float(raw[uuid.UUID(o["id"])]["package_price"] or 0) if u["crm"] == "owner" else None,
                            "days": (datetime.now(DUBAI) - raw[uuid.UUID(o["id"])]["created_at"].astimezone(DUBAI)).days}
                           for o in objs if not raw[uuid.UUID(o["id"])]["paid"]), key=lambda x: -x["days"])
    # projects the CRM says can move on right now
    ready = [{"id": r["object_id"].hex, "obj": f"{r['building']} · {r['unit']}", "what": r["title"].split(" — ")[0]} for r in await S.pool.fetch(
        """select t.object_id, t.title, o.building, o.unit from app.crm_tasks t join app.crm_objects o on o.id=t.object_id
           where t.done_at is null and t.auto_key='close' and o.status='active' order by t.due""")]
    # developers fixing defects: how many units each holds and when we last heard from them
    devs = {}
    for r in await S.pool.fetch("""select o.id, coalesce(nullif(o.developer, ''), 'Unknown') dev,
                                     (select max(done_at) from app.crm_tasks d where d.object_id=o.id and d.auto_key='followup' and d.done_at is not null
                                        and coalesce(d.result, '') not like 'Done · checked%') last_at,
                                     (select result from app.crm_tasks d where d.object_id=o.id and d.auto_key='followup' and d.done_at is not null
                                        and coalesce(d.result, '') not like 'Done · checked%' order by done_at desc limit 1) last_res,
                                     (select due from app.crm_tasks d where d.object_id=o.id and d.auto_key='followup' and d.done_at is null) next_due,
                                     (select max(created_at) from app.crm_events e where e.object_id=o.id and e.kind='stage') since
                                   from app.crm_objects o where o.status='active' and (o.kind, o.stage) in (('handover', 4), ('care', 3))"""):
        m = re.search(r"\(([^)]+)\)", r["dev"])  # "Invest Group Overseas (IGO)" -> IGO
        name = re.sub(r"\s+(holding|properties|developers?|real estate)$", "", (m.group(1) if m else r["dev"]).strip(), flags=re.I)
        name = name if name.upper() != name or len(name) <= 4 else name.title()
        d = devs.setdefault(name.lower(), {"dev": name, "units": 0, "late": 0, "never": 0, "last": None, "lastRes": None, "longest": 0})
        d["units"] += 1
        if r["next_due"] and r["next_due"] < t:
            d["late"] += 1
        if not r["last_at"]:
            d["never"] += 1
        elif not d["last"] or r["last_at"] > d["last"]:
            d["last"], d["lastRes"] = r["last_at"], r["last_res"]
        if r["since"]:
            d["longest"] = max(d["longest"], (datetime.now(DUBAI) - r["since"].astimezone(DUBAI)).days)
    devlist = sorted(devs.values(), key=lambda d: (-d["late"], -d["units"]))
    for d in devlist:
        d["last"] = (datetime.now(DUBAI) - d["last"].astimezone(DUBAI)).days if d["last"] else None
    out = {"counts": {"active": len(objs), "handover": sum(o["kind"] == "handover" for o in objs),
                      "inspection": sum(o["kind"] == "inspection" for o in objs), "care": sum(o["kind"] == "care" for o in objs),
                      "missing": len({a["id"] for a in attention if a["level"] == 3}),
                      "overdue": len({a["id"] for a in attention if a["level"] == 2}), "closedMonth": closed_month},
           "pipeline": pipe, "attention": attention[:50], "week": [e for e in week["events"] if e["type"] == "inspection"][:40],  # the owner sees the visits, not the tasks
           "flow": flow, "stuck": stuck[:12], "stuckTotal": len(stuck),
           "collectList": collect_list[:15], "ready": ready[:10], "devs": devlist[:12],
           "team": [{"id": r["id"].hex, "name": r["name"], "role": r["role"], "open": r["open"], "late": r["late"], "done7": r["done7"]} for r in tk],
           "pulse": await pulse(u), "alerts": await alerts()}
    if u["crm"] in ("owner", "admin"):
        unpaid = [r for r in raw.values() if not r["paid"]]
        out["collect"] = {"count": len(unpaid), "amount": round(sum(float(r["package_price"] or 0) for r in unpaid), 2) if u["crm"] == "owner" else None}
    if u["crm"] == "owner":
        out["payoutsDue"] = float(await S.pool.fetchval("""select coalesce(sum(m.amount), 0) from app.crm_commissions m join app.crm_objects o on o.id=m.object_id
                                                           where o.paid and o.status<>'cancelled' and m.paid_out_at is null""")) + \
            float(await S.pool.fetchval("select coalesce(sum(amount), 0) from app.crm_partner_extras where paid_out_at is null"))
    return out


# ─────────────────────────────── metrics + export (owner only) ───────────────────────────────
@router.get("/api/crm/metrics")
async def metrics(req: Request):
    u = await who(req); need(u, "owner")
    months = await S.pool.fetch("""select to_char(paid_at at time zone 'Asia/Dubai', 'YYYY-MM') m, count(*) deals,
                                   sum(package_price) revenue, sum(package_price) filter (where paid) paid,
                                   count(*) filter (where kind='handover') handovers, count(*) filter (where kind='inspection') inspections,
                                   coalesce(sum((select sum(amount) from app.crm_commissions m where m.object_id=o.id)), 0) comm
                                   from app.crm_objects o where status<>'cancelled' and paid and paid_at is not null group by 1 order by 1""")
    ch = await S.pool.fetch("""select channel, count(*) deals, sum(package_price) revenue from app.crm_objects
                               where status<>'cancelled' group by 1 order by 2 desc""")
    pa = await S.pool.fetch("""select p.name, p.kind, count(o.*) deals, coalesce(sum(o.package_price),0) revenue,
                               count(o.*) filter (where date_trunc('month', o.created_at at time zone 'Asia/Dubai') = date_trunc('month', now() at time zone 'Asia/Dubai')) this_month,
                               max(o.created_at) last
                               from app.crm_partners p left join app.crm_objects o on o.partner_id=p.id and o.status<>'cancelled'
                               group by p.id order by 4 desc, 3 desc""")
    pk = await S.pool.fetch("""select package, count(*) deals, sum(package_price) revenue from app.crm_objects
                               where status<>'cancelled' group by 1 order by 1""")
    def fin(r):
        net, vat = split_vat(r["revenue"])
        return {"vat": vat, "net": net, "commissions": round(float(r["comm"]), 2), "profit": round(net - float(r["comm"]), 2)}
    return {"months": [{"month": r["m"], "deals": r["deals"], "revenue": float(r["revenue"] or 0), "paid": float(r["paid"] or 0),
                        "handovers": r["handovers"], "inspections": r["inspections"], **fin(r)} for r in months],
            "channels": [{"channel": r["channel"], "deals": r["deals"], "revenue": float(r["revenue"] or 0)} for r in ch],
            "partners": [{"name": r["name"], "kind": r["kind"], "deals": r["deals"], "revenue": float(r["revenue"]),
                          "thisMonth": r["this_month"], "last": iso(r["last"].astimezone(DUBAI).date()) if r["last"] else None} for r in pa],
            "packages": [{"package": r["package"], "deals": r["deals"], "revenue": float(r["revenue"] or 0)} for r in pk]}


# ─────────────────────────────── finance: P&L by month, expenses, plan vs fact ───────────────────────────────
CRM_START = "2026-12"   # months before this come from the Google Sheet (app.crm_history); from here on, from the CRM
TEST_FROM = "2026-12"   # test run: the CRM also counts these months next to the sheet, for comparison
EXPENSE_CATS = ["Salaries", "Fees / bank", "Consumables", "Amortization", "Accounting", "Marketing",
                "Transportation", "Reinvest", "Other"]
BELOW_LINE = ["Reinvest"]   # paid out of profit, not part of Expenses (top-ups are an ordinary expense; sheet gross had them taken off and was restored)
AUTO_CATS = ["Partner payouts", "Top-ups", "Tax"]   # counted from the deals (commissions, 5% VAT); typed in only for months before the CRM
TARGETS = {"plan_min": 0.85, "per_inspector_max": 25, "remote_share_plan": 0.37, "payout_share_max": 0.15,
           "remote_ticket_min": 4000, "report_hours_max": 24, "top_partner_max": 0.25, "reserve_min": 30000}


def _months(a: str, b: str) -> list:
    y, m = map(int, a.split("-")); out = []
    while f"{y:04d}-{m:02d}" <= b:
        out.append(f"{y:04d}-{m:02d}"); m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


# ─────────────────────────────── amortization fund ───────────────────────────────
FUND_START = "2026-07"  # the fund in the sheet starts in July 2026
FUND_CATS = ["Insurance", "IDs / visas", "Licenses", "End of service gratuity", "Other"]  # what the fund is kept for


@router.get("/api/crm/fund")
async def fund(req: Request):
    """Amortization fund, month by month: in = that month's "Amortization" expense, out = what it paid for
    (insurance, IDs / visas, licenses, end-of-service gratuity)."""
    u = await who(req); need(u, "owner")
    cur = datetime.now(DUBAI).strftime("%Y-%m")
    cred = {r["month"]: float(r["amount"]) for r in await S.pool.fetch(
        "select month, amount from app.crm_expenses where category='Amortization' and month >= $1", FUND_START)}
    sp = await S.pool.fetch("select * from app.crm_fund_spend order by month, created_at")
    months, m, bal, last = [], FUND_START, 0.0, None
    while m <= cur:
        c = cred.get(m)
        expected = c is None and last is not None and m == cur  # this month not entered yet: the usual amount
        cin = c if c is not None else (last if expected else 0.0)
        out = sum(float(s["amount"]) for s in sp if s["month"] == m)
        bal += cin - out
        months.append({"month": m, "in": cin, "out": out, "diff": cin - out, "balance": round(bal, 2), "expected": expected})
        if c is not None:
            last = c
        m = _months_back(m, -1)
    kits = {}
    for k in await S.pool.fetch("select * from app.crm_kits order by kit, pos, item"):
        kits.setdefault(k["kit"], []).append({"id": k["id"].hex, "item": k["item"], "price": float(k["price"]) if k["price"] is not None else None})
    return {"months": months, "balance": round(bal, 2), "start": FUND_START,
            "spend": [{"id": s["id"].hex, "month": s["month"], "amount": float(s["amount"]), "what": s["what"], "category": s["category"]} for s in sp],
            "categories": FUND_CATS,
            "byCategory": {c: round(sum(float(s["amount"]) for s in sp if s["category"] == c), 2) for c in FUND_CATS},
            "kits": [{"name": n, "items": it, "total": sum(i["price"] or 0 for i in it)} for n, it in kits.items()]}


@router.post("/api/crm/fund/spend")
async def fund_spend(req: Request):
    """Owner: paid from the fund {month, amount, category, what}; with id: change that line; {id, delete: true} removes it."""
    u = await who(req); need(u, "owner")
    b = await req.json()
    if b.get("delete"):
        await S.pool.execute("delete from app.crm_fund_spend where id=$1", uuid.UUID(b["id"]))
        return {"ok": True}
    m = str(b.get("month") or "")
    if not re.fullmatch(r"\d{4}-\d{2}", m):
        raise HTTPException(400, "month is YYYY-MM")
    try:
        amt = float(str(b.get("amount")).replace(",", ""))
    except ValueError:
        raise HTTPException(400, "amount must be a number")
    cat = b.get("category") if b.get("category") in FUND_CATS else "Other"
    if b.get("id"):  # change the category / text / amount of a line
        await S.pool.execute("update app.crm_fund_spend set month=$2, amount=$3, what=$4, category=$5 where id=$1",
                             uuid.UUID(b["id"]), m, amt, clean(b.get("what"), 200) or cat, cat)
        return {"ok": True}
    await S.pool.execute("insert into app.crm_fund_spend (month, amount, what, category) values ($1,$2,$3,$4)", m, amt, clean(b.get("what"), 200) or cat, cat)
    return {"ok": True}


@router.post("/api/crm/fund/kit")
async def fund_kit(req: Request):
    """Owner: add an item to a kit {kit, item, price}, or {id, delete: true}."""
    u = await who(req); need(u, "owner")
    b = await req.json()
    if b.get("delete"):
        await S.pool.execute("delete from app.crm_kits where id=$1", uuid.UUID(b["id"]))
        return {"ok": True}
    kit, item = clean(b.get("kit"), 80), clean(b.get("item"), 120)
    if not kit or not item:
        raise HTTPException(400, "kit and item are required")
    try:
        price = float(str(b.get("price")).replace(",", "")) if str(b.get("price") or "").strip() else None
    except ValueError:
        raise HTTPException(400, "price must be a number")
    pos = await S.pool.fetchval("select coalesce(max(pos), 0) + 1 from app.crm_kits where kit=$1", kit)
    await S.pool.execute("insert into app.crm_kits (kit, item, price, pos) values ($1,$2,$3,$4)", kit, item, price, pos)
    return {"ok": True}


@router.get("/api/crm/finance")
async def finance(req: Request):
    u = await who(req); need(u, "owner")
    cur = datetime.now(DUBAI).strftime("%Y-%m")
    hist = {r["month"]: r for r in await S.pool.fetch("select * from app.crm_history")}
    plan = {r["month"]: r for r in await S.pool.fetch("select * from app.crm_plan")}
    exp = {}
    for r in await S.pool.fetch("select month, category, amount from app.crm_expenses"):
        exp.setdefault(r["month"], {})[r["category"]] = float(r["amount"])
    for mm, ex in exp.items():  # no designers any more: old design costs are kept under Other
        if "Designs" in ex:
            ex["Other"] = round(ex.get("Other", 0) + ex.pop("Designs"), 2)
    acq = {r["m"]: float(r["fee"]) for r in await S.pool.fetch(
        "select to_char(date, 'YYYY-MM') m, sum(fee) fee from app.crm_zoho_payments where fee > 0 group by 1")}
    deals = await S.pool.fetch("""select to_char(o.paid_at at time zone 'Asia/Dubai','YYYY-MM') m, o.package_price, o.kind, o.partner_id,
                                  coalesce((select sum(case when m.custom then coalesce(m.standard_amount, m.amount) else m.amount end)
                                            from app.crm_commissions m where m.object_id=o.id), 0) payout,
                                  coalesce((select sum(greatest(m.amount - coalesce(m.standard_amount, m.amount), 0))
                                            from app.crm_commissions m where m.object_id=o.id and m.custom), 0) topup
                                  from app.crm_objects o where o.status<>'cancelled' and o.paid and o.paid_at is not null
                                  and to_char(o.paid_at at time zone 'Asia/Dubai','YYYY-MM') >= $1""", TEST_FROM)
    insp = {r["m"]: r for r in await S.pool.fetch("""
        with d as (select distinct on (lower(regexp_replace(coalesce(i.meta->>'project',''),'\\W','','g')),
                                       lower(regexp_replace(coalesce(i.meta->>'unit',''),'\\W','','g')), i.kind,
                                       (coalesce(i.done_at, i.updated_at) at time zone 'Asia/Dubai')::date)
                          i.id, to_char(coalesce(i.done_at, i.updated_at) at time zone 'Asia/Dubai','YYYY-MM') m
                   from app.inspections i where i.status='complete' and coalesce(i.meta->>'unit','') !~* 'test')
        select d.m, count(distinct d.id) n, count(distinct mb.inspector_id) insp from d left join app.members mb on mb.inspection_id=d.id group by 1""")}
    rep_h = {r["m"]: float(r["h"]) for r in await S.pool.fetch("""
        select to_char(d.updated_at at time zone 'Asia/Dubai','YYYY-MM') m,
               avg(extract(epoch from d.updated_at - ((o.inspection_date + coalesce(o.inspection_end, o.inspection_time, '18:00')::time)
                                                      at time zone 'Asia/Dubai')) / 3600) h
        from app.crm_docs d join app.crm_objects o on o.id=d.object_id
        where d.kind='sent_primary' and d.path is not null and o.inspection_date is not null group by 1""")}
    first = min([*hist.keys(), *plan.keys(), *exp.keys(), CRM_START])
    last = max([*plan.keys(), cur])
    rows, cum_pg, cum_fg, cum_pn, cum_fn = [], 0.0, 0.0, 0.0, 0.0
    for m in _months(first, last):
        future = m > cur
        e = dict(exp.get(m, {}))
        fees_typed = e.get("Fees / bank")
        if acq.get(m) and m >= CRM_START:  # acquiring fees from Zoho Books payments come on top of what is typed in
            e["Fees / bank"] = round((fees_typed or 0) + acq[m], 2)
        h = hist.get(m)
        leads = float(h["leads"]) if h and h["leads"] is not None else None
        ds = [d for d in deals if d["m"] == m]
        auto = {"Tax": round(sum(split_vat(d["package_price"])[1] for d in ds), 2),
                "Partner payouts": round(sum(float(d["payout"]) for d in ds), 2),
                "Top-ups": round(sum(float(d["topup"]) for d in ds), 2)}
        crm_n, crm_gross = len(ds), sum(float(d["package_price"] or 0) for d in ds)   # with VAT, like the sheet
        if m >= CRM_START:
            n, gross = crm_n, crm_gross
            remote = sum(1 for d in ds if d["kind"] == "handover")
            remote_gross = sum(float(d["package_price"] or 0) for d in ds if d["kind"] == "handover")
            e.update(auto)
            by_p = {}
            for d in ds:
                if d["partner_id"]:
                    by_p[d["partner_id"]] = by_p.get(d["partner_id"], 0) + 1
            top_share = (max(by_p.values()) / n) if by_p and n else None
        else:
            h = hist.get(m)
            n = float(h["deals"]) if h and h["deals"] is not None else None
            gross = float(h["gross"]) if h and h["gross"] is not None else None
            remote = float(h["remote"]) if h and h["remote"] is not None else None
            remote_gross, top_share = None, None
        total_exp = round(sum(v for c, v in e.items() if c not in BELOW_LINE), 2) if e else (None if future else 0.0)
        net = round(gross - total_exp, 2) if gross is not None and total_exp is not None and not future else None
        after = round(net - sum(e.get(c, 0) for c in BELOW_LINE), 2) if net is not None else None
        h = hist.get(m)
        ins = insp.get(m)
        inspections = float(h["inspections"]) if h and h["inspections"] is not None else (ins["n"] if ins else None)
        inspectors = float(h["inspectors"]) if h and h["inspectors"] is not None else (ins["insp"] if ins else None)
        pl = plan.get(m)
        pg = float(pl["gross"]) if pl and pl["gross"] is not None else None
        pn = float(pl["net"]) if pl and pl["net"] is not None else None
        if pg is not None or (gross is not None and not future):
            cum_pg += pg or 0; cum_pn += pn or 0
            if not future:
                cum_fg += gross or 0; cum_fn += net or 0
        payouts = (e.get("Partner payouts", 0) + e.get("Top-ups", 0))
        rows.append({
            "month": m, "future": future, "source": "crm" if m >= CRM_START else "sheet", "leads": leads,
            "deals": None if future else n, "remote": None if future else remote,
            "remoteShare": (remote / n) if (not future and n and remote is not None) else None,
            "inspections": None if future else inspections, "inspectors": None if future else inspectors,
            "perInspector": (inspections / inspectors) if (not future and inspections and inspectors) else None,
            "gross": None if future else (round(gross, 2) if gross is not None else None),
            "expenses": e, "expensesTotal": None if future else total_exp, "net": net, "afterBelow": after,
            "feesTyped": fees_typed, "acquiring": acq.get(m) if m >= CRM_START else None,
            "noPrice": sum(1 for d in ds if not d["package_price"]) if not future else 0,
            "test": {"deals": crm_n, "gross": round(crm_gross, 2), **auto} if TEST_FROM <= m < CRM_START and not future else None,
            "ticket": (gross / n) if (not future and gross is not None and n) else None,
            "remoteTicket": (remote_gross / remote) if (remote_gross is not None and remote) else None,
            "payoutShare": (payouts / gross) if (not future and gross) else None, "topPartnerShare": top_share,
            "reportHours": rep_h.get(m),
            "plan": {k: (float(pl[k]) if pl and pl[k] is not None else None) for k in ("deals", "remote", "inspections", "gross", "net")},
            "cum": {"planGross": cum_pg if pl else None, "factGross": None if future else cum_fg,
                    "planNet": cum_pn if pl else None, "factNet": None if future else cum_fn},
        })
    vat_paid = {r["quarter"]: {"amount": float(r["amount"]) if r["amount"] is not None else None, "on": iso(r["paid_on"])}
                for r in await S.pool.fetch("select * from app.crm_vat_paid")}
    return {"months": rows, "categories": EXPENSE_CATS, "autoCategories": AUTO_CATS, "belowLine": BELOW_LINE, "crmStart": CRM_START, "testFrom": TEST_FROM, "targets": TARGETS, "current": cur,
            "vat": {"from": VAT_FROM, "paid": vat_paid}}


VAT_FROM = "2026-08"  # first VAT quarter shown in Finance (Aug–Oct 2026, already paid)


@router.post("/api/crm/finance/vat")
async def finance_vat(req: Request):
    """Owner: a VAT quarter paid {quarter: 'YYYY-MM' (first month), paid: true, amount, date} or not paid {paid: false}."""
    u = await who(req); need(u, "owner")
    b = await req.json()
    q = str(b.get("quarter") or "")
    if not re.fullmatch(r"\d{4}-\d{2}", q) or int(q[5:]) % 3 != 2:
        raise HTTPException(400, "quarter is the first month: Feb, May, Aug or Nov")
    if not b.get("paid"):
        await S.pool.execute("delete from app.crm_vat_paid where quarter=$1", q)
        return {"ok": True}
    try:
        amt = float(str(b.get("amount")).replace(",", "")) if str(b.get("amount") or "").strip() else None
        on = date.fromisoformat(b["date"]) if b.get("date") else today()
    except ValueError:
        raise HTTPException(400, "amount must be a number, date YYYY-MM-DD")
    await S.pool.execute("""insert into app.crm_vat_paid (quarter, amount, paid_on) values ($1,$2,$3)
                            on conflict (quarter) do update set amount=excluded.amount, paid_on=excluded.paid_on""", q, amt, on)
    return {"ok": True}


@router.post("/api/crm/finance/expense")
async def finance_expense(req: Request):
    u = await who(req); need(u, "owner")
    b = await req.json()
    m, cat = str(b.get("month") or ""), clean(b.get("category"), 60)
    if not re.fullmatch(r"\d{4}-\d{2}", m) or not cat:
        raise HTTPException(400, "month and category are required")
    if cat in AUTO_CATS and m >= CRM_START:
        raise HTTPException(400, f"{cat} is counted from the deals from {CRM_START} on")
    v = str(b.get("amount") if b.get("amount") is not None else "").replace(",", "").replace(" ", "").strip()
    if cat == "Other":  # old design costs are shown inside Other: saving Other replaces both
        await S.pool.execute("delete from app.crm_expenses where month=$1 and category='Designs'", m)
    if not v:
        await S.pool.execute("delete from app.crm_expenses where month=$1 and category=$2", m, cat)
    else:
        try:
            a = float(v)
        except ValueError:
            raise HTTPException(400, "amount must be a number")
        await S.pool.execute("""insert into app.crm_expenses (month, category, amount) values ($1,$2,$3)
                                on conflict (month, category) do update set amount=excluded.amount""", m, cat, a)
    return {"ok": True}


@router.post("/api/crm/finance/history")
async def finance_history(req: Request):
    """Sheet-era months (before CRM_START): totals typed in. Leads are typed in for every month."""
    u = await who(req); need(u, "owner")
    b = await req.json()
    m, f = str(b.get("month") or ""), b.get("field")
    if not re.fullmatch(r"\d{4}-\d{2}", m) or f not in ("leads", "deals", "gross", "remote", "inspections", "inspectors"):
        raise HTTPException(400, "bad cell")
    if f != "leads" and m >= CRM_START:
        raise HTTPException(400, f"from {CRM_START} this is counted by the CRM")
    v = str(b.get("value") if b.get("value") is not None else "").replace(",", "").replace(" ", "").strip()
    try:
        val = float(v) if v else None
    except ValueError:
        raise HTTPException(400, "must be a number")
    await S.pool.execute(f"""insert into app.crm_history (month, {f}) values ($1,$2) on conflict (month) do update set {f}=excluded.{f}""", m, val)
    return {"ok": True}


@router.post("/api/crm/finance/plan")
async def finance_plan(req: Request):
    u = await who(req); need(u, "owner")
    b = await req.json()
    m, f = str(b.get("month") or ""), b.get("field")
    if not re.fullmatch(r"\d{4}-\d{2}", m) or f not in ("deals", "remote", "inspections", "gross", "net"):
        raise HTTPException(400, "bad plan cell")
    v = str(b.get("value") if b.get("value") is not None else "").replace(",", "").replace(" ", "").strip()
    try:
        val = float(v) if v else None
    except ValueError:
        raise HTTPException(400, "must be a number")
    await S.pool.execute(f"""insert into app.crm_plan (month, {f}) values ($1,$2) on conflict (month) do update set {f}=excluded.{f}""", m, val)
    return {"ok": True}


# ─────────────────────────────── team analytics (owner) ───────────────────────────────
@router.post("/api/crm/activity")
async def crm_activity(req: Request):
    """Called on clicks and typing: each action opens a 10 s window; overlapping windows merge; idle time is not counted."""
    u = await who(req)
    if u["crm"] == "partner":
        return {"ok": True}
    await S.pool.execute("""insert into app.crm_activity (inspector_id, day, ms, last_at) values ($1, (now() at time zone 'Asia/Dubai')::date, 0, now())
                            on conflict (inspector_id, day) do update
                            set ms = app.crm_activity.ms + least(extract(epoch from now() - app.crm_activity.last_at) * 1000, 10000)::bigint,
                                last_at = now()""", u["id"])
    return {"ok": True}


def _med(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _share(xs, ok):
    xs = [x for x in xs if x is not None]
    return (sum(1 for x in xs if ok(x)) / len(xs)) if xs else None


@router.get("/api/crm/team")
async def team(req: Request, month: str = ""):
    """How each inspector and each admin works: speed of reports, load, quality of work, tasks and follow-ups on time."""
    u = await who(req); need(u, "owner")
    if month and not re.fullmatch(r"\d{4}-\d{2}", month):
        raise HTTPException(400, "bad month")
    if month:
        y, m = map(int, month.split("-"))
        a = datetime(y, m, 1, tzinfo=DUBAI); z = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=DUBAI)
    else:
        a, z = datetime(2000, 1, 1, tzinfo=DUBAI), datetime.now(DUBAI) + timedelta(days=1)
    people = {r["id"]: r for r in await S.pool.fetch("select id, name, telegram_id, role from app.inspectors where approved")}
    # ---- inspections: one row per (inspection, member)
    ins = await S.pool.fetch("""
        with i as (select i.id, i.kind, i.created_at, i.done_at, i.source from app.inspections i
                   where i.status='complete' and coalesce(i.meta->>'unit','') !~* 'test'
                     and coalesce(i.done_at, i.updated_at) >= $1 and coalesce(i.done_at, i.updated_at) < $2),
             it as (select inspection_id, min(created_at) first_at, max(created_at) last_at,
                           count(*) filter (where sev in ('Critical','Medium','Minor')) defects,
                           count(*) filter (where sev='Critical') critical,
                           sum(coalesce(array_length(photos,1),0)) photos
                    from app.items where inspection_id in (select id from i) group by 1),
             rp as (select inspection_id, min(finished_at) ready from app.reports where status='done' and inspection_id in (select id from i) group by 1)
        select i.*, m.inspector_id, it.first_at, it.last_at, it.defects, it.critical, it.photos, coalesce(rp.ready, i.done_at) ready,
               (select sum(ms) from app.activity ac where ac.inspection_id=i.id and ac.inspector_id=m.inspector_id) active_ms
        from i join app.members m on m.inspection_id=i.id left join it on it.inspection_id=i.id left join rp on rp.inspection_id=i.id""", a, z)
    # report sent to the client: visit end -> screenshot uploaded (CRM)
    sent = await S.pool.fetch("""
        select o.inspector_id, d.updated_by, d.kind,
               extract(epoch from d.updated_at - (((case when d.kind='sent_primary' then o.inspection_date else o.reinspection_date end)
                    + coalesce((case when d.kind='sent_primary' then o.inspection_end else o.reinspection_end end)::time,
                               coalesce(case when d.kind='sent_primary' then o.inspection_time else o.reinspection_time end, '16:00')::time + interval '2 hours'))
                    at time zone 'Asia/Dubai')) / 3600 h
        from app.crm_docs d join app.crm_objects o on o.id=d.object_id
        where d.kind in ('sent_primary','sent_desnag') and d.path is not null and d.path not like 'url:%'
          and (case when d.kind='sent_primary' then o.inspection_date else o.reinspection_date end) is not null
          and d.updated_at >= $1 and d.updated_at < $2""", a, z)
    insp_out = []
    for pid in {r["inspector_id"] for r in ins} | {r["inspector_id"] for r in sent if r["inspector_id"]}:
        rs = [r for r in ins if r["inspector_id"] == pid]
        rh = [max(0.0, (r["ready"] - r["last_at"]).total_seconds() / 3600) for r in rs if r["ready"] and r["last_at"]]
        site = [(r["last_at"] - r["first_at"]).total_seconds() / 3600 for r in rs if r["first_at"] and r["last_at"]]
        site = [x for x in site if x < 12]  # a span over 12 h means the inspection was reopened later
        sh = [max(0.0, float(r["h"])) for r in sent if r["inspector_id"] == pid and r["h"] is not None]
        snag = [r for r in rs if r["kind"] == "snag"]
        days = {r["last_at"].astimezone(DUBAI).date() for r in rs if r["last_at"]}
        dfx = [r["defects"] or 0 for r in snag]
        p = people.get(pid)
        insp_out.append({
            "id": pid.hex, "name": S.shown_name(p["name"], p["telegram_id"]) if p else "—",
            "inspections": len(rs), "snag": len(snag), "desnag": len(rs) - len(snag), "days": len(days),
            "reportH": _med(rh), "report24": _share(rh, lambda x: x <= 24), "reportN": len(rh),
            "sentH": _med(sh), "sent24": _share(sh, lambda x: x <= 24), "sentN": len(sh),
            "siteH": _med(site), "activeMin": _med([r["active_ms"] / 60000 for r in rs if r["active_ms"]]),
            "defects": (sum(dfx) / len(dfx)) if dfx else None,
            "critical": (sum(r["critical"] or 0 for r in snag) / sum(dfx)) if sum(dfx) else None,
            "photos": (sum(r["photos"] or 0 for r in rs) / sum((r["defects"] or 0) for r in rs)) if sum((r["defects"] or 0) for r in rs) else None})
    insp_out.sort(key=lambda x: -x["inspections"])
    # ---- admins (and owner): CRM work
    tk = await S.pool.fetch("""select assignee_id, done_by, kind, due, done_at from app.crm_tasks
                               where (done_at >= $1 and done_at < $2) or (done_at is null and due < $3)""", a, z, today())
    ev = await S.pool.fetch("""select created_by, kind, body, created_at from app.crm_events
                               where created_at >= $1 and created_at < $2 and created_by is not null""", a, z)
    new = await S.pool.fetch("select created_by, count(*) n from app.crm_objects where created_at >= $1 and created_at < $2 group by 1", a, z)
    docs_speed = await S.pool.fetch("""select o.owner_id, extract(epoch from e.created_at - o.created_at)/86400 d from app.crm_events e
                                       join app.crm_objects o on o.id=e.object_id
                                       where e.kind='stage' and (e.body like 'Agreement & docs →%' or e.body like 'Documents & contract →%') and e.created_at >= $1 and e.created_at < $2""", a, z)
    act = {r["inspector_id"]: r for r in await S.pool.fetch("""select inspector_id, sum(ms) ms, count(*) filter (where ms > 60000) days
                                                               from app.crm_activity where day >= $1::date and day < $2::date group by 1""",
                                                            a.date(), z.date())}
    adm_out = []
    for pid, p in people.items():
        boss = p["role"] == "manager" or (p["telegram_id"] and int(p["telegram_id"]) in OWNERS)
        if not boss:
            continue
        done = [r for r in tk if r["done_by"] == pid and r["done_at"]]
        on_time = [r["done_at"].astimezone(DUBAI).date() <= r["due"] for r in done]
        fu = [r for r in done if r["kind"] == "followup"]
        late_open = [r for r in tk if r["assignee_id"] == pid and not r["done_at"]]
        mine = [r for r in ev if r["created_by"] == pid]
        sh = [max(0.0, float(r["h"])) for r in sent if r["updated_by"] == pid and r["h"] is not None]
        ds = [float(r["d"]) for r in docs_speed if r["owner_id"] == pid]
        row = {"id": pid.hex, "name": S.shown_name(p["name"], p["telegram_id"]), "owner": bool(p["telegram_id"] and int(p["telegram_id"]) in OWNERS),
               "deals": next((r["n"] for r in new if r["created_by"] == pid), 0),
               "tasksDone": len(done), "onTime": (sum(on_time) / len(on_time)) if on_time else None,
               "followups": len(fu), "followupsOnTime": (sum(1 for r in fu if r["done_at"].astimezone(DUBAI).date() <= r["due"]) / len(fu)) if fu else None,
               "overdue": sum(1 for r in late_open if r["kind"] == "task"), "overdueFu": sum(1 for r in late_open if r["kind"] == "followup"),
               "docs": sum(1 for r in mine if r["kind"] == "doc" and "uploaded" in (r["body"] or "")),
               "notes": sum(1 for r in mine if r["kind"] in ("comment", "followup")),
               "activeDays": len({r["created_at"].astimezone(DUBAI).date() for r in mine}),
               "sentH": _med(sh), "sent24": _share(sh, lambda x: x <= 24), "sentN": len(sh), "docsDays": _med(ds), "docsN": len(ds),
               "crmMin": round(float(act[pid]["ms"]) / 60000) if pid in act else 0, "crmDays": act[pid]["days"] if pid in act else 0}
        if any(v for k, v in row.items() if k not in ("id", "name", "owner")):
            adm_out.append(row)
    adm_out.sort(key=lambda x: (x["owner"], -x["tasksDone"]))
    return {"inspectors": insp_out, "admins": adm_out, "current": datetime.now(DUBAI).strftime("%Y-%m"), "month": month}


_exports = {}  # job id -> state; the ZIP is built on disk, never in memory


async def _build_export(job, month):
    """Month close, ZIP on disk:
    <YYYY-MM> deals/<Client — Building Unit>/<Document>   deals paid this month, with all their documents
    Added in <YYYY-MM> to earlier months/<deal's month>/<Client — Building Unit>/<Document>   documents uploaded this month
        to deals paid in an earlier month, to add to those months' folders
    Deals.csv   one line per document with its deal, month and upload date."""
    import tempfile
    y, m = map(int, month.split("-"))
    a = datetime(y, m, 1, tzinfo=DUBAI); z = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=DUBAI)
    base = """select o.client_name, o.building, o.unit, o.package, o.package_price, to_char(o.paid_at at time zone 'Asia/Dubai','YYYY-MM') pm,
                     d.kind, d.path, d.filename, d.updated_at from app.crm_objects o
              join app.crm_docs d on d.object_id=o.id and d.path is not null where o.paid and o.status<>'cancelled' and """
    now_ = await S.pool.fetch(base + "o.paid_at >= $1 and o.paid_at < $2 order by o.client_name", a, z)
    late = await S.pool.fetch(base + "o.paid_at < $1 and d.updated_at >= $1 and d.updated_at < $2 order by pm, o.client_name", a, z)
    job.update(total=len(now_) + len(late), done=0)
    safe = lambda s: re.sub(r"[^\w .\-]+", "_", s or "").strip()[:80]
    lines = ["section,deal_month,client,building,unit,package,price_incl_vat,document,uploaded"]
    fd, path = tempfile.mkstemp(prefix=f"snaggit-{month}-", suffix=".zip"); os.close(fd)
    job["path"] = path
    names = set()

    def uniq(n):
        k, i = n, 2
        while k in names:
            root, ext = os.path.splitext(n); k = f"{root} ({i}){ext}"; i += 1
        names.add(k)
        return k

    async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=15), follow_redirects=True) as h:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:  # PDFs and photos are compressed already
            async def put(folder, r):
                if r["path"].startswith("url:"):  # report PDF kept by Snaggit AI: streamed straight into the ZIP
                    links = r["path"][4:].split("\n")
                    for n, link in enumerate(links, 1):
                        if ".supabase.co/" not in link:
                            continue  # Google Drive links need the owner's sign-in: not downloadable here
                        async with h.stream("GET", link) as got:
                            if got.status_code >= 300:
                                continue
                            with zf.open(uniq(folder + (f" part {n}" if len(links) > 1 else "") + ".pdf"), "w", force_zip64=True) as w:
                                async for chunk in got.aiter_bytes(1 << 20):
                                    w.write(chunk)
                    return
                got = await S.storage_call("GET", f"object/authenticated/{DOC_BKT}/{r['path']}")
                if got.status_code < 300:
                    zf.writestr(uniq(folder + os.path.splitext(r["filename"] or "")[1][:10]), got.content)

            for sec, rows, top in (("this month", now_, f"{month} deals"), ("added later", late, f"Added in {month} to earlier months")):
                for r in rows:
                    deal = f"{safe(r['client_name'])} — {safe(r['building'])} {safe(r['unit'])}"
                    doc = safe(DOCS.get(r["kind"], r["kind"]))
                    folder = f"{top}/{deal}/{doc}" if sec == "this month" else f"{top}/{r['pm']}/{deal}/{doc}"
                    try:
                        await put(folder, r)
                    except Exception as ex:
                        S.log.warning(f"export {month} {folder}: {ex!r}")
                        job.setdefault("skipped", []).append(f"{deal} · {doc}")
                    lines.append(",".join('"' + str(x).replace('"', "'") + '"' for x in (
                        sec, r["pm"], r["client_name"], r["building"], r["unit"], r["package"], r["package_price"], DOCS.get(r["kind"], r["kind"]),
                        r["updated_at"].astimezone(DUBAI).strftime("%Y-%m-%d"))))
                    job["done"] += 1
            zf.writestr("Deals.csv", "\ufeff" + "\n".join(lines))
            zf.writestr("README.txt", f"Snaggit month close {month}\n\n"
                        f"{month} deals: deals marked paid in {month} ({len({(r['client_name'], r['unit']) for r in now_})}), with all their documents.\n"
                        f"Added in {month} to earlier months: documents uploaded in {month} to deals paid before {month} "
                        f"({len(late)} files). Add them to those months' folders.\n"
                        + (f"\nCould not be added ({len(job.get('skipped', []))}):\n" + "\n".join(job.get("skipped", [])) + "\n" if job.get("skipped") else ""))
    job.update(state="ready", size=os.path.getsize(path), at=time.time())


async def _run_export(jid, month):
    job = _exports[jid]
    try:
        await _build_export(job, month)
    except Exception as e:
        S.log.warning(f"export {month}: {e!r}")
        job.update(state="error", error=str(e)[:200], at=time.time())
    # clean up old archives after an hour
    for k, j in list(_exports.items()):
        if j.get("at") and time.time() - j["at"] > 3600:
            try:
                os.remove(j.get("path") or "")
            except OSError:
                pass
            _exports.pop(k, None)


@router.post("/api/crm/export")
async def export_start(req: Request):
    u = await who(req); need(u, "owner")
    month = str((await req.json()).get("month") or "")
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise HTTPException(400, "month = YYYY-MM")
    busy = next((k for k, j in _exports.items() if j["month"] == month and j["state"] == "building"), None)
    if busy:
        return {"id": busy}
    jid = secrets.token_urlsafe(16)
    _exports[jid] = {"month": month, "state": "building", "done": 0, "total": None}
    asyncio.create_task(_run_export(jid, month))
    return {"id": jid}


@router.get("/api/crm/export/{jid}")
async def export_status(jid: str, req: Request):
    u = await who(req); need(u, "owner")
    j = _exports.get(jid)
    if not j:
        raise HTTPException(404, "This archive is gone — start it again")
    return {k: j.get(k) for k in ("month", "state", "done", "total", "size", "error", "skipped")}


@router.get("/api/crm/export/{jid}/file")
async def export_file(jid: str):
    """The link itself is the key (random, one hour): the browser downloads it straight to disk."""
    j = _exports.get(jid)
    if not j or j["state"] != "ready" or not os.path.exists(j.get("path") or ""):
        raise HTTPException(404, "This archive is gone — start it again")
    return FileResponse(j["path"], media_type="application/zip", filename=f"snaggit-{j['month']}.zip")


# ─────────────────────────────── people ───────────────────────────────
@router.get("/api/crm/users")
async def users(req: Request):
    u = await who(req)
    rows = await S.pool.fetch("""select x.id, x.telegram_id, x.name, x.role, x.approved, x.declined, p.name partner from app.inspectors x
                                 left join app.crm_partners p on p.user_id=x.id order by x.approved, x.name""")
    show_all = u["crm"] == "owner"
    return {"users": [{"id": r["id"].hex, "name": S.shown_name(r["name"], r["telegram_id"]), "declined": r["declined"], "role": "owner" if r["telegram_id"] and int(r["telegram_id"]) in OWNERS
                       else ("partner" if r["partner"] else ("admin" if r["role"] == "manager" else "inspector")), "approved": r["approved"],
                       "partner": r["partner"]}
                      for r in rows if not r["partner"] and (show_all or r["approved"])]}


@router.patch("/api/crm/users/{xid}")
async def patch_user(xid: uuid.UUID, req: Request):
    u = await who(req); need(u, "owner")
    b = await req.json()
    if "approved" in b:  # revoking also hides them from the access requests in Snaggit AI
        await S.pool.execute("update app.inspectors set approved=$1, declined=not $1 where id=$2", bool(b["approved"]), xid)
    if b.get("role") in ("admin", "inspector"):
        await S.pool.execute("update app.inspectors set role=$1 where id=$2", "manager" if b["role"] == "admin" else "inspector", xid)
    S._me_cache.clear()
    return {"ok": True}


@router.get("/api/crm/partners")
async def partners(req: Request):
    u = await who(req); need(u, "owner")
    return {"partners": [r["name"] for r in await S.pool.fetch("select name from app.crm_partners order by name")]}


# ─────────────────────────────── money: VAT, partner commissions ───────────────────────────────
VAT = 0.05  # prices are entered with VAT; commissions and profit are counted on the price without it


def split_vat(price) -> tuple:
    price = float(price or 0)
    net = round(price / (1 + VAT), 2)
    return net, round(price - net, 2)


def comm_status(client_paid: bool, rows: list) -> str:
    """pending: client hasn't paid yet · due: we owe it · paid: paid out · none."""
    if not rows:
        return "none"
    if all(m.get("paidOut") or m.get("paid_out_at") for m in rows):
        return "paid"
    return "due" if client_paid else "pending"


async def recalc(oid, c=None):
    """Work out the deal's commissions from its partner (level 1) and the partner's club (level 2). Paid-out lines stay as they were."""
    async def run(c):
        o = await c.fetchrow("select package_price, partner_id, custom_commission, package, ptype from app.crm_objects where id=$1", oid)
        if not o:
            return
        net, _ = split_vat(o["package_price"])
        std = await c.fetchval("select price from app.crm_prices where package=$1 and ptype=$2", o["package"], o["ptype"])
        club_base = float(std) if std is not None else net  # the club earns on the list price (without VAT), as if closed at list price
        want = {}  # level -> (partner, pct, amount, custom)
        p = await c.fetchrow("select id, pct, parent_id, club_pct, self_club from app.crm_partners where id=$1", o["partner_id"]) if o["partner_id"] else None
        if p:
            std1 = round(net * float(p["pct"]) / 100, 2)
            if o["custom_commission"] is not None:  # agreed a fixed payout: the part above the partner's % is a top-up
                want[1] = (p["id"], float(p["pct"]), round(float(o["custom_commission"]), 2), True, net, False, std1)
            elif float(p["pct"]) > 0:
                want[1] = (p["id"], float(p["pct"]), std1, False, net, False, std1)
            if p["parent_id"] and p["parent_id"] != p["id"]:
                q = await c.fetchrow("select id, club_pct from app.crm_partners where id=$1", p["parent_id"])
                if q and float(q["club_pct"]) > 0:
                    a2 = round(club_base * float(q["club_pct"]) / 100, 2)
                    want[2] = (q["id"], float(q["club_pct"]), a2, False, club_base, std is not None, a2)
            elif p["self_club"] and float(p["club_pct"]) > 0 and o["custom_commission"] is None:
                # this partner's own deals also earn their club % (an agreed custom payout already covers everything)
                a2 = round(club_base * float(p["club_pct"]) / 100, 2)
                want[2] = (p["id"], float(p["club_pct"]), a2, False, club_base, std is not None, a2)
        have = {r["level"]: r for r in await c.fetch("select * from app.crm_commissions where object_id=$1", oid)}
        for lvl in (1, 2):
            if have.get(lvl) and have[lvl]["paid_out_at"]:
                continue  # already paid out: never rewritten
            if lvl in want:
                pid, pct, amount, custom, base, standard, std_amount = want[lvl]
                await c.execute("""insert into app.crm_commissions (object_id, level, partner_id, pct, base, amount, custom, standard, standard_amount)
                                   values ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                                   on conflict (object_id, level) do update set partner_id=excluded.partner_id, pct=excluded.pct,
                                   base=excluded.base, amount=excluded.amount, custom=excluded.custom, standard=excluded.standard,
                                   standard_amount=excluded.standard_amount""",
                                oid, lvl, pid, pct, base, amount, custom, standard, std_amount)
            elif lvl in have:
                await c.execute("delete from app.crm_commissions where object_id=$1 and level=$2", oid, lvl)
    if c:
        await run(c)
    else:
        async with S.pool.acquire() as c, c.transaction():
            await run(c)


async def recalc_partner(pid):
    for r in await S.pool.fetch("""select o.id from app.crm_objects o join app.crm_partners p on p.id=o.partner_id
                                   where o.status<>'cancelled' and (p.id=$1 or p.parent_id=$1)""", pid):
        await recalc(r["id"])


def _money(rows):
    t = {"pending": 0.0, "due": 0.0, "paid": 0.0}
    for r in rows:
        st = "paid" if r["paid_out_at"] else ("due" if r["paid"] else "pending")
        t[st] += float(r["amount"])
    return {k: round(v, 2) for k, v in t.items()}


@router.get("/api/crm/partners/full")
async def partners_full(req: Request):
    u = await who(req); need(u, "owner")
    ps = await S.pool.fetch("""select p.*, x.name login_name, pp.name parent_name,
                               (select count(*) from app.crm_objects o where o.partner_id=p.id and o.status<>'cancelled') deals
                               from app.crm_partners p left join app.inspectors x on x.id=p.user_id
                               left join app.crm_partners pp on pp.id=p.parent_id order by p.name""")
    cm = await S.pool.fetch("""select m.partner_id, m.amount, m.paid_out_at, o.paid from app.crm_commissions m
                               join app.crm_objects o on o.id=m.object_id where o.status<>'cancelled'""")
    by = {}
    for r in cm:
        by.setdefault(r["partner_id"], []).append(r)
    return {"partners": [{"id": p["id"].hex, "name": p["name"], "pct": float(p["pct"]), "clubPct": float(p["club_pct"]), "selfClub": p["self_club"],
                          "brokers": sum(1 for x in ps if x["parent_id"] == p["id"]),
                          "parentId": p["parent_id"].hex if p["parent_id"] else None, "parent": p["parent_name"],
                          "userId": p["user_id"].hex if p["user_id"] else None, "login": p["login_name"], "deals": p["deals"],
                          "joined": iso(p["joined_at"].astimezone(DUBAI).date()) if p["joined_at"] else None, "invited": bool(p["invite_hash"]), "link": bool(p["access_hash"]),
                          "linkDate": iso(p["access_created_at"].astimezone(DUBAI).date()) if p["access_created_at"] else None,
                          "seen": iso(p["last_seen_at"].astimezone(DUBAI).date()) if p["last_seen_at"] else None,
                          "money": _money(by.get(p["id"], []))} for p in ps]}


@router.post("/api/crm/partners")
async def partner_add(req: Request):
    u = await who(req); need(u, "owner")
    b = await req.json()
    async with S.pool.acquire() as c, c.transaction():
        pid = await partner_id(c, b.get("name"))
    if not pid:
        raise HTTPException(400, "name is required")
    return {"id": pid.hex}


@router.patch("/api/crm/partners/{pid}")
async def partner_edit(pid: uuid.UUID, req: Request):
    u = await who(req); need(u, "owner")
    b = await req.json()
    sets, args = [], []
    if "pct" in b:
        try:
            v = float(str(b["pct"]).replace(",", ".").replace("%", "") or 0)
        except ValueError:
            raise HTTPException(400, "commission must be a number")
        if not 0 <= v <= 100:
            raise HTTPException(400, "commission must be 0–100 %")
        args.append(v); sets.append(f"pct=${len(args)}")
    if "clubPct" in b:
        try:
            v = float(str(b["clubPct"]).replace(",", ".").replace("%", "") or 0)
        except ValueError:
            raise HTTPException(400, "club commission must be a number")
        if not 0 <= v <= 100:
            raise HTTPException(400, "club commission must be 0–100 %")
        args.append(v); sets.append(f"club_pct=${len(args)}")
    if "parentId" in b:
        par = uuid.UUID(b["parentId"]) if b["parentId"] else None
        if par == pid:
            raise HTTPException(400, "a partner cannot be its own club")
        args.append(par); sets.append(f"parent_id=${len(args)}")
    if "selfClub" in b:
        args.append(bool(b["selfClub"])); sets.append(f"self_club=${len(args)}")
    if "userId" in b:
        args.append(uuid.UUID(b["userId"]) if b["userId"] else None); sets.append(f"user_id=${len(args)}")
    if "name" in b and clean(b["name"], 120):
        nm = clean(b["name"], 120)
        other = await S.pool.fetchrow("select id, name from app.crm_partners where lower(name)=lower($1) and id<>$2", nm, pid)
        if other:  # the name is taken: the page offers to merge the two
            raise HTTPException(409, f"merge:{other['id'].hex}:{other['name']}")
        args.append(nm); sets.append(f"name=${len(args)}")
    if not sets:
        return {"ok": True}
    args.append(pid)
    try:
        await S.pool.execute(f"update app.crm_partners set {', '.join(sets)} where id=${len(args)}", *args)
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "this login is already linked to another partner")
    S._me_cache.clear()
    await recalc_partner(pid)
    return {"ok": True}


@router.get("/api/crm/prices")
async def prices(req: Request):
    u = await who(req); need(u, "owner", "admin")
    rows = await S.pool.fetch("select package, ptype, price from app.crm_prices")
    return {"prices": {f"{r['package']}|{r['ptype']}": float(r["price"]) for r in rows}}


@router.post("/api/crm/prices")
async def set_prices(req: Request):
    """Owner sets the standard price list: {"prices": {"Care+|2BR": 4000, ...}} (prices without VAT, as in the price sheets; empty removes)."""
    u = await who(req); need(u, "owner")
    b = (await req.json()).get("prices") or {}
    async with S.pool.acquire() as c, c.transaction():
        for key, v in b.items():
            pkg, _, pt = key.partition("|")
            if pkg not in PACKAGES or pt not in PTYPES:
                raise HTTPException(400, f"unknown package / type: {key}")
            if v in (None, ""):
                await c.execute("delete from app.crm_prices where package=$1 and ptype=$2", pkg, pt)
                continue
            try:
                val = float(str(v).replace(",", ""))
            except ValueError:
                raise HTTPException(400, f"{key}: price must be a number")
            await c.execute("""insert into app.crm_prices (package, ptype, price) values ($1,$2,$3)
                               on conflict (package, ptype) do update set price=excluded.price""", pkg, pt, val)
    for r in await S.pool.fetch("""select distinct m.object_id from app.crm_commissions m where m.level=2 and m.paid_out_at is null"""):
        await recalc(r["object_id"])
    return {"ok": True}


@router.post("/api/crm/partners/{pid}/merge")
async def partner_merge(pid: uuid.UUID, req: Request):
    """Owner: the same person written twice. Deals, commissions and brokers of this partner move to `into`; this one is removed."""
    u = await who(req); need(u, "owner")
    into = uuid.UUID((await req.json())["into"])
    if into == pid:
        raise HTTPException(400, "same partner")
    async with S.pool.acquire() as c, c.transaction():
        src = await c.fetchrow("select name from app.crm_partners where id=$1", pid)
        dst = await c.fetchrow("select name from app.crm_partners where id=$1", into)
        if not src or not dst:
            raise HTTPException(404, "partner not found")
        objs = [r["id"] for r in await c.fetch("update app.crm_objects set partner_id=$2 where partner_id=$1 returning id", pid, into)]
        await c.execute("update app.crm_partners set parent_id=$2 where parent_id=$1 and id<>$2", pid, into)
        await c.execute("update app.crm_commissions set partner_id=$2 where partner_id=$1", pid, into)
        await c.execute("delete from app.crm_partners where id=$1", pid)
        for oid in objs:
            await log_event(c, oid, "system", f"Partner {src['name']} merged into {dst['name']}", u["id"])
    for oid in objs:
        await recalc(oid)
    await recalc_partner(into)
    return {"ok": True, "deals": len(objs)}


@router.post("/api/crm/partners/{pid}/invite")
async def partner_invite(pid: uuid.UUID, req: Request):
    """Owner: the partner's personal link. Opening it is the partner's only way in (read-only, their own page).
    A new link replaces the old one, which stops working."""
    u = await who(req); need(u, "owner")
    tok = secrets.token_urlsafe(24)
    n = await S.pool.execute("update app.crm_partners set access_hash=$1, access_created_at=now(), last_seen_at=null, invite_hash=null where id=$2",
                             hashlib.sha256(tok.encode()).hexdigest(), pid)
    if n.endswith(" 0"):
        raise HTTPException(404, "partner not found")
    base = S.WEBAPP_URL.rstrip("/") or str(req.base_url).rstrip("/")
    return {"url": f"{base}/crm#key={tok}"}


@router.post("/api/crm/partners/{pid}/revoke")
async def partner_revoke(pid: uuid.UUID, req: Request):
    u = await who(req); need(u, "owner")
    await S.pool.execute("update app.crm_partners set access_hash=null, access_created_at=null where id=$1", pid)
    return {"ok": True}


@router.get("/api/crm/partners/stats")
async def partners_stats(req: Request):
    """Owner: who brings what. Deals, money and the date of each partner's last client, with a segment by that date."""
    u = await who(req); need(u, "owner")
    now = datetime.now(DUBAI)
    months = [_months_back(now.strftime("%Y-%m"), k) for k in range(5, -1, -1)]
    ps = await S.pool.fetch("select id, name, pct, club_pct, parent_id, access_hash is not null has_link, last_seen_at from app.crm_partners order by name")
    ds = await S.pool.fetch("""select o.partner_id, o.created_at, o.paid_at, o.package_price from app.crm_objects o
                               where o.partner_id is not null and o.status<>'cancelled'""")
    cm = await S.pool.fetch("""select m.partner_id, m.amount, m.paid_out_at, o.paid, coalesce(o.paid_at, o.created_at) created_at from app.crm_commissions m
                               join app.crm_objects o on o.id=m.object_id where o.status<>'cancelled'""")
    ex = await S.pool.fetch("select partner_id, amount, paid_out_at from app.crm_partner_extras")
    mk = lambda d: d.astimezone(DUBAI).strftime("%Y-%m")
    out = []
    for p in ps:
        mine = [d for d in ds if d["partner_id"] == p["id"]]
        last = max((d["created_at"] for d in mine), default=None)
        days = (now - last.astimezone(DUBAI)).days if last else None
        seg = "none" if days is None else "active" if days <= 30 else "slowing" if days <= 60 else "sleeping" if days <= 120 else "lost"
        by_m = {m: 0 for m in months}
        for d in mine:
            k = d["created_at"].astimezone(DUBAI).strftime("%Y-%m")
            if k in by_m:
                by_m[k] += 1
        mc = [r for r in cm if r["partner_id"] == p["id"]]
        mx = [{"amount": r["amount"], "paid_out_at": r["paid_out_at"], "paid": True} for r in ex if r["partner_id"] == p["id"]]
        bym = {}
        for d in mine:
            if not d["paid_at"]:
                continue  # a deal counts in the month it is paid
            x = bym.setdefault(mk(d["paid_at"]), {"deals": 0, "gross": 0.0, "earned": 0.0, "due": 0.0})
            x["deals"] += 1; x["gross"] += float(d["package_price"] or 0)
        for r in mc:
            x = bym.setdefault(mk(r["created_at"]), {"deals": 0, "gross": 0.0, "earned": 0.0, "due": 0.0})
            x["earned"] += float(r["amount"])
            if r["paid"] and not r["paid_out_at"]:
                x["due"] += float(r["amount"])
        out.append({"id": p["id"].hex, "name": p["name"], "pct": float(p["pct"]), "clubPct": float(p["club_pct"]),
                    "brokers": sum(1 for x in ps if x["parent_id"] == p["id"]),
                    "deals": len(mine), "deals90": sum(1 for d in mine if (now - d["created_at"].astimezone(DUBAI)).days <= 90),
                    "gross": round(sum(float(d["package_price"] or 0) for d in mine), 2),
                    "earned": round(sum(float(r["amount"]) for r in mc + mx), 2), "money": _money(list(mc) + mx),
                    "last": iso(last.astimezone(DUBAI).date()) if last else None, "days": days, "segment": seg,
                    "months": [by_m[m] for m in months], "link": p["has_link"], "byMonth": bym,
                    "seen": iso(p["last_seen_at"].astimezone(DUBAI).date()) if p["last_seen_at"] else None})
    total_m = await S.pool.fetchval("""select count(*) from app.crm_objects where status<>'cancelled'
                                       and to_char(created_at at time zone 'Asia/Dubai','YYYY-MM')=$1""", months[-1])
    per_m = {r["m"]: r["n"] for r in await S.pool.fetch("""select to_char(paid_at at time zone 'Asia/Dubai','YYYY-MM') m, count(*) n
                                                            from app.crm_objects where status<>'cancelled' and paid_at is not null group by 1""")}
    return {"partners": out, "months": months, "dealsThisMonth": total_m, "dealsByMonth": per_m}


def _months_back(m: str, k: int) -> str:
    y, mo = map(int, m.split("-")); mo -= k
    while mo < 1:
        mo += 12; y -= 1
    return f"{y:04d}-{mo:02d}"


@router.get("/api/crm/commissions")
async def commissions(req: Request, partner: str = ""):
    u = await who(req); need(u, "owner")
    args, where = [], ""
    if partner:
        args.append(uuid.UUID(partner)); where = "and m.partner_id=$1"
    rows = await S.pool.fetch(f"""select m.*, p.name partner, o.client_name, o.building, o.unit, o.package_price, o.paid, o.stage, o.kind okind,
                                  o.created_at from app.crm_commissions m join app.crm_partners p on p.id=m.partner_id
                                  join app.crm_objects o on o.id=m.object_id where o.status<>'cancelled' {where}
                                  order by (m.paid_out_at is not null), o.created_at desc limit 2000""", *args)
    return {"rows": [{"objectId": r["object_id"].hex, "level": r["level"], "partner": r["partner"], "partnerId": r["partner_id"].hex,
                      "client": r["client_name"], "object": f"{r['building']} · {r['unit']}", "price": float(r["package_price"]),
                      "net": float(r["base"]), "pct": float(r["pct"]), "amount": float(r["amount"]), "custom": r["custom"], "standard": r["standard"],
                      "status": "paid" if r["paid_out_at"] else ("due" if r["paid"] else "pending"),
                      "paidOut": iso(r["paid_out_at"].astimezone(DUBAI).date()) if r["paid_out_at"] else None,
                      "created": iso(r["created_at"].astimezone(DUBAI).date())} for r in rows]
            + [{"objectId": "x" + x["id"].hex, "level": 0, "extra": x["source"] or "earlier records", "partner": x["partner"], "partnerId": x["partner_id"].hex,
                "client": x["client"] or "—", "object": f"brought by {x['broker']}" if x["broker"] else "", "price": float(x["estimate"] or 0),
                "net": float(x["estimate"] or 0), "pct": 0, "amount": float(x["amount"]), "custom": True, "standard": False,
                "status": "paid" if x["paid_out_at"] else "due",
                "paidOut": iso(x["paid_out_at"].astimezone(DUBAI).date()) if x["paid_out_at"] else None, "created": None}
               for x in await S.pool.fetch(f"""select x.*, p.name partner from app.crm_partner_extras x join app.crm_partners p on p.id=x.partner_id
                                               {'where x.partner_id=$1' if partner else ''} order by (x.paid_out_at is not null), x.created_at""", *args)]}


@router.post("/api/crm/extras/{eid}")
async def extra_paid(eid: uuid.UUID, req: Request):
    """Owner: a payout that is not a CRM deal (e.g. from the Velorix sheet) marked paid out / not paid."""
    u = await who(req); need(u, "owner")
    paid = bool((await req.json()).get("paid"))
    r = await S.pool.execute("update app.crm_partner_extras set paid_out_at=case when $2 then now() end where id=$1", eid, paid)
    if r.endswith(" 0"):
        raise HTTPException(404, "no such payout")
    return {"ok": True}


@router.post("/api/crm/commissions/{oid}/{level}")
async def commission_paid(oid: uuid.UUID, level: int, req: Request):
    u = await who(req); need(u, "owner")
    paid = bool((await req.json()).get("paid"))
    async with S.pool.acquire() as c, c.transaction():
        r = await c.fetchrow("""update app.crm_commissions set paid_out_at=case when $3 then now() end, paid_out_by=case when $3 then $4::uuid end
                                where object_id=$1 and level=$2 returning amount, partner_id""", oid, level, paid, u["id"])
        if not r:
            raise HTTPException(404, "no such commission")
        name = await c.fetchval("select name from app.crm_partners where id=$1", r["partner_id"])
        await log_event(c, oid, "system", f"Commission {name} {float(r['amount']):,.2f} AED " + ("paid out" if paid else "marked unpaid"), u["id"])
    if not paid:
        await recalc(oid)
    return {"ok": True}


@router.get("/api/crm/partner/summary")
async def partner_summary(req: Request, partner: str = ""):
    """A partner's page. Every deal that pays them: their own clients (level 1) and clients of brokers they brought in
    (club, level 2): client, broker, estimate by property type, where the deal is now, their commission. Read-only."""
    u = await who(req)
    if u["crm"] == "partner":
        pid = u["partner_id"]
    else:
        need(u, "owner")
        if not partner:
            raise HTTPException(400, "partner is required")
        pid = uuid.UUID(partner)
    p = await S.pool.fetchrow("select name, pct, club_pct, self_club from app.crm_partners where id=$1", pid)
    if not p:
        raise HTTPException(404, "partner not found")
    rows = await S.pool.fetch("""select m.level, m.amount, m.pct, m.base, m.custom, m.standard, m.paid_out_at, o.paid, o.created_at, o.client_name,
                                 o.building, o.unit, o.stage, o.kind, o.package, o.ptype, o.package_price, o.id oid, o.status, b.name broker
                                 from app.crm_commissions m join app.crm_objects o on o.id=m.object_id
                                 left join app.crm_partners b on b.id=o.partner_id
                                 where m.partner_id=$1 and o.status<>'cancelled' order by o.created_at desc""", pid)
    price = {(r["package"], r["ptype"]): float(r["price"]) for r in await S.pool.fetch("select package, ptype, price from app.crm_prices")}

    def deal(r):
        est = price.get((r["package"], r["ptype"]))
        if est is None and r["package_price"] is not None:
            est = split_vat(r["package_price"])[0]
        st = STAGES[r["kind"]]
        return {"id": r["oid"].hex if r["level"] == 1 else None, "oid": r["oid"].hex, "level": r["level"], "client": r["client_name"] or "—",
                "broker": r["broker"] if r["level"] == 2 else None, "object": f"{r['building']} · {r['unit']}",
                "type": " · ".join(x for x in (r["ptype"], r["package"]) if x), "estimate": est,
                "stage": st[r["stage"] - 1], "step": r["stage"], "steps": len(st), "closed": r["status"] == "closed",
                "pct": float(r["pct"]), "custom": r["custom"], "amount": float(r["amount"]),
                "status": "paid" if r["paid_out_at"] else ("due" if r["paid"] else "pending"),
                "date": iso(r["created_at"].astimezone(DUBAI).date()), "month": r["created_at"].astimezone(DUBAI).strftime("%Y-%m")}

    deals = [deal(r) for r in rows]
    own = {d["oid"]: d for d in deals if d["level"] == 1}
    for d in [d for d in deals if d["level"] == 2 and d["oid"] in own]:  # their own deal also pays their club %: one line
        o1 = own[d["oid"]]
        o1["amount"] = round(o1["amount"] + d["amount"], 2)
        o1["club"] = d["pct"]
        o1["status"] = "paid" if o1["status"] == d["status"] == "paid" else ("due" if "due" in (o1["status"], d["status"]) else o1["status"])
        deals.remove(d)
    for x in await S.pool.fetch("select * from app.crm_partner_extras where partner_id=$1 order by created_at", pid):
        own_x = x["broker"].strip().lower() in ("", p["name"].lower())
        deals.append({"id": None, "oid": "x" + x["id"].hex, "level": 1 if own_x else 2, "client": x["client"] or "—",
                      "broker": None if own_x else x["broker"], "object": "", "type": "", "extra": x["source"] or "earlier records",
                      "estimate": float(x["estimate"]) if x["estimate"] is not None else None, "stage": "", "step": 0, "steps": 0,
                      "closed": False, "pct": 0, "custom": True, "amount": float(x["amount"]),
                      "status": "paid" if x["paid_out_at"] else "due", "date": None, "month": ""})
    own_n = await S.pool.fetchval("select count(*) from app.crm_objects where partner_id=$1 and status<>'cancelled'", pid)
    brokers = await S.pool.fetch("select id, name from app.crm_partners where parent_id=$1 order by name", pid)
    return {"name": p["name"], "pct": float(p["pct"]), "clubPct": float(p["club_pct"]), "selfClub": bool(p["self_club"]),
            "hasOwn": bool(own_n or any(d["level"] == 1 for d in deals)), "hasClub": bool(brokers),
            "brokers": [b["name"] for b in brokers], "deals": deals, "current": datetime.now(DUBAI).strftime("%Y-%m")}


# ─────────────────────────────── Snaggit AI hand-off ───────────────────────────────
TPL_OF = {"Studio": ("Studio", "Studio", "Studio"), "1BR": ("1BR", "Apartment", "1 Bedroom"), "2BR": ("2BR", "Apartment", "2 Bedrooms"),
          "2BR + maids": ("2BR+maids", "Apartment", "2 Bedrooms + Maid\u2019s"), "3BR": ("3BR", "Apartment", "3 Bedrooms"),
          "4BR+": ("3BR", "Apartment", "4 Bedrooms"), "Townhouse": ("Townhouse", "Townhouse", ""), "Villa": ("Villa", "Villa", ""), "Large villa": ("Villa", "Villa", "")}


@router.get("/api/crm/prefill/{oid}")
async def prefill(oid: uuid.UUID, req: Request, k: str = "snag"):
    """Everything the inspection app needs to start an inspection for a CRM project without typing."""
    u = await who(req)
    if u["crm"] == "partner":  # inspectors start inspections for any project (the visit list shows them all)
        await can_see(u, oid)
    o = await S.pool.fetchrow("select * from app.crm_objects where id=$1", oid)
    if not o:
        raise HTTPException(404, "project not found")
    tpl, ptype, rooms = TPL_OF.get(o["ptype"], (None, o["ptype"], ""))
    area = f"{float(o['area']):,.0f} {'m²' if o['area_unit'] == 'm2' else 'sq ft'}" if o["area"] is not None else ""
    meta = {"date": today().isoformat(), "unit": o["unit"], "project": o["building"], "ptype": ptype, "rooms": rooms, "inspector": u["name"],
            "client": o["client_name"], "email": o["client_email"], "area": area, "developer": o["developer"],
            "reason": "De-snagging" if k == "desnag" else "Handover", "crm": oid.hex}
    meta = {a: b for a, b in meta.items() if b}
    # an inspection already started for this project and kind: open it instead of making a second one
    open_ = await S.pool.fetchrow("""select id from app.inspections where meta->>'crm'=$1 and kind=$2 and status='active'
                                     order by created_at desc limit 1""", oid.hex, "desnag" if k == "desnag" else "snag")
    out = {"meta": meta, "tpl": tpl, "kind": "desnag" if k == "desnag" else "snag", "open": open_["id"].hex if open_ else None,
           "title": f"{o['building']} · {o['unit']}"}
    if k == "desnag":  # de-snag copies zones of the last primary inspection of this project
        p = await S.pool.fetchrow("""select i.id, i.code from app.inspections i where i.kind='snag'
                                     and (i.meta->>'crm'=$1 or (lower(i.meta->>'unit')=lower($2) and lower(i.meta->>'project')=lower($3)))
                                     order by i.created_at desc limit 1""", oid.hex, o["unit"], o["building"])
        if p:
            out["parent"] = p["code"]
            out["zones"] = [r["name"] for r in await S.pool.fetch("select name from app.zones where inspection_id=$1 order by position", p["id"])]
    return out


@router.get("/api/crm/visits")
async def visits_for_app(req: Request):
    """Inspection app, "New inspection": today's CRM visits, to start one with the project's details.
    Visits that already have an inspection running in the app are marked."""
    u = await who(req)
    if u["crm"] == "partner":
        raise HTTPException(403, "staff only")
    d0 = today()
    rows = await S.pool.fetch("""
        select o.id, o.client_name, o.building, o.unit, o.ptype, o.package, v.k, v.d, v.t
        from app.crm_objects o,
             lateral (values ('snag', o.inspection_date, o.inspection_time), ('desnag', o.reinspection_date, o.reinspection_time)) v(k, d, t)
        where o.status='active' and v.d = $1
        order by v.t nulls last, o.building""", d0)
    out = []
    for r in rows:
        hexid = r["id"].hex
        running = await S.pool.fetchval("""select id from app.inspections where meta->>'crm'=$1 and kind=$2 and status='active'
                                           order by created_at desc limit 1""", hexid, r["k"])
        done = await S.pool.fetchval("""select 1 from app.inspections where meta->>'crm'=$1 and kind=$2 and status<>'active' limit 1""", hexid, r["k"])
        out.append({"id": hexid, "kind": r["k"], "date": iso(r["d"]), "time": r["t"] or "", "client": r["client_name"] or "",
                    "title": " · ".join(x for x in [r["building"], r["unit"]] if x), "ptype": r["ptype"] or "", "package": r["package"] or "",
                    "running": running.hex if running else None, "done": bool(done)})
    return {"today": iso(d0), "visits": out}


def start_link(oid, k="snag"):
    base = S.WEBAPP_URL.rstrip("/")
    return f"{base}/?crm={oid.hex if hasattr(oid, 'hex') else oid}&k={k}" if base else ""


@router.post("/api/crm/objects/{oid}/send-visit")
async def send_visit(oid: uuid.UUID, req: Request):
    """Sends the assigned inspector a Telegram message with a button that opens the inspection, pre-filled."""
    u = await who(req); need(u, "owner", "admin")
    b = await req.json()
    ok = await notify_visit(oid, "desnag" if b.get("k") == "desnag" else "snag", force=True)
    if not ok:
        raise HTTPException(400, "Assign an inspector first")
    return {"ok": True}


async def notify_visit(oid, k=None, force=False):
    o = await S.pool.fetchrow("""select o.*, x.telegram_id from app.crm_objects o join app.inspectors x on x.id=o.inspector_id
                                 where o.id=$1""", oid)
    if not o or not o["telegram_id"]:
        return False
    if k is None:
        k = "desnag" if o["reinspection_date"] and o["reinspection_date"] >= today() and (o["kind"] in REINSP_STAGE and o["stage"] >= REINSP_STAGE[o["kind"]]) else "snag"
    d = o["reinspection_date"] if k == "desnag" else o["inspection_date"]
    if not d and not force:
        return False
    esc = S._html.escape
    what = "Re-inspection" if k == "desnag" else "Inspection"
    text = (f"🏠 <b>{what}</b> · {d.strftime('%a %d %b') if d else 'date not set'}\n{esc(o['building'])} · {esc(o['unit'])} · {esc(o['ptype'])}"
            f"\nClient: {esc(o['client_name'])}\nTap the button: details and zones are already filled in.")
    await send(o["telegram_id"], text, button=(f"Start {what.lower()}", start_link(oid, k)))
    return True


async def on_inspection_created(iid, meta, kind, code, uid):
    """An inspection started from a CRM project: note it on the project."""
    oid = (meta or {}).get("crm")
    if not oid:
        return
    try:
        async with S.pool.acquire() as c:
            if await c.fetchval("select 1 from app.crm_objects where id=$1", uuid.UUID(oid)):
                await log_event(c, uuid.UUID(oid), "system", f"{'Re-inspection' if kind == 'desnag' else 'Inspection'} started in Snaggit AI · {code}", uid)
    except Exception as e:
        S.log.warning(f"crm link {iid}: {e!r}")


async def on_inspection_status(iid, status, uid):
    """Inspection completed in the app: tick the report on the CRM project."""
    if status != "complete":
        return
    try:
        async with S.pool.acquire() as c, c.transaction():
            r = await c.fetchrow("select id, kind, code, meta from app.inspections where id=$1", iid)
            oid = await find_object(c, r) if r else None
            if not oid:
                return
            kind = "report_desnag" if r["kind"] == "desnag" else "report_primary"
            await c.execute("""insert into app.crm_docs (object_id, kind, done, updated_by) values ($1,$2,true,$3)
                               on conflict (object_id, kind) do update set done=true, updated_at=now()""", oid, kind, uid)
            await log_event(c, oid, "doc", f"{DOCS[kind]}: completed in Snaggit AI · {r['code']}", uid)
    except Exception as e:
        S.log.warning(f"crm status {iid}: {e!r}")


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


async def find_object(c, insp) -> uuid.UUID | None:
    """The CRM project an inspection belongs to: its CRM link, else the one active project with the same unit (and building)."""
    meta = insp["meta"] if isinstance(insp["meta"], dict) else json.loads(insp["meta"] or "{}")
    if meta.get("crm"):
        try:
            oid = uuid.UUID(meta["crm"])
            if await c.fetchval("select 1 from app.crm_objects where id=$1", oid):
                return oid
        except ValueError:
            pass
    unit, proj = _norm(meta.get("unit")), _norm(meta.get("project"))
    if not unit:
        return None
    objs = await c.fetch("select id, building, unit from app.crm_objects where status='active'")

    pwords = {w for w in re.findall(r"[a-z]{4,}", str(meta.get("project") or "").lower()) if w not in ("tower", "residence", "residences", "building")}

    def same_bld(b):
        names = [_norm(b)] + [_norm(x) for x in gcal.ALIASES.get(_norm(b), [])]
        if proj and any(n and (n in proj or proj in n or n[:5] == proj[:5]) for n in names):
            return True
        return bool(pwords & set(re.findall(r"[a-z]{4,}", str(b or "").lower())))  # "10 Oxford" = "Oxford X"
    known = lambda b: _norm(b) not in ("", "tbd")
    rows = [r for r in objs if _norm(r["unit"]) == unit]
    if proj:  # the same unit number in another building is another flat (1605 in Fern ≠ 1605 in Creek Vista)
        rows = [r for r in rows if not known(r["building"]) or same_bld(r["building"])]
    if not rows:  # "3214" in the CRM vs "A3214" in the app (tower letter, dashes): same digits and the same building
        digits = re.sub(r"\D", "", unit)
        rows = [r for r in objs if digits and re.sub(r"\D", "", _norm(r["unit"])) == digits and same_bld(r["building"])]
    if not rows and len(digits) >= 3:  # "541" in the app vs "5-541" (building-unit) in the CRM, same building
        rows = [r for r in objs if same_bld(r["building"]) and (lambda d: len(d) >= 3 and (d.endswith(digits) or digits.endswith(d)))(re.sub(r"\D", "", _norm(r["unit"])))]
    return rows[0]["id"] if len(rows) == 1 else None


def visit_date(meta, created) -> date:
    """The inspection's date: as typed in the app ("2026-12-17", "1.12.2026", "01/12/2026"), else the day it was started."""
    meta = meta if isinstance(meta, dict) else json.loads(meta or "{}")
    s = str(meta.get("date") or "").strip()
    for f in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(s[:20], f).date()
        except ValueError:
            pass
    return created.astimezone(DUBAI).date()


MAIN_STORAGE = os.environ.get("MAIN_SUPABASE_URL", "https://hyyskrwaerayfaxlecdq.supabase.co").rstrip("/")


async def legacy_report_urls(i) -> list:
    """PDF of an inspection made in the old bots: reports/<unit>_<legacy id>.pdf in that bot's public bucket."""
    lid = i["legacy_id"]
    if not lid:
        return []
    try:
        if i["source"] == "legacy_main":  # same database as ours: look it up directly
            n = await S.pool.fetchval("""select name from storage.objects where bucket_id='inspection-reports' and name like $1
                                         order by created_at desc limit 1""", f"reports/%\\_{lid}.pdf")
            return [f"{MAIN_STORAGE}/storage/v1/object/public/inspection-reports/{n}"] if n else []
        meta = i["meta"] if isinstance(i["meta"], dict) else json.loads(i["meta"] or "{}")
        unit = str(meta.get("unit") or "").strip()
        async with httpx.AsyncClient(timeout=20) as h:  # the old bot names it reports/<unit>_<its id>.pdf
            for u in dict.fromkeys([unit, unit.replace(" ", ""), re.sub(r"^[A-Za-z]+-?", "", unit)]):
                if not u:
                    continue
                url = f"{S._SUPA}/storage/v1/object/public/inspection-reports/reports/{urllib.parse.quote(u)}_{lid}.pdf"
                if (await h.head(url)).status_code == 200:
                    return [url]
        r = await S.storage_call("POST", "object/list/inspection-reports",
                                 json={"prefix": "reports/", "search": str(lid), "limit": 10, "offset": 0, "sortBy": {"column": "name", "order": "asc"}})
        names = [x["name"] for x in (r.json() if r.status_code < 300 else []) if x.get("name", "").endswith(".pdf")]
        if not names:
            S.log.info(f"legacy report {i['code']}: not found ({r.status_code})")
        return [f"{S._SUPA}/storage/v1/object/public/inspection-reports/reports/{names[0]}"] if names else []
    except Exception as e:
        S.log.warning(f"legacy report {i['code']}: {e!r}")
        return []


async def sync_reports():
    """Attach every finished report (Snaggit AI and the old bots) to its CRM project when the project has none yet.
    Runs at start and every 15 minutes, so a project created or corrected later still gets its report."""
    ins = await S.pool.fetch("""select i.id, i.code, i.kind, i.source, i.legacy_id, i.meta from app.inspections i
                                where i.status='complete' and coalesce(i.done_at, i.updated_at) > now() - interval '180 days'
                                order by coalesce(i.done_at, i.updated_at)""")
    n, fill = 0, []
    for i in ins:
        async with S.pool.acquire() as c:
            oid = await find_object(c, i)
            if not oid:
                continue
            kind = "report_desnag" if i["kind"] == "desnag" else "report_primary"
            if await c.fetchval("select path is not null from app.crm_docs where object_id=$1 and kind=$2", oid, kind):
                col = "reinspection_date" if i["kind"] == "desnag" else "inspection_date"
                if await c.fetchval(f"select {col} is null from app.crm_objects where id=$1", oid):
                    vd = visit_date(i["meta"], await c.fetchval("select created_at from app.inspections where id=$1", i["id"]))
                    await c.execute(f"update app.crm_objects set {col}=$2 where id=$1 and {col} is null", oid, vd)
                    await log_event(c, oid, "system", f"{'Re-inspection' if i['kind'] == 'desnag' else 'Inspection'} date {vd:%d %b} taken from Snaggit AI · {i['code']}", None)
                    fill.append(oid)
                continue
            if i["source"] == "app":
                r = await c.fetchrow("""select parts, requested_by from app.reports where inspection_id=$1 and status='done'
                                        and cardinality(parts) > 0 order by finished_at desc limit 1""", i["id"])
                urls, by = (list(r["parts"]), r["requested_by"]) if r else ([], None)
            else:
                urls, by = await legacy_report_urls(i), None
        if urls:
            await on_report_done(i["id"], urls, by, quiet=True)
            n += 1
    for oid in fill:
        await advance(oid)
    if n or fill:
        S.log.info(f"crm: attached {n} report(s), filled {len(fill)} visit date(s)")


def _ptype_of(meta) -> str:
    """Snaggit AI's property type + rooms → the CRM type list."""
    p, r = str(meta.get("ptype") or "").lower(), str(meta.get("rooms") or "").lower()
    if "villa" in p:
        return "Villa"
    if "town" in p:
        return "Townhouse"
    if "studio" in p or "studio" in r:
        return "Studio"
    m = re.search(r"(\d+)", r)
    if not m:
        return ""
    n, maid = int(m.group(1)), "maid" in r
    return {1: "1BR", 2: "2BR + maids" if maid else "2BR", 3: "3BR"}.get(n, "4BR+" if n >= 4 else "")


async def fill_from_inspections():
    """Blanks of active projects (e-mail, area, type, developer) filled from the details typed in their inspections."""
    ins = await S.pool.fetch("""select i.id, i.code, i.kind, i.source, i.legacy_id, i.meta from app.inspections i
                                where i.status in ('complete','active') order by coalesce(i.done_at, i.updated_at) desc limit 1500""")
    n = 0
    for i in ins:
        meta = i["meta"] if isinstance(i["meta"], dict) else json.loads(i["meta"] or "{}")
        async with S.pool.acquire() as c:
            oid = await find_object(c, i)
            if not oid:
                continue
            o = await c.fetchrow("select client_email, area, ptype, developer from app.crm_objects where id=$1", oid)
            sets, args, what = [], [], []
            em = str(meta.get("email") or "").strip()
            if not o["client_email"] and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", em):
                args.append(em.lower()); sets.append(f"client_email=${len(args)}"); what.append("e-mail")
            if o["area"] is None:
                am = re.search(r"([\d][\d,. ]*)", str(meta.get("area") or ""))
                try:
                    av = float(am.group(1).replace(",", "").replace(" ", "")) if am else 0
                except ValueError:
                    av = 0
                if av > 0:
                    unit = "m2" if re.search(r"m2|m²|sqm|sq\.? ?m\b", str(meta.get("area")).lower()) else "sqft"
                    args.append(av); sets.append(f"area=${len(args)}")
                    args.append(unit); sets.append(f"area_unit=${len(args)}"); what.append("area")
            if not o["ptype"] and _ptype_of(meta):
                args.append(_ptype_of(meta)); sets.append(f"ptype=${len(args)}"); what.append("type")
            if not o["developer"] and str(meta.get("developer") or "").strip():
                args.append(clean(meta["developer"], 120)); sets.append(f"developer=${len(args)}"); what.append("developer")
            if sets:
                args.append(oid)
                await c.execute(f"update app.crm_objects set {', '.join(sets)}, updated_at=now() where id=${len(args)}", *args)
                await log_event(c, oid, "system", f"Filled from Snaggit AI inspection {i['code']}: {', '.join(what)}", None)
                n += 1
    if n:
        S.log.info(f"crm: filled details of {n} project(s) from inspections")


async def report_loop():
    await asyncio.sleep(20)
    while True:
        try:
            await sync_reports()
            await fill_from_inspections()
        except Exception as e:
            S.log.warning(f"crm report sync: {e!r}")
        try:  # visits that ended, payments, stale follow-ups: the system tasks follow
            for r in await S.pool.fetch("select id from app.crm_objects where status='active'"):
                await auto_tasks(r["id"])
        except Exception as e:
            S.log.warning(f"crm auto tasks: {e!r}")
        await asyncio.sleep(900)


async def on_report_done(iid, urls, uid=None, quiet=False):
    """A PDF report was built in Snaggit AI: attach it to the CRM project of that unit (primary or re-inspection)."""
    urls = [u for u in (urls or []) if u]
    if not urls:
        return
    try:
        async with S.pool.acquire() as c, c.transaction():
            i = await c.fetchrow("select id, kind, code, meta, created_at from app.inspections where id=$1", iid)
            if not i:
                return
            oid = await find_object(c, i)
            if not oid:
                return
            kind = "report_desnag" if i["kind"] == "desnag" else "report_primary"
            if quiet and await c.fetchval("select path is not null from app.crm_docs where object_id=$1 and kind=$2", oid, kind):
                return  # backfill never replaces a file already there
            name = f"{DOCS[kind]} {i['code']}" + (f" ({len(urls)} parts)" if len(urls) > 1 else "") + ".pdf"
            await c.execute("""insert into app.crm_docs (object_id, kind, done, path, filename, updated_by) values ($1,$2,true,$3,$4,$5)
                               on conflict (object_id, kind) do update set done=true, path=excluded.path, filename=excluded.filename,
                               updated_by=excluded.updated_by, updated_at=now()""", oid, kind, "url:" + "\n".join(urls), name, uid)
            await log_event(c, oid, "doc", f"{DOCS[kind]}: PDF attached from Snaggit AI · {i['code']}", uid)
            # the visit happened: fill the inspection / re-inspection date if the CRM doesn't have it
            vd = visit_date(i["meta"], i["created_at"])
            col = "reinspection_date" if i["kind"] == "desnag" else "inspection_date"
            if await c.fetchval(f"update app.crm_objects set {col}=$2 where id=$1 and {col} is null returning 1", oid, vd):
                await log_event(c, oid, "system", f"{'Re-inspection' if i['kind'] == 'desnag' else 'Inspection'} date {vd:%d %b} taken from Snaggit AI · {i['code']}", uid)
        await advance(oid, uid)
    except Exception as e:
        S.log.warning(f"crm report {iid}: {e!r}")


async def backfill_reports():
    """Once at start: attach reports already built for units that have an active CRM project."""
    await asyncio.sleep(20)
    try:
        rows = await S.pool.fetch("""select distinct on (r.inspection_id) r.inspection_id, r.parts, r.requested_by from app.reports r
                                     where r.status='done' and cardinality(r.parts) > 0 order by r.inspection_id, r.finished_at desc""")
        for r in rows:  # newest report per inspection
            await on_report_done(r["inspection_id"], list(r["parts"]), r["requested_by"], quiet=True)
    except Exception as e:
        S.log.warning(f"crm backfill: {e!r}")


# ─────────────────────────────── Telegram notifications ───────────────────────────────
async def cmd_crm(update, ctx):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    if not crm_link():
        return
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Open Snaggit CRM", web_app=WebAppInfo(url=crm_link()))]])
    await update.message.reply_text("Snaggit CRM — projects, documents, tasks.\nOn a computer you can also open " + crm_link(), reply_markup=kb)


def crm_link():
    base = S.WEBAPP_URL.rstrip("/")
    return f"{base}/crm" if base else ""


async def send(tg_id, text, button=None):
    try:
        kb = None
        if button and button[1]:
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(button[0], web_app=WebAppInfo(url=button[1]))]])
        await S.tg.bot.send_message(chat_id=int(tg_id), text=text, parse_mode="HTML", disable_web_page_preview=True, reply_markup=kb)
    except Exception as e:
        S.log.warning(f"crm notify {tg_id}: {e!r}")


async def notify_task(tid):
    t = await S.pool.fetchrow("""select t.title, t.due, x.telegram_id, o.building, o.unit, c.name creator from app.crm_tasks t
                                 join app.inspectors x on x.id=t.assignee_id left join app.crm_objects o on o.id=t.object_id
                                 left join app.inspectors c on c.id=t.created_by where t.id=$1""", tid)
    if t and t["telegram_id"]:
        esc = S._html.escape
        obj = f"\n{esc(t['building'])} · {esc(t['unit'])}" if t["building"] else ""
        await send(t["telegram_id"], f"📌 <b>New task</b> from {esc(t['creator'] or '')}\n{esc(t['title'])}{obj}\nDue {t['due'].strftime('%d %b')}\n{crm_link()}")


async def _brief_ai(kind, facts):
    """Haiku turns the facts into a short, human morning message. Falls back to None (plain list is sent)."""
    from . import inbox
    if not inbox.enabled():
        return None
    import httpx
    if inbox._ai is None:
        inbox._ai = httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10))
    who = ("the owner of Snaggit, a Dubai snagging company. Summarise the whole team's day: money waiting, the 3 biggest risks "
           "(stuck projects, overdue tasks, who is overloaded) and what he should push today") if kind == "team" else \
          "a member of the Snaggit team. Tell them what to do today, most important first, grouped by project when it helps"
    prompt = (f"Write a Telegram morning brief in English for {who}. Facts (JSON):\n{json.dumps(facts, default=str, ensure_ascii=False)}\n\n"
              "Rules: max 12 short lines; start with one line that says the main point of the day; use '• ' bullets; "
              "Telegram HTML only (<b>, <i>), no markdown, no links, no greetings or sign-off; never invent facts; "
              "keep building · unit names exactly as given.")
    try:
        r = await inbox._ai.post("https://api.anthropic.com/v1/messages", json={
            "model": inbox.MODEL, "max_tokens": 700, "messages": [{"role": "user", "content": prompt}]},
            headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
        if r.status_code >= 300:
            raise RuntimeError(f"HTTP {r.status_code}")
        txt = "".join(b.get("text", "") for b in r.json().get("content", [])).strip()
        txt = re.sub(r"</?(?!b>|/b>|i>|/i>)[^>]*>", "", txt)  # only tags Telegram takes
        return txt or None
    except Exception as ex:
        S.log.warning(f"crm brief AI: {ex!r}")
        return None


async def _person_facts(pid, t):
    rows = await S.pool.fetch("""select t.title, t.note, t.due, t.auto_key, o.building, o.unit from app.crm_tasks t
                                 left join app.crm_objects o on o.id=t.object_id
                                 where t.done_at is null and t.assignee_id=$1 and t.due <= $2 order by t.due""", pid, t)
    visits = await S.pool.fetch("""select building, unit, inspection_date=$2 snag from app.crm_objects
                                   where status='active' and inspector_id=$1 and (inspection_date=$2 or reinspection_date=$2)""", pid, t)
    return {"today": str(t),
            "visits_today": [f"{'Inspection' if v['snag'] else 'Re-inspection'} · {v['building']} · {v['unit']}" for v in visits],
            "tasks": [{"task": r["title"], "project": f"{r['building']} · {r['unit']}" if r["building"] else None,
                       "note": r["note"], "days_late": (t - r["due"]).days} for r in rows[:40]],
            "more_tasks": max(0, len(rows) - 40)}


def _plain(f):
    lines = [f"• {S._html.escape(v)}" for v in f["visits_today"]]
    lines += [f"• {S._html.escape(x['task'].split(' — ')[0])}" + (f" — {S._html.escape(x['project'])}" if x["project"] else "") +
              (f" <i>(late {x['days_late']}d)</i>" if x["days_late"] > 0 else "") for x in f["tasks"][:25]]
    return "\n".join(lines)


async def digest_once():
    """09:00 Dubai: everyone gets their day, the owner also gets a summary of the whole team. Written by Haiku."""
    t = today()
    people = await S.pool.fetch("select id, name, telegram_id, role from app.inspectors where approved and telegram_id is not null and role <> 'partner'")
    team = []
    for p in people:
        f = await _person_facts(p["id"], t)
        team.append({"name": p["name"], "visits": len(f["visits_today"]), "due_today": sum(x["days_late"] == 0 for x in f["tasks"]),
                     "overdue": sum(x["days_late"] > 0 for x in f["tasks"])})
        if not f["visits_today"] and not f["tasks"]:
            continue
        body = await _brief_ai("person", f) or _plain(f)
        await send(p["telegram_id"], f"☀️ <b>Your day · {t.strftime('%a %d %b')}</b>\n{body}", ("Open Today", crm_link() + "#tasks"))
    owners = [p for p in people if int(p["telegram_id"]) in OWNERS]
    if owners:
        u = {"crm": "owner", "id": owners[0]["id"]}
        d = await dashboard(None, u)
        mon = datetime.now(DUBAI).strftime("%Y-%m")
        paid = await S.pool.fetchrow("""select count(*) n, coalesce(sum(package_price), 0) s from app.crm_objects
                                        where paid and to_char(paid_at at time zone 'Asia/Dubai', 'YYYY-MM')=$1""", mon)
        facts = {"today": str(t), "paid_this_month": {"deals": paid["n"], "aed": float(paid["s"])},
                 "to_collect": d.get("collect"), "partner_payouts_due_aed": d.get("payoutsDue"),
                 "pipeline": [{"step": x["name"], "projects": x["count"], "avg_days": x["avg"], "stuck": x["stuck"]} for x in d["flow"]],
                 "most_stuck": [{"project": x["obj"], "step": x["stage"], "days": x["days"], "missing": x["why"]} for x in d["stuck"][:6]],
                 "team_today": team}
        body = await _brief_ai("team", facts)
        if not body:
            body = "\n".join(f"• {S._html.escape(x['name'])}: {x['visits']} visits, {x['due_today']} due, {x['overdue']} late" for x in team)
        for o in owners:
            await send(o["telegram_id"], f"📊 <b>Team · {t.strftime('%a %d %b')}</b>\n{body}", ("Open dashboard", crm_link()))
    for v in await S.pool.fetch("""select id, inspection_date = $1 snag, reinspection_date = $1 desnag from app.crm_objects
                                   where status='active' and inspector_id is not null and (inspection_date=$1 or reinspection_date=$1)""", t):
        await notify_visit(v["id"], "desnag" if v["desnag"] else "snag")


async def digest_loop():
    while True:
        try:
            now = datetime.now(DUBAI)
            if now.hour == 9 and await setting("brief_sent") != str(now.date()):
                await S.pool.execute("""insert into app.crm_settings (key, value) values ('brief_sent', $1::jsonb)
                                        on conflict (key) do update set value=excluded.value, updated_at=now()""", json.dumps(str(now.date())))
                await digest_once()
        except Exception as e:
            S.log.warning(f"crm digest: {e!r}")
        await asyncio.sleep(60)
