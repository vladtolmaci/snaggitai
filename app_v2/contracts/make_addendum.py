#!/usr/bin/env python3
"""Addendum No. 1 to the DiVi Building Inspection Services Agreement and the Handover &
Utilities Connection Services Agreement (Care+), in the same style as the contracts.

Usage:
  python make_addendum.py --data addendum.json --templates DIR --out OUT.pdf

The DIVI logo is taken from templates/careplus.pdf (needs poppler's pdfimages).
addendum.json: see examples/addendum_example.json. Fields:
  date, inspection_date, report_date, unit_label ("Unit 1602"), building, developer
  (e.g. "DAMAC (Pathfinder Property Development LLC)"), developer_short ("DAMAC"),
  oqood (optional), client_line, address, phone, email, poa_holder (optional),
  fee, total (strings as printed, e.g. "3,800" / "3,990"), sig_name,
  reinspection_fee (default "AED 600 + 5% VAT"), non_refundable (default "AED 2,000").
"""
import argparse, json, os, subprocess, tempfile

from PIL import Image as PILImage
from reportlab.lib.pagesizes import letter
from reportlab.platypus import (BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer,
                                Table, TableStyle, KeepTogether)
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfbase.pdfmetrics import registerFontFamily
from reportlab.lib.colors import Color

FONT_DIRS = [os.path.dirname(os.path.abspath(__file__)) + "/", "/usr/share/fonts/truetype/liberation/", "/usr/share/fonts/truetype/liberation2/"]
for fd in FONT_DIRS:
    if os.path.exists(fd + "LiberationSans-Regular.ttf"):
        pdfmetrics.registerFont(TTFont("L", fd + "LiberationSans-Regular.ttf"))
        pdfmetrics.registerFont(TTFont("LB", fd + "LiberationSans-Bold.ttf"))
        break
registerFontFamily("L", normal="L", bold="LB", italic="L", boldItalic="LB")

NAVY = Color(0.098, 0.090, 0.275)
GREY = Color(0.353, 0.353, 0.4)
LINEG = Color(0.533, 0.533, 0.533)
W, H = letter
L, R = 72, 539.95
FOOT = ("DIVI INTERNATIONAL LLC-FZ · License No. 2535078.01 · "
        "Meydan Grandstand, 6th Floor, Meydan Road, Nad Al Sheba, Dubai")

title = ParagraphStyle("t", fontName="LB", fontSize=17, leading=20, textColor=NAVY)
subt = ParagraphStyle("st", fontName="L", fontSize=11, leading=13, textColor=GREY)
h2 = ParagraphStyle("h", fontName="LB", fontSize=11.5, leading=14, textColor=NAVY,
                    spaceBefore=9, spaceAfter=3, keepWithNext=1)
body = ParagraphStyle("b", fontName="L", fontSize=10.5, leading=12.1, spaceAfter=5)
bullet = ParagraphStyle("bl", parent=body, leftIndent=24, bulletIndent=12, spaceAfter=2)
P = lambda t, s=body: Paragraph(t, s)


def extract_logo(template_pdf, workdir):
    prefix = os.path.join(workdir, "lg")
    subprocess.run(["pdfimages", "-png", "-f", "1", "-l", "1", template_pdf, prefix], check=True)
    rgb = PILImage.open(prefix + "-000.png").convert("RGB")
    mask = PILImage.open(prefix + "-001.png").convert("L").resize(rgb.size)
    rgb.putalpha(mask)
    out = os.path.join(workdir, "divi_logo.png")
    rgb.save(out)
    return out


class Rule(Spacer):
    def __init__(self, w=1.5, space=5):
        super().__init__(R - L, space * 2); self.lw = w; self.sp = space
    def draw(self):
        self.canv.setStrokeColor(NAVY); self.canv.setLineWidth(self.lw)
        self.canv.line(0, self.sp, R - L, self.sp)


def build(d, logo, out):
    def chrome(c, doc):
        c.saveState()
        c.drawImage(logo, 72, H - 82.6, width=78, height=47.2, mask="auto")
        c.setStrokeColor(NAVY); c.setLineWidth(0.75)
        c.line(L, H - 87, R, H - 87)
        c.line(L, H - 729.5, R, H - 729.5)
        c.setFont("L", 7.5); c.setFillColor(GREY)
        c.drawCentredString(W / 2, H - 743, FOOT)
        c.drawCentredString(W / 2 - 4, H - 754.4, "Page")
        c.setFont("L", 10.5); c.setFillColorRGB(0, 0, 0)
        c.drawString(W / 2 + 11, H - 754.1, str(doc.page))
        c.restoreState()

    doc = BaseDocTemplate(out, pagesize=letter, title=f"Addendum No. 1 - {d['sig_name']}",
                          author="DIVI INTERNATIONAL LLC-FZ")
    f1 = Frame(L, H - 720, R - L, 628, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    f2 = Frame(L, H - 720, R - L, 616, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(id="first", frames=[f1], onPage=chrome,
                                       autoNextPageTemplate="later"),
                          PageTemplate(id="later", frames=[f2], onPage=chrome)])

    unit, bld, date = d["unit_label"], d["building"], d["date"]
    dev, dev_s = d["developer"], d["developer_short"]
    refee = d.get("reinspection_fee", "AED 600 + 5% VAT")
    nonref = d.get("non_refundable", "AED 2,000")
    oq = f" Initial Contract of Sale (Oqood) No. {d['oqood']}." if d.get("oqood") else ""
    if d.get("poa_holder"):
        signing = ("Documents in the Client’s name are signed only by the Client or by the "
                   f"Client’s POA holder, <b>{d['poa_holder']}</b>.")
    else:
        signing = "Documents in the Client’s name are signed only by the Client."

    s = [P("Addendum No. 1", title), Spacer(1, 2),
         P("to the Building Inspection Services Agreement and the Handover &amp; Utilities "
           f"Connection Services Agreement · {bld}, {unit}", subt), Rule()]
    s += [P("1. Parties", h2),
          P("1.1. <b>Company:</b> DIVI INTERNATIONAL LLC-FZ, registered in accordance with the laws "
            "of the UAE, license No. 2535078.01, represented by Vladislav Tolmaci."),
          P(f"1.2. <b>Client</b> (the “Client”): {d['client_line']}"),
          P(f"Address: {d['address']}"),
          P(f"Phone: {d['phone']}&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;Email: {d['email']}"),
          P(f"<b>Property</b> (the “Property”): {unit}, {bld}, Dubai. Developer: {dev}.{oq}"),
          P("This Addendum supplements both agreements between the Company and the Client for the "
            f"Property dated {date}: the Building Inspection Services Agreement and the Handover "
            "&amp; Utilities Connection Services Agreement (together, the “Agreement”)."),
          P("2. Precedence", h2),
          P("This Addendum forms an integral part of the Agreement. Where this Addendum differs from "
            "the Agreement, this Addendum prevails. In particular, clauses 6 and 7 of this Addendum "
            "replace the provisions of the Handover &amp; Utilities Connection Services Agreement on "
            "the Power of Attorney, on the signing of handover and snagging documentation by the "
            "Company, and on the exclusion of gas connection."),
          P("3. Inspection Date and Report", h2),
          P(f"The inspection of the Property is scheduled for <b>{d['inspection_date']}</b>. The "
            f"Company shall deliver the inspection report no later than <b>{d['report_date']}</b>, "
            f"provided the Company is given access to the unit on {d['inspection_date']} as "
            "scheduled."),
          P("4. Re-inspection", h2),
          P("One re-inspection (de-snagging) of the unit is included in the fee. Any additional "
            f"re-inspection, if required, costs <b>{refee}</b> per visit."),
          P("5. Rescheduling and Cancellation", h2),
          P("• The inspection may be rescheduled, free of charge, only where the change of date is "
            f"initiated by the Developer ({dev_s}). The Client may not reschedule the inspection at "
            "the Client’s own initiative.", bullet),
          P(f"• For the Care+ service, {nonref} of the fee is non-refundable; the fees for the "
            "remaining inspections not yet delivered are refunded.", bullet),
          Spacer(1, 3),
          P("6. Signing of Documents", h2),
          P("No Power of Attorney is granted to the Company. The Company shall not sign any document "
            "on the Client’s behalf without the Client’s prior written consent. " + signing),
          P("7. Utilities", h2),
          P("The Company shall arrange the connection of Aquacool (district cooling) and gas "
            "services for the Property. These accounts are registered to the Client’s email and "
            "phone set out in clause 1.2. All utility deposits and connection charges are paid by "
            "the Client separately and are not included in the Company’s fee."),
          P("8. Fee", h2),
          P(f"The fee of AED {d['fee']} plus 5% VAT (AED {d['total']} in total) is the Company's "
            "full fee for the unit under the Agreement and this Addendum. It covers the inspection, "
            "one re-inspection of the unit, coordination with the Developer and attendance at "
            "handover, and the connection of Aquacool and gas. No other fees are payable to the "
            "Company, except additional re-inspections under clause 4. Third-party charges and "
            "deposits under clause 7 are paid by the Client separately.")]

    sig = [[P("<b>DIVI INTERNATIONAL LLC-FZ</b>"), P("<b>Client</b>")],
           [P("Authorised signatory: Vladislav Tolmaci"), P(f"Name: {d['sig_name']}")],
           [P(f"Date: {date}"), P(f"Date: {date}")],
           [Spacer(1, 26), Spacer(1, 26)]]
    t = Table(sig, colWidths=[234, R - L - 234])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                           ("TOPPADDING", (0, 0), (-1, -1), 0),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                           ("LINEBELOW", (0, 3), (0, 3), 0.75, LINEG),
                           ("LINEBELOW", (1, 3), (1, 3), 0.75, LINEG)]))
    s.append(KeepTogether([P("9. Other Terms", h2),
                           P("All other terms of the Agreement remain unchanged and in full force."),
                           P("10. Signatures", h2), t]))
    doc.build(s)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--templates", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    with open(a.data, encoding="utf-8") as fh:
        d = json.load(fh)
    with tempfile.TemporaryDirectory() as tmp:
        logo = extract_logo(os.path.join(a.templates, "careplus.pdf"), tmp)
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        build(d, logo, a.out)
    print("written:", a.out)


if __name__ == "__main__":
    main()
