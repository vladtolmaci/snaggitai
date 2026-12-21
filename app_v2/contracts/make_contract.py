#!/usr/bin/env python3
"""Fill DiVi International / Snaggit inspection agreements from the original PDF templates.

The templates are used exactly as supplied: only the blank lines are filled.

Packages (aliases accepted: economy/эконом -> express, care+/careplus -> care_plus):
  express   -> templates/express.pdf   (Snagging, 2 pages)
  care      -> templates/care.pdf      (Snagging + De-snagging, 2 pages)
  care_plus -> templates/careplus.pdf  (Snagging + De-snagging + Handover & Utilities, 3 pages)

Usage:
  python make_contract.py --data client.json --templates DIR --out OUT.pdf [--check]

client.json (see schema.json):
  package, fee (AED excl. VAT), total (optional: exact total incl. VAT, used when the
  price was agreed VAT-inclusive), date (optional, default today Dubai),
  signatory (optional: name shown in the client's signature blocks, e.g.
  "Jane Doe (POA for John Smith)"), client{...}, property{...}.
Empty / missing values leave the template line blank.
"""
import argparse, datetime, io, json, os, sys

from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

ALIASES = {
    "express": "express", "economy": "express", "эконом": "express", "экспресс": "express",
    "care": "care", "кеа": "care", "кэа": "care",
    "care_plus": "care_plus", "care+": "care_plus", "careplus": "care_plus", "care plus": "care_plus",
    "кеа+": "care_plus", "кэа+": "care_plus", "кеа плюс": "care_plus",
}
PKG_LABEL = {"express": "Express", "care": "Care", "care_plus": "CarePlus"}

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_CANDIDATES = {
    "Lib": [os.path.join(HERE, "LiberationSans-Regular.ttf"), "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"],
    "LibB": [os.path.join(HERE, "LiberationSans-Bold.ttf"), "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
             "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"],
    "Dej": [os.path.join(HERE, "DejaVuSans.ttf"), "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
}
FALLBACK = {"Lib": "Helvetica", "LibB": "Helvetica-Bold", "Dej": "Helvetica"}


def load_fonts():
    names = {}
    for key, paths in FONT_CANDIDATES.items():
        for p in paths:
            if os.path.exists(p):
                pdfmetrics.registerFont(TTFont(key, p))
                names[key] = key
                break
        else:
            names[key] = FALLBACK[key]
    return names


F = {}
BLACK = (0, 0, 0)
P3_INK = (0.098, 0.090, 0.2745)  # navy used for labels on the handover page


def money(x):
    x = round(float(x), 2)
    s = f"{x:,.2f}"
    return s[:-3] if s.endswith(".00") else s


def put(c, text, x0, x1, base_y, font, size, min_size=4.0, align="left", color=BLACK, pad=1.5):
    """Draw text inside [x0, x1], shrinking the font until it fits."""
    text = (text or "").strip()
    if not text:
        return
    width = x1 - x0 - 2 * pad
    s = size
    while s > min_size and pdfmetrics.stringWidth(text, font, s) > width:
        s -= 0.1
    # still too long at the smallest size: never run into the next label — drop bracketed parts, then cut
    if pdfmetrics.stringWidth(text, font, s) > width:
        import re as _re
        cut = _re.sub(r"\s*\(.*$", "", text).strip(" ,")  # everything from the first bracket on
        if cut and cut != text:
            text = cut
        if pdfmetrics.stringWidth(text, font, s) > width:
            while len(text) > 1 and pdfmetrics.stringWidth(text + "…", font, s) > width:
                text = text[:-1].rstrip()
            text += "…"
    c.setFont(font, s)
    c.setFillColorRGB(*color)
    if align == "center":
        c.drawCentredString((x0 + x1) / 2, base_y, text)
    else:
        c.drawString(x0 + pad, base_y, text)


def put2(c, text, x0, x1, base_y, font, size, pad=1.5):
    """A short blank that may get a long name (developer's legal name): one line if it fits at a readable size,
    otherwise two smaller lines inside the same blank."""
    text = " ".join((text or "").split())
    if not text:
        return
    width = x1 - x0 - 2 * pad
    if pdfmetrics.stringWidth(text, font, 4.3) <= width:
        return put(c, text, x0, x1, base_y, font, size, min_size=4.3)
    words, best = text.split(), None
    for i in range(1, len(words)):  # the split with the most even lines
        a, b = " ".join(words[:i]), " ".join(words[i:])
        w = max(pdfmetrics.stringWidth(a, font, 1), pdfmetrics.stringWidth(b, font, 1))
        if best is None or w < best[0]:
            best = (w, a, b)
    if not best:
        return put(c, text, x0, x1, base_y, font, size)
    s = max(3.0, min(3.4, width / best[0]))  # small enough that the upper line stays clear of the row above
    put(c, best[1], x0, x1, base_y + s * 0.98, font, s, min_size=3.0)
    put(c, best[2], x0, x1, base_y, font, s, min_size=3.0)


def put_u(c, text, x0, x1, top, bottom, size=10.5, min_size=8.0, max_x=540.0, align="left"):
    """Pages 1-2: hide the '____' run, draw the value, redraw a clean underline under it."""
    text = (text or "").strip()
    if not text:
        return
    font = F["Lib"]
    s = size
    while s > min_size and pdfmetrics.stringWidth(text, font, s) > max_x - x0 - 3:
        s -= 0.1
    tw = pdfmetrics.stringWidth(text, font, s)
    end = max(x1, x0 + tw + 4) if align == "left" else x1
    white(c, x0 - 0.5, top - 0.5, x1 + 0.5, bottom + 0.5, H12)
    base = H12 - bottom + 2.4
    c.setFillColorRGB(*BLACK)
    c.setFont(font, s)
    if align == "center":
        c.drawCentredString((x0 + x1) / 2, base, text)
    else:
        c.drawString(x0 + 2, base, text)
    c.setStrokeColorRGB(*BLACK)
    c.setLineWidth(0.5)
    c.line(x0, base - 1.6, end, base - 1.6)


def white(c, x0, top, x1, bottom, page_h):
    c.setFillColorRGB(1, 1, 1)
    c.rect(x0, page_h - bottom, x1 - x0, bottom - top, stroke=0, fill=1)


# ---------- pages 1-2 (Letter 612x792, Liberation Sans 10.5) ----------
H12 = 792.0
def b12(bottom):  # pdfplumber "bottom" of the text row -> baseline
    return H12 - bottom + 2.4


def overlay_p1(d, pkg):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792))
    cl, pr = d["client"], d["property"]
    put_u(c, cl.get("name"), 191.7, 390.1, 188.1, 198.6)
    put_u(c, cl.get("phone"), 111.2, 227.9, 206.2, 216.7, max_x=245)
    put_u(c, cl.get("email"), 286.2, 449.6, 206.2, 216.7)
    put_u(c, property_line(pr), 198.1, 443.3, 224.3, 234.8, min_size=7.5)

    fee = d.get("fee")
    if fee not in (None, ""):
        fee = float(fee)
        vat = round(fee * 0.05, 2)
        total = float(d["total"]) if d.get("total") not in (None, "") else round(fee + vat, 2)
        if pkg == "express":
            put_u(c, money(fee), 125.2, 177.7, 430.0, 440.5, align="center")
            put_u(c, money(total), 328.6, 381.1, 430.0, 440.5, align="center")
        else:  # care and care_plus share the same page 1 layout
            put_u(c, money(fee), 196.6, 249.2, 430.0, 440.5, align="center")
            put_u(c, money(total), 400.1, 452.6, 430.0, 440.5, align="center")
    c.save()
    return buf.getvalue()


def overlay_p2(d):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792))
    put_u(c, d.get("signatory") or d["client"].get("name"), 342.8, 494.6, 406.6, 417.1)
    put_u(c, d["date"], 103.0, 196.4, 421.7, 432.2)
    put_u(c, d["date"], 337.0, 430.4, 421.7, 432.2)
    c.save()
    return buf.getvalue()


# ---------- page 3 handover (A4 595.92x842.88, DejaVu 5.7) ----------
H3 = 842.88
def b3(line_top):  # y of the drawn underline (pdfplumber top) -> baseline
    return H3 - line_top + 0.7


def overlay_p3(d):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595.92, 842.88))
    cl, pr = d["client"], d["property"]
    f, s = F["Dej"], 5.7
    put(c, cl.get("name"), 60.0, 210.0, b3(100.5), f, s)
    put(c, cl.get("passport_no"), 251.2, 333.8, b3(100.5), f, s)
    put(c, cl.get("emirates_id"), 394.5, 477.0, b3(100.5), f, s)
    addr = (cl.get("address") or "").strip()
    if addr:
        white(c, 153.9, 103.5, 162, 111.0, H3)  # old trailing period
        addr = addr.rstrip(".") + "."
        put(c, addr, 33.8, 561.0, b3(109.5), f, s)
        tw = pdfmetrics.stringWidth(addr, f, s) + 4
        if 33.8 + tw > 153.8:  # extend the template underline under a long address
            c.setStrokeColorRGB(0.55, 0.56, 0.62)
            c.setLineWidth(0.75)
            c.line(153.8, H3 - 109.5 - 0.375, min(561.0, 33.8 + tw), H3 - 109.5 - 0.375)
    put(c, pr.get("project"), 121.5, 219.0, b3(120.0), f, s)
    put(c, pr.get("unit"), 246.8, 291.8, b3(120.0), f, s)
    put(c, pr.get("tower"), 339.8, 384.8, b3(120.0), f, s)
    put(c, pr.get("community"), 423.0, 505.5, b3(120.0), f, s)
    put2(c, pr.get("developer"), 33.8, 116.2, b3(129.0), f, s)
    put(c, pr.get("title_deed"), 186.8, 231.8, b3(129.0), f, s)
    put(c, pr.get("handover_date"), 279.8, 324.8, b3(129.0), f, s)
    # signature block
    put(c, d["date"], 51.0, 141.0, b3(572.2), f, s)
    put(c, d.get("signatory") or cl.get("name"), 327.0, 575.0, b3(539.2), f, s)
    put(c, cl.get("passport_no"), 345.8, 470.0, b3(550.5), f, s)
    put(c, cl.get("emirates_id"), 366.0, 470.0, b3(561.0), f, s)
    put(c, d["date"], 324.0, 414.0, b3(582.8), f, s)
    c.save()
    return buf.getvalue()


def property_line(pr):
    if pr.get("line"):
        return pr["line"]
    parts = []
    if pr.get("unit"):
        parts.append(f"Unit {pr['unit']}")
    for k in ("tower", "project", "community"):
        v = (pr.get(k) or "").strip()
        if v and v not in parts:
            parts.append(v)
    if parts:
        parts.append("Dubai")
    return ", ".join(parts)


REQUIRED = {
    "express": ["client.name", "client.phone", "client.email", "property", "fee"],
    "care": ["client.name", "client.phone", "client.email", "property", "fee"],
    "care_plus": ["client.name", "client.phone", "client.email", "fee",
                  "client.passport_no", "client.address", "property.project", "property.unit",
                  "property.community", "property.developer", "property.title_deed"],
}
OPTIONAL_P3 = ["client.emirates_id", "property.tower", "property.handover_date"]


def missing(d, pkg):
    out = []
    for key in REQUIRED[pkg]:
        if key == "property":
            if not property_line(d["property"]):
                out.append("property")
            continue
        if key == "fee":
            if d.get("fee") in (None, ""):
                out.append("fee")
            continue
        sec, field = key.split(".")
        if not (d.get(sec, {}).get(field) or "").strip():
            out.append(key)
    return out


def normalise(d):
    pkg = ALIASES.get(str(d.get("package", "")).strip().lower())
    if not pkg:
        sys.exit(f"Unknown package: {d.get('package')!r} (use express / care / care_plus)")
    d.setdefault("client", {})
    d.setdefault("property", {})
    if not d.get("date"):
        now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=4)))
        d["date"] = now.strftime("%d %b %Y").lstrip("0")
    return pkg


def build(d, pkg, tdir, out):
    # pages are attached to the writer first (pypdf 7 refuses to merge into pages not owned by a writer)
    w = PdfWriter(clone_from=os.path.join(tdir, {"express": "express.pdf", "care": "care.pdf",
                                                  "care_plus": "careplus.pdf"}[pkg]))
    overlays = [overlay_p1(d, pkg), overlay_p2(d)] + ([overlay_p3(d)] if pkg == "care_plus" else [])
    for page, ov in zip(w.pages, overlays):
        page.merge_page(PdfReader(io.BytesIO(ov)).pages[0])
    name = d["client"].get("name") or "Client"
    w.add_metadata({"/Title": f"Inspection Agreement - {name}",
                    "/Author": "DIVI INTERNATIONAL LLC-FZ"})
    w.compress_identical_objects()
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "wb") as fh:
        w.write(fh)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--templates", required=True)
    ap.add_argument("--out")
    ap.add_argument("--check", action="store_true", help="only report missing fields")
    a = ap.parse_args()
    with open(a.data, encoding="utf-8") as fh:
        d = json.load(fh)
    pkg = normalise(d)
    miss = missing(d, pkg)
    opt = [k for k in OPTIONAL_P3 if pkg == "care_plus" and
           not (d.get(k.split(".")[0], {}).get(k.split(".")[1]) or "").strip()]
    print(json.dumps({"package": pkg, "missing_required": miss, "blank_optional": opt,
                      "property_line": property_line(d["property"]),
                      "fee": d.get("fee"),
                      "total_incl_vat": (money(d["total"]) if d.get("total") not in (None, "") else
                                         money(float(d["fee"]) * 1.05) if d.get("fee") not in (None, "") else None)},
                     ensure_ascii=False))
    if a.check:
        return
    if not a.out:
        sys.exit("--out is required unless --check")
    global F
    F = load_fonts()
    build(d, pkg, a.templates, a.out)
    print("written:", a.out)


if __name__ == "__main__":
    main()
