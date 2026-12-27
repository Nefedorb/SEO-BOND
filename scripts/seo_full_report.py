"""Assemble and verify the evidence coverage of a full SEO-BOND report."""
import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit

from seo_core import new_output, read_json, write_json


SCHEMA = 'seo-bond/full-report/1'
BLOCKS = {
    'technical': 'Техника и обход', 'index': 'Индексация',
    'webmaster': 'Яндекс Вебмастер', 'metrica': 'Яндекс Метрика',
    'gsc': 'Google Search Console', 'ga4': 'Google Analytics (GA4)',
    'wordstat': 'Яндекс Wordstat', 'content': 'Содержание и посадочные',
    'local': 'Локальная видимость и репутация', 'trust': 'ЭПОС и E-E-A-T',
    'speed': 'Лабораторная скорость', 'crux': 'Полевые Web Vitals',
    'conversions': 'Входы и обращения', 'targets': 'Карта целевых страниц',
    'diagnostics': 'Динамика поисковых кликов', 'recheck': 'Приёмка и повторный замер',
    'catalog': 'Каталог и фильтры', 'logs': 'Логи роботов', 'cms': 'Реестр CMS',
}
STATUSES = {
    'measured': 'Проверено', 'partial': 'Частично',
    'not_connected': 'Не подключено', 'access_required': 'Требуется доступ',
    'not_provided': 'Нет входных данных', 'error': 'Ошибка получения данных',
    'out_of_scope': 'Вне задания', 'not_applicable': 'Неприменимо',
}
NATIVE_FILES = {
    'snapshot.json', 'diff.json', 'growth.json', 'visibility.json', 'conversions.json',
    'gsc.json', 'inspection.json', 'insights.json', 'diagnosis.json', 'recheck.json',
    'catalog.json', 'batch.json', 'metrica-summary.json', 'metrica-comparison.json',
    'wordstat.json', 'performance.json', 'trust-review.json', 'interview.json',
}
COVERAGE = 'Охват аудита и подключения'
CONVERSIONS = 'Поисковые входы и обращения'
TARGETS = 'Карта целевых страниц'
NEXT = 'Три следующих действия'
TRUST = 'Доверие · ЭПОС Яндекса и E-E-A-T Google'


def required_text(value, label):
    if not isinstance(value, str) or not value.strip() or '\n' in value or '\r' in value:
        raise ValueError(f'Заполни поле {label} одной строкой.')
    return value.strip()


def local_path(root, value, directory=False):
    path = (root / required_text(value, 'путь')).resolve()
    if not path.is_relative_to(root) or not (path.is_dir() if directory else path.is_file()):
        raise ValueError('Укажи существующий путь относительно папки манифеста.')
    return path


def render_cell(value):
    if value is None:
        return '—'
    return re.sub(r'([\\|`\[\]*_<>])', r'\\\1', ' '.join(str(value).split()))


def table(headers, rows):
    def line(values):
        return '| ' + ' | '.join(render_cell(value) for value in values) + ' |'
    return '\n'.join([line(headers), line(['---'] * len(headers)), *(line(row) for row in rows)])


def headings(markdown):
    """Return sections under real level-two Markdown headings, excluding fenced code."""
    sections = {}
    current = None
    fence = None
    for line in markdown.splitlines():
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif (marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                  and not marker[2].strip()):
                fence = None
        if fence is None and (heading := re.match(r'^##[ \t]+(.+?)\s*$', line)):
            current = heading[1]
            if current in sections:
                raise ValueError(f'Заголовок главы повторяется — {current}.')
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {key: '\n'.join(lines).strip() for key, lines in sections.items()}


def expected_blocks(manifest_path):
    path = Path(manifest_path).resolve()
    root = path.parent
    config = read_json(path)
    if config.get('schema') != SCHEMA:
        raise ValueError('Укажи схему seo-bond/full-report/1.')
    website = required_text(config.get('website'), 'website')
    url = urlsplit(website)
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
        raise ValueError('Укажи HTTP(S) адрес проекта.')
    checks = config['checks']
    if not isinstance(checks, dict) or set(BLOCKS) - checks.keys():
        missing = ', '.join(sorted(set(BLOCKS) - checks.keys())) if isinstance(checks, dict) else 'checks'
        raise ValueError(f'Укажи статус каждой проверки. Пропущено — {missing}.')
    roots = config['evidence_dirs']
    if not isinstance(roots, list) or not roots:
        raise ValueError('Укажи папки доказательств, которые участвовали в аудите.')
    detected = set()
    for directory in roots:
        for candidate in local_path(root, directory, directory=True).rglob('*.json'):
            if candidate.name in NATIVE_FILES:
                detected.add(local_path(root, candidate.relative_to(root).as_posix()))
    paths = {}
    coverage_rows = []
    substantive = {}
    for key, row in checks.items():
        title = BLOCKS.get(key) or required_text(row.get('label'), f'{key}.label')
        status = row.get('status')
        if status not in STATUSES:
            raise ValueError(f'Неизвестный статус проверки {key}.')
        outcome = required_text(row.get('result'), f'{key}.result')
        names = row.get('files', [])
        if not isinstance(names, list):
            raise ValueError(f'{key}.files должен быть списком путей.')
        files = [local_path(root, name) for name in names]
        paths[key] = files
        section = row.get('section')
        if status in ('measured', 'partial'):
            if not files:
                raise ValueError(f'Укажи доказательства результата {key}.')
            substantive[key] = required_text(section, f'{key}.section')
        if key == 'trust':
            if section != TRUST:
                raise ValueError(f'Добавь главу «{TRUST}» и укажи её в строке trust.')
            substantive[key] = TRUST
        coverage_rows.append((title, STATUSES[status], outcome,
                              section or ', '.join(file.relative_to(root).as_posix() for file in files) or '—'))
    missing_files = detected - {file for group in paths.values() for file in group}
    if missing_files:
        names = ', '.join(sorted(file.relative_to(root).as_posix() for file in missing_files))
        raise ValueError(f'У результатов нет строки охвата — {names}.')
    blocks = {
        COVERAGE: table(('Проверка', 'Статус', 'Что известно и где граница', 'Глава или источник'), coverage_rows),
        CONVERSIONS: conversions_block(website, checks['conversions'], paths['conversions']),
        TARGETS: targets_block(website, checks['targets'], paths['targets']),
        NEXT: actions_block(config, checks),
    }
    return config, root, blocks, substantive


def result_files(files, name, website):
    for file in files:
        if file.name == name:
            result = read_json(file)
            if result.get('website') != website:
                raise ValueError(f'Результат {name} относится к другому сайту.')
            yield result


def conversions_block(website, entry, files):
    results = list(result_files(files, 'conversions.json', website))
    if not results:
        if entry['status'] in ('measured', 'partial'):
            raise ValueError('Для результата по входам добавь conversions.json.')
        return render_cell(entry['result'])
    sources = set()
    summary, goal_rows, landings, landing_goals, notes = [], [], [], [], []
    for result in results:
        source = result['source']
        if source not in ('yandex_organic', 'google_organic') or source in sources:
            raise ValueError('Выбери один результат conversions на каждый поисковик.')
        sources.add(source)
        name = 'Яндекс' if source == 'yandex_organic' else 'Google'
        known, total = result['visible_sessions'], result['sessions']
        if not 0 <= known <= total or result.get('schema') != 'seo-bond/conversions/1':
            raise ValueError('Неверные данные об охвате входных страниц.')
        if result.get('execution_status') == 'partial' and entry['status'] == 'measured':
            raise ValueError('Отметь частичную детализацию входов в строке охвата.')
        summary.append((name, f"{result['begin']} — {result['end']}", result['clicks'],
                        f'{known} из {total}', result['confirmed']))
        goal_rows.extend((name, row['name'], row['visits'], row['reaches'])
                         for row in result['goals'].values())
        for page in result['pages']:
            landings.append((name, page['url'], page['clicks'], page['sessions'], page['confirmed']))
            landing_goals.extend(
                (name, page['url'], result['goals'][goal_id]['name'], value['visits'], value['reaches'])
                for goal_id, value in page['goals'].items()
            )
        notes.extend(f'- {name} — {render_cell(warning)}' for warning in result['warnings'])
    parts = [render_cell(entry['result']),
             table(('Поиск', 'Период', 'Клики', 'Входы из визитов', 'Обращения'), summary)]
    if goal_rows:
        parts.append(table(('Поиск', 'Цель', 'Визиты с целью', 'События'), goal_rows))
    if landings:
        parts.append(table(('Поиск', 'URL страницы', 'Клики', 'Визиты', 'Обращения'), landings))
    if landing_goals:
        parts.append(table(('Поиск', 'Входной URL', 'Цель', 'Визиты с целью', 'События'), landing_goals))
    parts.append('Прочерк означает отсутствие измерения или подтверждения. Цели считаются отдельно от обращений.')
    parts.extend(notes)
    return '\n\n'.join(parts)


def targets_block(website, entry, files):
    results = list(result_files(files, 'growth.json', website))
    if not results:
        if entry['status'] in ('measured', 'partial'):
            raise ValueError('Для карты целей добавь growth.json.')
        return render_cell(entry['result'])
    if len(results) != 1:
        raise ValueError('Выбери один актуальный growth.json для карты.')
    result = results[0]
    pages = [page for page in result['pages'] if page['format'] or page['intent'] or page['expected'] == 'yes']
    formats = []
    for row in result['formats']:
        matches = sum(p['index'] == 'in_sample' for p in pages if p['format'] == row['format'])
        observed = sum(p['index'] != 'unknown' for p in pages if p['format'] == row['format'])
        formats.append((row['format'], row['pages'], observed, matches if observed else None,
                        row['measured'], row['clicks']))
    index_label = {'in_sample': 'В выборке', 'not_in_sample': 'Нет в выборке', 'unknown': 'Неизвестно'}
    rows = [(p['url'].removeprefix(website.rstrip('/')), p['format'], p['intent'], p['status'], index_label[p['index']],
             f"{p['current']['impressions']} / {p['current']['clicks']}" if p.get('current') else None)
            for p in pages]
    parts = [render_cell(entry['result']),
             f'Сайт — {render_cell(website)}. В карте {len(pages)} целевых URL. Совпадение с выборкой и клики проверяются отдельно.']
    if result.get('index_date'):
        parts.append('Дата выгрузки индекса — ' + render_cell(result['index_date']) + '.')
    if windows := result.get('windows'):
        current = windows[0]
        period = f"{current['begin']} — {current['end']}, {current['region']}, {current['timezone']}"
        parts.append('Период кликов и показов — ' + render_cell(period) + '.')
    if formats:
        parts.append(table(('Формат', 'Всего', 'Сверено с выборкой', 'Есть в выборке',
                            'URL с метриками', 'Клики'), formats))
    if rows:
        parts.append(table(('Путь URL', 'Формат', 'Задача страницы', 'HTTP', 'Индекс', 'Показы / клики'), rows))
    parts.extend(f'- {render_cell(warning)}' for warning in result['warnings'])
    return '\n\n'.join(parts)


def actions_block(config, checks):
    actions = config['actions']
    if not isinstance(actions, list) or len(actions) > 3:
        raise ValueError('Укажи до трёх действий.')
    if not actions:
        return render_cell(required_text(config.get('actions_reason'), 'actions_reason'))
    lines = []
    for action in actions:
        check = action['check']
        if check not in checks or checks[check]['status'] not in ('measured', 'partial'):
            raise ValueError('Привяжи действие к проверке с доказательствами.')
        text = [render_cell(required_text(action.get(key), f'actions.{key}'))
                for key in ('title', 'url', 'basis', 'acceptance')]
        lines.append(f'{len(lines)+1}. **{text[0]}** · {text[1]}\n'
                     f'   Основание — {text[2]}\n'
                     f'   Приёмка — {text[3]}')
    return '\n\n'.join(lines)


def verify(markdown, blocks, substantive):
    sections = headings(markdown)
    for title, body in blocks.items():
        if sections.get(title) != body.strip():
            raise ValueError(f'Отсутствует или изменена глава «{title}». Собери отчёт из манифеста.')
    for key, title in substantive.items():
        if not sections.get(title):
            raise ValueError(f'Результат {key} ссылается на отсутствующую или пустую главу «{title}».')


def full_report(manifest, output=None, report=None):
    if (output is None) == (report is None):
        raise ValueError('Укажи либо --output для сборки, либо --report для проверки.')
    config, root, blocks, substantive = expected_blocks(manifest)
    if report:
        markdown = Path(report).read_text(encoding='utf-8-sig')
    else:
        draft = local_path(root, config['draft']).read_text(encoding='utf-8-sig')
        cover_end = list(re.finditer(r'(?m)^##[ \t]+', draft))
        if len(cover_end) < 2:
            raise ValueError('Черновик должен иметь заголовок, первую главу для обложки и основную часть.')
        start = cover_end[1].start()
        fragment = lambda key: f'## {key}\n\n{blocks[key]}\n\n'
        markdown = draft[:start].rstrip() + '\n\n' + fragment(COVERAGE) + fragment(NEXT) + draft[start:].rstrip()
        markdown += '\n\n' + ''.join(fragment(key) for key in (CONVERSIONS, TARGETS))
    verify(markdown, blocks, substantive)
    result = {'valid': True, 'website': config['website'], 'checks': len(config['checks']),
              'sections': list(blocks), 'report_sha256': hashlib.sha256(markdown.encode('utf-8')).hexdigest()}
    if output:
        out = new_output(output)
        (out / 'REPORT.md').write_bytes(markdown.encode('utf-8'))
        write_json(out / 'coverage-check.json', result)
        result['output'] = str(out)
    return result
