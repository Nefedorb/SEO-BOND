"""Codex SEO for Yandex: evidence-first audits, trust, claims and expert knowledge."""
import argparse
from importlib import metadata
import json
from pathlib import Path
import sys

SCHEMA_VERSION = 'seo-yandex/1'
TOOL_VERSION = '0.12.0'
GROWTH_RULES_VERSION = '2'


def doctor():
    from seo_wordstat import existing_client
    from seo_google import status
    wordstat_client=existing_client()
    packages={}
    for name in ('beautifulsoup4','requests','defusedxml'):
        try:packages[name]=metadata.version(name)
        except metadata.PackageNotFoundError:packages[name]=None
    return {'tool':'seo-yandex','version':TOOL_VERSION,'growth_rules_version':GROWTH_RULES_VERSION,'schema_version':SCHEMA_VERSION,'python':sys.version.split()[0],
            'dependencies':packages,'core_ready':all(packages.values()),'capability_scope':'This CLI only; external integrations listed separately.',
            'integrations':{'wordstat':wordstat_client,'google':status()},
            'capabilities':{'offline_audit':True,'public_readonly_audit':True,'full_report_coverage':True,'catalog_coverage':True,'bot_log_import':True,'bounded_batches':True,'snapshot_diff':True,'release_recheck':True,'link_graph':True,'rendered_dom_compare':True,'lighthouse_series':True,
                            'lighthouse_crux_import':True,'metrica_aggregate_import':True,
                            'metrica_readonly_export':'requires configured project credential',
                            'metrica_period_comparison':True,'metrica_selected_goal_breakdown':True,'organic_conversions':True,
                            'wordstat_csv_import':True,'wordstat_snapshot_import':True,
                            'wordstat_paid_api':False,'wordstat_external_client':wordstat_client['client_files_present'],'webmaster_api':False,
                            'trust_evidence_review':True,'claims_candidate_inventory':True,
                            'reputation_review_import':True,'automatic_reputation_search':False,
                            'expert_interview_notes':True,'eeat_ranking_score':False,
                            'live_site_writes':False,'metrica_settings_writes':False,
                            'gsc_offline_import':True,'gsc_api':True,'gsc_url_inspection':True,'gsc_brand_ai':True,'google_index_directives':True,'yandex_index_directives':True,'webmaster_visibility_import':True,'growth_review':True,'traffic_diagnosis':True,'gsc_cohorts':True,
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
    audit.add_argument('--batch',help='Only request pages in an approved local batch.json.')
    full=commands.add_parser('full-report',help='Assemble or verify evidence coverage before rendering a full audit.')
    full.add_argument('--input',required=True,help='Local coverage.json with sources and scope.')
    target=full.add_mutually_exclusive_group(required=True)
    target.add_argument('--output',help='New directory for REPORT.md and coverage-check.json.')
    target.add_argument('--report',help='Verify the Markdown that will be rendered to PDF.')
    cat=commands.add_parser('catalog',help='Combine local URL inventories, snapshots, crawler logs and page metrics.')
    for flag in ('project','output','inventory','bot-log','page-metrics','conversions'):
        cat.add_argument('--'+flag,required=flag in ('project','output'))
    cat.add_argument('--snapshot',action='append')
    cat.add_argument('--batch-size',type=int,default=25)
    diff=commands.add_parser('diff',help='Compare same-site technical snapshots with coverage-aware resolution.')
    diff.add_argument('--before',required=True);diff.add_argument('--after',required=True);diff.add_argument('--output',required=True)
    review=commands.add_parser('recheck',help='Track publication, links, index and measured search changes.')
    for flag in ('project','output','before','after','change','previous','inspection','diagnosis','cms','rendered','next-check','published-at'):
        review.add_argument('--'+flag,required=flag in ('project','output','before','after'))
    review.add_argument('--preview',action='store_true')
    for flag in ('lab-before','lab-after'):
        review.add_argument('--'+flag,action='append')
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
    export.add_argument('--goal-scope',choices=['human','organic','yandex','google'],default='human')
    commands.add_parser('gsc-status',help='Check the local runtime and desktop client file, without network access.')
    for action in ('gsc-login','gsc-sites','gsc-export'):
        google=commands.add_parser(action)
        google.add_argument('--project',required=True)
    for flag in ('site-url','date-from','date-to','output'):
        google.add_argument('--'+flag,required=True)
    google.add_argument('--budget',type=int,default=150)
    google.add_argument('--cohorts',action='store_true',help='Also obtain page, query and device together.')
    google.add_argument('--segments',action='store_true')
    google.add_argument('--refresh',action='store_true')
    inspect=commands.add_parser('gsc-inspect',help='Read the indexed version of selected URLs, without submitting them.')
    insights=commands.add_parser('gsc-insights',help='Separate web totals, brand and generative AI performance.')
    for action in (inspect,insights):
        for flag in ('project','site-url','output'):
            action.add_argument('--'+flag,required=True)
    inspect.add_argument('--url',action='append',default=[],help='URL | loss, changed, target or sample | ISO timestamp with offset')
    inspect.add_argument('--limit',type=int,default=10)
    inspect.add_argument('--snapshot')
    inspect.add_argument('--only-listed',action='store_true')
    insights.add_argument('--date-from',required=True)
    insights.add_argument('--date-to',required=True)
    insights.add_argument('--compare',action='store_true')
    gsc=commands.add_parser('gsc-import',help='Import a local Google Search Console table or Search Analytics response.')
    for flag in ('project','input','output','site-url','date-from','date-to','search-type','scope','request','filters'):
        gsc.add_argument('--'+flag,required=flag in ('project','input','output'))
    visibility=commands.add_parser('visibility',help='Import an extended Yandex Webmaster URL/query CSV offline.')
    for flag in ('project','input','output','date-from','date-to','region'):
        visibility.add_argument('--'+flag,required=True)
    conv=commands.add_parser('conversions',help='Reconcile organic clicks, landing visits, goal events and confirmed leads.')
    for flag in ('project','output','metrica','search','inspection','leads'):
        conv.add_argument('--'+flag,required=flag in ('project','output','metrica'))
    diag=commands.add_parser('diagnose',help='Explain click changes using saved Search Analytics or Webmaster periods.')
    for flag in ('project','output','inspection','changes','incident'):
        diag.add_argument('--'+flag,required=flag in ('project','output'))
    for engine in ('google','yandex'):
        for period in ('before','after','history'):
            diag.add_argument('--'+engine+'-'+period,action='append' if period=='history' else 'store')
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
                if args.url or args.batch:raise ValueError('Choose one audit mode only.')
                data=snapshot_offline(args.project,args.input_manifest,args.output)
            else:data=snapshot_live(args.project,args.output,args.max_pages,args.url,args.batch)
            result={'output':str(Path(args.output).resolve()),'kind':data['kind'],'mode':data['mode'],
                    'pages':len(data['pages']),'findings':len(data['findings']),'source':data['source'],
                    'execution_status':data['execution_status']}
        elif args.command=='full-report':
            from seo_full_report import full_report
            result=full_report(args.input,args.output,args.report)
        elif args.command=='catalog':
            from seo_catalog import catalog
            result=catalog(**{k:v for k,v in vars(args).items() if k!='command'})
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
        elif args.command=='recheck':
            from seo_recheck import recheck
            result=recheck(**{k:v for k,v in vars(args).items() if k!='command'})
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
        elif args.command=='gsc-status':
            from seo_google import status
            result=status()
        elif args.command in ('gsc-login','gsc-sites'):
            from seo_google import Google, sites
            result={'sites':sites(args.project,Google(args.project,args.command=='gsc-login'))}
        elif args.command=='gsc-inspect':
            from seo_gsc_reports import inspect_urls
            result=inspect_urls(args.project,args.site_url,args.output,args.url,args.limit,args.snapshot,only_listed=args.only_listed)
        elif args.command=='gsc-insights':
            from seo_gsc_reports import insights
            result=insights(args.project,args.site_url,args.date_from,args.date_to,args.output,args.compare)
        elif args.command=='gsc-export':
            from seo_gsc_api import export
            result=export(args.project,args.site_url,args.date_from,args.date_to,args.output,args.budget,args.segments,args.refresh,cohorts=args.cohorts)
        elif args.command=='gsc-import':
            from seo_gsc import import_gsc
            result=import_gsc(args.project,args.input,args.output,args.site_url,args.date_from,args.date_to,
                              args.search_type,args.request,args.scope,args.filters)
        elif args.command=='visibility':
            from seo_visibility import import_visibility
            result=import_visibility(args.project,args.input,args.output,args.date_from,args.date_to,args.region)
        elif args.command=='conversions':
            from seo_conversions import conversions
            result=conversions(args.project,args.output,args.metrica,args.search,args.inspection,args.leads)
        elif args.command=='diagnose':
            from seo_diagnostics import diagnose
            result=diagnose(args.project,args.output,google=(args.google_before,args.google_after,args.google_history),
                            yandex=(args.yandex_before,args.yandex_after,args.yandex_history),
                            inspection=args.inspection,changes=args.changes,incident=args.incident)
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
