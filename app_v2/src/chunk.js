function joinSheet(){sheet(`<h3>Join an inspection</h3><p class="mut">Enter the 6-character code from the lead inspector.</p><label>Code<input id="jc" maxlength="6" autocapitalize="characters" style="text-transform:uppercase;letter-spacing:.2em;font-weight:700"></label><div class="row"><button class="btn" id="jg">Join</button><button class="btn3" id="jx">Cancel</button></div>`);$('#jx').onclick=close;
 $('#jg').onclick=async()=>{const c=clean($('#jc').value,6).toUpperCase();const i=inspByCode(c);if(!i){toast('Code not found');return}if(i.status!=='active'){toast('This inspection is already complete');return}const me=await needMe();if(!i.members.includes(me)){i.members=[...i.members,me];await touch(i,['members'])}close();openInsp(i.id);toast('Joined '+c)}}
function zoneSheet(insp,z){sheet(`<h3>${z?'Rename zone':'New zone'}</h3><label>Name<input id="zn" value="${esc(z?z.name:'')}"></label><div class="row"><button class="btn" id="zs">Save</button>${z?'<button class="btn3" id="zd">Delete zone</button>':''}<button class="btn3" id="zx">Cancel</button></div>`);$('#zx').onclick=close;
 $('#zs').onclick=async()=>{const n=clean($('#zn').value,80);if(!n)return;if(z)z.name=n;else insp.zones=[...insp.zones,{id:uid(),name:n}];close();await touch(insp,['zones'])};
 if(z)$('#zd').onclick=async()=>{const k=defsOf(insp.id).filter(d=>d.zone===z.id);close();if(!await ask('Delete "'+z.name+'"?',k.length?`Its ${k.length} items will be deleted too. Numbering is recalculated.`:'Zone numbering is recalculated.','Delete',true))return;insp.zones=insp.zones.filter(x=>x.id!==z.id);for(const d of k)await del('def',d.id);await touch(insp,['zones']);location.hash='insp-'+insp.id}}
function compress(file,max=1100,q=.8){return new Promise((res,rej)=>{const img=new Image();const u=URL.createObjectURL(file);img.onload=()=>{const k=Math.min(1,max/Math.max(img.width,img.height));const w=Math.round(img.width*k),h=Math.round(img.height*k);const c=document.createElement('canvas');c.width=w;c.height=h;c.getContext('2d').drawImage(img,0,0,w,h);URL.revokeObjectURL(u);res({d:c.toDataURL('image/jpeg',q),w,h})};img.onerror=()=>{URL.revokeObjectURL(u);rej(new Error('not an image'))};img.src=u})}
function defectSheet(insp,zone,ex){const f={photos:ex?[...ex.photos||[]]:[],sev:ex?ex.sev:'Minor'};
 sheet(`<h3>${ex?'Item #'+ex.no:'New item'}</h3><p class="mut" style="margin:-8px 0 12px">${esc(zone.name)}</p><div class="phs" id="phs"></div>
 <label class="btn2" style="display:inline-flex;margin-bottom:14px">+ Photos<input type="file" accept="image/*" multiple hidden id="pf"></label>
 <div style="font-size:14px;font-weight:600;margin-bottom:4px">Status</div><div class="chips ichips">${SEV.map(s=>`<button class="chip ${s}" data-s="${s}" aria-pressed="${s===f.sev}">${s}</button>`).join('')}</div>
 <label>Category<select id="dc">${CATS.map(c=>`<option ${ex&&ex.cat===c?'selected':''}>${esc(c)}</option>`).join('')}</select></label>
 <label>Description (any language — AI writes the short English caption)<textarea id="dd">${esc(ex?ex.desc:'')}</textarea></label>
 <div class="row"><button class="btn" id="dsv">Save</button>${ex?'<button class="btn3" id="ddl">Delete</button>':''}<button class="btn3" id="dcx">Cancel</button></div>`);
 const drawPh=()=>{$('#phs').innerHTML=f.photos.map((p,i)=>`<div style="background-image:url(${p.d})"><button data-i="${i}" aria-label="Remove photo">×</button></div>`).join('');$('#phs').querySelectorAll('button').forEach(b=>b.onclick=()=>{f.photos.splice(+b.dataset.i,1);drawPh()})};drawPh();
 $('#pf').onchange=async e=>{const fs=[...e.target.files];if(f.photos.length+fs.length>4)toast('Up to 4 photos per item');for(const x of fs.slice(0,4-f.photos.length)){try{f.photos.push(await compress(x))}catch(er){toast('Skipped: '+er.message)}}drawPh();e.target.value=''};
 $('#shb').querySelectorAll('[data-s]').forEach(b=>b.onclick=()=>{f.sev=b.dataset.s;$('#shb').querySelectorAll('[data-s]').forEach(x=>x.setAttribute('aria-pressed',x===b))});
 $('#dcx').onclick=close;
 if(ex)$('#ddl').onclick=async()=>{close();if(await ask('Delete item #'+ex.no+'?','This cannot be undone.','Delete',true)){await del('def',ex.id);await touch(insp)}};
 $('#dsv').onclick=async()=>{const desc=clean($('#dd').value);if(!desc&&!f.photos.length){toast('Add a photo or a description');return}const sev=SEV.includes(f.sev)?f.sev:'Minor';const cat=CATS.includes($('#dc').value)?$('#dc').value:CATS[0];
  const o={id:ex?ex.id:uid(),insp:insp.id,zone:zone.id,sev,desc,cat,photos:f.photos,by:st.me||'',ts:ex?ex.ts:Date.now()};close();await put('def',o);await touch(insp);toast(ex?'Item updated':'Item added')}}

// ---------- PDF report ----------
const ASSET={};
async function loadAssets(){
 if(!window.jspdf)await new Promise((r,j)=>{const s=document.createElement('script');s.src='https://cdnjs.cloudflare.com/ajax/libs/jspdf/2.5.1/jspdf.umd.min.js';s.onload=r;s.onerror=()=>j(new Error('PDF library did not load'));document.head.appendChild(s)});
 if(ASSET.ok)return;const b64=buf=>{const u=new Uint8Array(buf);let s='';for(let i=0;i<u.length;i+=0x8000)s+=String.fromCharCode.apply(null,u.subarray(i,i+0x8000));return btoa(s)};
 const get=async p=>{const r=await fetch(p);if(!r.ok)throw new Error('Template file missing: '+p);return r.arrayBuffer()};
 await Promise.all(['cover','info','summary','zone','conclusion','thanks'].map(async n=>{ASSET[n]='data:image/jpeg;base64,'+b64(await get('tpl/'+n+'.jpg'))}));
 await Promise.all([['light','Lexend_300Light'],['normal','Lexend_400Regular'],['bold','Lexend_600SemiBold']].map(async([k,f])=>{ASSET['f_'+k]=b64(await get('fonts/'+f+'.ttf'))}));ASSET.ok=true}
function cardImg(p){return new Promise(r=>{const img=new Image();img.onload=()=>{const W=616,H=584,c=document.createElement('canvas');c.width=W;c.height=H;const k=Math.max(W/img.width,H/img.height);const w=img.width*k,h=img.height*k;c.getContext('2d').drawImage(img,(W-w)/2,(H-h)/2,w,h);r(c.toDataURL('image/jpeg',.85))};img.onerror=()=>r(null);img.src=p.d})}
function prog(stage,extra=''){const L=['AI is writing the report text','Building the branded PDF','Done'];sheet(`<h3>Report</h3><div class="isteps">${L.map((l,k)=>`<div class="${k<stage?'ok':k===stage?'run':''}"><i></i>${l}</div>`).join('')}</div>${extra}`)}
async function narrative(i,oz){const ds=oz.flatMap(z=>z.defs);const c=sevCount(ds);const nd=ds.filter(isDef).length;const u=`Unit ${i.meta.unit} at ${i.meta.project}`;
 const fb={source:'template',summary:`${u} was inspected for ${(i.meta.reason||'handover').toLowerCase()} across ${i.zones.length} zones. A total of ${nd} defects were identified: ${c.Critical} critical, ${c.Medium} medium and ${c.Minor} minor. Remedial action is recommended prior to formal handover acceptance.`,
  general:`The inspection of ${u} covered ${i.zones.length} zones and recorded ${nd} defects alongside ${c.Compliant} compliant observations. Overall, the unit requires targeted remediation before it can be considered handover-ready.`,
  urgent:c.Critical+c.Medium?`${c.Critical} critical and ${c.Medium} medium items require prompt rectification by the developer before handover acceptance.`:'No urgent items were identified during this inspection.',zones:{},defects:{}};
 oz.forEach(z=>{const k=sevCount(z.defs);const n=z.defs.length-k.Compliant;fb.zones[z.z.id]=n||k.Compliant?`The ${z.z.name} presents ${n} defect${n===1?'':'s'}${k.Compliant?` and ${k.Compliant} compliant item${k.Compliant===1?'':'s'}`:''}. ${n?'These items should be addressed prior to handover acceptance.':'The area is in satisfactory condition.'}`:`No defects were recorded in the ${z.z.name}.`});
 try{const sample=window.claude&&window.claude.use?await window.claude.use('sample'):null;if(!sample)return fb;
  const data={meta:i.meta,kind:i.kind,zones:oz.map(z=>({id:z.z.id,name:z.z.name,items:z.defs.map(d=>({id:d.id,status:d.sev,cat:d.cat,desc:d.desc}))}))};
  const v=await sample.json(`You write the text of a Snaggit (Dubai) property snagging inspection report. Inspectors may write in Russian; all output is concise professional English with plain ASCII punctuation. Status COMPLIANT means the item was checked and works; others are defects (Critical, Medium, Minor).
Return ONLY JSON: {"summary": 45-60 words; "general": 55-75 words on general condition and key concerns; "urgent": 40-70 words on items needing prompt action; "zones": {zoneId: 30-55 words}; "defects": {itemId: card caption, 2-7 words, sentence case, no full stop}}
Inspection data:
${JSON.stringify(data)}`,{modelTier:'default'});
  if(v&&typeof v.summary==='string')return{source:'ai',summary:v.summary,general:v.general||fb.general,urgent:v.urgent||fb.urgent,zones:{...fb.zones,...(v.zones||{})},defects:v.defects||{}};
 }catch(e){toast('AI unavailable — using template text')}return fb}
const COL={Critical:[229,72,77],Medium:[245,158,0],Minor:[170,191,47],Compliant:[0,126,80]};
function buildPdf(i,oz,ai,imgs,first,last){const {jsPDF}=window.jspdf;const doc=new jsPDF({unit:'pt',format:'a4',compress:true});const W=595,H=842;
 [['light','Lexend-Light.ttf'],['normal','Lexend-Regular.ttf'],['bold','Lexend-SemiBold.ttf']].forEach(([k,f])=>{doc.addFileToVFS(f,ASSET['f_'+k]);doc.addFont(f,'Lexend',k)});
 const T=s=>pdfs(s);const ink=()=>doc.setTextColor(26,26,26);const bg=n=>doc.addImage(ASSET[n],'JPEG',0,0,W,H,n,'FAST');let pg=0;const page=n=>{if(pg++)doc.addPage();bg(n)};
 const tx=(s,x,top,size,style,o={})=>{doc.setFont('Lexend',style);doc.setFontSize(size);doc.text(s,x,top+size,o)};
 const para=(s,x,top,size,w,lh,max)=>{doc.setFont('Lexend','normal');doc.setFontSize(size);ink();doc.splitTextToSize(T(s),w).slice(0,max).forEach((t,k)=>doc.text(t,x,top+size+k*lh))};
 if(first){page('cover');page('info');ink();
  const P={date:[53,130.5],unit:[312,130.5],project:[52,184],ptype:[312,185],inspector:[53,237.5],address:[312,240],client:[52,427],reason:[312,427],email:[51,503],area:[51,643],furnished:[311,643],floor:[52,698],year:[314,698],rooms:[53,752],developer:[312,752]};
  Object.entries(P).forEach(([k,[x,y]])=>{let v=i.meta[k];if(!v)return;if(k==='date')v=fmtDate(v);doc.setFont('Lexend','light');doc.setFontSize(13);tx(doc.splitTextToSize(T(v),k==='email'?480:235)[0],x,y,13,'light')});
  page('summary');const all=oz.flatMap(z=>z.defs);const c=sevCount(all);doc.setTextColor(255);tx(String(all.filter(isDef).length),35,104,20,'bold',{align:'center'});
  ink();tx(String(c.Critical),176,163.5,12,'bold');tx(String(c.Medium),168,188.5,12,'bold');tx(String(c.Minor),160,214.5,12,'bold');para(ai.summary,343,134,12,226,13,14)}
 const POS=[[18,133],[210,133],[402,133],[18,432],[210,432],[402,432]];
 const card=(it,x,y)=>{const col=COL[it.sev]||COL.Minor;doc.setDrawColor(228);doc.setFillColor(255,255,255);doc.setLineWidth(.6);doc.roundedRect(x,y,176,251,5,5,'FD');
  doc.setFillColor(...col);doc.roundedRect(x,y,176,20,5,5,'F');doc.rect(x,y+10,176,10,'F');doc.setTextColor(255);tx(it.sev.toUpperCase(),x+88,y+7,8,'bold',{align:'center'});
  doc.setFillColor(222,222,222);doc.rect(x,y+20,176,167,'F');if(it.img){try{doc.addImage(it.img,'JPEG',x,y+20,176,167,undefined,'FAST')}catch(e){}}else{doc.setTextColor(150);tx('No photo',x+88,y+97,9,'normal',{align:'center'})}
  doc.setDrawColor(228);doc.roundedRect(x,y,176,251,5,5,'S');ink();doc.setFont('Lexend','bold');doc.setFontSize(9);const l=doc.splitTextToSize(T(it.cap),150).slice(0,3);l.forEach((t,k)=>doc.text(t,x+88,y+222.5-(l.length-1)*5.5+k*11,{align:'center'}))};
 oz.forEach(z=>{const items=z.defs.flatMap(d=>{const cap=ai.defects[d.id]||d.desc||d.cat;const ph=imgs[d.id]||[];return ph.length?ph.map((img,k)=>({sev:d.sev,img,cap:k?cap+' ('+(k+1)+')':cap})):[{sev:d.sev,img:null,cap}]});
  const pages=Math.max(1,Math.ceil(items.length/6));for(let p=0;p<pages;p++){page('zone');doc.setTextColor(255);tx(String(z.i),39.5,64,16,'bold',{align:'center'});doc.setTextColor(0,126,80);tx(T(z.z.name),70,64,16,'bold');
   items.slice(p*6,p*6+6).forEach((it,k)=>card(it,...POS[k]));if(p===pages-1)para(ai.zones[z.z.id]||'',24,742,9,520,12,6)}});
 if(last){page('conclusion');para(ai.general,51,139,13,500,16,9);para(ai.urgent,56,417,13,495,16,9);page('thanks')}return doc}
async function report(i){if(!defsOf(i.id).length&&!await ask('No items','Build a report with no items?','Build'))return;
 const oz=ordered(i);prog(0);const ai=await narrative(i,oz);prog(1);
 try{await loadAssets()}catch(e){prog(1,`<p>${esc(e.message)}</p><div class="row"><button class="btn3" id="cx">Close</button></div>`);$('#cx').onclick=close;return}
 const imgs={};for(const d of oz.flatMap(z=>z.defs)){imgs[d.id]=(await Promise.all((d.photos||[]).map(cardImg))).filter(Boolean)}
 const sz=z=>z.defs.reduce((s,d)=>s+(imgs[d.id]||[]).reduce((a,p)=>a+p.length*.75,0),0);
 const groups=[];let g=[],acc=0;for(const z of oz){const b=sz(z);if(g.length&&acc+b>40e6){groups.push(g);g=[];acc=0}g.push(z);acc+=b}groups.push(g);
 const files=[];const base=pdfs(`Report_${i.meta.project}_${i.meta.unit}_${fmtDate(i.meta.date)}`).replace(/[^\w.-]+/g,'_');
 try{groups.forEach((gr,k)=>{const doc=buildPdf(i,gr,ai,imgs,k===0,k===groups.length-1);const blob=doc.output('blob');files.push({name:base+(groups.length>1?'_part'+(k+1):'')+'.pdf',blob,pages:doc.getNumberOfPages()})})}
 catch(e){prog(1,`<p>PDF error: ${esc(e.message)}</p><div class="row"><button class="btn3" id="cx">Close</button></div>`);$('#cx').onclick=close;return}
 const dl=window.claude&&window.claude.use?await window.claude.use('downloads').catch(()=>null):null;
 prog(3,`<p>${ai.source==='ai'?'Text written by AI (Claude).':'Template text — AI was unavailable.'}</p><div class="ilist">${files.map((f,k)=>`<div class="it" style="cursor:default;grid-template-columns:minmax(0,1fr) auto"><span><b>${esc(f.name)}</b><br><span class="s">${f.pages} pages · ${(f.blob.size/1048576).toFixed(1)} MB</span></span>${dl?`<button class="btn" data-f="${k}">Download</button>`:`<a class="btn" href="${URL.createObjectURL(f.blob)}" target="_blank" rel="noopener">Open</a>`}</div>`).join('')}</div>
 <p class="note">In production the same file is sent to the inspector in Telegram.</p><div class="row"><button class="btn3" id="cx">Close</button></div>`);
 $('#cx').onclick=close;$('#shb').querySelectorAll('[data-f]').forEach(b=>b.onclick=async()=>{const f=files[+b.dataset.f];try{await dl.save({filename:f.name,data:f.blob});toast('PDF saved')}catch(e){toast('Download cancelled')}})}

