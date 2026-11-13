"""Offline adapter for existing SEO Content Lab Wordstat exports; no credentials."""
from datetime import datetime
from pathlib import Path


def existing_client():
    # Source and installed skill have different depths. Inspect file presence only.
    for parent in Path(__file__).resolve().parents:
        lab=parent/'seo-content-lab'
        client=lab/'scripts/wordstat.py'
        research=lab/'scripts/yandex_research.py'
        if client.is_file() and research.is_file():
            return {'client_files_present':True,'client':str(client),'budgeted_research_client':str(research),
                'documentation':str(lab/'integrations/wordstat-client.md'),'account_access':'not_checked',
                'credentials_read':False,'network_called':False}
    return {'client_files_present':False,'account_access':'not_checked','credentials_read':False,'network_called':False}


def measured_count(value):
    if value is None:return None
    if isinstance(value,bool) or not (isinstance(value,int) or isinstance(value,str) and value.isascii() and value.isdigit()):
        raise ValueError('Wordstat counts must be non-negative integer values or null.')
    value=int(value)
    if value<0:raise ValueError('Wordstat counts must be non-negative integer values or null.')
    return value


def import_snapshot(directory,output):
    from seo_core import now, read_json, sha
    from seo_imports import save_wordstat
    directory=Path(directory).resolve()
    response_path,metadata_path=directory/'response.json',directory/'metadata.json'
    response,metadata=read_json(response_path),read_json(metadata_path)
    if not isinstance(metadata,dict):raise ValueError('Wordstat metadata must be an object.')
    if metadata.get('method') not in ('topRequests','wordstat/topRequests') or metadata.get('status')!='success':
        raise ValueError('A successful saved Wordstat GetTop response and metadata are required.')
    if not isinstance(response,dict) or any(k in response for k in ('error','code','collection_error')):
        raise ValueError('Saved Wordstat response is an error, not measured demand.')
    if 'results' not in response and 'totalCount' not in response:
        raise ValueError('Saved Wordstat response has neither phrase results nor total count.')
    captured=metadata.get('source_cache_created_at') if metadata.get('cached') else metadata.get('created_at')
    try:
        dated=datetime.fromisoformat(captured.replace('Z','+00:00'))
    except (ValueError,TypeError,AttributeError):
        raise ValueError('Wordstat source collection time with timezone is required.') from None
    if dated.tzinfo is None:
        raise ValueError('Wordstat source collection time with timezone is required.')
    parameters=metadata.get('parameters') or {}
    if not isinstance(parameters,dict):raise ValueError('Wordstat source parameters must be an object.')
    rows=[]
    for key,kind in (('results','top'),('associations','assoc')):
        values=response.get(key,[])
        if not isinstance(values,list):raise ValueError('Wordstat phrase results must be arrays.')
        for item in values:
            if not isinstance(item,dict) or not isinstance(item.get('phrase'),str) or not item['phrase'].strip():
                raise ValueError('Wordstat result phrase is missing or invalid.')
            count=measured_count(item.get('count'))
            rows.append({'phrase':item['phrase'],'volume':count,'result_type':kind,
                'measurement_status':'measured' if count is not None else 'not_available',
                'region':parameters.get('regions'),'device':parameters.get('devices'),
                'date_from':None,'date_to':None,'match_type':'source_query_operators'})
    result={'schema_version':'seo-yandex/1','kind':'wordstat_snapshot_import','created_at':now(),
        'source_collected_at':captured,'parameters':parameters,'rows':rows,
        'total_count':measured_count(response.get('totalCount')),
        'period_definition':'last_30_days_as_defined_by_API','actual_data_dates_verified':False,
        'source_metadata':metadata,
        'sources':[{'path':str(p),'sha256':sha(p.read_bytes())} for p in (response_path,metadata_path)],
        'limits':['No network request or purchase was made; existing client and budget ledger are unchanged.',
            'Collection time is not proof of data freshness; actual data dates remain unverified.',
            'Top phrases and associations are separate; overlapping frequencies must not be summed.',
            'Missing counts stay null; totalCount without phrase results does not mean zero demand.']}
    save_wordstat(result,output)
    return result
