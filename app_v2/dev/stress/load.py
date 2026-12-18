import asyncio, hmac, hashlib, json, time, random, os, sys, statistics as stt
from urllib.parse import urlencode
import httpx
B="http://127.0.0.1:8811"; TOK=sys.argv[1] if len(sys.argv)>1 else "123:TEST"
N_TEAMS=int(os.environ.get("TEAMS",5)); N_SOLO=int(os.environ.get("SOLO",10)); PHOTOS=int(os.environ.get("PHOTOS",24)); ZPI=int(os.environ.get("ZPI",4))
FULL=os.urandom(250_000); TH=os.urandom(30_000)
def init(uid,name):
    d={"auth_date":str(int(time.time())),"user":json.dumps({"id":uid,"first_name":name}),"query_id":"q"}
    s=hmac.new(b"WebAppData",TOK.encode(),hashlib.sha256).digest()
    d["hash"]=hmac.new(s,"\n".join(f"{k}={v}" for k,v in sorted(d.items())).encode(),hashlib.sha256).hexdigest()
    return urlencode(d)
LAT={}; ERR=[]
async def call(c,h,m,url,label,**kw):
    t=time.perf_counter()
    try:
        r=await c.request(m,B+url,headers={"x-init-data":h},timeout=120,**kw)
        LAT.setdefault(label,[]).append(time.perf_counter()-t)
        if r.status_code>=400: ERR.append((label,r.status_code,r.text[:120])); return None
        return r.json()
    except Exception as e:
        LAT.setdefault(label,[]).append(time.perf_counter()-t); ERR.append((label,type(e).__name__,str(e)[:80])); return None
class Client:
    def __init__(s,c,uid,name): s.c=c; s.h=init(uid,name); s.insp=None; s.done=False; s.n=0; s.last_act=0
    async def poller(s):
        while not s.done:
            s.n+=1
            await call(s.c,s.h,"GET","/api/state"+("?all=1" if s.n%12==0 else ""),"state_all" if s.n%12==0 else "state")
            if s.insp: await call(s.c,s.h,"GET",f"/api/inspections/{s.insp}","get_insp")
            await asyncio.sleep(5)
    async def act(s):
        if time.time()-s.last_act>3 and s.insp:
            s.last_act=time.time(); await call(s.c,s.h,"POST","/api/activity","activity",json={"inspection_id":s.insp})
    async def work(s, zones):
        for z in zones:
            ids=[]
            for b in range(0,PHOTOS,6):
                files=[("files",(f"{k}.jpg",FULL,"image/jpeg")) for k in range(min(6,PHOTOS-b))]+[("thumbs",(f"t{k}.jpg",TH,"image/jpeg")) for k in range(min(6,PHOTOS-b))]
                r=await call(s.c,s.h,"POST",f"/api/inspections/{s.insp}/photos","photos_x6",data={"zone_id":z},files=files)
                if r: ids+=r["items"]
                await s.act()
            for i in ids:
                await asyncio.sleep(random.uniform(.3,1.2))
                sv=random.choice(["Critical","Medium","Minor","Minor","Compliant"])
                await call(s.c,s.h,"PATCH",f"/api/items/{i}","patch_item",json={"sev":sv,"desc":"Functional & compliant" if sv=="Compliant" else "Chipped tile"})
                await s.act()
async def team(c,k,size,mgr_ids):
    lead=Client(c,1000+k*10,f"Lead{k}")
    zones=[{"name":f"Zone {z}"} for z in range(1,ZPI*size+1)]
    r=await call(c,lead.h,"POST","/api/inspections","create",json={"meta":{"project":"Stress Tower","unit":str(500+k),"date":"2026-12-13"},"zones":zones,"tpl":"2BR"})
    if not r: return
    lead.insp=r["id"]; mem=[lead]
    for j in range(1,size):
        m=Client(c,1000+k*10+j,f"Mate{k}_{j}"); jr=await call(c,m.h,"POST","/api/join","join",json={"code":r["code"]}); m.insp=jr and jr["id"]; mem.append(m)
    d=await call(c,lead.h,"GET",f"/api/inspections/{lead.insp}","get_insp")
    zids=[z["id"] for z in d["insp"]["zones"]]
    polls=[asyncio.create_task(m.poller()) for m in mem]
    await asyncio.gather(*(m.work(zids[j::size]) for j,m in enumerate(mem)))
    # everyone in the team presses Build PDF at the same moment (duplicate-report race)
    await asyncio.gather(*(call(c,m.h,"POST",f"/api/inspections/{lead.insp}/report","report") for m in mem))
    await call(c,lead.h,"PATCH",f"/api/inspections/{lead.insp}","finish",json={"status":"complete"})
    for m in mem: m.done=True
    await asyncio.gather(*polls)
    return lead.insp
async def manager(c,stop):
    m=Client(c,1,"Boss")
    while not stop.is_set():
        await call(c,m.h,"GET","/api/state?all=1","mgr_state_all"); await call(c,m.h,"GET","/api/inspectors","mgr_inspectors"); await asyncio.sleep(5)
async def main():
    t0=time.time(); stop=asyncio.Event()
    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=400)) as c:
        mg=asyncio.create_task(manager(c,stop))
        ids=await asyncio.gather(*[team(c,k,2,None) for k in range(N_TEAMS)],*[team(c,100+k,1,None) for k in range(N_SOLO)])
        stop.set(); await mg
    dur=time.time()-t0
    print(f"inspectors={N_TEAMS*2+N_SOLO} inspections={len(ids)} duration={dur:.0f}s")
    print(f"{'endpoint':16}{'n':>6}{'p50':>8}{'p95':>8}{'max':>8}")
    for k,v in sorted(LAT.items()):
        v=sorted(v); print(f"{k:16}{len(v):6}{v[len(v)//2]*1000:7.0f}ms{v[int(len(v)*.95)]*1000:6.0f}ms{v[-1]*1000:6.0f}ms")
    print("errors:",len(ERR)); 
    from collections import Counter; print(Counter((e[0],e[1]) for e in ERR).most_common(10)); print(ERR[:5])
    json.dump(ids,open("/tmp/ids.json","w"))
asyncio.run(main())
