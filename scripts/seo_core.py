"""Evidence-first, bounded public SEO snapshots and comparable change reports."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from fnmatch import fnmatchcase
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
from uuid import uuid4
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit, parse_qsl, urlencode, quote

VENDOR = Path(__file__).resolve().parents[1] / 'vendor' / 'claude_seo'
sys.path.insert(0, str(VENDOR))
from parse_html import parse_html  # MIT vendored module, pinned in upstream.json
from url_safety import safe_requests_session, validate_url_strict, URLSafetyError, is_safe_ip
from bs4 import BeautifulSoup
from defusedxml import ElementTree
import requests

SCHEMA_VERSION = 'seo-yandex/1'
MAX_BODY = 8 * 1024 * 1024
USER_AGENT = 'CodexSEOYandex/0.1 (read-only site audit)'
INDEX_CHECKS = {'noindex': 'index_directive', 'yandex_crawl_blocked': 'yandex_crawl',
                'google_noindex':'google_index_directive', 'google_crawl_blocked':'google_crawl'}


def index_directive(value):
    return bool({'none', 'noindex'} & set(re.split(r'[,\s]+', value.lower().strip())))


def header_noindex(values, agents=('yandex','yandexbot')):
    for value in values:
        agent = ''
        for directive in value.split(','):
            directive = directive.strip()
            scoped = re.fullmatch(r'([\w-]+):\s*(.*)', directive)
            if scoped and scoped[1].lower() not in ('unavailable_after', 'max-snippet', 'max-image-preview', 'max-video-preview'):
                agent, directive = scoped[1].lower(), scoped[2]
            if agent in ('', *agents) and index_directive(directive):
                return True
    return False


def index_expectation(config, url):
    policy = config.get('seo_toolkit', {})
    entries = policy.get('target_pages', {})
    entry = entries.get(url)
    if entry is None:
        entry={}
        for raw,value in entries.items():
            try:
                if clean_url(urljoin(url,raw))==url:
                    entry=value
                    break
            except ValueError:
                continue
    expected = entry.get('index', 'unknown')
    return expected if expected in ('yes', 'no') else 'unknown'


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def sha(data: bytes):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')


def new_output(path):
    path = Path(path).resolve()
    if path.exists() and any(path.iterdir()):
        raise ValueError('Output directory must be new or empty; existing evidence is not overwritten.')
    path.mkdir(parents=True, exist_ok=True)
    return path


def clean_url(url):
    """Stable analytic identity. Live traversal has a separate parameter policy."""
    if re.search(r'[\x00-\x20<>"\\]',url):
        raise ValueError('URL contains unencoded whitespace or escaped-markup characters.')
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password:
        raise ValueError('Expected an HTTP(S) URL without credentials.')
    pairs=parse_qsl(parts.query,keep_blank_values=True,errors='strict',max_num_fields=100)
    kept=[]
    for key,value in pairs:
        if re.fullmatch(r'utm_.*|gclid|yclid|fbclid|ymclid',key,re.I):
            continue
        if (re.search(r'token|session|password|secret|email|phone|auth|api[_-]?key|^sid$|^code$',key,re.I)
                or '@' in value or re.search(r'[\x00-\x1f]',key+value)):
            raise ValueError('Private URL parameter excluded.')
        kept.append((key,value))
    path=quote(parts.path or '/',safe="/%:@!$&'()*+,;=-._~")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(kept), ''))


class CrawlPolicy:
    def __init__(self,config):
        options=config.get('seo_toolkit',{})
        names=options.get('query_parameters',[])
        self.limit=options.get('query_variant_limit',5)
        if (not isinstance(names,list) or not all(isinstance(n,str) and n for n in names)
                or type(self.limit)!=int or not 1<=self.limit<=50):
            raise ValueError('Use query_parameters list and query_variant_limit 1..50.')
        self.names=set(names)
        self.seen={}

    def admit(self,url):
        parts=urlsplit(url)
        if not parts.query:
            return True
        if any(key not in self.names for key,_ in parse_qsl(parts.query,keep_blank_values=True)):
            return False
        group=self.seen.setdefault(parts[:3],set())
        if len(group)>=self.limit and url not in group:
            return False
        group.add(url)
        return True


def url_key(url):
    return sha(clean_url(url).encode())[:20]


def project_config(path):
    data = read_json(path)
    website = clean_url(data['website'])
    host = urlsplit(website).hostname
    allowed = set(data.get('seo_toolkit', {}).get('allowed_hosts', [host, 'www.'+host.removeprefix('www.')]))
    if host not in allowed:
        raise ValueError('Website host must be present in allowed_hosts.')
    return data, website, allowed


def robots_groups(text):
    """Parse distinct user-agent groups; consecutive agent lines share one group."""
    groups, agents, rules = [], [], []
    has_directive = False
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].strip()
        if ':' not in line:
            continue
        key, value = (part.strip() for part in line.split(':', 1))
        key = key.lower()
        if key == 'user-agent':
            if has_directive:
                groups.append((agents, rules))
                agents, rules, has_directive = [], [], False
            agents.append(value.lower())
        elif key in ('allow', 'disallow') and agents:
            has_directive = True
            if value:
                rules.append((key, value))
    if agents:
        groups.append((agents, rules))
    return groups


def robots_allowed(text, url, agent=USER_AGENT):
    """Most specific agent, longest matching path, Allow wins an equal match."""
    agent = agent.lower()
    matching = []
    for agents, rules in robots_groups(text):
        specificity = max((0 if a == '*' else len(a) for a in agents if a == '*' or a in agent), default=-1)
        if specificity >= 0:
            matching.append((specificity, rules))
    if not matching:
        return True
    best = max(x[0] for x in matching)
    parts = urlsplit(url)
    path = (parts.path or '/') + ('?'+parts.query if parts.query else '')
    candidates = []
    for specificity, rules in matching:
        if specificity != best:
            continue
        for directive, pattern in rules:
            end = pattern.endswith('$')
            value = pattern[:-1] if end else pattern
            regex = '^' + re.escape(value).replace(r'\*', '.*') + ('$' if end else '')
            if re.search(regex, path):
                candidates.append((len(value.replace('*', '')), directive == 'allow'))
    return max(candidates)[1] if candidates else True


def xml_urls(body):
    """Return sitemap type and URLs. External entities and DTDs are forbidden."""
    root = ElementTree.fromstring(body, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    kind = root.tag.rsplit('}', 1)[-1]
    if kind not in ('sitemapindex', 'urlset'):
        raise ValueError('XML is not a sitemap or sitemap index.')
    return kind, [node.text.strip() for node in root.iter() if node.tag.rsplit('}', 1)[-1] == 'loc' and node.text]


def extract_page(record, body):
    page = {key: record.get(key) for key in ('requested_url', 'url', 'status', 'final_status', 'location', 'chain', 'content_type', 'error', 'body_file')}
    page['key'] = url_key(page['requested_url'])
    headers = record.get('x_robots_tag')
    if isinstance(headers, str):
        headers = [headers] if headers else []
    if not isinstance(headers, list) or not all(isinstance(value, str) for value in headers):
        headers = None
    page.update(x_robots_tag=headers, index_directive='unknown', google_index_directive='unknown', google_crawl='unknown', yandex_crawl=record.get('yandex_crawl', 'unknown'))
    if body is None:
        page['html_available'] = False
        return page
    page['body_sha256'] = sha(body)
    is_html = 'html' in str(page.get('content_type', '')).lower() or body.lstrip().lower().startswith((b'<!doctype html', b'<html'))
    page['html_available'] = is_html
    if not is_html:
        if headers is not None and record.get('content_type'):
            page['google_index_directive']='blocked' if header_noindex(headers,('googlebot',)) else 'clear'
        page['index_directive'] = ('blocked' if header_noindex(headers) else 'clear') if headers is not None and record.get('content_type') else 'unknown'
        return page
    declared = re.search(r'charset\s*=\s*[\"\']?([A-Za-z0-9_-]+)', str(page.get('content_type','')), re.I)
    if not declared:
        declared = re.search(r'charset\s*=\s*[\"\']?([A-Za-z0-9_-]+)', body[:4096].decode('ascii',errors='ignore'), re.I)
    encoding = declared.group(1) if declared else 'utf-8'
    try: text = body.decode(encoding, errors='replace')
    except LookupError: text = body.decode('utf-8', errors='replace')
    soup = BeautifulSoup(text, 'html.parser')
    # Tilda stores JSON containing escaped HTML inside textarea. Those aren't navigable links
    # or visible headings. BeautifulSoup may parse nested markup there, so remove inert content.
    for node in soup.find_all(['textarea','template']):
        node.decompose()
    tags = soup.head.find_all('meta') if soup.head else []
    index_meta = [{'name': tag['name'].lower(), 'content': tag.get('content', '')} for tag in tags
                  if str(tag.get('name', '')).lower() in ('robots', 'yandex', 'yandexbot')]
    google_meta = [tag.get('content','') for tag in tags if str(tag.get('name','')).lower() in ('robots','googlebot')]
    google_blocked = any(index_directive(value) for value in google_meta) or header_noindex(headers or [],('googlebot',))
    page.update(google_index_meta=google_meta,google_index_directive='blocked' if google_blocked else 'clear' if headers is not None else 'unknown')
    blocked = any(index_directive(tag['content']) for tag in index_meta) or header_noindex(headers or [])
    page.update(index_meta=index_meta, index_directive='blocked' if blocked else 'clear' if headers is not None else 'unknown')
    parsed = parse_html(str(soup), page['url'])
    schema_errors = []
    for index, node in enumerate(soup.find_all('script', type='application/ld+json')):
        try:
            json.loads(node.get_text())
        except (ValueError, TypeError):
            schema_errors.append(index)
    canonical = parsed['canonical']
    if canonical:
        try: clean_url(urljoin(page['url'],canonical))
        except ValueError: canonical=None
    links=[]
    for link in parsed['links']['internal']:
        try: links.append({'href':clean_url(link['href']),'text':link['text']})
        except ValueError: continue
    page.update(title=parsed['title'], description=parsed['meta_description'], canonical=canonical,
                canonical_absolute=urljoin(page['url'], canonical) if canonical else None,
                h1=parsed['h1'], h2=parsed['h2'], h3=parsed['h3'], meta_robots=parsed['meta_robots'],
                html_lang=soup.html.get('lang') if soup.html else None,
                viewport=bool(soup.find('meta', attrs={'name':re.compile('^viewport$', re.I)})),
                schema=parsed['schema'], schema_json_errors=schema_errors,
                image_count=len(parsed['images']), images_without_alt=sum(x.get('alt') is None for x in parsed['images']),
                links=links, decoded_charset=encoding,
                word_count=parsed['word_count'])
    return page


class PublicFetcher:
    """Bound all public requests, response sizes, redirects, and allowed host scope."""
    def __init__(self, allowed_hosts, max_requests=100, transport='dns_pinned'):
        self.allowed_hosts = set(allowed_hosts)
        self.remaining = max_requests
        if transport not in ('dns_pinned','environment_proxy'):
            raise ValueError('Unknown public HTTP transport.')
        self.transport=transport

    redirect_allowed = None

    def get(self, url):
        requested = clean_url(url)
        current = requested
        chain = []
        for _ in range(6):
            if urlsplit(current).hostname not in self.allowed_hosts:
                return {'requested_url':requested,'url':current,'status':None,'error':'redirect_outside_allowed_hosts','chain':chain}, None
            if self.remaining <= 0:
                return {'requested_url':requested,'url':current,'status':None,'error':'request_budget_exhausted','chain':chain}, None
            self.remaining -= 1
            try:
                _,pinned_ip=validate_url_strict(current)
                if not is_safe_ip(pinned_ip):
                    raise URLSafetyError('Public audits require a public target.')
                # The proxy comes only from the local operator environment, never a page or API parameter.
                # Some managed desktops use a loopback egress proxy. Target validation remains mandatory
                # for every hop, but remote proxy DNS cannot be pinned by the local Python resolver.
                if self.transport=='environment_proxy':
                    if not requests.utils.get_environ_proxies(current):
                        raise ValueError('Configured environment proxy is unavailable.')
                    connection=requests.Session()
                else:
                    connection=safe_requests_session(current)
                with connection as session:
                    response = session.get(current, headers={'User-Agent':USER_AGENT}, timeout=25, allow_redirects=False, stream=True)
                    with response:
                        status = response.status_code
                        location = response.headers.get('Location')
                        item = {'requested_url':current,'status':status,
                                'location':clean_url(urljoin(current, location)) if location else None}
                        content_type = response.headers.get('Content-Type','')
                        header_fields = getattr(getattr(response, 'raw', None), 'headers', None)
                        x_robots = header_fields.getlist('X-Robots-Tag') if hasattr(header_fields, 'getlist') else [
                            response.headers['X-Robots-Tag']] if 'X-Robots-Tag' in response.headers else []
                        chunks, size = [], 0
                        for chunk in response.iter_content(65536):
                            size += len(chunk)
                            if size > MAX_BODY:
                                raise ValueError('body_too_large')
                            chunks.append(chunk)
                        body = b''.join(chunks)
                chain.append(item)
                if status in (301,302,303,307,308) and location:
                    current = clean_url(urljoin(current, location))
                    if self.redirect_allowed and urlsplit(current).hostname in self.allowed_hosts and not self.redirect_allowed(current):
                        return {'requested_url':requested,'url':requested,'status':None,'error':'redirect_not_checked','chain':chain},None
                    continue
                # Preserve first-hop status, while final HTML is available separately.
                first = chain[0]
                return {'requested_url':requested,'url':current,'status':first['status'],'final_status':status,
                        'location':first['location'],'content_type':content_type,'chain':chain,'x_robots_tag':x_robots}, body
            except Exception as exc:
                # Never serialize exception text, proxy configuration, request headers or URL credentials.
                reason = 'url_policy_or_proxy' if isinstance(exc, URLSafetyError) else 'request_or_body_failed'
                return {'requested_url':requested,'url':current,'status':None,'error':reason,'chain':chain}, None
        return {'requested_url':requested,'url':current,'status':None,'error':'redirect_limit','chain':chain}, None


def snapshot_offline(config_path, manifest_path, output):
    config, website, allowed = project_config(config_path)
    manifest_path = Path(manifest_path).resolve()
    manifest = read_json(manifest_path)
    pages, resources, skipped = [], [], []
    output = new_output(output)
    (output/'raw').mkdir()
    records=manifest.get('rows')
    if records is None and manifest.get('kind')=='technical_snapshot':
        records=manifest.get('pages',[])+manifest.get('resources',[])
    if records is None:
        raise ValueError('Manifest needs response rows or a supported technical snapshot.')
    policy=CrawlPolicy(config)
    for index,record in enumerate(records):
        try:
            url = clean_url(record.get('requested_url',record['url']))
            final = clean_url(record['url'])
            loc = clean_url(urljoin(url,record['location'])) if record.get('location') else None
            if not policy.admit(url) or not policy.admit(final):
                skipped.append({'record_index':index,'reason':'query_not_checked'})
                continue
        except ValueError:
            skipped.append({'record_index':index,'reason':'invalid_url_record'});continue
        if urlsplit(url).hostname not in allowed:
            continue
        file = record.get('body_file')
        body = None
        if file:
            path = (manifest_path.parent/file).resolve()
            if not path.is_relative_to(manifest_path.parent):
                raise ValueError('Input body_file escapes its manifest directory.')
            if path.stat().st_size > MAX_BODY:
                raise ValueError('Input response exceeds body size limit.')
            body = path.read_bytes()
        normalized = {'requested_url':url,'url':final,'status':record.get('status'),
                      'final_status':record.get('final_status'), 'chain':record.get('chain'),
                      'location':loc,
                      'content_type':record.get('content_type'), 'error':'request_failed' if record.get('request_failed') else None}
        normalized['x_robots_tag'] = record.get('x_robots_tag')
        key = url_key(url)
        if body is not None:
            target = 'raw/'+key+'.txt'
            (output/target).write_bytes(body)
            normalized['body_file'] = target
        if urlsplit(url).path.endswith(('.xml','robots.txt')):
            resources.append(resource(normalized, body))
        else:
            pages.append(extract_page(normalized, body))
    for item in resources:
        if item.get('kind') == 'robots':
            apply_robots(pages, item, (output/item['body_file']).read_bytes() if item.get('body_file') else None)
    return finish_snapshot(config, website, pages, resources, output, 'offline',
                           {'manifest':str(manifest_path),'collected_at':manifest.get('collected_at',manifest.get('created_at')),
                            'skipped':skipped,
                            'manifest_sha256':sha(manifest_path.read_bytes())})


def public_urls(values):
    result=[]
    for value in values:
        try:
            clean_url(value)
        except ValueError:
            continue
        result.append(value)
    return result


def resource(record, body):
    out = dict(record)
    if urlsplit(record['requested_url']).path=='/robots.txt':out['kind']='robots'
    if body is None:
        return out
    out['body_sha256'] = sha(body)
    if urlsplit(record['requested_url']).path=='/robots.txt':
        out['kind'] = 'robots'
        text = body.decode('utf-8', errors='replace')
        out['sitemaps'] = public_urls(re.findall(r'^\s*Sitemap\s*:\s*(\S+)\s*$', text, re.I|re.M))
    else:
        out['kind'] = 'sitemap'
        if record.get('status') == 200 or record.get('final_status') == 200:
            try:
                kind, urls = xml_urls(body)
                out.update(sitemap_kind=kind, urls=public_urls(urls), url_count=len(urls))
            except Exception:
                out['xml_error'] = True
    return out


def apply_robots(pages, record, body):
    origin = urlsplit(record['requested_url'])[:2]
    status = record.get('final_status') or record.get('status')
    if status == 200 and body is not None:
        robots = body.decode('utf-8-sig', errors='replace')
    elif status in (404, 410):
        robots = ''
    else:
        return
    for page in pages:
        if urlsplit(page['requested_url'])[:2] == origin:
            page['yandex_crawl'] = 'clear' if robots_allowed(robots, page['requested_url'], 'YandexBot') else 'blocked'
            page['google_crawl'] = 'clear' if robots_allowed(robots, page['requested_url'], 'Googlebot') else 'blocked'
            page['collector_crawl'] = 'clear' if robots_allowed(robots, page['requested_url']) else 'blocked'
            page['robots_source'] = record['requested_url']


def snapshot_live(config_path, output, limit=25, only_url=None,batch=None):
    if not 1 <= limit <= 200:
        raise ValueError('Page limit must be 1..200.')
    config, website, allowed = project_config(config_path)
    policy=CrawlPolicy(config)
    batch_info={}
    if batch is not None:
        if not batch:
            raise ValueError('Укажи файл очереди.')
        plan=read_json(batch)
        seeds=plan.get('urls')
        if (only_url or plan.get('schema')!='seo-bond/batch/1' or plan.get('website')!=website
                or plan.get('project')!=config.get('project') or not isinstance(seeds,list)
                or not 1<=len(seeds)<=limit or not all(isinstance(s,str) for s in seeds) or len(set(seeds))!=len(seeds)):
            raise ValueError('Каталог. Проверь сайт, размер и уникальность очереди.')
        for seed in seeds:
            if (clean_url(seed)!=seed or urlsplit(seed).hostname not in allowed or urlsplit(seed).port
                    or not policy.admit(seed)):
                raise ValueError('Каталог. Адрес или количество вариантов выходит за рамки проекта.')
        batch_info=dict(batch_size=len(seeds),batch_sha256=sha(Path(batch).read_bytes()))
    output = new_output(output)
    (output/'raw').mkdir()
    transport=config.get('seo_toolkit',{}).get('network_transport','dns_pinned')
    fetch = PublicFetcher(allowed, 3*limit+30, transport)
    origin = urlunsplit((*urlsplit(website)[:2], '', '', ''))
    resources, pages, skipped = [], [], []

    def get(url):
        record, body = fetch.get(url)
        if body is not None:
            record['body_file'] = 'raw/'+url_key(record['requested_url'])+'.txt'
            (output/record['body_file']).write_bytes(body)
        return record, body

    robots, robots_body = get(origin+'/robots.txt')
    resources.append(resource(robots, robots_body))
    robots_text = robots_body.decode('utf-8',errors='replace') if robots_body and robots.get('final_status')==200 else ''
    if robots.get('status') is None or (robots.get('final_status') or 0)>=500 or robots.get('final_status') in (401,403,429):
        return finish_snapshot(config, website, pages, resources, output, 'live',
                               {**batch_info,'skipped':[{'url':website,'reason':'robots_unavailable'}], 'complete':False,
                                'network_transport':transport})
    by_origin={origin:(robots,robots_body)}

    def crawl_status(url):
        if not policy.admit(url):
            return 'query_not_checked'
        key=urlunsplit((*urlsplit(url)[:2],'','',''))
        if key not in by_origin:
            # Fetch the origin's own rules before any page. Avoid recursive rules lookups.
            fetch.redirect_allowed=None
            try:
                pair=get(key+'/robots.txt')
            finally:
                fetch.redirect_allowed=redirect_allowed
            by_origin[key]=pair
            resources.append(resource(*pair))
        record,body=by_origin[key]
        status=record.get('final_status') or record.get('status')
        if status in (404,410):
            return None
        if status!=200 or body is None:
            return 'robots_unavailable'
        if not robots_allowed(body.decode('utf-8-sig',errors='replace'),url):
            return 'robots_disallow'
        return None

    def redirect_allowed(url):
        return crawl_status(url) is None

    fetch.redirect_allowed=redirect_allowed
    if not batch:
        seeds = [only_url] if only_url else [website]+[urljoin(website, x) for x in config.get('seo_toolkit',{}).get('seed_paths',[])]
    maps = resources[0].get('sitemaps',[]) or [origin+'/sitemap.xml']
    seen_maps = set()
    if only_url or batch:
        maps=[]
    while maps and len(seen_maps)<8:
        try: url=clean_url(maps.pop(0))
        except ValueError:
            skipped.append({'reason':'invalid_sitemap_address'});continue
        if url in seen_maps or urlsplit(url).hostname not in allowed:
            continue
        seen_maps.add(url)
        problem=crawl_status(url)
        if problem:
            skipped.append({'reason':problem});continue
        rec, body=get(url)
        item=resource(rec,body);resources.append(item)
        if item.get('sitemap_kind')=='sitemapindex':
            maps.extend(item.get('urls',[])[:8])
        elif item.get('sitemap_kind')=='urlset':
            seeds.extend(item.get('urls',[])[:limit])
    if not only_url and not batch:
        host=urlsplit(website).hostname.removeprefix('www.')
        seeds += ['http://'+host+'/', 'http://www.'+host+'/', 'https://www.'+host+'/']
    queue=[]
    for seed in seeds:
        try:queue.append(clean_url(seed))
        except ValueError:skipped.append({'reason':'invalid_or_private_url'})
    queue=list(dict.fromkeys(queue))
    seen=set()
    while queue and len(pages)<limit:
        url=queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        if urlsplit(url).hostname not in allowed:
            skipped.append({'url':url,'reason':'outside_allowed_hosts'});continue
        if urlsplit(url).path.startswith('/tilda/'):
            skipped.append({'url':url,'reason':'virtual_event_url'});continue
        reason=crawl_status(url)
        if reason:
            if reason=='query_not_checked':
                skipped.append({'reason':reason})
                continue
            skipped.append({'url':url,'reason':reason})
            pages.append(extract_page({'requested_url':url,'url':url,'error':reason},None))
            continue
        rec, body=get(url)
        page=extract_page(rec,body);pages.append(page)
        if (rec.get('final_status') or rec.get('status')) == 429:
            skipped.append({'url':url,'reason':'rate_limited'})
            break
        if not only_url and not batch and page.get('html_available') and (page.get('status') or 0)==200:
            for link in page.get('links',[]):
                if urlsplit(link['href']).hostname in allowed and link['href'] not in seen:
                    queue.append(link['href'])
    for record,body in by_origin.values():
        apply_robots(pages,record,body)
    soft404 = None
    if not only_url and not batch and not any(item['reason']=='rate_limited' for item in skipped):
        probe = origin + '/seo-check-missing-' + uuid4().hex
        if robots_allowed(robots_text,probe) and fetch.remaining:
            response, _ = get(probe)
            soft404 = {key:response.get(key) for key in ('requested_url','url','status','final_status','body_file')}
    return finish_snapshot(config,website,pages,resources,output,'live',
                           {**batch_info,'skipped':skipped,'page_limit':limit,
                            'complete':not batch and not queue and not skipped,
                            'remaining_queue':len(set(queue)-seen),
                            'soft404_probe':soft404,
                            'network_transport':transport,
                            'dns_pinning':'local resolver' if transport=='dns_pinned' else 'proxy resolves target; local target/hop validation retained'})


def findings(pages, resources, website):
    result=[]

    def add(check, page, severity, observation, action, acceptance, status='confirmed'):
        url=page['requested_url']
        result.append({'id':check+':'+url_key(url),'check':check,'url':url,'severity':severity,
                       'evidence_status':status,'observation':observation,'action':action,'acceptance':acceptance,
                       'evidence_file':page.get('body_file'),'evidence_sha256':page.get('body_sha256')})

    by_url={p['requested_url']:p for p in pages}
    for page in pages:
        status=page.get('status')
        expected = page.get('index_expected', 'unknown')
        if expected != 'no':
            priority = 'high' if expected == 'yes' else 'medium'
            certainty = 'confirmed' if expected == 'yes' else 'hypothesis'
            if page.get('google_crawl')=='blocked':
                add('google_crawl_blocked',page,priority,'robots.txt закрывает путь для Googlebot.',
                    'Сверить назначение страницы и правила Googlebot.','Свежий robots.txt разрешает обход URL для Googlebot.',certainty)
            if (page.get('final_status') or status)==200 and page.get('google_index_directive')=='blocked':
                add('google_noindex',page,priority,'В ответе есть noindex или none для Google. Получение директивы роботом не подтверждено.',
                    'Для целевой страницы проверить HTML, X-Robots-Tag и доступ Googlebot.',
                    'Прямой ответ 200 без запрета и подтверждённая доступность Googlebot.',certainty)
            if page.get('yandex_crawl') == 'blocked':
                add('yandex_crawl_blocked',page,priority,'robots.txt закрывает этот путь для YandexBot.',
                    'Уточнить назначение URL. Для целевой страницы разрешить обход.',
                    'Свежий robots.txt разрешает обход URL для YandexBot.',certainty)
            if (page.get('final_status') or status) == 200 and page.get('index_directive') == 'blocked':
                add('noindex',page,priority,'В конечном ответе обнаружена директива noindex или none для Яндекса.',
                    'Уточнить назначение URL. Для продвигаемого адреса снять запрет в HTML или заголовке.',
                    'Свежий прямой ответ HTTP 200 по целевому URL без запрещающей директивы в HTML и HTTP.',certainty)
        if status is None:
            if page.get('error') == 'robots_disallow':
                continue
            add('fetch_unknown',page,'info','Ответ не получен; доступность страницы не установлена.',
                'Повторить проверку соединения и политики доступа.','Получен фактический HTTP-ответ.','unknown')
            continue
        if status>=400:
            add('http_error',page,'high',f'URL вернул HTTP {status}.','Проверить назначение URL и входящие ссылки.',
                'Для нужной страницы 200; для удалённой корректный 404/410 и исправленные ссылки.')
            continue
        if status in (301,302,303,307,308):
            if (page.get('final_status') or 0)>=400:
                add('redirect_target_error',page,'high',f"Редирект заканчивается HTTP {page['final_status']}.",
                    'Исправить конечный URL или страницу назначения.','Редирект заканчивается релевантным URL с HTTP 200.')
            if status in (302,303,307):
                add('temporary_redirect',page,'medium',f'Временный редирект HTTP {status}.',
                    'Уточнить, постоянный ли это переезд.','Для постоянного переезда релевантный 301/308, без цепочки.','hypothesis')
            continue
        if status!=200:
            continue
        primary_host=urlsplit(website).hostname
        current_host=urlsplit(page['requested_url']).hostname
        if current_host!=primary_host and current_host.removeprefix('www.')==primary_host.removeprefix('www.'):
            add('www_mirror_200',page,'high','Неосновной www-вариант отдаёт самостоятельный 200.',
                'Согласовать постоянный редирект www/без www с выбранным доменом.',
                'Неосновной домен даёт 301/308 к основному с сохранением пути; конечная страница - 200.')
        if urlsplit(page['requested_url']).scheme=='http' and urlsplit(website).scheme=='https':
            add('http_mirror_200',page,'high','HTTP-вариант отдаёт 200 при выбранном HTTPS-домене.',
                'Настроить постоянный редирект к HTTPS с сохранением пути.','Неосновной URL даёт 301/308, конечный HTTPS URL - 200.')
        if not page.get('html_available'):
            continue
        if not page.get('title'):
            add('title_missing',page,'high','В HTML отсутствует title.','Добавить title по назначению страницы.','В HTML один осмысленный title.')
        if len(page.get('h1',[]))!=1:
            add('h1_review',page,'medium',f"Найдено H1: {len(page.get('h1',[]))}.",
                'Проверить основную тему и видимую иерархию заголовков.','Заголовки согласованы с содержанием и интентом.','hypothesis')
        if not page.get('h2'):
            add('headings_review',page,'medium','В исходном HTML нет H2.',
                'Проверить, нужны ли разделы условий, цены и предложения.','Читаемая иерархия; объём текста определяется задачей страницы.','hypothesis')
        if not page.get('html_lang'):
            add('lang_missing',page,'low','Атрибут html lang отсутствует.','Указать язык видимого содержания.','Корректный html lang; отсутствие не подменяется en.')
        if not page.get('viewport'):
            add('viewport_missing',page,'medium','Viewport meta не найден.','Проверить адаптацию и viewport.','Проверены реальные мобильные размеры; декларация viewport соответствует вёрстке.')
        canonical=page.get('canonical_absolute')
        if not canonical:
            add('canonical_missing',page,'medium','Canonical в HTML не найден.','Определить основной адрес этой страницы.',
                'Canonical соответствует выбранной версии либо документирована причина отсутствия.','hypothesis')
        else:
            try:
                canonical_parts=urlsplit(canonical)
                if canonical_parts.scheme=='http' and urlsplit(website).scheme=='https':
                    add('canonical_http',page,'high','Canonical указывает на HTTP при выбранном HTTPS.',
                        'После настройки зеркала обновить canonical и перепубликовать страницы.','На конечной странице canonical указывает на основной HTTPS-адрес.')
                elif clean_url(canonical).rstrip('/')!=clean_url(page['url']).rstrip('/'):
                    add('canonical_review',page,'medium','Canonical отличается от текущего URL.',
                        'Проверить, не является ли это намеренным объединением дублей.','Релевантный канонический URL, подтверждённый содержанием.','hypothesis')
            except ValueError:
                add('canonical_invalid',page,'high','Canonical не является корректным HTTP(S) адресом.',
                    'Исправить canonical.','Валидный адрес выбранной страницы.')
        if page.get('schema_json_errors'):
            add('schema_json_invalid',page,'medium','В JSON-LD есть синтаксически некорректный JSON.',
                'Исправить синтаксис и отдельно проверить соответствие Schema.org.','JSON разбирается; значения совпадают с видимыми фактами.')
        for link in page.get('links',[]):
            target=by_url.get(link['href'])
            if target and (target.get('final_status') or target.get('status')) in (404,410):
                # Stable per source+target; multiple links to the same target are one finding.
                add('broken_link_'+url_key(link['href']),page,'high',f"Ссылка ведёт на {target['status']}: {link['href']}",
                    'Исправить адрес в шаблоне или содержании.','Ссылка ведёт к нужной странице с 200 без ошибочного вложенного пути.')
    for item in resources:
        if item.get('xml_error'):
            add('sitemap_invalid',item,'high','Sitemap не разобран как безопасный XML.',
                'Проверить XML и ответ сервера.','Валидный sitemapindex/urlset без HTML ошибки.')
        for value in item.get('urls',[]):
            if value.startswith('http://') and website.startswith('https://'):
                add('sitemap_http',item,'medium','В карте есть HTTP-адрес при выбранном HTTPS.',
                    'Согласовать Sitemap с окончательным зеркалом.','Только индексируемые окончательные URL выбранного зеркала.')
                break
    return list({x['id']:x for x in result}.values())


def md_escape(value):
    return str(value if value is not None else 'не измерено').replace('|','\\|').replace('\n',' ')


def audit_markdown(data):
    project=data['project']
    lines=[f"# SEO-проверка: {project['website']}",'',f"Источник: {data['mode']}; создано {data['created_at']}.",
           f"Время исходных наблюдений: {data.get('source',{}).get('collected_at',data['created_at'])}.",'',
           'Факты HTTP/HTML отделены от гипотез. Позиции Яндекса, продажи и полевые Web Vitals этим обходом не измерялись.','',
           f"Страниц/ответов: {len(data['pages'])}; ресурсов robots/XML: {len(data['resources'])}; замечаний: {len(data['findings'])}.",'',
           '## HTTP и основные адреса','', '| Запрошенный URL | HTTP первого ответа | Редирект | Canonical |',
           '| --- | --- | --- | --- |']
    source=data.get('source',{})
    if 'batch_size' in source:
        lines[2:2]=[f"В выбранной очереди получено HTTP-ответов — {source['batch_checked']} из {source['batch_size']}.",'']
    for page in data['pages']:
        lines.append('| '+' | '.join(md_escape(page.get(k)) for k in ('requested_url','status','location','canonical'))+' |')
    lines += ['','## Обход и директивы','', 'Порядок в ячейке — доступ робота / директива индексации. Факт индексации проверяется отдельно.',
              '', '| URL | Яндекс | Google |','| --- | --- | --- |']
    for p in data['pages']:
        def label(k):
            return {'clear':'открыто','blocked':'запрет'}.get(p.get(k),'не проверено')
        lines.append(f"| {md_escape(p['requested_url'])} | {label('yandex_crawl')} / {label('index_directive')} | {label('google_crawl')} / {label('google_index_directive')} |")
    lines += ['','## Задачи и приёмка','']
    for item in data['findings']:
        lines += [f"### {item['check']} / {item['severity']} / {item['evidence_status']}",
                  '',item['url'],'',item['observation'],'',item['action'],'', 'Приёмка: '+item['acceptance'],
                  '', 'Доказательство: '+str(item.get('evidence_file') or 'статус запроса')+'.','']
    if not data['pages']:
        lines += ['Страницы не получены. Это не успешная проверка и не отсутствие ошибок сайта. Причина указана в покрытии и ресурсах.','']
    elif not data['findings']:
        lines += ['В выполненных проверках замечания не обнаружены; это не полный SEO-аудит.','']
    lines += ['## Ограничения покрытия','',json.dumps(data['source'],ensure_ascii=False),
              '', 'Отсутствующая или не проверенная страница не объявляется исправленной. Нет численного «рейтинга Яндекса».','']
    return '\n'.join(lines)


def finish_snapshot(config,website,pages,resources,output,mode,source):
    if 'batch_size' in source:
        source['batch_checked']=sum(p.get('status') is not None for p in pages)
        source['batch_complete']=source['batch_checked']==source['batch_size']
    for page in pages:
        page['index_expected'] = index_expectation(config, page['requested_url'])
    data={'schema_version':SCHEMA_VERSION,'kind':'technical_snapshot','created_at':now(),'mode':mode,
          'execution_status': 'partial' if source.get('batch_complete') is False or
                              any(item.get('reason')=='rate_limited' for item in source.get('skipped',[])) else
                              'observed' if any(p.get('status') is not None for p in pages) else 'no_pages_observed',
          'project':{'id':config.get('project'),'website':website,'region':config.get('region'),'platform':config.get('platform')},
          'source':source,'pages':pages,'resources':resources,'findings':findings(pages,resources,website)}
    probe = source.get('soft404_probe')
    if probe and probe['final_status'] == 200:
        data['findings'].append({'id':'soft404_review:'+url_key(website),'check':'soft404_review','url':website,
                                 'severity':'medium','evidence_status':'hypothesis','evidence_file':probe['body_file'],
                                 'observation':'Тестовый несуществующий URL вернул конечный HTTP 200.',
                                 'action':'Проверить шаблон ошибки и исключить редирект отсутствующих адресов на общую страницу.',
                                 'acceptance':'Новый несуществующий адрес возвращает 404 или 410.'})
    write_json(output/'snapshot.json',data)
    (output/'REPORT.md').write_text(audit_markdown(data),encoding='utf-8')
    with (output/'actions.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        fields=['id','check','url','severity','evidence_status','observation','action','acceptance','evidence_file']
        writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore',delimiter=';');writer.writeheader();writer.writerows(data['findings'])
    write_json(output/'manifest.json',{'tool':'seo-yandex','schema_version':SCHEMA_VERSION,'created_at':data['created_at'],
                                     'website':website,'mode':mode,'source':source,'files':['snapshot.json','REPORT.md','actions.csv'],
                                     'contains_credentials':False})
    return data


def compare_snapshots(before,after):
    """An unvisited/failed page never resolves an earlier finding."""
    if before.get('schema_version')!=SCHEMA_VERSION or after.get('schema_version')!=SCHEMA_VERSION:
        raise ValueError('Diff requires two seo-yandex technical snapshots of the same schema.')
    if before['project']['website']!=after['project']['website']:
        raise ValueError('Snapshots belong to different websites.')
    old={x['id']:x for x in before['findings']}
    new={x['id']:x for x in after['findings']}
    observed={x['requested_url']:x for x in after['pages']+after['resources']}
    state={'new':[],'persistent':[],'resolved':[],'not_rechecked':[]}
    for key,item in old.items():
        if key in new:
            state['persistent'].append(item);continue
        page=observed.get(item['url'])
        if item['check'] == 'soft404_review':
            probe = after.get('source',{}).get('soft404_probe') or {}
            state['resolved' if probe.get('final_status') in (404,410) else 'not_rechecked'].append(item)
            continue
        if item['check'] in INDEX_CHECKS:
            field = INDEX_CHECKS[item['check']]
            clear = page and page.get(field) == 'clear'
            if field == 'google_index_directive':
                clear = clear and page.get('status')==200 and page.get('google_crawl')=='clear'
            if field == 'index_directive':
                clear = clear and page.get('status') == 200 and page.get('yandex_crawl') != 'blocked'
            state['resolved' if clear else 'not_rechecked'].append(item)
            continue
        html_check=item['check'] not in ('http_error','http_mirror_200','temporary_redirect','fetch_unknown','sitemap_invalid','sitemap_http')
        if not page or page.get('status') is None or (html_check and (page.get('status')!=200 or not page.get('html_available'))):
            state['not_rechecked'].append(item)
        elif item['check'].startswith('broken_link_'):
            # If the original link still exists, its target must actually have been checked.
            targets={l['href'] for l in page.get('links',[]) if 'broken_link_'+url_key(l['href'])==item['check']}
            if targets and any(t not in observed or observed[t].get('status') is None for t in targets):
                state['not_rechecked'].append(item)
            else:
                state['resolved'].append(item)
        else:
            state['resolved'].append(item)
    state['new']=[item for key,item in new.items() if key not in old]
    return {'schema_version':SCHEMA_VERSION,'kind':'technical_diff','website':before['project']['website'],
            'created_at':now(),'before_date':before['created_at'],'after_date':after['created_at'],
            'counts':{k:len(v) for k,v in state.items()},'findings':state,
            'limitation':'Resolved means the earlier observation no longer holds; a redirect/removal is not proof of business acceptance.'}
