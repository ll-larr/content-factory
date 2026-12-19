# Ресурсы панели

Панель загружает тему, шрифты, иконки и обложки с локального сервера Python.
Файлы находятся в репозитории и доступны сразу после запуска панели.

| Ресурс | Версия и источник | Лицензия |
| --- | --- | --- |
| `astryx/theme.css` | `dist/theme.css` из [`@astryxdesign/theme-neutral@0.7.29`](https://www.npmjs.com/package/@astryxdesign/theme-neutral/v/0.7.29), скопирован без изменений | [MIT](astryx/LICENSE) |
| Figtree | Оригинальные WOFF2 и правила `@font-face` из Astryx Neutral 0.7.29, наборы `latin` и `latin-ext` | [SIL OFL 1.1](astryx/fonts/figtree.LICENSE.txt) |
| Onest | [`@fontsource/onest@5.3.1`](https://www.npmjs.com/package/@fontsource/onest/v/5.3.1), WOFF2 и `unicode-range` для `cyrillic` и `cyrillic-ext` | [SIL OFL 1.1](astryx/fonts/onest.LICENSE.txt) |
| `../icons.js` | Выбранные SVG из [`lucide-static@1.66.0`](https://www.npmjs.com/package/lucide-static/v/1.66.0), набор иконок Astryx Neutral | [ISC и MIT для иконок из Feather](lucide/LICENSE) |

Figtree и Onest загружаются через `/astryx/fonts.css` в начертаниях 400, 500,
600 и 700. `scripts/serve.py` перечисляет доступные URL в `PANEL_ASSETS`.
При обновлении темы скопируйте новый `dist/theme.css`, затем сверьте токены,
имена файлов шрифтов и правила `@font-face` с дистрибутивом.

Чтобы обновить иконки, скачайте архив `npm pack lucide-static@1.66.0 --ignore-scripts`
и распакуйте его во временную папку. Из корня репозитория запустите
`python scripts/vendor_panel_icons.py ПУТЬ_К_ПАПКЕ/package`. Имена и версия
указаны в скрипте, который обновляет `web/icons.js` и копирует лицензию.
