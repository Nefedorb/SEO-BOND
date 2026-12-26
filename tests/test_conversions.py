import json
import pytest
import seo_metrica as m
from seo_core import read_json,write_json
from seo_conversions import conversions
from seo_gsc_api import export
from test_gsc_api import Service, PROP, DAY

URL='https://example.com/'
HEADER='date,url,region,source,leads\n'


@pytest.fixture
def project(tmp_path):
    p=tmp_path/'project.json'
    write_json(p,dict(website=URL,project='demo',timezone='Europe/Moscow',metrica_counter_id=123))
    return p


def metrica(project,monkeypatch,scope='google',hidden=False):
    monkeypatch.setattr(m,'load_token',lambda *_:'demo')
    def fake(token,path,params=None):
        if path.endswith('/goals'):
            return dict(goals=[dict(id=i,name='Telegram' if i==1 else 'Form',type='messenger' if i==1 else 'form')
                               for i in range(1,8)])
        if path.startswith('/management/'):
            return dict(counter=dict(site='example.com',id=123,time_zone_name='Europe/Moscow'))
        dims=params['dimensions'].split(',') if 'dimensions' in params else []
        metrics=params['metrics'].split(',')
        values=[10 if k=='ym:s:visits' else 8 if k.endswith('reaches') else 4 if k.endswith('visits') else 40 for k in metrics]
        query=dict(metrics=metrics,ids=[123],dimensions=dims,filters=params['filters'],date1=DAY,date2=DAY,attribution='last')
        if dims==m.LANDING_DIMS:
            assert params['filters']=="ym:s:isRobot=='No' AND ym:s:lastTrafficSource=='organic' AND ym:s:lastSearchEngine=='"+scope+"'"
        rows=[] if hidden else [dict(metrics=values,dimensions=[dict(name=k) for k in ('https://','example.com','/entry')])]
        return dict(query=query,totals=values,data=rows,total_rows=len(rows),contains_sensitive_data=hidden)
    monkeypatch.setattr(m,'api_read',fake)
    out=project.parent/'m'
    m.export_metrica(project,out,DAY,DAY,list(range(1,8)),'landing',scope)
    return out/'summary/metrica-summary.json'


def google(project):
    out=project.parent/'g'
    export(project,PROP,DAY,DAY,out,api=Service(),cache=project.parent/'cache')
    return out/'gsc.json'


def registry(project,rows):
    path=project.parent/'leads.csv'
    path.write_text(HEADER+rows,encoding='utf8')
    return path


def calculate(project,*args,**kwargs):
    out=project.parent/'output'
    conversions(project,out,*args,**kwargs)
    return read_json(out/'conversions.json')


def test_actions_leads_and_clicks_have_separate_denominators(project,monkeypatch):
    s=metrica(project,monkeypatch)
    g=google(project)
    ins=project.parent/'inspection.json'
    write_json(ins,dict(schema='seo-bond/gsc-inspection/1',site_url=PROP,records=[
        dict(url=URL+'entry',googleCanonical=URL+'blog/a',received='2025-03-10')]))
    leads=registry(project,f'{DAY},{URL}entry?utm_campaign=promo,all,google_organic,2\n'
                           f'{DAY},{URL}entry,all,yandex_organic,6\n')
    d=calculate(project,s,g,ins,leads)
    assert d['execution_status']=='complete'
    assert (d['clicks'],d['sessions'],d['confirmed'])==(8,10,2)
    assert d['goals']['1']['visits']==4 and d['goals']['1']['reaches']==8
    assert len(d['goals'])==7
    p,=d['pages']
    assert p['url']==URL+'blog/a' and p['entries'][0]['url']==URL+'entry'
    assert p['clicks']==2 and p['sessions']==10 and p['confirmed']==2
    assert 'query' not in p and 'utm_campaign' not in json.dumps(d)


def test_unknown_without_registry_and_unverified_alias(project,monkeypatch):
    d=calculate(project,metrica(project,monkeypatch),google(project))
    assert d['confirmed'] is None and d['execution_status']=='partial'
    assert {p['url']:(p['sessions'],p['clicks']) for p in d['pages']}=={
        URL+'entry':(10,None),URL+'blog/a':(None,2)}


def test_hidden_details_preserve_totals_not_allocated_to_clicks(project,monkeypatch):
    d=calculate(project,metrica(project,monkeypatch,hidden=True),google(project))
    assert d['execution_status']=='partial' and d['sessions']==10 and d['visible_sessions']==0
    assert d['pages'][0]['sessions'] is None and d['goals']['1']['reaches']==8


def test_yandex_does_not_absorb_google(project,monkeypatch):
    s=metrica(project,monkeypatch,'yandex')
    v=project.parent/'visibility.json'
    write_json(v,dict(schema='seo-yandex/visibility/1',website=URL,timezone='Europe/Moscow',
                      begin=DAY,end=DAY,region='all',rows=[dict(url=URL+'entry',date=DAY,query='demo',clicks=6,impressions=60)]))
    leads=registry(project,f'{DAY},{URL}entry,all,google_organic,5\n{DAY},{URL}entry,all,yandex_organic,0\n')
    d=calculate(project,s,v,leads=leads)
    assert d['confirmed']==0 and d['clicks']==6 and d['source']=='yandex_organic'


@pytest.mark.parametrize('bad',[
    f'{DAY},https://other.example/entry,all,google_organic,1',
    f'{DAY},/entry,all,google_organic,2',
    f'{DAY},{URL}entry,all,yandex_organic,2',
    f'{DAY},{URL}entry,all,google_ads,1',
    f'{DAY},{URL}entry,all,google_organic,1.3',
    f'{DAY},{URL}entry,moscow,google_organic,1',
    f'2025-01-01,{URL}entry,all,google_organic,1',
    f'{DAY},{URL}entry,all,google_organic,1\n{DAY},{URL}entry?utm_source=x,all,google_organic,1',
    f'{DAY},{URL}entry,all,google_organic,1,private',
])
def test_bad_registry_has_no_output(project,monkeypatch,bad):
    with pytest.raises(ValueError):
        calculate(project,metrica(project,monkeypatch),leads=registry(project,bad))
    assert not (project.parent/'output').exists()


@pytest.mark.parametrize('key',['scope','filter','dates','counter','site','batch','timezone','duplicate','incomplete','private'])
def test_bad_join_fails_closed(project,monkeypatch,key):
    s=metrica(project,monkeypatch)
    d=read_json(s)
    part=d['goal_breakdowns'][1]
    if key=='scope': part['scope']='yandex'
    if key=='filter': part['query']['filters']=m.GOAL_FILTERS['organic']
    if key=='dates': part['query']['date2']='2025-03-11'
    if key=='counter': d['counter_id']=1111
    if key=='site': d['site']='different.com'
    if key=='batch': part['totals']['ym:s:visits']=99
    if key=='timezone': d['timezone']='UTC'
    if key=='duplicate': part['rows']*=2
    if key=='incomplete': d['goal_breakdowns'].pop()
    if key=='private': part['rows'][0]['dimension']=part['rows'][0]['dimension'].replace('/entry','/entry?email=x')
    write_json(s,d)
    with pytest.raises(ValueError):
        calculate(project,s)


def test_reject_other_search_period(project,monkeypatch):
    s=metrica(project,monkeypatch)
    g=project.parent/'google'
    export(project,PROP,'2025-03-08','2025-03-08',g,api=Service(),cache=project.parent/'cache')
    with pytest.raises(ValueError,match='даты'):
        calculate(project,s,g/'gsc.json')


def test_two_entry_urls_to_one_canonical_never_repeat_clicks(project,monkeypatch):
    s=metrica(project,monkeypatch)
    g=google(project)
    ins=project.parent/'inspection.json'
    write_json(ins,dict(schema='seo-bond/gsc-inspection/1',site_url=PROP,records=[
        dict(url=URL+'entry',googleCanonical=URL+'blog/a',received='2025-03-10')]))
    leads=registry(project,f'{DAY},{URL}entry,all,google_organic,2\n'
                           f'{DAY},{URL}blog/a,all,google_organic,1\n')
    d=calculate(project,s,g,ins,leads)
    page,=d['pages']
    assert len(page['entries'])==2 and page['clicks']==2 and page['confirmed']==3 and page['sessions']==10


def test_google_without_goals_never_starts_export(project):
    with pytest.raises(ValueError,match='ID'):
        m.export_metrica(project,project.parent/'no-goals',DAY,DAY,goal_scope='google')


def test_stale_inspection_does_not_transfer_actions(project,monkeypatch):
    ins=project.parent/'inspection.json'
    write_json(ins,dict(schema='seo-bond/gsc-inspection/1',site_url=PROP,records=[
        dict(url=URL+'entry',googleCanonical=URL+'blog/a',freshness='stale')]))
    d=calculate(project,metrica(project,monkeypatch),google(project),ins)
    assert d['execution_status']=='partial' and len(d['pages'])==2
    assert all(not p['goals'] for p in d['pages'] if p['clicks'])
