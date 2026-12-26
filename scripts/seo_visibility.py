"""Import URL/query data and recommend checks from comparable local evidence."""
import csv
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import io
from pathlib import Path
import math
import re
from urllib.parse import urljoin, urlsplit

from seo import GROWTH_RULES_VERSION as RULES_VERSION
from seo_core import clean_url, new_output, project_config, read_json, sha, write_json, md_escape


FIELDS = {
    'date': ('date', 'дата'), 'host': ('host', 'хост'), 'url': ('url', 'адрес', 'адрес страницы'),
    'query': ('query', 'запрос', 'поисковый запрос'), 'region': ('region', 'регион', 'region_id'),
    'clicks': ('clicks', 'клики'), 'impressions': ('impressions', 'показы'),
    'position': ('position', 'позиция', 'средняя позиция'),
}
SCHEMA = 'seo-yandex/visibility/1'



def canonical_url(value, website, allowed):
    if not value or re.search(r'[\x00-\x20<>"\\]', value):
        raise ValueError('Некорректный адрес в таблице.')
    parts = urlsplit(urljoin(website, value))
    if parts.scheme not in ('http','https') or parts.hostname not in allowed or parts.username or parts.password or parts.port:
        raise ValueError('В таблице есть адрес вне проекта.')
    return clean_url(parts.geturl())


def csv_source(path, limit=12_000_000):
    if hasattr(path,'read'):
        content = path.read(limit+1)
    else:
        with Path(path).open('rb') as stream:
            content = stream.read(limit+1)
    if len(content)>limit:
        raise ValueError('Файл превышает лимит 12 МБ.')
    try:
        text = content.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = content.decode('cp1251')
    header = text.splitlines()[0] if text.strip() else ''
    separator = max((',', ';', '\t'), key=header.count)
    return content, csv.DictReader(io.StringIO(text, newline=''), delimiter=separator)


def input_date(value):
    try:
        if re.fullmatch(r'\d{2}\.\d{2}\.\d{4}', value):
            return datetime.strptime(value,'%d.%m.%Y').date()
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError('Некорректная дата в выгрузке.') from None


def windows(begin, end):
    start, stop = input_date(begin), input_date(end)
    if stop < start or (stop-start).days >= 550 or stop >= datetime.now(timezone(timedelta(hours=3))).date():
        raise ValueError('Укажи завершившийся период до 550 дней.')
    return {(start+timedelta(days=n)).isoformat() for n in range((stop-start).days+1)}


def parse_number(value):
    try:
        number = float(re.sub(r'[\s\u00a0]','',value).replace(',','.'))
    except ValueError:
        raise ValueError('Некорректное числовое значение в выгрузке.') from None
    if not math.isfinite(number) or number < 0:
        raise ValueError('Некорректное числовое значение в выгрузке.')
    return number


def import_visibility(config_path, input_path, output, begin, end, region):
    _, website, allowed = project_config(config_path)
    expected = windows(begin, end)
    content, reader = csv_source(input_path)
    keys = {key.strip().casefold(): key for key in reader.fieldnames or []}
    columns = {name: next((keys[k] for k in aliases if k in keys), None) for name, aliases in FIELDS.items()}
    if not all(columns.values()):
        raise ValueError('Нужны столбцы расширенной выгрузки Вебмастера: дата, хост, URL, запрос, регион, клики, показы, позиция.')
    rows, seen = [], set()
    for row in reader:
        if None in row or any(row[col] is None for col in columns.values()):
            raise ValueError('Проверь формат и разделитель CSV.')
        cell = {name:row[col].strip() for name,col in columns.items()}
        day = input_date(cell['date']).isoformat()
        if day not in expected:
            raise ValueError('Файл содержит даты вне выбранного периода.')
        raw_url = cell['url']
        host_value = cell['host']
        host = urlsplit(host_value if '://' in host_value else '//'+host_value).hostname
        if host not in allowed:
            raise ValueError('Хост в выгрузке относится к другому проекту.')
        base = host_value if '://' in host_value else urlsplit(website).scheme+'://'+host_value
        url = canonical_url(raw_url, base, allowed)
        if urlsplit(url).hostname != host:
            raise ValueError('Хост и URL строки выгрузки различаются.')
        if cell['region'].casefold() != region.strip().casefold():
            continue
        impressions, clicks = parse_number(cell['impressions']), parse_number(cell['clicks'])
        position = None if cell['position'] in ('','-','—') else parse_number(cell['position']) or None
        if impressions != int(impressions) or clicks != int(clicks):
            raise ValueError('Показы и клики должны быть целыми числами.')
        query = ' '.join(cell['query'].casefold().split())
        key = (day, url, urljoin(base, raw_url).split('#',1)[0], query)
        if key in seen:
            raise ValueError('В файле повторяется строка одного URL, запроса, даты и региона.')
        seen.add(key)
        rows.append(dict(date=day,url=url,source_url=raw_url,query=query,impressions=int(impressions),
                         clicks=int(clicks),position=position))
    parsed = dict(schema=SCHEMA, website=website, source='Яндекс Вебмастер · расширенная выгрузка по URL',
                  begin=min(expected), end=max(expected), region=region.strip(), timezone='Europe/Moscow',
                  source_sha256=sha(content), rows=rows)
    out = new_output(output)
    write_json(out/'visibility.json',parsed)
    (out/'source.csv').write_bytes(content)
    dates = sorted({row['date'] for row in rows})
    (out/'REPORT.md').write_text(
        f"# Видимость страниц в Яндексе\n\nПериод выгрузки — {min(expected)} — {max(expected)}.\n\n"
        f"Регион в CSV — {md_escape(region)}. Строк — {len(rows)}, адресов — {len({r['url'] for r in rows})}. "
        f"Дней с данными — {len(dates)} из {len(expected)}. Строки за отсутствующие даты неизвестны.\n",
        encoding='utf-8')
    return {'rows':len(rows),'execution_status':'observed' if rows else 'partial'}


def observation_window(record):
    begin, end = date.fromisoformat(record['begin']), date.fromisoformat(record['end'])
    return {(begin+timedelta(days=n)).isoformat() for n in range((end-begin).days+1)}


def total(rows):
    shows = sum(row['impressions'] for row in rows)
    clicks = sum(row['clicks'] for row in rows)
    ranked = [row for row in rows if row['position'] is not None and row['impressions']]
    weight = sum(row['impressions'] for row in ranked)
    return dict(impressions=shows, clicks=clicks, ctr=clicks/shows if shows else None,
                position=sum(row['position']*row['impressions'] for row in ranked)/weight if weight else None,
                days=len({row['date'] for row in rows}), position_impressions=weight)


def group_rows(rows, field):
    result = defaultdict(list)
    for row in rows:
        result[row[field]].append(row)
    return result


def target_map(config, website, allowed):
    targets = {}
    source = config.get('seo_toolkit',{}).get('target_pages', {})
    if not isinstance(source, dict) or len(source)>500:
        raise ValueError('Карта должна содержать до 500 URL.')
    for raw, item in source.items():
        if not isinstance(item,dict) or item.get('index','unknown') not in ('yes','no','unknown'):
            raise ValueError('Ожидаемая индексация принимает yes, no или unknown.')
        url = canonical_url(raw,website,allowed)
        if url in targets:
            raise ValueError('В карте повторяется один и тот же URL.')
        targets[url] = {field:str(item.get(field,'')).strip()[:500] for field in ('index','format','intent','queries')}
    return targets


def load_input(path, website):
    if not path:
        return None
    data = read_json(path)
    if data.get('schema') != SCHEMA or data.get('website') != website:
        raise ValueError('Нужен снимок поисковой видимости этого сайта.')
    if not isinstance(data.get('rows'),list):
        raise ValueError('В снимке отсутствует массив строк.')
    return data


def confirmed_leads(path, website, allowed, current, source='yandex_organic', mixed=False):
    if not path:
        return None, {}
    if not current:
        raise ValueError('Для сверки обращений выбери текущий поисковый срез.')
    content, reader = csv_source(path)
    if sorted(reader.fieldnames or []) != ['date','leads','region','source','url']:
        raise ValueError('CSV обращений должен содержать date, url, region, source, leads.')
    seen = set()
    counts = defaultdict(int)
    days = observation_window(current)
    for row in reader:
        if None in row or any(row[field] is None for field in ('date','url','region','source','leads')):
            raise ValueError('Строка CSV обращений заполнена не полностью.')
        day = input_date(row['date']).isoformat()
        if day not in days or row['region'].strip().casefold() != current['region'].casefold():
            raise ValueError('Даты и регион обращений должны соответствовать текущему поисковому срезу.')
        channel = row['source'].strip().casefold()
        if channel not in ('google_organic','yandex_organic') or (not mixed and channel!=source):
            raise ValueError('CSV обращений содержит неподходящий источник.')
        raw = row['url'].strip()
        url = canonical_url(raw,website,allowed)
        if mixed and (urlsplit(raw).scheme not in ('http','https') or not urlsplit(raw).hostname or urlsplit(url).query or urlsplit(raw).fragment):
            raise ValueError('CSV обращений требует полный URL сайта без параметров, кроме рекламных меток.')
        amount = parse_number(row['leads'])
        if amount != int(amount) or (channel,url,day) in seen:
            raise ValueError('Укажи одно целое число обращений на дату и URL.')
        seen.add((channel,url,day))
        if channel == source:
            counts[url] += int(amount)
    if mixed and not counts:
        raise ValueError('CSV обращений не содержит выбранного поискового источника.')
    return content, dict(counts)


def growth(config_path, output, current_path=None, before_path=None, audit_path=None, index_path=None, leads_path=None):
    config, website, allowed = project_config(config_path)
    targets = target_map(config, website, allowed)
    current = load_input(current_path, website)
    before = load_input(before_path, website)
    leads_source, leads = confirmed_leads(leads_path,website,allowed,current)
    tech = read_json(audit_path) if audit_path else {}
    indexed = read_json(index_path) if index_path else {}
    if (tech and tech.get('project',{}).get('website') != website) or (indexed and indexed.get('website') != website):
        raise ValueError('Проверки относятся к другому сайту.')

    def key(url):
        try:
            return canonical_url(url, website, allowed)
        except ValueError:
            return None

    technical = {key(p['requested_url']):p for p in tech.get('pages',[]) if p.get('requested_url')}
    technical.pop(None,None)
    sitemap = {key(url) for item in tech.get('resources',[]) if item.get('sitemap_kind')=='urlset'
               for url in item.get('urls',[])} - {None}
    in_search = {key(row['url']):row for row in indexed.get('urls',[]) if row.get('status')=='В выборке'}
    in_search.pop(None,None)
    selected_index = {key(row['url']) for row in indexed.get('urls',[])}
    now_rows = current['rows'] if current else []
    current_pages = group_rows(now_rows,'url')
    past_pages = group_rows(before['rows'],'url') if before else {}
    day_count = len(observation_window(current)) if current else 0
    comparable = bool(current and before and current['region'].casefold() == before['region'].casefold()
                      and current['timezone'] == before['timezone']
                      and before['end'] < current['begin'] and len(observation_window(before)) == day_count)
    warnings = []
    if not current:
        warnings.append('Нет расширенной выгрузки «запрос × URL». Видимость пока не оценена.')
    elif not comparable:
        warnings.append('Для динамики нужны два равных непересекающихся периода одного региона.')
    if comparable and set(current_pages) != set(past_pages):
        warnings.append('Состав наблюдаемых URL различается. Отсутствующие строки не заменены нулями.')
    if current and not now_rows:
        warnings.append('Для выбранного региона строки отсутствуют. Проверь значение региона в CSV и охват.')
    if current and (date.today() - date.fromisoformat(current['end'])).days > 14:
        warnings.append('Текущий срез заканчивается более двух недель назад. Перед правкой проверь сигнал на свежих данных.')
    if leads_source is not None:
        warnings.append('Обращения взяты из отдельного агрегированного источника. Пропущенные строки неизвестны. Привязка к конкретному запросу и расчёт конверсии по кликам не выполняются.')
    candidates, page_map = [], []

    def offer(rule, url, priority, title, observed, action, acceptance, query=''):
        subject = url + ('?query=' + query if query else '')
        identifier = rule + ':' + sha(subject.encode())[:20]
        candidates.append(dict(id=identifier,check=rule,url=url,severity=priority,title=title,
                               evidence_status='confirmed' if rule=='unexpected_index_block' else 'hypothesis',
                               observation=observed,action=action,acceptance=acceptance,query=query))

    observed_urls = set(technical) | sitemap | set(targets) | set(current_pages) | set(past_pages) | set(in_search) | set(leads)
    format_rows = defaultdict(list)
    page_totals = {}
    blocked_urls = set()
    for url in sorted(observed_urls):
        page = technical.get(url,{})
        target = targets.get(url,{})
        actual = total(current_pages[url]) if url in current_pages else None
        page_totals[url] = actual
        previous = total(past_pages[url]) if url in past_pages else None
        crawler = page.get('yandex_crawl','unknown')
        directive = page.get('index_directive','unknown')
        expected = target.get('index') or page.get('index_expected','unknown')
        in_index = in_search.get(url)
        page_map.append(dict(url=url, intent=target.get('intent',''), format=target.get('format',''), queries=target.get('queries',''),
                             expected=expected, crawl=crawler, directive=directive,
                             sitemap='yes' if url in sitemap else 'unknown', status=page.get('status'),
                             canonical=page.get('canonical_absolute'), current=actual, before=previous,
                             confirmed_leads=leads.get(url),
                             index='in_sample' if in_index else 'not_in_sample' if url in selected_index else 'unknown',
                             index_date=in_index.get('last_access') if in_index else None))
        if target.get('format'):
            format_rows[target['format']].append(page_map[-1])
        blocked = crawler == 'blocked' or (directive == 'blocked' and (page.get('final_status') or page.get('status')) == 200)
        if blocked or expected == 'no':
            blocked_urls.add(url)
        if expected == 'yes' and blocked:
            offer('unexpected_index_block',url,'high','Запрет на целевой странице',
                  f'Технический снимок {tech.get("created_at","")}. Обход — {crawler}, директива — {directive}.',
                  'Сверить правило robots.txt и noindex с назначением страницы. Снять подтверждённый случайный запрет.',
                  'Повторный технический снимок подтверждает доступность для робота и отсутствие запрета. Проверить статус в Вебмастере отдельно.')
        if comparable and expected != 'no' and not blocked and actual and previous and (
                actual['days'] == previous['days'] == day_count and previous['clicks'] >= 10
                and actual['clicks'] <= previous['clicks'] * 0.7):
            offer('click_drop',url,'medium','Проверить потерю кликов',
                  f"Клики по выгруженным строкам {previous['clicks']} → {actual['clicks']}, показы {previous['impressions']} → {actual['impressions']}.",
                  'Сверить позиции, спрос, сниппет и последние изменения страницы и выдачи.',
                  'Причина подтверждена сопоставимыми срезами или результат помечен как неопределённый.')
    unmeasured = [p for p in page_map if p['expected']=='yes'
                  and (p['crawl']=='unknown' or p['directive']=='unknown')]
    if unmeasured:
        warnings.append(f'Целевых URL без полной проверки обхода и директив — {len(unmeasured)}. Для снятия неопределённости нужен новый технический снимок.')
    unseen = [p for p in page_map if p['expected']=='yes' and p['index']!='in_sample']
    if unseen:
        warnings.append(f'Для {len(unseen)} целевых URL нет подтверждения в выборке поиска. Проверь индивидуальный статус в Вебмастере.')
    brands = [term.casefold().strip() for term in config.get('seo_toolkit',{}).get('brand_terms',[]) if term.strip()]
    intended_urls = defaultdict(list)
    for url,target in targets.items():
        for phrase in target['queries'].split(','):
            if phrase.strip():
                intended_urls[' '.join(phrase.casefold().split())].append(url)
    for query, rows in group_rows(now_rows,'query').items():
        if not query or any(brand in query for brand in brands):
            continue
        per_url = {url:total(values) for url,values in group_rows(rows,'url').items()}
        eligible = {url:value for url,value in per_url.items() if url not in blocked_urls}
        shows = sum(value['impressions'] for value in per_url.values())
        overlap = sorted((url for url,value in eligible.items() if value['impressions']>=10
                          and value['impressions']>=shows*0.2),key=lambda url:(-eligible[url]['impressions'],url))
        if len(overlap)>=2:
            offered = ', '.join(f"{url} ({eligible[url]['impressions']})" for url in overlap[:5])
            offer('query_overlap',overlap[0],'medium','Несколько URL по одному запросу',
                  f'Запрос «{query}». URL и показы в выборке — {offered}.',
                  'Проверить Яндекс, назначение страниц и целевой URL. Решить, нужно ли усиливать одну страницу.',
                  'Есть проверка интента и решение по каждому из участвующих URL.',query)
            continue
        mapped = intended_urls.get(query,[])
        if len(mapped) == 1 and mapped[0] in current_pages and mapped[0] not in per_url and mapped[0] not in blocked_urls and shows >= 30:
            offer('target_gap',mapped[0],'medium','Сверить запрос и целевой URL',
                  f'Запрос «{query}» получил {shows} показов у других URL. В выбранной выгрузке целевой URL по нему не найден.',
                  'Посмотреть реальную выдачу и проверить, отвечает ли целевой URL на это намерение.',
                  'Зафиксировано решение по текущей странице и подтверждено просмотром выдачи.',query)
        for url,value in eligible.items():
            if not brands or value['position'] is None or value['position_impressions'] != value['impressions']:
                continue
            if 1 <= value['position'] <= 10 and value['impressions'] >= 300 and value['ctr'] < .01:
                offer('snippet_review',url,'medium','Проверить сниппет',
                      f"Запрос «{query}», {value['impressions']} показов, {value['clicks']} кликов, позиция {value['position']:.1f}.",
                      'Посмотреть реальную выдачу и сравнить сниппет с результатами того же типа.',
                      'Есть сопоставимая выборка до и после или обоснованное решение сохранить сниппет.',query)
            elif 8 <= value['position'] <= 20 and value['impressions'] >= 30:
                offer('near_top',url,'low','Проверить ответ по запросу',
                      f"Запрос «{query}», {value['impressions']} показов, позиция {value['position']:.1f}.",
                      'Сверить намерение и полноту ответа. Проверить, какая из существующих страниц лучше подходит.',
                      'Решение по целевому URL подтверждено просмотром выдачи.',query)
    if current and not brands:
        warnings.append('Брендовые формулировки не заданы. CTR и близость к топу не предлагаются автоматически.')
    order = {'unexpected_index_block':0,'click_drop':1,'query_overlap':2,'target_gap':3,'snippet_review':4,'near_top':5}
    candidates.sort(key=lambda c:(order[c['check']], -(page_totals[c['url']] or {}).get('impressions',0),c['url'],c['query']))
    shortlist, used = [], set()
    for candidate in candidates:
        if candidate['url'] not in used and len(shortlist)<3:
            shortlist.append(candidate)
            used.add(candidate['url'])
    formats = []
    for name,pages in sorted(format_rows.items()):
        measured = [page['current'] for page in pages if page['current']]
        formats.append(dict(format=name,pages=len(pages),measured=len(measured),
                            in_search=sum(page['index']=='in_sample' for page in pages),
                            clicks=sum(m['clicks'] for m in measured) if measured else None,
                            impressions=sum(m['impressions'] for m in measured) if measured else None,
                            best_clicks=max((m['clicks'] for m in measured),default=None)))
    output = new_output(output)
    if leads_source is not None:
        (output/'confirmed-leads.csv').write_bytes(leads_source)
    windows_used = [{k:rec[k] for k in ('begin','end','region','timezone','source_sha256')} for rec in (current,before) if rec]
    write_json(output/'growth.json',dict(website=website,rules_version=RULES_VERSION,evaluated_on=date.today().isoformat(),windows=windows_used,
                                        audit_date=tech.get('created_at'),index_date=indexed.get('observed'),
                                        warnings=warnings,comparable=comparable,pages=page_map,formats=formats,
                                        leads_sha256=sha(leads_source) if leads_source is not None else None,
                                        decisions=shortlist,candidate_count=len(candidates)))
    lines = ['# Точки роста','']
    lines.extend(f"- Срез {w['begin']} — {w['end']}, регион {md_escape(w['region'])}." for w in windows_used)
    lines.extend(f'- {w}' for w in warnings)
    if not shortlist:
        lines += ['', 'По этим данным нет обоснованных приоритетных действий.']
    for item in shortlist:
        lines += ['',f"## {item['title']}",md_escape(item['url']),md_escape(item['observation']),
                  item['action'], 'Проверка результата — '+item['acceptance']]
    (output/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return {'candidates':len(shortlist),'urls':len(page_map)}
