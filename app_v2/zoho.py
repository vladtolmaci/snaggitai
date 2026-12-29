"""Zoho Books: invoices for CRM projects.

The owner connects Zoho Books once (OAuth, offline access). Then from a project card the CRM
  * creates the client (contact) and the invoice in Zoho Books (price includes 5% VAT), marks it sent (no e-mail),
  * saves the invoice PDF in the project's "Invoice / payment receipt" slot,
  * records "Payment received" in Zoho Books and marks the project paid,
  * every 10 minutes picks up invoices that were paid in Zoho Books itself.
Keys come from Railway: ZOHO_CLIENT_ID, ZOHO_CLIENT_SECRET, ZOHO_DC (com, eu, in, com.au, jp, ca, sa, uk).
"""
import asyncio
import json
import os
import time
import uuid

import httpx

from . import server as S

CLIENT_ID = os.environ.get("ZOHO_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("ZOHO_CLIENT_SECRET", "")
DC = os.environ.get("ZOHO_DC", "com").strip(". ") or "com"
SCOPE = ("ZohoBooks.invoices.ALL,ZohoBooks.contacts.ALL,ZohoBooks.customerpayments.ALL,"
         "ZohoBooks.settings.READ,ZohoBooks.settings.CREATE")
CFG = {"rt": "", "api": "", "accounts": "", "org": "", "org_name": "", "account": ""}
HEALTH = {"ok": True, "error": ""}
_tok = ("", 0.0)
_tax = {"id": None, "at": 0.0}
_http = None


def accounts_url() -> str:
    return CFG["accounts"] or f"https://accounts.zoho.{DC}"


def ready() -> bool:
    return bool(CLIENT_ID and CLIENT_SECRET)


def connected() -> bool:
    return bool(ready() and CFG["rt"] and CFG["org"])


def _c():
    global _http
    if _http is None:
        _http = httpx.AsyncClient(timeout=httpx.Timeout(40, connect=10))
    return _http


async def load():
    v = await S.pool.fetchval("select value from app.crm_settings where key='zoho'")
    if v:
        CFG.update(json.loads(v) if isinstance(v, str) else v)


async def save():
    await S.pool.execute("""insert into app.crm_settings (key, value) values ('zoho', $1::jsonb)
                            on conflict (key) do update set value=excluded.value, updated_at=now()""", dict(CFG))


async def _token() -> str:
    global _tok
    if _tok[0] and _tok[1] > time.time() + 60:
        return _tok[0]
    r = await _c().post(f"{accounts_url()}/oauth/v2/token", data={
        "refresh_token": CFG["rt"], "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "grant_type": "refresh_token"})
    j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code >= 300 or not j.get("access_token"):
        HEALTH.update(ok=False, error=j.get("error") or f"token HTTP {r.status_code}")
        raise RuntimeError(f"Zoho sign-in: {HEALTH['error']}")
    if j.get("api_domain"):
        CFG["api"] = j["api_domain"]
    _tok = (j["access_token"], time.time() + int(j.get("expires_in", 3600)))
    HEALTH.update(ok=True, error="")
    return _tok[0]


async def call(method, path, params=None, json_=None, raw=False):
    tok = await _token()
    p = dict(params or {})
    if CFG["org"] and "organization_id" not in p:
        p["organization_id"] = CFG["org"]
    r = await _c().request(method, f"{CFG['api'] or 'https://www.zohoapis.' + DC}/books/v3{path}", params=p, json=json_,
                           headers={"Authorization": f"Zoho-oauthtoken {tok}"})
    if raw:
        if r.status_code >= 300:
            raise RuntimeError(f"Zoho HTTP {r.status_code}")
        return r.content
    j = r.json() if r.content else {}
    if r.status_code >= 300 or j.get("code", 0) != 0:
        raise RuntimeError(f"Zoho: {j.get('message') or r.status_code}")
    return j


async def exchange(code, redirect, accounts=None):
    """OAuth callback: code -> refresh token, then the Zoho Books organization."""
    if accounts:
        CFG["accounts"] = accounts.rstrip("/")
    r = await _c().post(f"{accounts_url()}/oauth/v2/token", data={
        "code": code, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "redirect_uri": redirect, "grant_type": "authorization_code"})
    j = r.json() if r.content else {}
    if r.status_code >= 300 or not j.get("refresh_token"):
        raise RuntimeError(j.get("error") or f"HTTP {r.status_code}")
    global _tok
    CFG.update(rt=j["refresh_token"], api=j.get("api_domain") or CFG["api"], org="", org_name="")
    _tok = (j["access_token"], time.time() + int(j.get("expires_in", 3600)))
    orgs = (await call("GET", "/organizations")).get("organizations", [])
    if orgs:
        o = next((x for x in orgs if x.get("is_default_org")), orgs[0])
        CFG.update(org=str(o["organization_id"]), org_name=o.get("name", ""), account=o.get("email", "") or CFG.get("account", ""))
    HEALTH.update(ok=True, error="")
    await save()
    return orgs


async def vat_id():
    if _tax["id"] and time.time() - _tax["at"] < 3600:
        return _tax["id"]
    taxes = (await call("GET", "/settings/taxes")).get("taxes", [])
    t = next((x for x in taxes if float(x.get("tax_percentage") or 0) == 5.0), None)
    _tax.update(id=t["tax_id"] if t else None, at=time.time())
    return _tax["id"]


async def contact_for(o) -> str:
    """The client in Zoho Books: found by e-mail, else by name, else created."""
    name = (o["client_name"] or "").strip() or f"{o['building']} {o['unit']}".strip()
    if o["client_email"]:
        got = (await call("GET", "/contacts", {"email": o["client_email"]})).get("contacts", [])
        if got:
            return got[0]["contact_id"]
    got = (await call("GET", "/contacts", {"contact_name": name})).get("contacts", [])
    if got:
        return got[0]["contact_id"]
    person = {"first_name": name, "is_primary_contact": True}
    if o["client_email"]:
        person["email"] = o["client_email"]
    if o["client_phone"]:
        person["phone"] = o["client_phone"]
    j = await call("POST", "/contacts", json_={"contact_name": name, "contact_type": "customer", "contact_persons": [person]})
    return j["contact"]["contact_id"]


_subj = {"key": None}


async def subject_key():
    """Which invoice field holds the "Subject" line: read it off an invoice that has one (the team's own invoices do)."""
    if _subj["key"]:
        return _subj["key"]
    key = "subject_content"
    try:
        for inv in (await call("GET", "/invoices", {"per_page": 5, "sort_column": "created_time", "sort_order": "D"})).get("invoices", []):
            full = await invoice(inv["invoice_id"])
            names = {li.get("name") for li in full.get("line_items", [])}
            hit = next((k for k, v in full.items() if isinstance(v, str) and v and v in names and "subject" in k.lower()), None)
            hit = hit or next((k for k, v in full.items() if isinstance(v, str) and "subject" in k.lower() and v.strip()), None)
            if hit:
                key = hit
                break
    except Exception as e:
        S.log.info(f"zoho subject key: {e!r}")
    _subj["key"] = key
    return key


def web_url(iid: str) -> str:
    return f"https://books.zoho.{DC}/app/{CFG['org']}#/invoices/{iid}"


def service_line(o) -> str:
    """The team's wording: "Building inspection services for MAG 330 unit 1102"."""
    return f"Building inspection services for {(o['building'] or '').strip()} unit {(o['unit'] or '').strip()}".strip()


async def create_invoice(o, amount: float, description: str, day: str) -> dict:
    cid = await contact_for(o)
    line = description or service_line(o)
    item = {"name": line[:100], "rate": round(amount, 2), "quantity": 1}
    tid = await vat_id()
    if tid:
        item["tax_id"] = tid
    body = {"customer_id": cid, "reference_number": f"{o['building']} {o['unit']}".strip()[:50],
            "date": day, "is_inclusive_tax": True, "line_items": [item]}
    body[await subject_key()] = line
    try:
        j = await call("POST", "/invoices", json_=body)
    except RuntimeError as e:  # the subject field name was not accepted: make it without, never fail the invoice for it
        if "subject" not in str(e).lower() and "invalid" not in str(e).lower():
            raise
        body.pop(_subj["key"], None)
        j = await call("POST", "/invoices", json_=body)
    inv = j["invoice"]
    return inv  # stays a draft: the owner checks it in Zoho Books and marks it sent himself


async def invoice(iid) -> dict:
    return (await call("GET", f"/invoices/{iid}"))["invoice"]


async def pdf(iid) -> bytes:
    return await call("GET", f"/invoices/{iid}", {"accept": "pdf"}, raw=True)


async def record_payment(inv: dict, amount: float, day: str, mode: str, account_id: str = None, fee: float = 0) -> dict:
    body = {"customer_id": inv["customer_id"], "payment_mode": mode, "amount": round(amount, 2), "date": day,
            "invoices": [{"invoice_id": inv["invoice_id"], "amount_applied": round(amount, 2)}]}
    if fee > 0:
        body["bank_charges"] = round(fee, 2)  # Stripe / card acquiring: Zoho books it as a bank charge, the deposit is the net
    if account_id:
        body["account_id"] = account_id  # "Deposit to": a bank account, cash or Undeposited Funds
    j = await call("POST", "/customerpayments", json_=body)
    return j.get("payment", {})


_popts = {"at": 0.0, "v": None}
BASE_MODES = ["Bank Transfer", "Cash", "Stripe Link Payment", "Credit Card", "Cheque"]


async def payment_options():
    """Payment modes and "Deposit to" accounts as the team uses them in Zoho Books (read off its payments)."""
    if _popts["v"] and time.time() - _popts["at"] < 600:
        return _popts["v"]
    modes, accts, last = {}, {}, None
    try:
        pays = (await call("GET", "/customerpayments", {"per_page": 200, "sort_column": "date", "sort_order": "D"})).get("customerpayments", [])
    except Exception as e:
        S.log.info(f"zoho payments list: {e!r}")
        pays = []
    for p in pays:
        m = (p.get("payment_mode") or "").strip()
        if m:
            modes[m] = modes.get(m, 0) + 1
        if p.get("account_id"):
            a = accts.setdefault(p["account_id"], {"id": p["account_id"], "name": p.get("account_name") or "Account", "n": 0})
            a["n"] += 1
            last = last or p["account_id"]
    names = sorted(modes, key=lambda m: -modes[m])
    for m in BASE_MODES:  # always offered, Stripe Link Payment included
        if not any(m.lower() == x.lower() for x in names):
            names.append(m)
    v = {"modes": names, "accounts": sorted(accts.values(), key=lambda a: -a["n"]), "lastAccount": last}
    _popts.update(at=time.time(), v=v)
    return v


async def all_invoices():
    """Every invoice in the organization (Zoho pages them 200 at a time)."""
    out, page = [], 1
    while page < 50:
        j = await call("GET", "/invoices", {"page": page, "per_page": 200})
        out += j.get("invoices", [])
        if not (j.get("page_context") or {}).get("has_more_page"):
            break
        page += 1
    return out


async def payments_since(since: str):
    """Customer payments from a date on, with their bank charges (Stripe / card fees)."""
    out, page = [], 1
    while page < 20:
        j = await call("GET", "/customerpayments", {"page": page, "per_page": 200, "sort_column": "date", "sort_order": "D"})
        rows = j.get("customerpayments", [])
        for p in rows:
            if (p.get("date") or "") < since:
                return out
            if "bank_charges" not in p:  # the list may leave it out: read the payment itself
                try:
                    p = {**p, **(await call("GET", f"/customerpayments/{p['payment_id']}")).get("payment", {})}
                except Exception as e:
                    S.log.info(f"zoho payment {p.get('payment_id')}: {e!r}")
            out.append(p)
        if not (j.get("page_context") or {}).get("has_more_page"):
            break
        page += 1
    return out
