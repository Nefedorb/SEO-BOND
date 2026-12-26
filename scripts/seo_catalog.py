"""Local, disk-backed catalogue coverage and a bounded queue. No network access."""
from collections import Counter
from contextlib import closing, nullcontext
import csv
import json
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import parse_qsl, urlsplit

from seo_core import CrawlPolicy, new_output, now, project_config, write_json
from seo_visibility import canonical_url, windows

KINDS={'product':'Товары','category':'Категории','brand':'Бренды','article':'Статьи','other':'Остальные'}
HEADERS={'inventory':'url,kind,status,canonical,published_at',
         'bot_log':'timestamp,engine,method,url,status,hits',
         'page_metrics':'url,engine,begin,end,clicks,impressions'}
ENGINES=('google','yandex')


def check(ok,why):
    if not ok:
        raise ValueError('Каталог. '+why)


def instant(value):
    dt=datetime.fromisoformat(value.replace('Z','+00:00'))
    check(dt.tzinfo and dt<=datetime.now(timezone.utc),'Нужна прошедшая дата с часовым поясом.')
    return dt.astimezone(timezone.utc).isoformat()


def number(value):
    check(re.fullmatch(r'[0-9]{1,12}',value or ''),'Нужно целое неотрицательное число.')
    return int(value)


def status(value):
    code=number(str(value))
    check(100<=code<=599,'Проверь код HTTP.')
    return code


def lines(stream,digest):
    for i,raw in enumerate(stream):
        check(i<=2_000_000 and len(raw)<=32_768,'Лимит файла — 2 млн строк, до 32 КБ на строку.')
        digest.update(raw)
        yield raw.decode('utf-8-sig' if i==0 else 'utf-8')


def records(path,kind,files):
    digest=sha256()
    with (nullcontext(sys.stdin.buffer) if path=='-' else Path(path).open('rb')) as stream:
        content=lines(stream,digest)
        header=next(content,'').strip()
        sep=';' if ';' in header else ','
        fields=HEADERS[kind].split(',')
        check(header.split(sep)==fields,'Нужен CSV с полями '+HEADERS[kind]+'.')
        n=0
        try:
            for cells in csv.reader(content,delimiter=sep,strict=True):
                check(len(cells)==len(fields),'Неверное количество столбцов CSV.')
                n+=1
                yield dict(zip(fields,cells))
        except csv.Error:
            raise ValueError('Каталог. Проверь формат CSV.') from None
        check(n,'Файл не содержит строк данных.')
        files.append(dict(kind=kind,rows=n,sha256=digest.hexdigest()))


def kind_and_variant(parts):
    segments=parts.path.strip('/').split('/')
    kind={'product':'product','products':'product','category':'category','categories':'category',
          'brand':'brand','brands':'brand','blog':'article'}.get(segments[0].lower(),'other')
    keys={k.casefold() for k,v in parse_qsl(parts.query,keep_blank_values=True)}
    paging=keys & {'page','p','offset','pagenum'} or re.search(r'/page/\d+/?$',parts.path)
    sorting=keys & {'sort','order','orderby','direction'}
    filtering=keys-{'page','p','offset','pagenum','sort','order','orderby','direction'}
    variant='filter' if filtering else 'sort' if sorting else 'pagination' if paging else 'base'
    return kind,variant


def setup(db):
    db.row_factory=sqlite3.Row
    db.executescript("""
    PRAGMA temp_store=FILE;
    CREATE TABLE pages(
      url TEXT PRIMARY KEY, path TEXT, kind TEXT, variant TEXT, has_query INTEGER,
      sitemap INTEGER DEFAULT 0, inventory INTEGER DEFAULT 0, snapshot INTEGER DEFAULT 0,
      linked INTEGER DEFAULT 0, status INTEGER, canonical TEXT, checked_at TEXT,
      blocked TEXT DEFAULT '', conflict INTEGER DEFAULT 0, published_at TEXT,
      clicks INTEGER, impressions INTEGER, confirmed INTEGER,
      google_hits INTEGER, yandex_hits INTEGER, google_first TEXT, yandex_first TEXT,
      bot_errors INTEGER DEFAULT 0, risk TEXT DEFAULT ''
    ) WITHOUT ROWID;
    CREATE TABLE events(engine TEXT,url TEXT,stamp TEXT,status INTEGER,method TEXT,
      PRIMARY KEY(engine,url,stamp,status)) WITHOUT ROWID;
    """)


class Collect:
    def __init__(self,db,config,site,allowed):
        self.db=db
        self.config=config
        self.site=site
        self.allowed=allowed
        self.policy=CrawlPolicy(config)
        self.skipped=Counter()
        self.files=[]
        self.period=None
        self.bots={e:dict(verified=0,unverified=0,parameters=0,errors=0,first=None,last=None) for e in ENGINES}

    def address(self,raw):
        check(isinstance(raw,str) and raw.startswith(('https://','http://')) and len(raw)<=4096,
              'Требуется полный URL сайта до 4096 символов.')
        url=canonical_url(raw,self.site,self.allowed)
        parts=urlsplit(url)
        check(all(key in self.policy.names for key,v in parse_qsl(parts.query,keep_blank_values=True)),
              'В CSV есть неразрешённый параметр. Проверь query_parameters проекта.')
        return url

    def add(self,raw,strict=True):
        try:
            url=self.address(raw)
        except ValueError:
            if strict:
                raise
            self.skipped['excluded_snapshot_urls']+=1
            return None
        parts=urlsplit(url)
        kind,variant=kind_and_variant(parts)
        self.db.execute('INSERT OR IGNORE INTO pages(url,path,kind,variant,has_query) VALUES(?,?,?,?,?)',
                        (url,url.split('?',1)[0],kind,variant,int(bool(parts.query))))
        return url

    def snapshot(self,path):
        data=Path(path).read_bytes()
        doc=json.loads(data)
        ids={self.config.get('project'),self.config.get('archive_project')}
        check(doc.get('kind')=='technical_snapshot' and doc['project']['website']==self.site
              and (not doc['project'].get('id') or doc['project']['id'] in ids),
              'Выбери снимок этого проекта.')
        time=doc.get('source',{}).get('collected_at') if doc['mode']=='offline' else doc.get('created_at')
        stamp=instant(time) if time else None
        self.files.append(dict(kind='snapshot',sha256=sha256(data).hexdigest(),observed=stamp,
                               rows=len(doc['pages']),complete=doc['source'].get('complete')))
        for resource in doc['resources']:
            if resource.get('sitemap_kind')!='urlset':
                continue
            for raw in resource.get('urls',[]):
                url=self.add(raw,False)
                if url:
                    self.db.execute('UPDATE pages SET sitemap=1 WHERE url=?',(url,))
        for p in doc['pages']:
            url=self.add(p['requested_url'],False)
            if not url:
                continue
            self.db.execute('UPDATE pages SET snapshot=1 WHERE url=?',(url,))
            if p.get('status') is None:
                continue
            code=status(p['status'])
            dest=None
            if code==200 and p.get('canonical_absolute'):
                try:
                    dest=self.address(p['canonical_absolute'])
                except ValueError:
                    dest='outside_or_excluded'
            blocked=','.join(k for k in ('google_crawl','google_index_directive','yandex_crawl','index_directive')
                             if p.get(k)=='blocked')
            self.db.execute("""UPDATE pages SET conflict=CASE WHEN status IS NOT NULL AND status!=? THEN 1 ELSE conflict END,
                status=CASE WHEN status IS NULL OR coalesce(checked_at,'')<coalesce(?,'') THEN ? ELSE status END
                WHERE url=?""",(code,stamp,code,url))
            self.db.execute("""UPDATE pages SET checked_at=?,canonical=?,blocked=?
                WHERE url=? AND (checked_at IS NULL OR checked_at<?)""",(stamp,dest,blocked,url,stamp))
            if code==200:
                for link in p.get('links',[]):
                    target=self.add(link['href'],False)
                    if target:
                        self.db.execute('UPDATE pages SET linked=1 WHERE url=?',(target,))

    def inventory(self,row):
        url=self.add(row['url'])
        check(row['kind'] in KINDS,'Тип страницы должен быть product, category, brand, article или other.')
        code=status(row['status']) if row['status'] else None
        dest=self.address(row['canonical']) if row['canonical'] else None
        stamp=instant(row['published_at']) if row['published_at'] else None
        cur=self.db.execute("""UPDATE pages SET inventory=1,kind=?,published_at=?,
            conflict=CASE WHEN (status IS NOT NULL AND status!=?) OR (canonical IS NOT NULL AND canonical!=?) THEN 1 ELSE conflict END,
            status=coalesce(status,?),canonical=coalesce(canonical,?) WHERE url=? AND inventory=0""",
            (row['kind'],stamp,code,dest,code,dest,url))
        check(cur.rowcount==1,'В реестре повторяется URL после очистки меток.')

    def window(self,engine,start,end):
        check(engine in ENGINES,'Неизвестный поисковик.')
        period=dict(engine=engine,begin=start,end=end)
        if self.period is None:
            windows(start,end)
            self.period=period
        check(self.period==period,'Не смешивай разные каналы или периоды поиска и обращений.')

    def page_metrics(self,row):
        self.window(row['engine'],row['begin'],row['end'])
        url=self.add(row['url'])
        clicks,shows=number(row['clicks']),number(row['impressions'])
        check(clicks<=shows,'Клики превышают показы.')
        cur=self.db.execute('UPDATE pages SET clicks=?,impressions=? WHERE url=? AND clicks IS NULL',(clicks,shows,url))
        check(cur.rowcount==1,'Нужна одна строка на URL за весь период.')

    def conversions(self,path):
        data=Path(path).read_bytes()
        d=json.loads(data)
        check(d.get('schema')=='seo-bond/conversions/1' and d['website']==self.site
              and d['source']==d['engine']+'_organic','Проверь сайт и источник обращений.')
        counter=self.config.get('metrica_counter_id')
        check(not counter or str(counter)==str(d.get('counter_id')),'Проверь счётчик обращений.')
        self.window(d['engine'],d['begin'],d['end'])
        total=0
        known=False
        for p in d['pages']:
            if p.get('confirmed') is None:
                continue
            value=number(str(p['confirmed']))
            url=self.add(p['url'])
            cur=self.db.execute('UPDATE pages SET confirmed=? WHERE url=? AND confirmed IS NULL',(value,url))
            check(cur.rowcount==1,'Повтор страницы с подтверждениями.')
            total+=value
            known=True
        check((total if known else None)==d['confirmed'],'Расходятся итоги обращений.')
        self.files.append(dict(kind='conversions',sha256=sha256(data).hexdigest(),confirmed=d['confirmed'],
                               status=d.get('execution_status')))

    def bot_log(self,row):
        engine,method=row['engine'],row['method']
        check(engine in ENGINES and (method in ('verified_dns','unverified') or
              (engine=='google' and method=='google_ip_ranges')),'Неизвестный метод подтверждения робота.')
        stamp=instant(row['timestamp'])
        code=status(row['status'])
        hits=number(row['hits'])
        check(hits>0,'Нужны положительные количества запросов.')
        url=self.address(row['url'])
        cur=self.db.execute('INSERT OR IGNORE INTO events VALUES(?,?,?,?,?)',(engine,url,stamp,code,method))
        check(cur.rowcount==1,'Повтор строки агрегированных логов.')
        item=self.bots[engine]
        if method=='unverified':
            item['unverified']+=hits
            return
        self.add(url)
        item['verified']+=hits
        item['first']=min(item['first'] or stamp,stamp)
        item['last']=max(item['last'] or stamp,stamp)
        if '?' in url:
            item['parameters']+=hits
        errors=hits if code>=400 else 0
        item['errors']+=errors
        # The column prefix is selected from ENGINES only.
        self.db.execute(f"""UPDATE pages SET {engine}_hits=coalesce({engine}_hits,0)+?,
            bot_errors=bot_errors+?,{engine}_first=CASE WHEN published_at IS NOT NULL AND published_at<=?
            THEN min(coalesce({engine}_first,?),?) ELSE NULLIF({engine}_first,'') END WHERE url=?""",
            (hits,errors,stamp,stamp,stamp,url))

def prepare(db):
    db.execute("""UPDATE pages SET risk=trim(
        CASE WHEN status>=400 THEN 'http_error ' WHEN status>=300 THEN 'redirect ' ELSE '' END ||
        CASE WHEN canonical IS NOT NULL AND canonical!=url THEN
            CASE variant WHEN 'sort' THEN '' WHEN 'pagination' THEN 'pagination_canonical '
            WHEN 'filter' THEN 'filter_canonical ' ELSE 'canonical ' END ELSE '' END ||
        CASE WHEN conflict THEN 'conflict ' ELSE '' END ||
        CASE WHEN bot_errors>0 THEN 'bot_error ' ELSE '' END || blocked)""")
    db.execute("""CREATE TEMP VIEW candidates AS SELECT * FROM pages
        WHERE (sitemap OR inventory) AND (status IS NULL OR risk!='')""")


def queue(db,limit,variant_limit,contacts):
    # Rank inside each family and alternate families; never expand a filter combination.
    order='priority,'+('coalesce(confirmed,0) DESC,' if contacts else '')+'coalesce(clicks,0) DESC,coalesce(impressions,0) DESC,bot_errors DESC,url'
    contact='WHEN confirmed>0 THEN 0' if contacts else ''
    result=db.execute(f"""WITH ranked AS (
        SELECT *,CASE {contact} WHEN risk!='' THEN 1 WHEN clicks>0 THEN 2
            WHEN impressions>0 THEN 3 ELSE 4 END AS priority FROM candidates),
        variants AS (SELECT *,row_number() OVER (PARTITION BY path,has_query ORDER BY {order}) AS variant_no FROM ranked),
        families AS (SELECT *,row_number() OVER (PARTITION BY priority,kind,variant ORDER BY {order}) AS seq
            FROM variants WHERE has_query=0 OR variant_no<=?)
        SELECT url,kind,variant,priority,status,risk,confirmed,clicks,impressions FROM families
        ORDER BY priority,seq,coalesce(confirmed,0)*? DESC,coalesce(clicks,0) DESC,coalesce(impressions,0) DESC,kind,variant,url LIMIT ?""",
        (variant_limit,int(contacts),limit))
    labels=['Подтверждённые обращения','Перепроверить риск','Есть клики','Есть показы','Пробел в охвате']
    return [dict(row,reason=labels[row['priority']]) for row in result]


def summary(c,size):
    db=c.db
    coverage=dict(db.execute("""SELECT count(*) AS urls,coalesce(sum(sitemap),0) AS sitemap,
        count(CASE WHEN sitemap=1 THEN status END) AS sitemap_checked,
        coalesce(sum(inventory),0) AS inventory,count(status) AS checked,
        count(CASE WHEN canonical!=url THEN 1 END) AS other_canonical,
        count(CASE WHEN inventory=1 THEN status END) AS inventory_checked,
        count(CASE WHEN status=200 AND sitemap THEN 1 END) AS sitemap_ok,
        count(CASE WHEN risk!='' THEN 1 END) AS risks,
        count(CASE WHEN snapshot AND status IS NOT NULL THEN 1 END) AS snapshot_checked,
        count(CASE WHEN has_query THEN 1 END) AS parameters FROM pages""").fetchone())
    check(coverage['urls'],'Нет доступных URL проекта.')
    groups=[dict(r) for r in db.execute("""SELECT kind,variant,count(*) AS urls,sum(sitemap) AS sitemap,
        count(CASE WHEN sitemap THEN status END) AS sitemap_checked,count(status) AS checked,
        count(CASE WHEN canonical!=url THEN 1 END) AS other_canonical,
        count(CASE WHEN risk!='' THEN 1 END) AS risks,
        count(CASE WHEN (sitemap OR inventory) AND status IS NULL THEN 1 END) AS unknown
        FROM pages GROUP BY kind,variant ORDER BY unknown DESC,kind,variant""")]
    bots={}
    for engine,item in c.bots.items():
        if not item['verified'] and not item['unverified']:
            continue
        delays=db.execute(f"""SELECT count(*), avg((julianday({engine}_first)-julianday(published_at))*24)
                            FROM pages WHERE {engine}_first IS NOT NULL""").fetchone()
        bots[engine]=dict(item,parameter_share=item['parameters']/item['verified'] if item['verified'] else None,
                          delays=delays[0],mean_hours=round(delays[1],2) if delays[0] else None)
    chosen=queue(db,size,c.policy.limit,True)
    base=queue(db,size,c.policy.limit,False) if any(x['kind']=='conversions' for x in c.files) else chosen
    return dict(schema='seo-bond/catalog/1',created_at=now(),website=c.site,project=c.config.get('project'),
                files=c.files,coverage=coverage,groups=groups,bots=bots,period=c.period,skipped=dict(c.skipped),
                batch_size=size,queue=chosen,eligible=db.execute('SELECT count(*) FROM candidates').fetchone()[0],
                priority_changed=[x['url'] for x in base]!=[x['url'] for x in chosen],
                baseline=[x['url'] for x in base],execution_status='partial' if c.skipped else 'complete')


def table(db,out):
    with (out/'pages.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream,delimiter=';')
        data=db.execute("""SELECT url,kind,variant,sitemap,inventory,snapshot,linked,status,canonical,checked_at,blocked,
            conflict,risk,clicks,impressions,confirmed,published_at,google_hits,yandex_hits,bot_errors,google_first,yandex_first,
            round((julianday(google_first)-julianday(published_at))*24,3) AS google_delay_hours,
            round((julianday(yandex_first)-julianday(published_at))*24,3) AS yandex_delay_hours
            FROM pages ORDER BY url""")
        writer.writerow([f[0] for f in data.description])
        writer.writerows(data)


def markdown(d):
    x=d['coverage']
    lines=['# Покрытие каталога','',d['website'],'',
        f"В Sitemap проверено {x['sitemap_checked']} из {x['sitemap']} URL. Прямой HTTP 200 получен для {x['sitemap_ok']}.",
        f"В реестре проверено {x['inventory_checked']} из {x['inventory']}. Всего уникальных URL из всех источников — {x['urls']}.",
        'Охват считается по известным ответам HTTP. Он не подтверждает индексацию.',
        '', '| Тип | Вариант | В Sitemap | Из них проверено | Без ответа в карте или реестре | Риски |','|---|---|---:|---:|---:|---:|']
    for g in d['groups']:
        lines.append(f"| {KINDS[g['kind']]} | {g['variant']} | {g['sitemap']} | {g['sitemap_checked']} | {g['unknown']} | {g['risks']} |")
    for variant,hint in [
        ('pagination','Пагинация. Сравни ссылки на товары и проверь доступность следующих страниц для роботов.'),
        ('sort','Сортировка. Если меняется только порядок, другой canonical сам по себе не требует правки.'),
        ('filter','Фильтры. Проверь спрос и назначение посадочной перед решением об индексации.')]:
        n=sum(g['other_canonical'] for g in d['groups'] if g['variant']==variant)
        if n:
            lines.extend(['',f'{hint} Другой canonical или адрес вне политики проекта у {n} URL.'])
    if d['skipped']:
        lines.extend(['',f"Исключено вхождений из снимков за пределами проекта или политики параметров — {sum(d['skipped'].values())}."])
    if d['period']:
        w=d['period']
        lines.extend(['',f"Поисковый канал — {w['engine']}, период {w['begin']} — {w['end']}."])
    lines.extend(['','## Поисковые роботы',''])
    if not d['bots']:
        lines.append('Логи не приложены. Частота обхода неизвестна.')
    for engine,b in d['bots'].items():
        share=f"{b['parameter_share']:.1%}" if b['verified'] else '—'
        lines.extend([f"- {engine} · подтверждено источником {b['verified']}, без подтверждения {b['unverified']}. "
                      f"С параметрами {b['parameters']} ({share}), HTTP 4xx/5xx — {b['errors']}.",
                      f"  Первое наблюдение после публикации, среднее в часах — {b['mean_hours'] if b['delays'] else '—'}. Адресов — {b['delays']}."])
    lines.extend(['','Метод проверки робота берётся из обезличенной выгрузки. Первая запись в файле может быть позже реального первого обращения.',
                  '', '## Следующая выборка','',f"Выбрано {len(d['queue'])} из {d['eligible']} кандидатов до применения лимита вариантов. Сетевых запросов не было."])
    for f in d['files']:
        if f['kind']=='conversions':
            lines.append('Реестр изменил порядок или состав очереди.' if d['priority_changed'] else
                         'Реестр не изменил очередь.' if f['confirmed'] is not None else 'Подтверждения недоступны.')
    for i,r in enumerate(d['queue'],1):
        lines.append(f"{i}. {r['reason']} · {r['url']}"+(f" ({r['risk']})" if r['risk'] else ''))
    lines.extend(['','Все адреса — pages.csv. Причины отбора, источники и охват — catalog.json. Перед запуском проверь batch.json.'])
    return '\n'.join(lines)+'\n'


def catalog(project,output,snapshot=None,inventory=None,bot_log=None,page_metrics=None,conversions=None,batch_size=25):
    config,site,allowed=project_config(project)
    check(1<=batch_size<=200,'Размер выборки от 1 до 200.')
    check(snapshot or inventory,'Нужен снимок или реестр URL.')
    check([inventory,bot_log,page_metrics].count('-')<=1,'Стандартный ввод можно использовать только для одного файла.')
    with closing(sqlite3.connect('')) as db:
        setup(db)
        c=Collect(db,config,site,allowed)
        for path in snapshot or []:
            c.snapshot(path)
        for kind,path in [('inventory',inventory),('bot_log',bot_log),('page_metrics',page_metrics)]:
            if path:
                for r in records(path,kind,c.files):
                    getattr(c,kind)(r)
        if conversions:
            c.conversions(conversions)
        prepare(db)
        result=summary(c,batch_size)
        out=new_output(output)
        table(db,out)
    write_json(out/'catalog.json',result)
    write_json(out/'batch.json',dict(schema='seo-bond/batch/1',project=config.get('project'),website=site,
                                     urls=[r['url'] for r in result['queue']]))
    (out/'REPORT.md').write_text(markdown(result),encoding='utf-8')
    return dict(execution_status=result['execution_status'],coverage=result['coverage'],queued=len(result['queue']))
