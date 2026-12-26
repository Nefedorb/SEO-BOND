import json
import pytest

from seo_diagnostics import diagnose, delta, benchmarks, add
from seo_gsc_api import export
from seo_visibility import SCHEMA
from test_gsc_api import Service, PROP


@pytest.fixture
def project(tmp_path):
    p = tmp_path/'project.json'
    p.write_text(json.dumps(dict(project='demo',website='https://example.com/',
        seo_toolkit=dict(brand_terms=['example'],target_pages={'/blog/a':dict(format='Blog')}))))
    return p


def y(project,day,*pairs,end=None,region='A'):
    path = project.parent/(day+'.json')
    rows = [dict(date=day,url='/'+chr(97+i),query='q',position=4,clicks=c,impressions=n)
            for i,(c,n) in enumerate(pairs)]
    path.write_text(json.dumps(dict(schema=SCHEMA,website='https://example.com/',region=region,
        timezone='Europe/Moscow',begin=day,end=end or day,rows=rows)))
    return path


def g(project,day,api=None):
    out = project.parent/('g'+day)
    export(project,PROP,day,day,out,segments=True,cohorts=True,api=api or Service(),cache=project.parent/'cache')
    return out/'gsc.json'


def run(project,**kwargs):
    out = project.parent/'analysis'
    diagnose(project,out,**kwargs)
    return json.loads((out/'diagnosis.json').read_text(encoding='utf8'))


def test_separate_click_contributions_and_single_loss(project):
    a = y(project,'2025-01-01',(400,10000))
    b = y(project,'2025-01-02',(240,8000),(70,100))
    d = run(project,yandex=(a,b,None))
    r = d['sources']['yandex']
    p = r['pages'][0]
    assert p['via_impressions']==pytest.approx(-70) and p['via_ctr']==pytest.approx(-90)
    assert p['loss_share']==1 and r['gain']==0 and r['loss']==160
    assert r['pages'][1]['clicks'] is None
    assert any('100.0%' in f['fact'] for f in d['findings'])
    assert all(f['fact'] and f['alternative'] and f['action'] for f in d['findings'])
    assert delta(dict(impressions=0,clicks=0,ctr=None),p['after'])['via_ctr'] is None


def test_leader_switch_group_stable(project):
    h = y(project,'2025-01-01',(10,100),(80,100))
    a = y(project,'2025-01-02',(80,100),(10,100))
    b = y(project,'2025-01-03',(20,100),(70,100))
    r = run(project,yandex=(a,b,[h]))['sources']['yandex']
    s, = r['shifts']
    assert s['before']==s['after']==90 and s['changes']==s['comparisons']==2
    assert s['current'].endswith('/b') and s['previous'].endswith('/a')
    assert r['loss']==r['gain']==60 and r['total']['clicks']==0


def test_seasonality_and_fading(project):
    year = y(project,'2024-01-03',(10,100))
    h = y(project,'2025-01-01',(30,300))
    a = y(project,'2025-01-02',(20,200))
    b = y(project,'2025-01-03',(10,100))
    d = run(project,yandex=(a,b,[year,h]))
    assert d['sources']['yandex']['pages'][0]['fading']
    assert any('год назад' in f['fact'] for f in d['findings'])


def test_partial_is_not_zero(project):
    a = y(project,'2025-01-01',(30,100),end='2025-01-02')
    b = y(project,'2025-01-03',(10,100),end='2025-01-04')
    d = run(project,yandex=(a,b,None))
    assert d['execution_status']=='partial' and 'total' not in d['sources']['yandex']


def test_region_and_overlap_fail_closed(project):
    a = y(project,'2025-01-01',(10,100))
    b = y(project,'2025-01-02',(10,100),region='B')
    for pair in [(a,a),(a,b),(b,a)]:
        with pytest.raises(ValueError):
            run(project,yandex=(*pair,None))


def test_outage_stops_recommendations(project):
    a = y(project,'2025-01-01',(100,1000))
    b = y(project,'2025-01-02',(0,1000))
    d = run(project,yandex=(a,b,None),incident='service unavailable')
    assert len(d['findings'])==1 and 'service unavailable' in d['findings'][0]['fact']


def test_google_totals_not_reconstructed_and_small_sample(project):
    d = run(project,google=(g(project,'2025-01-01'),g(project,'2025-01-02'),None))
    r = d['sources']['google']
    assert r['query_coverage'][0]==dict(resource=8,visible=2)
    assert r['total']['before']['clicks']==8
    assert r['benchmarks'][0]['expected'] is None and 'Малая выборка' in d['findings'][0]['fact']


def test_missing_detail_and_filter_change(project):
    a,b = g(project,'2025-01-01'),g(project,'2025-01-02')
    f = b.parent/'2025-01-02-pages.json'
    doc = json.loads(f.read_text())
    doc['request']['dimensionFilterGroups'] = [{}]
    f.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        run(project,google=(a,b,None))
    f.rename(f.with_suffix('.missing'))
    d = run(project,google=(a,b,None))
    assert d['execution_status']=='partial' and 'pages' not in d['sources']['google']


def test_peer_ctr_excludes_self_and_holdout():
    a,b = dict(cohorts={}),dict(cohorts={})
    for period,url,c,device in [(a,'A',99,'M'),(a,'B',10,'M'),(a,'C',20,'M'),(a,'D',90,'D'),(b,'A',4,'M')]:
        add(period['cohorts'],(url,device,'1–3','brand'),dict(clicks=c,impressions=100))
    row, = benchmarks(a,b,{k:dict(format='blog') for k in 'ABCD'})
    assert row['expected']==.15 and row['observed']==.04 and row['peers']==2
    own, = benchmarks(a,b,{'A':dict(format='blog')})
    assert own['expected']==.99 and own['basis']=='history'


@pytest.mark.parametrize('drop',[True,False])
def test_two_engines_independent(project,drop):
    class Large(Service):
        def call(self,site=None,body=None):
            data = super().call(site,body)
            if site:
                n = 30 if body['startDate']=='2025-01-01' else 15
                data['rows'][0].update(clicks=n,impressions=n*10,ctr=.1)
            return data
    a,b = g(project,'2025-01-01',Large()),g(project,'2025-01-02',Large())
    u,v = y(project,'2025-01-01',(20,200)),y(project,'2025-01-02',(10,100) if drop else (20,200))
    d = run(project,google=(a,b,None),yandex=(u,v,None))
    assert d['sources']['google']['total']['clicks']==-15
    assert d['sources']['yandex']['total']['clicks']==(-10 if drop else 0)
    assert ('обеих' if drop else 'мобильных') in d['findings'][-1]['fact']


def test_no_shared_pages_no_estimated_zero_losses(project):
    a = y(project,'2025-01-01',(30,100))
    b = y(project,'2025-01-02',(10,100))
    doc = json.loads(b.read_text())
    doc['rows'][0]['url'] = '/different'
    b.write_text(json.dumps(doc))
    r = run(project,yandex=(a,b,None))['sources']['yandex']
    assert r['loss'] is None and r['gain'] is None and r['comparable']==0


def test_partial_google_lists_dates_not_zeros(project):
    api = Service()
    api.empty = True
    a = g(project,'2025-01-01',api)
    b = g(project,'2025-01-02')
    d = run(project,google=(a,b,None))
    assert d['execution_status']=='partial' and 'total' not in d['sources']['google']
    assert d['sources']['google']['windows'][0]['missing_dates']==['2025-01-01']
