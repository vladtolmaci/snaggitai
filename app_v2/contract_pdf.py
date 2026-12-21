"""Client agreements (DIVI INTERNATIONAL LLC-FZ / Snaggit) from the CRM deal card.

Uses app_v2/contracts/ as supplied in "Snaggit Contracts CRM Package": the original PDF templates are filled
in place (make_contract.py), Addendum No. 1 is typeset in the contract style (make_addendum.py).
Personal data (passport, Emirates ID, address) is never logged.
"""
import datetime, io, os, re, tempfile

from .contracts import make_contract as MC
from .contracts import make_addendum as MA

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "contracts")
PKG = {"Economy": "express", "Care": "care", "Care+": "care_plus"}
LOGO = os.path.join(DIR, "divi_logo.png")
_fonts = False

# Russian passport transliteration (ICAO / MVD 2014)
_TR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
               ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f",
                "kh", "ts", "ch", "sh", "shch", "ie", "y", "", "e", "iu", "ia"]))
_LOOK = str.maketrans("асеокрхуАВСЕНКМОРТХ", "aceokpxyABCEHKMOPTX")  # Cyrillic letters that look Latin


def latin(name: str) -> str:
    out = []
    for ch in name or "":
        low = ch.lower()
        if low in _TR:
            t = _TR[low]
            out.append(t.capitalize() if ch.isupper() and t else t)
        else:
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def phone(p: str) -> str:
    d = re.sub(r"\D", "", p or "")
    if not d:
        return ""
    if d.startswith("00"):
        d = d[2:]
    if d.startswith("05") and len(d) == 10:  # 05x xxx xxxx, UAE mobile
        d = "971" + d[1:]
    if d.startswith("971") and len(d) == 12:
        return f"+971 {d[3:5]} {d[5:8]} {d[8:]}"
    if d.startswith("7") and len(d) == 11:
        return f"+7 {d[1:4]} {d[4:7]}-{d[7:9]}-{d[9:]}"
    return "+" + d


def email(e: str) -> str:
    return (e or "").strip().translate(_LOOK).replace(" ", "")


def today() -> str:
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=4))).strftime("%d %b %Y").lstrip("0")


def money(x) -> str:
    return MC.money(x)


def contract(d: dict):
    """d: the package's JSON (schema.json). Returns (pdf bytes or None, info)."""
    global _fonts
    pkg = MC.ALIASES.get(str(d.get("package", "")).strip().lower())
    if not pkg:
        raise ValueError(f"unknown package {d.get('package')!r}")
    d.setdefault("client", {}); d.setdefault("property", {})
    d["date"] = d.get("date") or today()
    miss = MC.missing(d, pkg)
    info = {"package": pkg, "missing": miss, "propertyLine": MC.property_line(d["property"]),
            "blankOptional": [k for k in MC.OPTIONAL_P3 if pkg == "care_plus" and not (d.get(k.split(".")[0], {}).get(k.split(".")[1]) or "").strip()]}
    if miss:
        return None, info
    if not _fonts:
        MC.F = MC.load_fonts(); _fonts = True
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "c.pdf")
        MC.build(d, pkg, DIR, out)
        return open(out, "rb").read(), info


def addendum(d: dict) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "a.pdf")
        MA.build(d, LOGO, out)
        return open(out, "rb").read()
