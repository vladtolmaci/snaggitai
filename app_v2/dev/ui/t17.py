exec(open('t10.py').read().split('with sync_playwright() as p:')[0])
def segments(v):
  segs=0;still=99
  for a,b in zip(v,v[1:]):
    if abs(b-a)>0:
      if still>=3: segs+=1
      still=0
    else: still+=1
  return segs
with sync_playwright() as p:
  b=p.chromium.launch(executable_path='/usr/bin/google-chrome');ctx=b.new_context(**p.devices['iPhone 13']);pg=ctx.new_page()
  errs=[];pg.on('pageerror',lambda e:errs.append(str(e)))
  pg.route('**/api/**',handle);pg.route('https://telegram.org/**',lambda r,q:r.fulfill(body='',content_type='text/javascript'))
  pg.goto('http://localhost:8790/');pg.wait_for_timeout(1000)
  pg.tap('[data-px="nw"]');pg.wait_for_timeout(600);pg.fill('#m_project','Demo');pg.fill('#m_unit','5');pg.tap('#msv');pg.wait_for_timeout(1200)
  pg.locator('[data-z]').first.click();pg.wait_for_timeout(600);pg.set_input_files('#bulk2',sorted(glob.glob(os.environ.get('TEST_PHOTOS','photos')+'/*.jpg'))[:3]);pg.wait_for_timeout(3500)
  H=pg.evaluate("innerHeight");KB=int(H*.42)
  for rnd,sev in enumerate(['Minor','Medium']):
    pg.tap('[data-px="nx"]') if rnd==0 else None;pg.wait_for_timeout(700)
    pg.evaluate('''()=>{window._tr=[];const t0=performance.now();const f=()=>{const t=document.getElementById('tdesc');if(!t)return;const r=t.getBoundingClientRect(),s=document.getElementById('shb').getBoundingClientRect();window._tr.push([Math.round(performance.now()-t0),Math.round(r.top),Math.round(document.getElementById('shb').scrollTop),Math.round(document.getElementById('shb').scrollHeight)]);if(performance.now()-t0<1500)requestAnimationFrame(f)};requestAnimationFrame(f)}''')
    pg.evaluate(f"document.querySelector('[data-sv=\"{sev}\"]').click()")
    pg.wait_for_timeout(450)
    pg.set_viewport_size({'width':390,'height':H-KB})   # Telegram iOS: view shrinks after the keyboard is up
    pg.wait_for_timeout(1200)
    tr=pg.evaluate("window._tr");ft=[x[1] for x in tr];st=[x[2] for x in tr]
    vis=pg.evaluate("(()=>{const t=document.getElementById('tdesc').getBoundingClientRect(),b=document.querySelector('#shb .sk').getBoundingClientRect();return {ta:[Math.round(t.top),Math.round(t.bottom)],bar:[Math.round(b.top),Math.round(b.bottom)],view:innerHeight}})()")
    ch=[(a[0],a[1],a[2]) for a,b0 in zip(tr[1:],tr) if a[1]!=b0[1] or a[2]!=b0[2]];print('first',tr[:4]);print('changes(t,field,sheetTop):',ch[:3],'...',ch[-3:])
    print(f'round {rnd+1} ({sev}): field motions={segments(ft)} sheet-top motions={segments(st)} | field {ft[0]}→{ft[-1]} | after resize',vis,'focused',pg.evaluate("document.activeElement.id"))
    pg.keyboard.type('Crack');pg.evaluate("document.getElementById('tsn').click()");pg.wait_for_timeout(300)
    pg.set_viewport_size({'width':390,'height':H});pg.wait_for_timeout(600)
  print('errors',errs);b.close()
srv.terminate()
