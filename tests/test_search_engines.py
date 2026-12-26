import json
import pytest
import seo_core as core
from seo_visibility import canonical_url
from test_visibility_growth import config, snapshot, save, SITE


def test_query_and_end_anchor():
    url=SITE+'catalog?sort=price#x'
    for rule,expected in [('/catalog?sort=price',False),('/catalog$',True),('/catalog*price$',False)]:
        assert core.robots_allowed('User-agent: Googlebot\nDisallow: '+rule,url,'Googlebot') is expected


def test_offline_variants(tmp_path):
    project=save(tmp_path/'p.json',{'website':SITE,'seo_toolkit':{'query_parameters':['color','page']}})
    paths=['catalog?color=red','catalog?color=blue','catalog?page=2&utm_source=t','catalog?color=красный&color=red']
    rows=[dict(url=SITE+p,status=200,content_type='text/html',x_robots_tag=[]) for p in paths+['catalog?token=private123']]
    result=core.snapshot_offline(project,save(tmp_path/'in.json',{'rows':rows}),tmp_path/'out')
    pages=result['pages']
    assert len({p['key'] for p in pages})==len(pages)==4
    assert [p['requested_url'] for p in pages]==[canonical_url(p,SITE,{'example.com'}) for p in paths]
    assert pages[2]['requested_url']==SITE+'catalog?page=2'
    assert 'private123' not in json.dumps(result)
    assert result['source']['skipped']


@pytest.mark.parametrize('meta,headers,y,g',[
    ('<meta name="googlebot" content="noindex">',[],'clear','blocked'),
    ('<meta name="robots" content="index">',['googlebot: noindex, follow'],'clear','blocked'),
    ('<meta name="yandex" content="none">',[],'blocked','clear'),
    ('',['noindex'],'blocked','blocked'),
    ('',None,'unknown','unknown'),
])
def test_directives(tmp_path,meta,headers,y,g):
    p=snapshot(tmp_path,config(tmp_path),'test',meta=meta,headers=headers)['pages'][0]
    assert (p['index_directive'],p['google_index_directive'])==(y,g)


def test_separate_crawlers_and_old_snapshot(tmp_path):
    project=config(tmp_path)
    a=snapshot(tmp_path,project,'a',headers=['googlebot: noindex'],robots='User-agent: Googlebot\nDisallow: /service')
    assert a['pages'][0]['google_crawl']=='blocked' and a['pages'][0]['yandex_crawl']=='clear'
    b=snapshot(tmp_path,project,'b',robots='User-agent: *\nAllow: /')
    def results(key):
        return {f['check'] for f in core.compare_snapshots(a,b)['findings'][key]}
    assert {'google_crawl_blocked','google_noindex'} <= results('resolved')
    for p in b['pages']:
        p.pop('google_index_directive')
        p.pop('google_crawl')
    assert {'google_crawl_blocked','google_noindex'} <= results('not_rechecked')


def test_mirrors_and_limit(tmp_path,monkeypatch):
    cfg={'website':SITE,'seo_toolkit':{'query_parameters':['color'],'query_variant_limit':2,
          'seed_paths':['/shop?color=red','/shop?color=blue','/shop?color=green','/shop?sid=private123','http://example.com/shop']}}
    calls=[]
    def get(self,url):
        calls.append(url)
        body=b'<html><head></head><body></body></html>'
        if url.endswith('robots.txt'):
            body=b'User-agent: *\nDisallow: /shop' if url.startswith('http:') else b'User-agent: *\nAllow: /'
        return dict(requested_url=url,url=url,status=200,final_status=200,content_type='text/html',x_robots_tag=[]),body
    monkeypatch.setattr(core.PublicFetcher,'get',get)
    data=core.snapshot_live(save(tmp_path/'project.json',cfg),tmp_path/'out')
    assert SITE+'shop?color=red' in calls and SITE+'shop?color=blue' in calls
    assert SITE+'shop?color=green' not in calls and 'http://example.com/shop' not in calls
    assert 'private123' not in str(calls)+str(data)
    assert 'http://example.com/robots.txt' in calls
