import os
import json,time,hmac,hashlib,glob,urllib.request
from urllib.parse import urlencode
from playwright.sync_api import sync_playwright
B='http://127.0.0.1:8811'
def init(uid,name):
    d={"auth_date":str(int(time.time())),"user":json.dumps({"id":uid,"first_name":name}),"query_id":"q"}
    s=hmac.new(b"WebAppData",b"123:TEST",hashlib.sha256).digest()
    d["hash"]=hmac.new(s,"\n".join(f"{k}={v}" for k,v in sorted(d.items())).encode(),hashlib.sha256).hexdigest(); return urlencode(d)
JPG=open(sorted(glob.glob(os.environ.get('TEST_PHOTOS','photos')+'/*.jpg'))[0],'rb').read()
with sync_playwright() as p:
  b=p.chromium.launch(executable_path='/usr/bin/google-chrome');ctx=b.new_context(**p.devices['iPhone 13']);pg=ctx.new_page();errs=[]
  pg.on('pageerror',lambda e:errs.append(str(e)[:200]));pg.on('response',lambda r:r.status>=400 and errs.append(f'{r.status} {r.url[len(B):]}'))
  tg="window.Telegram={WebApp:{initData:%s,ready(){},expand(){},isVersionAtLeast:()=>true,disableVerticalSwipes(){},HapticFeedback:{selectionChanged(){},notificationOccurred(){},impactOccurred(){}}}}"%json.dumps(init(1001,'Lead0'))
  pg.route('https://telegram.org/**',lambda r,q:r.fulfill(body=tg,content_type='text/javascript'))
  pg.route('http://127.0.0.1:8899/**',lambda r,q:r.fulfill(body=JPG,content_type='image/jpeg'))
  pg.goto(B+'/');pg.wait_for_timeout(1500)
  pg.tap('[data-px="nw"]');pg.wait_for_timeout(600);pg.fill('#m_project','Progress Tower');pg.fill('#m_unit','P-5');pg.locator('[data-t="Studio"]').click();pg.tap('#msv');pg.wait_for_timeout(1500)
  pg.locator('[data-z]').first.click();pg.wait_for_timeout(700);pg.set_input_files('#bulk2',sorted(glob.glob(os.environ.get('TEST_PHOTOS','photos')+'/*.jpg'))[:12]);pg.wait_for_timeout(6000)
  pg.tap('[data-px="nx"]');pg.wait_for_timeout(500)
  for k in range(12):
    pg.evaluate("document.querySelector('[data-sv=\"Compliant\"]').click()");pg.wait_for_timeout(120);pg.evaluate("document.getElementById('tsn').click()");pg.wait_for_timeout(250)
  pg.wait_for_timeout(1500);pg.locator('.back').first.click();pg.wait_for_timeout(1200)
  pg.evaluate("document.querySelector('[data-px=\"fin\"]').click()");pg.wait_for_timeout(700)
  pg.evaluate("document.querySelector('#shb .btn').click()");pg.wait_for_timeout(2500)
  pg.screenshot(path='p1.png')
  print('sheet open:',pg.evaluate("!!document.getElementById('rsh')"),'| head',pg.evaluate("document.querySelector('#rsh h3')?.textContent"))
  for t in range(10):
    pg.wait_for_timeout(2500)
    print(t,pg.evaluate("(()=>{const r=document.querySelector('#rsh');return r?[r.querySelector('h3').textContent,r.querySelector('.rpc').textContent,r.querySelector('.rstep.now b')?.textContent||'-']:null})()"),'pill:',pg.evaluate("document.querySelector('#rpill b')?.textContent+' | '+document.querySelector('#rpill small')?.textContent"))
    if t==3: pg.screenshot(path='p2.png');pg.evaluate("document.getElementById('rsx').click()");pg.wait_for_timeout(700);pg.screenshot(path='p3.png')
  pg.screenshot(path='p4.png')
  print('DBG',pg.evaluate("(()=>{const p=document.getElementById('rpill');const m=[...document.querySelectorAll('.mbar')].map(x=>[getComputedStyle(x).display,JSON.stringify(x.getBoundingClientRect())]);return {html:document.documentElement.className,pill:p&&[p.className,p.style.bottom,JSON.stringify(p.getBoundingClientRect()),getComputedStyle(p).opacity,getComputedStyle(p).zIndex],m}})()"))
  print('fin button:',pg.evaluate("[...document.querySelectorAll('#fin,#rep,[data-px=fin],[data-px=rep]')].map(b=>b.textContent)"))
  print('errors',errs[:6]);b.close()
st=json.load(urllib.request.urlopen(B+'/__stats'))
print('telegram msgs:',st['nmsgs'],'docs sent:',st['sent'])
for m in st['msgs'][-3:]: print(m[0],m[1],'\n'+m[2])
