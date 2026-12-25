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
            'stamp':o.get('obsTimeLocal'),'epoch':o.get('epoch'),'qc':o.get('qcStatus',-1),'elev':m.get('elev')}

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



MICRO_HTML = r'''<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Microclima · O tempo na Cayowaá</title><style>
:root{color-scheme:light;--ink:#26332c;--muted:#718078;--hair:#e3e8e3;--hot:#bf6139;--cool:#387e99;--ref:#628577;--bg:#fff}*{box-sizing:border-box}body{margin:0;background:white;color:var(--ink);font:14px/1.45 system-ui,-apple-system,BlinkMacSystemFont,sans-serif}main{max-width:1000px;margin:auto;padding:32px 32px 48px}a{color:#496f60;text-underline-offset:4px}nav{display:flex;align-items:baseline;flex-wrap:wrap;gap:18px;border-bottom:1px solid var(--hair);padding:0 0 12px;font-size:12px}nav a{text-decoration:none;color:#64786b}nav b{font-weight:600;color:#293c30;border-bottom:2px solid #547761;padding-bottom:12px;margin-bottom:-13px}header{padding-top:26px}h1{font-size:clamp(32px,6vw,47px);letter-spacing:-.055em;font-weight:550;line-height:1.05;margin:0 0 5px}h2{font-size:clamp(19px,3.7vw,24px);font-weight:560;letter-spacing:-.035em;margin:0 0 3px}h3{font-size:12px;font-weight:550;margin:0}.muted,small{color:var(--muted)}.sub{font-size:12px;color:var(--muted);margin:0}.headrow{display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap}.controls{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:21px 0 12px}.metrics{display:flex;gap:3px;flex-wrap:wrap}button,select{font:inherit;font-size:12px;cursor:pointer;color:#5e6f65;border:1px solid var(--hair);background:white;border-radius:5px;padding:6px 9px}button[aria-pressed=true]{border-color:#91ac9b;background:#f0f5f1;color:#2c5140;font-weight:600}button:focus-visible,select:focus-visible{outline:2px solid #4c8577;outline-offset:2px}.stamp{font:11px system-ui;color:var(--muted)}.kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));border-block:1px solid var(--hair);margin:16px 0 25px;padding:13px 0;gap:12px}.kpi{padding:0 5px 0 0;min-width:0}.kpi strong{display:block;font-weight:530;font-size:clamp(22px,5vw,36px);letter-spacing:-.045em;line-height:1.12;font-variant-numeric:tabular-nums;white-space:nowrap}.kpi span{display:block;font-size:11px;color:var(--muted);margin-top:3px}.kpi .detail{font-size:11px;color:#647168;margin-top:3px}.warm{color:var(--hot)}.cool{color:var(--cool)}.sec{margin:28px 0 0;border-top:1px solid var(--hair);padding-top:20px}.legend{display:flex;gap:15px;flex-wrap:wrap;font-size:11px;color:#6c7970;margin:8px 0 4px}.legend i{width:16px;height:2px;display:inline-block;vertical-align:middle;margin-right:5px}.legend .band{height:8px;background:#dbe8df}.chart{display:block;width:100%;overflow:visible}svg text{font:10px system-ui,sans-serif;fill:#718078}svg .grid{stroke:#e6ebe6;stroke-width:1}svg .zero{stroke:#9daea1;stroke-width:1.2}.readout{min-height:28px;border-top:1px solid var(--hair);padding:7px 0;font-size:12px;color:#596d61;font-variant-numeric:tabular-nums}.readout b{color:#293d30}.notice{border-left:2px solid #ad8b65;padding:8px 12px;background:#faf8f4;font-size:12px;color:#6c645a;margin:12px 0}.notice[hidden]{display:none}.profile-note{font-size:11px;color:var(--muted);margin:3px 0 10px}.tablewrap{overflow-x:auto}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:12px}th,td{padding:9px 7px;border-bottom:1px solid var(--hair);text-align:right;white-space:nowrap}th{color:var(--muted);font-size:10px;font-weight:550}th:first-child,td:first-child{text-align:left;white-space:normal}td a{font-weight:550;text-decoration:none}td input[type=checkbox]{accent-color:#608671;margin:0 5px 0 0;vertical-align:middle;cursor:pointer}td .flag{color:#a16d3c}td small{display:block;font-size:10px}.local td{background:#f1f6f1}.bar{display:inline-block;width:46px;height:4px;background:#e6ebe6;vertical-align:middle;margin-left:4px}.bar i{display:block;height:4px;background:#86a596}.num{font-weight:550}.footer{margin-top:30px;border-top:1px solid var(--hair);padding-top:13px;font-size:11px;color:var(--muted)}details{margin-top:16px;font-size:12px;color:#5c6b62}summary{cursor:pointer;font-weight:550;color:#40584a}p{margin:5px 0 10px}@media(max-width:520px){main{padding:17px 14px 32px}nav{gap:11px;font-size:11px}header{padding-top:20px}.controls{margin:16px 0 8px;gap:6px}.metrics{gap:3px}button,select{padding:6px 7px;font-size:11px}.kpis{gap:8px;margin:11px 0 20px;padding:11px 0}.kpi strong{font-size:clamp(19px,5.6vw,30px)}.kpi span,.kpi .detail{font-size:10px}.sec{margin-top:22px;padding-top:16px}.legend{gap:10px}th,td{padding:8px 5px}.bar{display:none}svg text{font-size:9px}}
</style></head><body><main><nav><a href="./">O tempo na Cayowaá</a><a href="previsao.html">Previsão hiperlocal</a><b aria-current="page">Microclima</b></nav><header><h1>Microclima</h1><p class="sub">Cayowaá e as estações meteorológicas próximas · São Paulo</p><div class="controls"><div class="metrics" role="group" aria-label="Variável"><button data-m="0" aria-pressed="true">Temperatura</button><button data-m="1" aria-pressed="false">Sensação</button><button data-m="2" aria-pressed="false">Umidade</button><button data-m="3" aria-pressed="false">Vento</button><button data-m="4" aria-pressed="false">Rajadas</button></div><label class="sub" for="period">Período</label><select id="period"><option value="7">7 dias</option><option value="30">30 dias</option></select></div><div class="headrow"><span class="stamp" id="stamp"></span><span class="stamp" id="coverage"></span></div><div class="notice" id="notice" hidden></div><div class="kpis" aria-live="polite"><div class="kpi"><strong id="here">—</strong><span>Cayowaá</span><div id="here-note" class="detail"></div></div><div class="kpi"><strong id="there">—</strong><span>Mediana das vizinhas</span><div id="there-note" class="detail"></div></div><div class="kpi"><strong id="delta">—</strong><span>Diferença</span><div id="delta-note" class="detail"></div></div></div></header>
<section><div class="headrow"><div><h2>Como a Cayowaá se diferencia</h2><p class="sub" id="time-sub">Observações horárias · mesma hora local</p></div></div><div class="legend"><span><i style="background:#ba613d"></i>Cayowaá</span><span><i style="background:#568174"></i>Mediana vizinha</span><span><i class="band"></i>Intervalo entre vizinhas</span></div><svg class="chart" id="timeseries" role="img" aria-label="Série temporal, Cayowaá e estações vizinhas"></svg><div class="readout" id="readout" aria-live="polite"></div></section>
<section class="sec"><h2>O efeito ao longo do dia</h2><p class="sub">Diferença mediana por hora do relógio, no período selecionado</p><svg class="chart" id="profile" role="img" aria-label="Diferença mediana por hora do dia"></svg><p class="profile-note" id="profile-note"></p></section>
<section class="sec"><h2>Estações de referência</h2><p class="sub">Diferenças medianas em horas coincidentes com a Cayowaá. Selecione as estações que entram na referência.</p><div class="tablewrap"><table><thead><tr><th>Estação</th><th>Dist.</th><th>Altitude</th><th>Δ temp.</th><th>Δ umid.</th><th>Δ vento<br>km/h</th><th>Δ rajada<br>km/h</th><th>Calmaria²<br>viz. / Cayow.</th><th>Horas¹</th></tr></thead><tbody id="table"></tbody></table></div><p class="profile-note">Δ = Cayowaá menos a estação. ¹ Horas válidas coincidentes de temperatura. ² Calmaria (vento médio ≤ 2 km/h) em horas de vento coincidentes. Desmarque uma estação para retirá-la da referência. Altitudes muito discrepantes são sinalizadas para verificação.</p></section>
<details><summary>Como as comparações são feitas</summary><p>Selecionamos até seis estações PWS reportadas pela Weather Underground em um raio de 8 km. A referência é a mediana das vizinhas com observação válida naquela hora; só é desenhada quando pelo menos três têm medidas. A faixa mostra mínimo e máximo das vizinhas, não um intervalo de confiança. Comparamos horas inteiras com controle de qualidade aprovado pela fonte e descartamos a hora em andamento; lacunas não são interpoladas. A composição da rede pode variar. A diferença de cada estação usa as horas em comum com a Cayowaá, não médias de períodos diferentes. As séries das vizinhas são recuperadas dos últimos sete dias e acumuladas por até 30 dias.</p><p>Diferenças persistentes podem refletir altitude, abrigo, tipo de sensor, instalação, vento ou exposição solar; esta análise não identifica causalmente nenhum desses fatores. A altitude é a declarada pela própria estação, não necessariamente a altura do sensor. A sensação é o índice de calor da fonte. As rajadas são máximas horárias. Nenhum ajuste automático de altitude é aplicado nesta fase.</p></details>
<div class="footer">Fonte: Weather Underground / The Weather Company · Consultas das vizinhas no pipeline de publicação, no máximo uma vez por hora. A data da última observação depende da estação e da execução do pipeline. <a href="microclima.json">Dados (JSON)</a> · <a href="https://tempo-cayowaa-live.nazareno-b98.workers.dev/status">Monitor de atualização</a></div></main>
<script id="micro-data" type="application/json">__MICRO_DATA__</script><script>
(function(){'use strict';const data=JSON.parse(document.getElementById('micro-data').textContent),$=id=>document.getElementById(id),labels=['Temperatura','Sensação térmica','Umidade relativa','Vento médio','Rajada máxima'],units=['°C','°C','%','km/h','km/h'],dunits=['°C','°C','p.p.','km/h','km/h'],ns='http://www.w3.org/2000/svg';let metric=0,period=7,pinned=null;const excluded=new Set();
const valid=v=>typeof v==='number'&&Number.isFinite(v),median=a=>{let b=a.filter(valid).sort((x,y)=>x-y);return b.length?(b[(b.length-1)>>1]+b[b.length>>1])/2:null},fmt=(v,d=1)=>valid(v)?v.toLocaleString('pt-BR',{minimumFractionDigits:d,maximumFractionDigits:d}):'—',signed=(v,d=1)=>valid(v)?(v>0?'+':'')+fmt(v,d):'—',datefmt=k=>k.slice(8,10)+'/'+k.slice(5,7),hourfmt=k=>datefmt(k)+' · '+k.slice(11,13)+'h',stampfmt=v=>v?new Date(v*1000).toLocaleString('pt-BR',{timeZone:'America/Sao_Paulo',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'}):'—',keyAt=d=>d.toISOString().slice(0,13);
function svgEl(svg,tag,attrs,text){const el=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))el.setAttribute(k,v);if(text!==undefined)el.textContent=text;svg.append(el);return el;}
function val(h,m){return h&&valid(h[m])?h[m]:null;}
function points(){let end=new Date(data.today+'T23:00:00Z'),start=new Date(end.getTime()-(period*24-1)*3600000),result=[];for(let t=start.getTime();t<=end.getTime();t+=3600000){let k=keyAt(new Date(t)),own=val(data.own[k],metric),vs=data.stations.filter(s=>!excluded.has(s.id)).map(s=>val(s.hours[k],metric)).filter(valid),n=vs.length,ref=n>=3?median(vs):null;result.push({k,own,ref,n,lo:n>=3?Math.min(...vs):null,hi:n>=3?Math.max(...vs):null,delta:valid(own)&&valid(ref)?own-ref:null});}return result;}
function setK(id,v,unit){$(id).textContent=valid(v)?fmt(v,metric===2?0:1)+(unit==='°C'?'°':unit==='%'?'%':''):'—';}
function series(svg,rows,key,x,y,color,width){let path='',on=false;rows.forEach((r,i)=>{const v=r[key];if(!valid(v)){on=false;return;}path+=(on?' L':' M')+x(i)+' '+y(v);on=true});if(path)svgEl(svg,'path',{d:path,stroke:color,'stroke-width':width,fill:'none','stroke-linejoin':'round','stroke-linecap':'round'});}
function empty(svg,w,h,label){svgEl(svg,'text',{x:w/2,y:h/2,'text-anchor':'middle'},label)}
function plotTime(rows){let svg=$('timeseries'),w=Math.max(270,svg.clientWidth),h=w<500?180:233,L=33,R=10,T=11,B=h-26,P=w-L-R;svg.setAttribute('viewBox','0 0 '+w+' '+h);svg.replaceChildren();let vals=rows.flatMap(r=>[r.own,r.ref,r.lo,r.hi]).filter(valid);if(!vals.length){empty(svg,w,h,'Sem dados para o período');return;}let min=Math.min(...vals),max=Math.max(...vals),step=metric===2?10:Math.max(1,Math.ceil((max-min)/5));min=Math.floor((min-.05)/step)*step;max=Math.ceil((max+.05)/step)*step;if(metric>=2)min=Math.max(0,min);if(max<=min)max=min+step;const x=i=>L+i*P/Math.max(1,rows.length-1),y=v=>B-(v-min)*(B-T)/(max-min);for(let t=min;t<=max+.001;t+=step){svgEl(svg,'line',{x1:L,x2:w-R,y1:y(t),y2:y(t),class:'grid'});svgEl(svg,'text',{x:L-5,y:y(t)+3,'text-anchor':'end'},fmt(t,0));}let interval=period===30?(w<500?7:5):1;for(let i=0;i<rows.length;i+=24*interval){let xx=x(i);svgEl(svg,'line',{x1:xx,x2:xx,y1:T,y2:B,stroke:'#edf0ed'});svgEl(svg,'text',{x:xx,y:h-7,'text-anchor':'start'},datefmt(rows[i].k));}
let band=[];function flush(){if(!band.length)return;let path='M'+band.map(i=>x(i)+' '+y(rows[i].hi)).join(' L')+' L'+band.slice().reverse().map(i=>x(i)+' '+y(rows[i].lo)).join(' L')+' Z';svgEl(svg,'path',{d:path,fill:'#dbe8df','fill-opacity':.85});band=[];}rows.forEach((r,i)=>{if(valid(r.lo)&&valid(r.hi))band.push(i);else flush()});flush();series(svg,rows,'ref',x,y,'#568174',1.6);series(svg,rows,'own',x,y,'#ba613d',2.25);
let i=pinned===null?rows.findLastIndex(r=>valid(r.delta)):rows.findIndex(r=>r.k===pinned);if(i<0)i=rows.findLastIndex(r=>valid(r.own));if(i<0)i=rows.length-1;let marker=svgEl(svg,'line',{x1:x(i),x2:x(i),y1:T,y2:B,stroke:'#86968a','stroke-width':1,'stroke-dasharray':'3 3'});function read(j){let r=rows[j];marker.setAttribute('x1',x(j));marker.setAttribute('x2',x(j));$('readout').textContent=hourfmt(r.k)+' · Cayowaá '+fmt(r.own)+' '+units[metric]+' · vizinhas '+fmt(r.ref)+' '+units[metric]+' · Δ '+signed(r.delta)+' '+dunits[metric]+' · n='+r.n;}read(i);const hit=svgEl(svg,'rect',{x:L,y:T,width:P,height:B-T,fill:'transparent',tabindex:0,'aria-label':'Toque para consultar a hora'});hit.addEventListener('pointerdown',e=>{const b=svg.getBoundingClientRect();let j=Math.max(0,Math.min(rows.length-1,Math.round(((e.clientX-b.left)*w/b.width-L)*Math.max(1,rows.length-1)/P)));pinned=rows[j].k;read(j)});hit.addEventListener('keydown',e=>{if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();let j=rows.findIndex(r=>r.k===pinned);if(j<0)j=i;j=Math.max(0,Math.min(rows.length-1,j+(e.key==='ArrowRight'?1:-1)));pinned=rows[j].k;read(j)}});
}
function profile(rows){let svg=$('profile'),w=Math.max(270,svg.clientWidth),h=w<500?125:155,L=33,R=9,T=10,B=h-23,P=w-L-R;svg.setAttribute('viewBox','0 0 '+w+' '+h);svg.replaceChildren();let groups=Array.from({length:24},()=>[]);rows.forEach(r=>{if(valid(r.delta))groups[Number(r.k.slice(11,13))].push(r.delta);});let v=groups.map(a=>a.length>=2?median(a):null),max=Math.max(1,...v.filter(valid).map(Math.abs)),step=Math.max(1,Math.ceil(max/2)),extent=2*step, y=x=>B-(x+extent)*(B-T)/(2*extent),dx=P/24;
if(!v.some(valid)){empty(svg,w,h,'Ainda não há horas comparáveis em dois dias');$('profile-note').textContent='São necessárias pelo menos duas observações comparáveis de cada hora do relógio.';return;}for(let t of [-extent,-step,0,step,extent]){svgEl(svg,'line',{x1:L,x2:w-R,y1:y(t),y2:y(t),class:t===0?'zero':'grid'});svgEl(svg,'text',{x:L-5,y:y(t)+3,'text-anchor':'end'},signed(t,0));}for(let i=0;i<24;i++){const a=v[i];if(valid(a)){let r=svgEl(svg,'rect',{x:L+i*dx+dx*.12,width:dx*.76,y:Math.min(y(0),y(a)),height:Math.max(.7,Math.abs(y(a)-y(0))),fill:a>=0?'#cb7953':'#6299b0','fill-opacity':Math.min(1,.42+groups[i].length*.085),rx:1});svgEl(r,'title',{},i+'h · '+signed(a)+' '+dunits[metric]+' · '+groups[i].length+' dias');}if(i%3===0){svgEl(svg,'text',{x:L+(i+.5)*dx,y:h-5,'text-anchor':'middle'},i+'h')}}$('profile-note').textContent='Cayowaá acima da mediana em laranja; abaixo em azul. Cada barra exige pelo menos dois dias comparáveis; tons mais claros indicam menos dias (até sete). Unidade: '+dunits[metric]+'.';}
function stationTable(rows){let body=$('table');body.replaceChildren();function cell(tr,text,cls){let c=document.createElement('td');c.textContent=text;if(cls)c.className=cls;tr.append(c);return c}let local=document.createElement('tr');local.className='local';cell(local,'Cayowaá · '+data.station);cell(local,'—');cell(local,valid(data.elev)?fmt(data.elev,0)+' m':'—');cell(local,'—');cell(local,'—');cell(local,'—');cell(local,'—');let ow=rows.map(r=>val(data.own[r.k],3)).filter(valid);cell(local,ow.length?fmt(100*ow.filter(v=>v<=2).length/ow.length,0)+'% (todas)':'—');cell(local,String(rows.filter(r=>valid(val(data.own[r.k],0))).length));body.append(local);for(let s of data.stations){let tr=document.createElement('tr'),name=cell(tr,''),check=document.createElement('input');check.type='checkbox';check.checked=!excluded.has(s.id);check.setAttribute('aria-label','Incluir '+s.id+' na referência');check.addEventListener('change',()=>{if(check.checked)excluded.delete(s.id);else excluded.add(s.id);pinned=null;render();let next=[...document.querySelectorAll('input[type=checkbox]')].find(c=>c.getAttribute('aria-label')==='Incluir '+s.id+' na referência');if(next)next.focus()});name.append(check);let a=document.createElement('a');a.textContent=s.id;a.href='https://www.wunderground.com/dashboard/pws/'+encodeURIComponent(s.id);name.append(a);let small=document.createElement('small'),last=Object.keys(s.hours).sort().at(-1);small.textContent=(last?'Últ. hora: '+hourfmt(last):'Sem hora apta')+(s.error?' · '+s.error:'');name.append(small);cell(tr,fmt(s.distance)+' km');let alt=cell(tr,valid(s.elev)?fmt(s.elev,0)+' m':'—');if(valid(s.elev)&&valid(data.elev)&&Math.abs(s.elev-data.elev)>200){let warning=document.createElement('small');warning.textContent='verificar';warning.className='flag';warning.title='Altitude declarada difere mais de 200 m da Cayowaá; confira antes de interpretar.';alt.append(warning)}const dif=m=>rows.map(r=>{let a=val(data.own[r.k],m),b=val(s.hours[r.k],m);return valid(a)&&valid(b)?a-b:null}).filter(valid);for(let m of [0,2,3,4]){let ds=dif(m),d=ds.length>=6?median(ds):null;cell(tr,signed(d)+(valid(d)?(m===0?'°':m===2?' pp':''):'') ,valid(d)?(d>0?'warm':'cool'):'')}let winds=rows.map(r=>[val(data.own[r.k],3),val(s.hours[r.k],3)]).filter(a=>a.every(valid));cell(tr,winds.length?fmt(100*winds.filter(a=>a[1]<=2).length/winds.length,0)+'% / '+fmt(100*winds.filter(a=>a[0]<=2).length/winds.length,0)+'%':'—');let n=dif(0).length;let cov=cell(tr,String(n));let total=rows.filter(r=>valid(val(data.own[r.k],0))).length;if(total){let b=document.createElement('span');b.className='bar';let i=document.createElement('i');i.style.width=Math.min(100,n/total*100)+'%';b.append(i);cov.append(b)}body.append(tr)}if(!data.stations.length){let tr=document.createElement('tr'),c=cell(tr,'Nenhuma estação vizinha retornada até esta publicação.');c.colSpan=9;body.append(tr)}}
function render(){let rows=points(),paired=rows.filter(r=>valid(r.delta)),last=paired.at(-1),recent=rows.findLast(r=>valid(r.own));$('stamp').textContent='Publicação: '+new Date(data.generated).toLocaleString('pt-BR',{timeZone:'America/Sao_Paulo',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});$('coverage').textContent=(data.stations.length-excluded.size)+' de '+data.stations.length+' vizinhas · '+paired.length+' horas comparáveis';let notice=$('notice');notice.hidden=!(data.discovery_error||!last);notice.textContent=data.discovery_error?'Busca de estações: '+data.discovery_error+'. Dados existentes são preservados.':!last?'Ainda não há três vizinhas com medidas válidas na mesma hora da Cayowaá. A série local permanece disponível.':'';setK('here',last?.own??recent?.own,units[metric]);setK('there',last?.ref,units[metric]);$('delta').textContent=valid(last?.delta)?signed(last.delta)+(metric<2?'°':metric===2?' pp':''):'—';$('delta').className=valid(last?.delta)?(last.delta>=0?'warm':'cool'):'';$('here-note').textContent=(metric>=3?units[metric]+' · ':'')+(last?hourfmt(last.k):recent?hourfmt(recent.k):'Sem medição válida');$('there-note').textContent=(metric>=3?units[metric]+' · ':'')+(last?last.n+' estações · mesma hora':'Sem referência');$('delta-note').textContent=last?dunits[metric]+' · última hora comum':'';$('time-sub').textContent=labels[metric]+' · '+units[metric]+' · '+period+' dias · horas completas';plotTime(rows);profile(rows);stationTable(rows);}
document.querySelectorAll('button[data-m]').forEach(b=>b.addEventListener('click',()=>{metric=Number(b.dataset.m);pinned=null;document.querySelectorAll('button[data-m]').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));render()}));$('period').addEventListener('change',e=>{period=Number(e.target.value);pinned=null;render()});render();let lastWidth=0;new ResizeObserver(()=>{let w=$('timeseries').clientWidth;if(w!==lastWidth){lastWidth=w;render()}}).observe($('timeseries'));
})();</script></body></html>'''


# Microclima: network observations are independent from the main forecast.
def micro_fetch(key, path, **params):
    query={'format':'json','apiKey':key,**params}
    if path.startswith('/v2/pws/'):
        query.update(units='m',numericPrecision='decimal')
    try:
        with urlopen(Request(BASE+path+'?'+urlencode(query),headers={'Accept':'application/json','User-Agent':'Cayowaa/1.0'}),timeout=18) as response:
            raw=response.read()
            return (json.loads(raw) if raw else {}),None
    except HTTPError as e:
        return None,'HTTP '+str(e.code)
    except (URLError,TimeoutError,ValueError,OSError):
        return None,'consulta indisponível'


def micro_page(key, archive, recent_hours, now, current):
    from concurrent.futures import ThreadPoolExecutor
    from html import escape
    import re
    state=archive.setdefault('microclima',{})
    network=state.setdefault('stations',{})
    epoch=int(now.timestamp()); cutoff=(now.date()-29*DAY).isoformat(); today=now.date().isoformat()
    # Refresh station discovery daily. Query at most six nearby stations, within 8 km.
    discover=not network or epoch-state.get('discovered',0)>=86400
    if discover and epoch-state.get('last_discovery',0)>=3600:
        state['last_discovery']=epoch
        raw,err=micro_fetch(key,'/v3/location/near',geocode=GEO,product='pws')
        loc=(raw or {}).get('location') or {}
        if not isinstance(loc,dict):loc={}
        def arr(k):
            a=loc.get(k,[]);return a if isinstance(a,list) else [a]
        def at(k,i):
            a=arr(k);return a[i] if i<len(a) else None
        found=[]
        for i,sid in enumerate(arr('stationId')):
            dist=at('distanceKm',i)
            if isinstance(sid,str) and sid!=STATION and re.fullmatch(r'[A-Za-z0-9_-]{3,24}',sid) and finite(dist) and 0<=dist<=8:
                found.append((float(dist),sid,str(at('stationName',i) or sid)[:100]))
        if found:
            chosen=[]
            for distance,sid,name in sorted(found):
                if sid in chosen:continue
                chosen.append(sid)
                info=network.setdefault(sid,{'hours':{}});info.update(name=name,distance=round(distance,2))
                if len(chosen)>=6:break
            state['active']=chosen;state['discovered']=epoch;state['discovery_error']=None
        else:
            state['discovery_error']=err or 'nenhuma estação retornada em até 8 km'
    active=state.get('active',[])
    # Refresh hourly histories, not the rapid observations, at most once/hour.
    due=[sid for sid in active if epoch-network[sid].get('attempt',0)>=3600]
    def load(sid):
        raw,err=micro_fetch(key,'/v2/pws/observations/hourly/7day',stationId=sid)
        rows=[]
        for o in (raw or {}).get('observations',[]):
            try:
                h=compact_hour(o); stamp=h['stamp']
                if stamp[:10]>=cutoff and stamp[:10]<=today:
                    rows.append((stamp[:10]+'T'+stamp[11:13],h))
            except (ValueError,KeyError,TypeError):continue
        elev=network[sid].get('elev')
        tried_elev=False
        if elev is None and epoch-network[sid].get('elev_attempt',0)>=86400:
            tried_elev=True
            obs,_=micro_fetch(key,'/v2/pws/observations/current',stationId=sid)
            for o in (obs or {}).get('observations',[]):
                v=(o.get('metric') or {}).get('elev')
                if finite(v) and -100<=v<=3000:elev=round(v);break
        return sid,rows,err,elev,tried_elev
    if due:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for sid,rows,err,elev,tried_elev in pool.map(load,due):
                info=network[sid];info['attempt']=epoch;info['error']=err or (None if rows else 'sem observações horárias')
                if elev is not None:info['elev']=elev
                if tried_elev:info['elev_attempt']=epoch
                if rows:
                    info['updated']=epoch
                    for stamp,h in rows:
                        old=info['hours'].get(stamp)
                        if old is None or h['stamp']>=old['stamp']:info['hours'][stamp]=h
    for sid,info in list(network.items()):
        info['hours']={k:v for k,v in info.get('hours',{}).items() if k[:10]>=cutoff}
        if sid not in active and not info['hours']:network.pop(sid,None)
    # Compact, deduplicated, quality-screened observations; no filling missing hours.
    fields=['temp','feel','rh','wind','gust']
    def pack(h):
        if h.get('qc')!=1 or h.get('partial'):return None
        vals=[]
        for field in fields:
            lo,hi=(-20,65) if field in ('temp','feel') else (0,100) if field=='rh' else (0,180)
            v=h.get(field);vals.append(round(v,1) if finite(v) and lo<=v<=hi else None)
        return vals if any(v is not None for v in vals) else None
    own={}
    for d,hs in {**archive['hourly'],**recent_hours}.items():
        if cutoff<=d<=today:
            for h in hs.values():
                v=pack(h)
                if v is not None:own[d+'T'+str(h['hour']).zfill(2)]=v
    stations=[]
    for sid in active:
        s=network[sid];pairs={k:pack(h) for k,h in s['hours'].items() if k[:10]>=cutoff}
        stations.append({'id':sid,'name':s['name'],'distance':s['distance'],'elev':s.get('elev'),'updated':s.get('updated'),'error':s.get('error'),'hours':{k:v for k,v in pairs.items() if v is not None}})
    data={'station':STATION,'elev':(current or {}).get('elev',809),'generated':now.isoformat(),'today':today,'own':own,'stations':stations,'discovery_error':state.get('discovery_error'),'fields':fields}
    out=ROOT/'dist';out.mkdir(exist_ok=True)
    payload=json.dumps(data,ensure_ascii=False,separators=(',',':')).replace('<','\u003c')
    (out/'microclima.json').write_text(payload+'\n')
    (out/'microclima.html').write_text(MICRO_HTML.replace('__MICRO_DATA__',payload))
    print(f'Microclima: {len(stations)} estações, {len(own)} horas locais aptas; {sum(len(s["hours"]) for s in stations)} horas das vizinhas aptas; busca: {state.get("discovery_error") or "ok"}.')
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
    if (ROOT/'dist'/'microclima.html').exists():
        template=template.replace('</header>','</header><nav aria-label="Páginas" style="display:flex;gap:18px;align-items:baseline;flex-wrap:wrap;margin:0 0 18px;border-bottom:1px solid #e4e9e3;padding:0 0 10px;font-size:12px"><b style="font-weight:600;color:#355847">O tempo</b><a style="color:#587463;text-decoration:none" href="previsao.html">Previsão hiperlocal</a><a style="color:#587463;text-decoration:none" href="microclima.html">Microclima</a></nav>',1)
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
    try:
        micro_page(key,archive,recent_hours,now,current)
    except Exception as e:
        print('Microclima indisponível nesta execução ('+type(e).__name__+'); painel principal preservado.')
        folder=ROOT/'dist';folder.mkdir(exist_ok=True)
        fallback={'station':STATION,'elev':(current or {}).get('elev'),'generated':now.isoformat(),'today':today.isoformat(),'own':{},'stations':[],'discovery_error':'falha interna nesta atualização','fields':['temp','feel','rh','wind','gust']}
        payload=json.dumps(fallback,ensure_ascii=False,separators=(',',':'))
        (folder/'microclima.json').write_text(payload+'\n')
        (folder/'microclima.html').write_text(MICRO_HTML.replace('__MICRO_DATA__',payload))
    if experiment:
        p=ROOT/'dist'/'previsao.html'
        if p.exists():p.write_text(p.read_text().replace('<a href="./">← O tempo na Cayowaá</a>','<a href="./">← O tempo na Cayowaá</a> · <a href="microclima.html">Microclima</a>',1))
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
