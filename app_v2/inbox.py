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
         "report_primary", "report_desnag", "sent_primary", "sent_desnag", "dev_primary", "dev_desnag"]
HINT = {"invoice": "an invoice, payment receipt or bank transfer confirmation for the client's Snaggit service",
        "passport": "the client's passport", "eid": "the client's Emirates ID", "oqood": "Oqood, title deed or SPA of the unit",
        "contract": "the signed Snaggit service agreement", "dewa": "DEWA registration or bill",
        "chiller": "chiller / district cooling (Empower etc.) registration or bill",
        "service_charge": "the developer's service charge invoice or receipt", "handover": "handover appointment from the developer",
        "poa": "power of attorney", "report_primary": "Snaggit primary inspection report",
        "report_desnag": "Snaggit re-inspection (de-snagging) report",
        "sent_primary": "screenshot of the primary report being sent to the client",
        "sent_desnag": "screenshot of the re-inspection report being sent to the client",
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


async def _ask(raw: bytes, mime: str, caption: str, projects) -> dict:
    lst = "\n".join(f"{i}. {p['client_name'] or '?'} | {p['building'] or ''} | unit {p['unit'] or ''} | {p['package'] or ''}"
                    for i, p in enumerate(projects, 1))
    kinds = "\n".join(f"- {k}: {HINT[k]}" for k in KINDS)
    prompt = f"""You file documents for Snaggit, a property snagging company in Dubai. A manager sent the attached file.
{('Manager note: ' + caption) if caption else ''}

Active projects (number. client | building | unit | package):
{lst}

Document kinds:
{kinds}
- other: anything else

Find the client name, building and unit in the document and match one project. Answer with JSON only:
{{"kind": "<kind>", "project": <number or null>, "sure": true|false, "client": "<name in the document>", "what": "<5-10 words: what it is, amount if any>"}}
"sure" is true only if the client name or the unit clearly matches exactly one project."""
    block = ({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(raw).decode()}}
             if mime == "application/pdf" else
             {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(raw).decode()}})
    global _ai
    if _ai is None:
        _ai = httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10))
    r = await _ai.post("https://api.anthropic.com/v1/messages", json={
        "model": MODEL, "max_tokens": 300, "messages": [{"role": "user", "content": [block, {"type": "text", "text": prompt}]}]},
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
    if r.status_code >= 300:
        raise RuntimeError(f"AI HTTP {r.status_code}: {r.text[:200]}")
    j = r.json()
    txt = "".join(b.get("text", "") for b in j.get("content", []))
    m = re.search(r"\{.*\}", txt, re.S)
    out = json.loads(m.group(0)) if m else {}
    u = j.get("usage", {})
    pi, po = PRICE.get(j.get("model", MODEL), PRICE["claude-haiku-5-5"])
    out["_cost"] = (u.get("input_tokens", 0) * pi + u.get("output_tokens", 0) * po) / 1e6
    out["_model"] = j.get("model", MODEL)
    return out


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
        if mime == "application/pdf" or mime in ("image/jpeg", "image/png", "image/webp", "image/gif"):
            res = await _ask(raw, mime, msg.caption or "", projects)
        kind = res.get("kind") if res.get("kind") in KINDS else None
        n = res.get("project")
        p = projects[n - 1] if isinstance(n, int) and 1 <= n <= len(projects) else None
        cost = f"\n<i>{res['_model']} · ${res['_cost']:.4f}</i>" if res.get("_model") else ""
        what = html.escape(res.get("what") or fname)
        if p and kind and res.get("sure"):
            k = await _attach(p["id"], kind, path, fname, who["id"])
            await note.edit_text(f"✅ <b>{crm.DOCS[k]}</b> → {html.escape(_label(p))}\n{what}\n{crm.crm_link()}#object/{p['id'].hex}{cost}",
                                 parse_mode="HTML", disable_web_page_preview=True)
            return
        # not sure: let the manager pick
        iid = uuid.uuid4().hex[:12]
        cands = []
        if p:
            cands.append(p)
        name = (res.get("client") or "").lower().split()
        for q in projects:
            if len(cands) >= 4:
                break
            if q not in cands and name and any(w in (q["client_name"] or "").lower() for w in name if len(w) > 2):
                cands.append(q)
        _pending[iid] = {"path": path, "fname": fname, "uid": who["id"], "kind": kind, "cands": [c["id"] for c in cands], "what": what}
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
        if not item["kind"]:  # ask what it is
            rows = [[InlineKeyboardButton(crm.DOCS[k], callback_data=f"ibx:{parts[1]}:k:{i}")] for i, k in enumerate(KINDS[:10])]
            await q.edit_message_text(f"{item['what']}\nWhat is it?", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))
            return
    elif parts[2] == "k":
        item["kind"] = KINDS[int(parts[3])]
    if item.get("oid") and item.get("kind"):
        k = await _attach(item["oid"], item["kind"], item["path"], item["fname"], item["uid"])
        p = await S.pool.fetchrow("select client_name, building, unit from app.crm_objects where id=$1", item["oid"])
        _pending.pop(parts[1], None)
        await q.edit_message_text(f"✅ <b>{crm.DOCS[k]}</b> → {html.escape(_label(p))}\n{item['what']}\n{crm.crm_link()}#object/{item['oid'].hex}",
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
    tg.add_handler(MessageHandler(filters.Document.ALL | filters.PHOTO, on_file))
    tg.add_handler(CallbackQueryHandler(on_button, pattern=r"^ibx:"))
