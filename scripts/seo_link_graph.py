"""Direct HTML links from verified local bodies. Seeds and Sitemap never create edges."""
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from seo_core import clean_url, sha, MAX_BODY


def text(node):
    return ' '.join(node.get_text(' ',strip=True).split())


def html(root, page):
    if not page.get('body_file') or not page.get('body_sha256'):
        return None
    path=(root/page['body_file']).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Файл HTML за пределами снимка.')
    if not path.is_file():
        return None
    if path.stat().st_size>MAX_BODY:
        raise ValueError('Слишком большой HTML в снимке.')
    body=path.read_bytes()
    if sha(body)!=page['body_sha256']:
        raise ValueError('Сохранённый HTML изменился после сбора.')
    soup=BeautifulSoup(body.decode(page.get('decoded_charset','utf-8'),errors='replace'),'html.parser')
    for el in soup.select('textarea,template,script,style,noscript,[hidden]'):
        el.decompose()
    return soup


def zone(node):
    for parent in node.parents:
        if parent.name in ('nav','header','footer','aside') or parent.get('role') in ('navigation','menu','menubar'):
            return 'navigation'
    return 'content'


def page_graph(doc, path, website, allowed, phrase=None, source=None):
    root=Path(path).resolve().parent
    links=[]
    candidates=[]
    details={}
    incomplete=[]
    for p in doc['pages']:
        url=p['requested_url']
        if p.get('status')!=200 or not p.get('html_available') or p.get('url')!=url:
            continue
        soup=html(root,p)
        if soup is None:
            incomplete.append(url)
            continue
        base=soup.find('base',href=True)
        base=urljoin(url,base['href']) if base else url
        main=soup.find('main') or soup.body or soup
        plain=text(main)
        details[url]=dict(text_sha256=sha(plain.encode()),text_length=len(plain),forms=len(soup.find_all('form')))
        section=''
        for el in soup.find_all(['h1','h2','h3','h4','a','p','li','strong','span']):
            region=zone(el)
            if el.name.startswith('h') and region=='content':
                section=text(el)[:180]
            if el.name!='a':
                if (phrase and source==url and region=='content' and not el.find_parent('a')
                    and not el.find('a') and phrase.casefold() in text(el).casefold() and not candidates):
                    candidates.append(dict(source=url,phrase=phrase,section=section,excerpt=text(el)[:300]))
                continue
            raw=el.get('href','').strip()
            if not raw or raw.startswith('#'):
                continue
            try:
                target=clean_url(urljoin(base,raw))
                if urlsplit(target).hostname not in allowed or urlsplit(target).port:
                    continue
            except ValueError:
                continue
            links.append(dict(source=url,target=target,anchor=text(el)[:300],region=region,
                              section=section if region=='content' else ''))
    return dict(edges=links,details=details,missing_html=incomplete,candidates=candidates)


def overview(doc, graph, website, targets, cms=None, search=None):
    outgoing=defaultdict(set)
    incoming=defaultdict(lambda:defaultdict(set))
    pages={p['requested_url']:p for p in doc['pages']}
    sitemap={u for resource in doc['resources'] if resource.get('sitemap_kind')=='urlset'
             for u in resource.get('urls',[])}
    for e in graph['edges']:
        a,b=e['source'],e['target']
        if a!=b:
            outgoing[a].add(b)
            incoming[b][e['region']].add(a)
    depth={}
    if website in graph['details']:
        depth[website]=0
        queue=deque([website])
        while queue:
            url=queue.popleft()
            for target in outgoing[url]:
                if target not in depth:
                    depth[target]=depth[url]+1
                    queue.append(target)
    result={}
    for url in sorted(set(pages)|set(incoming)|set(targets)|sitemap|(cms or set())|(search or set())):
        groups=incoming[url]
        status=pages.get(url,{}).get('status')
        result[url]=dict(status=status,depth=depth.get(url),content=len(groups['content']),
                         navigation=len(groups['navigation']),donors=len(groups['content']|groups['navigation']),
                         sitemap=url in sitemap if sitemap else None,cms=url in cms if cms is not None else None,
                         search=url in search if search is not None else None)
    return dict(pages=result,edges=graph['edges'],missing_html=graph['missing_html'],
                home_observed=website in depth,complete=doc['source'].get('complete') is True and not graph['missing_html'])
