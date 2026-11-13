import json
import pytest
import seo_metrica as metrica
from seo_imports import performance_data,wordstat_rows


def test_missing_cwv_not_zero_and_tbt_not_inp():
    data=performance_data({'audits':{'total-blocking-time':{'numericValue':150}},'categories':{'performance':{'score':None}}})
    assert data['lab']['lcp_ms'] is None
    assert data['lab']['inp_ms'] is None
    assert data['lab']['performance_score'] is None
    assert data['lab']['tbt_ms']==150


def test_real_zero_cls_is_preserved():
    data=performance_data({'audits':{'cumulative-layout-shift':{'numericValue':0}}})
    assert data['lab']['cls']==0


def test_crux_and_psi_cls_units():
    crux=performance_data({'record':{'metrics':{'cumulative_layout_shift':{'percentiles':{'p75':'0.04'}},'interaction_to_next_paint':{'percentiles':{'p75':220}}}}})
    psi=performance_data({'loadingExperience':{'metrics':{'CUMULATIVE_LAYOUT_SHIFT_SCORE':{'percentile':4}}}})
    assert crux['field']['cls_p75']==psi['field']['cls_p75']==.04
    assert crux['field']['inp_ms_p75']==220
    assert crux['lab']['inp_ms'] is None


def test_wordstat_zero_blank_and_operators_are_distinct():
    result=wordstat_rows('Фраза;Число запросов\n[!коворкинг];0\nофис;\nзал;1 200\n','СПб','2026-09-01','2026-09-30','all','mixed')
    assert [r['volume'] for r in result['rows']]==[0,None,1200]
    assert result['rows'][0]['phrase']=='[!коворкинг]'


def test_seed_without_volume_is_not_wordstat():
    with pytest.raises(ValueError):wordstat_rows('Запрос;Кластер\nофис;услуга\n','СПб','2026-09-01','2026-09-30','all','broad')


def test_unavailable_text_not_coerced_to_zero():
    with pytest.raises(ValueError):wordstat_rows('phrase;volume\nx;нет данных\n','СПб','2026-09-01','2026-09-30','all','broad')


def test_metrica_suppression_coverage_not_users_sum():
    data={'query':{'metrics':['ym:s:visits','ym:s:users']},'totals':[100,80],
          'data':[{'metrics':[60,55]}],'contains_sensitive_data':True,'sampled':False,'sample_share':1}
    quality=metrica.report_quality(data)
    assert quality['visible_coverage_percent']==60
    assert quality['contains_sensitive_data']


def test_metrica_no_coverage_for_non_additive_users():
    data={'query':{'metrics':['ym:s:users']},'totals':[80],'data':[{'metrics':[60]}]}
    assert metrica.report_quality(data)['visible_coverage_percent'] is None


def test_dotenv_first_value_quotes_and_no_execution(tmp_path):
    env=tmp_path/'local.env';env.write_text('OTHER=unused\nTOKEN="first-value"\nTOKEN=second-value\n',encoding='utf-8')
    config={'access':{'metrica_token_source':{'kind':'dotenv','path':'local.env','variable':'TOKEN'}}}
    assert metrica.load_token(config,tmp_path/'project.json')=='first-value'


def test_metrica_refuses_mismatched_counter_before_export(tmp_path,monkeypatch):
    config=tmp_path/'project.json';config.write_text(json.dumps({'website':'https://example.com/','metrica_counter_id':'123'}))
    monkeypatch.setattr(metrica,'load_token',lambda *args: 'test-token')
    monkeypatch.setattr(metrica,'api_read',lambda *args: {'counter':{'id':123,'site':'other.example'}})
    with pytest.raises(ValueError,match='does not match'):
        metrica.export_metrica(config,tmp_path/'out','2026-01-01','2026-01-31')
    assert not (tmp_path/'out').exists()


def test_stat_pagination_incomplete_is_recorded(monkeypatch):
    responses=iter([{'query':{'metrics':['ym:s:visits']},'totals':[5],'total_rows':2,'data':[{'metrics':[5]}]},
                    {'collection_error':{'http_status':429}}])
    monkeypatch.setattr(metrica,'api_read',lambda *args: next(responses))
    data,_=metrica.reporting('not-real','123','2026-01-01','2026-01-31')
    assert data['pagination_error']['http_status']==429


def test_api_rejects_non_readonly_endpoint():
    with pytest.raises(ValueError):metrica.api_read('not-real','https://outside.example/')


def test_summary_does_not_sum_goals_or_hide_errors(tmp_path):
    folder=tmp_path/'raw';folder.mkdir()
    query={'ids':[123],'date1':'2026-01-01','date2':'2026-01-31','filters':"ym:s:isRobot=='No'",'metrics':['ym:s:visits','ym:s:users']}
    (folder/'human_totals.json').write_text(json.dumps({'query':query,'totals':[10,8],'data':[]}),encoding='utf-8')
    (folder/'broken.json').write_text(json.dumps({'collection_error':{'http_status':400}}),encoding='utf-8')
    result=metrica.summarize_metrica(folder,tmp_path/'summary')
    assert result['organic_including_maps'] is None
    assert any(x['collection_error'] for x in result['quality'])
    assert 'leads' not in result
