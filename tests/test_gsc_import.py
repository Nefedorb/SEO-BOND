import json
import pytest
from seo_gsc import import_gsc
from seo import main

SITE='https://example.com/'
DOMAIN='sc-domain:example.com'
DATES=('2026-10-01','2026-10-28')
PAGE='Top pages,Clicks,Impressions,CTR,Position\nhttps://example.com/service,2,20,10%,4\n'


def envelope(dims,rows,**kw):
    return {'siteUrl':DOMAIN,'request':dict(startDate=DATES[0],endDate=DATES[1],dimensions=dims,**kw),
            'response':{'rows':rows,'responseAggregationType':'byPage' if 'page' in dims else 'byProperty'}}


def row(keys,clicks=2,impressions=20):
    return dict(keys=keys,clicks=clicks,impressions=impressions,ctr=clicks/impressions if impressions else 0,position=4)


def run(root,content,site=DOMAIN,output='out',dates=DATES):
    src=root/'export'
    src.write_bytes(content if isinstance(content,bytes) else (content if isinstance(content,str) else json.dumps(content)).encode())
    project=root/'project.json'
    project.write_text(json.dumps({'website':SITE,'project':'test'}))
    import_gsc(project,src,root/output,site,*dates)
    return json.loads((root/output/'gsc.json').read_text(encoding='utf-8'))


def test_separate_tables(tmp_path):
    p=run(tmp_path,PAGE)
    q=run(tmp_path,'Популярные запросы;Клики;Показы;CTR;Позиция\nсайт;85;100;85%;1,3'.encode('cp1251'),output='q')
    total=run(tmp_path,envelope([], [row([],120,200)]),site=None,dates=(None,None),output='total')
    assert total['resource_total']['clicks']==120
    assert q['visible_rows']['clicks']==85 and q['resource_total'] is None
    assert q['dimensions']==['query'] and p['dimensions']==['page']
    assert p['rows'][0]['ctr']==0.1 and q['rows'][0]['position']==1.3
    assert all(not x['paired'] for x in (p,q))
    assert p['timezone']=='America/Los_Angeles'
    assert (tmp_path/'out/manifest.json').exists() and (tmp_path/'out/REPORT.md').is_file()


def test_explicit_pairs_and_limit(tmp_path):
    d=run(tmp_path,envelope(['query','page'],[row(['test',SITE+'shop'])],rowLimit=1))
    assert d['paired'] and d['rows'][0]['page']==SITE+'shop'
    assert d['execution_status']=='partial' and d['warnings']


def test_ai_and_missing_position(tmp_path):
    r=row([SITE]);r.pop('position')
    d=run(tmp_path,envelope(['page'],[r],scope='generativeAi'))
    assert d['rows'][0]['position'] is None and d['scope']=='generativeAi'
    with pytest.raises(ValueError):run(tmp_path,envelope(['query'],[row(['term'])],scope='generativeAi'),output='bad')


def test_empty_is_not_zero(tmp_path):
    assert run(tmp_path,envelope(['date'],[]))['visible_rows'] is None
    assert run(tmp_path,envelope([], [row([],0,0)]),output='zero')['resource_total']['clicks']==0


@pytest.mark.parametrize('bad',[
    PAGE.replace('example.com','badexample.com'), PAGE.replace('example.com','shop.example.com'),
    PAGE.replace('2,20','-2,20'),PAGE.replace('2,20','25,20'),PAGE.replace('10%','101%'),
    PAGE.replace('2,20','NaN,20'),PAGE+PAGE.splitlines(True)[1],
    {'rows':[row(['test'])]},envelope([], [row(['test'])]),
    envelope(['date'],[row(['2026-10-30'])]), envelope(['query'],[row(['x'])],type='discover',scope='generativeAi'),
    envelope(['page'],[row([SITE+'?token=secret'])]),
])
def test_bad_input(tmp_path,bad):
    with pytest.raises(ValueError):run(tmp_path,bad)
    assert not (tmp_path/'out').exists()


@pytest.mark.parametrize('property',['sc-domain:other.com','https://example.com/other/','http://example.com/','https://example.com.evil.org/'])
def test_property_limits(tmp_path,property):
    with pytest.raises(ValueError):run(tmp_path,PAGE,property)


def test_cli_and_preserved_request(tmp_path):
    p=tmp_path/'config.json'
    p.write_text(json.dumps({'website':SITE}))
    data=envelope(['query'],[row(['term'])],dimensionFilterGroups=[{'filters':[{'dimension':'page','operator':'equals','expression':SITE}]}])
    data['response']['responseAggregationType']='byPage'
    for key in ('request','response'):
        (tmp_path/key).write_text(json.dumps(data[key]))
    args=['gsc-import','--project',str(p),'--input',str(tmp_path/'response'),'--request',str(tmp_path/'request'),
          '--site-url',DOMAIN,'--output',str(tmp_path/'result')]
    assert main(args)==0
    d=json.loads((tmp_path/'result/gsc.json').read_text(encoding='utf-8'))
    assert d['request']['dimensionFilterGroups'] and d['paired'] and d['rows'][0]['page']==SITE
    assert main(args)==2


def test_zero_position_placeholder_only_when_no_impressions(tmp_path):
    record=dict(row([DATES[0]],0,0),position=0)
    data=run(tmp_path,envelope(['date'],[record]))
    assert data['rows'][0]['position'] is None and data['rows'][0]['ctr'] is None
    with pytest.raises(ValueError):
        run(tmp_path,envelope(['date'],[dict(record,impressions=1)]),output='invalid')
