"""Read-only Search Analytics. One independent, resumable report per day and dimension set."""
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from seo_core import clean_url, new_output, now, project_config, write_json
from seo_google import Google, home, identity, sites
from seo_gsc import day, number, position, require, summarize, validate_property

SIZE=25000
CAP=50000
VERSION='seo-bond/gsc-api/1'
DIMS={'total':['date'],'pages':['page'],'queries':['query'],'pairs':['page','query'],
      'devices':['device'],'countries':['country'],'cohorts':['page','query','device']}


def window(begin,end):
    first,last=(date.fromisoformat(day(x)) for x in (begin,end))
    require(0<=(last-first).days<31,'gsc_dates')
    require(last<datetime.now(ZoneInfo('America/Los_Angeles')).date(),'gsc_dates')
    return [(first+timedelta(days=i)).isoformat() for i in range((last-first).days+1)]


def fetch(call,prop,request,allowed,accept):
    dims=request['dimensions']
    rows=[]
    offset=excluded=0
    while True:
        response=call(prop,dict(request,startRow=offset))
        batch=response.get('rows',[])
        require(isinstance(batch,list) and len(batch)<=SIZE and
                response.get('responseAggregationType')==request['aggregationType'],'gsc_response')
        for raw in batch:
            require(isinstance(raw,dict),'gsc_response')
            keys=raw.get('keys',[])
            require(isinstance(keys,list) and len(keys)==len(dims) and all(isinstance(k,str) and k for k in keys),'gsc_response')
            row=dict(zip(dims,keys))
            if 'date' in row:
                require(request['startDate']<=day(row['date'])<=request['endDate']
                        and not any(r['date']==row['date'] for r in rows),'gsc_response')
            if 'page' in row:
                try:
                    url=clean_url(row['page'])
                    parts=urlsplit(url)
                    if not accept(parts) or parts.hostname not in allowed or parts.port is not None:
                        raise ValueError()
                except ValueError:
                    excluded+=1
                    continue
                row['page']=url
            row.update({key:number(raw.get(key),key) for key in ('clicks','impressions','ctr')})
            require(row['clicks']<=row['impressions'],'gsc_response')
            if request.get('scope')!='generativeAi':
                row['position']=position(raw.get('position'),row['impressions'])
            if not row['impressions']:
                require(row['ctr']==0,'gsc_response')
                row['ctr']=None
            rows.append(row)
        offset+=len(batch)
        if len(batch)<SIZE or offset>=CAP:
            return dict(request=request,received=now(),rows=rows,excluded=excluded,capped=offset>=CAP,
                        responseAggregationType=response['responseAggregationType'])


def export(project,prop,begin,end,output,budget=150,segments=False,refresh=False,api=None,cache=None,cohorts=False):
    _,website,allowed=project_config(project)
    accept=validate_property(prop,website,allowed)
    dates=window(begin,end)
    require(1<=budget<=500,'gsc_budget')
    api=api or Google(project)
    require(any(x['site']==prop for x in sites(project,api)),'gsc_property')
    out=new_output(output)
    root=(Path(cache) if cache else home()/'cache')/identity(project)
    root.mkdir(exist_ok=True,parents=True)
    names=list(DIMS)[:6 if segments else 4]
    if cohorts:
        names.append('cohorts')
    stats=dict(search_calls=0,sites_calls=1,cache_hits=0,budget=budget)
    def call(site,body):
        if stats['search_calls']>=budget:
            raise ValueError('gsc_budget')
        stats['search_calls']+=1
        return api.call(site,body)

    days=[]
    previews={}
    files=[]
    problems=[]
    missing=[]
    stopped=None
    # Totals have priority. Never reconstruct them from a different aggregation.
    for name in names:
        dims=DIMS[name]
        for dt in dates:
            request=dict(startDate=dt,endDate=dt,type='web',dataState='final',dimensions=dims,
                         aggregationType='byPage' if 'page' in dims else 'byProperty',rowLimit=SIZE)
            key=sha256(json.dumps([VERSION,prop,sorted(allowed),request],sort_keys=True).encode()).hexdigest()
            cached=root/(key+'.json')
            item=None
            if not refresh and cached.is_file():
                try:
                    candidate=json.loads(cached.read_text(encoding='utf-8'))
                    if (isinstance(candidate,dict) and candidate.get('request')==request and candidate.get('site_url')==prop
                            and candidate.get('key')==key and candidate.get('rows') and not candidate.get('capped')):
                        item=candidate
                        stats['cache_hits']+=1
                except (ValueError,OSError):
                    pass
            if item is None:
                if stopped:
                    continue
                try:
                    item=fetch(call,prop,request,allowed,accept)
                except ValueError as exc:
                    code=str(exc) if str(exc).startswith('gsc_') else 'gsc_response'
                    problems.append(dict(date=dt,report=name,reason=code))
                    if code in ('gsc_budget','gsc_429','gsc_http_429','gsc_http_403','gsc_http_401','gsc_disabled','gsc_network'):
                        stopped=code
                    continue
                item.update(site_url=prop,key=key)
                if item['rows'] and not item['capped']:
                    tmp=cached.with_suffix('.'+uuid4().hex)
                    write_json(tmp,item)
                    tmp.replace(cached)
                elif refresh:
                    cached.unlink(missing_ok=True)
            filename=dt+'-'+name+'.json'
            write_json(out/filename,item)
            rows=item['rows']
            files.append(dict(file=filename,report=name,date=dt,rows=len(rows),excluded=item['excluded'],
                              capped=item['capped'],received=item['received']))
            if item['capped']:
                problems.append(dict(date=dt,report=name,reason='gsc_cap'))
            if name=='total':
                days.extend(rows)
            else:
                preview=previews.setdefault(name,[])
                preview.extend(dict(row,date=dt) for row in rows[:30])
                preview.sort(key=lambda r:(r['clicks'],r['impressions']),reverse=True)
                del preview[30:]
    missing=sorted(set(dates)-{r['date'] for r in days})
    warnings=['Google может скрывать запросы и ограничивать детализацию. Строки разных таблиц не суммировать.']
    if prop.startswith('sc-domain:'):
        warnings.append('Итог включает весь домен. Страницы и пары отобраны только для хостов проекта.')
    if missing:
        warnings.append('Нет итогов за даты (PT) — '+', '.join(missing)+'. Пропуск не равен нулю.')
    if problems:
        warnings.append('Неполная выгрузка. Причины — '+', '.join(sorted({p['reason'] for p in problems}))+'.')
    excluded=sum(x['excluded'] for x in files)
    if excluded:
        warnings.append(f'Исключено строк с URL за пределами проекта или закрытыми параметрами — {excluded}.')
    reason=stopped or (problems[0]['reason'] if problems else 'gsc_missing' if missing else None)
    summary=dict(execution_status='partial' if reason else 'complete',stop_reason=reason,
                 resource_total=None if missing else summarize(days),missing_dates=missing,stats=stats,
                 completed=len(files),expected=len(names)*len(dates))
    data=dict(summary,schema=VERSION,website=website,allowed_hosts=sorted(allowed),source='Search Analytics API',site_url=prop,begin=dates[0],end=dates[-1],
              timezone='America/Los_Angeles',search_type='web',scope='all',filters=[],aggregation='byProperty',
              data_state='final',retrieved=now(),warnings=warnings,row_count=len(days),dimensions=['date'],
              rows=days,previews=previews)
    write_json(out/'gsc.json',data)
    write_json(out/'manifest.json',dict(summary,schema=VERSION,site_url=prop,reports=names,dates=dates,
               files=files,problems=problems,row_limit=SIZE,daily_cap=CAP))
    lines=['# Google Search Console · Search Analytics', '',f'{prop} · {begin} — {end} (PT) · web · final','',
           f"Выгрузок — {len(files)} из {summary['expected']}. Запросов Search Analytics — {stats['search_calls']}. Из кэша — {stats['cache_hits']}.",
           '',*warnings,'','| День (PT) | Клики | Показы | CTR | Позиция |','|---|---:|---:|---:|---:|']
    for r in days:
        ctr='—' if r['ctr'] is None else format(r['ctr'],'.2%')
        pos='—' if r['position'] is None else format(r['position'],'.2f')
        lines.append(f"| {r['date']} | {r['clicks']} | {r['impressions']} | {ctr} | {pos} |")
    total=summary['resource_total']
    if total:
        lines.extend(['',f"Всего кликов — {total['clicks']}. Показов — {total['impressions']}."])
    (out/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return summary
