"""Compare saved Metrica summaries without network calls or inferred causality."""
from datetime import date
import math
from pathlib import Path
from urllib.parse import urlsplit

from seo_core import new_output, now, read_json, sha, write_json


def compare_metrica(before_path,after_path,output):
    before,after=read_json(before_path),read_json(after_path)
    if any(not isinstance(x,dict) or x.get('kind')!='metrica_summary' for x in (before,after)):
        raise ValueError('Use two saved metrica-summary.json files.')
    def host(value):
        value=str(value or '')
        return (urlsplit(value if '://' in value else 'https://'+value).hostname or '').lower().removeprefix('www.')
    if not before.get('counter_id') or str(before['counter_id'])!=str(after.get('counter_id')):
        raise ValueError('Metrica comparison requires the same known counter.')
    if not host(before.get('site')) or host(before['site'])!=host(after.get('site')):
        raise ValueError('Metrica comparison requires the same known website.')
    if not before.get('timezone') or before['timezone']!=after.get('timezone'):
        raise ValueError('Matching known timezones are required; regenerate summaries from saved exports.')
    warnings=[]
    segments={}
    for name in ('human','organic_including_maps'):
        a,b=before.get(name),after.get(name)
        if not a or not b:
            segments[name]={'status':'unavailable','metrics':[]}
            warnings.append(name+': baseline unavailable in one or both periods.')
            continue
        for key in ('filters','attribution'):
            if a.get(key) is None or a[key]!=b.get(key):
                raise ValueError('Metrica comparison requires matching known filters and attribution.')
        days=[]
        for baseline in (a,b):
            try:
                start,end=date.fromisoformat(baseline['date_from']),date.fromisoformat(baseline['date_to'])
            except (ValueError,TypeError,KeyError):
                raise ValueError('Comparison requires valid ISO dates in both baselines.') from None
            if start>end or end>=date.today():raise ValueError('Comparison requires closed periods ending before today.')
            days.append((end-start).days+1)
            q=baseline.get('quality') or {}
            if q.get('sampled') is not False or q.get('sample_share')!=1:
                warnings.append(name+': sampling is present or not documented.')
            if q.get('contains_sensitive_data') or q.get('collection_error') or q.get('pagination_error'):
                warnings.append(name+': source has privacy restrictions or collection errors.')
        if days[0]!=days[1]:warnings.append(name+': different period lengths; use visits per day.')
        metrics=[]
        for metric in sorted(set(a.get('values',{}))|set(b.get('values',{}))):
            av,bv=a['values'].get(metric),b['values'].get(metric)
            if any(v is not None and (not isinstance(v,(int,float)) or isinstance(v,bool) or not math.isfinite(v)) for v in (av,bv)):
                raise ValueError('Metrica metric values must be finite numbers or null.')
            numeric=all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) for v in (av,bv))
            row={'metric':metric,'before':av,'after':bv,'delta':bv-av if numeric else None,
                 'delta_percent':100*(bv-av)/av if numeric and av!=0 else None,
                 'status':'compared' if numeric else 'unavailable'}
            if metric in ('ym:s:visits','ym:pv:pageviews'):
                row.update(before_per_day=av/days[0] if numeric else None,after_per_day=bv/days[1] if numeric else None)
            metrics.append(row)
        segments[name]={'status':'compared','before_period':[a['date_from'],a['date_to']],
            'after_period':[b['date_from'],b['date_to']],'days':days,'metrics':metrics,
            'before_quality':a.get('quality'),'after_quality':b.get('quality')}
    if not any(x['status']=='compared' for x in segments.values()):
        raise ValueError('No common available baseline to compare.')
    if any(x.get('execution_status')=='partial' for x in (before,after)):
        warnings.append('At least one export is partial; inspect its manifest and missing reports.')
    result={'schema_version':'seo-yandex/metrica-comparison/1','kind':'metrica_comparison','created_at':now(),
        'counter_id':before['counter_id'],'site':before['site'],'timezone':before['timezone'],
        'segments':segments,'warnings':list(dict.fromkeys(warnings)),
        'sources':[{'path':str(p.resolve()),'sha256':sha(p.read_bytes())} for p in map(Path,(before_path,after_path))],
        'limitations':['Period differences do not establish the cause of SEO changes.',
                        'Users are unique within each period, not additive daily users.',
                        'Zero baseline has no defined percentage change; missing values are not zeros.']}
    out=new_output(output);write_json(out/'metrica-comparison.json',result)
    lines=['# Сравнение периодов Метрики','',f"Счётчик: {result['counter_id']}; часовой пояс: {result['timezone']}.",'']
    show=lambda value:'не определено' if value is None else str(round(value,3))
    for name,segment in segments.items():
        lines+=['## '+name,'']
        if segment['status']=='unavailable':lines+=['Нет сопоставимых данных.',''];continue
        lines += [f"Периоды: {segment['before_period']} → {segment['after_period']}; дней: {segment['days']}.",'',
            '| Метрика | До | После | Изменение | Изменение, % | До / день | После / день |',
            '| --- | --- | --- | --- | --- | --- | --- |']
        for row in segment['metrics']:
            lines.append('| '+row['metric']+' | '+' | '.join(show(row.get(k)) for k in
                ('before','after','delta','delta_percent','before_per_day','after_per_day'))+' |')
    lines+=['','## Ограничения','']+['- '+w for w in result['warnings']]+[
        '', 'Разница периодов не доказывает эффект SEO. Нулевая база не имеет определённого процента изменения.','']
    (out/'REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
    return result
