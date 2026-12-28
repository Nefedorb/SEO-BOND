"""Assemble and verify the evidence coverage of a full SEO-BOND report."""
import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit

from seo_core import new_output, read_json, write_json


SCHEMA = 'seo-bond/full-report/2'
LEGACY_SCHEMA = 'seo-bond/full-report/1'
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
TRUST_SUMMARY = 'Сводка ведомости доверия'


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


def heading_indexes(lines, level):
    pattern = re.compile(r'^' + '#' * level + r'[ \t]+(.+?)\s*$')
    fence = None
    for index, line in enumerate(lines):
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif (marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                  and not marker[2].strip()):
                fence = None
        if fence is None and (heading := pattern.match(line)):
            yield index, heading[1]


def headings(markdown, level=2):
    lines = markdown.splitlines()
    markers = list(heading_indexes(lines, level))
    sections = {}
    for (start, name), (end, _) in zip(markers, markers[1:] + [(len(lines), '')]):
        if name in sections:
            raise ValueError(f'Заголовок главы повторяется — {name}.')
        sections[name] = '\n'.join(lines[start + 1:end]).strip()
    return sections


def expected_blocks(manifest_path, verifying=False):
    path = Path(manifest_path).resolve()
    root = path.parent
    config = read_json(path)
    schema = config.get('schema')
    if schema != SCHEMA and not (verifying and schema == LEGACY_SCHEMA):
        raise ValueError(f'Для сборки нового отчёта укажи схему {SCHEMA}.')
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
    trust_summary = trust_block(website, checks['trust'], paths, root) if schema == SCHEMA else None
    return config, root, blocks, substantive, trust_summary


def trust_block(website, entry, paths, root):
    if entry['status'] not in ('measured', 'partial'):
        if entry.get('review'):
            raise ValueError('Укажи фактический статус результата проверки доверия.')
        return 'Ведомость доверия не собрана. ' + render_cell(entry['result'])
    from seo_trust import validate_full_audit_review

    if not entry.get('review'):
        raise ValueError('Укажи в trust.review итоговый trust-review.json после ручной проверки.')
    file = local_path(root, entry['review'])
    if file not in paths['trust'] or file.name != 'trust-review.json':
        raise ValueError('Зарегистрируй выбранный trust-review.json в trust.files.')
    result = read_json(file)
    if result.get('website') != website:
        raise ValueError('Ведомость доверия относится к другому сайту.')
    coverage = validate_full_audit_review(result)
    snapshots = {f for f in paths['technical'] + paths['trust'] if f.name == 'snapshot.json'}
    if snapshots and not any(hashlib.sha256(f.read_bytes()).hexdigest() == result['snapshot_sha256']
                             for f in snapshots):
        raise ValueError('Ведомость доверия относится к другому снимку. Зарегистрируй использованный snapshot.json.')
    counts = coverage['states']
    candidates = result['candidate_coverage']
    if entry['status'] == 'measured' and (counts['unknown'] or counts['partial'] or candidates['truncated']):
        raise ValueError('Для частичной оценки доверия или ограниченной выборки укажи trust.status partial.')
    labels = {'pass': 'Подтверждено в проверенной области', 'partial': 'Подтверждено частично',
              'fail': 'Есть несоответствие', 'unknown': 'Нужны доказательства', 'na': 'Неприменимо'}
    return '\n\n'.join([
        f"Разобрано строк — {len(result['items'])}. Применимых — {coverage['applicable']}. "
        f"Есть содержательная оценка — {coverage['assessed']}.",
        table(('Статус', 'Строк'), ((label, counts[state]) for state, label in labels.items())),
        f"Страниц в ведомости — {len(result['pages'])}. "
        f"Фрагментов в ведомости — {candidates['included']} из {candidates['detected']} найденных кандидатов.",
        'Ведомость с доказательствами, причинами неприменимости и запросами — '
        + render_cell(file.relative_to(root).as_posix()) + '.',
    ])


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


def verify(markdown, blocks, substantive, trust_summary):
    sections = headings(markdown)
    for title, body in blocks.items():
        if sections.get(title) != body.strip():
            raise ValueError(f'Отсутствует или изменена глава «{title}». Собери отчёт из манифеста.')
    for key, title in substantive.items():
        if not sections.get(title):
            raise ValueError(f'Результат {key} ссылается на отсутствующую или пустую главу «{title}».')
    if trust_summary is not None and headings(sections[TRUST], level=3).get(TRUST_SUMMARY) != trust_summary:
        raise ValueError('Сводка ведомости доверия отсутствует или изменена. Собери отчёт из манифеста.')


def full_report(manifest, output=None, report=None):
    if (output is None) == (report is None):
        raise ValueError('Укажи либо --output для сборки, либо --report для проверки.')
    config, root, blocks, substantive, trust_summary = expected_blocks(manifest, verifying=report is not None)
    if report:
        markdown = Path(report).read_text(encoding='utf-8-sig')
    else:
        draft = local_path(root, config['draft']).read_text(encoding='utf-8-sig')
        lines = draft.splitlines()
        markers = list(heading_indexes(lines, level=2))
        if len(markers) < 2:
            raise ValueError('Черновик должен иметь заголовок, первую главу для обложки и основную часть.')
        for (_, name), (end, _) in zip(markers, markers[1:] + [(len(lines), '')]):
            if name == TRUST:
                lines[end:end] = ['', f'### {TRUST_SUMMARY}', '', trust_summary, '']
                break
        start = markers[1][0]
        fragment = lambda key: f'## {key}\n\n{blocks[key]}\n\n'
        markdown = '\n'.join(lines[:start]).rstrip() + '\n\n' + fragment(COVERAGE) + fragment(NEXT)
        markdown += '\n'.join(lines[start:]).rstrip()
        markdown += '\n\n' + ''.join(fragment(key) for key in (CONVERSIONS, TARGETS))
    verify(markdown, blocks, substantive, trust_summary)
    result = {'valid': True, 'website': config['website'], 'checks': len(config['checks']),
              'sections': list(blocks), 'report_sha256': hashlib.sha256(markdown.encode('utf-8')).hexdigest()}
    if output:
        out = new_output(output)
        (out / 'REPORT.md').write_bytes(markdown.encode('utf-8'))
        write_json(out / 'coverage-check.json', result)
        result['output'] = str(out)
    return result
