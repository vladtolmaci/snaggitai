import random, asyncio
from fastapi import FastAPI, Request, Response
app=FastAPI(); OBJ={}; N={"req":0,"fail":0}
@app.api_route("/storage/v1/{rest:path}", methods=["GET","POST","DELETE"])
async def h(rest:str, req:Request):
    N["req"]+=1
    if req.headers.get("authorization")!="Bearer KEY": return Response(status_code=403)
    if random.random()<0.15: N["fail"]+=1; return Response("cloudflare", status_code=random.choice([502,503]))
    await asyncio.sleep(random.uniform(.05,.2))
    if rest=="stats": return N
    if rest.startswith("object/sign/"):
        b=await req.json(); return [{"path":p,"signedURL":f"/object/sign/x/{p}?token=t" if p in OBJ else None,"error":None if p in OBJ else "not found"} for p in b["paths"]]
    if req.method=="POST" and rest.startswith("object/"):
        OBJ[rest.split("/",2)[2]]=await req.body(); return {"Key":rest}
    if req.method=="DELETE":
        b=await req.json(); [OBJ.pop(p,None) for p in b["prefixes"]]; return []
    if rest.startswith("object/authenticated/"):
        p=rest.split("/",3)[3]; return Response(OBJ.get(p,b""),status_code=200 if p in OBJ else 404)
    return Response(status_code=404)
