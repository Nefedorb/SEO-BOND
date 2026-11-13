# Реальные показатели скорости

```text
python <skill-root>/scripts/seo.py performance --input <lighthouse-or-pagespeed-or-crux.json> --output <new-directory>
```

Поддерживаются Lighthouse JSON, PageSpeed lighthouseResult/loadingExperience и CrUX record.metrics. Lab: LCP, CLS, TBT, performance, fetchTime, устройство и URL. INP из Lighthouse не выводится; отсутствующее поле остаётся null. Field: только переданные p75 LCP/INP/CLS с исходной областью URL/origin и периодом при наличии.

Не превращать response time, размер HTML и число script в измеренный LCP/INP/CLS. Не заменять INP показателем TBT. Ноль допустим, если он фактически присутствует, и отличается от отсутствия.

Для нового измерения используй доступный проверенный Lighthouse/PSI-инструмент, сохрани исходный JSON, версию, устройство и параметры. CLI не устанавливает браузер или npm-пакеты. Без достаточного CrUX показывай «field не получен», не моделируй реальные посещения.

Проверяй LCP-элемент, изображения, шрифты, критический CSS/JS и третьи скрипты. Связывай рекомендацию с измерением и ресурсом. Для сравнения нужны сопоставимые устройство/троттлинг/страница; lab-улучшение не доказывает прирост лидов.
