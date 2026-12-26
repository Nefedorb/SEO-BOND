"""Read-only Yandex Metrica aggregates and offline summaries; no account writes."""
from datetime import date
import csv
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

from seo_core import new_output, now, project_config, read_json, sha, write_json

LANDING_DIMS = ['ym:s:startURLProto','ym:s:startURLDomain','ym:s:startURLPath']
HUMAN = "ym:s:isRobot=='No'"
ORGANIC = HUMAN+" AND ym:s:lastTrafficSource=='organic'"
GOAL_FILTERS = {'human':HUMAN,'organic':ORGANIC,**{
    engine:ORGANIC+f" AND ym:s:lastSearchEngine=='{engine}'" for engine in ('google','yandex')}}

BASE_METRICS = ['ym:s:visits','ym:s:users','ym:s:bounceRate','ym:s:pageDepth','ym:s:avgVisitDurationSeconds']
SAFE_SOURCE_KINDS = ('env','dotenv','local_secret_file')


def load_token(config, config_path):
    source=config.get('access',{}).get('metrica_token_source',{})
    kind=source.get('kind','local_secret_file')
    variable=source.get('variable','YANDEX_METRIKA_TOKEN')
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',variable):
        raise ValueError('Invalid credential variable name.')
    if kind=='env':
        value=os.environ.get(variable)
    elif kind=='dotenv':
        path=Path(source['path'])
        if not path.is_absolute(): path=Path(config_path).resolve().parent/path
        value=None
        # Read, never execute, an explicitly configured local source. First value wins.
        for raw in path.read_text(encoding='utf-8-sig').splitlines():
            if raw.strip().startswith('#') or '=' not in raw:continue
            key,candidate=raw.split('=',1)
            if key.strip()==variable:
                value=candidate.strip().strip('\"\'').strip();break
    elif kind=='local_secret_file':
        path=Path(config_path).resolve().parent/config.get('paths',{}).get('secrets','.secrets/yandex.json')
        value=read_json(path).get('metrica_oauth_token') if path.exists() else None
    else:
        raise ValueError('Unsupported credential source; use env, dotenv or local_secret_file.')
    if not value or any(ch.isspace() for ch in value):
        raise ValueError('Metrica credential is unavailable. Configure the local source; never paste it into chat.')
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def api_read(token,path,params=None):
    """Fixed official host and no redirects: auth cannot follow an external Location."""
    if not path.startswith(('/stat/v1/data','/management/v1/counter/')):
        raise ValueError('Unsupported read-only API endpoint.')
    url='https://api-metrika.yandex.net'+path
    if params:url+='?'+urlencode(params)
    req=Request(url,headers={'Authorization':'OAuth '+token,'Accept':'application/json'})
    try:
        with build_opener(NoRedirect()).open(req,timeout=45) as response:
            return json.load(response)
    except HTTPError as exc:
        # Do not log raw response, headers, URL query or request object.
        return {'collection_error':{'http_status':exc.code}}
    except (URLError,TimeoutError,OSError,ValueError):
        return {'collection_error':{'connection_or_json_failed':True}}


def report_quality(data):
    metrics=data.get('query',{}).get('metrics',[])
    totals=data.get('totals')
    additive=bool(metrics and metrics[0] in ('ym:s:visits','ym:pv:pageviews'))
    first=totals[0] if totals else None
    shown=sum(row['metrics'][0] for row in data.get('data',[])) if additive else None
    return {'sampled':data.get('sampled'),'sample_share':data.get('sample_share'),
            'contains_sensitive_data':data.get('contains_sensitive_data'), 'data_lag':data.get('data_lag'),
            'rows_saved':len(data.get('data',[])), 'total_rows':data.get('total_rows'),
            'total_rows_rounded':data.get('total_rows_rounded'),
            'first_additive_total':first if additive else None,'visible_rows_sum':shown,
            'visible_coverage_percent':100*shown/first if additive and first else None,
            'collection_error':data.get('collection_error'), 'pagination_error':data.get('pagination_error')}


def reporting(token,counter,date1,date2,dimensions='',filters=None,metrics=None):
    params={'ids':counter,'date1':date1,'date2':date2,'metrics':','.join(metrics or BASE_METRICS),
            'accuracy':'full','attribution':'last','include_undefined':'true','lang':'ru','limit':10000,'offset':1}
    if dimensions:params['dimensions']=dimensions
    if 'datePeriodmonth' in dimensions:params['group']='month'
    if filters:params['filters']=filters
    if dimensions:params['sort']=dimensions.split(',')[0] if dimensions.startswith('ym:s:date') else '-ym:s:visits'
    payload=api_read(token,'/stat/v1/data',params)
    if not payload.get('collection_error'):
        for _ in range(19):
            if len(payload.get('data',[]))>=payload.get('total_rows',0):break
            params['offset']=len(payload['data'])+1
            following=api_read(token,'/stat/v1/data',params)
            if not following.get('data'):
                payload['pagination_error']=following.get('collection_error',{'unexpected_empty_page':True});break
            payload['data'].extend(following['data'])
        else:
            payload['pagination_error']={'page_limit':True}
    params['offset']=1
    return payload,params


def export_metrica(config_path,output,date1,date2,goal_ids=None,goal_breakdown='source',goal_scope='human'):
    selected=list(dict.fromkeys(str(g) for g in (goal_ids or [])))
    if any(not g.isdigit() or int(g)<=0 for g in selected):
        raise ValueError('Goal IDs must be positive integers.')
    dimensions_by_kind={'source':'ym:s:lastTrafficSource','landing':'ym:s:startURLPath','month':'ym:s:datePeriodmonth'}
    if goal_scope=='google' and not selected:
        raise ValueError('Укажи ID целей для сегмента Google.')
    if goal_scope not in GOAL_FILTERS:
        raise ValueError('Неизвестный сегмент целей Метрики.')
    if goal_scope in ('google','yandex'):
        dimensions_by_kind['landing']=','.join(LANDING_DIMS)
    if goal_breakdown not in dimensions_by_kind:raise ValueError('Unsupported goal breakdown.')
    config,website,_=project_config(config_path)
    start,end=date.fromisoformat(date1),date.fromisoformat(date2)
    if start>end or end>=date.today():
        raise ValueError('Use a valid closed date interval ending before today.')
    counter=str(config.get('metrica_counter_id',''))
    if not counter.isdigit():raise ValueError('Project metrica_counter_id is required.')
    token=load_token(config,config_path)
    data=api_read(token,'/management/v1/counter/'+counter)
    if data.get('collection_error'):
        raise ValueError('Metrica counter access failed; HTTP status is available in account diagnostics, no statistics were exported.')
    item=data.get('counter',{})
    site=str(item.get('site','')).lower().removeprefix('https://').removeprefix('http://').strip('/').removeprefix('www.')
    if site!=urlsplit(website).hostname.removeprefix('www.') or str(item.get('id'))!=counter:
        raise ValueError('Counter does not match the configured website; export stopped.')
    out=new_output(output)
    manifest={'tool':'seo-yandex','kind':'metrica_export','created_at':now(),'counter_id':counter,'website':website,
              'date_from':date1,'date_to':date2,'timezone':item.get('time_zone_name',config.get('timezone')),
              'attribution':'last','robot_filter':"ym:s:isRobot=='No'",'reports':[],
              'contains_credentials':False,'privacy':'Aggregates only; no client IDs, IPs, visitor lists or replay.'}

    def save(name,payload,parameters):
        path=out/(name+'.json');write_json(path,payload)
        manifest['reports'].append({'file':path.name,'parameters':parameters,'quality':report_quality(payload),'sha256':sha(path.read_bytes())})
        write_json(out/'manifest.json',manifest)
    def stop_if_needed(name,payload):
        errors=[payload.get('collection_error') or {},payload.get('pagination_error') or {}]
        fatal=next((e for e in errors if e.get('http_status') in (401,403,429)),None)
        if fatal:
            manifest.update(stopped_early=True,stop_report=name,stop_reason=fatal,execution_status='partial')
            write_json(out/'manifest.json',manifest)
        return bool(fatal)
    # Export only essential counter fields; exclude owner, access lists and measurement tokens.
    save('counter',{'counter':{k:item[k] for k in ('id','site','time_zone_name','create_time','status','code_status') if k in item}}, {})
    goals_response=api_read(token,'/management/v1/counter/'+counter+'/goals')
    save('goals',goals_response,{})
    if stop_if_needed('goals',goals_response):
        return summarize_metrica(out,out/'summary',allow_child_output=True)
    goals=goals_response.get('goals',[])
    if selected and (goals_response.get('collection_error') or not set(selected)<=set(str(g['id']) for g in goals)):
        raise ValueError('Selected goals could not be verified for this counter; statistics were not requested.')
    manifest['selected_goal_ids']=selected
    manifest['goal_breakdown']=goal_breakdown if selected else None
    manifest['goal_scope']=goal_scope if selected else None
    human,organic=HUMAN,ORGANIC
    plan=[('human_totals','',human),('organic_totals','',organic),
          ('human_months','ym:s:datePeriodmonth',human),('organic_months','ym:s:datePeriodmonth',organic),
          ('human_sources','ym:s:lastTrafficSource',human),
          ('organic_engines','ym:s:lastSearchEngineRoot,ym:s:lastSearchEngine',organic),
          ('human_landing','ym:s:startURLPath',human),('organic_landing','ym:s:startURLPath',organic),
          ('human_devices','ym:s:deviceCategory',human),('organic_devices','ym:s:deviceCategory',organic)]
    for name,dimensions,filters in plan:
        payload,params=reporting(token,counter,date1,date2,dimensions,filters)
        save(name,payload,params)
        if stop_if_needed(name,payload):break
    else:
        # Max 7 goal pairs per request; never sum them as unique leads.
        for offset in range(0,len(goals),7):
            metrics=['ym:s:visits']+[m for goal in goals[offset:offset+7] for m in
                                      (f"ym:s:goal{goal['id']}visits",f"ym:s:goal{goal['id']}reaches")]
            payload,params=reporting(token,counter,date1,date2,filters=human,metrics=metrics)
            save('human_goals_'+str(offset//7+1),payload,params)
            if stop_if_needed('human_goals_'+str(offset//7+1),payload):break
        else:
            # Sessions preserve groups with no goal achievements. No cross-goal sum.
            for offset in range(0,len(selected),6):
                metrics=['ym:s:visits']+[m for goal in selected[offset:offset+6] for m in
                    (f'ym:s:goal{goal}visits',f'ym:s:goal{goal}reaches',f'ym:s:goal{goal}conversionRate')]
                name='selected_goals_'+goal_breakdown+'_'+str(offset//6+1)
                payload,params=reporting(token,counter,date1,date2,dimensions_by_kind[goal_breakdown],GOAL_FILTERS[goal_scope],metrics)
                save(name,payload,params)
                if stop_if_needed(name,payload):break
    return summarize_metrica(out,out/'summary',allow_child_output=True)


def summarize_metrica(directory,output,allow_child_output=False):
    directory=Path(directory).resolve()
    reports={}
    for file in directory.glob('*.json'):
        if file.stat().st_size>32*1024*1024:continue
        data=read_json(file)
        if isinstance(data,dict):reports[file.stem]=data
    manifest=reports.get('manifest',{})
    counter=reports.get('counter',{}).get('counter',{})
    # Accept both the new normalized collector and the earlier Freework export.
    human=reports.get('human_totals',reports.get('year_human'))
    organic=reports.get('organic_totals',reports.get('year_organic'))
    if human is None and organic is None and not manifest.get('stopped_early'):
        raise ValueError('No supported Metrica baseline totals found; missing data is not zero.')
    ids={str(i) for r in reports.values() for i in r.get('query',{}).get('ids',[])}
    if len(ids)>1:raise ValueError('Folder mixes counters; select one counter export.')

    def baseline(data):
        if not data or data.get('collection_error') or not data.get('totals'):return None
        query=data.get('query',{})
        return {'date_from':query.get('date1'),'date_to':query.get('date2'),'attribution':query.get('attribution'),
                'filters':query.get('filters'),'values':dict(zip(query.get('metrics',[]),data['totals'])),
                'quality':report_quality(data)}
    quality=[{'file':name+'.json',**report_quality(data)} for name,data in reports.items() if 'query' in data or 'collection_error' in data]
    values={}
    for data in reports.values():
        if 'query' not in data or not data.get('totals'):continue
        # Only the primary human all-goal reports are eligible for the goal inventory.
        query=data['query']
        if query.get('dimensions'):continue
        human_period=(human or {}).get('query',{})
        if (query.get('date1'),query.get('date2'),query.get('filters'))!=(human_period.get('date1'),human_period.get('date2'),human_period.get('filters')):continue
        for metric,value in zip(query['metrics'],data['totals']):
            if re.match(r'ym:s:goal\d+(visits|reaches)$',metric):values[metric]=value
    goals=[]
    for goal in reports.get('goals',{}).get('goals',[]):
        goal_id=goal['id']
        goals.append({'id':goal_id,'name':goal['name'],'type':goal['type'],
                      'visits':values.get(f'ym:s:goal{goal_id}visits'),'reaches':values.get(f'ym:s:goal{goal_id}reaches'),
                      'interpretation':'событие формы, доставка не проверена' if goal['type']=='form' else
                                       'просмотр URL, не подтверждённая заявка' if goal['type']=='url' else
                                       'действие/микроконверсия, не подтверждённый лид'})
    breakdowns=[]
    for name,data in reports.items():
        if not name.startswith('selected_goals_'):continue
        rows=[]
        metrics=data.get('query',{}).get('metrics',[])
        for row in data.get('data',[]):
            mapped=dict(zip(metrics,row.get('metrics',[])))
            dimensions=row.get('dimensions',[])
            for metric in metrics:
                match=re.fullmatch(r'ym:s:goal(\d+)visits',metric)
                if not match:continue
                goal=match.group(1)
                rows.append({'report':name,'dimension':json.dumps(dimensions,ensure_ascii=False),
                    'goal_id':goal,'sessions':mapped.get('ym:s:visits'),
                    'goal_visits':mapped.get(metric),'goal_reaches':mapped.get(f'ym:s:goal{goal}reaches'),
                    'conversion_percent':mapped.get(f'ym:s:goal{goal}conversionRate')})
        query=data.get('query',{})
        breakdowns.append({'file':name+'.json','quality':report_quality(data),'rows':rows,
                           'query':{k:query.get(k) for k in ('date1','date2','ids','dimensions','filters','attribution','metrics')},
                           'totals':dict(zip(metrics,data.get('totals') or [])),
                           'scope':manifest.get('goal_scope') or 'human'})
    result={'schema_version':'seo-yandex/1','kind':'metrica_summary','created_at':now(),
            'counter_id':counter.get('id') or next(iter(ids),None),'site':counter.get('site',manifest.get('website')),
            'timezone':counter.get('time_zone_name',manifest.get('timezone')),
            'execution_status':'partial' if manifest.get('stopped_early') or any(q['collection_error'] or q['pagination_error'] for q in quality) else 'complete',
            'stop_reason':manifest.get('stop_reason'),
            'human':baseline(human),'organic_including_maps':baseline(organic),
            'selected_goal_ids':manifest.get('selected_goal_ids',[]),
            'goals':goals,'goal_breakdowns':breakdowns,'quality':quality,'input_directory':str(directory),
            'limitations':['Goal visits and reaches are not confirmed leads or contracts.',
                           'Users overlap between grouped rows; do not sum them.',
                           'Suppressed detailed rows and collection errors are not zeros.',
                           'No search positions, impressions or Wordstat volume are inferred from Metrica.']}
    out=new_output(output)
    write_json(out/'metrica-summary.json',result)
    if breakdowns:
        with (out/'goal-breakdowns.csv').open('w',encoding='utf-8-sig',newline='') as stream:
            fields=['report','dimension','goal_id','sessions','goal_visits','goal_reaches','conversion_percent']
            writer=csv.DictWriter(stream,fieldnames=fields,delimiter=';');writer.writeheader()
            for item in breakdowns:writer.writerows(item['rows'])
    lines=['# Метрика: проверяемая сводка','',f"Счётчик: {result['counter_id']}; сайт: {result['site']}.",
           f"Состояние выгрузки: {result['execution_status']}; причина остановки: {result['stop_reason']}.",'']
    for key,title in [('human','Визиты без отмеченных роботов'),('organic_including_maps','Поиск, включая Карты')]:
        data=result[key]
        if data:
            lines += ['## '+title,'',f"Период: {data['date_from']} - {data['date_to']}; атрибуция: {data['attribution']}.",'',
                      '| Показатель | Значение |','| --- | --- |']
            lines += [f'| {metric} | {value} |' for metric,value in data['values'].items()]
        else:lines += ['## '+title,'','Данные не получены.']
    lines += ['','## Цели: не суммировать как лиды','','| ID / цель | Целевые визиты | Достижения | Интерпретация |','| --- | --- | --- | --- |']
    for goal in goals:
        lines.append(f"| {goal['id']} / {goal['name']} | {goal['visits'] if goal['visits'] is not None else 'не получено'} | {goal['reaches'] if goal['reaches'] is not None else 'не получено'} | {goal['interpretation']} |")
    if breakdowns:
        lines+=['','Разрезы выбранных целей: goal-breakdowns.csv. Качество каждой части сохранено в JSON; повторяющиеся визиты разных частей не суммировать.']
        for part in breakdowns:
            lines.extend(['',f"Сегмент {part['scope']} · {part['file']} · визиты {part['totals'].get('ym:s:visits','—')}, в детализации {part['quality']['visible_rows_sum']}."])
            for key,number in part['totals'].items():
                match=re.fullmatch(r'ym:s:goal(\d+)visits',key)
                if match:
                    goal=match.group(1)
                    lines.append(f"- Цель {goal} · целевые визиты {number}, достижения {part['totals'].get('ym:s:goal'+goal+'reaches','—')}.")
    restricted=[q for q in quality if q['contains_sensitive_data']]
    errors=[q for q in quality if q['collection_error'] or q['pagination_error']]
    lines += ['','## Качество и ограничения','',f'Ответов с признаком ограничения детализации: {len(restricted)}; ошибок/неполной пагинации: {len(errors)}.',
              '', 'Полное покрытие и параметры находятся в metrica-summary.json. Отсутствие семплирования не снимает ограничения приватности.',
              '', 'Заявки, состоявшиеся звонки и сделки требуют проверки доставки/CRM. Поиск Яндекса и Карты учитывать отдельными детальными источниками.','']
    (out/'REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
    write_json(out/'manifest.json',{'tool':'seo-yandex','created_at':now(),'kind':'metrica_summary','input_directory':str(directory),
                                   'files':['metrica-summary.json','REPORT.md']+(['goal-breakdowns.csv'] if breakdowns else []),'contains_credentials':False})
    return result
