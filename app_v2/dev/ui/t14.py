import os
import json,time,hmac,hashlib,glob,re,sys
from urllib.parse import urlencode
from playwright.sync_api import sync_playwright
B='http://127.0.0.1:8811'
def init(uid,name):
    d={"auth_date":str(int(time.time())),"user":json.dumps({"id":uid,"first_name":name}),"query_id":"q"}
    s=hmac.new(b"WebAppData",b"123:TEST",hashlib.sha256).digest()
    d["hash"]=hmac.new(s,"\n".join(f"{k}={v}" for k,v in sorted(d.items())).encode(),hashlib.sha256).hexdigest(); return urlencode(d)
JPG=open(sorted(glob.glob(os.environ.get('TEST_PHOTOS','photos')+'/*.jpg'))[0],'rb').read()
ISSUES=[]
AUDIT='''(()=>{const out=[];const vis=e=>e&&e.offsetParent!==null;
 const roots=[document.getElementById('main'),document.querySelector('#sh.on #shb')].filter(Boolean);
 for(const r of roots){const t=r.innerText;const m=t.match(/\\b(undefined|NaN|null|Invalid Date)\\b|\\[object/g);if(m)out.push('bad text: '+[...new Set(m)].join(','));
  const cy=t.match(/[А-Яа-яЁё][А-Яа-яЁё ]+/g);if(cy)out.push('cyrillic: '+[...new Set(cy)].slice(0,4).join(' | '));
  r.querySelectorAll('*').forEach(e=>{if(!vis(e)||e.closest('.scroll'))return;const b=e.getBoundingClientRect();if(b.width&&b.right>innerWidth+1)out.push('off-screen →: '+e.tagName+'.'+e.className+' "'+(e.innerText||'').slice(0,30)+'" right='+Math.round(b.right));
   const cs=getComputedStyle(e);if(e.children.length===0&&e.innerText&&e.scrollWidth>e.clientWidth+2&&cs.overflow!=='visible'&&cs.textOverflow!=='ellipsis')out.push('clipped text: "'+e.innerText.slice(0,40)+'"')})}
 if(document.documentElement.scrollWidth>innerWidth+1)out.push('page horizontal scroll '+document.documentElement.scrollWidth);
 return [...new Set(out)].slice(0,12)})()'''
def run(dev,uid,name,tag):
  with sync_playwright() as p:
    b=p.chromium.launch(executable_path='/usr/bin/google-chrome')
    ctx=b.new_context(**(p.devices['iPhone 13'] if dev=='m' else {'viewport':{'width':1280,'height':860}}))
    pg=ctx.new_page();errs=[]
    pg.on('pageerror',lambda e:errs.append('JS '+str(e)[:150]))
    pg.on('response',lambda r:r.status>=400 and errs.append(f'HTTP {r.status} {r.request.method} {r.url[len(B):][:70]}'))
    tg="window.Telegram={WebApp:{initData:%s,ready(){},expand(){},isVersionAtLeast:()=>true,disableVerticalSwipes(){},HapticFeedback:{selectionChanged(){},notificationOccurred(){},impactOccurred(){}}}}"%json.dumps(init(uid,name))
    pg.route('https://telegram.org/**',lambda r,q:r.fulfill(body=tg,content_type='text/javascript'))
    pg.route('https://x/**',lambda r,q:r.fulfill(body=JPG,content_type='image/jpeg'))
    def chk(label,shot=None):
      pg.wait_for_timeout(500);a=pg.evaluate(AUDIT)
      for x in a: ISSUES.append(f'[{tag}] {label}: {x}')
      for x in errs: ISSUES.append(f'[{tag}] {label}: {x}')
      errs.clear()
      if shot: pg.screenshot(path=os.environ.get('SHOTS','shots')+f'/{tag}_{shot}.png',full_page=False)
    def go(h): pg.evaluate(f"location.hash='{h}'");pg.wait_for_timeout(700)
    pg.goto(B+'/');pg.wait_for_timeout(1500);chk('dashboard','dash')
    for r in ['inspections','reports','inspectors']: go(r);chk(r,r)
    go('inspections')
    for f in ['complete','stopped','desnag','old','all']:
      pg.locator(f'[data-f="{f}"]').first.click();pg.wait_for_timeout(300);chk('filter '+f)
    # legacy inspection
    pg.locator('[data-f="old"]').first.click();pg.wait_for_timeout(400)
    pg.screenshot(path=os.environ.get('SHOTS','shots')+'/'+tag+'_oldlist.png')
    lid=pg.locator('#main a.code').first.get_attribute('href')[1:]
    go(lid);pg.wait_for_timeout(1200);chk('legacy insp','legacy')
    for t in ['details','team','zones']: pg.locator(f'[data-tab="{t}"]').click();pg.wait_for_timeout(300);chk('legacy tab '+t)
    zz=pg.locator('[data-z]').first
    if zz.count(): zz.click();pg.wait_for_timeout(900);chk('legacy zone','legacyzone')
    # new inspection
    go('inspections');pg.locator('[data-px="nw"]' if dev=='m' else '#nw').first.click();pg.wait_for_timeout(700);chk('new insp sheet','new')
    pg.fill('#m_project','Audit Tower');pg.fill('#m_unit','A-1203');pg.locator('[data-t="Studio"]').click();pg.wait_for_timeout(600);chk('template studio')
    pg.locator('#msv').click();pg.wait_for_timeout(1800);chk('insp created','insp')
    pg.locator('#reo').click();pg.wait_for_timeout(600);chk('arrange','arrange')
    pg.locator('.ze .zn').first.click();pg.fill('.zin','Main entrance');pg.keyboard.press('Enter');pg.locator('#zsave').click();pg.wait_for_timeout(1500)
    names=pg.evaluate("[...document.querySelectorAll('[data-z] b')].map(x=>x.textContent)");
    if not names or names[0]!='Main entrance': ISSUES.append(f'[{tag}] rename not saved: {names[:2]}')
    for t in ['details','team','zones']: pg.locator(f'[data-tab="{t}"]').click();pg.wait_for_timeout(300);chk('tab '+t,'tab_'+t)
    pg.locator('[data-z]').first.click();pg.wait_for_timeout(800);chk('zone empty','zone')
    pg.set_input_files('#bulk2' if dev=='m' else '#bulk',sorted(glob.glob(os.environ.get('TEST_PHOTOS','photos')+'/*.jpg'))[:4]);pg.wait_for_timeout(6000);chk('zone uploaded','zone_up')
    pg.locator('.tile').first.click();pg.wait_for_timeout(900);chk('tile sheet','tile')
    for k,sv in enumerate(['Compliant','Critical','Minor','Medium']):
      pg.locator(f'[data-sv="{sv}"]').click();pg.wait_for_timeout(300)
      if sv!='Compliant': pg.fill('#tdesc',f'Defect {k}')
      chk('tile '+sv); pg.locator('#tsn').click();pg.wait_for_timeout(900)
    pg.wait_for_timeout(5500);chk('zone classified','zone_done')
    d=pg.evaluate("[...document.querySelectorAll('.tile')].map(t=>t.className.split(' ')[1])");
    if sorted(d)!=sorted(['Compliant','Critical','Minor','Medium']): ISSUES.append(f'[{tag}] tiles after classify: {d}')
    pg.locator('.back').first.click();pg.wait_for_timeout(800)
    zf=pg.evaluate("document.querySelector('.card h3 .mut')?.textContent");ISSUES.append(f'[{tag}] info zones-done label: {zf}')
    pg.locator('[data-px="fin"]' if dev=='m' else '#fin').first.click();pg.wait_for_timeout(900);chk('finish sheet','finish')
    btn=pg.locator('#shb .btn').first
    if btn.count(): btn.click();pg.wait_for_timeout(2500);chk('after finish','after_finish')
    go('dashboard');pg.wait_for_timeout(800);chk('dashboard after','dash2')
    # de-snag from the new one
    go('inspections');pg.locator('#ds').first.click() if dev!='m' else pg.evaluate("document.getElementById('ds').click()");pg.wait_for_timeout(500)
    pg.fill('#du','A-1203');pg.locator('#dg').click();pg.wait_for_timeout(1500);chk('desnag results','desnag')
    h=pg.locator('#dr [data-k]').first
    if h.count(): h.click();pg.wait_for_timeout(2500);chk('desnag created','desnag_insp')
    pg.locator('[data-z]').first.click();pg.wait_for_timeout(800)
    pg.set_input_files('#bulk2' if dev=='m' else '#bulk',sorted(glob.glob(os.environ.get('TEST_PHOTOS','photos')+'/*.jpg'))[:1]);pg.wait_for_timeout(4000)
    pg.locator('.tile').first.click();pg.wait_for_timeout(700);pg.locator('[data-sv="Compliant"]').click();pg.wait_for_timeout(300)
    ISSUES.append(f'[{tag}] info desnag compliant default: {pg.input_value("#tdesc")}');chk('desnag tile','desnag_tile')
    pg.locator('#tsn').click();pg.wait_for_timeout(600)
    b.close()
import os;os.makedirs(os.environ.get('SHOTS','shots'),exist_ok=True)
for a in [('m',1,'Boss','mob-manager'),('d',1,'Boss','desk-manager'),('m',1001,'Lead0','mob-inspector')]:
  try: run(*a)
  except Exception as e: ISSUES.append(f'[{a[3]}] STEP FAILED: {str(e).splitlines()[0][:160]}')
print('\n'.join(ISSUES))
