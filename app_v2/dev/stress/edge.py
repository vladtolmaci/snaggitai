import asyncio, httpx, json, sys
sys.argv=["x"]; exec(open("load.py").read().split("class Client")[0])
async def main():
  async with httpx.AsyncClient() as c:
    stranger=init(888777,"Random person")
    st=await call(c,stranger,"GET","/api/state?all=1","s")
    print("1) stranger sees inspections:",len(st["insp"]) if st else st, "| sample client:", st and next((i["meta"].get("client") for i in st["insp"] if i["meta"].get("client")),None))
    lead=init(5001,"Lead")
    r=await call(c,lead,"POST","/api/inspections","c",json={"meta":{"project":"T","unit":"1"},"zones":["A","B"]})
    d=await call(c,lead,"GET",f"/api/inspections/{r['id']}","g"); za,zb=[z["id"] for z in d["insp"]["zones"]]
    x=await call(c,stranger,"DELETE",f"/api/inspections/{r['id']}","del"); print("2) stranger deleted someone's inspection:",x)
    r=await call(c,lead,"POST","/api/inspections","c",json={"meta":{"project":"T","unit":"2"},"zones":["A","B"]})
    d=await call(c,lead,"GET",f"/api/inspections/{r['id']}","g"); za,zb=[z["id"] for z in d["insp"]["zones"]]
    # partner uploads into zone B while lead removes zone B (empty yet) in the arrange screen
    up=call(c,lead,"POST",f"/api/inspections/{r['id']}/photos","up_while_zone_removed",data={"zone_id":zb},files=[("files",("a.jpg",b"x"*1000,"image/jpeg"))]*6)
    rm=call(c,lead,"PATCH",f"/api/inspections/{r['id']}","rm",json={"zones":[{"id":za,"name":"A"}]})
    print("3) upload vs zone removal:",await asyncio.gather(up,rm))
    # delete inspection while photos are uploading
    r=await call(c,lead,"POST","/api/inspections","c",json={"meta":{"project":"T","unit":"3"},"zones":["A"]}); 
    d=await call(c,lead,"GET",f"/api/inspections/{r['id']}","g"); za=d["insp"]["zones"][0]["id"]
    up=call(c,lead,"POST",f"/api/inspections/{r['id']}/photos","up_while_deleted",data={"zone_id":za},files=[("files",("a.jpg",b"x"*1000,"image/jpeg"))]*6)
    async def dl(): await asyncio.sleep(.15); return await call(c,lead,"DELETE",f"/api/inspections/{r['id']}","del2")
    print("4) upload vs delete:",await asyncio.gather(up,dl()))
    # editing a legacy (old bot) inspection
    st=await call(c,lead,"GET","/api/state?all=1","s"); leg=next(i for i in st["insp"] if i["source"]!="app")
    d=await call(c,lead,"GET",f"/api/inspections/{leg['id']}","g"); it=d["defs"][0]["id"]
    print("5) patch legacy item:",await call(c,lead,"PATCH",f"/api/items/{it}","pl",json={"sev":"Minor","desc":"edited by app"}),
          "| reopen legacy:",await call(c,lead,"PATCH",f"/api/inspections/{leg['id']}","pl2",json={"status":"active"}))
    print("errors:",ERR)
asyncio.run(main())
