# Third-party notices

This package includes two unmodified Python helpers from AgriciDaniel/claude-seo,
commit `4b99de2f7de7e7d5247042e5fb5b4ea9368ef734`:

- scripts/parse_html.py -> vendor/claude_seo/parse_html.py
- scripts/url_safety.py -> vendor/claude_seo/url_safety.py

Copyright (c) 2026 agricidaniel. The complete upstream MIT license is preserved
in [vendor/claude_seo/LICENSE](vendor/claude_seo/LICENSE). File hashes and the
source commit are recorded in [upstream.json](upstream.json).

The Codex entrypoint, project adapters, evidence handling, tests and Russian
references were authored for this workspace. No code from AgriciDaniel/codex-seo
or the separately attributed FLOW prompt library is included. The original
Claude installers, hooks, agent profiles and promotional footer are not bundled.

## Trust-review methodology (0.2.0)

The trust/claims/interview implementation, schemas, questions and tests are
original workspace code. No additional third-party code, prompt files, installers,
scorers, numeric rubrics or hooks were vendored for this release. The two MIT
helpers and their pinned hashes remain unchanged.

Research references (reviewed 2026-10-27; links are sources, not runtime dependencies):

- [aaron-marketing-skills](https://github.com/aaron-he-zhu/aaron-marketing-skills),
  Apache-2.0: explicit missing evidence, separation of page/domain review and
  claim provenance. Its 80/40-item catalogs, scorer and registry runtime are not included.
- [superseo-skills](https://github.com/inhouseseo/superseo-skills), Apache-2.0:
  gathering first-party experience and contextual content review. Its detection
  shortcuts, numeric scores and prompt text are not included.
- [seo-geo-audit](https://github.com/dageno-agents/seo-geo-audit), MIT:
  linking buyer decisions to proof. Its directional score is not included.
- [Google helpful-content guidance](https://developers.google.com/search/docs/fundamentals/creating-helpful-content)
  and [Yandex EPOS guidance](https://yandex.ru/support/webmaster/ru/epos): primary
  references for contextual review, not a claim of search-engine certification.

## Analytics and Wordstat workflow (0.3.0)

Reviewed [polyakov-claude-skills](https://github.com/artwist-polyakov/polyakov-claude-skills),
commit `769a6be8da8207f389454138a56cca18ff838e00` (MIT), on 2026-11-13.
The source informed workflow choices: selected goal breakdowns, separating
keyword variants from associations, and preserving zero-conversion sources.
No code, shell helpers, prompts, tests or configuration were copied from it.
The implementation and tests are original workspace code. Existing vendored
MIT files and their provenance remain unchanged.
