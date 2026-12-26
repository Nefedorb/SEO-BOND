"""Compare saved, separate search populations. Never complete missing rows by inference."""
from collections import defaultdict
from datetime import date, timedelta
from math import isfinite
from pathlib import Path
from urllib.parse import urlsplit

from seo_core import md_escape, new_output, read_json, write_json
from seo_gsc import validate_property
from seo_gsc_api import DIMS, VERSION
from seo_gsc_reports import report_config
from seo_visibility import SCHEMA, canonical_url, target_map, windows


def check(ok, message='Некорректная строка поисковой выгрузки.'):
    if not ok:
        raise ValueError(message)


def add(bucket, key, row):
    c, i, p = row['clicks'], row['impressions'], row.get('position')
    check(all(type(n) in (float, int) and isfinite(n) and n >= 0 and int(n) == n for n in (c, i)))
    check(p is None or (type(p) in (float, int) and isfinite(p) and p > 0))
    a = bucket.setdefault(key, dict(clicks=0, impressions=0, weight=0, weighted=0))
    a['clicks'] += c
    a['impressions'] += i
    if p:
        a['weight'] += i
        a['weighted'] += i*p
    a['ctr'] = a['clicks']/a['impressions'] if a['impressions'] else None
    a['position'] = a['weighted']/a['weight'] if a['weight'] else None


def delta(a, b):
    r = dict(before=a, after=b, clicks=None, impressions=None, via_impressions=None, via_ctr=None)
    if a is None or b is None:
        return r
    r.update(clicks=b['clicks']-a['clicks'], impressions=b['impressions']-a['impressions'])
    if a['impressions'] and b['impressions']:
        r.update(via_impressions=r['impressions']*(a['ctr']+b['ctr'])/2,
                 via_ctr=(b['ctr']-a['ctr'])*(b['impressions']+a['impressions'])/2)
    return r


def cohort(row, terms):
    if not terms or not row.get('position'):
        return None
    rank = row['position']
    band = '1–3' if rank <= 3 else '4–10' if rank <= 10 else '11–20' if rank <= 20 else '21+'
    brand = 'бренд' if any(t in row['query'].casefold() for t in terms) else 'без бренда'
    return row['page'], row['device'], band, brand


def load_period(path, engine, website, allowed, terms):
    doc = read_json(path)
    dates = sorted(windows(doc['begin'], doc['end']))
    result = defaultdict(dict)
    meta = dict(begin=dates[0], end=dates[-1], days=len(dates), timezone=doc['timezone'])
    result['meta'] = meta
    issues = result['issues'] = []
    if engine == 'yandex':
        check(doc['schema'] == SCHEMA and doc['website'] == website and doc['region']
              and doc['timezone'] == 'Europe/Moscow', 'Нужен visibility.json этого сайта и региона.')
        meta.update(scope=doc['region'], sha256=doc.get('source_sha256'))
        seen = set()
        for row in doc['rows']:
            page = canonical_url(row['url'], website, allowed)
            seen.add(row['date'])
            add(result['total'], 'all', row)
            add(result['pages'], page, row)
            add(result['pairs'], (row['query'], page), row)
            add(result['queries'], row['query'], row)
        if seen != set(dates):
            meta['missing_dates'] = sorted(set(dates)-seen)
            issues.append('В выборке Яндекса даты не совпадают с окном. Пропущено дней — '+str(len(meta['missing_dates'])))
        return result

    check(doc.get('schema') == VERSION and doc.get('website',website) == website
          and doc.get('allowed_hosts',sorted(allowed)) == sorted(allowed)
          and doc['timezone'] == 'America/Los_Angeles' and doc['aggregation'] == 'byProperty'
          and doc['scope'] == 'all' and doc['filters'] == [] and doc['search_type'] == 'web'
          and doc['data_state'] == 'final', 'Нужна выгрузка gsc-export этого проекта без фильтров, web, final.')
    prop = doc['site_url']
    accept = validate_property(prop, website, allowed)
    meta.update(scope=prop, retrieved=doc['retrieved'])
    root = Path(path).resolve().parent
    if doc['execution_status'] != 'complete' or doc['missing_dates'] or not (root/'manifest.json').is_file():
        meta['missing_dates'] = sorted(set(dates)-{r['date'] for r in doc['rows']})
        issues.append('Неполная выгрузка Google. Пропущено дней — '+str(len(meta['missing_dates']))
                      if meta['missing_dates'] else 'Неполная детализация Google или отсутствует manifest.json.')
        return result
    check((root/'manifest.json').resolve().parent == root)
    manifest = read_json(root/'manifest.json')
    names = manifest['reports']
    check(manifest['site_url'] == prop and manifest['schema'] == VERSION and manifest['dates'] == dates
          and set(names) <= set(DIMS) and len(names) == len(set(names))
          and {'total','pages','queries','pairs'} <= set(names), 'Манифест не соответствует периоду Google.')
    meta['reports'] = names
    entries = {(x['date'], x['report']): x for x in manifest['files']}
    if (manifest['execution_status'] != 'complete' or manifest['problems']
            or len(entries) != len(names)*len(dates) or sorted(r['date'] for r in doc['rows']) != dates):
        issues.append('Google вернул неполные дни или детализацию.')
        return result
    for name in names:
        dims = DIMS[name]
        agg = 'byPage' if 'page' in dims else 'byProperty'
        for day in dates:
            source = root/(day+'-'+name+'.json')
            entry = entries.get((day,name))
            if not entry or not source.is_file() or source.resolve().parent != root:
                issues.append('Нет файла '+source.name)
                continue
            item = read_json(source)
            req = item['request']
            check(item['site_url'] == prop and req['startDate'] == req['endDate'] == day
                  and req['dimensions'] == dims and req['type'] == 'web' and req['dataState'] == 'final'
                  and set(req) == {'startDate','endDate','dimensions','type','dataState','aggregationType','rowLimit'}
                  and item['responseAggregationType'] == req['aggregationType'] == agg,
                  'Другой ресурс, день, фильтр или группировка в дневной таблице Google.')
            if (item['capped'] or entry['capped'] or entry['rows'] != len(item['rows'])
                    or entry['received'] != item['received'] or item['excluded'] or entry['excluded']):
                issues.append('Ограничена детализация или изменён файл '+source.name)
            if name == 'total' and item['rows'] != [r for r in doc['rows'] if r['date'] == day]:
                issues.append('Расходятся итоги Google за '+day)
            for row in item['rows']:
                check(all(isinstance(row[k],str) and row[k] for k in dims))
                check(row['clicks'] <= row['impressions'])
                if 'page' in dims:
                    page = canonical_url(row['page'], website, allowed)
                    check(page == row['page'] and accept(urlsplit(page)))
                if name == 'cohorts':
                    key = cohort(row,terms)
                    if key is None:
                        continue
                elif name == 'pairs':
                    key = (row['query'],page)
                else:
                    key = 'all' if name == 'total' else row[dims[0]]
                add(result[name],key,row)
    for k in ('clicks','impressions'):
        if result['total'].get('all',{}).get(k) != (doc['resource_total'] or {}).get(k):
            issues.append('Расходятся общие итоги Google.')
    return result


def compare_rows(left, right):
    rows = [dict(key=k, **delta(left.get(k),right.get(k))) for k in sorted(left.keys() | right.keys())]
    return sorted(rows, key=lambda x: (x['clicks'] is None, x['clicks'] or 0, x['key']))


def distribution(pages, targets):
    formats = {}
    loss = sum(-p['clicks'] for p in pages if (p['clicks'] or 0)<0)
    for p in pages:
        p['format'] = targets.get(p['key'],{}).get('format') or 'Без формата'
        p['loss_share'] = max(0,-p['clicks'])/loss if loss and p['clicks'] is not None else None
        group = formats.setdefault(p['format'],dict(loss=0,gain=0,gaps=0,pages=0))
        group['pages'] += 1
        if p['clicks'] is None:
            group['gaps'] += 1
        else:
            group['loss'] += max(0,-p['clicks'])
            group['gain'] += max(0,p['clicks'])
    for group in formats.values():
        group['loss_share'] = group['loss']/loss if loss else None
    paired = sum(p['clicks'] is not None for p in pages)
    return dict(comparable=paired,loss=loss if paired else None,
                gain=sum(g['gain'] for g in formats.values()) if paired else None,formats=formats)


def shifts(periods):
    by_window = []
    for period in periods:
        groups = defaultdict(dict)
        for (q,page), row in period['pairs'].items():
            groups[q][page] = row['clicks']
        by_window.append(groups)
    changes = []
    for q in sorted(by_window[-1].keys() & by_window[-2].keys()):
        series = [w.get(q,{}) for w in by_window]
        def leader(group):
            best = max(group.values(),default=0)
            winners = [k for k,v in group.items() if v == best and best]
            return winners[0] if len(winners)==1 else None
        leaders = list(map(leader,series))
        moves = [a!=b for a,b in zip(leaders,leaders[1:]) if a and b]
        if leaders[-1] and leaders[-2] and leaders[-1]!=leaders[-2]:
            a,b = series[-2:]
            changes.append(dict(query=q,previous=leaders[-2],current=leaders[-1],changes=sum(moves),
                                comparisons=len(moves),before=sum(a.values()),after=sum(b.values()),
                                same_pages=a.keys()==b.keys()))
    return changes


def benchmarks(a,b,targets):
    pools = defaultdict(dict)
    for (url,*segment), row in a['cohorts'].items():
        fmt = targets.get(url,{}).get('format')
        if fmt:
            pools[(fmt,*segment)][url] = row
    rows = []
    for (fmt,*segment), group in pools.items():
        c = sum(r['clicks'] for r in group.values())
        i = sum(r['impressions'] for r in group.values())
        for url, prior in group.items():
            current = b['cohorts'].get((url,*segment))
            if not current:
                continue
            n = i-prior['impressions']
            peers = n>=100 and len(group)>=3
            expected = (c-prior['clicks'])/n if peers else prior['ctr'] if prior['impressions']>=100 else None
            if current['impressions']<100:
                expected = None
            rows.append(dict(url=url,format=fmt,segment=segment,peers=len(group)-1,expected=expected,
                             basis=('peers' if peers else 'history') if expected is not None else 'insufficient',
                             observed=current['ctr'],impressions=current['impressions'],
                             difference=current['ctr']-expected if expected is not None else None))
    return rows



def analyze(periods, targets):
    a,b = periods[-2:]
    dates = [(date.fromisoformat(w['meta']['begin']),date.fromisoformat(w['meta']['end'])) for w in periods]
    check(all(w['meta']['days']==a['meta']['days'] and w['meta']['scope']==a['meta']['scope'] for w in periods)
          and all(x[1]<y[0] for x,y in zip(dates, dates[1:])),
          'Нужны равные, непересекающиеся периоды одного ресурса или региона в порядке от старого к новому.')
    issues = [msg for w in periods for msg in w['issues']]
    report = dict(windows=[w['meta'] for w in periods],issues=issues)
    if issues:
        return report
    recent = [b]
    for w, (start,end) in reversed(list(zip(periods, dates))[:-1]):
        if (end+timedelta(days=1)).isoformat() != recent[0]['meta']['begin']:
            break
        recent.insert(0,w)
    year = next((w for w,(start,end) in zip(periods,dates)
                 if (dates[-1][0]-start).days in (364,365,366)),None)
    report.update(total=delta(a['total']['all'],b['total']['all']),
                  shifts=shifts(periods), benchmarks=benchmarks(a,b,targets),
                  adjacent=len(recent),year=year['meta']['begin'] if year else None)
    for k in ('pages','queries','devices','countries'):
        report[k] = compare_rows(a[k],b[k])
    if a['meta']['timezone']=='America/Los_Angeles':
        report['query_coverage'] = [dict(resource=w['total']['all']['clicks'],
            visible=sum(q['clicks'] for q in w['queries'].values())) for w in (a,b)]
    report.update(distribution(report['pages'],targets))
    report['year_total'] = delta(year['total']['all'],b['total']['all']) if year else None
    for p in report['pages']:
        page = p['key']
        p['history'] = [w['pages'].get(page) for w in recent]
        if len(periods)>=3 and dates[-3][1]+timedelta(days=1)==dates[-2][0]:
            p['prior_before'] = periods[-3]['pages'].get(page)
        p['year'] = year['pages'].get(page) if year else None
        last = p['history'][-3:]
        p['fading'] = bool(len(last)==3 and all(r and r['impressions']>=100 for r in last)
                           and last[0]['clicks']>last[1]['clicks']>last[2]['clicks'])
    return report


def conclusions(data):
    findings = []
    def note(fact,alternative,action):
        findings.append(dict(fact=fact,alternative=alternative,action=action))
    sources = data['sources']
    if data['incident']:
        note('Отмечен возможный сбой — '+data['incident'],'Параллельно мог измениться реальный спрос.',
             'Сверить даты сбоя с дневными итогами и повторить расчёт на чистом периоде.')
        return findings
    drops = {}
    for engine, r in sources.items():
        name = 'Google' if engine=='google' else 'Яндекс'
        if r['issues']:
            note(name+' · '+r['issues'][0], 'Возможна неполная выгрузка.',
                 'Повторить экспорт за те же даты и проверить все дни.')
            continue
        d = r['total']
        a,b = d['before'],d['after']
        if min(a['impressions'],b['impressions'])<100 or a['clicks']+b['clicks']<10:
            note(f"{name} · клики {a['clicks']} → {b['clicks']}. Малая выборка.",
                 'Несколько переходов могут заметно изменить CTR.',
                 'Накопить данные за равные полные недели. Пока не менять сниппеты по CTR.')
        else:
            stable = abs(b['ctr']-a['ctr']) <= 0.1*a['ctr']
            drops[engine] = (d['impressions'] < -0.1*a['impressions'] and stable, d['clicks']<0)
            if abs(d['impressions'])<=0.1*a['impressions'] and b['ctr']<0.9*a['ctr']:
                note(name+' · показы в пределах ±10%, CTR снизился более чем на 10% относительно исходного.',
                     'Мог измениться состав запросов, позиций или устройств.',
                     'Сравнить одинаковые группы и выдачу, затем проверить заголовок и описание.')
            if drops[engine][0]:
                note(name+' · показы снизились более чем на 10% при близком CTR.',
                     'Изменилась видимость страниц или сезонный спрос.',
                     'Сверить частотность фраз, прошлый год и даты изменений шаблонов.')
        year = r['year_total']
        if year and d['impressions']<0 and year['before']['impressions']>=100 and abs(year['impressions'])<=0.1*year['before']['impressions']:
            note(name+' · показы ниже предыдущего окна, но близки к уровню год назад.',
                 'Возможна сезонность или разовый рост в предыдущем периоде.',
                 'Сравнить спрос по тем же фразам и проверить соседние недели прошлого года.')
        if r['loss'] and r['pages'][0]['loss_share']>=0.5:
            p = r['pages'][0]
            note(f"{name} · {p['key']} даёт {p['loss_share']:.1%} потерь сопоставимых страниц.",
                 'Клики могли перейти к другому URL.',
                 'Проверить пары запросов и актуальность этой страницы до правок всего раздела.')
        for s in r['shifts'][:10]:
            note(f"{name} · «{s['query']}» сменил ведущий URL. В доступной группе {s['before']} → {s['after']} кликов.",
                 'Видимые строки могут меняться, а страницы отвечать на разные вопросы.',
                 'Сверить состав URL, намерение и обращения до решения об объединении.')
        for p in r['pages']:
            if p['fading']:
                note(name+' · клики снижаются три периода подряд на '+p['key'],
                     'Возможны сезонность, уход спроса к другому URL или спад после всплеска.',
                     'Сверить с прошлогодним окном, спросом по фразам и сменой лидера.')
        if r['loss']:
            for fmt, g in r['formats'].items():
                if fmt!='Без формата' and g['loss_share']>=0.5 and g['pages']-g['gaps']>=2:
                    note(f"{name} · формат «{fmt}» даёт {g['loss_share']:.1%} потерь сопоставимых URL.",
                         'Влияние одной крупной страницы может быть сильнее изменения шаблона.',
                         'Сверить даты изменений и проверить остальные страницы этого формата отдельно от лидера потерь.')
    if len(drops)==2 and data['aligned']:
        if all(x[0] for x in drops.values()):
            note('В обеих выборках упали показы при близком CTR.','Возможны сезонность и общая техническая проблема.',
                 'Сравнить динамику спроса с доступностью шаблонов и датами релизов.')
        elif drops['google'][1] and not drops['yandex'][1]:
            mobile = any(x['key']=='MOBILE' and (x['clicks'] or 0)<0 for x in sources['google']['devices'])
            note('Снижение кликов только в Google.'+(' В том числе на мобильных.' if mobile else ''),
                 'Различаются охват источников и состав выдачи.',
                 'Проверить индекс Google, canonical и мобильное отображение потерявших страниц.')
    if data['changes'] and any(r.get('loss') for r in sources.values()):
        note('В журнале есть правки, а в выборке есть потерявшие клики страницы.',
             'Изменение видимости могло начаться до правки.',
             'Сверить даты релиза и обхода, сравнить изменённый формат с нетронутыми страницами.')
    if not findings:
        note('Выраженного сигнала по заданным правилам нет.', 'Отдельные потери может скрывать рост соседних страниц.',
             'Проверить отдельно прирост, потери и пропуски на карте URL.')
    return findings


def display(value,percent=False):
    if value is None:
        return '—'
    return format(value,'.2%' if percent else '.2f') if percent or isinstance(value,float) else str(value)


def describe(d):
    return '—' if d is None else f"{d['clicks']} / {d['impressions']} / {display(d['ctr'],True)}"


def markdown(data):
    lines = ['# Динамика поисковых кликов','', data['website'],'',
             'Журнал изменений — '+md_escape(data['changes'] or 'не предоставлен'),
             'Сбои — '+md_escape(data['incident'] or 'сверить с [журналом Google](https://support.google.com/webmasters/answer/6211453) и датами выгрузки'),
             '', '## Что проверить первым','']
    for f in data['findings']:
        lines.extend(['- **'+md_escape(f['fact'])+'** '+md_escape(f['alternative'])+' '+md_escape(f['action'])])
    lines.extend(['','CTR рассчитан из сумм. Вклады объясняют арифметику изменения. Причину проверяем отдельно.',
                  'Порог для предварительной оценки — от 100 показов в каждом окне и 10 кликов суммарно. Это рабочее правило, без проверки значимости.',
                  'Прочерк означает отсутствие измерения. Доли потерь рассчитаны только по сопоставимым URL. Полные списки в diagnosis.json.'])
    if len(data['sources'])>1:
        lines.append('Google использует PT, Яндекс — московское время. '+('Совпадают календарные даты.' if data['aligned'] else 'Разные даты, направления между источниками не сравниваются.'))
    for engine,r in data['sources'].items():
        lines.extend(['','## '+('Google · ресурс web, final' if engine=='google' else 'Яндекс · доступная выборка Вебмастера'),''])
        for w in r['windows']:
            lines.append(f"- {w['begin']} — {w['end']} · {w['timezone']} · {md_escape(w['scope'])}")
            if w.get('missing_dates'):
                lines.extend(['','Нет итогов за даты — '+', '.join(w['missing_dates'])+'.',''])
        if r['issues']:
            lines.extend(r['issues'])
            continue
        d = r['total']
        lines.extend(['',f"Клики / показы / CTR — {describe(d['before'])} → {describe(d['after'])}.",
                      f"Изменение кликов — {d['clicks']}. Вклад показов — {display(d['via_impressions'])}, вклад CTR — {display(d['via_ctr'])}.",
                      (f"Сопоставимых URL — {r['comparable']} из {len(r['pages'])}. Потеряно {r['loss']}, прирост {r['gain']}."
                       if r['comparable'] else 'Нет сопоставимых URL. Прирост и потери по страницам неизвестны.'),
                      'Общий итог и строки детализации могут различаться. Пропущенные запросы не распределяем.',
                      f"Смежных окон — {r['adjacent']}. Прошлый год — {r['year'] or 'нет окна'}.",
                      '', '| Формат | Потери | Доля потерь | Прирост | URL с пробелами |','|---|---:|---:|---:|---:|'])
        extras = []
        if r.get('query_coverage'):
            extras.append('Видимые клики по запросам из общего числа — '+' → '.join(
                f"{x['visible']} из {x['resource']}" for x in r['query_coverage'])+'. Причина разницы не установлена.')
        if r['year_total']:
            extras.append('Год назад и сейчас — '+describe(r['year_total']['before'])+' → '+describe(r['year_total']['after'])+'.')
        if extras:
            lines[-3:-3] = ['',*extras]
        for fmt,g in r['formats'].items():
            lines.append(f"| {md_escape(fmt)} | {g['loss']} | {display(g['loss_share'],True)} | {g['gain']} | {g['gaps']} |")
        for key,title in [('pages','URL'),('devices','Устройство'),('countries','Страна'),('queries','Запрос')]:
            if not r[key]:
                continue
            lines.extend(['',f'| {title} | Было · клики / показы / CTR | Стало | Δ кликов | Доля потерь URL |','|---|---|---|---:|---:|'])
            for row in r[key][:50]:
                lines.append(f"| {md_escape(row['key'])} | {describe(row['before'])} | {describe(row['after'])} | {display(row['clicks'])} | {display(row.get('loss_share'),True)} |")
        for p in r['pages']:
            if p['fading']:
                series = ' → '.join(str(x['clicks']) for x in p['history'][-3:])
                lines.extend(['',md_escape(p['key'])+' · клики за три окна '+series+'. Год назад — '+describe(p['year'])+'.'])
        for s in r['shifts'][:20]:
            lines.extend(['',f"«{md_escape(s['query'])}» · {md_escape(s['previous'])} → {md_escape(s['current'])}. Смен лидера — {s['changes']} из {s['comparisons']}. Состав URL "+('совпал.' if s['same_pages'] else 'изменился.')])
        valid = [x for x in r['benchmarks'] if x['expected'] is not None]
        if not valid:
            lines.extend(['','Для сравнения CTR по формату, позиции, бренду и устройству недостаточно наблюдений.'])
        for x in valid[:20]:
            lines.extend(['',md_escape(x['url'])+' · '+md_escape(' / '.join(x['segment']))+' · '+('по другим страницам' if x['basis']=='peers' else 'по истории')+f" {display(x['expected'],True)}, получено {display(x['observed'],True)}."])
    lines.extend(['','## Карта страниц','','| URL | Формат | Google до → после | Яндекс до → после | Индекс Google / HTTP |','|---|---|---|---|---|'])
    for row in data['map'][:100]:
        def cell(key):
            pair = row.get(key) or {}
            return describe(pair.get('before'))+' → '+describe(pair.get('after'))
        idx = row.get('inspection') or {}
        lines.append(f"| {md_escape(row['url'])} | {md_escape(row['format'])} | {cell('google')} | {cell('yandex')} | {idx.get('index_state','—')} / {(idx.get('technical') or {}).get('status','—')} |")
    return '\n'.join(lines)+'\n'


def diagnose(project, output, google=None, yandex=None, inspection=None, changes=None, incident=None):
    config, website, allowed = report_config(project)
    targets = target_map(config,website,allowed)
    terms = [t.strip().casefold() for t in config.get('seo_toolkit',{}).get('brand_terms',[]) if t.strip()]
    sources = {}
    page_map = {url:dict(url=url,**v) for url,v in targets.items()}
    for engine, paths in [('google',google),('yandex',yandex)]:
        if not paths or not any(paths):
            continue
        before, after, history = paths
        check(before and after,'Для каждого источника выбери оба периода.')
        periods = [load_period(p,engine,website,allowed,terms) for p in [*(history or []),before,after]]
        report = sources[engine] = analyze(periods,targets)
        for p in report.get('pages',[]):
            entry = page_map.setdefault(p['key'],dict(url=p['key'],format=p['format']))
            entry[engine] = {k:p[k] for k in ('before','after','clicks')}
    check(sources,'Нужна хотя бы одна пара периодов.')
    if inspection:
        idx = read_json(inspection)
        check(idx['schema']=='seo-bond/gsc-inspection/1' and 'google' in sources
              and idx['site_url']==sources['google']['windows'][-1]['scope'],'Проверь ресурс URL Inspection.')
        for row in idx['records']:
            url = canonical_url(row['url'],website,allowed)
            page_map.setdefault(url,dict(url=url,format='Без формата'))['inspection'] = {
                k:row.get(k) for k in ('index_state','canonical_mismatch','lastCrawlTime','technical','received','freshness')}
    aligned = len({tuple((w['begin'],w['end']) for w in r['windows'][-2:]) for r in sources.values()})==1
    partial = any(r['issues'] for r in sources.values())
    data = dict(schema='seo-bond/diagnosis/1',website=website,sources=sources,aligned=aligned,
                changes=changes,incident=incident,map=list(page_map.values()),execution_status='partial' if partial else 'complete')
    data['findings'] = conclusions(data)
    out = new_output(output)
    write_json(out/'diagnosis.json',data)
    (out/'REPORT.md').write_text(markdown(data),encoding='utf-8')
    return dict(execution_status=data['execution_status'],pages=len(page_map),findings=len(data['findings']))
