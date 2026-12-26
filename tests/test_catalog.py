"""A catalogue is an inventory, not evidence that every URL was fetched."""
import csv
import json
from pathlib import Path
import pytest

import seo_core
from seo_core import read_json,write_json
from seo_catalog import catalog

SITE='https://example.com/'
INV='url,kind,status,canonical,published_at\n'
LOG='timestamp,engine,method,url,status,hits\n'
SEARCH='url,engine,begin,end,clicks,impressions\n'


@pytest.fixture
def case(tmp_path):
    p=tmp_path/'project.json'
    write_json(p,dict(website=SITE,project='demo',seo_toolkit=dict(query_parameters=['color','page','sort'],query_variant_limit=2)))
    snap=tmp_path/'snapshot.json'
    write_json(snap,dict(kind='technical_snapshot',schema_version='seo-yandex/1',mode='live',created_at='2025-01-03T00:00:00Z',
        project=dict(website=SITE,id='demo'),source=dict(complete=False),pages=[dict(requested_url=SITE,status=200,links=[])],
        resources=[dict(sitemap_kind='urlset',urls=[SITE,SITE+'product/a',SITE+'product/b',SITE+'category/c'])]))
    return dict(project=p,snapshot=[snap])


def put(c,s,name='inventory'):
    path=c['project'].parent/(name+'.csv')
    path.write_text(s,encoding='utf-8')
    c[name]=path


def run(c,name='out',**args):
    out=c['project'].parent/name
    catalog(**c,output=out,**args)
    with (out/'pages.csv').open(encoding='utf-8-sig',newline='') as stream:
        pages={r['url']:r for r in csv.DictReader(stream,delimiter=';')}
    return read_json(out/'catalog.json'),pages


def test_filters_pagination_and_quota(case):
    put(case,INV+''.join(f'{SITE}category/c?{v},category,,,\n' for v in ('color=red','color=blue','page=2','sort=price')))
    d,p=run(case)
    assert len(p)==8 and p[SITE+'category/c?page=2']['variant']=='pagination'
    assert p[SITE+'category/c?color=red']['variant']=='filter'
    assert len([r for r in d['queue'] if '?' in r['url']])==2
    assert d['coverage']['sitemap']==4 and d['coverage']['sitemap_checked']==1
    assert p[SITE+'product/a']['status']==''


def test_sorting_does_not_hide_pagination_review(case):
    base=SITE+'category/c'
    put(case,INV+''.join(f'{base}?{v},category,200,{base},\n' for v in ('page=2','sort=price')))
    d,p=run(case)
    assert p[base+'?page=2']['risk']=='pagination_canonical'
    assert not p[base+'?sort=price']['risk']
    assert d['queue'][0]['url']==base+'?page=2'
    assert not any('sort=' in row['url'] for row in d['queue'])


def test_extra_snapshot_and_no_implicit_canonical_merge(case):
    s=read_json(case['snapshot'][0])
    s['pages']=[dict(requested_url=SITE+'product/a',status=200,canonical_absolute=SITE+'product/b',links=[])]
    path=case['project'].parent/'second.json'
    write_json(path,s)
    case['snapshot'].append(path)
    d,p=run(case)
    assert d['coverage']['sitemap_checked']==2 and p[SITE+'product/b']['status']==''
    assert 'canonical' in p[SITE+'product/a']['risk']


def test_confirmed_contacts_change_priority_and_no_double_count(case):
    before,_=run(case,'baseline',batch_size=1)
    target=next(u for u in (SITE+'product/a',SITE+'product/b') if u!=before['queue'][0]['url'])
    conv=case['project'].parent/'conversions.json'
    write_json(conv,dict(schema='seo-bond/conversions/1',website=SITE,engine='google',source='google_organic',
        begin='2025-01-01',end='2025-01-28',confirmed=2,pages=[dict(url=target,confirmed=2,entries=[dict(url=target,confirmed=2)])]))
    d,p=run(case,batch_size=1,conversions=conv)
    assert d['queue'][0]['url']==target and d['priority_changed'] and p[target]['confirmed']=='2'


def test_wrong_counter_cannot_change_selection(case):
    write_json(case['project'],dict(read_json(case['project']),metrica_counter_id='10'))
    conv=case['project'].parent/'conversions.json'
    write_json(conv,dict(schema='seo-bond/conversions/1',website=SITE,engine='google',source='google_organic',
        counter_id='11',begin='2025-01-01',end='2025-01-28',confirmed=1,pages=[dict(url=SITE,confirmed=1)]))
    with pytest.raises(ValueError,match='счётчик'):
        run(case,conversions=conv)


def test_unverified_bot_does_not_change_volume_or_first_visit(case):
    put(case,INV+f'{SITE}product/a,product,,,2025-01-02T00:00:00Z\n')
    put(case,LOG+f'2025-01-02T01:00:00Z,google,unverified,{SITE}product/a,200,70\n'
        f'2025-01-03T00:00:00Z,google,google_ip_ranges,{SITE}product/a,200,3\n'
        f'2025-01-04T00:00:00Z,google,verified_dns,{SITE}category/c?color=red,404,1\n'
        f'2025-01-05T00:00:00Z,yandex,verified_dns,{SITE}product/a,200,4\n','bot_log')
    d,p=run(case)
    assert d['bots']['google']['verified']==4 and d['bots']['google']['parameters']==1
    assert d['bots']['yandex']['verified']==4 and d['bots']['google']['unverified']==70
    assert float(p[SITE+'product/a']['google_delay_hours'])==24
    assert not any('color=red' in x['url'] for x in d['queue'])


def test_period_and_channel_cannot_mix(case):
    put(case,SEARCH+f'{SITE}product/a,google,2025-01-01,2025-01-28,1,6\n'
        f'{SITE}product/b,yandex,2025-01-01,2025-01-28,2,6\n','page_metrics')
    with pytest.raises(ValueError):
        run(case)


@pytest.mark.parametrize('bad',[INV+'https://else.example/a,other,,,\n',INV.replace('kind','email')+'x\n',
    INV+f'{SITE}product/a,product,200,,\n{SITE}product/a,product,404,,\n',
    INV+f'{SITE}product/a?token=hidden,product,,,\n'])
def test_bad_import_rejected_without_writing(case,bad):
    put(case,bad)
    with pytest.raises(ValueError):
        run(case)
    assert not (case['project'].parent/'out').exists()

def test_audit_batch_is_closed_and_checks_robots(case,monkeypatch):
    run(case,'plan',batch_size=2)
    root=case['project'].parent
    file=root/'plan/batch.json'
    chosen=read_json(file)['urls']
    calls=[]
    def get(self,url):
        calls.append(url)
        body=b'<html><body><a href="/never">Ignore</a></body></html>'
        if url.endswith('robots.txt'):
            body=('User-agent: *\nDisallow: '+chosen[0].removeprefix(SITE.rstrip('/'))).encode()
        return dict(requested_url=url,url=url,status=200,final_status=200,content_type='text/html',x_robots_tag=[]),body
    monkeypatch.setattr(seo_core.PublicFetcher,'get',get)
    d=seo_core.snapshot_live(case['project'],root/'live',2,batch=file)
    assert calls==[SITE+'robots.txt',chosen[1]]
    assert '1 из 2' in (root/'live/REPORT.md').read_text(encoding='utf-8')
    assert d['execution_status']=='partial' and d['source']['batch_checked']==1 and not d['source']['batch_complete']
    assert d['source']['batch_size']==2 and d['source']['complete'] is False
    assert d['pages'][0].get('status') is None or d['pages'][0].get('error')


@pytest.mark.parametrize('bad',[[SITE+'shop?color=1',SITE+'shop?color=2',SITE+'shop?color=3'],
    ['https://foreign.example/'],[SITE+'?token=hidden'],[SITE+'?session=bad'],[SITE+'one',SITE+'one'],[]])
def test_bad_batch_never_starts_network(case,monkeypatch,bad):
    root=case['project'].parent
    file=root/'batch.json'
    write_json(file,dict(schema='seo-bond/batch/1',project='demo',website=SITE,urls=bad))
    monkeypatch.setattr(seo_core.PublicFetcher,'get',lambda *_:pytest.fail('network was used'))
    with pytest.raises(ValueError):
        seo_core.snapshot_live(case['project'],root/'live',10,batch=file)
