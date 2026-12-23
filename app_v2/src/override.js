// ================= API layer: Telegram Mini App + Snaggit server =================
const TG=window.Telegram&&window.Telegram.WebApp;if(TG){try{TG.ready();TG.expand();if(TG.isVersionAtLeast&&TG.isVersionAtLeast('7.7'))TG.disableVerticalSwipes()}catch(e){}}
// keyboard: the sheet does not resize. Its Save bar rises with the keyboard and the field scrolls above it in ONE motion,
// using the keyboard height measured last time (first guess on iPhone ~43% of the screen; Android resizes the page itself).
{const vv=window.visualViewport,H=document.documentElement,touch=matchMedia('(pointer:coarse)').matches;
 const typing=e=>e&&e.matches&&e.matches('input:not([type=file]):not([type=checkbox]),textarea,select');
 // full height = the web view without keyboard (Telegram on iPhone shrinks the view AFTER the keyboard is up)
 window._fullH=innerHeight;const setFull=()=>{window._fullH=innerHeight;H.style.setProperty('--fullH',innerHeight+'px')};setFull();
 let kbH=+(ls.get('kbH')||0)||Math.round(innerHeight*.42),t=0,tOut=0,tFull=0;
 addEventListener('resize',()=>{clearTimeout(tFull);tFull=setTimeout(()=>{if(!typing(document.activeElement)&&!H.classList.contains('kb'))setFull()},350)});
 const box=()=>document.getElementById('shb');const inSheet=e=>!!(e&&e.closest&&e.closest('#shb'));
 const setKb=v=>{const b=box();if(!b)return;if(v>0&&!b.style.height)b.style.height=b.getBoundingClientRect().height+'px';if(v<=0)b.style.height='';b.style.setProperty('--kb',Math.max(0,v)+'px')};  // lock the sheet height so the keyboard room never makes the sheet grow
 const measure=()=>vv?Math.max(0,Math.round(window._fullH-(vv.offsetTop+vv.height))):0;  // works whether the view shrinks or the keyboard overlays
 if(touch){
  document.addEventListener('focusin',e=>{let x=e.target;if(!typing(x))return;if(x.id==='kbproxy'&&window._kbTarget)x=window._kbTarget;clearTimeout(tOut);H.classList.add('kb');
   if(inSheet(x)&&x.type!=='date'){const m=measure();const k=m>80?m:kbH;setKb(k);reveal(x,true,k)}else reveal(x)});
  document.addEventListener('focusout',e=>{if(!typing(e.target))return;clearTimeout(tOut);tOut=setTimeout(()=>{if(!typing(document.activeElement)){H.classList.remove('kb');setKb(0)}},120)});
  if(vv)vv.addEventListener('resize',()=>{clearTimeout(t);t=setTimeout(()=>{let a=document.activeElement;if(!typing(a))return;if(a.id==='kbproxy'&&window._kbTarget)a=window._kbTarget;const m=measure();
   if(inSheet(a)&&m>80){if(Math.abs(m-kbH)>6){kbH=m;ls.set('kbH',String(m));setKb(m);reveal(a,true,m)}}else if(!inSheet(a))reveal(a,true)},120)})}
 else document.addEventListener('focusin',e=>{if(typing(e.target))reveal(e.target)})}
const INIT=TG?TG.initData:'';
async function api(path,opt={}){const h={'x-init-data':INIT};if(opt.body&&!(opt.body instanceof FormData))h['content-type']='application/json';
 const r=await fetch(path,{...opt,headers:h});if(!r.ok){let m='Error '+r.status;try{const j=await r.json();m=j.detail||m}catch(e){}throw new Error(m)}return r.json()}
const J=(m,b)=>({method:m,body:JSON.stringify(b)});
const keyT=l=>{const o={};l.forEach(t=>{const id=t.insp+'-'+hname(t.name);o[id]={...t,id}});return o};
let _sigS='',_sigI='';
async function refreshState(full){const s=await api('/api/state'+(full?'?all=1':''));const sig=JSON.stringify(s.insp)+JSON.stringify(s.time)+JSON.stringify(s.pending||[]);const changed=full||sig!==_sigS;_sigS=sig;if(!changed)return false;st.me=s.me.name;st.role=s.me.role;st.pending=s.pending||[];const keep=S.insp;S.insp={};if(!full)Object.values(keep).forEach(i=>{if(i.source&&i.source!=='app')S.insp[i.id]=i});s.insp.forEach(i=>{if(i.rep)i.rep._at=Date.now();S.insp[i.id]=i});S.time={...S.time,...keyT(s.time)};st.ready=true;return true}
async function refreshInsp(id,force){const s=await api('/api/inspections/'+id);const sig=id+JSON.stringify(s);if(!force&&sig===_sigI)return false;_sigI=sig;if(s.insp.rep)s.insp.rep._at=Date.now();S.insp[id]=s.insp;for(const k in S.def)if(S.def[k].insp===id)delete S.def[k];s.defs.forEach(d=>{const loc=S.def[d.id];S.def[d.id]=d});S.time={...S.time,...keyT(s.time)};return true}
function saveLocal(){}
function watchDefs(id){if(watching===id)return;watching=id;refreshInsp(id).then(render).catch(e=>toast(e.message))}
async function put(col,o){
 if(col==='def'){const isNew=!S.def[o.id];S.def[o.id]=o;render();
  try{if(isNew){const r=await api(`/api/inspections/${o.insp}/items`,J('POST',{id:o.id,zone_id:o.zone}));if(r.id!==o.id){delete S.def[o.id];o.id=r.id;S.def[o.id]=o}}if(SEV.includes(o.sev))await api('/api/items/'+o.id,J('PATCH',{sev:o.sev,desc:o.desc||''}))}catch(e){toast('Not saved: '+e.message)}return}
 if(col==='insp'){const r=await api('/api/inspections',J('POST',{meta:o.meta,zones:o.zones.map(z=>z.name),tpl:o.tpl,kind:o.kind,parent:o.parent}));o.id=r.id;o.code=r.code;await refreshState().catch(()=>{});watching=null;return}}
async function del(col,id){if(col==='def'){delete S.def[id];render();try{await api('/api/items/'+id,{method:'DELETE'})}catch(e){toast('Not deleted: '+e.message)}}}
async function touch(insp,keys=[]){if(!keys.length){render();return}const b={};for(const k of keys){if(k==='meta')b.meta=insp.meta;if(k==='status')b.status=insp.status;if(k==='zones')b.zones=insp.zones.map(z=>({id:z.id,name:z.name}))}
 try{if(keys.includes('members'))await api('/api/join',J('POST',{code:insp.code}));if(Object.keys(b).length)await api('/api/inspections/'+insp.id,J('PATCH',b))}catch(e){toast(e.message)}
 try{await refreshInsp(insp.id,true);await refreshState(true)}catch(e){}render()}
const lastTick={};
function tick(i){if(!i||i.status!=='active')return;const now=Date.now();if(now-(lastTick[i.id]||0)<3000)return;lastTick[i.id]=now;api('/api/activity',J('POST',{inspection_id:i.id})).catch(()=>{})}
async function bulkAdd(i,z,files){files=[...files].filter(f=>/^image\//.test(f.type)||/\.(jpe?g|png|heic|webp)$/i.test(f.name));if(!files.length)return;
 const up=$('#up');let ok=0,bad=0;const batch=6;
 for(let k=0;k<files.length;k+=batch){if(up)up.innerHTML=`<p class="note">Uploading ${Math.min(k+batch,files.length)} of ${files.length}…</p><div class="prog"><i style="width:${Math.round(k/files.length*100)}%"></i></div>`;
  const fd=new FormData();fd.append('zone_id',z.id);
  const pre=await Promise.all(files.slice(k,k+batch).map(async f=>{tick(i);try{const [p,t]=await Promise.all([compress(f,1600,.85),compress(f,360,.7)]);return [await (await fetch(p.d)).blob(),await (await fetch(t.d)).blob()]}catch(e){toast('Skipped '+f.name);return null}}));
  pre.filter(Boolean).forEach(([b,t])=>{fd.append('files',b,'p.jpg');fd.append('thumbs',t,'t.jpg')});
  try{const r=await api(`/api/inspections/${i.id}/photos`,{method:'POST',body:fd});ok+=r.items.length;bad+=r.failed||0}catch(e){toast('Upload failed: '+e.message);if(/removed/.test(e.message))break}}
 if(up)up.innerHTML='';await refreshInsp(i.id,true).catch(()=>{});render();toast(`${ok} photo${ok===1?'':'s'} added`+(bad?` · ${bad} failed, add them again`:' · tap a tile to set its status'))}
async function deleteInsp(i){const n=defsOf(i.id).length;
 if(!await ask('Delete this inspection?',`${i.meta.project} · ${i.meta.unit} (${i.code}) will be removed with ${n} item${n===1?'':'s'}, their photos and timing. This cannot be undone.`,'Delete inspection',true))return;
 try{await api('/api/inspections/'+i.id,{method:'DELETE'});delete S.insp[i.id];location.hash='inspections';await refreshState();render();toast('Inspection deleted')}catch(e){toast(e.message)}}
async function report(i){if(i.rep&&(i.rep.state==='queued'||i.rep.state==='running')){repSheet(i.id);return}
 try{const r=await api(`/api/inspections/${i.id}/report`,{method:'POST'});if(r.rep){i.rep={...r.rep,_at:Date.now()}}updatePill();repSheet(i.id);
 if(TG&&TG.HapticFeedback)TG.HapticFeedback.notificationOccurred('success')}catch(e){toast('Report failed: '+e.message)}}
function desnagSheet(){sheet(`<h3>De-snagging</h3><p class="mut">Enter the unit number, optionally with the building: <b>506</b> or <b>506 golf</b>. Searches this app and both old bots. Details and zones are copied with today's date, without defects.</p><form class="inl" id="dsf"><input id="du" autocomplete="off" placeholder="506 or 506 golf"><button class="btn" id="dg">Find</button></form><div id="dr"></div><div class="row"><button class="btn3" id="dx">Cancel</button></div>`);$('#dx').onclick=close;
 const lab={app:'This app',main:'Old bot · main',mirror:'Old bot · mirror'};
 const run=async()=>{const q=clean($('#du').value,40);if(!q)return;$('#dr').innerHTML='<p class="mut sm">Searching…</p>';let hit=[];
  try{const r=await api('/api/desnag?unit='+encodeURIComponent(q));hit=r.hits;if(hit.length>1)toast(`${hit.length} buildings have unit ${r.unit} — pick the right one`)}catch(e){$('#dr').innerHTML=`<p class="mut">${esc(e.message)}</p>`;return}
  $('#dr').innerHTML=hit.length?`<div class="ilist" style="margin:10px 0">${hit.map((x,k)=>`<button class="it" data-k="${k}"><span class="code">${esc(x.code)}</span><span><span class="t">${esc(x.meta.project||'—')} · ${esc(x.meta.unit||'')}</span><br><span class="s">${esc(x.meta.client||'—')} · last ${esc(fD(x.date))} · ${x.zones.length} zones${x.count>1?` · ${x.count} inspections`:''}</span></span><span class="pill ${x.src==='app'?'p-gr':'p-lv'}">${lab[x.src]}</span></button>`).join('')}</div>`:'<p class="mut">Nothing found in this app or the old bots.</p>';
  $('#dr').querySelectorAll('[data-k]').forEach(b=>b.onclick=async()=>{const x=hit[+b.dataset.k];const m={...x.meta};if(m.type&&!m.ptype){m.ptype=m.type;delete m.type}
   const o={meta:{...m,date:isoToday(),inspector:st.me,reason:'De-snagging'},zones:x.zones.map(n=>({id:uid(),name:n})),kind:'desnag',parent:x.code};
   close();try{await put('insp',o);openInsp(o.id);toast('De-snagging created from '+x.code+(x.src==='app'?'':' ('+lab[x.src]+')'))}catch(e){toast(e.message)}})};
 $('#dsf').onsubmit=e=>{e.preventDefault();run()}}

// manager: people waiting for access
const _render=render;
render=function(){_render();try{updatePill()}catch(e){}if(st.role!=='manager'||!st.pending||!st.pending.length||st.route!=='dashboard')return;const m=$('#main');if(!m)return;const old=$('#pend');if(old)old.remove();
 const d=document.createElement('div');d.className='card';d.id='pend';d.style.marginBottom='14px';
 d.innerHTML=`<h3>Waiting for access (${st.pending.length})</h3><p class="mut sm">They opened the bot but can't see any data until you approve them.</p>`+st.pending.map(p=>`<div class="row" style="justify-content:space-between;align-items:center;margin-top:8px"><b>${esc(p.name)}</b><span><button class="btn2" data-ap="${p.id}" data-ok="0">Decline</button> <button class="btn" data-ap="${p.id}" data-ok="1">Approve</button></span></div>`).join('');
 m.prepend(d);d.querySelectorAll('[data-ap]').forEach(b=>b.onclick=async()=>{try{await api(`/api/inspectors/${b.dataset.ap}/approve`,J('POST',{ok:b.dataset.ok==='1'}));st.pending=st.pending.filter(p=>p.id!==b.dataset.ap);toast(b.dataset.ok==='1'?'Approved':'Declined');const pc=$('#pend');if(pc)pc.remove();render()}catch(e){toast(e.message)}})};

// ================= report progress: floating pill + live sheet =================
const STG=['In queue','Preparing photos','Writing summary (AI)','Building PDF','Sending to team'];
const live=r=>!!r&&(r.state==='queued'||r.state==='running');
const fresh=r=>!!r&&!live(r)&&r.ended&&Date.now()-r.ended<120000;
const leftOf=r=>Math.max(0,Math.round((r.eta||0)-(Date.now()-(r._at||Date.now()))/1000));
const minsTxt=r=>{const s=leftOf(r);return s<60?'less than a minute':`about ${Math.round(s/60)} min`};
function pillTarget(){if((st.route==='insp'||st.route==='zone')&&S.insp[st.arg]){const i=S.insp[st.arg];if(live(i.rep)||fresh(i.rep))return i}
 return Object.values(S.insp).filter(i=>live(i.rep)||(fresh(i.rep)&&i.rep.state==='done')).sort((a,b)=>b.rep.started-a.rep.started)[0]}
function pillEl(){let p=document.getElementById('rpill');if(p)return p;p=document.createElement('button');p.id='rpill';p.type='button';
 p.innerHTML='<span class="rring"><svg viewBox="0 0 24 24" aria-hidden="true"><circle class="bg" cx="12" cy="12" r="9"/><circle class="fg" cx="12" cy="12" r="9"/><circle class="dot" cx="12" cy="3" r="1.4"/></svg><svg class="chk" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg><svg class="bad" viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg></span><span class="rtx"><b></b><small></small></span><span class="rpct"></span>';
 document.body.appendChild(p);return p}
function updatePill(){const i=pillTarget(),p=pillEl();
 if(!i){p.classList.remove('on');return}
 const r=i.rep,done=r.state==='done',bad=r.state==='failed',pct=done?100:(r.pct||0);
 p.classList.toggle('done',done);p.classList.toggle('bad',bad);
 p.querySelector('.fg').style.strokeDashoffset=(56.55*(1-pct/100)).toFixed(2);
 p.querySelector('b').textContent=done?'PDF sent':bad?'PDF failed — tap to retry':r.state==='queued'?'PDF in queue':'Building PDF';
 const sub=done?`Sent to ${r.to||'the team'} ${r.to===1?'person':'people'} · ${i.meta.project||''} ${i.meta.unit||''}`:bad?'Your data is safe':(r.k===1&&r.total?`Preparing photos ${r.n}/${r.total}`:STG[r.k]||'')+` · ${minsTxt(r)}`;
 p.querySelector('small').textContent=sub;p.querySelector('.rpct').textContent=done||bad?'':pct+'%';
 const vis=x=>x&&getComputedStyle(x).display!=='none'&&x.getBoundingClientRect().height>0;const mb=[...document.querySelectorAll('.mbar')].find(vis);const tabs=document.getElementById('tabs');
 let bottom=20;const mt=mb&&mb.getBoundingClientRect().top;if(mb&&mt>0&&mt<innerHeight)bottom=innerHeight-mt+8;else if(vis(tabs))bottom=tabs.getBoundingClientRect().height+10;
 p.style.bottom=bottom+'px';p.onclick=()=>bad?report(i):repSheet(i.id);
 if(!p.classList.contains('on')){void p.offsetWidth;p.classList.add('on')}
 // lock Build PDF / Finish while a build runs
 if(live(r)&&(st.route==='insp')&&st.arg===i.id)document.querySelectorAll('#fin,#rep,[data-px="fin"],[data-px="rep"]').forEach(b=>{b.disabled=false;b.classList.add('busy');b.textContent=`Building… ${pct}%`;b.onclick=e=>{e.stopPropagation();repSheet(i.id)}})}
let repOpen=null;
function repSheet(id){repOpen=id;sheet('<div id="rsh"></div>');fillRepSheet(true)}
function fillRepSheet(first){const box=document.getElementById('rsh');if(!box||!repOpen){repOpen=box?repOpen:null;return}const i=S.insp[repOpen];if(!i||!i.rep)return;const r=i.rep;
 const done=r.state==='done',bad=r.state==='failed',pct=done?100:(r.pct||0);const k=done?5:r.k||0;
 const steps=STG.map((n,j)=>{const isDone=j<k,isNow=j===k&&!bad,label=j===1&&r.total?`Preparing photos`:n,det=j===1&&r.total?`${j<k?r.total:r.n} / ${r.total} photos`:(j===4?(isDone?`Delivered to ${r.to} ${r.to===1?'person':'people'}`:'Everyone on this unit + manager'):j===2?'Overview text for every zone':j===3?'Branded Snaggit report':'Next in line');
  return `<div class="rstep ${isDone?'ok':isNow?'now':'next'}"><span class="ri">${isDone?'<i class="rok"><svg viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg></i>':isNow?'<svg class="rsp" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9.5"/><path d="M12 2.5a9.5 9.5 0 0 1 9.5 9.5"/></svg>':'<i class="rdot"></i>'}</span><span class="rl"><b>${label}</b><small>${det}</small></span></div>`}).join('');
 const head=done?'Report sent':bad?'PDF failed':'Building report';
 const eta=done?`${esc(i.meta.project||'')} ${esc(i.meta.unit||'')} · sent to everyone on this unit${r.size?` · ${(r.size/1048576).toFixed(1)} MB`:''}`:bad?esc(r.error||'Something went wrong. Your data is safe.'):`${esc(i.meta.project||'')} ${esc(i.meta.unit||'')} · started by ${esc(r.by||'')} · ${minsTxt(r)} left`;
 const html=`<div class="rhd"><h3>${head}</h3><b class="rpc">${done||bad?'':pct+'%'}</b></div><p class="mut sm" style="margin:2px 0 0">${eta}</p>
 <div class="rbar"><i style="width:${pct}%">${live(r)?'<s></s>':''}</i></div><div class="rsteps">${steps}</div>
 <div class="row sk">${done?'<button class="btn" id="rsx" style="min-height:52px">Done</button>':bad?'<button class="btn" id="rsr" style="min-height:52px">Try again</button><button class="btn3" id="rsx">Close</button>':'<button class="btn3" id="rsx" style="min-height:52px;flex:1">Close · it keeps going</button>'}</div>`;
 if(first||box.dataset.k!==r.state+k){box.innerHTML=html;box.dataset.k=r.state+k;const c=box.querySelector('#rsx');if(c)c.onclick=()=>{repOpen=null;close()};const t=box.querySelector('#rsr');if(t)t.onclick=()=>{repOpen=null;close();report(i)}}
 else{box.querySelector('.rpc').textContent=done||bad?'':pct+'%';box.querySelector('.rbar i').style.width=pct+'%';box.querySelector('p.mut').innerHTML=eta;const now=box.querySelector('.rstep.now small');if(now&&k===1)now.textContent=`${r.n} / ${r.total} photos`}}
setInterval(()=>{if(document.hidden)return;
 // a focused field that gets removed (Save & next, closing a sheet) fires no focusout: clear the typing state here
 const H=document.documentElement,ae=document.activeElement;if(H.classList.contains('kb')&&!(ae&&ae.matches&&ae.matches('input:not([type=file]):not([type=checkbox]),textarea,select')))H.classList.remove('kb');
 updatePill();if(repOpen)fillRepSheet()},1000);

// ================= new inspection: start from a CRM visit =================
// "New inspection" first offers the CRM visits around today (yesterday … next week): one tap fills client, project, unit,
// type and the zone template. "Start empty" keeps the old way.
async function crmStartSheet(){
 sheet(`<h3>New inspection</h3><p class="mut sm">Loading visits from the CRM…</p>`);
 let v=[];try{v=(await api('/api/crm/visits')).visits}catch(e){}
 if(!v.length){metaSheet();return}
 const td=new Date().toISOString().slice(0,10),lbl=d=>d===td?'Today':fD(d);
 const groups={};v.forEach((x,k)=>{(groups[x.date]=groups[x.date]||[]).push([x,k])});
 sheet(`<h3>New inspection</h3><p class="mut">Pick the visit from the CRM: client, project, unit and type are filled in for you.</p>
  ${Object.entries(groups).map(([d,xs])=>`<h4>${esc(lbl(d))}</h4><div class="ilist" style="margin:6px 0 12px">${xs.map(([x,k])=>`<button class="it" data-v="${k}"><span class="code">${esc(x.time||'—')}</span><span><span class="t">${esc(x.title||'—')}</span><br><span class="s">${esc([x.client,x.ptype,x.package].filter(Boolean).join(' · '))}</span></span><span class="pill ${x.running?'p-gr':x.kind==='desnag'?'p-lv':''}">${x.running?'Continue':x.done?(x.kind==='desnag'?'Re-insp. again':'Again'):x.kind==='desnag'?'Re-inspection':'Inspection'}</span></button>`).join('')}</div>`).join('')}
  <div class="row"><button class="btn3" id="ne">Start without CRM</button><button class="btn3" id="nx">Cancel</button></div>`);
 $('#nx').onclick=close;$('#ne').onclick=()=>metaSheet();
 $('#shb').querySelectorAll('[data-v]').forEach(b=>b.onclick=async()=>{const x=v[+b.dataset.v];
  if(x.running){close();openInsp(x.running);return}
  b.disabled=true;try{const p=await api('/api/crm/prefill/'+x.id+'?k='+x.kind);if(p.open){close();openInsp(p.open);return}metaSheet(null,p)}catch(e){b.disabled=false;toast('CRM: '+e.message)}});
}
document.addEventListener('click',e=>{const b=e.target.closest&&e.target.closest('#nw');if(!b)return;e.stopImmediatePropagation();e.preventDefault();crmStartSheet()},true);

// ================= boot =================
$('#me').onclick=null;
render();
(async()=>{
 try{await refreshState(true);parseRoute();if((st.route==='insp'||st.route==='zone')&&st.arg){watching=st.arg;await refreshInsp(st.arg)}render()}
 catch(e){st.ready=true;$('#main').innerHTML=`<div class="card"><h3>${/pending/i.test(e.message)?'Almost there':'Open Snaggit AI from the Telegram bot'}</h3><p class="mut">${esc(e.message)}</p></div>`;return}
 // opened from the CRM (calendar, Telegram button): pre-filled inspection for that project
 try{const qp=new URLSearchParams(location.search);const sp=(TG&&TG.initDataUnsafe&&TG.initDataUnsafe.start_param)||'';const m=/^crm_([a-f0-9]{32})_(snag|desnag)$/.exec(sp);
  const cid=qp.get('crm')||(m&&m[1]),kind=qp.get('k')||(m&&m[2])||'snag';
  if(cid&&/^[a-f0-9]{32}$/.test(cid)){history.replaceState(null,'',location.pathname+location.hash);const p=await api('/api/crm/prefill/'+cid+'?k='+kind);
   if(p.open){openInsp(p.open);toast('Opened the inspection already started for '+p.title)}else metaSheet(null,p)}}
 catch(e){toast('CRM: '+e.message)}
 let n=0;setInterval(async()=>{if(document.hidden)return;try{let ch=await refreshState(++n%12===0);if((st.route==='insp'||st.route==='zone')&&st.arg)ch=(await refreshInsp(st.arg))||ch;if(ch&&!$('#sh').classList.contains('on'))render();updatePill();if(repOpen)fillRepSheet()}catch(e){}},3000);
})();
}
