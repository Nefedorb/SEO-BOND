"""Offline trust evidence, claims review and expert interviews; no ranking scores."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime
import csv
import html
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from seo_core import MAX_BODY, SCHEMA_VERSION, clean_url, new_output, now, read_json, sha, write_json

REVIEW_SCHEMA = 'seo-yandex/trust-review/1'
INTERVIEW_SCHEMA = 'seo-yandex/expert-interview/1'
PROFILES = ('local-service', 'ecommerce', 'publisher', 'recruitment', 'general')
STATES = ('pass', 'partial', 'fail', 'unknown', 'na')
KINDS = ('site_statement', 'independent_source', 'business_record', 'user_provided',
         'rendered_observation', 'functional_test')
CLAIM_CONTEXT = ('scope', 'conditions', 'measurement_period', 'units', 'owner', 'review_due', 'expires_on')
WORD_RE = re.compile(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*", re.UNICODE)
CLAIM_RE = re.compile(r'\d|гарант|конфиденц|аноним|лучши|комисси|выплат|еженедел|'
                      r'guarantee|confidential|commission|weekly|always|never', re.I)
POLICY_RE = re.compile(r'политик|конфиденц|персональн|privacy|terms|условия|оферт', re.I)

# Questions are contextual review criteria, not numeric Google/Yandex ranking factors.
PAGE_CHECKS = (
    ('responsibility', 'Кто отвечает за предложение или материал и как это проверить?'),
    ('contact', 'Доступен ли подходящий способ связаться с ответственным лицом/компанией?'),
    ('decision', 'Достаточно ли условий, ограничений и сведений для решения пользователя?'),
    ('claims', 'Подкреплены ли существенные обещания подходящими доказательствами?'),
    ('experience', 'Есть ли проверяемые материалы реальной работы, если опыт заявлен или важен?'),
    ('expertise', 'Соответствуют ли знания и квалификация предмету и риску ошибки?'),
    ('disclosure', 'Раскрыты ли существенные связи и ограничения, если они применимы?'),
    ('freshness', 'Актуальны ли изменчивые сведения, сроки и условия?'),
    ('privacy', 'Понятны ли обработка данных и меры приватности при их сборе?'),
    ('journey', 'Можно ли найти доказательства и завершить нужный сценарий без ошибки?'),
)
DOMAIN_CHECKS = (
    ('identity', 'Согласованы ли идентичность и сведения компании в независимых источниках?'),
    ('reputation', 'Что подтверждают независимые отзывы и упоминания в контексте этой ниши?'),
    ('reviews', 'Установлены ли происхождение, контекст и разрешение на публикацию отзывов?'),
    ('credentials', 'Проверены ли заявленные награды, лицензии и квалификация?'),
)
PROFILE_HINTS = {
    'local-service': 'Услуга, цена/расчёт, ограничения, процесс, реальные работы, контакты и география.',
    'ecommerce': 'Продавец, товар, наличие, итоговая цена, доставка, оплата, возврат и гарантии.',
    'publisher': 'Авторство по ожиданиям читателя, первичные источники, метод, редактура и исправления.',
    'recruitment': 'Роль, возрастные условия, вознаграждение/комиссия, график, риски и обработка данных.',
    'general': 'Назначение страницы, ответственная сторона и сведения для реальной задачи посетителя.',
}
QUESTIONS = (
    ('role', 'Какова ваша роль и за какую часть работы вы отвечали лично?'),
    ('case', 'Разберите один реальный случай: задача, действия, период и результат.'),
    ('proof', 'Какие документы, артефакты или измерения подтверждают этот случай и можно ли их использовать?'),
    ('limits', 'Что не сработало, какие ограничения обнаружились и кому этот подход не подходит?'),
    ('terms', 'Какие условия меняют цену, сроки, результат или вознаграждение?'),
    ('review', 'Кто проверяет точность материала и при каких изменениях его нужно обновить?'),
)


def normalized(text):
    return ' '.join(str(text).split())


def md(value):
    return html.escape(str(value), quote=False).replace('|', '\\|').replace('\n', ' ')


def observed_date(value):
    if not isinstance(value, str):
        raise ValueError('Evidence needs an ISO observation date.')
    try:
        if len(value) != 10:
            datetime.fromisoformat(value.replace('Z', '+00:00'))
        parsed = date.fromisoformat(value[:10])
    except ValueError:
        raise ValueError('Evidence needs an ISO observation date.') from None
    if parsed > date.today():
        raise ValueError('Evidence observation date cannot be in the future.')
    return value


def local_body(root, relative):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError('Evidence body_file must be relative to its input directory.')
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Evidence body_file escapes its input directory.')
    if path.stat().st_size > MAX_BODY:
        raise ValueError('Evidence response exceeds the body size limit.')
    return path.read_bytes()


def input_object(path):
    if Path(path).stat().st_size > MAX_BODY:
        raise ValueError('Input JSON exceeds the size limit.')
    value = read_json(path)
    if not isinstance(value, dict):
        raise ValueError('Expected a JSON object.')
    return value


def source_text(body, encoding='utf-8'):
    try:
        text = body.decode(encoding, errors='replace')
    except LookupError:
        raise ValueError('Unsupported evidence encoding.') from None
    soup = BeautifulSoup(text, 'html.parser')
    for node in soup.find_all(['script', 'style', 'template', 'textarea', 'noscript']):
        node.decompose()
    for node in list(soup.find_all(attrs={'hidden': True})) + list(soup.find_all(attrs={'aria-hidden': 'true'})):
        if node.parent is not None:
            node.decompose()
    return soup, normalized(soup.get_text(' ', strip=True))


def empty_item(identifier, url, question, scope):
    return {'id': identifier, 'url': url, 'scope': scope, 'question': question,
            'state': 'unknown', 'observation': '', 'evidence_refs': [],
            'priority': 'P2', 'action': '', 'acceptance': '', 'na_reason': ''}


def inventory(snapshot_path, max_claims=100):
    if not 1 <= max_claims <= 500:
        raise ValueError('Claim candidate limit must be 1..500.')
    snapshot_path = Path(snapshot_path).resolve()
    snapshot = input_object(snapshot_path)
    if snapshot.get('schema_version') != SCHEMA_VERSION or snapshot.get('kind') != 'technical_snapshot':
        raise ValueError('Trust review requires a seo-yandex technical snapshot.')
    website = clean_url(snapshot['project']['website'])
    if not isinstance(snapshot.get('pages'), list) or len(snapshot['pages']) > 1000:
        raise ValueError('Snapshot pages must be a bounded list.')
    timestamp = snapshot.get('source', {}).get('collected_at') or snapshot.get('created_at')
    if timestamp:
        observed_date(timestamp)
    pages, candidates, evidence, copies, excluded = [], [], [], {}, []
    observed = {clean_url(p['requested_url']): p for p in snapshot['pages']}
    seen = set()
    candidate_total = 0
    for row in snapshot['pages']:
        url = clean_url(row.get('url') or row['requested_url'])
        if url in seen:
            continue
        seen.add(url)
        status = row.get('final_status') or row.get('status')
        if not (status == 200 and row.get('html_available')) and Path(urlsplit(url).path).suffix.lower() in (
                '.txt', '.xml', '.json', '.pdf', '.csv', '.css', '.js', '.mp4', '.webm', '.png', '.jpg', '.svg'):
            excluded.append({'url': url, 'http_status': status, 'reason': 'non_html_resource_not_a_content_page'})
            continue
        page = {'url': url, 'http_status': status,
                'observed_at': timestamp, 'available': False, 'word_count': None,
                'policy_links': [], 'contact_links': [], 'claims_detected': 0}
        pages.append(page)
        if page['http_status'] != 200 or not row.get('html_available') or not row.get('body_file'):
            page['limitation'] = 'HTML не наблюдался успешно; качество и отсутствие сигналов не установлены.'
            continue
        body = local_body(snapshot_path.parent, row['body_file'])
        digest = sha(body)
        if not row.get('body_sha256') or row['body_sha256'] != digest:
            raise ValueError('Snapshot body hash is absent or does not match the evidence file.')
        soup, text = source_text(body, row.get('decoded_charset') or 'utf-8')
        page.update(available=True, body_sha256=digest, word_count=len(WORD_RE.findall(text)),
                    text_excerpt=text[:1200], extraction='static_html_not_computed_visibility')
        copies['evidence/' + digest + '.txt'] = body
        page['evidence_file'] = 'evidence/' + digest + '.txt'
        for a in soup.find_all('a', href=True):
            href = str(a['href'])
            label = normalized(a.get_text(' ', strip=True))
            if href.lower().startswith(('tel:', 'mailto:')):
                page['contact_links'].append({'href': href, 'label': label})
            if POLICY_RE.search(label + ' ' + href):
                try:
                    target = clean_url(urljoin(url, href))
                except ValueError:
                    continue
                target_row = observed.get(target, {})
                page['policy_links'].append({'url': target, 'label': label,
                    'http_status': target_row.get('final_status') or target_row.get('status'),
                    'content_verified': False})
        # A candidate is a cue for review, never proof or an automatic contradiction.
        fragments = dict.fromkeys(normalized(s) for s in soup.stripped_strings)
        for fragment in fragments:
            if len(fragment) < 12 or not CLAIM_RE.search(fragment):
                continue
            candidate_total += 1
            page['claims_detected'] += 1
            if len(candidates) >= max_claims:
                continue
            identifier = 'claim-' + sha((url + '\n' + fragment).encode())[:20]
            evidence_id = 'html-' + identifier.removeprefix('claim-')
            # Long fragments remain exact excerpts, with explicit truncation.
            quote = fragment[:1200]
            candidates.append({'id': identifier, 'url': url, 'quote': quote,
                'quote_truncated': len(fragment) > len(quote), 'evidence_ref': evidence_id})
            evidence.append({'id': evidence_id, 'source': url, 'observed_at': timestamp,
                'kind': 'site_statement', 'quote': quote, 'confidence': 'high',
                'evidence_file': page['evidence_file'], 'body_sha256': digest,
                'verification': 'captured_site_statement_not_verified_truth'})
    return {'website': website, 'snapshot_sha256': sha(snapshot_path.read_bytes()),
            'snapshot_observed_at': timestamp, 'pages': pages, 'excluded_resources': excluded, 'claim_candidates': candidates,
            'candidate_coverage': {'detected': candidate_total, 'included': len(candidates),
                                   'truncated': candidate_total > len(candidates)},
            'evidence': evidence}, copies


def review_template(data, profile, market, focus):
    items = []
    if focus in ('all', 'page'):
        for page in data['pages']:
            for key, question in PAGE_CHECKS:
                items.append(empty_item('page-' + sha(page['url'].encode())[:16] + '-' + key,
                                        page['url'], question, 'page'))
    if focus in ('all', 'reputation'):
        for key, question in DOMAIN_CHECKS:
            items.append(empty_item('domain-' + key, data['website'], question, 'reputation'))
    if focus in ('all', 'claims'):
        for candidate in data['claim_candidates']:
            item = empty_item(candidate['id'], candidate['url'], candidate['quote'], 'claims')
            item['evidence_refs'] = [candidate['evidence_ref']]
            item['claim_context'] = {key: '' for key in CLAIM_CONTEXT}
            items.append(item)
    return {'schema_version': REVIEW_SCHEMA, 'website': data['website'],
            'snapshot_sha256': data['snapshot_sha256'], 'profile': profile,
            'market': market, 'focus': focus, 'evidence': [], 'items': items}


def apply_review(template, review_path, data, copies):
    review_path = Path(review_path).resolve()
    review = input_object(review_path)
    for key in ('schema_version', 'website', 'snapshot_sha256', 'profile', 'market', 'focus'):
        if review.get(key) != template[key]:
            raise ValueError('Review context does not match the exact snapshot/profile/market/focus.')
    evidence = {e['id']: e for e in data['evidence']}
    external = review.get('evidence', [])
    if not isinstance(external, list) or len(external) > 200:
        raise ValueError('Review evidence must be a list with at most 200 entries.')
    for raw in external:
        if not isinstance(raw, dict):
            raise ValueError('Review evidence entries must be objects.')
        identifier = raw.get('id')
        if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', identifier) or identifier in evidence:
            raise ValueError('Evidence identifiers must be unique and nonempty.')
        source = raw.get('source')
        if not isinstance(source, str):
            raise ValueError('Evidence source must be an HTTP(S) URL without credentials.')
        if source.startswith('document:'):
            if not source.removeprefix('document:').strip() or not raw.get('body_file') or raw.get('kind') not in (
                    'business_record', 'user_provided', 'rendered_observation', 'functional_test'):
                raise ValueError('Document evidence needs a supplied body file and an appropriate source kind.')
        else:
            clean_url(source)  # syntax/credentials only; this command makes no HTTP request
        quote = raw.get('quote')
        if not isinstance(quote, str) or not normalized(quote) or len(quote) > 8000:
            raise ValueError('Evidence needs a nonempty, bounded exact quote.')
        if raw.get('kind') not in KINDS or raw.get('confidence') not in ('high', 'medium', 'low'):
            raise ValueError('Evidence kind/confidence is invalid.')
        item = {k: raw[k] for k in ('id', 'source', 'quote', 'kind', 'confidence')}
        item['observed_at'] = observed_date(raw.get('observed_at'))
        item['verification'] = 'reviewer_supplied_source_not_fetched_by_cli'
        if item['kind'] == 'independent_source':
            source_host = urlsplit(source).hostname.removeprefix('www.')
            site_host = urlsplit(data['website']).hostname.removeprefix('www.')
            if source_host == site_host or source_host.endswith('.' + site_host) or site_host.endswith('.' + source_host):
                raise ValueError('A site cannot be its own independent source.')
        if raw.get('body_file'):
            body = local_body(review_path.parent, raw['body_file'])
            _, text = source_text(body, raw.get('encoding') or 'utf-8')
            if normalized(quote) not in text:
                raise ValueError('Evidence quote was not found in its captured body file.')
            digest = sha(body)
            target = 'evidence/' + digest + '.txt'
            copies[target] = body
            item.update(evidence_file=target, body_sha256=digest,
                        encoding=raw.get('encoding') or 'utf-8',
                        verification='quote_in_supplied_capture_not_independent_truth_check')
        evidence[identifier] = item
    items = {i['id']: i for i in template['items']}
    seen = set()
    rows = review.get('items', [])
    if not isinstance(rows, list) or len(rows) > len(items):
        raise ValueError('Review items must match the generated checklist.')
    for raw in rows:
        if not isinstance(raw, dict) or raw.get('id') not in items or raw['id'] in seen:
            raise ValueError('Unknown or duplicate review item.')
        seen.add(raw['id'])
        target = items[raw['id']]
        if raw.get('url') != target['url']:
            raise ValueError('Review item URL does not match the generated checklist.')
        state = raw.get('state')
        refs = raw.get('evidence_refs', [])
        if state not in STATES or not isinstance(refs, list) or any(not isinstance(r, str) or r not in evidence for r in refs):
            raise ValueError('Review state or evidence references are invalid.')
        for key in ('observation', 'action', 'acceptance', 'na_reason'):
            if not isinstance(raw.get(key, ''), str) or len(raw.get(key, '')) > 8000:
                raise ValueError('Review text fields must be bounded strings.')
        if state in ('pass', 'partial', 'fail') and (not refs or not normalized(raw.get('observation', ''))):
            raise ValueError('Assessed criteria require evidence and an explicit interpretation.')
        if state in ('partial', 'fail') and not all(normalized(raw.get(k, '')) for k in ('action', 'acceptance')):
            raise ValueError('Findings require an action and an acceptance criterion.')
        if state == 'na' and not normalized(raw.get('na_reason', '')):
            raise ValueError('N/A requires a contextual reason, not unavailable evidence.')
        if state == 'pass' and target['id'] in ('domain-identity', 'domain-reputation', 'domain-credentials'):
            allowed_kinds = ('independent_source',) if target['id'] == 'domain-reputation' else ('independent_source', 'business_record')
            if not any(evidence[r]['kind'] in allowed_kinds for r in refs):
                raise ValueError('External identity/reputation/credentials need evidence beyond site self-description.')
        if raw.get('priority', 'P2') not in ('P1', 'P2', 'P3'):
            raise ValueError('Finding priority must be P1/P2/P3.')
        if target['scope'] == 'claims':
            context = raw.get('claim_context', target['claim_context'])
            if not isinstance(context, dict) or set(context) - set(CLAIM_CONTEXT):
                raise ValueError('Claim context fields must match the generated ledger.')
            if any(not isinstance(v, str) or len(v) > 2000 for v in context.values()):
                raise ValueError('Claim context values must be bounded strings.')
            for key in ('review_due', 'expires_on'):
                if context.get(key):
                    try:
                        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', context[key]):
                            raise ValueError('incomplete date')
                        date.fromisoformat(context[key])
                    except ValueError:
                        raise ValueError('Claim review/expiry dates need an explicit ISO year-month-day.') from None
            if state == 'pass' and not any(r not in {c['evidence_ref'] for c in data['claim_candidates']} for r in refs):
                raise ValueError('Claim approval needs support beyond the captured assertion itself.')
            target['claim_context'] = {key: context.get(key, '') for key in CLAIM_CONTEXT}
        target.update({k: raw.get(k, '') for k in ('observation', 'action', 'acceptance', 'na_reason')})
        target.update(state=state, evidence_refs=refs, priority=raw.get('priority', 'P2'))
    # A failed fetch cannot become a completed page inspection from self-description alone.
    unavailable = {p['url'] for p in data['pages'] if not p['available']}
    for item in items.values():
        if item['scope'] == 'page' and item['url'] in unavailable and item['state'] in ('pass', 'partial', 'fail'):
            if not any(evidence[r]['kind'] in ('rendered_observation', 'functional_test') for r in item['evidence_refs']):
                raise ValueError('Unavailable page inspection needs actual rendered/test evidence.')
    template['items'] = list(items.values())
    data['evidence'] = list(evidence.values())
    return sha(review_path.read_bytes())


def review_coverage(items):
    states = Counter(item['state'] for item in items)
    applicable = len(items) - states['na']
    assessed = sum(states[state] for state in ('pass', 'partial', 'fail'))
    return {'states': {state: states[state] for state in STATES},
            'assessed': assessed, 'applicable': applicable,
            'assessed_percent': round(assessed * 100 / applicable, 1) if applicable else None}


def validate_full_audit_review(result):
    """Require a disposition for every criterion in the declared offline review."""
    digest = result.get('review_sha256')
    if (result.get('schema_version') != REVIEW_SCHEMA or result.get('kind') != 'trust_review'
            or result.get('focus') != 'all' or not isinstance(digest, str)
            or not re.fullmatch(r'[0-9a-f]{64}', digest)):
        raise ValueError('Для полного аудита запусти trust-audit с --focus all и заполненным --review.')
    template = review_template(result, result['profile'], result['market'], 'all')
    identity = lambda item: (item['id'], item['url'], item['scope'])
    actual = [identity(item) for item in result['items']]
    expected = {identity(item) for item in template['items']}
    if len(actual) != len(expected) or set(actual) != expected:
        raise ValueError('В ведомости доверия пропущены, заменены или продублированы строки шаблона.')
    evidence = {entry['id'] for entry in result['evidence']}
    fields = {
        'unknown': ('observation', 'action'),
        'na': ('na_reason',),
        'pass': ('observation',),
        'partial': ('observation', 'action', 'acceptance'),
        'fail': ('observation', 'action', 'acceptance'),
    }
    for item in result['items']:
        state = item['state']
        if state not in fields:
            raise ValueError('В ведомости доверия есть неизвестный статус строки.')
        if any(not isinstance(item.get(key), str) or not item[key].strip() for key in fields[state]):
            raise ValueError(f'В строке {item["id"]} ведомости доверия заполни {", ".join(fields[state])}. '
                             'Для unknown укажи причину и нужное доказательство, для na — причину неприменимости.')
        if state in ('pass', 'partial', 'fail'):
            refs = item['evidence_refs']
            if not refs or not set(refs) <= evidence:
                raise ValueError(f'В строке {item["id"]} ведомости доверия укажи доказательство.')
    coverage = review_coverage(result['items'])
    if result['coverage'] != coverage:
        raise ValueError('Счётчики ведомости доверия не совпадают со статусами строк.')
    candidates = result['candidate_coverage']
    detected, included = candidates['detected'], candidates['included']
    if (included != len(result['claim_candidates']) or detected < included
            or candidates['truncated'] != (detected > included)):
        raise ValueError('Охват кандидатов в обещания не совпадает с ведомостью.')
    return coverage


def trust_audit(snapshot_path, output, profile, market, focus='all', review_path=None, max_claims=100):
    if profile not in PROFILES or focus not in ('all', 'page', 'reputation', 'claims'):
        raise ValueError('Unsupported trust profile or focus.')
    if not isinstance(market, str) or not market.strip() or len(market) > 100:
        raise ValueError('Declare a bounded market/audience label.')
    data, copies = inventory(snapshot_path, max_claims)
    template = review_template(data, profile, market, focus)
    review_hash = apply_review(template, review_path, data, copies) if review_path else None
    coverage = review_coverage(template['items'])
    counts = coverage['states']
    eligible, reviewed = coverage['applicable'], coverage['assessed']
    result = {'schema_version': REVIEW_SCHEMA, 'kind': 'trust_review', 'created_at': now(),
        'website': data['website'], 'profile': profile, 'market': market, 'focus': focus,
        'status': 'needs_review' if counts['unknown'] or not template['items'] else 'reviewed',
        'snapshot_sha256': data['snapshot_sha256'], 'snapshot_observed_at': data['snapshot_observed_at'],
        'review_sha256': review_hash, 'coverage': coverage,
        'pages': data['pages'], 'excluded_resources': data['excluded_resources'], 'claim_candidates': data['claim_candidates'],
        'candidate_coverage': data['candidate_coverage'], 'items': template['items'], 'evidence': data['evidence'],
        'limitations': ['Нет рейтинга E-E-A-T, прогноза позиций или вероятности ИИ-цитирования.',
            'Статический HTML не подтверждает внешний вид, доставку формы или истинность обещаний.',
            'Ссылки на документы не означают, что документы проверены. Независимость источника требует проверки.',
            'Внешние свидетельства предоставлены проверяющим; CLI не выполняет поиск и не проверяет их по сети.',
            'Покрытие — доля рассмотренных критериев выбранного профиля, не оценка качества сайта.',
            'Числа, первое лицо и фотографии — повод проверить происхождение, а не доказательство опыта.']}
    out = new_output(output)
    (out / 'evidence').mkdir()
    for relative, body in copies.items():
        (out / relative).write_bytes(body)
    write_json(out / 'trust-review.json', result)
    # Ready to edit/reuse, with the original imported evidence retained and rebased.
    auto_ids = {c['evidence_ref'] for c in result['claim_candidates']}
    template['evidence'] = [dict(e, body_file=e['evidence_file']) if e.get('evidence_file') else dict(e)
                            for e in result['evidence'] if e['id'] not in auto_ids]
    write_json(out / 'review-template.json', template)
    with (out / 'actions.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['id', 'url', 'scope', 'state', 'priority', 'observation', 'action', 'acceptance'],
                                extrasaction='ignore', delimiter=';')
        writer.writeheader()
        writer.writerows(i for i in result['items'] if i['state'] in ('partial', 'fail'))
    with (out / 'claims-ledger.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        fields = ['id', 'url', 'quote', 'state', *CLAIM_CONTEXT, 'evidence_refs', 'observation', 'action', 'acceptance']
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore', delimiter=';')
        writer.writeheader()
        for item in result['items']:
            if item['scope'] == 'claims':
                writer.writerow({**item, **item['claim_context'], 'quote': item['question'],
                                 'evidence_refs': ', '.join(item['evidence_refs'])})
    lines = ['# Доверие, репутация и обещания', '', data['website'], '',
        f"Профиль: {profile}; рынок: {market}; фокус: {focus}.", PROFILE_HINTS[profile], '',
        f"Дата исходного снимка: {data['snapshot_observed_at'] or 'не установлена'}; отчёт: {result['created_at']}.",
        f"Статус: {result['status']}; рассмотрено {reviewed} из {eligible} применимых критериев; неизвестно: {counts['unknown']}.", '',
        'Оценки ниже — интерпретации проверяющего с указанными источниками; отдельного рейтинга поисковой системы нет.', '',
        '## Наблюдения в сохранённом HTML', '']
    for page in data['pages']:
        lines += [f"- {md(page['url'])}: HTTP {page['http_status']}; HTML наблюдался: {page['available']}; слов: {page['word_count']}. "
                  f"Ссылок на документы: {len(page['policy_links'])}; кандидатов-обещаний: {page['claims_detected']}."]
    if data['excluded_resources']:
        lines += ['Не оценены как контентные страницы: ' + md(', '.join(p['url'] for p in data['excluded_resources']))]
    lines += ['', '## Проверка критериев', '']
    for item in sorted(result['items'], key=lambda i: (i['state'] not in ('fail', 'partial'), i['priority'], i['id'])):
        lines += [f"### {item['id']} / {item['state']} / {item['priority']}", '', md(item['url']), '', md(item['question']),
            '', md(item['observation'] or 'Не проверено; отсутствие данных не является ошибкой сайта.'),
            'Источники: ' + ', '.join(item['evidence_refs']),
            'Действие: ' + md(item['action']), 'Приёмка: ' + md(item['acceptance'])]
        if item['state'] == 'na':
            lines += ['Причина неприменимости: ' + md(item['na_reason'])]
        if item.get('claim_context'):
            lines += ['Контекст обещания: ' + md('; '.join(k + ': ' + v for k, v in item['claim_context'].items() if v))]
        lines.append('')
    lines += ['## Источники и границы подтверждения', '']
    for e in result['evidence']:
        lines += [f"- {e['id']}: {md(e['source'])}; {e['observed_at']}; {e['kind']}; {e['verification']}. Цитата: {md(e['quote'])}"]
    lines += ['', '## Ограничения', ''] + ['- ' + s for s in result['limitations']]
    if data['candidate_coverage']['truncated']:
        lines += ['- Список кандидатов ограничен: ' + str(data['candidate_coverage'])]
    (out / 'REPORT.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    write_json(out / 'manifest.json', {'tool': 'seo-yandex', 'kind': 'trust_review', 'schema_version': REVIEW_SCHEMA,
        'snapshot_sha256': data['snapshot_sha256'], 'review_sha256': review_hash, 'network_requests': 0,
        'files': ['trust-review.json', 'review-template.json', 'actions.csv', 'claims-ledger.csv', 'REPORT.md'] + sorted(copies)})
    return result


def expert_interview(output, profile, topic, input_path=None):
    if profile not in PROFILES or not isinstance(topic, str) or not topic.strip() or len(topic) > 500:
        raise ValueError('Declare an interview profile and a bounded topic.')
    questions = [{'id': key, 'question': question} for key, question in QUESTIONS]
    answers = []
    input_hash = None
    if input_path:
        raw = input_object(input_path)
        if raw.get('schema_version') != INTERVIEW_SCHEMA or raw.get('topic') != topic or raw.get('profile') != profile:
            raise ValueError('Interview notes must match the exact schema/topic/profile.')
        rows = raw.get('answers', [])
        if not isinstance(rows, list) or len(rows) > len(QUESTIONS):
            raise ValueError('Interview answers must match the question set.')
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or row.get('question_id') not in dict(QUESTIONS) or row['question_id'] in seen:
                raise ValueError('Unknown or duplicate interview question.')
            seen.add(row['question_id'])
            text = row.get('answer', '')
            if not isinstance(text, str) or len(text) > 12000:
                raise ValueError('Interview answer must be bounded text.')
            refs = row.get('evidence_refs', [])
            if not isinstance(refs, list) or any(not isinstance(r, str) or len(r) > 500 for r in refs):
                raise ValueError('Interview evidence references must be bounded strings.')
            if text.strip():
                answers.append({'question_id': row['question_id'], 'answer': text, 'evidence_refs': refs,
                                'evidence_status': 'user_provided_not_independently_verified'})
        input_hash = sha(Path(input_path).read_bytes())
    result = {'schema_version': INTERVIEW_SCHEMA, 'kind': 'expert_interview', 'created_at': now(),
        'profile': profile, 'topic': topic, 'context': PROFILE_HINTS[profile], 'questions': questions,
        'answers': answers, 'unanswered': [q['id'] for q in questions if q['id'] not in {a['question_id'] for a in answers}],
        'input_sha256': input_hash, 'publication_ready': False,
        'limitation': 'Ответы — слова предоставившего их человека. Истинность, права на публикацию и квалификация не установлены.'}
    out = new_output(output)
    write_json(out / 'interview.json', result)
    write_json(out / 'answers-template.json', {'schema_version': INTERVIEW_SCHEMA, 'profile': profile,
        'topic': topic, 'answers': [{'question_id': q['id'], 'answer': '', 'evidence_refs': []} for q in questions]})
    lines = ['# Интервью с экспертом', '', md(topic), '', PROFILE_HINTS[profile], '',
             'В беседе выбирай 2–4 подходящих вопроса и задавай по одному. Не придумывай ответы и не публикуй их автоматически.', '']
    by_id = {a['question_id']: a for a in answers}
    for q in questions:
        lines += ['## ' + q['id'], '', q['question'], '']
        if q['id'] in by_id:
            answer = by_id[q['id']]
            lines += [md(answer['answer']), '', 'Статус: user_provided_not_independently_verified.',
                      'Ссылки/артефакты со слов собеседника: ' + md(', '.join(answer['evidence_refs'])), '']
        else:
            lines += ['Ответ пока не получен.', '']
    lines += [result['limitation'], '']
    (out / 'REPORT.md').write_text('\n'.join(lines), encoding='utf-8')
    return result
