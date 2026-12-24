import csv
import json

import pytest

from seo_core import compare_snapshots, snapshot_offline
from seo_visibility import growth, import_visibility


SITE = 'https://example.com/'


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


def config(tmp_path):
    return save(tmp_path/'project.json', {'website': SITE, 'seo_toolkit': {'target_pages': {
        '/service': {'index':'yes','format':'service'}, '/archive': {'index':'no','format':'archive'}
    }}})


def snapshot(tmp_path, project, name, meta='', headers=(), robots=''):
    tmp_path.joinpath('page.html').write_text('<html><head><title>Страница</title>'+meta+'</head><body>Услуга</body></html>', encoding='utf-8')
    urls = [SITE+'service', SITE+'archive']
    rows = [dict(url=url,status=200,final_status=200,content_type='text/html',body_file='page.html') for url in urls]
    if headers is not None:
        for row in rows:
            row['x_robots_tag'] = list(headers)
    if robots:
        (tmp_path/'robots.txt').write_text(robots,encoding='utf-8')
        rows.append(dict(url=SITE+'robots.txt',status=200,content_type='text/plain',body_file='robots.txt'))
    manifest = save(tmp_path/'manifest.json',{'rows':rows})
    return snapshot_offline(project,manifest,tmp_path/name)


@pytest.mark.parametrize('meta, headers', [
    ('<meta name="ROBOTS" content="noindex, follow">', []),
    ('<meta name="yandex" content="none">', []),
    ('<meta name="robots" content="index, follow">', ['googlebot: index','noindex']),
    ('', ['yandex: noindex, nofollow']),
])
def test_index_change(tmp_path, meta, headers):
    project = config(tmp_path)
    baseline = snapshot(tmp_path,project,'baseline',headers=['googlebot: noindex, follow'])
    blocked = snapshot(tmp_path,project,'blocked',meta,headers=headers)
    missing = snapshot(tmp_path,project,'missing',headers=None)
    fixed = snapshot(tmp_path,project,'fixed')
    assert baseline['pages'][0]['index_directive'] == 'clear'
    assert compare_snapshots(baseline,blocked)['findings']['new'][0]['check'] == 'noindex'
    assert [f['url'] for f in blocked['findings'] if f['check']=='noindex'] == [SITE+'service']
    assert 'noindex' in [f['check'] for f in compare_snapshots(blocked,missing)['findings']['not_rechecked']]
    assert 'noindex' in [f['check'] for f in compare_snapshots(blocked,fixed)['findings']['resolved']]


def test_robots_and_meta_are_independent(tmp_path):
    project = config(tmp_path)
    blocked = snapshot(tmp_path,project,'blocked','<meta name="robots" content="index">',
                       robots='User-agent: YandexBot\nDisallow: /service')
    assert blocked['pages'][0]['index_directive'] == 'clear'
    assert blocked['pages'][0]['yandex_crawl'] == 'blocked'
    assert any(f['check']=='yandex_crawl_blocked' for f in blocked['findings'])
    growth(project,tmp_path/'growth',audit_path=tmp_path/'blocked/snapshot.json')
    report = json.loads((tmp_path/'growth/growth.json').read_text(encoding='utf-8'))
    assert report['decisions'][0]['check'] == 'unexpected_index_block'


def visibility(tmp_path, project, label, rows, begin, end):
    path = tmp_path/(label+'.csv')
    with path.open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream,delimiter=';')
        writer.writerow(['Дата','Хост','URL','Запрос','Регион','Клики','Показы','Позиция'])
        writer.writerows(rows)
    import_visibility(project,path,tmp_path/label,begin,end,'Москва')
    return tmp_path/label/'visibility.json'


def test_paired_visibility_and_unknown_rows(tmp_path):
    project = config(tmp_path)
    before = visibility(tmp_path,project,'before',[
        ['2026-01-01','example.com','/service','seo','Москва',7,70,6],
        ['2026-01-02','example.com','/service','seo','Москва',6,60,6],
        ['2026-01-01','example.com','/gone','seo','Москва',12,60,6],
    ],'2026-01-01','2026-01-02')
    after = visibility(tmp_path,project,'after',[
        ['2026-01-03','example.com','/service?utm_source=x','seo','Москва',3,35,7],
        ['2026-01-04','example.com','/service','seo','Москва',2,45,7],
        ['2026-01-03','example.com','/offer?page=2','seo','Москва',1,40,9],
        ['2026-01-04','example.com','/offer?page=2','seo','Москва',0,35,9],
    ],'2026-01-03','2026-01-04')
    leads = tmp_path/'leads.csv'
    leads.write_text('date,url,region,source,leads\n2026-01-03,/service,Москва,yandex_organic,2\n',encoding='utf-8')
    growth(project,tmp_path/'growth',after,before,leads_path=leads)
    report = json.loads((tmp_path/'growth/growth.json').read_text(encoding='utf-8'))
    by_url = {row['url']:row for row in report['pages']}
    assert report['comparable']
    assert report['decisions'][0]['check'] == 'click_drop'
    assert by_url[SITE+'gone']['current'] is None
    assert by_url[SITE+'service']['current']['clicks'] == 5
    assert by_url[SITE+'service']['confirmed_leads'] == 2
    assert by_url[SITE+'gone']['confirmed_leads'] is None
    assert by_url[SITE+'offer?page=2']['current']['impressions'] == 75
    assert report['candidate_count'] == 2
