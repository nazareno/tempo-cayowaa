// O tempo na Cayowaá - station current observations. No key in source or logs.
const STATION = 'ISOPAU402';
const ORIGIN = 'https://nazareno.github.io';
const KEY = 'current-v1';
const TTL = 5 * 60 * 1000;
const HEADERS = {'Content-Type':'application/json; charset=utf-8','Access-Control-Allow-Origin':'*','Access-Control-Allow-Methods':'GET, OPTIONS','Access-Control-Allow-Headers':'Accept','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'};
const json = (value,status=200) => new Response(JSON.stringify(value),{status,headers:HEADERS});
const number = v => typeof v==='number' && Number.isFinite(v) ? v : null;
let inFlight = null;
let memo = null;

async function readStation(env) {
  if (!env.WU_API_KEY) throw new Error('missing credential');
  const url = new URL('https://api.weather.com/v2/pws/observations/current');
  for (const [key,value] of Object.entries({stationId:STATION,format:'json',units:'m',numericPrecision:'decimal',apiKey:env.WU_API_KEY})) url.searchParams.set(key,value);
  const response = await fetch(url.toString(),{headers:{Accept:'application/json'},signal:AbortSignal.timeout(12000),redirect:'error'});
  if (!response.ok) throw new Error('station unavailable');
  const payload = await response.json();
  const rows = Array.isArray(payload.observations)?payload.observations:[];
  const valid = rows.filter(o=>o.stationID===STATION && number(o.epoch)>0 && number(o.metric?.temp)!==null && o.epoch<=Date.now()/1000+300).sort((a,b)=>b.epoch-a.epoch);
  if (!valid.length) throw new Error('no observation');
  const o=valid[0];
  return {station:STATION,epoch:o.epoch,temp:o.metric.temp,feel:number(o.metric.heatIndex),humidity:number(o.humidity),wind:number(o.metric.windSpeed),qc:number(o.qcStatus),fetchedAt:Date.now()};
}
async function getCached(env) {
  let stored=null;
  try { stored=await env.LIVE_CACHE.get(KEY,{type:'json',cacheTtl:30}); } catch (_) {}
  // Keep the latest retrieval attempt if an edge cache is lagging behind.
  if (memo && (!stored || memo.attemptedAt>stored.attemptedAt)) return memo;
  return stored;
}
async function save(env,value) {
  memo=value;
  try { await env.LIVE_CACHE.put(KEY,JSON.stringify(value)); } catch (_) { console.warn('KV write unavailable'); }
  return value;
}
async function getReading(env) {
  const cached=await getCached(env);
  if (cached && Date.now()-cached.attemptedAt<TTL) return cached;
  if (inFlight) return inFlight;
  inFlight=(async()=>{
    const attemptedAt=Date.now();
    try {
      const next=await readStation(env);
      // A delayed or out-of-order API response must not replace a newer measurement.
      const data=cached?.data?.epoch>next.epoch?cached.data:next;
      return await save(env,{attemptedAt,data,status:'ok'});
    } catch (_) {
      console.warn('Station observation unavailable');
      return await save(env,{attemptedAt,data:cached?.data??null,status:'fallback'});
    }
  })();
  try { return await inFlight; } finally { inFlight=null; }
}
const liveWorker = {
  async fetch(request,env,ctx) {
    const url=new URL(request.url);
    if (url.pathname!=='/' && url.pathname!=='/current') return json({error:'not found'},404);
    if (request.method==='OPTIONS') return new Response(null,{status:204,headers:HEADERS});
    if (request.method!=='GET') return json({error:'method not allowed'},405);
    // Fixed, read-only public station endpoint; caller cannot select a station or upstream URL.
    const origin=request.headers.get('Origin');
    // Public read-only station data; no credentials are returned.
    const value=await getReading(env);
    if (!value.data) return json({station:STATION,status:'unavailable',attemptedAt:value.attemptedAt},503);
    return json({...value.data,status:value.status,attemptedAt:value.attemptedAt});
  },
  async scheduled(event,env,ctx) {
    await getReading(env);
  }
};

// Independent of GitHub Actions: cron audit persisted for 30 days in Workers KV.
const MON_PREFIX='monitor-v1:', MON_START='monitor-v1-start';
const FIVE=300000, DAY=86400000, GRACE=10*60000;
const MON_BASELINE=Date.parse('2026-12-25T04:40:00Z');
const SITE='https://nazareno.github.io/tempo-cayowaa/';
const RUNS='https://api.github.com/repos/nazareno/tempo-cayowaa/actions/workflows/publish.yml/runs?branch=main&event=schedule&per_page=100';
const dayKey=t=>new Date(t).toISOString().slice(0,10);
const sampleKey=t=>MON_PREFIX+dayKey(t)+':'+t;
const dateNumber=v=>{const n=Date.parse(v);return Number.isFinite(n)?n:null;};
async function githubProbe(env){
  try{
    const r=await fetch(RUNS,{headers:{'Accept':'application/vnd.github+json','User-Agent':'Cayowaa-monitor/1.0','X-GitHub-Api-Version':'2022-11-28',...(env.GH_READ_TOKEN?{Authorization:'Bearer '+env.GH_READ_TOKEN}:{})},redirect:'error',signal:AbortSignal.timeout(12000)});
    if(!r.ok)return {status:r.headers.get('x-ratelimit-remaining')==='0'?'limite API (HTTP '+r.status+')':'HTTP '+r.status,runs:[]};
    const p=await r.json();if(!Array.isArray(p.workflow_runs))throw Error('invalid');
    return {status:'ok',runs:p.workflow_runs.filter(x=>x.event==='schedule'&&x.head_branch==='main').map(x=>({id:Number(x.id),created:dateNumber(x.created_at),started:dateNumber(x.run_started_at),updated:dateNumber(x.updated_at),state:String(x.status),result:x.conclusion?String(x.conclusion):null})).filter(x=>Number.isSafeInteger(x.id)&&x.created).sort((a,b)=>b.created-a.created)};
  }catch(_){return {status:'consulta indisponível',runs:[]};}
}
function readBuild(html){
  const m=html.match(/class="av-snapshot"[^>]*>\s*<span>Gráficos:\s*(\d{1,2})\s+([a-zç]+)\.?\s+(\d{4})<\/span>\s*<span>(\d{1,2})h(\d{2})/i);
  if(!m)return null;
  const months=['jan','fev','mar','abr','mai','jun','jul','ago','set','out','nov','dez'];
  const mo=months.indexOf(m[2].toLowerCase().slice(0,3));
  if(mo<0)return null;
  // The published label uses the current São Paulo offset (UTC−03).
  return dateNumber(m[3]+'-'+String(mo+1).padStart(2,'0')+'-'+m[1].padStart(2,'0')+'T'+m[4].padStart(2,'0')+':'+m[5]+':00-03:00');
}
async function pagesProbe(slot){
  try{
    const r=await fetch(SITE+'?monitor='+slot,{signal:AbortSignal.timeout(12000),headers:{'Cache-Control':'no-cache'}});
    if(!r.ok)return {status:'HTTP '+r.status,build:null};
    const build=readBuild(await r.text());return {status:build?'ok':'horário não encontrado',build};
  }catch(_){return {status:'consulta indisponível',build:null};}
}
async function audit(event,env){
  const started=Date.now();const slot=Math.floor(event.scheduledTime/FIVE)*FIVE;
  if(!Number.isFinite(slot))return;
  const [live,gh,pages]=await Promise.all([getReading(env).catch(()=>null),githubProbe(env),pagesProbe(slot)]);
  const meta={slot,started,finished:Date.now(),source:live?.data?live.status:'indisponível',epoch:live?.data?.epoch??null,attempt:live?.attemptedAt??null,github:gh.status,latest:gh.runs[0]?.created??null,latestResult:gh.runs[0]?.result??gh.runs[0]?.state??null,page:pages.status,build:pages.build};
  // Key per expected slot: retries and multiple isolates cannot overwrite other slots.
  await env.LIVE_CACHE.put(sampleKey(slot),JSON.stringify({meta,runs:gh.runs}),{metadata:meta,expirationTtl:31*86400});
  if(!await env.LIVE_CACHE.get(MON_START))await env.LIVE_CACHE.put(MON_START,String(slot));
  console.log('Monitor',JSON.stringify(meta));
}
async function auditStatus(env,date){
  const realNow=Date.now();
  const selected=date?Date.parse(date+'T00:00:00-03:00'):null;
  const now=date?Math.min(realNow,selected+DAY-1):realNow,cut=date?selected:now-DAY;
  const dates=[...new Set([dayKey(cut),dayKey(now)])];
  const [startRaw,...lists]=await Promise.all([env.LIVE_CACHE.get(MON_START),...dates.map(d=>env.LIVE_CACHE.list({prefix:MON_PREFIX+d+':',limit:1000}))]);
  const samples=lists.flatMap(x=>x.keys).filter(k=>k.metadata?.slot>=cut&&k.metadata.slot<=now);
  // This exact invocation was a manual dashboard test, not a cron dispatch. Preserve it, but exclude it from reliability metrics.
  const manualTest=samples.find(k=>k.metadata?.started===1798173783230)?.metadata??null;
  const all=samples.filter(k=>k.metadata.started!==1798173783230).sort((a,b)=>a.metadata.slot-b.metadata.slot);
  const latest=all.at(-1);const start=MON_BASELINE;
  const last=latest?await env.LIVE_CACHE.get(latest.name,{type:'json'}):null;
  const completeUntil=now-GRACE;
  const first=start===null?null:Math.ceil(Math.max(start,cut)/FIVE)*FIVE;
  const bySlot=new Map(all.map(k=>[k.metadata.slot,k.metadata]));
  const slots=[];
  if(first!==null)for(let t=first;t<=Math.floor(now/FIVE)*FIVE;t+=FIVE){const x=bySlot.get(t);slots.push(x?{...x,state:'recorded'}:{slot:t,state:t<=completeUntil?'missing':'pending'});}
  const counts={recorded:slots.filter(x=>x.state==='recorded').length,missing:slots.filter(x=>x.state==='missing').length,pending:slots.filter(x=>x.state==='pending').length};
  const checked=last?.meta.finished;const ghStart=first;
  let expected=null,actual=null,ghSuccess=null,expectedSlots=[];
  if(ghStart!==null){
    const until=checked??now;expected=0;
    for(let t=Math.ceil(ghStart/60000)*60000;t<=until;t+=60000)if([11,26,41,56].includes(new Date(t).getUTCMinutes())){expected++;expectedSlots.push(t);}
    if(checked&&last.meta.github==='ok'){
      actual=last.runs.filter(r=>r.created>=ghStart&&r.created<=checked).length;
      ghSuccess=last.runs.filter(r=>r.created>=ghStart&&r.created<=checked&&r.result==='success').length;
    }
  }
  return {now,start,date:date||null,windowStart:first,windowEnd:now,counts,manualTest,github:{expected,expectedSlots,actual,success:ghSuccess,runs:last?.runs??[],checkedAt:checked??null},latest:last?.meta??null,slots};
}
const dt=new Intl.DateTimeFormat('pt-BR',{timeZone:'America/Sao_Paulo',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const fmtTime=v=>Number.isFinite(v)?dt.format(v):'—';
const age=(t,now)=>Number.isFinite(t)?Math.max(0,Math.floor((now-t)/60000))+' min':'—';
const esc=s=>String(s??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function monitorPage(d){
  const x=d.latest,g=d.github,c=d.counts, now=d.now;
  const probeState=x?(now-x.finished>15*60000?'Monitor atrasado':'Monitor ativo'):now>d.start+GRACE?'Sem registro do monitor':'Aguardando primeiro registro';
  const stationState=!x?'Sem registro':x.source!=='ok'?'Fonte com falha':now-x.epoch*1000>15*60000?'Medição atrasada':'Medição recente';
  const chartState=!x?'Sem registro':x.page!=='ok'?'Horário não verificado':now-x.build>45*60000?'Gráficos atrasados':'Gráficos recentes';
  const cells=d.slots.map(s=>'<span class="cell '+(s.state==='recorded'?(s.source==='ok'&&s.github==='ok'&&s.page==='ok'?'ok':'warn'):s.state)+'" title="'+esc(fmtTime(s.slot)+' · '+(s.state==='recorded'?'registrado às '+fmtTime(s.started):s.state==='missing'?'sem registro':'aguardando'))+'"></span>').join('');
  const samples=d.slots.slice().reverse().slice(0,48).map(s=>'<tr><td>'+fmtTime(s.slot)+'</td><td>'+fmtTime(s.started)+'</td><td>'+esc(s.state==='recorded'?s.source:s.state==='missing'?'Sem registro':'Aguardando')+'</td><td>'+fmtTime(s.epoch==null?null:s.epoch*1000)+'</td><td>'+fmtTime(s.build)+'</td><td>'+esc(s.github)+'</td></tr>').join('');
  const runs=g.runs.slice(0,30).map(r=>'<tr><td><a href="https://github.com/nazareno/tempo-cayowaa/actions/runs/'+r.id+'">'+fmtTime(r.created)+'</a></td><td>'+fmtTime(r.started)+'</td><td>'+esc(r.result??r.state)+'</td></tr>').join('');
  const cards=[['Monitor Cloudflare',probeState,x?'Último registro '+fmtTime(x.finished)+' · há '+age(x.finished,now):'Consulta programada a cada 5 min'],['Estação ISOPAU402',stationState,x?'Medição '+fmtTime(x.epoch==null?null:x.epoch*1000)+' · há '+age(x.epoch==null?null:x.epoch*1000,now)+' · tentativa '+fmtTime(x.attempt):'Aguardando dados'],['GitHub Pages',chartState,x?'Dados gerados '+fmtTime(x.build)+' · há '+age(x.build,now):'Aguardando dados']].map(a=>'<article><small>'+esc(a[0])+'</small><strong>'+esc(a[1])+'</strong><p>'+esc(a[2])+'</p></article>').join('');
  const html='<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="300"><title>Monitor · O tempo na Cayowaá</title><style>html{color-scheme:light}body{margin:0;background:#fff;color:#202522;font:14px/1.5 system-ui,sans-serif}main{max-width:1000px;margin:auto;padding:32px 22px;box-sizing:border-box}h1{font-size:clamp(29px,5vw,43px);font-weight:550;line-height:1.1;letter-spacing:-.045em;margin:12px 0}h2{font-size:23px;font-weight:550;letter-spacing:-.035em;margin:30px 0 8px}p{margin:5px 0;color:#626962}a{color:#276653}header{border-bottom:1px solid #dfe3dc;padding-bottom:18px}small{font-size:12px;color:#626962}strong{font-weight:600}nav{display:flex;gap:16px;flex-wrap:wrap}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(215px,1fr));gap:10px;margin-top:16px}article{border:1px solid #dfe3dc;border-radius:9px;padding:15px;display:grid;gap:6px}article strong{font-size:19px;letter-spacing:-.03em}.metrics{display:flex;gap:20px;flex-wrap:wrap;margin:14px 0}.metrics div{min-width:95px}.metrics b{display:block;font-size:28px;font-weight:540;letter-spacing:-.04em}.grid{display:grid;grid-template-columns:repeat(48,minmax(0,1fr));gap:3px;margin:12px 0}.cell{min-height:9px;border-radius:2px;background:#d5d8d1}.ok{background:#6b967a}.warn{background:#e6a655}.missing{background:#b94d3e}.pending{background:#d5d8d1} .legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:#626962}.legend i{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:4px}.table{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;white-space:nowrap}td,th{padding:9px 10px;text-align:left;border-bottom:1px solid #e3e6e1;font-size:12px}th{color:#626962;font-weight:600}footer{border-top:1px solid #dfe3dc;margin-top:25px;padding:16px 0;font-size:12px;color:#626962}@media(max-width:500px){main{padding:20px 14px}.grid{grid-template-columns:repeat(24,minmax(0,1fr))}}</style></head><body><main><header><nav><a href="'+SITE+'">← O tempo na Cayowaá</a><a href="https://github.com/nazareno/tempo-cayowaa/actions">GitHub Actions</a><a href="/status.json">JSON dos registros</a></nav><h1>Confiabilidade da atualização</h1><p>São Paulo · consulta automática a cada 5 minutos · registros desde '+fmtTime(d.start)+'</p></header><div class="cards">'+cards+'</div>'+(d.manualTest?'<p>Teste manual (fora das métricas de cron): '+fmtTime(d.manualTest.started)+' · estação '+esc(d.manualTest.source)+' · gráficos '+esc(d.manualTest.page)+' · GitHub '+esc(d.manualTest.github)+'</p>':'')+'<h2>Monitor · últimas 24 horas</h2><p>Um quadrado a cada 5 minutos; ausência após 10 min de tolerância. Registros armazenados por 31 dias.</p><form action="/status.json" method="get"><label>Consultar arquivo diário (JSON): <input type="date" name="date" required></label> <button type="submit">Abrir</button></form><div class="metrics"><div><b>'+c.recorded+'</b><small>Registrados</small></div><div><b>'+c.missing+'</b><small>Sem registro</small></div><div><b>'+c.pending+'</b><small>Aguardando</small></div><div><b>'+(c.recorded+c.missing?Math.round(c.recorded*1000/(c.recorded+c.missing))/10+'%':'—')+'</b><small>Cobertura</small></div></div><div class="grid" aria-label="Histórico de consultas do monitor">'+cells+'</div><div class="legend"><span><i class="ok"></i>Consulta registrada</span><span><i class="warn"></i>Falha ou resposta parcial</span><span><i class="missing"></i>Sem registro</span><span><i class="pending"></i>Aguardando</span></div><h2>GitHub Actions · agendamento de 15 min</h2><p>Execuções de cron previstas versus criadas, desde o início da janela do monitor. Consulta: '+esc(x?.github)+' · '+fmtTime(g.checkedAt)+'.</p><div class="metrics"><div><b>'+esc(g.expected)+'</b><small>Previstas</small></div><div><b>'+esc(g.actual)+'</b><small>Criadas</small></div><div><b>'+esc(g.success)+'</b><small>Bem-sucedidas</small></div><div><b>'+esc(g.expected===null||g.actual===null?null:g.expected-g.actual)+'</b><small>Diferença*</small></div></div><p>* Comparação de contagens, não de identidade: o GitHub não expõe o horário de cron original de cada execução; atrasos podem alterar a janela. Disparos manuais e pushes não contam. A lista abaixo inclui execuções anteriores ao monitor e mostra até 30 das últimas agendadas.</p><div class="table"><table><thead><tr><th>Criação</th><th>Início real</th><th>Resultado</th></tr></thead><tbody>'+runs+'</tbody></table></div><h2>Registros recentes</h2><div class="table"><table><thead><tr><th>Esperado</th><th>Executado</th><th>Fonte</th><th>Medição</th><th>Gráficos</th><th>GitHub API</th></tr></thead><tbody>'+samples+'</tbody></table></div><footer>Monitor independente do GitHub Actions, executado no Worker da leitura ao vivo. A ausência de registro não distingue falha do cron de falha de gravação. Horários locais; atraso da estação &gt; 15 min, gráficos &gt; 45 min. Não contém credenciais.</footer></main></body></html>';
  return new Response(html,{headers:{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'}});
}

// Recent historical readings; served live independently of Pages deployments.
const RECENT_KEY='recent-weather-v1', RECENT_TTL=10*60000;
let recentMemo=null,recentFlight=null;
const dateSP=()=>new Intl.DateTimeFormat('en-CA',{timeZone:'America/Sao_Paulo',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
async function recentUpstream(env,path,kind){
 const u=new URL('https://api.weather.com'+path);
 for(const [k,v] of Object.entries({stationId:STATION,format:'json',units:'m',numericPrecision:'decimal',apiKey:env.WU_API_KEY}))u.searchParams.set(k,v);
 const response=await fetch(u.toString(),{headers:{Accept:'application/json'},signal:AbortSignal.timeout(12000),redirect:'error'});
 if(!response.ok)throw Error('source unavailable');
 const raw=await response.json(),rows=raw[kind==='daily'?'summaries':'observations'];
 if(!Array.isArray(rows)||!rows.length)throw Error('empty source');
 const map=new Map();
 for(const o of rows){
  const stamp=o.obsTimeLocal,m=o.metric; if(o.stationID!==STATION||typeof stamp!=='string'||!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(stamp)||!m||!Number.isFinite(o.epoch)||o.epoch>Date.now()/1000+300)continue;
  const date=stamp.slice(0,10),hour=Number(stamp.slice(11,13)),partial=Number(stamp.slice(14,16))<58;
  const d={date,stamp,epoch:o.epoch,qc:number(o.qcStatus),lo:number(m.tempLow),hi:number(m.tempHigh),mean:number(m.tempAvg),feelLo:number(m.heatindexLow),feelHi:number(m.heatindexHigh),feelMean:number(m.heatindexAvg),humLo:number(o.humidityLow),humMean:number(o.humidityAvg),windMean:number(m.windspeedAvg),gust:number(m.windgustHigh),rain:number(m.precipTotal),time:stamp.slice(11,16)};
  if(!Number.isFinite(d.mean))continue;
  if(kind==='hourly'){d.hour=hour;d.partial=partial;d.x=hour+(partial?(Number(stamp.slice(14,16))+1)/120:.5);}
  const key=kind==='hourly'?date+':'+hour:date,old=map.get(key);if(!old||d.epoch>=old.epoch)map.set(key,d);
 }
 if(!map.size)throw Error('no valid readings');
 return [...map.values()].sort((a,b)=>a.epoch-b.epoch);
}
async function getRecent(env){
 let cached=null;try{cached=await env.LIVE_CACHE.get(RECENT_KEY,{type:'json',cacheTtl:30});}catch(_){}
 if(recentMemo&&(!cached||recentMemo.attemptedAt>cached.attemptedAt))cached=recentMemo;
 if(cached&&Date.now()-cached.attemptedAt<RECENT_TTL)return cached;
 if(recentFlight)return recentFlight;
 recentFlight=(async()=>{
  const attemptedAt=Date.now(),results=await Promise.allSettled([recentUpstream(env,'/v2/pws/observations/hourly/7day','hourly'),recentUpstream(env,'/v2/pws/dailysummary/7day','daily')]);
  const next={station:STATION,attemptedAt,asOf:dateSP()};
  for(const [i,k] of ['hourly','daily'].entries()){
   const a=results[i],old=cached?.[k]||[], fresh=a.status==='fulfilled'?a.value:[];
   const records=new Map(old.map(x=>[k==='hourly'?x.date+':'+x.hour:x.date,x]));
   for(const x of fresh){const id=k==='hourly'?x.date+':'+x.hour:x.date;if(!records.has(id)||records.get(id).epoch<=x.epoch)records.set(id,x);}
   const cutoff=new Date(Date.now()-8*86400000).toISOString().slice(0,10);
   next[k]=[...records.values()].filter(x=>x.date>=cutoff&&x.date<=next.asOf).sort((a,b)=>a.epoch-b.epoch);
   next[k+'Status']=a.status==='fulfilled'?'ok':'fallback';next[k+'FetchedAt']=a.status==='fulfilled'?attemptedAt:cached?.[k+'FetchedAt']??null;
  }
  recentMemo=next;try{await env.LIVE_CACHE.put(RECENT_KEY,JSON.stringify(next),{expirationTtl:9*86400});}catch(_){}
  return next;
 })();try{return await recentFlight;}finally{recentFlight=null;}
}
async function recentEndpoint(request,env){
 if(request.method==='OPTIONS')return new Response(null,{status:204,headers:HEADERS});
 if(request.method!=='GET')return json({error:'method not allowed'},405);
 // Public read-only observations; CORS is allowed for the public dashboard.
 const d=await getRecent(env);return json(d,d.hourly.length||d.daily.length?200:503);
}


// Daily forecast, independent of Pages builds; retain the last valid response.
const FC_KEY='daily-forecast-v1', FC_TTL=30*60000;
let fcMemo=null,fcFlight=null;
async function getForecast(env){
 let cached=null;try{cached=await env.LIVE_CACHE.get(FC_KEY,{type:'json',cacheTtl:30});}catch(_){}
 if(fcMemo&&(!cached||fcMemo.attemptedAt>cached.attemptedAt))cached=fcMemo;
 if(cached&&cached.asOf===dateSP()&&Date.now()-cached.attemptedAt<(cached.status==='ok'?FC_TTL:TTL))return cached;
 if(fcFlight)return fcFlight;
 fcFlight=(async()=>{
  const attemptedAt=Date.now(),asOf=dateSP();let next;
  try{
   if(!env.WU_API_KEY)throw Error('missing credential');
   const u=new URL('https://api.weather.com/v3/wx/forecast/daily/5day');
   for(const [k,v] of Object.entries({geocode:"-23.541,-46.686",language:'pt-BR',units:'m',format:'json',apiKey:env.WU_API_KEY}))u.searchParams.set(k,v);
   const res=await fetch(u.toString(),{headers:{Accept:'application/json'},signal:AbortSignal.timeout(12000),redirect:'error'});
   if(!res.ok)throw Error('forecast unavailable');
   const p=await res.json(),speeds=p.daypart?.[0]?.windSpeed||[];
   const days=(p.validTimeLocal||[]).map((t,i)=>{const date=t.slice(0,10),w=speeds.slice(2*i,2*i+2).filter(Number.isFinite);return {date,lo:number(p.calendarDayTemperatureMin?.[i]),hi:number(p.calendarDayTemperatureMax?.[i]),rain:number(p.qpf?.[i]),wind:w.length?Math.max(...w):null};}).filter(d=>/^\d{4}-\d{2}-\d{2}$/.test(d.date)&&d.date>=asOf);
   if(days.length<4||days.some(d=>d.date!==asOf&&(!Number.isFinite(d.lo)||!Number.isFinite(d.hi)||d.lo>d.hi)))throw Error('incomplete forecast');
   next={station:STATION,source:'The Weather Company',asOf,attemptedAt,fetchedAt:attemptedAt,status:'ok',days};
  }catch(_){next={station:STATION,source:'The Weather Company',asOf,attemptedAt,fetchedAt:cached?.fetchedAt??null,status:'fallback',days:(cached?.days||[]).filter(d=>d.date>=asOf)};}
  fcMemo=next;try{await env.LIVE_CACHE.put(FC_KEY,JSON.stringify(next),{expirationTtl:7*86400});}catch(_){}return next;
 })();try{return await fcFlight;}finally{fcFlight=null;}
}
async function forecastEndpoint(request,env){
 if(request.method==='OPTIONS')return new Response(null,{status:204,headers:HEADERS});
 if(request.method!=='GET')return json({error:'method not allowed'},405);
 const d=await getForecast(env);return json(d,d.days.length?200:503);
}

// Same-origin live dashboard. Keep the published charts as the base, but hydrate
// current and recent observations on the server, so the first view needs no CORS.
const PAGE_KEY='dashboard-html-v1';
async function dashboardPage(request,env,ctx){
 if(request.method!=='GET')return json({error:'method not allowed'},405);
 const [stored,upstream,live,recent,forecast]=await Promise.all([
  env.LIVE_CACHE.get(PAGE_KEY,{type:'json',cacheTtl:60}).catch(()=>null),
  fetch(SITE,{signal:AbortSignal.timeout(10000),headers:{'Cache-Control':'no-cache'}}).then(async r=>{if(!r.ok)throw Error('pages');const html=await r.text();if(!html.includes('av-current-temp')||!html.includes('av-multiple-grid'))throw Error('invalid page');return {html,build:readBuild(html)||0};}).catch(()=>null),
  getReading(env).catch(()=>null),getRecent(env).catch(()=>null),getForecast(env).catch(()=>null)
 ]);
 const base=upstream&&(!stored||upstream.build>=stored.build)?upstream:stored;
 if(!base)return new Response('Página temporariamente indisponível. Consulte /status.',{status:503,headers:{'Content-Type':'text/plain; charset=utf-8','Cache-Control':'no-store'}});
 if(upstream&&(!stored||upstream.build>stored.build))ctx.waitUntil(env.LIVE_CACHE.put(PAGE_KEY,JSON.stringify(upstream)).catch(()=>{}));
 const current=live?.data?{...live.data,status:live.status,attemptedAt:live.attemptedAt}:null;
 const payload=JSON.stringify({current,recent,forecast}).replace(/</g,'\\u003c');
 let html=base.html.replace('<head>','<head><base href="'+SITE+'"><script>window.__cayowaaBoot='+payload+';</script>');
 html=html.replace("const response=await fetch(LIVE_URL,", "const initial=window.__cayowaaBoot?.current; if(initial)window.__cayowaaBoot.current=null; const response=initial?new Response(JSON.stringify(initial)):await fetch(LIVE_URL,");
 html=html.replace("const response=await fetch(URL,{mode:'cors',cache:'no-store',signal:c.signal});", "const initial=window.__cayowaaBoot?.recent; if(initial)window.__cayowaaBoot.recent=null; const response=initial?new Response(JSON.stringify(initial)):await fetch(URL,{mode:'cors',cache:'no-store',signal:c.signal});");
 if(!html.includes('id="av-forecast-status"')){html=html.replace("<div class=\"av-legend\" aria-label=\"Legenda da linha do tempo\">","<p class=\"av-recent-status\" id=\"av-forecast-status\" aria-live=\"polite\">Previsão: última publicação da página.</p>\n    <div class=\"av-legend\" aria-label=\"Legenda da linha do tempo\">").replace("setWindow();details();draw();scrollToSelected();new ResizeObserver(draw).observe(chart);","setWindow();details();draw();scrollToSelected();new ResizeObserver(draw).observe(chart);\n const fcStatus=root.querySelector('#av-forecast-status'),fcTime=new Intl.DateTimeFormat('pt-BR',{timeZone:'America/Sao_Paulo',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});\n const publishedAt=Date.parse(today+'T'+(root.querySelector('.av-snapshot span:nth-child(2)')?.textContent.match(/(\\d{2})h(\\d{2})/)||[]).slice(1).join(':')+':00-03:00');\n let fcBusy=false,fcLast=0,fcApplied=Number.isFinite(publishedAt)?publishedAt:0,fcRetry;\n function applyForecast(f){\n  if(f.station!=='ISOPAU402'||!Array.isArray(f.days)||!Number.isFinite(f.fetchedAt)||!/^\\d{4}-\\d{2}-\\d{2}$/.test(f.asOf))throw Error('invalid forecast');\n  const days=f.days.filter(d=>/^\\d{4}-\\d{2}-\\d{2}$/.test(d.date)&&d.date>=f.asOf&&d.date>=today);\n  if(!days.length)throw Error('empty forecast');\n  if(f.fetchedAt<fcApplied){fcStatus.textContent='Previsão: publicação da página (mais recente que o cache ao vivo).';return;}\n  const previous=data[selected]?.date,follow=previous===today; if(f.asOf>today)today=f.asOf;\n  const byDay=new Map(allData.filter(d=>d.obs||d.date<=today).map(d=>[d.date,{...d,fc:null}]));\n  if(!byDay.has(today))byDay.set(today,{date:today,obs:null,fc:null});\n  for(const fc of days){const d=byDay.get(fc.date)||{date:fc.date,obs:null,fc:null};d.fc=fc;byDay.set(fc.date,d);}\n  allData.splice(0,allData.length,...[...byDay.values()].sort((a,b)=>a.date.localeCompare(b.date)));\n  fcApplied=f.fetchedAt;setWindow();if(!follow&&previous){const i=data.findIndex(d=>d.date===previous);if(i>=0){selected=i;sel.value=i;}}details();draw();if(follow)scrollToSelected();\n  const stale=Date.now()-f.fetchedAt>45*60000;\n  fcStatus.textContent='Previsão · '+fcTime.format(new Date(f.fetchedAt))+' · '+(f.status==='ok'&&!stale?'ao vivo':'cache / atualização pendente');\n }\n async function refreshForecast(){if(fcBusy||document.hidden)return;fcBusy=true;fcLast=Date.now();const c=new AbortController(),timer=setTimeout(()=>c.abort(),25000);try{const boot=window.__cayowaaBoot?.forecast;if(boot)window.__cayowaaBoot.forecast=null;const r=boot?boot:await fetch('https://tempo-cayowaa-live.nazareno-b98.workers.dev/forecast',{mode:'cors',cache:'no-store',signal:c.signal}).then(x=>{if(!x.ok)throw Error('forecast unavailable');return x.json();});applyForecast(r);clearTimeout(fcRetry);if(r.status!=='ok')fcRetry=setTimeout(refreshForecast,60000);}catch(_){fcStatus.textContent='Previsão · '+(fcApplied>publishedAt?fcTime.format(new Date(fcApplied))+' · última consulta disponível':'última publicação da página')+' · nova tentativa em 1 min';clearTimeout(fcRetry);fcRetry=setTimeout(refreshForecast,60000);}finally{clearTimeout(timer);fcBusy=false;}}\n refreshForecast();setInterval(refreshForecast,30*60000);document.addEventListener('visibilitychange',()=>{if(!document.hidden&&Date.now()-fcLast>=60000)refreshForecast();});\n").replace(" | Previsão: última publicação da página.",'');}
 return new Response(html,{headers:{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'}});
}

export default {
  async fetch(request,env,ctx){
    const path=new URL(request.url).pathname;
    if(path==='/dashboard')return dashboardPage(request,env,ctx);
    if(path==='/recent')return recentEndpoint(request,env);
    if(path==='/forecast')return forecastEndpoint(request,env);
    if(path==='/status'||path==='/status.json'){
      if(request.method!=='GET')return json({error:'method not allowed'},405);
      const date=new URL(request.url).searchParams.get('date');
      if(date&&(path!=='/status.json'||!/^\d{4}-\d{2}-\d{2}$/.test(date)||!Number.isFinite(Date.parse(date+'T00:00:00-03:00'))||Date.parse(date+'T00:00:00-03:00')>Date.now()||Date.parse(date+'T00:00:00-03:00')<Date.now()-32*DAY))return json({error:'invalid date; use YYYY-MM-DD in last 31 days'},400);
      try{const d=await auditStatus(env,date);return path==='/status.json'?json(d):monitorPage(d);}catch(_){return json({error:'monitor unavailable'},503);}
    }
    return liveWorker.fetch(request,env,ctx);
  },
  async scheduled(event,env,ctx){await Promise.all([audit(event,env),getRecent(env).catch(()=>null),getForecast(env).catch(()=>null)]);}
};
