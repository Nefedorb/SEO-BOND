import json

import pytest

from seo_full_report import (BLOCKS, COVERAGE, CONVERSIONS, LEGACY_SCHEMA, NEXT,
                             SCHEMA, TARGETS, TRUST, TRUST_SUMMARY, full_report, headings)
from seo_trust import trust_audit
from test_trust import assessed, external, prepare, save_review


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
    return tmp_path, dict(schema=SCHEMA, website=SITE, draft='draft.md',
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
    assert 'Ведомость доверия не собрана. Данные не переданы.' in markdown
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


@pytest.fixture
def audit_with_trust(audit):
    tmp, config = audit
    snapshot, _, review = prepare(tmp)
    review['evidence'] = [external()]
    for item in review['items']:
        item.update(observation='На снимке нет документа о процессе.',
                    action='Запросить регламент и дату последнего обновления.')
    assessed(review['items'][0])
    review['items'][1].update(state='na', na_reason='Страница справочная, условий заказа на ней нет.')
    review_path = 'evidence/trust/trust-review.json'
    trust_audit(snapshot, tmp / 'evidence/trust', 'local-service', 'ru-SPb',
                review_path=save_review(tmp, review))
    (tmp / 'evidence/snapshot.json').write_bytes(snapshot.read_bytes())
    config['checks']['trust'].update(status='partial', review=review_path, files=[review_path])
    manifest = tmp / 'coverage.json'
    save(manifest, config)
    return tmp, manifest, tmp / review_path


def test_full_report_includes_review_counts_and_checks_pdf_source(audit_with_trust):
    tmp, manifest, review_path = audit_with_trust
    full_report(manifest, output=tmp / 'out')
    report = tmp / 'out/REPORT.md'
    markdown = report.read_text(encoding='utf-8')
    summary = headings(headings(markdown)[TRUST], level=3)[TRUST_SUMMARY]
    data = json.loads(review_path.read_text(encoding='utf-8'))
    assert 'Оценка ограничена открытыми сведениями.' in headings(markdown)[TRUST]
    assert '| Подтверждено в проверенной области | 1 |' in summary
    assert '| Неприменимо | 1 |' in summary
    assert f"| Нужны доказательства | {len(data['items']) - 2} |" in summary
    assert full_report(manifest, report=report)['valid']
    report.write_text(markdown.replace('| Неприменимо | 1 |', '| Неприменимо | 0 |'), encoding='utf-8')
    with pytest.raises(ValueError, match='Сводка ведомости доверия'):
        full_report(manifest, report=report)


@pytest.mark.parametrize(('defect', 'error'), [
    ('missing', 'пропущены'),
    ('unknown', 'нужное доказательство'),
    ('na', 'неприменимости'),
    ('foreign_snapshot', 'другому снимку'),
])
def test_full_report_rejects_unexplained_or_incomplete_trust_review(audit_with_trust, defect, error):
    tmp, manifest, review_path = audit_with_trust
    result = json.loads(review_path.read_text(encoding='utf-8'))
    if defect == 'missing':
        result['items'].pop()
    elif defect == 'unknown':
        next(item for item in result['items'] if item['state'] == 'unknown')['action'] = ''
    elif defect == 'na':
        next(item for item in result['items'] if item['state'] == 'na')['na_reason'] = ''
    else:
        result['snapshot_sha256'] = '0' * 64
    save(review_path, result)
    with pytest.raises(ValueError, match=error):
        full_report(manifest, output=tmp / 'out')
    assert not (tmp / 'out').exists()


def test_legacy_manifest_can_verify_an_archived_report_but_cannot_build_a_new_one(audit):
    tmp, config = audit
    manifest = tmp / 'coverage.json'
    save(manifest, config)
    full_report(manifest, output=tmp / 'out')
    report = tmp / 'out/REPORT.md'
    markdown = report.read_text(encoding='utf-8').replace(
        f'\n\n### {TRUST_SUMMARY}\n\nВедомость доверия не собрана. Данные не переданы.', '')
    report.write_text(markdown, encoding='utf-8')
    config['schema'] = LEGACY_SCHEMA
    save(manifest, config)
    assert full_report(manifest, report=report)['valid']
    with pytest.raises(ValueError, match=SCHEMA):
        full_report(manifest, output=tmp / 'new')
