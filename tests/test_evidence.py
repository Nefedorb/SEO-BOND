import copy
import json
from pathlib import Path
import pytest

import seo_core as core


def page(url='https://example.com/',status=200,html=True):
    return {'requested_url':url,'url':url,'status':status,'html_available':html}


def snapshot(pages,items):
    return {'schema_version':core.SCHEMA_VERSION,'project':{'website':'https://example.com/'},
            'created_at':'2026-10-19','pages':pages,'resources':[],'findings':items}


def finding(check='canonical_http',url='https://example.com/'):
    return {'id':check+':'+core.url_key(url),'check':check,'url':url}


@pytest.mark.parametrize('after_pages',[[],[page(status=None)],[page(status=200,html=False)],[page(status=404)]])
def test_incomplete_recheck_does_not_resolve_html(after_pages):
    result=core.compare_snapshots(snapshot([page()],[finding()]),snapshot(after_pages,[]))
    assert result['counts']['resolved']==0
    assert result['counts']['not_rechecked']==1


def test_actual_html_correction_resolves_finding():
    result=core.compare_snapshots(snapshot([page()],[finding()]),snapshot([page()],[]))
    assert result['counts']['resolved']==1


def test_broken_link_target_not_checked_is_unknown():
    target='https://example.com/bad'
    item=finding('broken_link_'+core.url_key(target))
    current=page();current['links']=[{'href':target}]
    result=core.compare_snapshots(snapshot([current],[item]),snapshot([current],[]))
    assert result['counts']['not_rechecked']==1


def test_broken_link_removed_in_source_resolves():
    item=finding('broken_link_'+core.url_key('https://example.com/bad'))
    result=core.compare_snapshots(snapshot([page()],[item]),snapshot([page()],[]))
    assert result['counts']['resolved']==1


def test_other_domain_cannot_be_used_as_after_snapshot():
    after=snapshot([],[]);after['project']['website']='https://other.example/'
    with pytest.raises(ValueError):core.compare_snapshots(snapshot([],[]),after)


def test_cyrillic_url_keys_do_not_collide():
    assert len({core.url_key('https://example.com/'+p) for p in ('','офис','коворкинг')})==3


@pytest.mark.parametrize('url',['https://example.com/\\fake','https://example.com/"fake"','https://example.com/has space'])
def test_escaped_markup_not_a_normal_crawl_url(url):
    with pytest.raises(ValueError):core.clean_url(url)


def test_robots_groups_are_separate_and_training_is_independent():
    robots='User-agent: OAI-SearchBot\nAllow: /\n\nUser-agent: GPTBot\nDisallow: /\n'
    assert core.robots_allowed(robots,'https://example.com/','OAI-SearchBot')
    assert not core.robots_allowed(robots,'https://example.com/','GPTBot')


def test_empty_disallow_does_not_cancel_existing_rule():
    robots='User-agent: *\nDisallow: /private\nDisallow:\n'
    assert not core.robots_allowed(robots,'https://example.com/private')
    assert core.robots_allowed(robots,'https://example.com/service')


def test_robots_longest_allow_and_multiple_agents():
    robots='User-agent: a\nUser-agent: b\nDisallow: /x\nAllow: /x/open\n'
    assert not core.robots_allowed(robots,'https://example.com/x','b')
    assert core.robots_allowed(robots,'https://example.com/x/open','a')


def test_xml_entity_rejected():
    with pytest.raises(Exception):
        core.xml_urls(b'<!DOCTYPE x [<!ENTITY a SYSTEM "file:///private">]><urlset><loc>&a;</loc></urlset>')


def test_cp1251_and_missing_lang_preserved():
    body='<html><head><title>Аренда офиса</title></head><body><h1>Офисы</h1></body></html>'.encode('cp1251')
    data=core.extract_page({**page(),'content_type':'text/html; charset=windows-1251'},body)
    assert data['title']=='Аренда офиса'
    assert data['html_lang'] is None


def test_inert_tilda_textarea_does_not_create_fake_links_or_headings():
    html='<html><head><title>Офис</title></head><body><h1>Офис</h1><a href="/real">Услуга</a><textarea><a href="/fake">fake</a><h1>Fake heading</h1></textarea></body></html>'
    data=core.extract_page({**page(),'content_type':'text/html; charset=utf-8'},html.encode())
    assert data['h1']==['Офис']
    assert [x['href'] for x in data['links']]==['https://example.com/real']


def test_permanent_redirect_not_reported_as_missing_page():
    old=page('https://example.com/old',301,False);old['location']='https://example.com/service'
    result=core.findings([old],[],'https://example.com/')
    assert result==[]


def test_https_www_duplicate_detected_without_html():
    record=page('https://www.example.com/',200,False)
    result=core.findings([record],[],'https://example.com/')
    assert any(x['check']=='www_mirror_200' for x in result)


def test_redirect_final_error_not_silently_accepted():
    old=page('https://example.com/old',301,False);old['final_status']=404
    result=core.findings([old],[],'https://example.com/')
    assert any(x['check']=='redirect_target_error' for x in result)


def test_extraction_preserves_http_chain_and_final_status():
    record={**page(status=301),'final_status':200,'chain':[{'status':301},{'status':200}]}
    result=core.extract_page(record,None)
    assert result['final_status']==200
    assert len(result['chain'])==2


def test_manifest_body_cannot_escape_directory(tmp_path):
    project=tmp_path/'project.json';project.write_text(json.dumps({'website':'https://example.com/'}))
    data=tmp_path/'input';data.mkdir()
    (tmp_path/'outside.html').write_text('x')
    manifest=data/'manifest.json';manifest.write_text(json.dumps({'rows':[{'url':'https://example.com/','status':200,'body_file':'../outside.html'}]}))
    with pytest.raises(ValueError,match='escapes'):core.snapshot_offline(project,manifest,tmp_path/'output')


def test_output_is_immutable(tmp_path):
    (tmp_path/'existing').write_text('original')
    with pytest.raises(ValueError):core.new_output(tmp_path)
    assert (tmp_path/'existing').read_text()=='original'


def test_public_fetch_stops_before_external_redirect(monkeypatch):
    calls=[]
    class Response:
        status_code=301
        headers={'Location':'https://outside.example/path','Content-Type':'text/html'}
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def iter_content(self,size):return iter([b'redirect'])
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,url,**kwargs):calls.append(url);return Response()
    monkeypatch.setattr(core,'validate_url_strict',lambda x: (x,'8.8.8.8'))
    monkeypatch.setattr(core,'safe_requests_session',lambda x: Session())
    result,body=core.PublicFetcher({'example.com'}).get('https://example.com/')
    assert calls==['https://example.com/']
    assert result['error']=='redirect_outside_allowed_hosts'


def test_proxy_transport_still_refuses_nonpublic_target(monkeypatch):
    monkeypatch.setattr(core,'validate_url_strict',lambda x:(x,'127.0.0.1'))
    monkeypatch.setattr(core.requests,'Session',lambda:pytest.fail('No connection to a non-public target'))
    result,_=core.PublicFetcher({'example.com'},transport='environment_proxy').get('https://example.com/')
    assert result['status'] is None


def test_proxy_transport_checks_redirect_scope(monkeypatch):
    calls=[]
    class Response:
        status_code=301
        headers={'Location':'http://127.0.0.1/private','Content-Type':'text/html'}
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def iter_content(self,size):return iter([b'redirect'])
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,url,**kwargs):calls.append(url);return Response()
    monkeypatch.setattr(core,'validate_url_strict',lambda x:(x,'8.8.8.8'))
    monkeypatch.setattr(core.requests.utils,'get_environ_proxies',lambda x:{'https':'http://127.0.0.1:1234'})
    monkeypatch.setattr(core.requests,'Session',lambda:Session())
    result,_=core.PublicFetcher({'example.com'},transport='environment_proxy').get('https://example.com/')
    assert result['error']=='redirect_outside_allowed_hosts'
    assert calls==['https://example.com/']


def test_noindex_is_not_treated_as_all_pages_should_index():
    # Purposeful utility pages must remain a contextual review, not unconditional removal.
    html=b'<html lang="en"><head><title>Thanks</title><meta name="robots" content="noindex"></head><body><h1>Thanks</h1></body></html>'
    data=core.extract_page({**page(),'content_type':'text/html'},html)
    assert data['meta_robots']=='noindex'
    assert not any(x['check']=='remove_noindex' for x in core.findings([data],[],'https://example.com/'))
