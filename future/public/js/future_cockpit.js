// Future cockpit dashboards: the engine behind the workspace dashboard blocks (Executive, Sales,
// CRM, Finance, Cash, Expense, People, Attendance, Leave, Payroll, Performance, Recruitment).
// Each Custom HTML Block loads this file and future_cockpit_configs.js, then calls
// FutureCockpit.mount(root_element, "<key>"). Data comes from future.dashboards.cockpit.get_list
// (the user's own permissions apply; a panel the user cannot read shows "no access").
// Adapted from the TBO dashboards; colours follow Edfuture red.
window.FutureCockpit = window.FutureCockpit || {};
FutureCockpit.configs = FutureCockpit.configs || {};
FutureCockpit.currency = () =>
	(window.__futureDash && window.__futureDash.cur) || frappe.boot.sysdefaults.currency || "";
FutureCockpit.symbol = () => {
	const c = FutureCockpit.currency();
	return c === "INR" ? "\u20b9" : c ? c + " " : "";
};
// Short money: Indian lakh / crore for INR, K / M otherwise. bare = without the currency symbol.
FutureCockpit.short = (v, bare) => {
	v = +v || 0;
	const small = (x) => (x % 1 && Math.abs(x) < 100 ? x.toFixed(1) : x.toFixed(0));
	const a = Math.abs(v);
	const s =
		FutureCockpit.currency() === "INR"
			? a >= 1e7 ? (v / 1e7).toFixed(2) + " Cr" : a >= 1e5 ? (v / 1e5).toFixed(2) + " L" : a >= 1e3 ? (v / 1e3).toFixed(1) + "K" : small(v)
			: a >= 1e6 ? (v / 1e6).toFixed(2) + "M" : a >= 1e3 ? (v / 1e3).toFixed(1) + "K" : small(v);
	return bare ? s : FutureCockpit.symbol() + s;
};
FutureCockpit.money = (v) =>
	FutureCockpit.symbol() +
	Math.round(+v || 0).toLocaleString(FutureCockpit.currency() === "INR" ? "en-IN" : undefined);

// Workspace pages cap their content at 900px; a page holding a cockpit dashboard uses the full width.
// A head rule (not an inline style) so other workspaces, which reuse the same page, keep their width.
FutureCockpit.fullWidth = () => {
	if (document.getElementById("future-cockpit-full-width")) return;
	const style = document.createElement("style");
	style.id = "future-cockpit-full-width";
	style.textContent = ".layout-main:has(.fcp-host){max-width:none !important}";
	document.head.appendChild(style);
};

FutureCockpit.mount = function (root_element, key) {
FutureCockpit.fullWidth();
const MK = FutureCockpit.configs[key];
if (!MK) {
	(root_element.querySelector(".tb") || root_element).textContent = "Unknown dashboard: " + key;
	return;
}
const R=root_element,HOST=R.host||R,q=s=>R.querySelector(s),qa=s=>Array.from(R.querySelectorAll(s));
try{HOST.classList.add('fcp-host');}catch(e){}const REFRESH=(()=>{try{return MK().refresh||120;}catch(e){return 120;}})();
const ICON={chart:'<path d="M3 3v18h18" fill="none" stroke="currentColor" stroke-width="2"/><path d="M7 14l4-4 3 3 5-6" fill="none" stroke="currentColor" stroke-width="2"/>',users:'<circle cx="9" cy="8" r="4" fill="none" stroke="currentColor" stroke-width="2"/><path d="M2 21c0-4 3-6 7-6s7 2 7 6M17 11a3 3 0 100-6M22 21c0-3-2-5-5-5" fill="none" stroke="currentColor" stroke-width="2"/>',cash:'<rect x="2" y="6" width="20" height="12" rx="2" fill="none" stroke="currentColor" stroke-width="2"/><circle cx="12" cy="12" r="3" fill="none" stroke="currentColor" stroke-width="2"/>',alert:'<path d="M12 3l10 18H2z" fill="none" stroke="currentColor" stroke-width="2"/><path d="M12 10v5M12 18v.5" stroke="currentColor" stroke-width="2"/>',box:'<path d="M3 7l9-4 9 4-9 4zM3 7v10l9 4 9-4V7M12 11v10" fill="none" stroke="currentColor" stroke-width="2"/>',clock:'<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2"/><path d="M12 7v5l3 2" fill="none" stroke="currentColor" stroke-width="2"/>',check:'<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2"/><path d="M8 12l3 3 5-6" fill="none" stroke="currentColor" stroke-width="2"/>',doc:'<path d="M6 2h9l5 5v15H6z M14 2v6h6" fill="none" stroke="currentColor" stroke-width="2"/>',target:'<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2"/><circle cx="12" cy="12" r="4" fill="none" stroke="currentColor" stroke-width="2"/>',bolt:'<path d="M13 2L4 14h7l-1 8 9-12h-7z" fill="none" stroke="currentColor" stroke-width="2"/>',cal:'<rect x="3" y="5" width="18" height="16" rx="2" fill="none" stroke="currentColor" stroke-width="2"/><path d="M3 10h18M8 3v4M16 3v4" stroke="currentColor" stroke-width="2"/>',shield:'<path d="M12 2l8 4v6c0 5-4 9-8 10-4-1-8-5-8-10V6z" fill="none" stroke="currentColor" stroke-width="2"/>'};
const PAL=['#9b111e','#475569','#15803d','#d97706','#c2410c','#2563eb','#be185d','#0f766e','#7c3aed','#a16207'];
const esc=s=>frappe.utils.escape_html(String(s==null?'':s));
const LS={get(k,d){try{const v=localStorage.getItem('futureDash.'+k);return v==null?d:v;}catch(e){return d;}},set(k,v){try{localStorage.setItem('futureDash.'+k,v);}catch(e){}}};
const cache=window.__futureDash2=window.__futureDash2||{};
let C=null,T=frappe.datetime.get_today(),FORCE=false,forced=new Set(),offline=false,busy=false,last=0,paused=LS.get('auto','on')==='off',seen=false,LW=0,TR=null,DN=null;
const KV={};
async function call(m,a){const r=await fetch('/api/method/'+m,{method:'POST',headers:{'Content-Type':'application/json','X-Frappe-CSRF-Token':frappe.csrf_token,Accept:'application/json'},body:JSON.stringify(a)});if(!r.ok)throw new Error(r.status);return (await r.json()).message;}
function ds(n){const d=C.data[n];if(!d)return Promise.resolve(null);const k=((window.__futureDash&&__futureDash.co)||'')+JSON.stringify(d);const c=cache[k];const must=FORCE&&!forced.has(k);if(c&&!must&&Date.now()-c.t<(REFRESH-15)*1000)return c.p;forced.add(k);const prev=c&&c.last;const p=call('future.dashboards.cockpit.get_list',{company:((window.__futureDash&&__futureDash.co)||''),doctype:d.dt,fields:d.fields,filters:d.filters||[],limit_page_length:0,order_by:d.order||'creation desc'}).then(r=>{if(cache[k])cache[k].last=r;return r;}).catch(e=>{if(e.message==='403')return null;offline=true;if(cache[k])cache[k].t=0;return prev||[];});cache[k]={t:Date.now(),p,last:prev};return p;}
const num=v=>+v||0;const sum=(r,f)=>r.reduce((a,x)=>a+num(typeof f==='function'?f(x):x[f]),0);
function fmt(v,t){v=num(v);const a=Math.abs(v);if(t==='money')return FutureCockpit.short(v);if(t==='axis')return FutureCockpit.short(v,true);if(t==='pct')return v.toFixed(1)+'%';if(t==='hrs')return (a>=1e3?(v/1e3).toFixed(1)+'K':v.toFixed(0))+' h';if(t==='days')return v.toFixed(v%1?1:0)+' d';return a>=1e6?(v/1e6).toFixed(2)+'M':a>=1e4?(v/1e3).toFixed(1)+'K':(v%1&&a<100?v.toFixed(1):Math.round(v).toLocaleString());}
const full=(v,t)=>t==='money'?FutureCockpit.money(v):fmt(v,t);
const mk=d=>String(d||'').slice(0,7);
function months(n){const out=[];let d=T.slice(0,7)+'-01';for(let i=0;i<n;i++){out.unshift(d.slice(0,7));d=frappe.datetime.add_months(d,-1);}return out;}
const mlabel=m=>{const d=new Date(m+'-01T00:00:00');return d.toLocaleString('en',{month:'short'})+(m.endsWith('-01')?" '"+m.slice(2,4):'');};
const mlong=m=>new Date(m+'-01T00:00:00').toLocaleString('en',{month:'long',year:'numeric'});
function series(rows,date,val,ms){const b={};ms.forEach(m=>b[m]=0);(rows||[]).forEach(r=>{const k=mk(r[date]);if(k in b)b[k]+=val?num(typeof val==='function'?val(r):r[val]):1;});return ms.map(m=>b[m]);}
function route(rt){if(!rt)return;if(typeof rt==='function'){rt();return;}const [dt,f]=rt;if(f)frappe.route_options=f;frappe.set_route('List',dt);}
function spark(vals,col){if(!vals||!vals.length)return'';const w=78,h=26,mx=Math.max(...vals,1),mn=Math.min(...vals,0);const pts=vals.map((v,i)=>[i*(w/(vals.length-1||1)),h-2-((v-mn)/((mx-mn)||1))*(h-4)]);const d=pts.map((p,i)=>(i?'L':'M')+p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' ');const id='g'+Math.random().toString(36).slice(2,8);return '<svg class="sp" viewBox="0 0 '+w+' '+h+'" preserveAspectRatio="none"><defs><linearGradient id="'+id+'" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="'+col+'" stop-opacity=".45"/><stop offset="1" stop-color="'+col+'" stop-opacity="0"/></linearGradient></defs><path d="'+d+' L'+w+' '+h+' L0 '+h+' Z" fill="url(#'+id+')"/><path d="'+d+'" fill="none" stroke="'+col+'" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>';}
function countUp(el,from,to,t,dur){const tok=el._a=(el._a||0)+1;el.title=full(to,t);if(document.hidden||from===to){el.textContent=fmt(to,t);return;}const st=performance.now();const f=n=>{if(el._a!==tok)return;const p=Math.min(1,(n-st)/dur),e=1-Math.pow(1-p,3);el.textContent=fmt(from+(to-from)*e,t);if(p<1)requestAnimationFrame(f);else el.textContent=fmt(to,t);};requestAnimationFrame(f);}
const colOf=(k,i)=>k.color||PAL[i%PAL.length];
function balance(){const box=q('#kp');if(!box)return;const n=box.children.length;if(!n)return;const w=box.clientWidth;const small=w<560,minW=small?130:158,gap=small?8:12;const fit=Math.max(1,Math.floor((w+gap)/(minW+gap)));const c=fit>=n?n:Math.ceil(n/Math.ceil(n/fit));box.style.gridTemplateColumns='repeat('+c+',minmax(0,1fr))';}
function kpiShell(){const box=q('#kp');box.innerHTML=C.kpis.map((k,i)=>'<div class="t tbf" role="button" tabindex="0" style="--c:'+colOf(k,i)+';animation-delay:'+(i*60)+'ms" data-i="'+i+'"><div class="tl"><span class="ic"><svg viewBox="0 0 24 24">'+(ICON[k.icon]||ICON.chart)+'</svg></span><span class="lb">'+esc(k.label)+'</span><span class="bd"></span></div><div class="tv">—</div><div class="tf"><span class="ts"></span><span class="spk"></span></div></div>').join('');
 qa('#kp .t').forEach(el=>{el.onclick=()=>route(C.kpis[el.dataset.i].route);el.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();el.click();}};});balance();}
async function kpis(quiet){const box=q('#kp');if(!quiet||box.children.length!==C.kpis.length)kpiShell();
 await Promise.all(C.kpis.map(async(k,i)=>{const el=box.children[i],tv=el.querySelector('.tv');try{const rows=k.ds?await ds(k.ds):null;if(k.ds&&rows===null){tv.textContent='—';el.querySelector('.ts').textContent='no access';return;}
  const v=num(await k.value(rows||[]));const old=KV[i];
  if(quiet&&old!=null){if(Math.abs(v-old)>1e-6){countUp(tv,old,v,k.fmt,800);const d=v-old,b=el.querySelector('.bd');b.textContent=(d>0?'+':'−')+fmt(Math.abs(d),k.fmt);b.title='Changed at '+new Date().toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'});b.className='bd on '+(d>0?'up':'dn');clearTimeout(el._bt);el._bt=setTimeout(()=>{b.className='bd';},5*60000);el.classList.remove('chg');void el.offsetWidth;el.classList.add('chg');}else countUp(tv,v,v,k.fmt,0);}
  else countUp(tv,0,v,k.fmt,1100);
  KV[i]=v;let note=k.note?k.note(rows||[]):'';
  if(k.spark){const ms=months(k.spark.n||6);const s=series(rows,k.spark.date,k.spark.val,ms);el.querySelector('.spk').innerHTML=spark(s,colOf(k,i));if(!note&&s.length>2){const a=s[s.length-2],b=s[s.length-3],ml=mlabel(ms[ms.length-2]).split(' ')[0],pl=mlabel(ms[ms.length-3]).split(' ')[0];if(b){const d=(a-b)/Math.abs(b)*100;note='<span class="'+(d>=0?'up':'dn')+'">'+(d>=0?'▲':'▼')+' '+Math.abs(d).toFixed(0)+'%</span> '+ml+' vs '+pl;}else if(a)note='<span class="up">▲</span> '+ml+' vs '+pl;}}
  el.querySelector('.ts').innerHTML=note||'';}catch(e){tv.textContent='—';console.warn('future cockpit kpi',e);}}));}
async function trend(quiet){const t=C.trend;if(!t)return;const ms=months(t.months||12);const ss=[];for(const s of t.series){const rows=await ds(s.ds);ss.push(Object.assign({},s,{v:rows?series(rows,s.date,s.val,ms):ms.map(()=>0)}));}
 TR={t,ms,ss};q('#tt').textContent=t.title;q('#tl').innerHTML=ss.map((s,i)=>'<span><i style="background:'+(s.color||PAL[i%PAL.length])+'"></i>'+esc(s.name)+'</span>').join('');drawTrend(!quiet);trendSummary();}
function trendSummary(){const {t,ms,ss}=TR,n=ms.length;q('#tsm').innerHTML=ss.map((s,i)=>{const tot=s.v.reduce((a,b)=>a+b,0),avg=tot/n;let bi=0;s.v.forEach((v,j)=>{if(v>s.v[bi])bi=j;});const cur=s.v[n-1],prev=s.v[n-2];let ch='';if(prev){const d=(cur-prev)/Math.abs(prev)*100;ch=' <span class="'+(d>=0?'up':'dn')+'">'+(d>=0?'▲':'▼')+Math.abs(d).toFixed(0)+'%</span>';}
 return '<div class="sm"><div class="smh"><i style="background:'+(s.color||PAL[i%PAL.length])+'"></i>'+esc(s.name)+'</div><div class="smg"><div><span>'+n+'-month total</span><b title="'+esc(full(tot,t.fmt))+'">'+fmt(tot,t.fmt)+'</b></div><div><span>Avg / month</span><b>'+fmt(avg,t.fmt)+'</b></div><div><span>Best month</span><b>'+(s.v[bi]?mlabel(ms[bi]):'—')+'</b></div><div><span>Month to date</span><b title="vs last month">'+fmt(cur,t.fmt)+ch+'</b></div></div></div>';}).join('');}
function drawTrend(anim){if(!TR)return;const {t,ms,ss}=TR;const box=q('#tc');if(!box)return;const W=Math.max(280,Math.round(box.clientWidth||640));LW=W;const sm=W<520,H=sm?200:240,pl=sm?42:54,pr=12,pt=14,pb=26,n=ms.length;
 const bars=ss.filter(z=>z.type==='bar'),nb=bars.length,hb=nb>0,cw=(W-pl-pr)/(hb?n:(n-1||1));
 const mx=Math.max(1,...ss.flatMap(s=>s.v));const nice=Math.pow(10,Math.floor(Math.log10(mx)));const top=nice*[1,1.5,2,2.5,3,4,5,6,8,10].find(s=>nice*s>=mx);
 const x=i=>hb?pl+(i+.5)*cw:pl+i*cw,y=v=>pt+(H-pt-pb)*(1-v/top);let g='';
 for(let i=0;i<=4;i++){const v=top*i/4,yy=y(v).toFixed(1);g+='<line class="gl" x1="'+pl+'" x2="'+(W-pr)+'" y1="'+yy+'" y2="'+yy+'"/><text class="ax" x="'+(pl-8)+'" y="'+(+yy+4)+'" text-anchor="end">'+fmt(v,t.fmt==='money'?'axis':t.fmt)+'</text>';}
 const step=Math.max(1,Math.ceil(n/Math.max(2,Math.floor((W-pl-pr)/46))));ms.forEach((m,i)=>{if((n-1-i)%step===0)g+='<text class="ax" x="'+x(i).toFixed(1)+'" y="'+(H-8)+'" text-anchor="middle">'+mlabel(m)+'</text>';});
 let defs='',paths='';ss.forEach((s,si)=>{const col=s.color||PAL[si%PAL.length];const id='a'+si+Math.random().toString(36).slice(2,7);defs+='<linearGradient id="'+id+'" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="'+col+'" stop-opacity="'+(s.type==='bar'?'.75':'.35')+'"/><stop offset="1" stop-color="'+col+'" stop-opacity="'+(s.type==='bar'?'.25':'0')+'"/></linearGradient>';
  if(s.type==='bar'){const slot=cw*.66,bw=slot/nb,bi=bars.indexOf(s);s.v.forEach((v,i)=>{const bx=x(i)-slot/2+bi*bw,yy=y(v),h=Math.max(0,y(0)-yy);if(!h)return;paths+='<rect'+(anim?' class="gb" style="animation-delay:'+(i*25)+'ms"':'')+' x="'+bx.toFixed(1)+'" y="'+yy.toFixed(1)+'" width="'+Math.max(1,bw-2).toFixed(1)+'" height="'+h.toFixed(1)+'" rx="3" fill="url(#'+id+')" stroke="'+col+'" stroke-opacity=".8"/>';});}
  else{const pts=s.v.map((v,i)=>[x(i),y(v)]);let d='M'+pts[0][0].toFixed(1)+' '+pts[0][1].toFixed(1);for(let i=1;i<pts.length;i++){const [x0,y0]=pts[i-1],[x1,y1]=pts[i],cx=((x0+x1)/2).toFixed(1);d+=' C'+cx+' '+y0.toFixed(1)+' '+cx+' '+y1.toFixed(1)+' '+x1.toFixed(1)+' '+y1.toFixed(1);}
   paths+='<path'+(anim?' class="tbf"':'')+' d="'+d+' L'+x(n-1).toFixed(1)+' '+y(0)+' L'+x(0).toFixed(1)+' '+y(0)+' Z" fill="url(#'+id+')"/><path class="ln'+(anim?' draw':'')+'" d="'+d+'" fill="none" stroke="'+col+'" stroke-width="2.4" style="--g:'+col+'"/>'+pts.map(p=>'<circle class="pnt" cx="'+p[0].toFixed(1)+'" cy="'+p[1].toFixed(1)+'" r="'+(sm?2.2:2.8)+'" stroke="'+col+'" stroke-width="1.6"/>').join('');}});
 box.innerHTML='<svg viewBox="0 0 '+W+' '+H+'" role="img" aria-label="'+esc(t.title)+'"><defs>'+defs+'</defs>'+g+paths+'<line class="vl" x1="0" x2="0" y1="'+pt+'" y2="'+(H-pb)+'" opacity="0"/><rect class="ov" x="'+pl+'" y="'+pt+'" width="'+(W-pl-pr)+'" height="'+(H-pt-pb)+'" fill="transparent"/></svg><div class="tip"></div>';
 const svg=box.querySelector('svg'),tip=box.querySelector('.tip'),vl=box.querySelector('.vl'),ov=box.querySelector('.ov');let pty='mouse';
 const show=e=>{const bb=svg.getBoundingClientRect();const px=(e.clientX-bb.left)*W/bb.width;let i=hb?Math.floor((px-pl)/cw):Math.round((px-pl)/cw);i=Math.max(0,Math.min(n-1,i));tip.innerHTML='<b>'+mlong(ms[i])+'</b><br>'+ss.map((s,si)=>'<span style="color:'+(s.color||PAL[si%PAL.length])+'">●</span> '+esc(s.name)+': <b>'+full(s.v[i],t.fmt)+'</b>').join('<br>');const sx=x(i)*bb.width/W,tw=tip.offsetWidth||170;tip.style.left=(sx+14+tw>bb.width?Math.max(0,sx-tw-14):sx+14)+'px';tip.style.top='6px';tip.style.opacity=1;vl.setAttribute('x1',x(i));vl.setAttribute('x2',x(i));vl.setAttribute('opacity',1);};
 ov.addEventListener('pointermove',show);ov.addEventListener('pointerdown',e=>{pty=e.pointerType;show(e);});ov.addEventListener('pointerleave',()=>{tip.style.opacity=0;vl.setAttribute('opacity',0);});
 if(t.route){ov.style.cursor='pointer';ov.addEventListener('click',()=>{if(pty==='mouse')route(t.route);});}}
function groupBy(rows,by,val){const g={};(rows||[]).forEach(r=>{const k=(typeof by==='function'?by(r):r[by])||'Not set';g[k]=(g[k]||0)+(val?num(typeof val==='function'?val(r):r[val]):1);});return Object.entries(g).sort((a,b)=>b[1]-a[1]);}
function hl(k){if(!DN)return;qa('#dc .sg').forEach(s=>{s.style.opacity=k==null||s.dataset.k===k?1:.22;});qa('#dc .dl div').forEach(d=>d.classList.toggle('hi',d.dataset.k===k));const it=k==null?null:DN.e.find(x=>x[0]===k);q('#dv').textContent=fmt(it?it[1]:DN.tot,DN.d.fmt);const lb=it?it[0]:(DN.d.center||'total');q('#dk').textContent=(lb.length>16?lb.slice(0,15)+'…':lb).toUpperCase();}
async function donut(quiet){const d=C.donut;if(!d)return;q('#dt').textContent=d.title;const rows=await ds(d.ds);if(!rows){q('#dc').innerHTML='<div class="em">No access</div>';return;}let e=groupBy(d.filter?rows.filter(d.filter):rows,d.by,d.val);if(d.order)e.sort((a,b)=>d.order.indexOf(a[0])-d.order.indexOf(b[0]));if(e.length>8){const o=e.slice(7).reduce((a,x)=>a+x[1],0);e=e.slice(0,7).concat([['Other',o]]);}
 const tot=e.reduce((a,x)=>a+x[1],0);q('#dn').textContent=e.length?e.length+' groups':'';if(!tot){DN=null;q('#dc').innerHTML='<div class="em">No data yet</div>';return;}DN={d,e,tot};const r=58,c=2*Math.PI*r;let off=0,segs='';const cl=(k,i)=>(d.colors&&d.colors[k])||PAL[i%PAL.length];
 e.forEach(([k,v],i)=>{const l=Math.max(v/tot*c-2,0.1),col=cl(k,i);segs+='<circle class="sg" data-k="'+esc(k)+'" cx="75" cy="75" r="'+r+'" fill="none" stroke="'+col+'" stroke-width="16" stroke-dasharray="'+l+' '+(c-l)+'" stroke-dashoffset="'+(-off)+'" transform="rotate(-90 75 75)" style="--g:'+col+'">'+(quiet?'':'<animate attributeName="stroke-dasharray" from="0 '+c+'" to="'+l+' '+(c-l)+'" dur="1s" fill="freeze"/>')+'</circle>';off+=v/tot*c;});
 q('#dc').innerHTML='<div class="dw"><svg viewBox="0 0 150 150"><circle cx="75" cy="75" r="'+r+'" fill="none" stroke="var(--track)" stroke-width="16"/>'+segs+'<text id="dv" class="dtv" x="75" y="73" text-anchor="middle">'+fmt(tot,d.fmt)+'</text><text id="dk" class="dtl" x="75" y="90" text-anchor="middle">'+esc((d.center||'TOTAL').toUpperCase())+'</text></svg><div class="dl">'+e.map(([k,v],i)=>'<div data-k="'+esc(k)+'"><i style="background:'+cl(k,i)+'"></i><span title="'+esc(k)+'">'+esc(k)+'</span><b>'+fmt(v,d.fmt)+'</b><em>'+(v/tot*100).toFixed(v/tot<.01?1:0)+'%</em></div>').join('')+'</div></div>';
 qa('#dc .sg').forEach(s=>{s.addEventListener('pointerenter',()=>hl(s.dataset.k));s.addEventListener('pointerleave',()=>hl(null));});
 qa('#dc .dl div').forEach(el=>{el.addEventListener('pointerenter',()=>hl(el.dataset.k));el.addEventListener('pointerleave',()=>hl(null));if(d.route)el.onclick=()=>{const k=el.dataset.k;if(k==='Other'||k==='Not set'||typeof d.by!=='string')return route([d.route[0],d.route[1]||{}]);route([d.route[0],Object.assign({},d.route[1]||{},{[d.by]:k})]);};});}
async function bars(quiet){const b=C.bars;if(!b)return;q('#bt').textContent=b.title;const rows=await ds(b.ds);if(!rows){q('#bc').innerHTML='<div class="em">No access</div>';return;}const all=groupBy(b.filter?rows.filter(b.filter):rows,b.by,b.val).filter(x=>x[0]!=='Not set'||b.keepNotSet);const e=all.slice(0,b.top||8);q('#bn').textContent=all.length?(e.length<all.length?'Top '+e.length+' of '+all.length:all.length+' total'):'';if(!e.length){q('#bc').innerHTML='<div class="em">No data yet</div>';return;}
 const mx=e[0][1]||1,tot=all.reduce((a,x)=>a+x[1],0)||1;
 q('#bc').innerHTML='<div class="br">'+e.map(([k,v],i)=>'<div class="bi" data-k="'+esc(k)+'" title="'+esc(k)+': '+esc(full(v,b.fmt))+'"><div class="bl"><span><em>'+(i+1)+'</em>'+esc(b.label?b.label(k):k)+'</span><b>'+fmt(v,b.fmt)+(b.fmt==='pct'?'':'<small>'+(v/tot*100).toFixed(0)+'%</small>')+'</b></div><div class="bt"><div class="bf" data-w="'+(v/mx*100).toFixed(1)+'" style="width:'+(quiet?(v/mx*100).toFixed(1):0)+'%;background:linear-gradient(90deg,'+PAL[i%PAL.length]+','+PAL[(i+1)%PAL.length]+')"></div></div></div>').join('')+'</div>';
 if(!quiet)setTimeout(()=>qa('#bc .bf').forEach(el=>el.style.width=el.dataset.w+'%'),60);
 if(b.route)qa('#bc .bi').forEach(el=>el.onclick=()=>route(typeof b.route==='function'?()=>b.route(el.dataset.k):[b.route[0],Object.assign({},b.route[1]||{},typeof b.by==='string'?{[b.by]:el.dataset.k}:{})]));}
async function lst(quiet){const l=C.list;if(!l)return;q('#lt').textContent=l.title;const rows=await ds(l.ds);if(!rows){q('#lc').innerHTML='<div class="em">No access</div>';return;}let r=l.filter?rows.filter(l.filter):rows.slice();if(l.sort)r.sort(l.sort);const total=r.length;r=r.slice(0,l.top||6);const dt=l.dt||C.data[l.ds].dt;
 q('#ln').innerHTML=(total?'<span>'+r.length+' of '+total.toLocaleString()+'</span>':'')+'<a class="va" role="link" tabindex="0">View all →</a>';q('#ln .va').onclick=()=>route(l.route||[dt,{}]);
 if(!r.length){q('#lc').innerHTML='<div class="em">'+esc(l.empty||'Nothing here — all clear ✓')+'</div>';return;}
 q('#lc').innerHTML='<div class="ls">'+r.map((x,i)=>'<div class="lr'+(quiet?'':' tbf')+'" style="animation-delay:'+(i*50)+'ms" data-n="'+esc(x.name)+'"><div><div class="l1">'+esc(l.l1(x))+'</div><div class="l2">'+esc(l.l2?l.l2(x):'')+'</div></div><div class="lv">'+(l.v?esc(l.v(x)):'')+(l.pill&&l.pill(x)?'<br><span class="pill">'+esc(l.pill(x))+'</span>':'')+'</div></div>').join('')+'</div>';
 qa('#lc .lr').forEach(el=>el.onclick=()=>frappe.set_route('Form',dt,el.dataset.n));}
async function counts(){const ks=Object.keys(C.data);const rs=await Promise.all(ks.map(k=>ds(k)));const n=rs.reduce((a,r)=>a+(r?r.length:0),0);q('#rc').textContent=n.toLocaleString()+' records · '+ks.length+' source'+(ks.length>1?'s':'');}
function shell(){const P=(id,cls)=>'<div class="p"><div class="ph"><span class="pt" id="'+id+'t"></span><span class="pn" id="'+id+'n"></span></div><div'+(cls?' class="'+cls+'"':'')+' id="'+id+'c"><div class="em">Loading…</div></div>'+(id==='t'?'<div class="smr" id="tsm"></div>':'')+'</div>';
 q('.tb').innerHTML='<div class="hd"><div class="hl"><div class="ttl">'+esc(C.title)+'</div><div class="sub">'+esc(C.subtitle||'')+'</div><div class="meta"><span class="chip" id="cd"></span><span class="chip" id="rc">Loading data…</span></div></div><div class="ctl"><div class="live"><span class="dot"></span><span id="st">Live</span><span class="sep">·</span><span id="ut">connecting…</span></div><div class="btns"><select class="ib fcp-co" id="co" title="Company" aria-label="Company"></select><button class="ib" id="rf" type="button" title="Refresh now" aria-label="Refresh now"><svg viewBox="0 0 36 36"><circle class="rg0" cx="18" cy="18" r="15"/><circle class="rg" id="rg" cx="18" cy="18" r="15"/><path class="ri" d="M24 18a6 6 0 1 1-1.8-4.3M22.6 10.6v3.4h-3.4"/></svg><span id="nx">60s</span></button><button class="ib" id="ap" type="button"></button><div class="seg" id="th" role="group" aria-label="Theme"><button type="button" data-m="auto" title="Follow the ERPNext / device theme">Auto</button><button type="button" data-m="light">Light</button><button type="button" data-m="dark">Dark</button></div></div></div></div>'
 +'<div class="kp" id="kp"></div>'
 +(C.trend||C.donut?'<div class="gr">'+(C.trend?P('t','ch').replace('<span class="pn" id="tn"></span>','<span class="lg" id="tl"></span>'):'')+(C.donut?P('d'):'')+'</div>':'')
 +(C.bars||C.list?'<div class="gr2">'+(C.bars?P('b'):'')+(C.list?P('l'):'')+'</div>':'')
 +'<div class="ft">Updates automatically every minute · pauses while the dashboard is off screen · tap any figure to open its records</div>';}
const TB=q('.tb');
function sysTheme(){const a=document.documentElement.getAttribute('data-theme');if(a==='dark'||a==='light')return a;return window.matchMedia&&matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';}
function applyTheme(){const m=LS.get('theme','auto');TB.dataset.th=m==='auto'?sysTheme():m;qa('#th button').forEach(b=>b.classList.toggle('on',b.dataset.m===m));}
function status(){TB.classList.toggle('off',offline);TB.classList.toggle('paused',paused);q('#st').textContent=offline?'Connection issue · showing last data':paused?'Auto-refresh paused':'Live';q('#ap').innerHTML=paused?'<svg viewBox="0 0 24 24"><path d="M8 5l11 7-11 7z" fill="currentColor"/></svg>Resume':'<svg viewBox="0 0 24 24"><path d="M9 5v14M15 5v14" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/></svg>Pause';q('#ap').title=paused?'Resume auto-refresh (every minute)':'Pause auto-refresh';}
function ring(left){const c=2*Math.PI*15,rg=q('#rg');if(!rg)return;rg.style.strokeDasharray=c;rg.style.strokeDashoffset=paused?c:c*(1-left/REFRESH);q('#nx').textContent=busy?'…':paused?'Off':left+'s';}
async function refresh(quiet,force){if(busy)return;busy=true;TB.classList.add('busy');ring(0);offline=false;T=frappe.datetime.get_today();try{C=MK();}catch(e){console.warn('future cockpit config',e);}FORCE=!!force;forced=new Set();
 q('#cd').textContent=new Date().toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short',year:'numeric'});
 try{await Promise.all([kpis(quiet),trend(quiet),donut(quiet),bars(quiet),lst(quiet)]);await counts();}catch(e){console.warn('future cockpit dash',e);}
 FORCE=false;last=Date.now();busy=false;TB.classList.remove('busy');q('#ut').textContent='Updated '+new Date().toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'});status();ring(REFRESH);}
const onTheme=()=>applyTheme();const onAuto=()=>{paused=LS.get('auto','on')==='off';status();ring(Math.max(0,Math.ceil(REFRESH-(Date.now()-last)/1000)));};
const vis=()=>!document.hidden&&HOST.getClientRects().length>0;
const onVis=()=>{if(vis()&&!paused&&!busy&&last&&Date.now()-last>=REFRESH*1000)refresh(true,false);};
let mo,ro,mq,rt,timer;
function cleanup(){clearInterval(timer);mo&&mo.disconnect();ro&&ro.disconnect();mq&&mq.removeEventListener&&mq.removeEventListener('change',onTheme);window.removeEventListener('fcp-theme',onTheme);window.removeEventListener('fcp-auto',onAuto);document.removeEventListener('visibilitychange',onVis);window.removeEventListener('fcp-company',fcpOnCo);}
C=MK();shell();applyTheme();status();const TW=window.__futureDash=window.__futureDash||{};function fcpSetCo(co){const L=TW.list||[];const c=L.find(x=>x.name===co)||L[0];TW.co=c?c.name:'';TW.cur=c?c.currency:'';LS.set('company',TW.co);}function fcpFill(){const s=q('#co');if(!s)return;const L=TW.list||[];s.innerHTML=L.map(c=>'<option value="'+esc(c.name)+'">'+esc(c.abbr||c.name)+'</option>').join('');s.value=TW.co||'';s.title=TW.co||'';s.style.display=L.length>1?'':'none';s.onchange=()=>{fcpSetCo(s.value);window.dispatchEvent(new Event('fcp-company'));};}function fcpOnCo(){fcpFill();refresh(true,true);}window.addEventListener('fcp-company',fcpOnCo);if(!TW.ready)TW.ready=frappe.xcall('future.dashboards.cockpit.get_companies').then(r=>{TW.list=r.companies||[];fcpSetCo(LS.get('company','')||r.default||'');}).catch(()=>{TW.list=[];});
mo=new MutationObserver(onTheme);mo.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
if(window.matchMedia){mq=matchMedia('(prefers-color-scheme: dark)');mq.addEventListener&&mq.addEventListener('change',onTheme);}
window.addEventListener('fcp-theme',onTheme);window.addEventListener('fcp-auto',onAuto);document.addEventListener('visibilitychange',onVis);
qa('#th button').forEach(b=>b.onclick=()=>{LS.set('theme',b.dataset.m);window.dispatchEvent(new Event('fcp-theme'));});
q('#ap').onclick=()=>{LS.set('auto',paused?'on':'off');window.dispatchEvent(new Event('fcp-auto'));if(!LS.get('auto','on')==='off')return;};
q('#rf').onclick=()=>refresh(true,true);
if(window.ResizeObserver){ro=new ResizeObserver(()=>{clearTimeout(rt);rt=setTimeout(()=>{balance();const el=q('#tc');const w=el?el.clientWidth:0;if(TR&&w&&Math.abs(w-LW)>8)drawTrend(false);},120);});ro.observe(TB);}
timer=setInterval(()=>{if(HOST.isConnected)seen=true;else{if(seen)cleanup();return;}if(!last)return;const left=Math.max(0,Math.ceil(REFRESH-(Date.now()-last)/1000));if(!busy)ring(left);if(paused||busy)return;if(left<=0&&vis())refresh(true,false);},1000);
TW.ready.then(()=>{fcpFill();refresh(false,false);});
};
