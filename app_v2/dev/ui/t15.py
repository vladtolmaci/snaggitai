exec(open('t10.py').read().split('with sync_playwright() as p:')[0])
SAMPLE='''([sel,ms])=>new Promise(r=>{const out=[];const t0=performance.now();const f=()=>{const e=document.querySelector(sel);out.push(e?Math.round(e.scrollTop):-1);if(performance.now()-t0<ms)requestAnimationFrame(f);else r(out)};f()})'''
def dirchanges(v):
  d=[b-a for a,b in zip(v,v[1:]) if b!=a];return sum(1 for a,b in zip(d,d[1:]) if (a>0)!=(b>0))
VIS='''(id)=>{const e=document.getElementById(id),r=e.getBoundingClientRect(),sc=document.querySelector('#sh.on #shb');const bar=sc&&sc.querySelector('.sk');const lim=bar?bar.getBoundingClientRect().top:innerHeight;return {top:Math.round(r.top),bottom:Math.round(r.bottom),limit:Math.round(lim),ok:r.top>=0&&r.bottom<=lim}}'''
with sync_playwright() as p:
  b=p.chromium.launch(executable_path='/usr/bin/google-chrome');ctx=b.new_context(**p.devices['iPhone 13']);pg=ctx.new_page()
  errs=[];pg.on('pageerror',lambda e:errs.append(str(e)))
  pg.route('**/api/**',handle);pg.route('https://telegram.org/**',lambda r,q:r.fulfill(body='',content_type='text/javascript'))
  pg.goto('http://localhost:8790/');pg.wait_for_timeout(1000)
  print('coarse pointer:',pg.evaluate("matchMedia('(pointer:coarse)').matches"))
  # dashboard search with "keyboard"
  pg.set_viewport_size({'width':390,'height':440})
  pg.tap('#q');pg.wait_for_timeout(700)
  print('dashboard search: kb class',pg.evaluate("document.documentElement.classList.contains('kb')"),'| tabs opacity',pg.evaluate("getComputedStyle(document.getElementById('tabs')).opacity"),'| field',pg.evaluate("(()=>{const r=document.getElementById('q').getBoundingClientRect();return [Math.round(r.top),Math.round(r.bottom)]})()"))
  pg.evaluate("document.activeElement.blur()");pg.wait_for_timeout(400);print('after blur kb:',pg.evaluate("document.documentElement.classList.contains('kb')"))
  pg.set_viewport_size({'width':390,'height':844})
  pg.tap('[data-px="nw"]');pg.wait_for_timeout(700)
  pg.set_viewport_size({'width':390,'height':440});pg.wait_for_timeout(300)
  pg.tap('#m_unit');pg.wait_for_timeout(50)
  seq=[];bad=[];jit=0
  for k in range(14):
    samples=pg.evaluate(SAMPLE,['#shb',700]) if k else None
    a=pg.evaluate("document.activeElement.id");seq.append(a)
    if samples: jit+=dirchanges(samples)
    v=pg.evaluate(VIS,a)
    if not v['ok']: bad.append((a,v))
    pg.keyboard.press('Enter');pg.wait_for_timeout(30)
  print('Enter sequence:',' → '.join(x.replace('m_','') for x in seq))
  print('fields hidden behind buttons/keyboard:',bad or 'none','| scroll direction reversals:',jit)
  pg.tap('#mcl');pg.wait_for_timeout(600)
  # de-snag sheet
  pg.set_viewport_size({'width':390,'height':844});pg.evaluate("location.hash='inspections'");pg.wait_for_timeout(500)
  pg.evaluate("document.getElementById('ds').click()");pg.wait_for_timeout(600);pg.set_viewport_size({'width':390,'height':440});pg.tap('#du');pg.wait_for_timeout(700)
  print('desnag field:',pg.evaluate(VIS,'du'))
  pg.tap('#dx');pg.wait_for_timeout(600);pg.set_viewport_size({'width':390,'height':844})
  # tile: close while typing
  pg.evaluate("location.hash='dashboard'");pg.tap('[data-px="nw"]');pg.wait_for_timeout(600);pg.fill('#m_project','Demo');pg.fill('#m_unit','5');pg.tap('#msv');pg.wait_for_timeout(1200)
  pg.locator('[data-z]').first.click();pg.wait_for_timeout(600);pg.set_input_files('#bulk2',sorted(glob.glob(os.environ.get('TEST_PHOTOS','photos')+'/*.jpg'))[:2]);pg.wait_for_timeout(3500)
  pg.tap('[data-px="nx"]');pg.wait_for_timeout(600);pg.tap('[data-sv="Minor"]');pg.wait_for_timeout(200)
  pg.set_viewport_size({'width':390,'height':440});pg.wait_for_timeout(500);print('desc field with keyboard:',pg.evaluate(VIS,'tdesc'))
  pg.keyboard.type('Scratch on door')
  frames=pg.evaluate('''()=>new Promise(r=>{const out=[];document.getElementById('tsc').click();const t0=performance.now();const f=()=>{const b=document.getElementById('shb'),s=document.getElementById('sh');out.push([Math.round(new DOMMatrix(getComputedStyle(b).transform).m42),Math.round(s.getBoundingClientRect().height)]);if(performance.now()-t0<600)requestAnimationFrame(f);else r(out)};f()})''')
  ys=[f[0] for f in frames];hs=set(f[1] for f in frames)
  print('frames',ys);print('close: sheet slide monotonic',all(b>=a for a,b in zip(ys,ys[1:])),'| sheet height changes during close:',len(hs)-1,'| frames',len(frames))
  pg.set_viewport_size({'width':390,'height':844});pg.wait_for_timeout(800)
  print('saved after close:',pg.evaluate("[...document.querySelectorAll('.tile .tx')].map(x=>x.textContent)"))
  print('errors',errs);b.close()
srv.terminate()
