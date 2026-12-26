"""Read-only Google index records and independent brand / generative AI reports."""
from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from seo_core import clean_url, md_escape, new_output, now, project_config, read_json, write_json
from seo_google import Google, sites
from seo_gsc import require, summarize, validate_property
from seo_gsc_api import fetch, window


def report_config(project):
    config,website,allowed=project_config(project)
    # BB writes a self-contained public config. The workspace CLI uses a separate target map.
    path=Path(project)
    targets=path.with_name('search-targets.json')
    if path.name=='project.json' and targets.is_file():
        source=read_json(targets)
        for key in ('target_pages','brand_terms'):
            if key in source:
                config.setdefault('seo_toolkit',{})[key]=source[key]
    return config,website,allowed


def authorized(project,site,api):
    api=api or Google(project)
    require(any(entry['site']==site for entry in sites(project,api)),'gsc_property')
    return api


def safe_error(exc):
    return str(exc) if isinstance(exc,ValueError) and str(exc).startswith('gsc_') else 'gsc_response'


def optional_url(value):
    if isinstance(value,str):
        try:
            return clean_url(value)
        except ValueError:
            pass
    return None


def timestamp(text):
    try:
        value=datetime.fromisoformat(text.replace('Z','+00:00'))
        require(value.tzinfo is not None)
        return value
    except (AttributeError,TypeError,ValueError):
        raise ValueError('gsc_timestamp') from None


def queue(config,allowed,accept,lines,only_listed):
    targets=config.get('seo_toolkit',{}).get('target_pages',{})
    priorities={'loss':0,'changed':1,'target':2,'sample':3}
    by_url={}
    def add(raw,reason,changed,explicit):
        url=optional_url(raw)
        parts=urlsplit(url) if url else None
        if not (parts and parts.hostname in allowed and accept(parts) and parts.port is None):
            require(not explicit,'gsc_url')
            return
        require(reason in priorities,'gsc_queue')
        if changed:
            require(timestamp(changed)<=datetime.now(timezone.utc),'gsc_timestamp')
        item=by_url.get(url)
        if item:
            if priorities[reason]<priorities[item['reason']]:
                item['reason']=reason
            if changed and (not item['changed_at'] or timestamp(changed)>timestamp(item['changed_at'])):
                item['changed_at']=changed
            return
        by_url[url]=dict(url=url,reason=reason,changed_at=changed or None,
                         expected=targets.get(url,{}).get('index','unknown'))

    for line in lines:
        fields=[s.strip() for s in line.split('|')]
        require(1<=len(fields)<=3,'gsc_queue')
        add(fields[0],fields[1] if len(fields)>1 else 'sample',fields[2] if len(fields)>2 else None,True)
    for url,target in targets.items():
        if not only_listed and target.get('index')=='yes':
            add(url,'target',None,False)
    require(0<len(by_url)<=600,'gsc_queue')
    return sorted(by_url.values(),key=lambda entry:priorities[entry['reason']])


def technical(snapshot,config,website):
    if not snapshot:
        return {},None
    doc=read_json(snapshot)
    project=doc.get('project',{})
    require(doc.get('kind')=='technical_snapshot' and clean_url(project['website'])==website and
            (not project.get('id') or project['id']==config.get('project')),'gsc_snapshot')
    pages={p['requested_url']:p for p in doc['pages']}
    return pages,doc.get('source',{}).get('collected_at') or doc.get('created_at')


def index_record(item,data):
    status=data.get('inspectionResult',{}).get('indexStatusResult',{})
    require(isinstance(status,dict) and status,'gsc_response')
    record=dict(item)
    record.update({k:status.get(k) for k in ('verdict','coverageState','robotsTxtState','indexingState',
                  'lastCrawlTime','pageFetchState','crawledAs')})
    for key in ('googleCanonical','userCanonical'):
        record[key]=optional_url(status.get(key))
    record['sitemap']=[url for value in status.get('sitemap',[]) if (url:=optional_url(value))]
    rich=data['inspectionResult'].get('richResultsResult') or {}
    record['rich_results']=dict(verdict=rich.get('verdict'),types=[
        dict(type=group.get('richResultType'),issues=[dict(severity=i.get('severity'),message=i.get('issueMessage'))
              for entry in group.get('items',[]) for i in entry.get('issues',[])])
        for group in rich.get('detectedItems',[])])
    chosen=record['googleCanonical']
    declared=record['userCanonical']
    record['canonical_mismatch']=chosen!=declared if chosen and declared else None
    record['alternate']=chosen!=item['url'] if chosen else None
    crawl=record['lastCrawlTime']
    changed=item['changed_at']
    record['freshness']=('unknown' if not crawl else 'no_change_date' if not changed else
                         'stale' if timestamp(crawl)<timestamp(changed) else 'after_change')
    record['index_state']={'PASS':'indexed','NEUTRAL':'excluded','FAIL':'error'}.get(record['verdict'],'unknown')
    return record


def inspect_urls(project,site,output,lines=(),limit=10,snapshot=None,api=None,only_listed=False):
    config,website,allowed=report_config(project)
    require(1<=limit<=25,'gsc_limit')
    jobs=queue(config,allowed,validate_property(site,website,allowed),lines,only_listed)
    pages,snapshot_time=technical(snapshot,config,website)
    api=authorized(project,site,api)
    out=new_output(output)
    records=[]
    stop=None
    calls=0
    for item in jobs[:limit]:
        page=pages.get(item['url'],{})
        local=dict(status=page.get('status'),crawl=page.get('google_crawl','unknown'),
                   directive=page.get('google_index_directive','unknown'),canonical=optional_url(page.get('canonical_absolute')))
        calls+=1
        try:
            row=index_record(item,api.inspect(site,item['url']))
        except (ValueError,TypeError,AttributeError,KeyError) as exc:
            code=safe_error(exc)
            row=dict(item,index_state='unknown',error=code)
            stop=code
        row.update(technical=local,received=now())
        records.append(row)
        if row.get('error') in ('gsc_http_403','gsc_http_401','gsc_http_429','gsc_429','gsc_network','gsc_disabled'):
            break
    pending=jobs[len(records):]
    stop=stop or ('gsc_limit' if pending else None)
    summary=dict(execution_status='partial' if stop else 'complete',stop_reason=stop,calls=calls,
                 received=sum('error' not in r for r in records),queued=len(jobs))
    result=dict(summary,schema='seo-bond/gsc-inspection/1',source='URL Inspection API',site_url=site,
                snapshot_time=snapshot_time,retrieved=now(),records=records,pending=pending)
    report=['# Индекс Google', '',f'{site} · {calls} проверок из {len(jobs)}. Снимок сайта — {snapshot_time or "не выбран"}.',
            'Google показывает сохранённое состояние индекса. Запрос проверки не запускает переобход.',
            'Если обход был раньше правки, результат правки ещё не проверен. Неизвестный статус не означает исключение.',
            '','| Адрес | В индексе Google | Обход | Состояние после правки | Canonical сайта по Google | Выбор Google |',
            '|---|---|---|---|---|---|']
    ages={'no_change_date':'Дата не задана','stale':'Обход до правки','after_change':'Обход после правки'}
    for r in records:
        report.append('| '+' | '.join(md_escape(x) for x in (r['url'],r.get('coverageState') or r.get('error'),
              r.get('lastCrawlTime'),ages.get(r.get('freshness')),r.get('userCanonical'),r.get('googleCanonical')))+' |')
    report.extend(['','| Адрес | HTTP | Googlebot в снимке | Директивы в снимке | Canonical в снимке | Расширенные результаты Google |',
                   '|---|---:|---|---|---|---|'])
    state={'blocked':'Запрет','clear':'Открыто'}
    for r in records:
        local=r['technical']
        report.append('| '+' | '.join(md_escape(x) for x in (r['url'],local['status'],state.get(local['crawl']),
                      state.get(local['directive']),local['canonical'],r.get('rich_results',{}).get('verdict')))+' |')
        if r.get('canonical_mismatch') or r.get('alternate') or (local['canonical'] and r.get('googleCanonical')
                                                                 and local['canonical']!=r['googleCanonical']):
            r['review_canonical']=True
    for r in records:
        if r.get('review_canonical'):
            report.append('\nПроверь canonical, редиректы и внутренние ссылки для '+md_escape(r['url'])+'.')
    if pending:
        report.append(f'\nНе проверено из очереди — {len(pending)}. Список в inspection.json.')
    write_json(out/'inspection.json',result)
    (out/'REPORT.md').write_text('\n'.join(report)+'\n',encoding='utf-8')
    return summary


METRICS=('clicks','impressions')


def brand_groups(total,google,queries,terms):
    method='unavailable'
    groups={'branded':[],'non_branded':[]}
    if google and all(r['brandedClassification'].lower() in groups for r in google):
        method='google'
        for row in google:
            groups[row['brandedClassification'].lower()].append(row)
    elif terms and queries:
        method='dictionary'
        for row in queries:
            match=any(term in row['query'].casefold() for term in terms)
            groups['branded' if match else 'non_branded'].append(row)
    result={name:summarize(rows) for name,rows in groups.items()}
    unknown=None
    if total:
        difference={m:total[m]-sum(row[m] for row in result.values() if row) for m in METRICS}
        if min(difference.values())>=0:
            unknown=difference
    return dict(method=method,terms=terms,unknown=unknown,**result)


def ai_share(total,ai):
    if not total or not ai or any(ai[m]>total[m] for m in METRICS):
        return None
    return {m:ai[m]/total[m] if total[m] else None for m in METRICS}


def insights(project,site,begin,end,output,compare=False,api=None):
    config,website,allowed=report_config(project)
    accept=validate_property(site,website,allowed)
    terms=sorted({t.strip().casefold() for t in config.get('seo_toolkit',{}).get('brand_terms',[]) if t.strip()})
    days=window(begin,end)
    windows=[days]
    if compare:
        before=date.fromisoformat(days[0])
        windows.insert(0,window((before-timedelta(days=len(days))).isoformat(),(before-timedelta(days=1)).isoformat()))
    api=authorized(project,site,api)
    out=new_output(output)
    calls=0
    stopped=None
    periods=[]
    issues=[]
    files=[]
    def call(prop,body):
        nonlocal calls
        require(calls<40,'gsc_budget')
        calls+=1
        return api.call(prop,body)

    for dates in windows:
        start,finish=dates[0],dates[-1]
        notes=[]
        def report(name,dims,scope='overall'):
            nonlocal stopped
            if stopped:
                return []
            request=dict(startDate=start,endDate=finish,dimensions=dims,scope=scope,type='web',dataState='final',
                         aggregationType='byPage' if 'page' in dims else 'byProperty',rowLimit=25000)
            try:
                result=fetch(call,site,request,allowed,accept)
                if not dims:
                    require(len(result['rows'])<=1,'gsc_response')
            except (ValueError,TypeError,AttributeError,KeyError) as exc:
                code=safe_error(exc)
                issues.append(dict(begin=start,report=name,reason=code))
                if code in ('gsc_budget','gsc_429','gsc_http_429','gsc_http_401','gsc_http_403','gsc_disabled','gsc_network'):
                    stopped=code
                return []
            file=start+'-'+name+'.json'
            write_json(out/file,dict(result,site_url=site))
            files.append(file)
            if result['capped']:
                issues.append(dict(begin=start,report=name,reason='gsc_cap'))
            if result['excluded']:
                notes.append(f"Исключено URL вне проекта или с приватными параметрами — {result['excluded']}.")
            return result['rows']

        overall=summarize(report('overall',[]))
        if not overall and not stopped:
            issues.append(dict(begin=start,report='overall',reason='gsc_missing'))
        ai=None
        detail={}
        if start>='2026-05-18':
            ai=summarize(report('ai',[],'generativeAi'))
            for field in ('date','page','device','country'):
                rows=report('ai-'+field,[field],'generativeAi')
                if field=='date':
                    rows.sort(key=lambda r:r[field])
                    missing=sorted(set(dates)-{r['date'] for r in rows})
                    if missing:
                        notes.append('Нет дневной строки ИИ за даты (PT) — '+', '.join(missing)+'.')
                detail[field]=rows[:100]
            if not ai:
                notes.append('Google не вернул общий итог ИИ. Доля неизвестна.')
            elif overall and ai_share(overall,ai) is None:
                issues.append(dict(begin=start,report='ai',reason='gsc_inconsistent'))
        else:
            notes.append('ИИ-срез недоступен для полного окна до 18 мая 2026 года.')
        google=report('google-brand',['brandedClassification']) if start>='2026-02-21' else []
        queries=report('queries',['query']) if not google and terms else []
        brand=brand_groups(overall,google,queries,terms)
        if brand['method']!='google':
            notes.append('Нет классификации Google. Словарь применим только к доступным запросам.' if
                         brand['method']=='dictionary' else 'Брендовую долю определить нельзя.')
        if overall and brand['unknown'] is None:
            issues.append(dict(begin=start,report='brand',reason='gsc_inconsistent'))
        periods.append(dict(begin=start,end=finish,overall=overall,ai=ai,share=ai_share(overall,ai),
                            ai_rows=detail,brand=brand,notes=notes))
    methods=[p['brand']['method'] for p in periods]
    comparable=len(periods)==2 and len(set(methods))==1 and 'unavailable' not in methods and not issues
    reason=stopped or (issues[0]['reason'] if issues else None)
    summary=dict(execution_status='partial' if reason else 'complete',stop_reason=reason,
                 calls=calls,brand_comparable=comparable)
    data=dict(summary,schema='seo-bond/gsc-insights/1',source='Search Analytics API',site_url=site,search_type='web',
              timezone='America/Los_Angeles',data_state='final',retrieved=now(),periods=periods,files=files,issues=issues)
    write_json(out/'insights.json',data)
    lines=['# Google · бренд и генеративный поиск','',f'{site} · веб-поиск · PT · финальные данные',
           'ИИ уже входит в общий итог. Запросы и позиция для ИИ недоступны. Строки детализации могут быть неполными.',
           'Доля ИИ рассчитана по итогам ресурса. Страницы отфильтрованы по разрешённым хостам проекта.']
    if terms:
        lines.append('Словарь проекта — '+md_escape(', '.join(terms))+'. Совпадение по подстроке без учёта регистра.')
    if compare and not comparable:
        lines.append('Сравнение бренда между окнами недоступно. Проверь метод и полноту.')
    for p in periods:
        lines.extend(['',f"## {p['begin']} — {p['end']}",'',
                      '| Срез | Клики | Показы | CTR |','|---|---:|---:|---:|'])
        for label,r in [('Весь поиск',p['overall']),('В том числе ИИ',p['ai']),('Бренд',p['brand']['branded']),
                        ('Без бренда',p['brand']['non_branded']),('Не классифицировано',p['brand']['unknown'])]:
            ctr=format(r['ctr'],'.2%') if r and r.get('ctr') is not None else '—'
            lines.append(f"| {label} | {r['clicks'] if r else '—'} | {r['impressions'] if r else '—'} | {ctr} |")
        if p['share']:
            for key,label in [('clicks','кликах'),('impressions','показах')]:
                if p['share'][key] is not None:
                    lines.append(f"\nДоля ИИ в {label} — {p['share'][key]:.2%}.")
        lines.extend(['', 'Метод классификации — '+{'google':'Google','dictionary':'словарь проекта','unavailable':'нет данных'}[p['brand']['method']]+'.',*p['notes']])
    for issue in issues:
        lines.append(f"\n{issue['begin']} · {issue['report']} · {issue['reason']}")
    (out/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return summary
