"""Codex SEO for Yandex: evidence-first audits, trust, claims and expert knowledge."""
import argparse
from importlib import metadata
import json
from pathlib import Path
import sys

SCHEMA_VERSION = 'seo-yandex/1'
TOOL_VERSION = '0.4.0'


def doctor():
    from seo_wordstat import existing_client
    wordstat_client=existing_client()
    packages={}
    for name in ('beautifulsoup4','requests','defusedxml'):
        try:packages[name]=metadata.version(name)
        except metadata.PackageNotFoundError:packages[name]=None
    return {'tool':'seo-yandex','version':TOOL_VERSION,'schema_version':SCHEMA_VERSION,'python':sys.version.split()[0],
            'dependencies':packages,'core_ready':all(packages.values()),'capability_scope':'This CLI only; external integrations listed separately.',
            'integrations':{'wordstat':wordstat_client},
            'capabilities':{'offline_audit':True,'public_readonly_audit':True,'snapshot_diff':True,
                            'lighthouse_crux_import':True,'metrica_aggregate_import':True,
                            'metrica_readonly_export':'requires configured project credential',
                            'metrica_period_comparison':True,'metrica_selected_goal_breakdown':True,
                            'wordstat_csv_import':True,'wordstat_snapshot_import':True,
                            'wordstat_paid_api':False,'wordstat_external_client':wordstat_client['client_files_present'],'webmaster_api':False,
                            'trust_evidence_review':True,'claims_candidate_inventory':True,
                            'reputation_review_import':True,'automatic_reputation_search':False,
                            'expert_interview_notes':True,'eeat_ranking_score':False,
                            'live_site_writes':False,'metrica_settings_writes':False,
                            'yandex_index_directives':True,'webmaster_visibility_import':True,'growth_review':True,
                            'browser_rendering':'use available browser tools; not provided by this CLI'}}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    commands.add_parser('doctor',help='Read runtime capabilities; no install and no credentials displayed.')
    audit=commands.add_parser('audit',help='Read public pages or a saved manifest; write a new snapshot.')
    audit.add_argument('--project',required=True)
    audit.add_argument('--input-manifest',help='Offline mode: manifest rows with url/status/body_file.')
    audit.add_argument('--output',required=True)
    audit.add_argument('--max-pages',type=int,default=25)
    audit.add_argument('--url',help='Single-page live mode. No automatic publication.')
    diff=commands.add_parser('diff',help='Compare same-site technical snapshots with coverage-aware resolution.')
    diff.add_argument('--before',required=True);diff.add_argument('--after',required=True);diff.add_argument('--output',required=True)
    perf=commands.add_parser('performance',help='Import actual Lighthouse/PageSpeed/CrUX JSON.')
    perf.add_argument('--input',required=True);perf.add_argument('--output',required=True)
    summary=commands.add_parser('metrica-summary',help='Summarize a local aggregate export without account access.')
    summary.add_argument('--input-directory',required=True);summary.add_argument('--output',required=True)
    comparison=commands.add_parser('metrica-compare',help='Compare saved summaries for the same counter and measurement context; no network.')
    comparison.add_argument('--before',required=True);comparison.add_argument('--after',required=True);comparison.add_argument('--output',required=True)
    export=commands.add_parser('metrica-export',help='Read fixed official API endpoints for one verified counter.')
    export.add_argument('--project',required=True);export.add_argument('--date-from',required=True);export.add_argument('--date-to',required=True);export.add_argument('--output',required=True)
    export.add_argument('--goal-ids',nargs='+',type=int,help='Verified goal IDs for an additional breakdown; does not change account goals.')
    export.add_argument('--goal-breakdown',choices=['source','landing','month'],default='source')
    export.add_argument('--goal-scope',choices=['human','organic','yandex'],default='human')
    visibility=commands.add_parser('visibility',help='Import an extended Yandex Webmaster URL/query CSV offline.')
    for flag in ('project','input','output','date-from','date-to','region'):
        visibility.add_argument('--'+flag,required=True)
    growth=commands.add_parser('growth',help='Compare local visibility and technical evidence for target URLs.')
    growth.add_argument('--project',required=True)
    growth.add_argument('--output',required=True)
    for flag in ('current','before','audit','index','leads'):
        growth.add_argument('--'+flag)
    snapshot=commands.add_parser('wordstat-snapshot',help='Import response.json and metadata.json from existing Wordstat client; no API calls.')
    snapshot.add_argument('--input-directory',required=True);snapshot.add_argument('--output',required=True)
    wordstat=commands.add_parser('wordstat-import',help='Import measured CSV with explicit region/period/device metadata.')
    wordstat.add_argument('--input',required=True);wordstat.add_argument('--output',required=True)
    wordstat.add_argument('--region',required=True);wordstat.add_argument('--date-from',required=True);wordstat.add_argument('--date-to',required=True)
    wordstat.add_argument('--device',required=True,choices=['all','desktop','mobile','phone','tablet'])
    wordstat.add_argument('--match-type',required=True,choices=['broad','exact','operators','mixed'])
    wordstat.add_argument('--phrase-column');wordstat.add_argument('--volume-column')
    trust=commands.add_parser('trust-audit',help='Review saved HTML, claims and supplied reputation evidence; no score or network.')
    trust.add_argument('--snapshot',required=True);trust.add_argument('--output',required=True)
    trust.add_argument('--profile',required=True,choices=['local-service','ecommerce','publisher','recruitment','general'])
    trust.add_argument('--market',required=True,help='Declared audience/market, e.g. ru-SPb.')
    trust.add_argument('--focus',choices=['all','page','reputation','claims'],default='all')
    trust.add_argument('--review',help='Completed review-template.json from the exact snapshot and context.')
    trust.add_argument('--max-claims',type=int,default=100)
    interview=commands.add_parser('expert-interview',help='Prepare questions or preserve supplied answers as unverified knowledge.')
    interview.add_argument('--output',required=True);interview.add_argument('--topic',required=True)
    interview.add_argument('--profile',required=True,choices=['local-service','ecommerce','publisher','recruitment','general'])
    interview.add_argument('--input',help='Completed answers-template.json; no fabricated answers or automatic publication.')
    args=parser.parse_args(argv)
    if args.command=='doctor':
        print(json.dumps(doctor(),ensure_ascii=False,indent=2));return 0
    try:
        from seo_core import compare_snapshots, new_output, read_json, snapshot_live, snapshot_offline, write_json
        from seo_imports import import_performance, import_wordstat
        from seo_metrica import export_metrica, summarize_metrica
        if args.command=='audit':
            if args.input_manifest:
                if args.url:raise ValueError('Choose saved-manifest mode or single-page live mode, not both.')
                data=snapshot_offline(args.project,args.input_manifest,args.output)
            else:data=snapshot_live(args.project,args.output,args.max_pages,args.url)
            result={'output':str(Path(args.output).resolve()),'kind':data['kind'],'mode':data['mode'],
                    'pages':len(data['pages']),'findings':len(data['findings']),'source':data['source'],
                    'execution_status':data['execution_status']}
        elif args.command=='diff':
            result=compare_snapshots(read_json(args.before),read_json(args.after))
            out=new_output(args.output);write_json(out/'diff.json',result)
            lines=['# Сравнение технических изменений','',f"Сайт: {result['website']}",'']
            labels={'new':'Новые','persistent':'Остались','resolved':'Ранее найденное больше не наблюдается','not_rechecked':'Не перепроверено / недостаточно данных'}
            for key,items in result['findings'].items():
                lines+=['## '+labels[key]+' ('+str(len(items))+')','']
                lines += [f"- {x['check']}: {x['url']} - {x['observation']}" for x in items]
            lines+=['',result['limitation'],'']
            (out/'REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
            result={'output':str(out),'counts':result['counts']}
        elif args.command=='performance':
            data=import_performance(args.input,args.output);result={'output':str(Path(args.output).resolve()),'lab':data['lab'],'field':data['field']}
        elif args.command=='metrica-summary':
            data=summarize_metrica(args.input_directory,args.output)
            result={'output':str(Path(args.output).resolve()),'counter_id':data['counter_id'],'goals':len(data['goals']),
                    'human':data['human'],'organic_including_maps':data['organic_including_maps'],
                    'execution_status':data['execution_status']}
        elif args.command=='metrica-export':
            data=export_metrica(args.project,args.output,args.date_from,args.date_to,args.goal_ids,args.goal_breakdown,args.goal_scope)
            result={'output':str(Path(args.output).resolve()),'counter_id':data['counter_id'],
                    'human':data['human'],'organic_including_maps':data['organic_including_maps'],
                    'execution_status':data['execution_status'],'stop_reason':data['stop_reason']}
        elif args.command=='visibility':
            from seo_visibility import import_visibility
            result=import_visibility(args.project,args.input,args.output,args.date_from,args.date_to,args.region)
        elif args.command=='growth':
            from seo_visibility import growth
            result=growth(args.project,args.output,args.current,args.before,args.audit,args.index,args.leads)
        elif args.command=='metrica-compare':
            from seo_compare import compare_metrica
            data=compare_metrica(args.before,args.after,args.output)
            result={'output':str(Path(args.output).resolve()),'counter_id':data['counter_id'],'warnings':data['warnings']}
        elif args.command=='wordstat-snapshot':
            from seo_wordstat import import_snapshot
            data=import_snapshot(args.input_directory,args.output)
            result={'output':str(Path(args.output).resolve()),'rows':len(data['rows']),
                    'total_count':data['total_count'],'actual_data_dates_verified':False}
        elif args.command=='trust-audit':
            from seo_trust import trust_audit
            data=trust_audit(args.snapshot,args.output,args.profile,args.market,args.focus,args.review,args.max_claims)
            result={'output':str(Path(args.output).resolve()),'kind':data['kind'],'status':data['status'],
                    'coverage':data['coverage'],'candidate_coverage':data['candidate_coverage']}
        elif args.command=='expert-interview':
            from seo_trust import expert_interview
            data=expert_interview(args.output,args.profile,args.topic,args.input)
            result={'output':str(Path(args.output).resolve()),'kind':data['kind'],
                    'answers':len(data['answers']),'unanswered':data['unanswered'],'publication_ready':False}
        else:
            data=import_wordstat(args.input,args.output,region=args.region,date1=args.date_from,date2=args.date_to,
                                 device=args.device,match_type=args.match_type,phrase_column=args.phrase_column,volume_column=args.volume_column)
            result={'output':str(Path(args.output).resolve()),'rows':len(data['rows']),
                    'measured':sum(x['measurement_status']=='measured' for x in data['rows'])}
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 2 if result.get('execution_status') in ('no_pages_observed','partial') else 0
    except (ValueError,OSError,KeyError,TypeError,ImportError) as exc:
        # Error text from arbitrary external data/configuration is not printed.
        message=str(exc) if isinstance(exc,ValueError) and type(exc) is ValueError else 'Input, configuration or output error; private contents are not displayed.'
        print(json.dumps({'error':message,'command':args.command},ensure_ascii=False),file=sys.stderr)
        return 2


if __name__=='__main__':raise SystemExit(main())
