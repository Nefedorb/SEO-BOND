"""Normalize supplied Lighthouse/CrUX and Wordstat data without invented metrics."""
import csv
from datetime import date
import io
import json
import math
from pathlib import Path
import re
from seo_core import new_output, now, read_json, sha, write_json


def number(value):
    if isinstance(value,bool):return None
    try:
        result=float(value)
        return result if math.isfinite(result) and result>=0 else None
    except (ValueError,TypeError):return None


def performance_data(payload):
    lh=payload.get('lighthouseResult',payload if 'audits' in payload else {})
    audits=lh.get('audits',{})
    def audit(name):return number((audits.get(name) or {}).get('numericValue'))
    category=number(((lh.get('categories') or {}).get('performance') or {}).get('score'))
    # Lighthouse alone does not supply field INP. A missing audit stays null.
    lab={'lcp_ms':audit('largest-contentful-paint'),'cls':audit('cumulative-layout-shift'),
         'tbt_ms':audit('total-blocking-time'),'performance_score':category*100 if category is not None else None,
         'inp_ms':None,'source':'Lighthouse lab' if lh else None,
         'fetch_time':lh.get('fetchTime'),'final_url':lh.get('finalDisplayedUrl',lh.get('finalUrl')),
         'device':(lh.get('configSettings') or {}).get('formFactor')}
    record=payload.get('record',{})
    crux=record.get('metrics',{})
    psi=payload.get('loadingExperience',{}).get('metrics',{})
    def percentile(name,psi_name):
        if name in crux:
            return number((crux[name].get('percentiles') or {}).get('p75'))
        return number((psi.get(psi_name) or {}).get('percentile'))
    field={'lcp_ms_p75':percentile('largest_contentful_paint','LARGEST_CONTENTFUL_PAINT_MS'),
           'inp_ms_p75':percentile('interaction_to_next_paint','INTERACTION_TO_NEXT_PAINT')}
    cls=percentile('cumulative_layout_shift','CUMULATIVE_LAYOUT_SHIFT_SCORE')
    # CrUX API expresses CLS as a decimal, PSI loadingExperience as score*100.
    field['cls_p75']=cls if 'cumulative_layout_shift' in crux or cls is None else cls/100
    field.update(source='CrUX field' if crux or psi else None,
                 scope=record.get('key') or payload.get('loadingExperience',{}).get('id'),
                 collection_period=record.get('collectionPeriod'))
    return {'schema_version':'seo-yandex/1','kind':'performance_import','created_at':now(),'lab':lab,'field':field,
            'limits':['Missing values stay null. HTML heuristics are not Core Web Vitals.',
                      'Lighthouse is lab data; INP is taken only from supplied field data.',
                      'Field data may be URL-level or origin-level; preserve the supplied scope and collection period.']}


def import_performance(input_path,output):
    path=Path(input_path).resolve()
    result=performance_data(read_json(path))
    result['source_file']={'path':str(path),'sha256':sha(path.read_bytes())}
    if not result['lab']['source'] and not result['field']['source']:
        raise ValueError('File is not a recognized Lighthouse/PageSpeed/CrUX response.')
    out=new_output(output);write_json(out/'performance.json',result)
    lines=['# Скорость: реальные исходные измерения','','| Набор | LCP | INP | CLS |','| --- | --- | --- |']
    show=lambda v:'не измерено' if v is None else str(v)
    lines += [f"| Lighthouse lab | {show(result['lab']['lcp_ms'])} ms | не измерено | {show(result['lab']['cls'])} |",
              f"| CrUX field p75 | {show(result['field']['lcp_ms_p75'])} ms | {show(result['field']['inp_ms_p75'])} ms | {show(result['field']['cls_p75'])} |",
              '', 'Источник, дата, устройство и область field-данных сохранены в performance.json. TBT не выдаётся за INP.','']
    (out/'REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
    return result


def wordstat_rows(text,region,date1,date2,device,match_type,phrase_column=None,volume_column=None):
    if date.fromisoformat(date1)>date.fromisoformat(date2):raise ValueError('Invalid Wordstat date interval.')
    sample=text[:8192]
    try:dialect=csv.Sniffer().sniff(sample,delimiters=';,\t')
    except csv.Error:dialect=csv.excel
    reader=csv.DictReader(io.StringIO(text),dialect=dialect)
    headers=reader.fieldnames or []
    normalized={x.strip().lower():x for x in headers}
    phrase_column=phrase_column or next((normalized[x] for x in ('фраза','запрос','phrase','keyword') if x in normalized),None)
    volume_column=volume_column or next((normalized[x] for x in ('число запросов','количество запросов','частотность','volume','frequency','impressions') if x in normalized),None)
    type_column=normalized.get('result_type',normalized.get('type'))
    if phrase_column not in headers or volume_column not in headers:
        raise ValueError('CSV must include phrase and measured-volume columns; semantic seeds are not Wordstat measurements.')
    rows=[]
    for index,row in enumerate(reader,start=2):
        phrase=(row.get(phrase_column) or '').strip()
        if not phrase:continue
        raw=(row.get(volume_column) or '').strip()
        compact=re.sub(r'[\s\u00a0\u202f]','',raw)
        if raw and not compact.isdigit():
            raise ValueError(f'Invalid volume at CSV row {index}; unavailable text must not be converted to zero.')
        result_type=(row.get(type_column) or '').strip() if type_column else 'unspecified'
        if result_type not in ('top','assoc','unspecified'):
            raise ValueError('Wordstat result type must be top, assoc or unspecified.')
        rows.append({'phrase':phrase,'volume':int(compact) if compact else None,
                     'result_type':result_type,
                     'measurement_status':'measured' if compact else 'not_available',
                     'region':region,'date_from':date1,'date_to':date2,'device':device,'match_type':match_type})
    return {'schema_version':'seo-yandex/1','kind':'wordstat_import','created_at':now(),'rows':rows,
            'metadata_source':'Period/region/device/match type supplied by operator; verify against original export.',
            'limits':['No API request or purchase was made. Blank volumes are unavailable; numeric zero is a measured zero.',
                      'Broad, exact and operator-qualified phrases are not interchangeable; preserve original phrase spelling.']}


def import_wordstat(path,output,**metadata):
    path=Path(path).resolve()
    text=path.read_text(encoding='utf-8-sig')
    result=wordstat_rows(text,**metadata)
    result['source_file']={'path':str(path),'sha256':sha(path.read_bytes())}
    save_wordstat(result,output)
    return result


def save_wordstat(result,output):
    out=new_output(output);write_json(out/'wordstat.json',result)
    with (out/'wordstat.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        fields=['phrase','volume','measurement_status','result_type','region','date_from','date_to','device','match_type']
        writer=csv.DictWriter(stream,fieldnames=fields,delimiter=';',extrasaction='ignore');writer.writeheader()
        for row in result['rows']:
            writer.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v for k,v in row.items()})
