from types import SimpleNamespace
import json
import pytest
import seo_gsc_api as gsc
from seo_google import Google, sites, SITES

PROP='sc-domain:example.com'
DAY='2025-03-09'


class Service:
    def __init__(self):
        self.calls=[]
        self.entries=[PROP,'https://example.com/blog/','sc-domain:else.com']
        self.empty=False
        self.fail=None

    def call(self,site=None,body=None):
        if not site:
            return dict(siteEntry=[dict(siteUrl=s,permissionLevel='siteFullUser') for s in self.entries]+
                        [dict(siteUrl='https://example.com/',permissionLevel='siteUnverifiedUser')])
        self.calls.append(body)
        if self.fail and self.fail[0]==body['dimensions']:
            raise ValueError(self.fail[1])
        values=dict(date=body['startDate'],page='https://example.com/blog/a?utm_source=x',query='example',
                    device='MOBILE',country='usa')
        keys=[values[d] for d in body['dimensions']]
        n=8 if 'date' in body['dimensions'] else 2
        rows=[dict(keys=keys,clicks=n,impressions=10,ctr=n/10,position=3)]
        if self.empty or body['startRow']:
            rows=[]
        return dict(rows=rows,responseAggregationType=body['aggregationType'])


@pytest.fixture
def project(tmp_path):
    p=tmp_path/'project.json'
    p.write_text(json.dumps(dict(project='demo',website='https://example.com/')))
    return p


def run(project,api,name='out',prop=PROP,**kwargs):
    return gsc.export(project,prop,DAY,DAY,project.parent/name,api=api,cache=project.parent/'cache',**kwargs)


def test_separate_daily_totals_and_exact_site(project):
    a=Service()
    assert [s['site'] for s in sites(project,a)]==[PROP,'https://example.com/blog/']
    for prop in ['https://example.com/','https://example.com/blog','sc-domain:else.com']:
        with pytest.raises(ValueError):
            run(project,a,prop=prop)
    assert not a.calls
    result=run(project,a,segments=True)
    assert result['resource_total']['clicks']==8
    assert result['stats']['search_calls']==6
    assert all(r['dataState']=='final' and r['type']=='web' for r in a.calls)
    data=json.loads((project.parent/'out/gsc.json').read_text(encoding='utf-8'))
    assert data['previews']['pairs'][0]['page']=='https://example.com/blog/a'
    assert data['previews']['pairs'][0]['query']=='example'
    assert 'query' not in data['previews']['pages'][0]
    assert run(project,a,'other',prop='https://example.com/blog/')['stats']['cache_hits']==0
    a.entries=[]
    with pytest.raises(ValueError,match='gsc_property'):
        run(project,a,'denied')


@pytest.mark.parametrize('reason',['gsc_http_403','gsc_http_429','gsc_network','gsc_429'])
def test_stop_resume_without_repeating_good_days(project,reason):
    a=Service()
    a.fail=(['page'],reason)
    first=run(project,a)
    assert first['stop_reason']==reason and first['execution_status']=='partial'
    assert first['completed']==1 and first['stats']['search_calls']==2
    a.fail=None
    second=run(project,a,'next')
    assert second['stats']['cache_hits']==1 and second['completed']==4
    assert run(project,a,'again',refresh=True,budget=2)['stop_reason']=='gsc_budget'


def test_missing_is_not_zero_or_sum_of_queries(project):
    a=Service()
    a.empty=True
    assert run(project,a)['missing_dates']==[DAY]
    a.empty=False
    a.fail=(['date'],'gsc_http_500')
    result=run(project,a,'retry')
    assert result['resource_total'] is None and result['completed']==3
    assert result['stats']['cache_hits']==0 and result['execution_status']=='partial'


def test_pagination_and_cap(project,monkeypatch):
    a=Service()
    monkeypatch.setattr(gsc,'SIZE',1)
    assert run(project,a)['stats']['search_calls']==8
    assert [r['startRow'] for r in a.calls]==[0,1]*4
    monkeypatch.setattr(gsc,'CAP',1)
    assert run(project,a,'again',refresh=True)['stop_reason']=='gsc_cap'


@pytest.mark.parametrize('status,body,expected',[(403,'secret','gsc_http_403'),(403,'quotaExceeded','gsc_429'),
    (403,'SERVICE_DISABLED','gsc_disabled'),(429,'secret','gsc_http_429')])
def test_transport_does_not_leak(monkeypatch,status,body,expected):
    import requests
    def request(session,method,url,**kw):
        assert method=='POST' and url==SITES+'/sc-domain%3Aexample.com/searchAnalytics/query'
        assert not kw['allow_redirects'] and kw['timeout']
        return SimpleNamespace(status_code=status,text=body)
    monkeypatch.setattr(requests.Session,'request',request)
    client=Google.__new__(Google)
    client.creds=SimpleNamespace(token='secret')
    with pytest.raises(ValueError) as err:
        client.call(PROP,{})
    assert str(err.value)==expected


def test_window_and_host_limits(project):
    with pytest.raises(ValueError):
        gsc.window(DAY,'2025-04-10')
    with pytest.raises(ValueError):
        gsc.window('2099-12-01','2099-12-02')
    a=Service()
    a.entries=['https://example.com/other/']
    run(project,a,prop=a.entries[0])
    data=json.loads((project.parent/'out/gsc.json').read_text(encoding='utf-8'))
    assert not data['previews']['pairs'] and not data['previews']['pages']


def test_reported_zero_impressions_is_a_present_day(project):
    class QuietDay(Service):
        def call(self,site=None,body=None):
            data=super().call(site,body)
            if site and body['dimensions']==['date']:
                data['rows'][0].update(clicks=0,impressions=0,ctr=0,position=0)
            return data
    result=run(project,QuietDay())
    assert result['execution_status']=='complete' and result['missing_dates']==[]
    assert result['resource_total']==dict(clicks=0,impressions=0,ctr=None)
    dest=project.parent/'out'
    assert '| 0 | 0 | — | — |' in (dest/'REPORT.md').read_text(encoding='utf-8')
    data=json.loads((dest/'gsc.json').read_text(encoding='utf-8'))
    assert data['rows'][0]['position'] is None and data['rows'][0]['ctr'] is None
