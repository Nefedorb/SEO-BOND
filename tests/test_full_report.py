import json

import pytest

from seo_full_report import BLOCKS, COVERAGE, CONVERSIONS, NEXT, TARGETS, TRUST, full_report


SITE = 'https://example.com/'


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


@pytest.fixture
def audit(tmp_path):
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    save(evidence / 'snapshot.json', {'project': {'website': SITE}})
    (tmp_path / 'draft.md').write_text(
        f'# Аудит\n\n## Для владельца\n\n1. Вывод.\n\n## Техника\n\n'
        f'Сайт ответил.\n\n## {TRUST}\n\nОценка ограничена открытыми сведениями.\n',
        encoding='utf-8',
    )
    checks = {key: {'status': 'not_provided', 'result': 'Данные не переданы.'} for key in BLOCKS}
    checks['technical'] = {'status': 'measured', 'result': 'Получен HTTP-ответ.',
                           'section': 'Техника', 'files': ['evidence/snapshot.json']}
    checks['trust']['section'] = TRUST
    for key in ('metrica', 'gsc'):
        checks[key] = {'status': 'not_connected', 'result': 'Источник не подключён к проекту.'}
    return tmp_path, dict(schema='seo-bond/full-report/1', website=SITE, draft='draft.md',
                          evidence_dirs=['evidence'], checks=checks, actions=[{
                              'title': 'Сверить страницу', 'url': SITE, 'check': 'technical',
                              'basis': 'Технический снимок', 'acceptance': 'Получен HTTP 200.',
                          }])


def test_full_report_discloses_unconnected_sources_and_guards_pdf_input(audit):
    tmp, config = audit
    manifest = tmp / 'coverage.json'
    save(manifest, config)
    full_report(manifest, output=tmp / 'out')
    report = tmp / 'out/REPORT.md'
    markdown = report.read_text(encoding='utf-8')
    assert markdown.index(COVERAGE) < markdown.index('## Техника')
    assert '| Яндекс Метрика | Не подключено |' in markdown
    assert '| Google Search Console | Не подключено |' in markdown
    assert f'## {NEXT}' in markdown and 'Получен HTTP 200.' in markdown
    assert full_report(manifest, report=report)['valid']
    report.write_text(markdown.replace('## Техника\n\nСайт ответил.',
                                       '## Другой раздел\n\n```\n## Техника\n```'), encoding='utf-8')
    with pytest.raises(ValueError, match='пустую главу'):
        full_report(manifest, report=report)
    report.write_text(markdown.replace('Не подключено', 'Проверено', 1), encoding='utf-8')
    with pytest.raises(ValueError, match='изменена глава'):
        full_report(manifest, report=report)


def test_unreported_results_and_omitted_source_are_caught(audit):
    tmp, config = audit
    manifest = tmp / 'coverage.json'
    del config['checks']['gsc']
    save(manifest, config)
    with pytest.raises(ValueError, match='gsc'):
        full_report(manifest, output=tmp / 'out')
    config['checks']['gsc'] = {'status': 'out_of_scope', 'result': 'Пропущено по заданию.'}
    save(tmp / 'evidence/diagnosis.json', {})
    save(manifest, config)
    with pytest.raises(ValueError, match='diagnosis.json'):
        full_report(manifest, output=tmp / 'out')
    assert not (tmp / 'out').exists()


def test_hidden_landings_unknown_index_and_real_zero_survive_rendering(audit):
    tmp, config = audit
    manifest = tmp / 'coverage.json'
    for key, name, section in [('conversions', 'conversions.json', CONVERSIONS),
                               ('targets', 'growth.json', TARGETS)]:
        config['checks'][key] = dict(status='partial', result='Ограниченный охват.',
                                     section=section, files=['evidence/' + name])
    summary = dict(website=SITE, source='yandex_organic', schema='seo-bond/conversions/1',
                   begin='2026-11-25', end='2026-12-22', clicks=None, confirmed=None,
                   sessions=19, visible_sessions=0, execution_status='partial',
                   pages=[], goals={'1': {'name': 'Мессенджер', 'visits': 0, 'reaches': 0}},
                   warnings=['Входы скрыты.'])
    save(tmp / 'evidence/conversions.json', summary)
    page = dict(url=SITE, format='Услуга', intent='Аренда', expected='yes',
                status=200, index='unknown', current=None)
    save(tmp / 'evidence/growth.json', dict(website=SITE, pages=[page], warnings=[],
         formats=[dict(format='Услуга', pages=1, measured=0, clicks=None)]))
    save(manifest, config)
    full_report(manifest, output=tmp / 'out')
    result = (tmp / 'out/REPORT.md').read_text(encoding='utf-8')
    assert '| 0 из 19 | — |' in result
    assert '| Яндекс | Мессенджер | 0 | 0 |' in result
    assert '| 200 | Неизвестно | — |' in result
    assert 'Входы скрыты.' in result
    summary['website'] = 'https://different.example/'
    save(tmp / 'evidence/conversions.json', summary)
    with pytest.raises(ValueError, match='другому сайту'):
        full_report(manifest, output=tmp / 'second')
