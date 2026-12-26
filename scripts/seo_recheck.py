"""One immutable recheck per run. Separate delivery, recrawl and measured response."""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from seo_core import clean_url, compare_snapshots, md_escape, new_output, now, read_json, sha, write_json
from seo_gsc import validate_property
from seo_gsc_reports import report_config, timestamp
from seo_imports import performance_data
from seo_link_graph import page_graph, overview
from seo_visibility import canonical_url, target_map

SCHEMA='seo-bond/recheck/1'


def need(condition,message):
    if not condition:
        raise ValueError('Повторная проверка. '+message)


def file_info(path):
    p=Path(path).resolve()
    return dict(file=str(p),sha256=sha(p.read_bytes()))


def read_snapshot(path,config,website,allowed):
    doc=read_json(path)
    need(doc.get('kind')=='technical_snapshot' and doc['project']['website']==website
         and (not doc['project'].get('id') or doc['project']['id']==config.get('project')),
         'Выбери технический снимок текущего проекта.')
    pages={}
    for p in doc['pages']:
        url=canonical_url(p['requested_url'],website,allowed)
        need(url not in pages and url==p['requested_url'],'Повтор или неоднозначный URL в снимке.')
        pages[url]=p
    dt=doc['source'].get('collected_at') if doc['mode']=='offline' else doc['created_at']
    need(dt,'Нужна фактическая дата сбора HTML с часовым поясом.')
    return doc,pages,timestamp(dt)


def change_record(data,website,allowed,targets):
    def addr(value):
        return canonical_url(value,website,allowed)
    def field(name):
        s=data.get(name,'')
        need(isinstance(s,str) and len(s)<=1200,'Проверь поля журнала.')
        return ' '.join(s.split())
    template=field('template')
    urls=data.get('urls') or [url for url,v in targets.items() if template and v['format']==template]
    controls=data.get('controls',[])
    need(isinstance(urls,list) and 0<len(urls)<=500 and isinstance(controls,list) and len(controls)<=500,
         'Укажи URL или существующий формат из карты страниц.')
    urls=sorted(set(map(addr,urls)))
    controls=sorted(set(map(addr,controls)))
    need(not set(controls)&set(urls),'Контрольные и изменённые URL пересекаются.')
    c={key:field(key) for key in ('engine','kind','action','reason','published_at','signal','rollback','anchor','expected','source','interference')}
    need(c['engine'] in ('google','yandex') and c['kind'] in ('link','title','canonical','index','release')
         and c['signal'] in ('clicks','impressions') and all(c[k] for k in ('action','reason','rollback')),
         'Укажи поисковик, вид правки, основание, действие, показатель и критерий отмены.')
    if c['published_at']:
        timestamp(c['published_at'])
    if c['kind']=='link':
        need(c['source'] and c['anchor'] and len(urls)==1,'Проверь страницу-источник, текст ссылки и единственную цель.')
        c['source']=addr(c['source'])
        need(c['source']!=urls[0],'Нужна ссылка на другую страницу.')
    if c['kind']=='title':
        need(c['expected'],'Укажи ожидаемый title.')
    if c['kind']=='canonical' and c['expected']:
        c['expected']=addr(c['expected'])
    return dict(c,urls=urls,controls=controls,template=template)


def direct(p):
    return p and p.get('status')==200 and p.get('html_available') and p.get('url')==p['requested_url']


def tech(url,c,old,pages,graph,original,preview):
    page=pages.get(url,{})
    previous=old.get(url,{})
    kind=c['kind']
    google=c['engine']=='google'
    crawl=page.get('google_crawl' if google else 'yandex_crawl')
    directive=page.get('google_index_directive' if google else 'index_directive')
    before_status=previous.get('status')
    details=dict(url=url,before_status=before_status,status=page.get('status'),crawl=crawl,directive=directive,
                 evidence=None,candidate=None)
    good=direct(page)
    unknown=page.get('status') is None or (page.get('status')==200 and not page.get('html_available'))
    if kind=='link':
        def match(g):
            return next((e for e in g['edges'] if e['source']==c['source'] and e['target']==url
                         and e['anchor']==c['anchor'] and e['region']=='content'),None)
        details.update(evidence=match(graph),before_link=match(original),
                       candidate=next(iter(original['candidates']),None))
        good=good and details['evidence']
        if page.get('status')==200 and c['source'] not in graph['details']:
            unknown=True
    if kind=='title':
        details.update(before_value=previous.get('title'),value=page.get('title'))
        good=good and page.get('title')==c['expected']
    if kind=='canonical':
        details.update(before_value=previous.get('canonical_absolute'),value=page.get('canonical_absolute'))
        good=good and page.get('canonical_absolute')==(c['expected'] or url)
    if kind in ('index','release'):
        good=good and crawl==directive=='clear'
        if direct(page) and 'blocked' not in (crawl,directive) and not good:
            unknown=True
    details['already_present']=bool(
        (kind=='link' and details['before_link']) or
        (kind in ('title','canonical') and direct(previous) and good and details['before_value']==details['value']) or
        (kind=='index' and direct(previous) and previous.get('google_crawl' if google else 'yandex_crawl')=='clear'
         and previous.get('google_index_directive' if google else 'index_directive')=='clear'))
    details['technical']='pending' if unknown else 'failed' if not good else 'preview' if preview else 'verified'
    return details


def index_checks(c,path,website,allowed,published,scope):
    if not path:
        return {}
    doc=read_json(path)
    google=c['engine']=='google'
    if google:
        need(doc.get('schema')=='seo-bond/gsc-inspection/1' and (not scope or doc['site_url']==scope),
             'Нужна проверка индекса того же ресурса Google.')
        accept=validate_property(doc['site_url'],website,allowed)
        need(all(accept(urlsplit(u)) for u in c['urls']),'Целевой адрес за пределами ресурса Google.')
    else:
        need(doc.get('website')==website and doc.get('source')=='Яндекс Вебмастер API',
             'Нужна выборка Вебмастера текущего сайта.')
    result={}
    for r in doc['records' if google else 'urls']:
        u=canonical_url(r['url'],website,allowed)
        need(not google or accept(urlsplit(u)),'Результат проверки за пределами ресурса Google.')
        need(u not in result,'URL повторяется в индексе.')
        when=r.get('lastCrawlTime' if google else 'last_access')
        received=r.get('received') if google else doc.get('observed')
        state='pending'
        if published and when and received and not r.get('error'):
            try:
                fresh=published<timestamp(when)<=timestamp(received)<=datetime.now(timezone.utc)
            except ValueError:
                fresh=False
            if fresh:
                if google:
                    dst=c['expected'] if c['kind']=='canonical' and c['expected'] else u
                    if r.get('index_state')=='indexed' and r.get('googleCanonical')==dst:
                        state='observed'
                    elif r.get('index_state') in ('excluded','error') or r.get('googleCanonical') not in (None,dst):
                        state='review'
                elif r.get('status')=='В выборке':
                    state='observed'
        result[u]=dict(index=state,crawled_at=when,index_checked=received)
    return result


def search_evidence(path,website,allowed,c):
    if not path:
        return {},None
    d=read_json(path)
    need(d.get('schema')=='seo-bond/diagnosis/1' and d['website']==website and c['engine'] in d['sources'],
         'Нужна диагностика этого сайта и поисковика.')
    source=d['sources'][c['engine']]
    w=source['windows'][-2:]
    need(len(w)==2 and w[0]['scope']==w[1]['scope'] and w[0]['timezone']==w[1]['timezone'],
         'Проверь периоды и охват диагностики.')
    if c['engine']=='google':
        validate_property(w[0]['scope'],website,allowed)
    pages={canonical_url(p['key'],website,allowed):p for p in source.get('pages',[])}
    return pages,dict(windows=w,incident=bool(d.get('incident') or source.get('issues')),changes=d.get('changes'))


def effect(c,published,rows,search,checks,controls_ok):
    result=dict(state='open',causal=False,delta=None,signal=c['signal'],windows=search['windows'] if search else [])
    def hold(reason):
        return dict(result,reason=reason)
    if not published:
        return hold('Нет подтверждённой даты публикации.')
    if any(p['already_present'] for p in checks):
        return hold('Заявленное состояние уже встречалось до правки. Сверить версию или уточнить область изменения.')
    if not search:
        return hold('Нужны сопоставимые окна поисковой диагностики.')
    a,b=search['windows']
    if search['incident']:
        return hold('Проверить сбой и полноту данных поиска.')
    try:
        day=published.astimezone(ZoneInfo(a['timezone'])).date()
    except ZoneInfoNotFoundError:
        return hold('Нет данных часового пояса поиска.')
    start,stop,start2,stop2=[date.fromisoformat(x) for x in (a['begin'],a['end'],b['begin'],b['end'])]
    days=(stop-start).days+1
    if not (stop<day<start2 and days==(stop2-start2).days+1 and days>=7 and days%7==0
            and stop2<datetime.now(ZoneInfo(a['timezone'])).date()):
        return hold('Нужны равные полные недели по разные стороны публикации без дня релиза.')
    if any(p['technical']!='verified' or p['index']!='observed' for p in checks):
        return hold('Сначала подтвердить внедрение и индекс после публикации.')
    if any(timestamp(p['crawled_at']).astimezone(ZoneInfo(a['timezone'])).date()>stop2 for p in checks):
        return hold('Окно завершилось до подтверждённого обхода.')
    def pair(urls):
        if not urls or any(not rows.get(u,{}).get(k) for u in urls for k in ('before','after')):
            return None
        return [{m:sum(rows[u][k][m] for u in urls) for m in ('clicks','impressions')} for k in ('before','after')]
    measured=pair(c['urls'])
    if not measured:
        return hold('Нет обеих строк для каждого целевого URL. Пропуски не заменены нулями.')
    left,right=measured
    result.update(before=left,after=right,days=days)
    if min(left['impressions'],right['impressions'])<100 or left['clicks']+right['clicks']<10:
        return hold('Малая выборка. Показаны только исходные числа.')
    if c['controls']:
        result['control']=pair(c['controls'])
        if not controls_ok or not result['control']:
            return hold('Состав или содержимое контрольных страниц изменились либо отсутствуют данные.')
        if any(not rows[u].get('prior_before') for u in c['urls']+c['controls']):
            return hold('Для проверки прошлой динамики контрольной группы нужно ещё одно окно до публикации.')
        def trend(urls):
            return sum(rows[u]['before'][c['signal']]-rows[u]['prior_before'][c['signal']] for u in urls)
        result['prior_deltas']=[trend(group) for group in (c['urls'],c['controls'])]
    if c['interference'] or search['changes']:
        return hold('Есть параллельные изменения. Проверь их влияние отдельно.')
    return dict(result,state='early' if days<28 else 'observed',delta=right[c['signal']]-left[c['signal']],
                reason='Наблюдаемая разница за выбранные периоды. Причинность не установлена.')

def performance(paths_before,paths_after,urls,published):
    if not paths_before and not paths_after:
        return None
    samples=[]
    field=[]
    settings=None
    seen=set()
    for i,paths in enumerate((paths_before,paths_after)):
        group=[]
        for path in paths or []:
            raw=read_json(path)
            parsed=performance_data(raw)
            lh=raw.get('lighthouseResult',raw)
            lab=parsed['lab']
            url=clean_url(lab['final_url']) if lab['final_url'] else None
            opts=lh.get('configSettings') or {}
            key=[url,lh.get('lighthouseVersion'),opts.get('formFactor'),opts.get('throttlingMethod'),
                 opts.get('throttling'),opts.get('screenEmulation'),opts.get('emulatedUserAgent'),opts.get('locale')]
            need(url in urls and all(key[:4]) and (settings is None or settings==key),
                 'Для медиан нужны одинаковые URL, версия Lighthouse, устройство и настройки.')
            settings=key
            t=timestamp(lab['fetch_time'])
            need(t not in seen and t<=datetime.now(timezone.utc) and (not published or (t<published if i==0 else t>published)),
                 'Проверь даты и дубли измерений Lighthouse.')
            seen.add(t)
            items=lh['audits'].get('network-requests',{}).get('details',{}).get('items',[])
            lab.update(requests=len(items) if items else None,
                       bytes=sum(v['transferSize'] for v in items) if items and all('transferSize' in v for v in items) else None)
            group.append(lab)
            if parsed['field']['source']:
                f=parsed['field']
                scope=f.get('scope')
                address=(scope.get('url') or scope.get('origin')) if isinstance(scope,dict) else scope
                need(address and clean_url(address) in (url,urlsplit(url)._replace(path='/',query='',fragment='').geturl()),
                     'Полевые данные относятся к другому адресу.')
                field.append(dict(period=i,**f))
        need(len(group)>=3,'Нужны минимум три измерения на каждый период.')
        samples.append(group)
    need(max(timestamp(x['fetch_time']) for x in samples[0])<min(timestamp(x['fetch_time']) for x in samples[1]),
         'Серии измерений пересекаются.')
    metrics={}
    for m in ('lcp_ms','cls','tbt_ms','performance_score','requests','bytes'):
        if all(r.get(m) is not None for group in samples for r in group):
            a,b=[median(x[m] for x in group) for group in samples]
            metrics[m]=dict(before=a,after=b,regression=b<a if m=='performance_score' else b>a)
    need(metrics,'В сериях нет общих измерений.')
    return dict(settings=settings,medians=metrics,field=field,samples=samples)


def compare_dom(path,config,website,allowed,pages,graph,urls):
    doc,rendered,t=read_snapshot(path,config,website,allowed)
    need(doc['mode']=='offline','Передай снимок сохранённого мобильного DOM после JS.')
    dom=page_graph(doc,path,website,allowed)
    result=[]
    for url in urls:
        if url not in dom['details'] or url not in graph['details']:
            result.append(dict(url=url,missing=True))
            continue
        def values(g,p):
            links=sorted({x['target'] for x in g['edges'] if x['source']==url})
            return dict(g['details'][url],links=links,canonical=p.get('canonical_absolute'),
                        robots=p.get('index_meta'),google_robots=p.get('google_index_meta'),
                        schema=sha(json.dumps(p.get('schema'),sort_keys=True).encode()),errors=p.get('schema_json_errors'))
        raw,js=values(graph,pages[url]),values(dom,rendered[url])
        result.append(dict(url=url,observed=t.isoformat(),differences={k:[raw[k],js[k]] for k in raw if raw[k]!=js[k]}))
    return result


def recheck(project,output,before,after,change=None,previous=None,inspection=None,diagnosis=None,
            cms=None,rendered=None,lab_before=None,lab_after=None,preview=False,next_check=None,published_at=None):
    config,website,allowed=report_config(project)
    targets=target_map(config,website,allowed)
    first,old,start=read_snapshot(before,config,website,allowed)
    last,pages,end=read_snapshot(after,config,website,allowed)
    need(start<end and end<=datetime.now(timezone.utc),'Проверь последовательность и время сбора снимков.')
    need(bool(change)!=bool(previous),'Передай запись об изменении или предыдущий замер.')
    prior=read_json(previous) if previous else None
    if previous:
        need(prior.get('schema')==SCHEMA and prior['website']==website and prior['project']==config.get('project')
             and prior['files']['before']['sha256']==file_info(before)['sha256'] and timestamp(prior['after'])<=end,
             'Нельзя менять проект, исходный снимок или возвращаться к более раннему замеру.')
    change_data=read_json(change) if change else prior['change']
    c=change_record(change_data,website,allowed,targets)
    if published_at:
        need(not c['published_at'] and not preview,'Дату уже зарегистрированной публикации менять нельзя.')
        c['published_at']=published_at
    published=timestamp(c['published_at']) if c['published_at'] else None
    if not preview:
        need(published and start<published<end,'Время публикации должно находиться строго между снимками.')
    else:
        need(not published,'Для превью оставь дату публикации пустой.')
    uid=sha(json.dumps([website,config.get('project'),dict(c,published_at=''),start.isoformat()],sort_keys=True).encode())[:20]
    need(not previous or uid==prior['id'],'Предыдущая запись изменилась.')
    evidence={key:file_info(path) for key,path in [('before',before),('after',after),('change',change),
              ('previous',previous),('inspection',inspection),('diagnosis',diagnosis),('cms',cms),('rendered',rendered)] if path}
    for key,seq in [('lab_before',lab_before),('lab_after',lab_after)]:
        if seq:
            evidence[key]=[file_info(p) for p in seq]
    changes=compare_snapshots(first,last)
    original=page_graph(first,before,website,allowed,c['anchor'],c['source'])
    graph=page_graph(last,after,website,allowed)
    scope=None
    rows,search=search_evidence(diagnosis,website,allowed,c)
    if search:
        scope=search['windows'][-1]['scope']
    index=index_checks(c,inspection,website,allowed,published,scope)
    inventory=None
    if cms:
        content=read_json(cms)
        need(content['website']==website and isinstance(content['urls'],list),'Проверь сайт и адреса выгрузки CMS.')
        inventory={canonical_url(u,website,allowed) for u in content['urls']}
    selected=set(targets)|set(c['urls'])|set(c['controls'])
    overview_new=overview(last,graph,website,selected,inventory,set(rows) if search and not search['incident'] else None)
    overview_old=overview(first,original,website,selected)
    checks=[]
    for u in c['urls']:
        item=tech(u,c,old,pages,graph,original,preview)
        item.update(index.get(u,dict(index='pending',crawled_at=None)))
        checks.append(item)
    controls_ok=all(u in graph['details'] and u in original['details'] and
                    old[u]['body_sha256']==pages[u]['body_sha256'] for u in c['controls'])
    impact=effect(c,published,rows,search,checks,controls_ok)
    dates=[(published.date()+timedelta(days=n)).isoformat() for n in (7,28,56)] if published else []
    if next_check:
        need(date.fromisoformat(next_check)>end.date(),'Следующий замер должен быть позже снимка.')
    latest=now()
    due=next_check or next((x for x in dates if x>=latest[:10]),None)
    diffs=[]
    for url in sorted(set(old)|set(pages)):
        a,b=old.get(url,{}),pages.get(url,{})
        fields=('status','location','url','canonical_absolute','google_crawl','yandex_crawl','google_index_directive','index_directive','title','h1')
        changed={key:[a.get(key),b.get(key)] for key in fields if a.get(key)!=b.get(key)}
        extra={}
        if url in original['details'] and url in graph['details']:
            x,y=[{(e['target'],e['anchor'],e['region']) for e in g['edges'] if e['source']==url} for g in (original,graph)]
            if x!=y:
                extra=dict(added=sorted(y-x),removed=sorted(x-y))
        if changed or extra:
            diffs.append(dict(url=url,covered=bool(a and b),changes=changed,links=extra))
    formats={}
    for url in selected:
        fmt=targets.get(url,{}).get('format') or (c['template'] if url in c['urls'] else '') or 'Без формата'
        stats=formats.setdefault(fmt,dict(pages=0,checked=0,risks=[]))
        stats['pages']+=1
        p=pages.get(url,{})
        if p.get('status') is not None:
            stats['checked']+=1
        if not direct(old.get(url)) or not p.get('status'):
            continue
        risks=[]
        if p['status']!=200:
            risks.append('HTTP '+str(p['status']))
        for key in ('google_crawl','yandex_crawl','google_index_directive','index_directive'):
            if old[url].get(key)=='clear' and p.get(key)=='blocked':
                risks.append(key)
        if old[url].get('canonical_absolute')==url and p.get('canonical_absolute')!=url:
            risks.append('canonical')
        if risks:
            stats['risks'].append(dict(url=url,fields=risks))
    history=prior['history'][:] if previous else []
    history.append(dict(recorded=latest,after=end.isoformat(),files=evidence,preview=preview,technical=[x['technical'] for x in checks],
                        index=[x['index'] for x in checks],effect=impact,next_check=due))
    data=dict(schema=SCHEMA,website=website,project=config.get('project'),id=uid,change=c,files=evidence,preview=preview,
              before=start.isoformat(),after=end.isoformat(),checks=checks,graph=overview_new,prior_pages=overview_old['pages'],
              templates=formats,diff=changes['counts'],changes=diffs,controls_unchanged=controls_ok if c['controls'] else None,
              effect=impact,history=history,checkpoints=dates,next_check=due,search=search,
              mobile=compare_dom(rendered,config,website,allowed,pages,graph,c['urls']) if rendered else [],
              speed=performance(lab_before,lab_after,c['urls'],published))
    actions=[]
    if preview:
        actions.append('После публикации указать время выкладки и проверить публичную версию.')
    if any(p['technical'] in ('failed','pending') for p in checks):
        actions.append('Проверить адреса без подтверждения внедрения и повторить снимок.')
    if any(group['risks'] for group in formats.values()):
        actions.append('Сверить новые запреты, ответы HTTP и canonical в затронутых шаблонах.')
    if not preview and any(p['index']!='observed' for p in checks):
        actions.append('Проверить последнюю дату обхода и выбранный адрес в поисковике.')
    if impact['state']!='observed' and published:
        actions.append('Сверить окна и охват поисковой статистики. При отсутствии исходного окна использовать наблюдение после релиза без оценки прироста.')
    data['actions']=actions[:3]
    data['execution_status']='partial' if any(r['technical']=='pending' for r in checks) else 'complete'
    out=new_output(output)
    write_json(out/'recheck.json',data)
    (out/'REPORT.md').write_text(markdown(data),encoding='utf-8')
    return dict(execution_status=data['execution_status'],decision=uid,checks=len(checks),effect=impact['state'],next_check=due)


def markdown(d):
    def val(v):
        return md_escape(v) if v is not None else '—'
    tech_labels={'verified':'Подтверждено','failed':'Не выполнено','pending':'Нет данных','preview':'Только превью'}
    index_labels={'observed':'Подтверждён обход и индекс','pending':'Ожидает проверки','review':'Проверить индекс'}
    c=d['change']
    e=d['effect']
    lines=['# Повторная проверка · '+d['id'],'',d['website']+' · '+c['engine']+(' · '+val(c['template']) if c['template'] else ''),
           '',val(c['action']),'','Основание — '+val(c['reason']), 'Публикация — '+val(c['published_at'] or None),
           'Критерий отмены — '+val(c['rollback']), 'Помехи — '+val(c['interference'] or 'не указаны'),
           '', '## Результат','',e['reason']]
    for action in d['actions']:
        lines.append('- '+action)
    if e.get('before'):
        lines.append(f"{e['signal']} · {e['before'][e['signal']]} → {e['after'][e['signal']]}. Разница — {val(e['delta'])}.")
    for w in e['windows']:
        lines.append(f"- {w['begin']} — {w['end']} · {w['timezone']} · {val(w['scope'])}")
    if d['preview']:
        lines.append('Проверено превью. Для приёмки нужен публичный снимок после выкладки.')
    else:
        lines.extend(['','Контрольные даты — '+', '.join(d['checkpoints'])+'.',
                      'Следующий замер — '+(d['next_check'] or 'назначить вручную')+'.'])
    lines.extend(['','| URL | Внедрение | Индекс | Последний обход | Глубина до → после | Доноры в тексте / навигации |',
                  '|---|---|---|---|---|---|'])
    for p in d['checks']:
        u=p['url']
        g=d['graph']['pages'][u]
        a=d['prior_pages'][u]
        lines.append(f"| {val(u)} | {tech_labels[p['technical']]} | {index_labels[p['index']]} | {val(p['crawled_at'])} | {val(a['depth'])} → {val(g['depth'])} | {g['content']} / {g['navigation']} |")
    for p in d['checks']:
        for key,label in [('candidate','Фраза до правки'),('evidence','Найденная ссылка')]:
            r=p[key]
            if r:
                lines.extend(['',f"{label} · {val(r['source'])} · {val(r['section'])} · «{val(r.get('anchor',r.get('phrase')))}» → {val(p['url'])}"])
    lines.extend(['','## Охват проверки','',
                  f"До — {d['before']}. После — {d['after']}.",
                  'Глубина считается от главной по ссылкам в доступном HTML. Отсутствие пути в выборке не доказывает изоляцию страницы.',
                  'Страниц без исходного HTML среди ответов 200 с разметкой — '+str(len(d['graph']['missing_html']))+'.',
                  'Обход ограничен.' if not d['graph']['complete'] else 'Очередь обхода исчерпана.'])
    for fmt,s in d['templates'].items():
        lines.append(f"- {val(fmt)} · проверено {s['checked']} из {s['pages']}, рисков {len(s['risks'])}.")
        for r in s['risks']:
            lines.append(f"  - {val(r['url'])} · {', '.join(r['fields'])}")
    if d['mobile']:
        lines.extend(['','## Мобильный DOM','', 'Браузерный снимок после JS. Представление Googlebot неизвестно.'])
        for r in d['mobile']:
            lines.append('- '+val(r['url'])+' · '+('пропуск' if r.get('missing') else ', '.join(r['differences']) or 'различий не найдено'))
    if d['speed']:
        lines.extend(['','## Lighthouse · медианы',''])
        for k,r in d['speed']['medians'].items():
            lines.append(f"- {k} · {r['before']} → {r['after']}"+(' · проверить ухудшение' if r['regression'] else ''))
        lines.append('Полевые данные CrUX с областью и периодом наблюдения приведены отдельно в JSON.' if d['speed']['field'] else 'Полевых данных нет.')
    lines.extend(['','## Источники и журнал','',f"Замеров в цепочке — {len(d['history'])}. Полный граф, различия и история сохранены в recheck.json."])
    for key,item in d['files'].items():
        for f in item if isinstance(item,list) else [item]:
            lines.append('- ['+key+']('+Path(f['file']).as_uri()+') · '+f['sha256'][:12])
    return '\n'.join(lines)+'\n'
