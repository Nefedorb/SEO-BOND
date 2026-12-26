"""Join aggregate search, Metrica and confirmed contacts without query attribution."""
import json
import math
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from seo_core import md_escape, new_output, project_config, read_json, sha, write_json
from seo_diagnostics import load_period
from seo_metrica import GOAL_FILTERS, LANDING_DIMS
from seo_visibility import canonical_url, confirmed_leads, windows


def require(ok, reason):
    if not ok:
        raise ValueError('Сверка обращений. '+reason)


def count(value):
    require(type(value) in (float,int) and math.isfinite(value) and value>=0 and int(value)==value,
            'Нужны целые значения визитов, достижений и обращений.')
    return int(value)


def landing_url(dimensions, website, allowed):
    parts=json.loads(dimensions)
    require(isinstance(parts,list) and len(parts)==3 and all(isinstance(item,dict) for item in parts),'Нужен разрез по протоколу, домену и пути входа.')
    proto,host,path=[item.get('name') or '' for item in parts]
    if not all((proto,host,path)):
        return None
    proto=proto.lower().rstrip(':/')
    require(proto in ('http','https') and host.lower() in allowed and path.startswith('/')
            and not any(k in path for k in ('?','#')), 'Входной URL не совпадает с проектом.')
    return canonical_url(proto+'://'+host+path,website,allowed)


def goal_values(sessions, visits, reaches):
    visits,reaches=count(visits),count(reaches)
    require(visits<=sessions and visits<=reaches,'Проверь целевые визиты и повторные события.')
    return dict(visits=visits,reaches=reaches)


def segment(summary, config, website, allowed):
    site=str(summary.get('site','')).lower().removeprefix('https://').removeprefix('http://').strip('/')
    cid=str(config.get('metrica_counter_id',''))
    require(summary.get('kind')=='metrica_summary' and cid.isdigit() and str(summary.get('counter_id'))==cid
            and site.removeprefix('www.')==urlsplit(website).hostname.removeprefix('www.')
            and summary.get('timezone') and summary['timezone']==config.get('timezone',summary['timezone']),
            'Проверь сайт, часовой пояс и номер счётчика.')
    parts=summary.get('goal_breakdowns')
    require(summary.get('execution_status')=='complete' and parts and summary.get('selected_goal_ids'),
            'Нужна полная сводка Метрики с выбранными целями по входным страницам. Пересобери старую сводку из выгрузки.')
    engine=parts[0]['scope']
    require(engine in ('google','yandex'),'Выбери поисковый сегмент Google или Яндекса.')
    require(all(isinstance(part.get('query'),dict) and isinstance(part.get('totals'),dict) for part in parts),
            'Пересобери старую сводку из выгрузки Метрики.')
    begin,end=parts[0]['query']['date1'],parts[0]['query']['date2']
    windows(begin,end)
    goals={str(g['id']):g for g in summary['goals']}
    sessions=None
    totals={}
    landings={}
    warnings=[]
    for part in parts:
        q=part['query']
        require(part['scope']==engine and q['filters']==GOAL_FILTERS[engine] and q['dimensions']==LANDING_DIMS
                and q['date1']==begin and q['date2']==end and q['attribution']=='last'
                and list(map(str,q['ids']))==[cid], 'Проверь канал, даты, атрибуцию и разрез по страницам входа.')
        quality=part['quality']
        require(not quality.get('collection_error') and not quality.get('pagination_error'),
                'Неполная партия целей.')
        if quality.get('sampled') or quality.get('total_rows_rounded'):
            warnings.append('Метрика использовала выборку или округлила число строк.')
        if quality.get('contains_sensitive_data'):
            warnings.append('Метрика отметила ограничение детализации.')
        values=part['totals']
        n=count(values.get('ym:s:visits'))
        require(sessions is None or n==sessions,'Между партиями изменилось количество визитов.')
        sessions=n
        ids=[m[1] for key in q['metrics'] if (m:=re.fullmatch(r'ym:s:goal(\d+)visits',key))]
        require(ids and len(ids)==len(set(ids)) and set(ids)<=goals.keys() and not set(ids)&totals.keys(),
                'Цель повторяется или отсутствует в списке счётчика.')
        for gid in ids:
            pair=goal_values(n,values.get('ym:s:goal'+gid+'visits'),values.get('ym:s:goal'+gid+'reaches'))
            totals[gid]=dict(name=goals[gid]['name'],type=goals[gid]['type'],**pair)
        seen=set()
        for row in part['rows']:
            url=landing_url(row['dimension'],website,allowed)
            if not url:
                warnings.append('Есть визиты без полного адреса входа.')
                continue
            gid=row['goal_id']
            visits=count(row['sessions'])
            page=landings.setdefault(url,dict(sessions=visits,goals={}))
            require(gid in ids and gid not in page['goals'] and visits==page['sessions'],
                    'Повтор адреса и цели или расхождение визитов между партиями.')
            page['goals'][gid]=goal_values(visits,row['goal_visits'],row['goal_reaches'])
            seen.add(url)
        if any(not set(ids)<=landings[url]['goals'].keys() for url in seen):
            warnings.append('Не все цели доступны для каждой входной страницы.')
        if seen!=landings.keys():
            warnings.append('Набор адресов отличается между партиями целей.')
    require(set(summary['selected_goal_ids'])==totals.keys(),'Не все выбранные цели представлены в сводке.')
    visible=sum(p['sessions'] for p in landings.values())
    require(visible<=sessions,'Визиты по страницам превышают итог сегмента.')
    if visible<sessions:
        warnings.append(f'Входные страницы известны для {visible} из {sessions} визитов. Остаток не распределён.')
    for gid,goal in totals.items():
        for key in ('visits','reaches'):
            observed=sum(p['goals'][gid][key] for p in landings.values() if gid in p['goals'])
            require(observed<=goal[key],'События по страницам превышают итог сегмента.')
            if observed<goal[key]:
                warnings.append('Часть действий недоступна на уровне входных страниц.')
    return dict(engine=engine,begin=begin,end=end,counter_id=cid,timezone=summary['timezone'],
                sessions=sessions,visible_sessions=visible,goals=totals,landings=landings,warnings=warnings)


def verified_aliases(path, search, website, allowed):
    if not path:
        return {}
    doc=read_json(path)
    require(search and doc.get('schema')=='seo-bond/gsc-inspection/1'
            and doc['site_url']==search['meta']['scope'],'Выбери проверку индекса того же ресурса Google.')
    aliases={}
    seen=set()
    for row in doc['records']:
        if not row.get('googleCanonical') or row.get('error') or row.get('freshness')=='stale':
            continue
        require(all(urlsplit(row[key]).hostname for key in ('url','googleCanonical')),
                'Проверка индекса должна содержать полные адреса.')
        src=canonical_url(row['url'],website,allowed)
        dst=canonical_url(row['googleCanonical'],website,allowed)
        require(src not in seen,'Повтор URL в проверке индекса.')
        seen.add(src)
        if src!=dst and dst in search['pages'] and src not in search['pages']:
            aliases[src]=dict(url=dst,received=row.get('received'),crawl=row.get('lastCrawlTime'))
    return aliases


def group_pages(landings, leads, pages, aliases):
    result={url:dict(url=url,clicks=stats['clicks'],sessions=None,goals={},confirmed=None,entries=[])
            for url,stats in pages.items()}
    for url in sorted(landings.keys() | leads.keys()):
        entry=landings.get(url)
        link=aliases.get(url)
        target=link['url'] if link else url
        group=result.setdefault(target,dict(url=target,clicks=None,sessions=None,goals={},confirmed=None,entries=[]))
        group['entries'].append(dict(url=url,inspection=link,confirmed=leads.get(url),metrica=entry))
        if entry:
            group['sessions']=(group['sessions'] or 0)+entry['sessions']
            for gid,v in entry['goals'].items():
                bucket=group['goals'].setdefault(gid,dict(visits=0,reaches=0))
                bucket['visits']+=v['visits']
                bucket['reaches']+=v['reaches']
        if url in leads:
            group['confirmed']=(group['confirmed'] or 0)+leads[url]
    return sorted(result.values(),key=lambda x:(-(x['confirmed'] or 0),-(x['sessions'] or 0),-(x['clicks'] or 0),x['url']))


def report(d):
    def show(n):
        return '—' if n is None else str(n)
    lines=['# Обращения из поиска','',d['website']+' · '+d['source']+' · '+d['begin']+' — '+d['end'],'',
           f"Метрика · {d['timezone']} · последний переход · без отмеченных роботов.",
           'Учитываем полные адреса входа без параметров. Визиты разных целей и партий не складываем.']
    if d['search']:
        meta=d['search']
        lines.extend(['',f"Поиск · {md_escape(meta['scope'])} · {meta['timezone']}. Даты календарные. Клики и визиты измеряются независимо.",
                      'Клики Google по ресурсу и по страницам сгруппированы по-разному.' if d['engine']=='google'
                      else 'Клики Яндекса относятся только к доступным строкам выгрузки.'])
    else:
        lines.extend(['','Поисковый отчёт не приложен.'])
    lines.extend(['','| Клики поиска | Визиты Метрики | Из них с видимым URL | Подтверждено по реестру |',
                  '|---:|---:|---:|---:|',f"| {show(d['clicks'])} | {d['sessions']} | {d['visible_sessions']} | {show(d['confirmed'])} |",
                  '','| Цель | Целевые визиты | Достижения |','|---|---:|---:|'])
    for gid,g in d['goals'].items():
        lines.append(f"| {gid} · {md_escape(g['name'])} | {g['visits']} | {g['reaches']} |")
    lines.extend(['','Один визит может включать несколько действий. Отправка формы, переход в чат или скачивание сами по себе не подтверждают обращение.',
                  'Реестр не приложен. Подтверждённые обращения неизвестны.' if d['confirmed'] is None else
                  'Подтверждения учитываются только по представленным строкам выбранного источника. Пропущенные даты и адреса не дополняются нулями.',
                  '',*[('- '+w) for w in d['warnings']],'','## Страницы','',
                  'Прочерк означает отсутствие наблюдения. При разных адресах связь берётся из URL Inspection на дату проверки. У фраз нет привязки к обращениям.',
                  '', '| Адрес | Клики | Визиты | ID цели · целевые визиты / достижения | Подтверждено |','|---|---:|---:|---|---:|'])
    for page in d['pages'][:200]:
        events=', '.join(f"{gid} · {g['visits']} / {g['reaches']}" for gid,g in page['goals'].items())
        lines.append(f"| {md_escape(page['url'])} | {show(page['clicks'])} | {show(page['sessions'])} | {events or '—'} | {show(page['confirmed'])} |")
    lines.extend(['','В таблице до 200 адресов. Все входы и сведения о сопоставлении сохранены в conversions.json.'])
    for p in d['pages'][:200]:
        for e in p['entries']:
            if e['inspection']:
                lines.append(f"- Вход {md_escape(e['url'])} → {md_escape(p['url'])} · Google canonical, {md_escape(e['inspection']['received'])}.")
    return '\n'.join(lines)+'\n'


def conversions(project,output,metrica,search=None,inspection=None,leads=None):
    config,website,allowed=project_config(project)
    data=segment(read_json(metrica),config,website,allowed)
    engine=data['engine']
    source=engine+'_organic'
    period=load_period(search,engine,website,allowed,[]) if search else None
    if period:
        meta=period['meta']
        require(not period['issues'] and (meta['begin'],meta['end'])==(data['begin'],data['end']),
                'Выбери полный поисковый отчёт за те же календарные даты.')
        require(engine=='google' or meta['scope'].casefold() in ('all','все регионы'),
                'Метрика охватывает все регионы. Нужна выгрузка Яндекса по всем регионам.')
    require(not inspection or engine=='google','URL Inspection доступен только для Google.')
    aliases=verified_aliases(inspection,period,website,allowed)
    window=dict(begin=data['begin'],end=data['end'],region='all')
    content,counts=confirmed_leads(sys.stdin.buffer if leads=='-' else leads,website,allowed,window,source,mixed=True)
    pages=group_pages(data.pop('landings'),counts,period['pages'] if period else {},aliases)
    data.update(schema='seo-bond/conversions/1',source=source,website=website,
                clicks=period['total']['all']['clicks'] if period else None,search=period['meta'] if period else None,
                pages=pages,confirmed=sum(counts.values()) if content else None,
                leads_sha256=sha(content) if content else None,metrica_sha256=sha(Path(metrica).read_bytes()))
    if period and any(p['entries'] and p['clicks'] is None for p in pages):
        data['warnings'].append('Есть входы без строки поисковой статистики. Их значения не перенесены на другие адреса.')
    data['warnings']=list(dict.fromkeys(data['warnings']))
    data['execution_status']='partial' if data['warnings'] else 'complete'
    out=new_output(output)
    write_json(out/'conversions.json',data)
    (out/'REPORT.md').write_text(report(data),encoding='utf-8')
    return dict(execution_status=data['execution_status'],source=source,pages=len(pages),sessions=data['sessions'],
                confirmed=data['confirmed'])
