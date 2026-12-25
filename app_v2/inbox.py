"""Telegram document inbox: a manager sends a file (PDF or photo) to the bot, in private or in a group the bot is in.
Claude Haiku reads it, says what it is and which CRM project it belongs to, and the file lands in that project's
documents. When it is not sure, the manager picks the project (and the kind) with buttons; no second AI call.

Env: ANTHROPIC_API_KEY. Without it the inbox stays off.
"""
import base64, html, httpx, json, os, re, uuid
from . import server as S
from . import crm

MODEL = os.environ.get("INBOX_MODEL", "claude-haiku-5-5")
PRICE = {"claude-haiku-5-5": (0.10, 0.50)}  # USD per 1M tokens, input / output (prompts up to 100k)
MAX_BYTES = 20 * 1024 * 1024  # Telegram bots can download up to 20 MB
# what a file sent to the inbox can be, and where it goes in the project card
KINDS = ["invoice", "passport", "eid", "oqood", "contract", "dewa", "chiller", "service_charge", "handover", "poa",
         "report_primary", "report_desnag", "dev_primary", "dev_desnag"]  # report-sent screenshots are no longer kept
HINT = {"invoice": "an invoice, payment receipt or bank transfer confirmation for the client's Snaggit service",
        "passport": "the client's passport", "eid": "the client's Emirates ID", "oqood": "Oqood, title deed or SPA of the unit",
        "contract": "the signed Snaggit service agreement", "dewa": "DEWA registration or bill",
        "chiller": "chiller / district cooling (Empower etc.) registration or bill",
        "service_charge": "the developer's service charge invoice or receipt", "handover": "handover appointment from the developer",
        "poa": "power of attorney", "report_primary": "Snaggit primary inspection report",
        "report_desnag": "Snaggit re-inspection (de-snagging) report",
        "dev_primary": "screenshot of snags logged in the developer's system", "dev_desnag": "screenshot of re-inspection logged in the developer's system"}
_ai = None  # own client: the shared one carries the storage key
_pending = {}  # inbox id -> {"path", "fname", "uid", "kind", "cands"}


def enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


async def _sender(tg_id: int):
    r = await S.pool.fetchrow("select id, name, role, approved from app.inspectors where telegram_id=$1", tg_id)
    if not r or not r["approved"]:
        return None
    if tg_id in crm.OWNERS or r["role"] == "manager":
        return r
    return None


async def _projects():
    return await S.pool.fetch("""select id, client_name, building, unit, package, kind from app.crm_objects
                                 where status='active' order by updated_at desc limit 300""")


def _first_pages(raw: bytes, n: int = 3) -> bytes:
    """Long PDFs (reports run 50+ pages): the first pages say what it is and whose; keeps a read under a cent."""
    try:
        from pypdf import PdfReader, PdfWriter
        import io
        r = PdfReader(io.BytesIO(raw))
        if len(r.pages) <= n:
            return raw
        w = PdfWriter()
        for pg in r.pages[:n]:
            w.add_page(pg)
        out = io.BytesIO(); w.write(out)
        return out.getvalue()
    except Exception:
        return raw


async def _ask(raw: bytes, mime: str, caption: str, projects, fname: str = "") -> dict:
    lst = "\n".join(f"{i}. {p['client_name'] or '?'} | {p['building'] or ''} | unit {p['unit'] or ''} | {p['package'] or ''}"
                    for i, p in enumerate(projects, 1))
    kinds = "\n".join(f"- {k}: {HINT[k]}" for k in KINDS)
    if mime == "application/pdf":
        raw = _first_pages(raw)
    prompt = f"""File name: {fname}
You file documents for Snaggit, a property snagging company in Dubai. A manager sent the attached file.
{('Manager note: ' + caption) if caption else ''}

Active projects (number. client | building | unit | package):
{lst}

Document kinds:
{kinds}
- other: anything else

Look everywhere for the building and unit: file names (e.g. Report_Azura_1503_19-12-2026.pdf = building Azura, unit 1503),
chat titles in screenshots, headers, addresses. A screenshot of a chat (WhatsApp, Telegram, e-mail) where a Snaggit report
PDF is sent is "other" (those are not kept). Names of people chatting are usually not the client. Call file_document with what you found.
"sure" is true if the unit + building, or the client name, clearly match exactly one project."""
    tool = {"name": "file_document", "description": "File the document into a CRM project.",
            "input_schema": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": KINDS + ["other"]},
                "project": {"type": ["integer", "null"], "description": "number of the matching project, or null"},
                "sure": {"type": "boolean"},
                "client": {"type": "string", "description": "client name if seen, else empty"},
                "building": {"type": "string", "description": "building / project name if seen, else empty"},
                "unit": {"type": "string", "description": "unit number if seen, else empty"},
                "what": {"type": "string", "description": "5-10 words: what it is, amount if any"}},
                "required": ["kind", "project", "sure", "building", "unit", "what"]}}
    block = ({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(raw).decode()}}
             if mime == "application/pdf" else
             {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(raw).decode()}})
    global _ai
    if _ai is None:
        _ai = httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10))
    r = await _ai.post("https://api.anthropic.com/v1/messages", json={
        "model": MODEL, "max_tokens": 400, "tools": [tool], "tool_choice": {"type": "tool", "name": "file_document"},
        "messages": [{"role": "user", "content": [block, {"type": "text", "text": prompt}]}]},
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
    if r.status_code >= 300:
        raise RuntimeError(f"AI HTTP {r.status_code}: {r.text[:200]}")
    j = r.json()
    out = next((dict(b.get("input") or {}) for b in j.get("content", []) if b.get("type") == "tool_use"), None)
    if out is None:  # no tool call: try JSON in the text, and log what came back
        txt = "".join(b.get("text", "") for b in j.get("content", []))
        S.log.warning(f"inbox AI: no tool call, stop={j.get('stop_reason')} text={txt[:300]!r}")
        m = re.search(r"\{.*\}", txt, re.S)
        try:
            out = json.loads(m.group(0)) if m else {}
        except ValueError:
            out = {}
    u = j.get("usage", {})
    pi, po = PRICE.get(j.get("model", MODEL), PRICE["claude-haiku-5-5"])
    out["_cost"] = (u.get("input_tokens", 0) * pi + u.get("output_tokens", 0) * po) / 1e6
    out["_model"] = j.get("model", MODEL)
    S.log.info(f"inbox AI: kind={out.get('kind')} project={out.get('project')} sure={out.get('sure')} "
               f"bld={out.get('building')!r} unit={out.get('unit')!r} cost=${out['_cost']:.4f}")
    return out


async def read_details(raw: bytes, mime: str, kind: str) -> dict:
    """Read what the agreement needs from a passport / Emirates ID / Oqood. Values go to the deal only, never to logs."""
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime not in ("application/pdf", "image/jpeg", "image/png", "image/webp", "image/gif"):
        return {}
    if mime == "application/pdf":
        raw = _first_pages(raw)
    what = {"passport": "a passport", "eid": "an Emirates ID card", "oqood": "an Oqood / title deed / SPA of a property in the UAE"}[kind]
    props = {"name": {"type": "string", "description": "the person's full name in Latin letters, given names then surname, as printed"},
             "passport_no": {"type": "string", "description": "passport number exactly as printed"},
             "emirates_id": {"type": "string", "description": "ID number 784-XXXX-XXXXXXX-X"},
             "title_deed": {"type": "string", "description": "Oqood / title deed / contract number as printed (e.g. 40755/2026)"},
             "developer_legal": {"type": "string", "description": "the developer's (seller's) legal entity name, as printed in English"},
             "community": {"type": "string", "description": "area / community / master project of the unit, in English (e.g. Business Bay)"},
             "tower": {"type": "string", "description": "tower / building name if printed separately from the project, else empty"},
             "emirate": {"type": "string", "description": "emirate where the property is (Dubai, Sharjah, Abu Dhabi ...)"},
             "handover_date": {"type": "string", "description": "expected completion / handover date if printed, e.g. Jan 2027"}}
    keep = {"passport": ["name", "passport_no"], "eid": ["name", "emirates_id"],
            "oqood": ["name", "title_deed", "developer_legal", "community", "tower", "emirate"]}[kind]
    tool = {"name": "details", "description": "What is printed on the document.",
            "input_schema": {"type": "object", "properties": {k: props[k] for k in keep}}}
    block = ({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(raw).decode()}}
             if mime == "application/pdf" else
             {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(raw).decode()}})
    global _ai
    if _ai is None:
        _ai = httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10))
    r = await _ai.post("https://api.anthropic.com/v1/messages", json={
        "model": MODEL, "max_tokens": 400, "tools": [tool], "tool_choice": {"type": "tool", "name": "details"},
        "messages": [{"role": "user", "content": [block, {"type": "text", "text":
            f"This is {what}. Fill in only what is clearly printed on it; leave the rest out. For the Oqood, 'name' is the buyer."}]}]},
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
    if r.status_code >= 300:
        raise RuntimeError(f"AI HTTP {r.status_code}")
    j = r.json()
    out = next((dict(b.get("input") or {}) for b in j.get("content", []) if b.get("type") == "tool_use"), {})
    u = j.get("usage", {})
    pi, po = PRICE.get(j.get("model", MODEL), PRICE["claude-haiku-5-5"])
    S.log.info(f"agreement details: {kind} read, {len(out)} fields, ${(u.get('input_tokens', 0) * pi + u.get('output_tokens', 0) * po) / 1e6:.4f}")
    return {k: str(v).strip() for k, v in out.items() if k in keep and isinstance(v, (str, int)) and str(v).strip()}


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _by_unit(res, projects):
    """Projects whose unit matches what the document shows (and the building, if it shows one)."""
    u, b = _norm(res.get("unit")), _norm(res.get("building"))
    if not u:
        return []
    hit = [p for p in projects if _norm(p["unit"]) == u]
    if b and len(hit) > 1:
        hit = [p for p in hit if b[:4] in _norm(p["building"]) or _norm(p["building"])[:4] in b] or hit
    return hit


async def _which(oid, kind):
    """Primary or re-inspection: the first of the pair still empty in the project."""
    pair = {"report": ("report_primary", "report_desnag"), "dev": ("dev_primary", "dev_desnag")}
    for pre, (a, b) in pair.items():
        if kind in (a, b):
            has = await S.pool.fetchval("select path from app.crm_docs where object_id=$1 and kind=$2", oid, a)
            return b if has else a
    return kind


async def _attach(oid, kind, path, fname, uid):
    """Put the file in the project's documents, the same way as an upload in the CRM."""
    if kind == "invoice":  # two invoice slots: fill the first empty one
        has = await S.pool.fetchval("select path from app.crm_docs where object_id=$1 and kind='invoice'", oid)
        if has:
            kind = "invoice_2"
    async with S.pool.acquire() as c, c.transaction():
        await c.execute("""insert into app.crm_docs (object_id, kind, done, path, filename, updated_by) values ($1,$2,true,$3,$4,$5)
                           on conflict (object_id, kind) do update set done=true, path=excluded.path, filename=excluded.filename,
                           updated_by=excluded.updated_by, updated_at=now()""", oid, kind, path, fname, uid)
        await crm.log_event(c, oid, "doc", f"{crm.DOCS[kind]}: uploaded {fname} (Telegram)", uid)
    await crm.advance(oid, uid)
    return kind


def _label(p):
    return f"{p['client_name'] or '—'} · {p['building'] or ''} {p['unit'] or ''}".strip()


async def on_file(update, ctx):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    msg = update.effective_message
    if not msg or not update.effective_user:
        return
    private = update.effective_chat.type == "private"
    S.log.info(f"inbox: file from {update.effective_user.id} in {update.effective_chat.type} {update.effective_chat.id}")
    if not private and not await S.pool.fetchval("select 1 from app.crm_inbox_chats where chat_id=$1", update.effective_chat.id):
        return  # only groups the owner turned on with /inbox
    who = await _sender(update.effective_user.id)
    if not who:
        if private:
            await msg.reply_text("Only Snaggit managers can file documents here.")
        return
    if not enabled():
        await msg.reply_text("Document inbox is off: ANTHROPIC_API_KEY is not set.")
        return
    if msg.document:
        f, fname, mime = msg.document, msg.document.file_name or "document", (msg.document.mime_type or "")
    elif msg.photo:
        f, fname, mime = msg.photo[-1], f"photo_{msg.message_id}.jpg", "image/jpeg"
    else:
        return
    if (f.file_size or 0) > MAX_BYTES:
        await msg.reply_text("File is over 20 MB: upload it in the CRM instead.")
        return
    note = await msg.reply_text("⏳ Reading…")
    try:
        raw = bytes(await (await ctx.bot.get_file(f.file_id)).download_as_bytearray())
        ext = re.sub(r"[^a-z0-9]", "", os.path.splitext(fname)[1].lower())[:8] or ("jpg" if mime.startswith("image/") else "bin")
        path = f"inbox/{uuid.uuid4().hex}.{ext}"
        r = await S.storage_call("POST", f"object/{crm.DOC_BKT}/{path}", content=raw,
                                 headers={"content-type": mime or "application/octet-stream", "x-upsert": "true"})
        if r.status_code >= 300:
            raise RuntimeError(f"storage HTTP {r.status_code}")
        projects = await _projects()
        res = {}
        if mime == "image/jpg":
            mime = "image/jpeg"
        if mime == "application/pdf" or mime in ("image/jpeg", "image/png", "image/webp", "image/gif"):
            res = await _ask(raw, mime, msg.caption or "", projects, fname)
        if res.get("kind") == "other":  # e.g. a screenshot of a report being sent: not kept any more
            await note.edit_text(f"ℹ️ {html.escape(res.get('what') or fname)}\nNot a project document, so I didn't save it."
                                 + (f"\n<i>{res['_model']} · ${res['_cost']:.4f}</i>" if res.get("_model") else ""), parse_mode="HTML")
            return
        kind = res.get("kind") if res.get("kind") in KINDS else None
        n = res.get("project")
        p = projects[n - 1] if isinstance(n, int) and 1 <= n <= len(projects) else None
        byu = _by_unit(res, projects)
        if len(byu) == 1 and (not p or p["id"] == byu[0]["id"]):  # the unit number settles it
            p, res["sure"] = byu[0], True
        if p and kind:
            kind = await _which(p["id"], kind)
        cost = f"\n<i>{res['_model']} · ${res['_cost']:.4f}</i>" if res.get("_model") else ""
        what = html.escape(res.get("what") or fname)
        if p and kind and res.get("sure"):
            k = await _attach(p["id"], kind, path, fname, who["id"])
            got = await crm.read_and_fill(p["id"], k, raw, mime, who["id"])
            await note.edit_text(f"✅ <b>{crm.DOCS[k]}</b> → {html.escape(_label(p))}\n{what}" + (f"\nFor the agreement: {', '.join(got)}" if got else "")
                                 + f"\n{crm.crm_link()}#object/{p['id'].hex}{cost}",
                                 parse_mode="HTML", disable_web_page_preview=True)
            return
        # not sure: let the manager pick
        iid = uuid.uuid4().hex[:12]
        cands = []
        if p:
            cands.append(p)
        cands += [q for q in byu if q not in cands]
        name = (res.get("client") or "").lower().split()
        for q in projects:
            if len(cands) >= 4:
                break
            if q not in cands and name and any(w in (q["client_name"] or "").lower() for w in name if len(w) > 2):
                cands.append(q)
        _pending[iid] = {"path": path, "fname": fname, "uid": who["id"], "kind": kind, "cands": [c["id"] for c in cands], "what": what,
                         "raw": raw, "mime": mime}
        rows = [[InlineKeyboardButton(_label(c)[:60], callback_data=f"ibx:{iid}:p:{i}")] for i, c in enumerate(cands)]
        rows.append([InlineKeyboardButton("Another project — open CRM", url=crm.crm_link() or "https://t.me")])
        head = f"🤔 {what}\n" + (f"Looks like: <b>{crm.DOCS[kind]}</b>\n" if kind else "") + (
            "Which project is it?" if cands else "I could not match a project. Upload it in the CRM.")
        await note.edit_text(head + cost, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))
    except Exception as e:
        S.log.warning(f"inbox: {e!r}")
        await note.edit_text("Could not read this file. Upload it in the CRM instead.")


async def on_button(update, ctx):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    q = update.callback_query
    parts = (q.data or "").split(":")
    if len(parts) != 4 or parts[0] != "ibx":
        return
    who = await _sender(q.from_user.id)
    item = _pending.get(parts[1])
    if not who or not item:
        await q.answer("This request has expired. Send the file again.", show_alert=True)
        return
    await q.answer()
    if parts[2] == "p":
        item["oid"] = item["cands"][int(parts[3])]
        if item["kind"]:
            item["kind"] = await _which(item["oid"], item["kind"])
        if not item["kind"]:  # ask what it is
            btn = [InlineKeyboardButton(crm.DOCS[k][:30], callback_data=f"ibx:{parts[1]}:k:{i}") for i, k in enumerate(KINDS)]
            rows = [btn[i:i + 2] for i in range(0, len(btn), 2)]
            await q.edit_message_text(f"{item['what']}\nWhat is it?", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))
            return
    elif parts[2] == "k":
        item["kind"] = await _which(item["oid"], KINDS[int(parts[3])])
    if item.get("oid") and item.get("kind"):
        k = await _attach(item["oid"], item["kind"], item["path"], item["fname"], item["uid"])
        got = await crm.read_and_fill(item["oid"], k, item["raw"], item["mime"], item["uid"])
        p = await S.pool.fetchrow("select client_name, building, unit from app.crm_objects where id=$1", item["oid"])
        _pending.pop(parts[1], None)
        await q.edit_message_text(f"✅ <b>{crm.DOCS[k]}</b> → {html.escape(_label(p))}\n{item['what']}"
                                  + (f"\nFor the agreement: {', '.join(got)}" if got else "") + f"\n{crm.crm_link()}#object/{item['oid'].hex}",
                                  parse_mode="HTML", disable_web_page_preview=True)


async def cmd_inbox(update, ctx):
    """/inbox in a group (owner): file documents sent here. /inbox off: stop."""
    chat, u = update.effective_chat, update.effective_user
    if not u or u.id not in crm.OWNERS:
        return
    if chat.type == "private":
        await update.effective_message.reply_text("Send documents right here, or add me to a group and type /inbox there.")
        return
    if ctx.args and ctx.args[0].lower() == "off":
        await S.pool.execute("delete from app.crm_inbox_chats where chat_id=$1", chat.id)
        await update.effective_message.reply_text("Document inbox is off in this group.")
        return
    await S.pool.execute("""insert into app.crm_inbox_chats (chat_id, title) values ($1,$2)
                            on conflict (chat_id) do update set title=excluded.title""", chat.id, chat.title)
    await update.effective_message.reply_text("✅ Document inbox is on. Managers can send invoices, passports, contracts and "
                                              "other documents here, and I'll put them in the right project in the CRM.")


def register(tg):
    from telegram.ext import CommandHandler, MessageHandler, CallbackQueryHandler, filters
    tg.add_handler(CommandHandler("inbox", cmd_inbox))
    S.log.info(f"document inbox: {'on, ' + MODEL if enabled() else 'off (no ANTHROPIC_API_KEY)'}")
    register_voice(tg)
    tg.add_handler(MessageHandler(filters.Document.ALL | filters.PHOTO, on_file))
    tg.add_handler(CallbackQueryHandler(on_button, pattern=r"^ibx:"))


# ─────────────────────────────── voice / text assistant ───────────────────────────────
# A manager says (or types, in private) what happened: notes, tasks, moved tasks, visit dates, payment.
# Speech -> text with OpenAI, text -> actions with Claude Haiku, then the manager confirms with one button.
STT_MODEL = os.environ.get("STT_MODEL", "gpt-4o-mini-transcribe")
STT_PER_MIN = 0.003  # USD per audio minute
_plans = {}  # id -> {"actions": [...], "u": user dict, "text": ...}


def voice_enabled() -> bool:
    return enabled() and bool(os.environ.get("OPENAI_API_KEY"))


async def _transcribe(raw: bytes, fname: str) -> str:
    global _ai
    if _ai is None:
        _ai = httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10))
    r = await _ai.post("https://api.openai.com/v1/audio/transcriptions",
                       headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
                       data={"model": STT_MODEL}, files={"file": (fname, raw, "audio/ogg")})
    if r.status_code >= 300:
        raise RuntimeError(f"STT HTTP {r.status_code}: {r.text[:200]}")
    return (r.json().get("text") or "").strip()


async def _context():
    from datetime import datetime
    projects = await _projects()
    tasks = await S.pool.fetch("""select t.id, t.title, t.due, t.object_id, t.kind, x.name, o.building, o.unit from app.crm_tasks t
                                  left join app.inspectors x on x.id=t.assignee_id left join app.crm_objects o on o.id=t.object_id
                                  where t.done_at is null order by t.due limit 150""")
    team = await S.pool.fetch("select id, name, telegram_id from app.inspectors where approved order by name")
    now = datetime.now(crm.DUBAI)
    return projects, tasks, team, now


async def _plan(text: str, projects, tasks, team, now) -> dict:
    lst = "\n".join(f"{i}. {p['client_name'] or '?'} | {p['building'] or ''} | unit {p['unit'] or ''}" for i, p in enumerate(projects, 1))
    tl = "\n".join(f"{i}. {t['title']} | due {t['due']} | {(t['building'] or '') + ' ' + (t['unit'] or '')} | {t['name'] or ''}"
                   for i, t in enumerate(tasks, 1)) or "(none)"
    tm = "\n".join(f"{i}. {S.shown_name(m['name'], m['telegram_id'])}" for i, m in enumerate(team, 1))
    prompt = f"""You are the CRM assistant of Snaggit, a property snagging company in Dubai. Today is {now:%A %Y-%m-%d}, time {now:%H:%M} (Dubai).
A manager said (transcribed, may mix Russian and English):
\"\"\"{text}\"\"\"

Turn it into CRM actions. Use only what was said; never invent. Resolve relative dates ("tomorrow", "в пятницу") from today.
Projects (number. client | building | unit):
{lst}

Open tasks (number. title | due | project | assignee):
{tl}

Team (number. name):
{tm}

Action types:
- new_project: a NEW deal / project card ("новая сделка", "создай карточку", "новый клиент", "заведи объект"…). Fill client, phone,
  email, building, unit, ptype, package, price, partner only from what was said. Projects mentioned this way are NOT in the list above.
  Other actions in the same message about this new project (inspection date, paid, note, task) get "new": true instead of a project number.
- note: a note in a project's history (text)
- task: new task (text = short title, due date, assignee number if named, project if mentioned)
- task_done: an open task or developer follow-up is done (task number). Put what was learned (e.g. what the developer said) in text.
  If they say when to do it again or chase again ("перезвонить в понедельник", "follow up next week"), put that date in due.
  "I spoke to the developer about <project>" = the open "Developer follow-up" task of that project.
- task_move: move an open task to another date (task number, due; put WHY it moves in text, e.g. "client away until Monday"; if no reason was said, text = "")
- visit: set the inspection or re-inspection (de-snagging) date and time of a project (visit, date, time HH:MM if said)
- paid: client paid / has not paid (paid true/false)
- agreement: make the client agreement (договор) PDF for a project
Packages: Economy (also "эконом", "экспресс", "одна инспекция"), Care, Care+ ("кеа плюс", "с приёмкой", "handover").
Property types: Studio, 1BR ("однушка"), 2BR ("двушка"), 2BR + maids, 3BR ("трёшка"), 4BR+, Townhouse, Villa, Large villa.
Price is in AED including VAT, only if a number was said. Spell client names in Latin letters as a passport would.
If a project or task can't be identified, leave its number null. Write titles and notes in the language the manager used."""
    tool = {"name": "crm_actions", "description": "Actions to apply in the CRM.", "input_schema": {"type": "object", "properties": {
        "actions": {"type": "array", "items": {"type": "object", "properties": {
            "type": {"type": "string", "enum": ["new_project", "note", "task", "task_done", "task_move", "visit", "paid", "agreement"]},
            "new": {"type": "boolean", "description": "true = about the new project created in this message"},
            "client": {"type": "string"}, "phone": {"type": "string"}, "email": {"type": "string"},
            "building": {"type": "string"}, "unit": {"type": "string"},
            "ptype": {"type": "string", "enum": crm.PTYPES + [""]}, "package": {"type": "string", "enum": crm.PACKAGES + [""]},
            "price": {"type": ["number", "null"]}, "partner": {"type": "string", "description": "who brought the client (broker / partner), if said"},
            "project": {"type": ["integer", "null"]}, "task": {"type": ["integer", "null"]},
            "assignee": {"type": ["integer", "null"]}, "text": {"type": "string"},
            "due": {"type": "string", "description": "YYYY-MM-DD"}, "visit": {"type": "string", "enum": ["inspection", "reinspection"]},
            "date": {"type": "string", "description": "YYYY-MM-DD"}, "time": {"type": "string", "description": "HH:MM or empty"},
            "paid": {"type": "boolean"}}, "required": ["type"]}}}, "required": ["actions"]}}
    global _ai
    if _ai is None:
        _ai = httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10))
    r = await _ai.post("https://api.anthropic.com/v1/messages", json={
        "model": MODEL, "max_tokens": 1200, "tools": [tool], "tool_choice": {"type": "tool", "name": "crm_actions"},
        "messages": [{"role": "user", "content": prompt}]},
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
    if r.status_code >= 300:
        raise RuntimeError(f"AI HTTP {r.status_code}: {r.text[:200]}")
    j = r.json()
    out = next((dict(b.get("input") or {}) for b in j.get("content", []) if b.get("type") == "tool_use"), {"actions": []})
    u = j.get("usage", {})
    pi, po = PRICE.get(j.get("model", MODEL), PRICE["claude-haiku-5-5"])
    out["_cost"] = (u.get("input_tokens", 0) * pi + u.get("output_tokens", 0) * po) / 1e6
    return out


NEW = {"id": None, "client_name": "new project", "building": "", "unit": "", "package": ""}  # stands for the project made in this message


def _pick(seq, n):
    return seq[n - 1] if isinstance(n, int) and 1 <= n <= len(seq) else None


def _resolve(acts, projects, tasks, team):
    """Turn numbers into rows; drop what can't be done. Returns (ready, problems)."""
    from datetime import date
    ok, bad = [], []
    acts = sorted(acts, key=lambda a: a.get("type") != "new_project")  # the new project first: the rest may point to it
    for a in acts:
        t = a.get("type")
        p, tk, who = _pick(projects, a.get("project")), _pick(tasks, a.get("task")), _pick(team, a.get("assignee"))
        if a.get("new") and t != "new_project" and any(y["type"] == "new_project" for y in ok):
            p = NEW
        def d(k):
            try:
                return date.fromisoformat((a.get(k) or "")[:10]).isoformat()
            except ValueError:
                return None
        x = {"type": t, "p": p, "task": tk, "who": who, "text": (a.get("text") or "").strip()[:300]}
        if t == "new_project":
            s = lambda k, n=120: (a.get(k) or "").strip()[:n] if isinstance(a.get(k), str) else ""
            x["new"] = {"client": s("client"), "phone": s("phone", 40), "email": s("email"), "building": s("building"),
                        "unit": s("unit", 40), "ptype": a.get("ptype") if a.get("ptype") in crm.PTYPES else "",
                        "package": a.get("package") if a.get("package") in crm.PACKAGES else "Care",
                        "price": a.get("price") if isinstance(a.get("price"), (int, float)) and a["price"] > 0 else None,
                        "partner": s("partner")}
            if x["new"]["client"] or x["new"]["unit"]:
                ok.append(x)
            else:
                bad.append("new project (no client name)")
        elif t == "note" and p and x["text"]:
            ok.append(x)
        elif t == "task" and x["text"] and d("due"):
            x["due"] = d("due"); ok.append(x)
        elif t == "task_done" and tk:
            x["due"] = d("due"); ok.append(x)
        elif t == "task_move" and tk and d("due"):
            x["due"] = d("due"); x["text"] = (a.get("text") or "").strip(); ok.append(x)
        elif t == "visit" and p and d("date"):
            tm = (a.get("time") or "").strip()[:5]
            x.update(visit=a.get("visit") or "inspection", date=d("date"), time=tm if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", tm) else "")
            ok.append(x)
        elif t == "paid" and p and isinstance(a.get("paid"), bool):
            x["paid"] = a["paid"]; ok.append(x)
        elif t == "agreement" and p:
            ok.append(x)
        else:
            bad.append(t or "?")
    return ok, bad


def _pl(p):
    return "the new project" if p is NEW else html.escape(_label(p)) if p else "no project"


def _line(x):
    t = x["type"]
    if t == "new_project":
        n = x["new"]
        bits = [n["client"] or "client ?", " ".join(v for v in (n["building"], n["unit"]) if v), n["ptype"], n["package"],
                f"{n['price']:,.0f} AED" if n["price"] else "", n["phone"], n["email"], ("from " + n["partner"]) if n["partner"] else ""]
        return "🆕 New project: " + html.escape(" · ".join(b for b in bits if b))
    if t == "note":
        return f"📝 Note · {_pl(x['p'])}: {html.escape(x['text'])}"
    if t == "task":
        return (f"📌 Task: {html.escape(x['text'])} · due {x['due']}" + (f" · {_pl(x['p'])}" if x["p"] else "")
                + (f" · {html.escape(S.shown_name(x['who']['name'], x['who']['telegram_id']))}" if x["who"] else " · you"))
    if t == "task_done":
        where = f" · {html.escape((x['task']['building'] or '') + ' ' + (x['task']['unit'] or ''))}" if x["task"]["building"] else ""
        return (f"✅ Done: {html.escape(x['task']['title'])}{where}" + (f"\n     Result: {html.escape(x['text'])}" if x["text"] else "")
                + (f"\n     Next: {x['due']}" if x.get("due") else ""))
    if t == "task_move":
        return f"↪️ Move: {html.escape(x['task']['title'])} → {x['due']}" + (f"\n     Why: {html.escape(x['text'])}" if x.get("text") else "\n     Why: not said")
    if t == "visit":
        return f"🗓 {'Re-inspection' if x['visit'] == 'reinspection' else 'Inspection'} · {_pl(x['p'])}: {x['date']}" + (f" {x['time']}" if x["time"] else "")
    if t == "agreement":
        return f"📄 Agreement · {_pl(x['p'])}"
    if t == "paid":
        return f"💳 {_pl(x['p'])}: client {'paid' if x['paid'] else 'has not paid'}"
    return t


async def _apply(x, u, made=None):
    t = x["type"]
    if x.get("p") is NEW:  # the project created earlier in this message
        if not made:
            raise RuntimeError("new project was not created")
        x = {**x, "p": made}
    if t == "new_project":
        n = x["new"]
        b = {"client": {"name": n["client"] or f"Client {n['unit']}", "phone": n["phone"], "email": n["email"]},
             "property": {"building": n["building"], "unit": n["unit"], "ptype": n["ptype"]},
             "package": n["package"], "channel": "Agent / broker" if n["partner"] else "Other"}
        if u["crm"] == "owner":  # price and partner: owner only, as in the CRM
            b["price"] = n["price"] or 0
            b["partner"] = n["partner"]
        r = await crm.do_create_object(b, u)
        oid = uuid.UUID(r["id"])
        return {"made": {"id": oid, "client_name": b["client"]["name"], "building": n["building"], "unit": n["unit"], "package": n["package"]}}
    if t == "note":
        async with S.pool.acquire() as c:
            await crm.log_event(c, x["p"]["id"], "comment", x["text"], u["id"], "telegram")
    elif t == "task":
        b = {"title": x["text"], "due": x["due"]}
        if x["p"]:
            b["objectId"] = x["p"]["id"].hex
        if x["who"]:
            b["assigneeId"] = x["who"]["id"].hex
        await crm.do_add_task(b, u)
    elif t == "task_done":
        await crm.do_patch_task(x["task"]["id"], {"done": True, "result": x["text"], "next": x.get("due")}, u)
    elif t == "task_move":
        await crm.do_patch_task(x["task"]["id"], {"due": x["due"], "reason": x.get("text") or "said in the assistant, no reason given"}, u)
    elif t == "visit":
        k = "reinspection" if x["visit"] == "reinspection" else "inspection"
        await crm.do_patch_object(x["p"]["id"], {f"{k}Date": x["date"], f"{k}Time": x["time"]}, u)
    elif t == "paid":
        await crm.do_patch_object(x["p"]["id"], {"paid": x["paid"]}, u)
    elif t == "agreement":
        await crm.read_unread(x["p"]["id"], u["id"])
        r = await crm.make_agreement(x["p"]["id"], u["id"])
        if not r["ok"]:
            raise NeedMore(r["missing"])
        return r["files"]


class NeedMore(Exception):
    pass


async def on_voice(update, ctx):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    msg = update.effective_message
    if not msg or not update.effective_user:
        return
    private = update.effective_chat.type == "private"
    if not private and not (msg.voice or msg.audio):
        return  # in groups only voice notes; typed chat stays chat
    if not private and not await S.pool.fetchval("select 1 from app.crm_inbox_chats where chat_id=$1", update.effective_chat.id):
        return
    who = await _sender(update.effective_user.id)
    if not who:
        if private:
            await msg.reply_text("Only Snaggit managers can use the assistant.")
        return
    a = msg.voice or msg.audio
    if a and not voice_enabled():
        await msg.reply_text("Voice notes are off: OPENAI_API_KEY is not set.")
        return
    if not enabled():
        return
    note = await msg.reply_text("🎧 Listening…" if a else "⏳ Thinking…")
    try:
        stt = 0.0
        if a:
            if (a.file_size or 0) > MAX_BYTES:
                await note.edit_text("Voice note is over 20 MB.")
                return
            raw = bytes(await (await ctx.bot.get_file(a.file_id)).download_as_bytearray())
            text = await _transcribe(raw, "voice.ogg")
            stt = (a.duration or 0) / 60 * STT_PER_MIN
        else:
            text = (msg.text or "").strip()
        if not text:
            await note.edit_text("I couldn't hear anything in it.")
            return
        projects, tasks, team, now = await _context()
        res = await _plan(text, projects, tasks, team, now)
        ok, bad = _resolve(res.get("actions") or [], projects, tasks, team)
        cost = f"\n<i>{STT_MODEL + ' $' + format(stt, '.4f') + ' · ' if a else ''}{MODEL} ${res['_cost']:.4f}</i>"
        S.log.info(f"assistant: {len(ok)} actions, skipped {bad}, stt=${stt:.4f} ai=${res['_cost']:.4f}")
        heard = f"🗣 <i>{html.escape(text[:600])}</i>\n\n" if a else ""
        if not ok:
            await note.edit_text(heard + "I didn't find anything to change in the CRM." + (" Not clear: " + ", ".join(bad) if bad else "") + cost,
                                 parse_mode="HTML")
            return
        pid = uuid.uuid4().hex[:12]
        u = {"id": who["id"], "name": who["name"], "crm": "owner" if update.effective_user.id in crm.OWNERS else "admin"}
        _plans[pid] = {"ok": ok, "u": u, "tg": update.effective_user.id}
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Do it", callback_data=f"vx:{pid}:y"),
                                    InlineKeyboardButton("✖ Cancel", callback_data=f"vx:{pid}:n")]])
        await note.edit_text(heard + "\n".join(_line(x) for x in ok) + (f"\n\nNot clear, skipped: {', '.join(bad)}" if bad else "") + cost,
                             parse_mode="HTML", reply_markup=kb)
    except Exception as e:
        S.log.warning(f"assistant: {e!r}")
        await note.edit_text("Something went wrong. Try again or do it in the CRM.")


async def on_plan(update, ctx):
    q = update.callback_query
    _, pid, yn = (q.data or "::").split(":")
    plan = _plans.get(pid)
    if not plan or q.from_user.id != plan["tg"]:
        await q.answer("Expired, or not yours.", show_alert=True)
        return
    await q.answer()
    _plans.pop(pid, None)
    body = q.message.text_html if q.message else ""
    if yn != "y":
        await q.edit_message_text(body + "\n\n✖ Cancelled", parse_mode="HTML")
        return
    done, fail, files, made = 0, [], [], None
    for x in plan["ok"]:
        try:
            r = await _apply(x, plan["u"], made)
            if isinstance(r, dict):
                made = r["made"]
            else:
                files += r or []
            done += 1
        except NeedMore as e:
            fail.append(f"agreement — still needed: {', '.join(e.args[0])} ({crm.crm_link()}#object/{(made if x['p'] is NEW else x['p'])['id'].hex})")
        except Exception as e:
            S.log.warning(f"assistant apply {x['type']}: {e!r}")
            fail.append(x["type"])
    link = f"\n{crm.crm_link()}#object/{made['id'].hex}" if made else ""
    await q.edit_message_text(body + f"\n\n✅ Done: {done}" + link + (f" · failed: {html.escape('; '.join(fail))}" if fail else ""),
                              parse_mode="HTML", disable_web_page_preview=True)
    for name, raw in files:  # the agreement goes back to this chat, ready to send to the client for signing
        await q.message.reply_document(document=raw, filename=name)


# ─────────────────────────────── the same assistant from the CRM (typed or spoken on the phone) ───────────────────────────────
import re as _re


async def web_plan(text: str, u: dict, audio: bytes = None, fname: str = "voice.webm") -> dict:
    """CRM quick bar: what to change, for the person to confirm (same rules as the Telegram assistant)."""
    if not enabled():
        raise RuntimeError("the assistant is off: ANTHROPIC_API_KEY is not set")
    heard = None
    if audio:
        if not voice_enabled():
            raise RuntimeError("voice is off: OPENAI_API_KEY is not set")
        text = heard = await _transcribe(audio, fname)
    text = (text or "").strip()
    if not text:
        return {"heard": heard, "lines": [], "skipped": [], "pid": None}
    projects, tasks, team, now = await _context()
    res = await _plan(text, projects, tasks, team, now)
    ok, bad = _resolve(res.get("actions") or [], projects, tasks, team)
    S.log.info(f"assistant (web): {len(ok)} actions, skipped {bad}, ai=${res['_cost']:.4f}")
    pid = None
    if ok:
        pid = uuid.uuid4().hex[:12]
        _plans[pid] = {"ok": ok, "u": u, "web": str(u["id"])}
    strip = lambda s: html.unescape(_re.sub(r"<[^>]+>", "", s))
    return {"heard": heard, "lines": [strip(_line(x)) for x in ok], "skipped": bad, "pid": pid}


async def web_apply(pid: str, u: dict) -> dict:
    plan = _plans.get(pid)
    if not plan or plan.get("web") != str(u["id"]):
        raise KeyError("expired")
    _plans.pop(pid, None)
    done, fail, made = 0, [], None
    for x in plan["ok"]:
        try:
            r = await _apply(x, plan["u"], made)
            if isinstance(r, dict):
                made = r["made"]
            done += 1
        except NeedMore as e:
            fail.append("agreement — still needed: " + ", ".join(e.args[0]))
        except Exception as e:
            S.log.warning(f"assistant (web) {x['type']}: {e!r}")
            fail.append(x["type"])
    return {"done": done, "failed": fail, "made": made["id"].hex if made else None}


def register_voice(tg):
    from telegram.ext import MessageHandler, CallbackQueryHandler, filters
    tg.add_handler(MessageHandler(filters.VOICE | filters.AUDIO | (filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE), on_voice))
    tg.add_handler(CallbackQueryHandler(on_plan, pattern=r"^vx:"))
    S.log.info(f"assistant: {'voice on, ' + STT_MODEL if voice_enabled() else 'voice off (no OPENAI_API_KEY)'}")
