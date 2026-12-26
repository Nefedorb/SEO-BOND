import json
from types import SimpleNamespace
import pytest
from seo_google import Google
from seo_gsc_reports import inspect_urls,insights,ai_share,brand_groups

SITE='sc-domain:example.com'
HOME='https://example.com/'
START='2026-06-02'


@pytest.fixture
def project(tmp_path):
    p=tmp_path/'project.json'
    p.write_text(json.dumps(dict(project='demo',website=HOME,seo_toolkit=dict(
        target_pages={HOME:dict(index='yes'),HOME+'private':dict(index='no')},brand_terms=['Bond']))))
    return p


class Api:
    def __init__(self):
        self.inspected=[]
        self.calls=[]
        self.fail=False

    def inspect(self,site,url):
        self.inspected.append(url)
        if self.fail:
            raise ValueError('gsc_http_429')
        return dict(inspectionResult=dict(indexStatusResult=dict(verdict='NEUTRAL',
            lastCrawlTime='2026-04-04T11:00:00Z',googleCanonical=HOME,userCanonical=url,
            pageFetchState='SUCCESSFUL',sitemap=[HOME+'sitemap.xml',HOME+'?token=private']),
            richResultsResult=dict(verdict='PASS',detectedItems=[dict(richResultType='Product')])))

    def call(self,site=None,body=None):
        if not site:
            return dict(siteEntry=[dict(siteUrl=SITE,permissionLevel='siteFullUser')])
        self.calls.append(body)
        dims=body['dimensions']
        ai=body['scope']=='generativeAi'
        if ai and self.fail:
            raise ValueError('gsc_http_429')
        response=dict(responseAggregationType=body['aggregationType'])
        if dims==['brandedClassification'] and body['startDate']==START:
            return response
        values=dict(date=body['startDate'],page=HOME,query='BOND design',device='MOBILE',
                    country='usa',brandedClassification='NON_BRANDED')
        n=1 if ai else 2 if dims else 5
        row=dict(clicks=n,impressions=10*n,ctr=0.1)
        if dims:
            row['keys']=[values[d] for d in dims]
        if not ai:
            row['position']=4
        return dict(response,rows=[row])


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def test_order_freshness_and_canonical(project,tmp_path):
    a=Api()
    snap=tmp_path/'snap.json'
    url=HOME+'service'
    snap.write_text(json.dumps(dict(kind='technical_snapshot',project=dict(website=HOME,id='demo'),
        pages=[dict(requested_url=url,status=200,google_index_directive='blocked')])))
    lines=[HOME+'post',HOME+'new | changed | 2026-04-04T14:00:01+03:00',url+'|loss',url+'|sample']
    result=inspect_urls(project,SITE,tmp_path/'out',lines,3,snap,a)
    assert a.inspected==[url,HOME+'new',HOME]
    assert result['stop_reason']=='gsc_limit'
    data=read(tmp_path/'out/inspection.json')
    assert data['pending'][0]['url']==HOME+'post'
    service,new,home=data['records']
    assert service['technical']['directive']=='blocked' and service['index_state']=='excluded'
    assert service['canonical_mismatch'] and not home['canonical_mismatch']
    assert new['freshness']=='stale' and new['technical']['crawl']=='unknown'
    assert new['sitemap']==[HOME+'sitemap.xml'] and new['rich_results']['types'][0]['type']=='Product'


@pytest.mark.parametrize('bad',['https://other.example/','https://example.com/?token=hello',HOME+'|changed|2026-06-01'])
def test_invalid_queue_is_rejected_before_inspection(project,tmp_path,bad):
    a=Api()
    with pytest.raises(ValueError):
        inspect_urls(project,SITE,tmp_path/'out',[bad],api=a)
    assert not a.inspected


def test_quota_is_not_exclusion(project,tmp_path):
    a=Api()
    a.fail=True
    report=inspect_urls(project,SITE,tmp_path/'out',[HOME+'news'],api=a)
    assert report['calls']==1 and report['received']==0 and report['execution_status']=='partial'
    data=read(tmp_path/'out/inspection.json')
    assert data['records'][0]['index_state']=='unknown' and len(data['pending'])==1


def test_ai_cannot_inflate_total_and_brand_switch(project,tmp_path):
    a=Api()
    report=insights(project,SITE,START,START,tmp_path/'out',True,a)
    assert report['execution_status']=='complete' and not report['brand_comparable']
    one,two=read(tmp_path/'out/insights.json')['periods']
    assert one['brand']['method']=='google' and one['brand']['non_branded']['clicks']==2
    assert two['brand']['method']=='dictionary' and two['brand']['branded']['clicks']==2
    assert two['brand']['unknown']==dict(clicks=3,impressions=30)
    assert two['overall']['clicks']==5 and two['ai']['clicks']==1 and two['share']['clicks']==0.2
    assert all('position' not in row and 'query' not in row for rows in two['ai_rows'].values() for row in rows)
    assert all(r['dimensions'] in ([],['page'],['date'],['device'],['country']) for r in a.calls if r['scope']=='generativeAi')
    assert all('dimensionFilterGroups' not in r and r['dataState']=='final' for r in a.calls)


def test_no_false_share_or_brand_when_absent():
    empty=dict(clicks=0,impressions=0)
    assert ai_share(empty,None) is None and ai_share(empty,empty)==dict(clicks=None,impressions=None)
    assert ai_share(empty,dict(clicks=1,impressions=2)) is None
    data=brand_groups(dict(clicks=5,impressions=8),[],[],[])
    assert data['method']=='unavailable' and data['unknown']['clicks']==5


def test_quota_preserves_overall(project,tmp_path):
    a=Api()
    a.fail=True
    report=insights(project,SITE,START,START,tmp_path/'out',False,a)
    assert report['stop_reason']=='gsc_http_429' and report['calls']==2
    p=read(tmp_path/'out/insights.json')['periods'][0]
    assert p['ai'] is None and p['overall']['clicks']==5


def test_inspection_transport(monkeypatch):
    client=Google.__new__(Google)
    client.creds=SimpleNamespace(token='mock')
    def send(method,url,body):
        assert method=='POST' and url=='https://searchconsole.googleapis.com/v1/urlInspection/index:inspect'
        assert body['siteUrl']==SITE and body['inspectionUrl']==HOME
        return {'ok':True}
    monkeypatch.setattr(client,'_request',send)
    assert client.inspect(SITE,HOME)['ok']


def test_workspace_targets_manual_remainder_and_post_change(project,tmp_path):
    a=Api()
    (tmp_path/'search-targets.json').write_text(json.dumps(dict(target_pages={HOME+'main':dict(index='yes')})))
    inspect_urls(project,SITE,tmp_path/'out',api=a)
    assert a.inspected==[HOME+'main']
    inspect_urls(project,SITE,tmp_path/'next',[HOME+'|changed|2026-04-04T10:59:59Z'],api=a,only_listed=True)
    assert a.inspected==[HOME+'main',HOME]
    assert read(tmp_path/'next/inspection.json')['records'][0]['freshness']=='after_change'


def test_snapshot_isolation(project,tmp_path):
    a=Api()
    snap=tmp_path/'other.json'
    snap.write_text(json.dumps(dict(kind='technical_snapshot',project=dict(website=HOME,id='other'),pages=[])))
    with pytest.raises(ValueError,match='gsc_snapshot'):
        inspect_urls(project,SITE,tmp_path/'out',snapshot=snap,api=a)
    assert not a.inspected
