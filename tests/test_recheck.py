from pathlib import Path
import pytest
from seo_core import write_json, read_json, snapshot_offline
from seo_recheck import recheck

SITE='https://example.com/'
PAGE=SITE+'service/'
PUB='2025-03-01T18:00:00+03:00'
LINK='<h2>Разработка</h2><p><a href="/service/">Заказать  сайт</a></p>'


def snapshot(p,name,when,body,code=200,omit=False):
    base=p.parent/name
    base.mkdir()
    rows=[]
    for i,(path,text,status) in enumerate([('',body,200),('service/','<h1>Услуга</h1>',code)]):
        if omit and i: continue
        file=base/f'{i}.html'
        file.write_text('<html><head><title>Title</title><link rel="canonical" href="'+SITE+path+'"></head><body>'+text+'</body></html>',encoding='utf-8')
        rows.append(dict(url=SITE+path,body_file=file.name,content_type='text/html',status=status,x_robots_tag=[]))
    write_json(base/'manifest.json',dict(rows=rows,collected_at=when))
    snapshot_offline(p,base/'manifest.json',base/'snap')
    return base/'snap/snapshot.json'


@pytest.fixture
def case(tmp_path):
    p=tmp_path/'project.json'
    write_json(p,dict(project='demo',website=SITE))
    a=snapshot(p,'a','2025-02-27T12:00:00Z','<h2>Разработка</h2><p>Заказать сайт</p>')
    b=snapshot(p,'b','2025-03-03T12:00:00Z',LINK*2+'<nav>'+LINK+'</nav>')
    change=tmp_path/'change.json'
    write_json(change,dict(urls=[PAGE],source=SITE,anchor='Заказать сайт',engine='google',kind='link',
        action='Добавить ссылку',reason='Малая глубина охвата',published_at=PUB,signal='clicks',rollback='Убрать при ошибке'))
    index=tmp_path/'index.json'
    write_json(index,dict(schema='seo-bond/gsc-inspection/1',site_url='sc-domain:example.com',
        records=[dict(url=PAGE,index_state='indexed',googleCanonical=PAGE,lastCrawlTime='2025-03-05T00:00:00Z',received='2025-03-06T00:00:00Z')]))
    d=tmp_path/'diagnosis.json'
    stats=lambda n:dict(clicks=n,impressions=500)
    w=[dict(begin=x,end=y,scope='sc-domain:example.com',timezone='America/Los_Angeles') for x,y in
       [('2025-02-01','2025-02-28'),('2025-03-02','2025-03-29')]]
    write_json(d,dict(schema='seo-bond/diagnosis/1',website=SITE,sources=dict(google=dict(issues=[],windows=w,
        pages=[dict(key=PAGE,before=stats(20),after=stats(27))]))))
    return dict(project=p,before=a,after=b,change=change,inspection=index,diagnosis=d)


def run(c,name='out',**extra):
    out=c['project'].parent/name
    recheck(output=out,**{**c,**extra})
    return read_json(out/'recheck.json')


def update(path,fn):
    d=read_json(path)
    fn(d)
    write_json(path,d)


def test_published_link_and_measured_effect_are_independent(case):
    d=run(case)
    p=d['graph']['pages'][PAGE]
    assert p['depth']==1 and p['donors']==1 and p['content']==1 and p['navigation']==1
    assert d['checks'][0]['technical']=='verified' and d['checks'][0]['index']=='observed'
    assert d['effect']['delta']==7 and d['effect']['state']=='observed'
    assert d['effect']['causal'] is False
    assert d['checks'][0]['evidence']['section']=='Разработка'
    assert d['checks'][0]['candidate']['source']==SITE


@pytest.mark.parametrize('body,status,omit',[
    ('<nav>'+LINK+'</nav>',200,False),(LINK,404,False),(LINK,200,True),
    ('<template>'+LINK+'</template>',200,False),('<a href="/other/">Заказать сайт</a>',200,False)])
def test_menu_or_broken_target_never_closes(case,body,status,omit):
    b=snapshot(case['project'],'other','2025-03-03T12:00:00Z',body,status,omit)
    d=run(case,after=b)
    assert d['checks'][0]['technical']!='verified' and d['effect']['state']=='open'


def test_stale_crawl(case):
    update(case['inspection'],lambda d:d['records'][0].update(lastCrawlTime='2025-02-28T01:00:00Z'))
    d=run(case)
    assert d['checks'][0]['technical']=='verified'
    assert d['checks'][0]['index']=='pending' and d['effect']['state']=='open'


def test_release_day_is_excluded(case):
    update(case['diagnosis'],lambda d:d['sources']['google']['windows'][1].update(begin='2025-03-01',end='2025-03-28'))
    d=run(case)
    assert d['effect']['state']=='open' and d['effect']['delta'] is None


def test_preview_is_not_publication(case):
    update(case['change'],lambda c:c.update(published_at=''))
    d=run(case,preview=True)
    assert d['effect']['state']=='open' and d['checks'][0]['technical']=='preview'


def test_wrong_site_before_or_after(case):
    update(case['after'],lambda d:d['project'].update(id='other'))
    with pytest.raises(ValueError):
        run(case)

def test_history_and_preview_to_release(case):
    update(case['change'],lambda c:c.update(published_at=''))
    preview=run(case,preview=True)
    src=case['project'].parent/'out/recheck.json'
    b=snapshot(case['project'],'new','2025-03-08T12:00:00Z',LINK)
    d=run(case,'again',after=b,change=None,previous=src,published_at='2025-03-06T01:00:00Z')
    assert d['id']==preview['id'] and len(d['history'])==2
    assert d['checks'][0]['technical']=='verified' and d['checks'][0]['index']=='pending'
    assert read_json(src)==preview


def test_cannot_relabel_an_old_snapshot(case):
    update(case['after'],lambda d:d['source'].update(collected_at='2025-02-01T10:00:00Z'))
    with pytest.raises(ValueError):
        run(case)


def test_no_false_success_with_tampered_body(case):
    (case['after'].parent/'raw'/Path(read_json(case['after'])['pages'][0]['body_file']).name).write_text('changed')
    with pytest.raises(ValueError,match='HTML'):
        run(case)


def test_cms_missing_target_is_not_a_crawl_edge(case):
    cms=case['project'].parent/'cms.json'
    write_json(cms,dict(website=SITE,urls=['/lonely']))
    d=run(case,cms=cms)
    item=d['graph']['pages'][SITE+'lonely']
    assert item['cms'] and item['depth'] is None and item['donors']==0


def test_foreign_cms_rejected(case):
    cms=case['project'].parent/'cms.json'
    write_json(cms,dict(website=SITE,urls=['https://other.example/']))
    with pytest.raises(ValueError):
        run(case,cms=cms)


def test_inadequate_volume_and_interference(case):
    update(case['diagnosis'],lambda d:d['sources']['google']['pages'][0]['before'].update(impressions=22))
    assert run(case)['effect']['state']=='open'
    update(case['diagnosis'],lambda d:d['sources']['google']['pages'][0]['before'].update(impressions=500))
    update(case['change'],lambda c:c.update(interference='New template'))
    assert run(case,'two')['effect']['state']=='open'


def test_yandex_index_sample_requires_fresh_observation(case):
    update(case['change'],lambda c:c.update(engine='yandex'))
    write_json(case['inspection'],dict(source='Яндекс Вебмастер API',website=SITE,observed='2025-03-08T12:00:00Z',
        urls=[dict(url=PAGE,status='В выборке',last_access='2025-03-06T12:00:00Z')]))
    d=run(case,diagnosis=None)
    assert d['checks'][0]['index']=='observed' and d['effect']['state']=='open'
    update(case['inspection'],lambda d:d['urls'][0].update(status='Нет данных по URL'))
    assert run(case,'two',diagnosis=None)['checks'][0]['index']=='pending'


def test_template_unknown_coverage_and_risk(case):
    update(case['project'],lambda d:d.update(seo_toolkit=dict(target_pages={
        '/service/':dict(format='Services'),'/other':dict(format='Services')})))
    update(case['change'],lambda c:c.update(kind='canonical',urls=[],template='Services'))
    b=snapshot(case['project'],'batch','2025-03-03T12:00:00Z',LINK,404)
    d=run(case,after=b)
    t=d['templates']['Services']
    assert (t['pages'],t['checked'])==(2,1) and t['risks'][0]['url']==PAGE
    assert d['execution_status']=='partial'


def test_browser_dom_is_separate(case):
    mobile=snapshot(case['project'],'mobile','2025-03-03T12:01:00Z','<h1>Updated</h1><form></form>')
    update(case['change'],lambda c:c.update(urls=[SITE],kind='title',expected='Title'))
    d=run(case,rendered=mobile)
    diff=d['mobile'][0]['differences']
    assert diff['forms']==[0,1] and diff['links']==[[PAGE],[]] and 'text_sha256' in diff


def test_median_and_incompatible_settings(case):
    def series(prefix,day,values):
        out=[]
        for i,v in enumerate(values):
            file=case['project'].parent/f'{prefix}{i}.json'
            write_json(file,dict(lighthouseVersion='12',fetchTime=f'{day}T0{i}:00:00Z',finalUrl=PAGE,
                configSettings=dict(formFactor='mobile',throttlingMethod='simulate'),
                audits={'largest-contentful-paint':{'numericValue':v},'network-requests':{'details':{'items':[{'transferSize':90}]}}}))
            out.append(file)
        return out
    a=series('x','2025-02-28',[2000,2100,8000])
    b=series('y','2025-03-04',[3000,3500,4000])
    d=run(case,lab_before=a,lab_after=b)
    assert d['speed']['medians']['lcp_ms']==dict(before=2100,after=3500,regression=True)
    update(b[0],lambda d:d['configSettings'].update(formFactor='desktop'))
    with pytest.raises(ValueError):
        run(case,'bad',lab_before=a,lab_after=b)


def test_existing_link_cannot_prove_new_change(case):
    a=snapshot(case['project'],'original','2025-02-26T12:00:00Z',LINK)
    d=run(case,before=a)
    assert d['checks'][0]['already_present'] and d['effect']['state']=='open'


def test_continuation_does_not_change_baseline(case):
    run(case)
    a=snapshot(case['project'],'different','2025-02-24T12:00:00Z',LINK)
    with pytest.raises(ValueError):
        run(case,'second',before=a,previous=case['project'].parent/'out/recheck.json',change=None)


def test_controlled_change_checks_prior_window(case):
    update(case['change'],lambda c:c.update(kind='title',expected='Title',controls=[SITE]))
    d=run(case)
    assert d['controls_unchanged'] is False and d['effect']['state']=='open'


def test_inspection_for_other_prefix_rejected(case):
    update(case['inspection'],lambda d:d.update(site_url=SITE+'other/'))
    with pytest.raises(ValueError):
        run(case,diagnosis=None)
