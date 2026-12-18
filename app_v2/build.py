"""Builds app_v2/static/index.html from app_v2/src/.

part1.html (head, CSS, utils, sheets) + chunk.js (PDF/legacy helpers) + part3.html (views, templates, zone editor)
are the original single-file app; override.js replaces its local-storage layer with the Mini App API layer.
Functions listed in OVERRIDDEN are renamed to _old_* so override.js can redefine them.
Usage: python3 app_v2/build.py   (then: node --check on the extracted script, see dev/README)
"""
import os, re
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "src")
OVERRIDDEN = ["saveLocal", "watchDefs", "put", "del", "touch", "tick", "bulkAdd", "deleteInsp", "report", "desnagSheet"]
r = lambda n: open(os.path.join(SRC, n), encoding="utf-8").read()
html = r("part1.html") + r("chunk.js") + r("part3.html")
for name in OVERRIDDEN:
    html = re.sub(r"(?m)^(async )?function " + name + r"\(", lambda m: (m.group(1) or "") + "function _old_" + name + "(", html)
a = html.index("// ================= boot =================")
b = html.index("</script>", a)
html = html[:a] + r("override.js") + "\n" + html[b:]
html = html.replace("<title>Snaggit AI</title>", '<title>Snaggit AI</title>\n<script src="https://telegram.org/js/telegram-web-app.js"></script>')
open(os.path.join(HERE, "static", "index.html"), "w", encoding="utf-8").write(html)
print("built static/index.html", len(html), "bytes")
