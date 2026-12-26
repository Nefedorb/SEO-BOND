"""Offline Search Console imports. No credentials, account lookup or requests."""
import csv
from datetime import date
import io
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from seo_core import clean_url, new_output, now, project_config, sha, write_json

LIMIT = 12_000_000
TYPES = ('web','image','video','news','discover','googleNews','webMultimodal')
DIMENSIONS = ('page','query','date','country','device','searchAppearance','brandedClassification','hour')
LABELS = {
    'page': ('top pages','pages','page','популярные страницы','страницы','страница','url'),
    'query': ('top queries','queries','query','популярные запросы','запросы','запрос'),
    'date': ('date','дата'), 'country': ('country','countries','страна','страны'),
    'device': ('device','devices','устройство','устройства'),
    'searchAppearance': ('search appearance','вид в поиске','вид в результатах поиска'),
    'clicks': ('clicks','клики','количество кликов'), 'impressions': ('impressions','показы','количество показов'),
    'ctr': ('ctr','средний ctr'), 'position': ('position','average position','позиция','средняя позиция'),
}
ALIASES = {alias:key for key,aliases in LABELS.items() for alias in aliases}


def require(ok, message='Проверь формат выгрузки Search Console.'):
    if not ok:
        raise ValueError(message)


def read_bytes(path):
    with Path(path).open('rb') as stream:
        raw=stream.read(LIMIT+1)
    require(0<len(raw)<=LIMIT,'Нужен непустой файл GSC до 12 МБ.')
    return raw


def decode(raw):
    try:
        return raw.decode('utf-8-sig')
    except UnicodeError:
        try: return raw.decode('cp1251')
        except UnicodeError: raise ValueError('Не удалось определить кодировку GSC.') from None


def day(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (ValueError,TypeError):
        raise ValueError('Нужны даты GSC в формате ГГГГ-ММ-ДД.') from None


def number(value, metric):
    require(not isinstance(value,bool))
    text=str(value).strip().replace('\u00a0','').replace('\u202f','').replace(' ','').replace(',','.')
    percent=metric=='ctr' and text.endswith('%')
    try:
        n=float(text[:-1] if percent else text)
    except ValueError:
        raise ValueError('Некорректное число в GSC.') from None
    require(math.isfinite(n) and n>=0,'Недопустимое число в GSC.')
    if metric in ('clicks','impressions'):
        require(n.is_integer())
        return int(n)
    if metric=='position':
        require(n>=1)
    if percent:
        n/=100
    require(metric!='ctr' or n<=1)
    return n


def position(value,impressions):
    # Search Analytics reports a zero placeholder on days without impressions.
    if not impressions:
        number(value,'position_placeholder')  # Validate the field even when the metric is undefined.
        return None
    return number(value,'position')


def csv_rows(text):
    line=text.splitlines()[0]
    delimiter=max((',', ';','\t'),key=line.count)
    reader=csv.reader(io.StringIO(text,newline=''),delimiter=delimiter,strict=True)
    names=[ALIASES.get(k.strip().casefold()) for k in next(reader)]
    require(None not in names and len(set(names))==len(names) and {'clicks','impressions'}<=set(names),
            'Ожидается одна таблица GSC с заголовками, кликами и показами.')
    dimensions=[k for k in names if k in DIMENSIONS]
    require(dimensions)
    rows=[]
    for cells in reader:
        if not cells: continue
        require(len(cells)==len(names))
        row=dict(zip(names,(x.strip() for x in cells)))
        row['keys']=[row.pop(k) for k in dimensions]
        rows.append(row)
    return dimensions,rows


def compatible(explicit, embedded):
    require(not explicit or not embedded or explicit==embedded,'Параметры GSC противоречат описанию запроса.')
    return explicit or embedded


def validate_property(prop,website,allowed):
    require(isinstance(prop,str) and prop,'Укажи ресурс GSC, например sc-domain:example.com.')
    host=urlsplit(website).hostname
    if prop.startswith('sc-domain:'):
        domain=prop[10:].lower()
        require(domain==host or (domain in allowed and host.endswith('.'+domain)),
                'Ресурс GSC не соответствует домену проекта.')
        return lambda p: p.hostname==domain or p.hostname.endswith('.'+domain)
    prefix=urlsplit(prop)
    require(prefix.scheme==urlsplit(website).scheme and prefix.hostname in allowed and prefix.path.startswith('/')
            and not prefix.username and not prefix.password and not prefix.port and not prefix.query and not prefix.fragment,
            'Проверь протокол и границы URL-prefix в GSC.')
    return lambda p: p.scheme==prefix.scheme and p.netloc.lower()==prefix.netloc.lower() and p.path.startswith(prefix.path)


def summarize(rows):
    if not rows:
        return None
    clicks=sum(r['clicks'] for r in rows)
    shows=sum(r['impressions'] for r in rows)
    return dict(clicks=clicks,impressions=shows,ctr=clicks/shows if shows else None)


def import_gsc(project,source,output,site_url=None,begin=None,end=None,search_type=None,request=None,scope=None,filters=None):
    config,website,allowed=project_config(project)
    raw=read_bytes(source)
    text=decode(raw).strip()
    require(text)
    warnings=[]
    is_json=text.startswith('{')
    if is_json:
        doc=json.loads(text)
        require(isinstance(doc,dict) and 'error' not in doc)
        site_url=compatible(site_url,doc.get('siteUrl'))
        require(not (request and 'request' in doc))
        req=json.loads(decode(read_bytes(request))) if request else doc.get('request')
        resp=doc.get('response',doc)
        require(isinstance(req,dict) and isinstance(resp,dict) and 'dimensions' in req,
                'Нужен запрос Search Analytics с dimensions в исходном порядке. Для общего итога укажи [].')
        require(not set(req)-{'dimensions','startDate','endDate','scope','type','searchType','rowLimit','startRow',
                              'dimensionFilterGroups','aggregationType','dataState'})
        dims=req['dimensions']
        rows=resp.get('rows',[])
        require('error' not in resp and ('rows' in resp or 'responseAggregationType' in resp))
        begin=compatible(begin,req.get('startDate'))
        end=compatible(end,req.get('endDate'))
        search_type=compatible(search_type,compatible(req.get('type'),req.get('searchType')) or 'web')
        scope=compatible(scope,req.get('scope','overall'))
        agg=resp.get('responseAggregationType',req.get('aggregationType','auto'))
    else:
        require(not request)
        try: dims,rows=csv_rows(text)
        except csv.Error: raise ValueError('Повреждён CSV Search Console.') from None
        req={}
        agg='unknown'
        warnings.append('Интерфейс отдаёт выборку до 1 000 строк. Фильтры и даты указаны при импорте.')
    prop_check=validate_property(site_url,website,allowed)
    begin,end=day(begin),day(end)
    search_type=search_type or 'web'
    scope=scope or 'overall'
    require(begin<=end and search_type in TYPES and scope in ('overall','generativeAi'))
    require(isinstance(dims,list) and all(k in DIMENSIONS for k in dims) and len(dims)==len(set(dims)))
    require(isinstance(rows,list) and len(rows)<=50000 and (dims or len(rows)<=1))
    require(agg in ('auto','byPage','byProperty','byNewsShowcasePanel','unknown'))
    require(req.get('dataState','final') in ('final','all','hourly_all'))
    groups=req.get('dimensionFilterGroups',[])
    require(isinstance(groups,list))
    page_filter=None
    filter_dims=set()
    for group in groups:
        require(isinstance(group,dict) and set(group)<={'filters','groupType'} and group.get('groupType','and')=='and')
        require(isinstance(group.get('filters'),list))
        for f in group['filters']:
            require(isinstance(f,dict) and set(f)<={'dimension','operator','expression'} and f.get('dimension') in DIMENSIONS)
            require(isinstance(f.get('expression'),str) and f.get('operator','equals') in ('equals','notEquals','contains','notContains','includingRegex','excludingRegex','in','notIn'))
            filter_dims.add(f['dimension'])
            if f['dimension']=='page' and f.get('operator','equals')=='equals':
                page_filter=compatible(page_filter,f['expression'])
    if scope=='generativeAi':
        require(search_type in ('web','webMultimodal','discover') and not (set(dims)|filter_dims)&{'query','searchAppearance','brandedClassification'})
    require(not ('brandedClassification' in set(dims)|filter_dims and 'query' in filter_dims))
    require(not (agg=='byProperty' and 'page' in set(dims)|filter_dims))

    def page_url(value):
        parts=urlsplit(value)
        require(not re.search(r'/(?:\.|%2e){1,2}(?:/|$)|%2f|%5c',parts.path,re.I) and parts.hostname in allowed and not parts.port and prop_check(parts),
                'URL из GSC вне проекта или выбранного ресурса.')
        return clean_url(value)

    if page_filter:page_filter=page_url(page_filter)
    if site_url.startswith('sc-domain:'):
        warnings.append('Доменный ресурс может включать поддомены. Строки без URL относятся к ресурсу целиком.')
    result=[]
    seen=set()
    for item in rows:
        require(isinstance(item,dict))
        keys=item.get('keys',[])
        require(isinstance(keys,list) and len(keys)==len(dims) and all(isinstance(k,str) and k.strip() for k in keys))
        record=dict(zip(dims,keys))
        if 'page' in record:
            record['page']=page_url(record['page'])
            require(not page_filter or record['page']==page_filter)
        elif page_filter:
            record['page']=page_filter
        if 'date' in record:require(begin<=day(record['date'])<=end)
        identity=tuple(record.values())
        require(identity not in seen,'Повтор строки GSC. Проверь измерения и дубли.')
        seen.add(identity)
        clicks=number(item.get('clicks'),'clicks')
        shows=number(item.get('impressions'),'impressions')
        require(clicks<=shows)
        if item.get('ctr') not in ('',None,'—','-'):
            ctr=number(item['ctr'],'ctr')
            require(abs(ctr-(clicks/shows if shows else 0))<=0.0051,'CTR не соответствует кликам и показам.')
        pos=item.get('position')
        pos=None if pos in (None,'','—','-') else position(pos,shows)
        if scope=='generativeAi' or search_type in ('discover','googleNews'):require(pos is None)
        record.update(clicks=clicks,impressions=shows,ctr=clicks/shows if shows else None,position=pos)
        result.append(record)
    cap=req.get('rowLimit',1000)
    offset=req.get('startRow',0)
    require(type(cap)==int and 1<=cap<=25000 and type(offset)==int and offset>=0)
    partial=bool(offset or len(rows)>=cap or req.get('dataState','final')!='final')
    if partial:warnings.append('Проверь продолжение выдачи, сдвиг начала и полноту периода. Данные могут быть неполными.')
    if not rows:warnings.append('Нет строк. Это не измеренный ноль.')
    if 'query' in dims:warnings.append('Часть запросов может быть скрыта. Сумма строк не заменяет общий итог.')
    if scope=='generativeAi':warnings.append('Срез ИИ входит в общий результат. Повторно складывать нельзя.')
    paired='query' in dims and bool('page' in dims or page_filter)
    visible=summarize(result)
    total=visible if not dims and not groups and not filters and agg=='byProperty' and not partial else None
    meta=dict(schema='seo-bond/gsc/1',source='search-analytics-json' if is_json else 'gsc-csv',
              website=website,project=config.get('project'),site_url=site_url,begin=begin,end=end,
              timezone='America/Los_Angeles',search_type=search_type,scope=scope,dimensions=dims,
              aggregation=agg,filters_note=filters or None,request=req,source_sha256=sha(raw),created=now(),
              paired=paired,execution_status='partial' if partial else 'observed',warnings=warnings,
              visible_rows=visible,resource_total=total,row_count=len(result))
    require(len(json.dumps(dict(meta,rows=result),ensure_ascii=False,indent=2).encode('utf-8'))<48_000_000,'Слишком большой результат GSC. Раздели выгрузку.')
    out=new_output(output)
    write_json(out/'gsc.json',dict(meta,rows=result))
    write_json(out/'manifest.json',meta)
    lines=['# Google Search Console', '',f'Период {begin} — {end} (PT). Тип поиска {search_type}, охват {scope}.',
           'Измерения — '+(', '.join(dims) or 'без детализации')+'.',f'Строк в файле — {len(result)}.',
           'Связь запроса и страницы подтверждена.' if paired else 'Связь запроса и страницы по этому файлу не установлена.']
    if visible:
        label='Итог ресурса' if total else 'Сумма доступных строк'
        lines.extend(['',f"{label} — {visible['clicks']} кликов, {visible['impressions']} показов."])
    lines+=['']+['- '+w for w in warnings]
    (out/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return {'execution_status':meta['execution_status'],'rows':len(result),'paired':paired}
