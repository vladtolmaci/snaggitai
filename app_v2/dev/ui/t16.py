exec(open('t10.py').read().split('with sync_playwright() as p:')[0])
def segments(v):
  segs=0;still=99
  for a,b in zip(v,v[1:]):
    if b!=a:
      if still>=3: segs+=1
      still=0
    else: still+=1
  return segs
with sync_playwright() as p:
  b=p.chromium.launch(executable_path='/usr/bin/google-chrome');ctx=b.new_context(**p.devices['iPhone 13']);pg=ctx.new_page()
  errs=[];pg.on('pageerror',lambda e:errs.append(str(e)))
  pg.route('**/api/**',handle);pg.route('https://telegram.org/**',lambda r,q:r.fulfill(body='',content_type='text/javascript'))
  pg.goto('http://localhost:8790/');pg.wait_for_timeout(1000)
  pg.tap('[data-px="nw"]');pg.wait_for_timeout(700)
  pg.locator('[data-t="2BR"]').scroll_into_view_if_needed();pg.tap('[data-t="2BR"]');pg.wait_for_timeout(100)
  # FIRST drag right after the list appears
  h=pg.locator('.ze .hdl').nth(0);bb=h.bounding_box();x,y=bb['x']+bb['width']/2,bb['y']+bb['height']/2
  pg.mouse.move(x,y);pg.mouse.down()
  for k in range(1,12): pg.mouse.move(x,y+k*12);pg.wait_for_timeout(16)
  st=pg.evaluate("[...document.querySelectorAll('.ze li')].slice(0,4).map(li=>getComputedStyle(li).transform)")
  print('first drag – row transforms:',['none' if t=='none' else 'moved' for t in st])
  pg.mouse.up();pg.wait_for_timeout(600)
  pg.fill('#m_project','Demo');pg.fill('#m_unit','5');pg.tap('#msv');pg.wait_for_timeout(1200)
  pg.locator('[data-z]').first.click();pg.wait_for_timeout(600);pg.set_input_files('#bulk2',sorted(glob.glob(os.environ.get('TEST_PHOTOS','photos')+'/*.jpg'))[:2]);pg.wait_for_timeout(3500)
  pg.tap('[data-px="nx"]');pg.wait_for_timeout(700)
  kb=pg.evaluate("Math.round(innerHeight*.43)")
  tv=pg.evaluate('''()=>new Promise(r=>{const out=[];const t0=performance.now();document.querySelector('[data-sv="Minor"]').click();out.push([0,Math.round(document.getElementById('shb').scrollTop)]);const f=()=>{out.push([Math.round(performance.now()-t0),Math.round(document.getElementById('shb').scrollTop)]);if(performance.now()-t0<1100)requestAnimationFrame(f);else r(out)};requestAnimationFrame(f)})''')
  v=[x[1] for x in tv];mv=[x for a,x in zip(tv,tv[1:]) if x[1]!=a[1]]
  print('scroll starts at',mv[0][0] if mv else None,'ms, ends at',mv[-1][0] if mv else None,'ms')
  print('severity tap → scroll motions:',segments(v),'| path',v[0],'→',v[-1])
  pos=pg.evaluate("(()=>{const t=document.getElementById('tdesc').getBoundingClientRect(),b=document.querySelector('#shb .sk').getBoundingClientRect();return {ta:[Math.round(t.top),Math.round(t.bottom)],bar:[Math.round(b.top),Math.round(b.bottom)],kbTop:innerHeight-%d,focused:document.activeElement.id}})()"%kb)
  pg.wait_for_timeout(500);print('dbg',pg.evaluate("(()=>{const b=document.getElementById('shb'),k=b.querySelector('.sk'),r=b.getBoundingClientRect(),q=k.getBoundingClientRect();return {shb:[Math.round(r.top),Math.round(r.bottom)],kb:b.style.getPropertyValue('--kb'),bar:[Math.round(q.top),Math.round(q.bottom)],skBottom:getComputedStyle(k).bottom,pad:getComputedStyle(b).paddingBottom,st:b.scrollTop,sh:b.scrollHeight,ch:b.clientHeight,ih:innerHeight}})()"))
  print('with iPhone keyboard (no resize):',pos,'| field above bar & keyboard:',pos['ta'][1]<=pos['bar'][0] and pos['bar'][1]<=pos['kbTop']+2)
  pg.keyboard.type('Scratch')
  fr=pg.evaluate('''()=>new Promise(r=>{const out=[];document.getElementById('tsc').click();const t0=performance.now();const f=()=>{const b=document.getElementById('shb');const k=b.querySelector('.sk');out.push([Math.round(new DOMMatrix(getComputedStyle(b).transform).m42),k?Math.round(k.getBoundingClientRect().bottom):0]);if(performance.now()-t0<440)requestAnimationFrame(f);else r(out)};f()})''')
  ys=[f[0] for f in fr];kb2=[f[1] for f in fr]
  print('close: sheet slide motions',segments(ys),'monotonic',all(b>=a for a,b in zip(ys,ys[1:])),'| save bar bottom path',kb2[0],'→',kb2[-1],'monotonic',all(b>=a for a,b in zip(kb2,kb2[1:])))
  pg.wait_for_timeout(900);print('saved:',pg.evaluate("[...document.querySelectorAll('.tile .tx')].map(x=>x.textContent)"))
  print('errors',errs);b.close()
srv.terminate()
