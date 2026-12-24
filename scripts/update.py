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
    return {'hour':h,'x':round(h+(0.5 if minute>=58 else (minute+1)/120),3), 'feel':m.get('heatindexAvg'), 'wind':m.get('windspeedAvg'), 'qc':o.get('qcStatus',-1), 'partial':minute<58, 'stamp':stamp}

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

def calm_stats(a,hours):
    complete=[h for h in hours.values() if not h['partial'] and h['wind'] is not None]
    return {**a,'hours':len(complete),'calm':sum(h['wind']<=2 for h in complete)}

def finite(x): return isinstance(x,(int,float)) and math.isfinite(x)

def get_current(j):
    rows=[o for o in j.get('observations',[]) if isinstance(o.get('metric'),dict)]
    if not rows: return None
    o=max(rows,key=lambda o:o.get('epoch') or 0)
    m=o['metric']
    return {'temp':m.get('temp'),'feel':m.get('heatIndex'),
            'stamp':o.get('obsTimeLocal'),'epoch':o.get('epoch'),'qc':o.get('qcStatus',-1)}

def get_forecast(j):
    out={};part=j.get('daypart',[{}])[0];speeds=part.get('windSpeed',[])
    for i,t in enumerate(j.get('validTimeLocal',[])):
        idx=lambda name: j.get(name,[None]*len(j['validTimeLocal']))[i]
        w=[v for v in speeds[2*i:2*i+2] if finite(v)]
        out[t[:10]]={'date':t[:10],'lo':idx('calendarDayTemperatureMin'),'hi':idx('calendarDayTemperatureMax'),'rain':idx('qpf'),'wind':max(w) if w else None}
    return out

def render(archive, recent_days, recent_hours, forecast, now, current=None):
    today=now.date(); dd=today.isoformat(); daily={**archive['daily'],**recent_days}; hourly={**archive['hourly'],**recent_hours}; end=max([today]+[daystr(s) for s in forecast if daystr(s)>=today]);
    data=[]
    for d in dates(START,end):
        key=d.isoformat();a=daily.get(key)
        if a is not None:a=calm_stats(a,hourly.get(key,{}))
        data.append({'date':key,'obs':a if d<=today else None,'fc':forecast.get(key) if d>=today else None})
    cycle=[]
    for d in dates(START,today):
        key=d.isoformat(); hs=hourly.get(key,{}); pts=[[h['x'],h['feel'],h['qc'],h['partial']] for h in sorted(hs.values(),key=lambda h:h['hour']) if finite(h['feel'])]
        # Include empty recent days so "Hoje" cannot accidentally refer to yesterday.
        if pts or d>=today-2*DAY: cycle.append({'date':key,'points':pts})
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
    render(archive,live_days,live_hours,forecast,now,current)
    # Stable JSON and atomic writes: no unnecessary daily commits.
    payload=json.dumps(archive,ensure_ascii=False,sort_keys=True,separators=(',',':'))+'\n'
    if ARCHIVE.read_text()!=payload:
        tmp=ARCHIVE.with_suffix('.tmp');tmp.write_text(payload);tmp.replace(ARCHIVE)

if __name__=='__main__':
    key=os.environ.get('WU_API_KEY','').strip()
    if not key:sys.exit('Configure o segredo WU_API_KEY antes de executar.')
    try:refresh(key)
    except FetchError as e:sys.exit(f'Atualização cancelada: {e}')
