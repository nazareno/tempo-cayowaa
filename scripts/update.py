#!/usr/bin/env python3
"""Refresh O tempo na Cayowaá, archive completed days, generate static GitHub Pages site.
No API key is written to disk, to the generated page, or to logs."""
from __future__ import annotations
import datetime as dt
import json, math, os, pathlib, sys, time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / 'data' / 'archive.json'
START = dt.date(2026, 12, 14)
TZ = ZoneInfo('America/Sao_Paulo')
STATION = 'ISOPAU402'
GEO = '-23.541,-46.686'
BASE = 'https://api.weather.com'
DAY = dt.timedelta(days=1)

class FetchError(Exception): pass

def fetch(key, path, **params):
    query = {'format':'json','units':'m','apiKey':key, **params}
    if path.startswith('/v2/pws/'): query['numericPrecision']='decimal'
    url = BASE + path + '?' + urlencode(query)
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={'Accept':'application/json','User-Agent':'AreiaVermelha/1.0'}), timeout=35) as response:
                raw=response.read()
                return json.loads(raw) if raw else {}
        except HTTPError as e:
            status=e.code
            if status==204: return {}
            if status in (400,401,403,404): raise FetchError(f'{path}: HTTP {status}') from None
            if attempt==2: raise FetchError(f'{path}: HTTP {status}') from None
        except (URLError, TimeoutError, ValueError, OSError):
            if attempt==2: raise FetchError(f'{path}: resposta indisponível') from None
        time.sleep(2**attempt)
    raise FetchError(f'{path}: falha de rede')

def daystr(value): return dt.date.fromisoformat(value)
def dates(start,end):
    while start <= end:
        yield start
        start+=DAY

def compact_hour(o):
    stamp=o['obsTimeLocal']; m=o['metric']; h=int(stamp[11:13]); minute=int(stamp[14:16]);
    return {'hour':h,'x':round(h+(0.5 if minute>=58 else (minute+1)/120),3), 'feel':m.get('heatindexAvg'), 'temp':m.get('tempAvg'),'rh':o.get('humidityAvg'),'wind':m.get('windspeedAvg'),'gust':m.get('windgustHigh'), 'qc':o.get('qcStatus',-1), 'partial':minute<58, 'stamp':stamp}

def compact_day(o):
    m=o['metric']; stamp=o['obsTimeLocal'];
    return {'date':stamp[:10], 'lo':m.get('tempLow'), 'hi':m.get('tempHigh'),'mean':m.get('tempAvg'), 'feelLo':m.get('heatindexLow'), 'feelHi':m.get('heatindexHigh'), 'feelMean':m.get('heatindexAvg'),'humLo':o.get('humidityLow'),'humMean':o.get('humidityAvg'),'rain':m.get('precipTotal'),'windMean':m.get('windspeedAvg'),'gust':m.get('windgustHigh'),'qc':o.get('qcStatus',-1),'time':stamp[11:16]}

def merge_hours(dst, rows):
    for o in rows:
        d=o['obsTimeLocal'][:10]; h=compact_hour(o); key=str(h['hour']); bucket=dst.setdefault(d,{})
        old=bucket.get(key)
        if old is None or h['stamp']>=old['stamp']: bucket[key]=h

def merge_days(dst, rows):
    for o in rows:
        a=compact_day(o); old=dst.get(a['date'])
        if old is None or a['time']>=old['time']: dst[a['date']]=a

def backfill_humidity(key, daily, cutoff):
    # One-time migration of completed days that predate the recent endpoint.
    # Use exact daily observations, never substitute daypart or aggregate hourly approximations.
    missing=sorted(daystr(d) for d,a in daily.items() if daystr(d)<=cutoff and ('humLo' not in a or 'humMean' not in a))
    while missing:
        start=missing[0]; end=min(missing[-1],start+30*DAY)
        wanted=[d for d in missing if d<=end]
        q={'stationId':STATION,'startDate':start.strftime('%Y%m%d'),'endDate':end.strftime('%Y%m%d')}
        try:
            rows=fetch(key,'/v2/pws/history/daily',**q).get('observations',[])
        except FetchError as e:
            print(f'Recuperação de umidade histórica adiada: {e}')
            return
        by_date={}
        for o in rows:
            a=compact_day(o)
            old=by_date.get(a['date'])
            if old is None or a['time']>=old['time']:by_date[a['date']]=a
        for d in wanted:
            dd=d.isoformat(); a=by_date.get(dd)
            if a is not None:
                daily[dd].update(humLo=a['humLo'],humMean=a['humMean'])
        print(f'Umidade histórica: {sum(d.isoformat() in by_date for d in wanted)} de {len(wanted)} dias encontrados.')
        missing=[d for d in missing if d>end]

def backfill_hourly_humidity(key, hourly, cutoff):
    # Migrate old compact observations that were stored before relative humidity was retained.
    missing=sorted(daystr(d) for d,hs in hourly.items() if daystr(d)<=cutoff and any('rh' not in h for h in hs.values()))
    while missing:
        start=missing[0]; end=min(missing[-1],start+30*DAY)
        wanted=[d for d in missing if d<=end]
        q={'stationId':STATION,'startDate':start.strftime('%Y%m%d'),'endDate':end.strftime('%Y%m%d')}
        try:
            rows=fetch(key,'/v2/pws/history/hourly',**q).get('observations',[])
        except FetchError as e:
            print(f'Recuperação de umidade horária adiada: {e}');return
        received={};merge_hours(received,rows);found=0
        for d in wanted:
            dd=d.isoformat()
            for hour,h in hourly[dd].items():
                if 'rh' in h:continue
                rh=received.get(dd,{}).get(hour,{}).get('rh')
                h['rh']=rh if finite(rh) and 0<=rh<=100 else None
                if h['rh'] is not None:found+=1
        print(f'Umidade horária histórica: {found} observações recuperadas.')
        missing=[d for d in missing if d>end]

def calm_stats(a,hours):
    complete=[h for h in hours.values() if not h['partial'] and h['wind'] is not None]
    return {**a,'hours':len(complete),'calm':sum(h['wind']<=2 for h in complete)}

def finite(x): return isinstance(x,(int,float)) and math.isfinite(x)

def get_current(j):
    rows=[o for o in j.get('observations',[]) if isinstance(o.get('metric'),dict)]
    if not rows: return None
    o=max(rows,key=lambda o:o.get('epoch') or 0)
    m=o['metric']
    return {'temp':m.get('temp'),'feel':m.get('heatIndex'),'humidity':o.get('humidity'),'wind':m.get('windSpeed'),
            'stamp':o.get('obsTimeLocal'),'epoch':o.get('epoch'),'qc':o.get('qcStatus',-1)}

def get_forecast(j):
    out={};part=j.get('daypart',[{}])[0];speeds=part.get('windSpeed',[])
    for i,t in enumerate(j.get('validTimeLocal',[])):
        idx=lambda name: j.get(name,[None]*len(j['validTimeLocal']))[i]
        w=[v for v in speeds[2*i:2*i+2] if finite(v)]
        out[t[:10]]={'date':t[:10],'lo':idx('calendarDayTemperatureMin'),'hi':idx('calendarDayTemperatureMax'),'rain':idx('qpf'),'wind':max(w) if w else None}
    return out

# --- Prospective microclimate forecast verification (experimental) ---
# Forecasts are archived as retrieved, never backdated to a nominal model run.
FORECAST_DIR = ROOT / 'data' / 'forecasts'
MODELS = {'twc':'The Weather Company','ecmwf':'ECMWF / Open-Meteo','gfs':'GFS / Open-Meteo'}
FIELDS = {'lo':'Temperatura mínima (°C)','hi':'Temperatura máxima (°C)',
          'mean':'Temperatura média (°C)','humLo':'Umidade mínima (%)',
          'humMean':'Umidade média (%)','rain':'Chuva (mm)',
          'windMean':'Vento médio (km/h)','gust':'Rajada (km/h)'}
MIN_TRAIN = 21
MIN_TEST = 14


def vapor_pressure(t, rh):
    if not (finite(t) and finite(rh) and 0<=rh<=100): return None
    return rh/100*6.105*math.exp(17.27*t/(237.7+t))


def apparent(t, rh, wind_kmh):
    """Shade apparent temperature, Steadman form; measured wind is a local proxy for 10 m."""
    e=vapor_pressure(t,rh)
    if e is None or not finite(wind_kmh) or wind_kmh<0:return None
    return round(t+.33*e-.70*(wind_kmh/3.6)-4,2)


def heat_index(t, rh):
    """NOAA Rothfusz with Steadman low-range and humidity adjustments; Celsius in/out."""
    if not finite(t) or not finite(rh) or not 0<=rh<=100:return None
    f=t*1.8+32; r=rh
    simple=(f+61+(f-68)*1.2+r*.094)/2; h=(f+simple)/2
    if h>=80:
        h=-42.379+2.04901523*f+10.14333127*r-.22475541*f*r-.00683783*f*f-.05481717*r*r+.00122874*f*f*r+.00085282*f*r*r-.00000199*f*f*r*r
        if r<13 and 80<=f<=112:h-=(13-r)/4*math.sqrt((17-abs(f-95))/17)
        if r>85 and 80<=f<=87:h+=(r-85)/10*(87-f)/5
    return round((h-32)/1.8,2)


def fetch_model(name, now):
    """Public Open-Meteo model-specific APIs; a failure must not block WU publishing."""
    lat,lon=GEO.split(',')
    q={'latitude':lat,'longitude':lon,'timezone':'America/Sao_Paulo','forecast_days':7,
       'temperature_unit':'celsius','wind_speed_unit':'kmh','precipitation_unit':'mm',
       'hourly':'temperature_2m,relative_humidity_2m,dew_point_2m,precipitation,wind_speed_10m,wind_gusts_10m'}
    url='https://api.open-meteo.com/v1/'+name+'?'+urlencode(q)
    try:
        with urlopen(Request(url,headers={'Accept':'application/json','User-Agent':'TempoCayowaa/1.0'}),timeout=12) as response:
            raw=json.load(response)
        out=compact_model(raw,now)
        if not out['days']:raise ValueError('empty or incomplete forecast')
        print(f'Previsão experimental {name}: {len(out["days"])} dias completos.')
        return out
    except (HTTPError,URLError,TimeoutError,ValueError,OSError,KeyError,TypeError) as exc:
        print(f'Previsão experimental {name} indisponível nesta consulta ({type(exc).__name__}).')
        return None


def compact_model(raw, now):
    """Use complete local days. Rain/gust intervals end at their hourly timestamps."""
    h=raw.get('hourly',{}); times=h.get('time',[])
    fields=('temperature_2m','relative_humidity_2m','dew_point_2m','precipitation','wind_speed_10m','wind_gusts_10m')
    def at(k,i):
        a=h.get(k,[])
        return a[i] if i<len(a) and finite(a[i]) else None
    by_hour={}
    for i,s in enumerate(times):
        try: ts=dt.datetime.fromisoformat(s)
        except (ValueError,TypeError):continue
        if ts.minute!=0 or ts.second!=0:continue
        t,rh,dew,p,w,g=[at(k,i) for k in fields]
        # ECMWF may expose dew point without direct RH. Recover RH consistently.
        if rh is None and finite(t) and finite(dew):
            rh=max(0,min(100,100*vapor_pressure(dew,100)/vapor_pressure(t,100)))
        if not finite(rh) or not 0<=rh<=100:rh=None
        by_hour[ts.replace(tzinfo=None)]=[t,rh,p if finite(p) and p>=0 else None,w if finite(w) and w>=0 else None,g if finite(g) and g>=0 else None]
    def stats(vals):
        if len(vals)!=24 or not all(finite(x) for x in vals):return [None,None,None]
        return [round(min(vals),2),round(sum(vals)/24,2),round(max(vals),2)]
    result={}
    for day in dates(now.date(),now.date()+5*DAY):
        start=dt.datetime.combine(day,dt.time())
        inst=[by_hour.get(start+dt.timedelta(hours=i)) for i in range(24)]
        if not all(x is not None for x in inst):continue
        # A timestamped precipitation amount represents the preceding hour.
        intervals=[by_hour.get(start+dt.timedelta(hours=i+1)) for i in range(24)]
        amounts=[r[2] if r else None for r in intervals]; gusts=[r[4] if r else None for r in intervals]
        lo,mean,hi=stats([r[0] for r in inst]); humlo,hummean,_=stats([r[1] for r in inst])
        windlo,windmean,windmax=stats([r[3] for r in inst]); _,_,gust=stats(gusts)
        feel_lo,feel_mean,feel_hi=stats([heat_index(r[0],r[1]) for r in inst])
        at_lo,at_mean,at_hi=stats([apparent(r[0],r[1],r[3]) for r in inst])
        if lo is None or hi is None:continue
        result[day.isoformat()]={'lo':lo,'hi':hi,'mean':mean,'humLo':humlo,'humMean':hummean,
          'rain':round(sum(amounts),2) if all(finite(x) for x in amounts) else None,
          'windMean':windmean,'windMax':windmax,'gust':gust,
          'feelLo':feel_lo,'feelMean':feel_mean,'feelHi':feel_hi,
          'apparentLo':at_lo,'apparentMean':at_mean,'apparentHi':at_hi}
    # Preserve timestamped hourly model values to allow future hour-by-hour validation.
    # No forecasts for earlier calendar days are stored or used as historical predictions.
    hourly=[[k.isoformat(timespec='minutes'),*[round(v,2) if finite(v) else None for v in vs]]
            for k,vs in sorted(by_hour.items()) if now.date()<=k.date()<=now.date()+6*DAY]
    return {'days':result,'hourly':hourly}


def read_runs(directory=FORECAST_DIR):
    result=[]
    if not directory.exists():return result
    for p in sorted(directory.glob('*.jsonl')):
        for line in p.read_text().splitlines():
            if line.strip():
                r=json.loads(line)
                if r.get('version')==1 and r.get('source') in MODELS:result.append(r)
    return result


def append_runs(sources, now, directory=FORECAST_DIR):
    """Monthly append-only files, one snapshot per changed provider/day. Store retrieval time."""
    directory.mkdir(parents=True,exist_ok=True)
    p=directory/(now.strftime('%Y-%m')+'.jsonl')
    existing=read_runs(directory)
    updates=[]
    last={}
    for r in existing:
        if r['collected_at'][:10]==now.date().isoformat():last[r['source']]=r
    for name,payload in sources.items():
        if not payload or not payload.get('days'):continue
        old=last.get(name)
        if old and old['days']==payload['days'] and old.get('hourly',[])==payload.get('hourly',[]):continue
        updates.append({'version':1,'source':name,'collected_at':now.isoformat(timespec='seconds'),**payload})
    if updates:
        previous=p.read_text() if p.exists() else ''
        tmp=p.with_suffix('.tmp')
        tmp.write_text(previous+''.join(json.dumps(r,separators=(',',':'),allow_nan=False)+'\n' for r in updates))
        tmp.replace(p)
    print(f'Previsões arquivadas: {len(updates)} novas; {len(existing)+len(updates)} no total.')
    return existing+updates


def observation_eligible(date, a, hourly, today):
    # Complete calendar day only, no questionable daily summary, at least 22 completed hourly records.
    hours=hourly.get(date,{})
    complete=sum(not o.get('partial',True) for o in hours.values())
    return date<today and a.get('qc')==1 and a.get('time','')>='23:50' and complete>=22


def evaluation_pairs(runs, archive, today):
    """At most one forecast per source/issue date. Only future target dates (D+1..D+5).
    Compare daily calendar metrics using the latest captured forecast of each issue day.
    """
    latest={}
    for run in runs:
        issue=run['collected_at'][:10]
        k=(run['source'],issue)
        if k not in latest or latest[k]['collected_at']<run['collected_at']:latest[k]=run
    pairs={}
    for (model,issue),r in latest.items():
        for target,pred in r['days'].items():
            lead=(daystr(target)-daystr(issue)).days
            if not 1<=lead<=5:continue
            obs=archive['daily'].get(target)
            if not obs or not observation_eligible(target,obs,archive['hourly'],today):continue
            for field in FIELDS:
                # TWC QPF follows its own 24-hour forecast periods, not guaranteed local-midnight boundaries.
                if field=='rain' and model=='twc':continue
                p=pred.get(field); o=obs.get(field)
                if finite(p) and finite(o):
                    pairs.setdefault((model,lead,field),[]).append({'issue':issue,'target':target,'raw':p,'observed':o,'error':o-p})
    for pp in pairs.values():pp.sort(key=lambda p:(p['issue'],p['target']))
    return pairs


def correction(training):
    if len(training)<MIN_TRAIN:return None
    # Use most recent 90 completed forecast/observation pairs, shrink toward zero, cap extreme adjustments.
    training=training[-90:]; n=len(training)
    return max(-3,min(3,sum(p['error'] for p in training)/(n+10)))


def evaluate(runs,archive,today):
    pairs=evaluation_pairs(runs,archive,today); results=[]
    for (source,lead,field),pp in sorted(pairs.items()):
        n=len(pp); raw_mae=sum(abs(p['error']) for p in pp)/n
        row={'source':source,'lead':lead,'field':field,'n':n,'mae':round(raw_mae,3),
             'bias_observed_minus_forecast':round(sum(p['error'] for p in pp)/n,3),
             'test_n':0,'validated':False,'correction':None}
        # Begin with daily min and max; not a correction for humidity, rainfall or wind.
        if field in ('lo','hi'):
            tests=[]
            for p in pp:
                # At forecast collection time, only observations from earlier, completed days were available.
                b=correction([q for q in pp if q['target']<p['issue']])
                if b is not None:tests.append((abs(p['error']),abs(p['error']-b)))
            row['test_n']=len(tests)
            if tests:
                base=sum(a for a,b in tests)/len(tests); calibrated=sum(b for a,b in tests)/len(tests)
                row.update(test_raw_mae=round(base,3),test_calibrated_mae=round(calibrated,3))
                # Minimum paired holdout checks and material improvement in both absolute and relative terms.
                if len(tests)>=MIN_TEST and base-calibrated>=.1 and calibrated<=.95*base:
                    row.update(validated=True,correction=round(correction(pp),3))
        results.append(row)
    eligible=sum(observation_eligible(d,a,archive['hourly'],today) for d,a in archive['daily'].items())
    unique_targets={p['target'] for pp in pairs.values() for p in pp}
    return {'criteria':{'min_train':MIN_TRAIN,'min_test':MIN_TEST,'target_day_before_issue':True,
                        'minimum_hourly_coverage':22,'qcStatus':1,'minimum_absolute_improvement_c':.1,
                        'minimum_relative_improvement':.05},
            'eligible_observation_days':eligible,'matched_days':len(unique_targets),
            'snapshots':len(runs),'metrics':results}


def experimental_page(report, sources, now, current, live_hours, archive):
    from html import escape
    def f(v,d=1):
        return '—' if not finite(v) else f'{v:.{d}f}'.replace('.',',')
    def dlabel(v):return v[8:10]+'/'+v[5:7]
    css="""html{color-scheme:light}body{font:14px/1.5 system-ui,-apple-system,sans-serif;background:#fff;color:#202522;margin:0}main{max-width:936px;margin:0 auto;padding:30px 24px 48px}a{color:#876044;text-decoration:underline;text-underline-offset:3px}h1{font-size:clamp(29px,5.5vw,45px);font-weight:550;line-height:1.07;letter-spacing:-.054em;margin:18px 0 6px}h2{font-size:22px;font-weight:550;letter-spacing:-.035em;margin:28px 0 8px}p{margin:7px 0 12px}.muted,small{color:#646d64}.status{border-top:1px solid #e0e4dc;border-bottom:1px solid #e0e4dc;display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:16px;padding:15px 0;margin:18px 0 20px}.status strong{font-size:29px;line-height:1.05;font-weight:500;display:block;color:#b25431}.status span{font-size:12px;color:#646d64}.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;font-size:12px}th,td{padding:9px 10px;border-bottom:1px solid #e0e4dc;text-align:right;white-space:nowrap}th:first-child,td:first-child{text-align:left}th{font-weight:550;color:#626962}td:first-child{font-weight:550}.note{background:#f8f7f3;border-left:3px solid #bc7e53;padding:12px 15px;margin:16px 0}.v{font-variant-numeric:tabular-nums;color:#b25431;font-size:31px;font-weight:500}details{margin:12px 0;border-bottom:1px solid #e0e4dc;padding-bottom:12px}summary{cursor:pointer;font-weight:600}footer{border-top:1px solid #e0e4dc;padding-top:13px;margin-top:25px;color:#646d64;font-size:12px}@media(max-width:480px){main{padding:19px 15px 35px}.status{grid-template-columns:1fr 1fr}th,td{padding:8px 7px}}"""
    title='Previsão hiperlocal · O tempo na Cayowaá'
    validated=[m for m in report['metrics'] if m['validated']]
    html=['<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+title+'</title><style>'+css+'</style></head><body><main>',
      '<a href="./">← O tempo na Cayowaá</a><h1>Previsão hiperlocal</h1><p class="muted">ISOPAU402 · Atualizado '+now.strftime('%d/%m/%Y às %Hh%M')+' · São Paulo</p>',
      '<div class="note"><b>'+('Calibração validada para '+str(len(validated))+' combinações de modelo, variável e antecedência.' if validated else 'Fase de coleta e validação.')+'</b> A previsão principal permanece a original da The Weather Company. Os ajustes são experimentais e só aparecem após superar a previsão sem ajuste em dias não usados no treinamento.</div>',
      '<div class="status">'+''.join(f'<div><strong>{v}</strong><span>{label}</span></div>' for label,v in [('Previsões arquivadas',report['snapshots']),('Dias observados aptos',report['eligible_observation_days']),('Dias com previsão e observação',report['matched_days']),('Ajustes validados',len(validated))])+'</div>',
      '<h2>Previsões originais · mínima / máxima</h2><p class="muted">As alternativas são consultadas nas coordenadas da estação. As mínimas e máximas ECMWF/GFS são calculadas das previsões horárias (00h–23h).</p><div class="scroll"><table><thead><tr><th>Modelo</th>']
    future=[(now.date()+i*DAY).isoformat() for i in range(1,6)]
    html.append(''.join(f'<th>{dlabel(d)}</th>' for d in future)+'</tr></thead><tbody>')
    for source,name in MODELS.items():
        row=(sources.get(source) or {}).get('days',{})
        html.append('<tr><td>'+escape(name)+'</td>'+''.join(f'<td>{f(row.get(d,{}).get("lo"))}° / {f(row.get(d,{}).get("hi"))}°</td>' if finite(row.get(d,{}).get('lo')) and finite(row.get(d,{}).get('hi')) else '<td>—</td>' for d in future)+'</tr>')
    html.append('</tbody></table></div><p class="muted">— indica fonte ou campo indisponível nesta consulta. Nenhum dado estimado é substituído silenciosamente por outra fonte.</p>')
    tomorrow=future[0]; html.append('<h2>Amanhã · sensação e umidade</h2><div class="scroll"><table><thead><tr><th>Modelo</th><th>Umidade mín. / méd.</th><th>Índice de calor NOAA mín. / máx.</th><th>AT com vento mín. / máx.</th></tr></thead><tbody>')
    for source in ('ecmwf','gfs'):
        d=(sources.get(source) or {}).get('days',{}).get(tomorrow,{})
        def rng(a,b,suffix):
            return f'{f(d.get(a))}{suffix} / {f(d.get(b))}{suffix}' if finite(d.get(a)) and finite(d.get(b)) else '—'
        html.append(f'<tr><td>{escape(MODELS[source])}</td><td>{rng("humLo","humMean","%")}</td><td>{rng("feelLo","feelHi","°")}</td><td>{rng("apparentLo","apparentHi","°")}</td></tr>')
    html.append('</tbody></table></div><p class="muted">Índices calculados hora a hora com temperatura e umidade previstas; a temperatura aparente (AT) também usa o vento a 10 m do modelo, sem radiação solar direta. Não são equivalentes à sensação térmica fornecida pelo Weather Underground.</p>')
    current=current or {}; at=apparent(current.get('temp'),current.get('humidity'),current.get('wind'))
    html.append('<h2>Temperatura aparente local · Steadman</h2>')
    if at is not None:
        html.append(f'<div class="v">{f(at)} °C</div><p>Temperatura {f(current.get("temp"))} °C · umidade {f(current.get("humidity"))}% · vento {f(current.get("wind"))} km/h</p><small>Medição: {escape(str(current.get("stamp") or "sem horário"))}'+(' · QC sinalizado' if current.get('qc')==0 else '')+'</small>')
    else:html.append('<p class="muted">Leitura instantânea incompleta; sem cálculo.</p>')
    html.append('<p class="muted">AT = T + 0,33e − 0,70v − 4 (v em m/s). O vento do sensor é usado diretamente como aproximação local; sem altura e exposição padronizadas a 10 m, não é o índice meteorológico estrito. A série principal continua a mostrar o índice de calor da estação.</p>')
    html.append('<h2>Validação prospectiva</h2><p>Uma previsão por modelo e data de coleta: a última registrada antes da meia-noite. Só avaliamos D+1 a D+5 e dias encerrados com QC aprovado e pelo menos 22 horas completas. Erro absoluto médio (MAE) menor é melhor; o viés é observação menos previsão.</p>')
    if not report['metrics']:html.append('<p class="muted">Ainda não há pares prospectivos de previsão e observação que atendam a esses critérios. A coleta começou agora; dados ausentes não contam como zero.</p>')
    else:
        html.append('<div class="scroll"><table><thead><tr><th>Modelo</th><th>Antecedência</th><th>Variável</th><th>n</th><th>MAE</th><th>Viés</th></tr></thead><tbody>')
        for row in report['metrics']:
            html.append(f'<tr><td>{escape(MODELS[row["source"]])}</td><td>D+{row["lead"]}</td><td>{escape(FIELDS[row["field"]])}</td><td>{row["n"]}</td><td>{f(row["mae"],2)}</td><td>{f(row["bias_observed_minus_forecast"],2)}</td></tr>')
        html.append('</tbody></table></div><p class="muted">A comparação de MAE entre modelos só é direta quando os dias avaliados são os mesmos. Chuva The Weather Company não é avaliada porque o período de acumulação pode divergir da meia-noite local.</p>')
    html.append('<details><summary>Critérios de calibração automática (mínima e máxima)</summary><p>Correção aditiva do viés, por modelo e antecedência, com retração para zero e limite de ±3 °C. Pelo menos 21 dias de treino, 14 previsões testadas em ordem cronológica sem usar informação posterior à emissão. Exige melhoria de pelo menos 0,1 °C e 5% no MAE dos mesmos dias de teste. A previsão principal não é alterada.</p>')
    if validated:
        html.append('<div class="scroll"><table><thead><tr><th>Modelo</th><th>Antecedência</th><th>Variável</th><th>n teste</th><th>MAE original</th><th>MAE ajustado</th><th>Correção</th></tr></thead><tbody>')
        for m in validated:html.append(f'<tr><td>{escape(MODELS[m["source"]])}</td><td>D+{m["lead"]}</td><td>{escape(FIELDS[m["field"]])}</td><td>{m["test_n"]}</td><td>{f(m["test_raw_mae"],2)}</td><td>{f(m["test_calibrated_mae"],2)}</td><td>{f(m["correction"],2)} °C</td></tr>')
        html.append('</tbody></table></div>')
    else:html.append('<p class="muted">Nenhum ajuste ainda atingiu os critérios.</p>')
    html.append('</details><p><a href="forecast-validation.json">Dados de validação (JSON)</a> · <a href="https://github.com/nazareno/tempo-cayowaa/tree/main/data/forecasts">Arquivo de previsões</a></p><footer>Fontes: Weather Underground / The Weather Company; <a href="https://open-meteo.com/">Open-Meteo</a> (ECMWF e GFS), <a href="https://www.wpc.ncep.noaa.gov/html/heatindex_equation.shtml">NOAA, Heat Index</a> e <a href="https://media.bom.gov.au/social/blog/1153/apparent-feels-like-temperature/">Bureau of Meteorology, temperatura aparente</a>. Dados experimentais, não substituem alertas oficiais.</footer></main></body></html>')
    folder=ROOT/'dist';folder.mkdir(exist_ok=True)
    (folder/'previsao.html').write_text(''.join(html))
    # Also publish validated candidate forecasts with issue timestamp, without changing original timeline.
    candidates=[]
    for m in validated:
        target=(now.date()+m['lead']*DAY).isoformat()
        raw=(sources.get(m['source']) or {}).get('days',{}).get(target,{}).get(m['field'])
        if finite(raw):candidates.append({'source':m['source'],'target':target,'field':m['field'],'raw':raw,'candidate':round(raw+m['correction'],2)})
    report.update(generated_at=now.isoformat(),candidates=candidates,
        available_sources=[k for k,v in sources.items() if v and v.get('days')])
    (folder/'forecast-validation.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')


def forecast_experiment(archive, forecast, now, current, live_hours):
    """Preserve the existing dashboard even if verification or comparison providers fail."""
    sources={'twc':{'days':forecast,'hourly':[]}}
    for name in ('ecmwf','gfs'):
        sources[name]=fetch_model(name,now)
    runs=append_runs(sources,now)
    report=evaluate(runs,archive,now.date().isoformat())
    experimental_page(report,sources,now,current,live_hours,archive)
    return True



def render(archive, recent_days, recent_hours, forecast, now, current=None, experiment=False):
    today=now.date(); dd=today.isoformat(); daily={**archive['daily'],**recent_days}; hourly={**archive['hourly'],**recent_hours}; end=max([today]+[daystr(s) for s in forecast if daystr(s)>=today]);
    data=[]
    for d in dates(START,end):
        key=d.isoformat();a=daily.get(key)
        if a is not None:a=calm_stats(a,hourly.get(key,{}))
        data.append({'date':key,'obs':a if d<=today else None,'fc':forecast.get(key) if d>=today else None})
    cycle=[]
    for d in dates(START,today):
        key=d.isoformat(); hs=hourly.get(key,{}); pts=[[h['x'],h['feel'],h['qc'],h['partial']] for h in sorted(hs.values(),key=lambda h:h['hour']) if finite(h['feel'])]
        rhpts=[[h['x'],h['rh'],h['qc'],h['partial']] for h in sorted(hs.values(),key=lambda h:h['hour']) if finite(h.get('rh')) and 0<=h['rh']<=100]
        # Include empty recent days so "Hoje" cannot accidentally refer to yesterday.
        if pts or rhpts or d>=today-2*DAY: cycle.append({'date':key,'points':pts,'humidityPoints':rhpts})
    if not any(d['points'] for d in cycle): raise FetchError('Sem observações horárias suficientes para publicar.')
    months=['jan.','fev.','mar.','abr.','mai.','jun.','jul.','ago.','set.','out.','nov.','dez.']
    date_label=lambda d:f'{d.day:02d} {months[d.month-1]} {d.year}'
    qc=sum(a.get('qc')==0 for k,a in daily.items() if k<dd); total=sum(k<dd for k in daily)
    template=(ROOT/'dashboard.template.html').read_text()
    safe=lambda obj:json.dumps(obj,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
    current=current or {}
    number=lambda v: f'{v:.1f}'.replace('.',',') if finite(v) else '—'
    stamp=current.get('stamp')
    if stamp:
        # The station provides local time; label it as the measurement, not the fetch.
        try:
            measured=dt.datetime.fromisoformat(stamp)
            current_label=f'Medição em {measured:%d/%m}, às {measured:%Hh%M}'
        except ValueError:
            current_label='Horário da medição indisponível'
    else:
        current_label='Leitura instantânea indisponível'
    if current.get('qc')==0: current_label+=' · qualidade sinalizada'
    epoch=current.get('epoch')
    current_substitutions={
        '__CURRENT_TEMP__':number(current.get('temp')),
        '__CURRENT_FEEL__':number(current.get('feel')),
        '__CURRENT_STAMP__':current_label,
        '__CURRENT_EPOCH__':str(int(epoch)) if finite(epoch) else '',
    }
    substitutions={'__DAILY_DATA__':safe(data),'__HOURLY_DATA__':safe(cycle),'__TODAY__':dd,'__CAPTURE_DATE__':date_label(today),'__CAPTURE_TIME__':now.strftime('%Hh%M'),'__PERIOD__':f'{date_label(START)} — {date_label(end)}','__QUALITY__':f'{qc} de {total} resumos diários encerrados foram sinalizados pelo controle de qualidade e mantidos no gráfico.'}
    # Backward compatible with the previous version while deploying the two files.
    if '__CURRENT_' in template:substitutions.update(current_substitutions)
    for k,v in substitutions.items():
        if k not in template:raise FetchError(f'Template sem marcador {k}')
        template=template.replace(k,v)
    if '__DAILY_DATA__' in template or '__HOURLY_DATA__' in template:raise FetchError('Marcadores não substituídos')
    if experiment:
        template=template.replace('<footer class="av-footer">','<footer class="av-footer"><a href="previsao.html" style="color:#895b3d;text-decoration:underline;text-underline-offset:3px;font-weight:550">Previsão hiperlocal · modelos e validação</a>',1)
    d=ROOT/'dist'; d.mkdir(exist_ok=True); out=d/'index.html'; tmp=out.with_suffix('.tmp');tmp.write_text(template);tmp.replace(out)
    (d/'.nojekyll').write_text('')
    print(f'Site gerado: {len(data)} dias e {len(cycle)} curvas horárias. Consulta {now:%Y-%m-%d %H:%M} (São Paulo).')

def refresh(key):
    now=dt.datetime.now(TZ); today=now.date(); yesterday=today-DAY
    archive=json.loads(ARCHIVE.read_text()); ad,ah=archive['daily'],archive['hourly']; cursor=daystr(archive['through'])+DAY
    # Backfill only dates not covered by the seven-day live window. API accepts ranges of <=31 days.
    cutoff=today-7*DAY
    while cursor<=cutoff:
        end=min(cutoff,cursor+30*DAY); q={'stationId':STATION,'startDate':cursor.strftime('%Y%m%d'),'endDate':end.strftime('%Y%m%d')}
        merge_days(ad, fetch(key,'/v2/pws/history/daily',**q).get('observations',[]));merge_hours(ah,fetch(key,'/v2/pws/history/hourly',**q).get('observations',[]));cursor=end+DAY
    recent_days={};recent_hours={};
    # Current observation is independent of the daily/hourly averages.
    current=None
    try:
        current=get_current(fetch(key,'/v2/pws/observations/current',stationId=STATION))
    except FetchError as e:
        print(f'Leitura instantânea indisponível: {e}')
    merge_days(recent_days,fetch(key,'/v2/pws/dailysummary/7day',stationId=STATION).get('summaries',[]));
    merge_hours(recent_hours,fetch(key,'/v2/pws/observations/hourly/7day',stationId=STATION).get('observations',[]));
    forecast=get_forecast(fetch(key,'/v3/wx/forecast/daily/5day',geocode=GEO,language='pt-BR'))
    if not forecast: raise FetchError('Previsão não disponível; preservando a publicação anterior.')
    # Persist only completed calendar days. The present day and forecast are rebuilt each run.
    for d,a in recent_days.items():
        if daystr(d)<today and (d not in ad or a['time']>=ad[d]['time']):ad[d]=a
    for d,hs in recent_hours.items():
        if daystr(d)<today:
            dst=ah.setdefault(d,{})
            for k,v in hs.items():
                if k not in dst or v['stamp']>=dst[k]['stamp']:dst[k]=v
    archive['through']=yesterday.isoformat();
    # Avoid overwriting historical coverage with a subset returned by the recent endpoint.
    live_days={d:a for d,a in recent_days.items() if d==today.isoformat()};live_hours={d:hs for d,hs in recent_hours.items() if d==today.isoformat()};
    backfill_humidity(key, ad, cutoff)
    backfill_hourly_humidity(key, ah, cutoff)
    experiment=False
    try:
        experiment=forecast_experiment(archive,forecast,now,current,live_hours)
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError) as e:
        print(f'Validação experimental indisponível ({type(e).__name__}); mantendo a previsão original.')
    render(archive,live_days,live_hours,forecast,now,current,experiment)
    # Stable JSON and atomic writes: no unnecessary daily commits.
    payload=json.dumps(archive,ensure_ascii=False,sort_keys=True,separators=(',',':'))+'\n'
    if ARCHIVE.read_text()!=payload:
        tmp=ARCHIVE.with_suffix('.tmp');tmp.write_text(payload);tmp.replace(ARCHIVE)

if __name__=='__main__':
    key=os.environ.get('WU_API_KEY','').strip()
    if not key:sys.exit('Configure o segredo WU_API_KEY antes de executar.')
    try:refresh(key)
    except FetchError as e:sys.exit(f'Atualização cancelada: {e}')
