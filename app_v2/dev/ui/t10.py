import os
import subprocess,time,json,glob,uuid,re
from playwright.sync_api import sync_playwright
srv=subprocess.Popen(['python3','-m','http.server','8790'],cwd=os.path.join(os.path.dirname(os.path.abspath(__file__)),'../../static'),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(1)
DB={'insp':{'leg1':{'id':'leg1','code':'R61A0H','status':'complete','kind':'snag','parent':None,'source':'legacy_main','meta':{'project':'Creek Vista Heights','unit':'A1605','date':'11.12.2026'},'zones':[{'id':'zz1','name':'Kitchen'}],'members':['Evan'],'created':1,'updated':2,'doneAt':2}},'defs':{}}
def stats(i):
  ds=[d for d in DB['defs'].values() if d['insp']==i['id']]
  c={s:sum(1 for d in ds if d['sev']==s) for s in ['Critical','Medium','Minor','Compliant']}
  return {**i,'n':c['Critical']+c['Medium']+c['Minor'],'c':c,'u':sum(1 for d in ds if d['sev']==''),'zf':0,'ph':len(ds)}
def handle(route,req):
  u=req.url.split('8790')[1];m=req.method
  if u.startswith('/api/state'):return route.fulfill(json={'me':{'name':'Vlad','role':'manager'},'insp':[stats(i) for i in DB['insp'].values()],'time':[],'now':0})
  if u=='/api/inspections' and m=='POST':
    b=json.loads(req.post_data);iid=uuid.uuid4().hex;DB['insp'][iid]={'id':iid,'code':'ABC123','status':'active','kind':b.get('kind','snag'),'parent':b.get('parent'),'meta':b['meta'],'zones':[{'id':uuid.uuid4().hex,'name':n} for n in b['zones']],'members':['Vlad'],'created':1,'updated':int(time.time()*1000),'doneAt':None}
    return route.fulfill(json={'id':iid,'code':'ABC123'})
  mm=re.match(r'/api/inspections/(\w+)/photos',u)
  if mm:
    iid=mm.group(1);n=req.post_data_buffer.count(b'filename=');z=re.search(rb'name="zone_id"\r\n\r\n(\w+)',req.post_data_buffer).group(1).decode()
    ids=[]
    for k in range(n):
      d=uuid.uuid4().hex;DB['defs'][d]={'id':d,'insp':iid,'zone':z,'sev':'','desc':'','photos':[{'d':'tpl/logo.png'}],'by':'Vlad','ts':time.time()*1000+k};ids.append(d)
    return route.fulfill(json={'items':ids})
  mm=re.match(r'/api/inspections/(\w+)/report',u)
  if mm:return route.fulfill(json={'queued':True,'position':1})
  mm=re.match(r'/api/inspections/(\w+)$',u)
  if mm and m=='GET':
    i=DB['insp'][mm.group(1)];return route.fulfill(json={'insp':stats(i),'defs':[d for d in DB['defs'].values() if d['insp']==i['id']],'time':[]})
  if mm and m=='PATCH':
    b=json.loads(req.post_data);i=DB['insp'][mm.group(1)]
    if 'status' in b:i['status']=b['status']
    return route.fulfill(json={'ok':True})
  mm=re.match(r'/api/items/(\w+)',u)
  if mm and m=='PATCH':b=json.loads(req.post_data);DB['defs'][mm.group(1)].update(sev=b['sev'],desc=b['desc']);return route.fulfill(json={'ok':True})
  if u.startswith('/api/activity'):return route.fulfill(json={'ok':True})
  if u.startswith('/api/desnag'):return route.fulfill(json={'hits':[{'code':'R61A0H','src':'mirror','meta':{'unit':'A1605','project':'Creek Vista Heights','type':'Apartment'},'zones':['Entrance','Kitchen'],'date':'2026-12-11','status':'complete'}]})
  route.fulfill(status=404,json={'detail':'nope '+u})
with sync_playwright() as p:
  b=p.chromium.launch(executable_path='/usr/bin/google-chrome');ctx=b.new_context(**p.devices['iPhone 13']);pg=ctx.new_page()
  errs=[];pg.on('pageerror',lambda e:errs.append(str(e)))
  pg.route('**/api/**',handle);pg.route('https://telegram.org/**',lambda r,q:r.fulfill(body='',content_type='text/javascript'))
  pg.goto('http://localhost:8790/');pg.wait_for_timeout(1200);pg.screenshot(path='w1.png')
  pg.tap('[data-px="nw"]');pg.wait_for_timeout(300);pg.fill('#m_project','Demo');pg.fill('#m_unit','506');pg.tap('#msv');pg.wait_for_timeout(1200)
  print('hash',pg.evaluate('location.hash'))
  zid=pg.evaluate("Object.values(S.insp)[0].zones[0].id") if False else None
  pg.locator('[data-z]').first.click();pg.wait_for_timeout(800)
  pg.set_input_files('#bulk2',sorted(glob.glob(os.environ.get('TEST_PHOTOS','photos')+'/*.jpg'))[:6]);pg.wait_for_timeout(5000)
  print('tiles',pg.locator('.tile').count())
  pg.tap('[data-px="nx"]');pg.wait_for_timeout(300);pg.tap('[data-sv="Minor"]');pg.fill('#tdesc','Scratch');pg.tap('#tsn');pg.wait_for_timeout(800)
  pg.screenshot(path='w2.png')
  print('errors',errs);b.close()
srv.terminate()
