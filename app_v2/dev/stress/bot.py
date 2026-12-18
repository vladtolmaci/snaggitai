# stand-in for the production bot module: same function names, fake network with realistic latency
import asyncio, time, random, os
def clean_unicode(s): return str(s).replace("\x00","")
def trunc(s, n): s=str(s or ""); return s if len(s)<=n else s[:n-1]+"…"
STATS={"upload":0,"download":0,"signed":0,"remove":0}
class _B:
    def upload(self,p,raw,o): time.sleep(random.uniform(.12,.35)); STATS["upload"]+=1
    def download(self,p): time.sleep(.08); STATS["download"]+=1; return b"\xff\xd8"+b"0"*1000
    def create_signed_urls(self,ps,exp): time.sleep(.1); STATS["signed"]+=1; return [{"path":p,"signedURL":"https://x/"+p} for p in ps]
    def remove(self,ps): time.sleep(.1); STATS["remove"]+=1
class _S:
    def from_(self,b): return _B()
class _SB: storage=_S()
def _sb(): return _SB()
async def generate_ai_texts(meta, zones): await asyncio.sleep(8); return {}
async def _build_pdf(meta, zones, counts, total, ai):
    p=f"/tmp/stress_{time.time()}.pdf"; await asyncio.sleep(10); open(p,"wb").write(b"%PDF"+b"0"*2000); return p
def split_pdf_by_size(p, max_bytes): return [p]
def upload_pdf_to_storage(p, iid, unit): time.sleep(3); return "https://x/report.pdf"   # sync like the real one
