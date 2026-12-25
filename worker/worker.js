// O tempo na Cayowaá - station current observations. No key in source or logs.
const STATION = 'ISOPAU402';
const ORIGIN = 'https://nazareno.github.io';
const KEY = 'current-v1';
const TTL = 5 * 60 * 1000;
const HEADERS = {'Content-Type':'application/json; charset=utf-8','Access-Control-Allow-Origin':ORIGIN,'Access-Control-Allow-Methods':'GET, OPTIONS','Access-Control-Allow-Headers':'Accept','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'};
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
export default {
  async fetch(request,env,ctx) {
    const url=new URL(request.url);
    if (url.pathname!=='/' && url.pathname!=='/current') return json({error:'not found'},404);
    if (request.method==='OPTIONS') return new Response(null,{status:204,headers:HEADERS});
    if (request.method!=='GET') return json({error:'method not allowed'},405);
    // Fixed, read-only public station endpoint; caller cannot select a station or upstream URL.
    const origin=request.headers.get('Origin');
    if (origin && origin!==ORIGIN) return json({error:'origin not allowed'},403);
    const value=await getReading(env);
    if (!value.data) return json({station:STATION,status:'unavailable',attemptedAt:value.attemptedAt},503);
    return json({...value.data,status:value.status,attemptedAt:value.attemptedAt});
  },
  async scheduled(event,env,ctx) {
    await getReading(env);
  }
};
