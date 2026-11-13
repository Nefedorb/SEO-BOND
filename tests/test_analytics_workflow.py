import csv
from copy import deepcopy
import json

import pytest
import seo_metrica as metrica
from seo_compare import compare_metrica
from seo_core import write_json
from seo_imports import import_wordstat
from seo_wordstat import import_snapshot, measured_count


def fake_export(tmp_path,monkeypatch,failure=None,status=429,selected=None,breakdown='source'):
    config=tmp_path/'project.json'
    write_json(config,{'website':'https://example.com/','metrica_counter_id':123})
    monkeypatch.setattr(metrica,'load_token',lambda *args:'synthetic')
    calls=[]
    def read(token,path,params=None):
        calls.append((path,deepcopy(params)))
        if path.endswith('/goals'):
            return {'collection_error':{'http_status':status}} if failure=='goals' else {
                'goals':[{'id':i,'name':'Goal '+str(i),'type':'action'} for i in range(1,9)]}
        if path.startswith('/management/'):
            return {'counter':{'id':123,'site':'example.com','time_zone_name':'Europe/Moscow'}}
        if failure=='pagination' and params['offset']==2:return {'collection_error':{'http_status':status}}
        if failure=='goal_totals' and 'goal' in params['metrics']:return {'collection_error':{'http_status':status}}
        metrics=params['metrics'].split(',')
        values=[10 if m=='ym:s:visits' else 0 for m in metrics]
        return {'query':{'ids':[123],'metrics':metrics,'date1':params['date1'],'date2':params['date2'],
            'filters':params.get('filters'),'attribution':'last','dimensions':params.get('dimensions','')},
            'totals':values,'data':[{'dimensions':[{'id':'organic','name':'Search'}],'metrics':values}],
            'total_rows':2 if failure=='pagination' else 1,'sampled':False,'sample_share':1}
    monkeypatch.setattr(metrica,'api_read',read)
    result=metrica.export_metrica(config,tmp_path/'export','2026-09-01','2026-09-30',selected,breakdown)
    return result,calls,json.loads((tmp_path/'export/manifest.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('status',[401,403,429])
@pytest.mark.parametrize('failure,expected_stats',[('goals',0),('pagination',2),('goal_totals',11)])
def test_export_does_not_continue_after_fatal_response(tmp_path,monkeypatch,status,failure,expected_stats):
    result,calls,manifest=fake_export(tmp_path,monkeypatch,failure,status)
    assert len([c for c in calls if c[0].startswith('/stat/')])==expected_stats
    assert manifest['stopped_early'] and manifest['stop_reason']['http_status']==status
    assert result['execution_status']=='partial'
    assert (tmp_path/'export/summary/REPORT.md').is_file()
    if failure=='goals':assert result['human'] is None


def test_selected_goal_batches_keep_zero_sources_without_adding_sessions(tmp_path,monkeypatch):
    result,calls,manifest=fake_export(tmp_path,monkeypatch,selected=list(range(1,9)))
    parts=result['goal_breakdowns']
    assert len(parts)==2 and len([r for p in parts for r in p['rows']])==8
    assert {r['goal_id'] for p in parts for r in p['rows']}==set(map(str,range(1,9)))
    assert all(r['sessions']==10 and r['goal_visits']==r['goal_reaches']==r['conversion_percent']==0 for p in parts for r in p['rows'])
    assert all(len(c[1]['metrics'].split(','))<=20 for c in calls if c[1])
    assert result['execution_status']=='complete'
    assert manifest['selected_goal_ids']==list(map(str,range(1,9)))
    assert (tmp_path/'export/summary/goal-breakdowns.csv').is_file()


def test_unverified_selected_goal_stops_before_statistics(tmp_path,monkeypatch):
    with pytest.raises(ValueError,match='Selected goals'):
        fake_export(tmp_path,monkeypatch,selected=[999])
    assert not (tmp_path/'export/human_totals.json').exists()


@pytest.mark.parametrize('kind,dimension',[('landing','ym:s:startURLPath'),('month','ym:s:datePeriodmonth')])
def test_selected_goals_use_requested_dimension(tmp_path,monkeypatch,kind,dimension):
    result,calls,manifest=fake_export(tmp_path,monkeypatch,selected=[1],breakdown=kind)
    assert result['goal_breakdowns'][0]['file']=='selected_goals_'+kind+'_1.json'
    assert calls[-1][1]['dimensions']==dimension
    assert manifest['goal_breakdown']==kind


def summaries(tmp_path):
    a={'kind':'metrica_summary','counter_id':123,'site':'example.com','timezone':'Europe/Moscow',
        'human':{'date_from':'2026-09-01','date_to':'2026-09-30','attribution':'last','filters':'robot-filter',
            'values':{'ym:s:visits':0,'ym:s:users':8},'quality':{'sampled':False,'sample_share':1}},
        'organic_including_maps':None}
    b=deepcopy(a)
    b['human'].update(date_from='2026-10-01',date_to='2026-10-15',values={'ym:s:visits':30,'ym:s:users':10})
    return a,b


def compare_files(tmp_path,a,b):
    write_json(tmp_path/'before.json',a);write_json(tmp_path/'after.json',b)
    return compare_metrica(tmp_path/'before.json',tmp_path/'after.json',tmp_path/'comparison')


def test_comparison_zero_base_unequal_days_and_unavailable_segment(tmp_path):
    a,b=summaries(tmp_path)
    result=compare_files(tmp_path,a,b)
    rows={r['metric']:r for r in result['segments']['human']['metrics']}
    assert rows['ym:s:visits']['delta']==30 and rows['ym:s:visits']['delta_percent'] is None
    assert rows['ym:s:visits']['before_per_day']==0 and rows['ym:s:visits']['after_per_day']==2
    assert 'before_per_day' not in rows['ym:s:users']
    assert result['segments']['organic_including_maps']['status']=='unavailable'
    assert any('different period lengths' in w for w in result['warnings'])


@pytest.mark.parametrize('field,value',[('counter_id',999),('site','other.example'),('timezone',None),('timezone','UTC')])
def test_comparison_refuses_different_or_unknown_context(tmp_path,field,value):
    a,b=summaries(tmp_path);b[field]=value
    with pytest.raises(ValueError):compare_files(tmp_path,a,b)
    assert not (tmp_path/'comparison').exists()


@pytest.mark.parametrize('field,value',[('attribution','first'),('filters','different')])
def test_comparison_refuses_changed_measurement(tmp_path,field,value):
    a,b=summaries(tmp_path);b['human'][field]=value
    with pytest.raises(ValueError):compare_files(tmp_path,a,b)


def test_comparison_preserves_missing_metrics_and_quality_limits(tmp_path):
    a,b=summaries(tmp_path)
    b['execution_status']='partial';b['human']['quality']['contains_sensitive_data']=True
    b['human']['values']['ym:s:visits']=None
    result=compare_files(tmp_path,a,b)
    row=next(r for r in result['segments']['human']['metrics'] if r['metric']=='ym:s:visits')
    assert row['delta'] is None and row['after_per_day'] is None
    assert any('partial' in w for w in result['warnings'])
    assert any('privacy' in w for w in result['warnings'])


def snapshot(tmp_path,response,cached=False):
    source=tmp_path/'source';source.mkdir()
    write_json(source/'response.json',response)
    write_json(source/'metadata.json',{'method':'wordstat/topRequests','status':'success','cached':cached,
        'created_at':'2026-11-12T10:00:00+00:00','source_cache_created_at':'2026-11-11T10:00:00+00:00',
        'parameters':{'phrase':'"!коворкинг"','regions':['2'],'devices':['DEVICE_PHONE']}})
    return source


def test_wordstat_snapshot_preserves_associations_unknown_counts_and_cache_age(tmp_path):
    source=snapshot(tmp_path,{'totalCount':'100','results':[{'phrase':'"!коворкинг"','count':'0'}],
        'associations':[{'phrase':'офис','count':None}]},cached=True)
    result=import_snapshot(source,tmp_path/'out')
    assert [r['volume'] for r in result['rows']]==[0,None]
    assert [r['result_type'] for r in result['rows']]==['top','assoc']
    assert result['rows'][0]['phrase']=='"!коворкинг"'
    assert result['source_collected_at']=='2026-11-11T10:00:00+00:00'
    assert result['total_count']==100 and result['actual_data_dates_verified'] is False
    assert result['rows'][0]['date_from'] is None
    assert result['parameters']['regions']==['2']


def test_total_only_response_is_not_zero_demand(tmp_path):
    source=snapshot(tmp_path,{'totalCount':'75'})
    result=import_snapshot(source,tmp_path/'out')
    assert result['total_count']==75 and result['rows']==[]


@pytest.mark.parametrize('value',[True,-1,1.5,'unknown','-1'])
def test_wordstat_invalid_count_is_not_zero(value):
    with pytest.raises(ValueError):measured_count(value)


def test_snapshot_rejects_failed_attempt_without_output(tmp_path):
    source=snapshot(tmp_path,{'error':'failed'})
    with pytest.raises(ValueError):import_snapshot(source,tmp_path/'out')
    assert not (tmp_path/'out').exists()


def test_upstream_csv_preserves_types_and_existing_client_csv_still_works(tmp_path):
    path=tmp_path/'upstream.csv';path.write_text('n;phrase;impressions;type\n1;офис;0;top\n1;зал;;assoc\n',encoding='utf-8')
    metadata={'region':'СПб','date1':'2026-09-01','date2':'2026-09-30','device':'tablet','match_type':'mixed'}
    result=import_wordstat(path,tmp_path/'upstream-out',**metadata)
    assert [(r['volume'],r['result_type']) for r in result['rows']]==[(0,'top'),(None,'assoc')]
    with (tmp_path/'upstream-out/wordstat.csv').open(encoding='utf-8-sig') as stream:
        assert [r['result_type'] for r in csv.DictReader(stream,delimiter=';')]==['top','assoc']
    path.write_text('phrase,frequency\nофис,200\n',encoding='utf-8')
    assert import_wordstat(path,tmp_path/'existing-out',**metadata)['rows'][0]['volume']==200


def test_offline_cli_commands_and_partial_exit_status(tmp_path,monkeypatch,capsys):
    from seo import main
    source=snapshot(tmp_path,{'totalCount':'75','results':[{'phrase':'зал','count':'75'}]})
    assert main(['wordstat-snapshot','--input-directory',str(source),'--output',str(tmp_path/'snapshot-out')])==0
    assert json.loads(capsys.readouterr().out)['rows']==1
    a,b=summaries(tmp_path)
    write_json(tmp_path/'a.json',a);write_json(tmp_path/'b.json',b)
    assert main(['metrica-compare','--before',str(tmp_path/'a.json'),'--after',str(tmp_path/'b.json'),'--output',str(tmp_path/'compare-out')])==0
    assert json.loads(capsys.readouterr().out)['counter_id']==123
    export_dir=tmp_path/'fixture';export_dir.mkdir()
    partial,_,_=fake_export(export_dir,monkeypatch,'goals')
    assert partial['execution_status']=='partial'
    assert main(['metrica-summary','--input-directory',str(export_dir/'export'),'--output',str(tmp_path/'partial-out')])==2
    assert json.loads(capsys.readouterr().out)['execution_status']=='partial'


def test_client_discovery_works_from_installed_layout_without_reading_secrets(tmp_path,monkeypatch):
    import seo_wordstat
    lab=tmp_path/'seo-content-lab/scripts';lab.mkdir(parents=True)
    (lab/'wordstat.py').touch();(lab/'yandex_research.py').touch()
    monkeypatch.setattr(seo_wordstat,'__file__',str(tmp_path/'.agents/skills/seo-yandex/scripts/seo_wordstat.py'))
    result=seo_wordstat.existing_client()
    assert result['client_files_present'] and result['credentials_read'] is False
    assert result['account_access']=='not_checked' and result['network_called'] is False
