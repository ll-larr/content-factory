# Разработка Content Factory

[О проекте](README.md) · [Руководство пользователя](ONBOARDING.md) · [Архитектура](ARCHITECTURE.md)

## Запуск из исходников

Подготовьте Git, Python 3.12 с модулем `venv`, Node.js с `npm` и `npx`, а также
`ffmpeg` и `ffprobe` в `PATH`. Для монтажа и всех проверок подходит Node.js 24.
[Загрузка Node.js](https://nodejs.org/en/download/)

Если вы уже распаковали исходники, откройте терминал в папке с `requirements.txt`
и начните с третьей строки подходящего блока. Для сборки настольного приложения
нужен клон Git, поскольку сборщики проверяют список файлов репозитория.

### Windows PowerShell

```powershell
git clone https://github.com/ll-larr/content-factory.git
Set-Location content-factory
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd ci --prefix montage
.\panel.cmd
```

### macOS и Linux

```bash
git clone https://github.com/ll-larr/content-factory.git
cd content-factory
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
npm ci --prefix montage
./panel.command
```

Оба лаунчера открывают панель по адресу [127.0.0.1:8765](http://127.0.0.1:8765/).
Для другого порта добавьте `--port 9000` к команде запуска. `Ctrl+C` завершает
работу панели.

### Обновления из Git

Панель проверяет ветку `master` репозитория
[`ll-larr/content-factory`](https://github.com/ll-larr/content-factory) при открытии
и затем каждые пять минут, пока открыта вкладка. После нажатия **Обновить** панель
перепроверяет версию, устанавливает её и запускается на прежнем адресе. Это
работает через оба лаунчера и через `python scripts/serve.py`.

Для установки нужен чистый клон на `master`, который можно обновить
fast-forward. Дождитесь завершения задач панели. Если панель показывает локальные
изменения или расхождение истории, проверьте `git status` и сохраните свою работу
перед обновлением. Если распаковали архив исходников, используйте клон Git.

При изменении `requirements.txt` панель подготавливает отдельное окружение Python
и использует его при следующих запусках. При изменении зависимостей монтажа она
подготавливает пакеты из `montage/package-lock.json` и сохраняет прежние пакеты
в `.git/content-factory-dependencies`. Проекты и ключи хранятся в
`projects/` и `.env`. Выбор **Позже** запоминается локально для этой версии.

> [!IMPORTANT]
> Панель рассчитана на одного пользователя за локальным компьютером.
> У неё нет авторизации, а через неё доступны проекты и платные операции.
> Не открывайте порт в сеть.

## Настройка сервисов

- **Codex.** Установите Codex CLI, откройте терминал от имени того же пользователя,
  что запускает панель, и выполните `codex login`. Проверьте вход через ChatGPT
  командой `codex login status`. Content Factory использует эту сессию и её лимиты.
  [Установка Codex CLI](https://learn.chatgpt.com/docs/codex/cli) ·
  [Вход в Codex](https://learn.chatgpt.com/docs/developer-commands?surface=cli#codex-login)
- **Claude Code.** Установите CLI и выполните `claude auth login`.
  [Команды Claude Code](https://code.claude.com/docs/en/cli-reference#cli-commands)
- **OpenRouter.** Сохраните `OPENROUTER_API_KEY` во вкладке «Ключи» и выберите
  OpenRouter и модель в настройках текста.

После установки текстового CLI перезапустите панель, чтобы она увидела
обновлённый `PATH`. Ключи внешних сервисов можно сохранить во вкладке «Ключи».
Для ручной настройки создайте `.env` в корне проекта по [образцу](.env.example).
В сборке Windows этот файл находится в `%LOCALAPPDATA%\ContentFactory\app`,
в сборке macOS — в `~/Library/Application Support/Content Factory`.
После изменения файла перезапустите панель. Не передавайте его вместе с проектом.

Приложение macOS ищет команды в стандартных каталогах Homebrew, `~/.local/bin`
и других каталогах пользовательских CLI. Для CLI из другой папки добавьте в
`.env` строку `CONTENT_FACTORY_MACOS_PATH=/полный/путь/к/bin`. Несколько путей
можно разделить двоеточием. Если Chrome установлен в другую папку, укажите
полный путь к его исполняемому файлу в `CONTENT_FACTORY_REMOTION_BROWSER`.

| Переменная | Значение |
| --- | --- |
| `CONTENT_FACTORY_WANGP_ROOT` | Каталог установленного WanGP с `wgp.py` и `shared/api.py` |
| `CONTENT_FACTORY_WANGP_PYTHON` | Полный путь к Python из отдельного окружения WanGP |
| `CONTENT_FACTORY_LORA_DIR` | Каталог LoRA, если используется |
| `CONTENT_FACTORY_VOICESTUDIO_URL` | Локальный адрес запущенного VoiceStudio. По умолчанию `http://127.0.0.1:3900` |
| `CONTENT_FACTORY_VOICESTUDIO_KEY` | Ключ VoiceStudio, если включена авторизация |
| `RUNWARE_API_KEY` | Кадры и видеоотрезки Runware |
| `WAVESPEED_API_KEY` | Озвучка, музыка, эффекты и липсинк WaveSpeed |
| `OPENROUTER_API_KEY` | Текстовые стадии и видеоотрезки OpenRouter |
| `TYPESAFE_API_KEY` | Проверка фактов через Jev. Модель можно переопределить через `JEV_MODEL` |

Откройте **Модели → Запустить WanGP**. Каталог показывает, какие модели подходят
для каждой задачи. Установите нужные веса через WanGP и нажмите **Обновить список**.
Проверка каталога и запуск генерации не скачивают веса. Для озвучки можно выбрать
голос Qwen3 CustomVoice в WanGP или профиль отдельно запущенного VoiceStudio.
Подробнее об установке и проверках в [описании адаптера WanGP](knowledge/wangp-api.md).

Для познавательных видео нужны **Codex** с поиском и **Jev**. Codex подбирает
публикации и выдержки, Jev оценивает соответствие каждой выдержки утверждению.
Проверка требует не менее пяти подтверждений от разных первоисточников на
разных доменах и отсутствия противоречий. Сверьте ссылки в отчёте
`episodes/ep01/fact-check.md` для первой серии. [Как работает проверка](knowledge/jev-api.md)

## Командная строка

Запускайте команды из корня репозитория. В примерах используется проект `demo`,
созданный в панели, и его первая серия `ep01`. Для вызова `python` из `.venv`
подготовьте терминал.

- В PowerShell выполните `$env:Path = "$((Resolve-Path -LiteralPath '.venv\Scripts').Path);$env:Path"`.
- В macOS и Linux выполните `. .venv/bin/activate`.

### Состояние проекта и смета

```bash
python scripts/factory.py status --project projects/demo
python scripts/factory.py next --project projects/demo
python scripts/factory.py check --project projects/demo --stage script --episode ep01
python scripts/factory.py models --project projects/demo
python scripts/factory.py estimate --project projects/demo --episode ep01
python scripts/factory.py run --project projects/demo --episode ep01 --mode full --dry-run
```

`run --dry-run` позволяет посмотреть готовность, входы и смету перед запуском.
При полном прогоне CLI берёт byPass permission из настроек проекта, а флаг
`--no-bypass-permission` отключает его для этого прогона.
Флаги `--plan-sha` и `--approval-sha` сверяют версии с результатом `--dry-run`
и принимают значения в формате `ep01=SHA`. Для внешней генерации укажите `--limit-usd`
и JSON-разрешение `--grant` с полями `provider`, `model` и `roles`. Область
разрешения можно уточнить полями `episodes`, `item_ids` и `inputs`.
Текстовые вызовы и поиск учитываются отдельно от сметы медиа.

### Сценарий, приёмка и монтаж

Когда входы стадии готовы, команда обращается к Codex и записывает черновик
сценария. Вызов расходует лимит Codex и может использовать дополнительные
кредиты, если они подключены. [Лимиты и кредиты Codex](https://learn.chatgpt.com/docs/pricing)

```bash
python scripts/text_stage.py --project projects/demo --stage script --episode ep01 --engine codex
```

После проверки сценария его можно утвердить вручную. Команда `approve` принимает
путь от папки проекта.

```bash
python scripts/factory.py approve --project projects/demo episodes/ep01/script.md
python scripts/production_control.py --project projects/demo --episode ep01 edits
python scripts/production_control.py --project projects/demo --episode ep01 builds
```

<details>
<summary>Импорт дублей, сверка и история сборок</summary>

Возьмите `item_id` и `input_sha` из предварительного плана. `history` с `--item-id`
покажет дубли, попытки и `selection_revision`.

- `import` принимает локальный путь через `--file`, а `decide` применяет
  `--decision` к `--take-id`. Передавайте актуальные `--input-sha`
  и `--selection-revision`.
- `restore` принимает `--build-id` из `builds` и восстанавливает настройки
  и материалы выбранной сборки.
- `reconcile` принимает `--item-id` и `--attempt-id`. Для подтверждённого
  списания укажите `--outcome cost_confirmed` и `--actual-cost-usd`. Для
  отдельного разрешения на повтор при неизвестном исходе используйте
  `--outcome allow_retry` и `--acknowledge-duplicate`. Повторный заказ может
  привести к повторному списанию.

Список всех действий и флагов показывает `python scripts/production_control.py --help`.

</details>

На серии с принятыми материалами посмотрите монтажный лист. Уберите `--dry-run`
для сборки MP4 или замените его на `--audio-only` для предпрослушивания.

```bash
python scripts/render.py --project projects/demo --episode ep01 --dry-run
```

## Проверка и сборка

На Windows выполните из корня репозитория.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
npm.cmd test --prefix montage
npm.cmd exec --prefix montage -- tsc --noEmit --project montage/tsconfig.json
```

На macOS и Linux выполните из корня репозитория.

```bash
./.venv/bin/python -m pytest -q
npm test --prefix montage
npm exec --prefix montage -- tsc --noEmit --project montage/tsconfig.json
```

Проверки панели для всех платформ.

```bash
node --test tests/panel.test.cjs tests/panel_production.test.cjs tests/panel_timeline.test.cjs tests/panel_delete.test.cjs
node tests/panel_browser_smoke.cjs
```

Браузерной проверке нужны Node.js 22 или новее, Chrome, Python из `.venv`,
`ffmpeg` и `ffprobe`. Если Chrome или Python установлены вне стандартных путей,
задайте `CHROME_PATH` или `CF_SMOKE_PYTHON`. Проверка использует временные проекты,
блокирует внешние запросы браузера и выводит путь к снимкам и отчёту.
Для сквозных тестов Remotion в `pytest` путь к Chrome можно задать через
`CF_TEST_BROWSER`.

### Сборка для Windows

Собирайте в PowerShell на Windows x64 из клона Git. Нужны Python 3.12,
64-разрядный компилятор C# из .NET Framework 4.8 и доступ к интернету для загрузки
зависимостей. Сборщик формирует `Content-Factory-Windows-x64.zip` и включает
в него `START.html`. Аудит сверяет содержимое с рабочей копией и проверенными
зависимостями. [Исходник встроенной справки](ONBOARDING.md)

```powershell
$buildDir = Join-Path ([IO.Path]::GetTempPath()) 'ContentFactory-build'
$archive = Join-Path $buildDir 'Content-Factory-Windows-x64.zip'
.\.venv\Scripts\python.exe -B desktop/windows/build.py --work-dir $buildDir
if ($LASTEXITCODE -ne 0) { throw 'Windows build failed' }
.\.venv\Scripts\python.exe -B desktop/windows/build.py --work-dir $buildDir --audit $archive
```

Проверьте распакованный лаунчер и ручную сборку MP4 на отдельном профиле.
Выполните следующий блок в том же окне PowerShell после успешного аудита.

```powershell
$session = [guid]::NewGuid().ToString('D')
$unpacked = Join-Path $buildDir "smoke-$session"
$smokeDir = Join-Path ([IO.Path]::GetTempPath()) "ContentFactory-Smoke\$session"
Expand-Archive -LiteralPath $archive -DestinationPath $unpacked -ErrorAction Stop
$launcher = Join-Path $unpacked 'Content Factory\Content Factory.exe'
$process = Start-Process -FilePath $launcher -ArgumentList @('--smoke-test', '--smoke-session', $session) -PassThru -Wait -WindowStyle Hidden
Get-Content -LiteralPath (Join-Path $smokeDir 'report.json')
if ($process.ExitCode -ne 0) { throw 'Windows launcher smoke failed' }
.\.venv\Scripts\python.exe -B tests/windows_package_smoke.py --app (Join-Path $smokeDir 'profile\app')
```

Для проверки запуска на уже установленном профиле повторите вызов лаунчера
с тем же `$session`. Проверка монтажа перезапускает сервер, убеждается, что
дорожка сохранилась, и удаляет свой тестовый проект.

### Сборка для macOS

Собирайте из клона Git на macOS 15 или новее. Нужны Python 3.12, Xcode Command
Line Tools и доступ к интернету для загрузки зависимостей. Собирайте архив
для архитектуры машины, на которой запущен терминал.

```bash
build_dir=$(mktemp -d)
arch=$(uname -m)
if [ "$arch" = x86_64 ]; then arch=x64; fi
python3.12 -B desktop/macos/build.py --work-dir "$build_dir" --arch "$arch" --smoke-test
```

Сборщик формирует `Content-Factory-macOS-arm64.zip` или
`Content-Factory-macOS-x64.zip`. В архиве находятся `.app` со встроенными
Python, Node.js и пакетами Remotion. Флаг `--smoke-test` проверяет панель,
Remotion и обновление в отдельных временных профилях после распаковки ZIP.
Для проверки обновления сборщик подписывает тестовую копию приложения с
другой ревизией. Проверка устанавливает её через локальную панель, повторно
запускает исходный лаунчер и отдельно проверяет возврат к прежней версии,
если обновлённая панель не запустится.

При обычном запуске проекты, `.env` и кэш хранятся в
`~/Library/Application Support/Content Factory`. Python запускается из пакета,
панель слушает `127.0.0.1` и открывается в браузере по умолчанию. Для монтажа
понадобятся FFmpeg с FFprobe (`brew install ffmpeg`) и Google Chrome.
Codex, Claude Code и локальные генераторы подключаются отдельно.

Архивы Windows x64, macOS Apple Silicon и macOS Intel собираются в GitHub Actions
после изменений в `master` и публикуются в одном выпуске после успешных проверок.
Пакеты macOS используют локальную подпись ad hoc. Панель macOS загружает ZIP
для нужной архитектуры, сверяет SHA-256 и проверяет подпись пакета. Новая
версия запускается из папки `updates` в профиле, где хранятся проекты и `.env`.
Лаунчер запоминает новую версию, когда панель ответит. После перезапуска
панель сохраняет локальный адрес, если порт свободен.

Для перехода с выпуска macOS `desktop-791a55364d4ceb6f0a55132688637f6c4923b948`
скачайте свежий ZIP и один раз замените `.app`. Дальше обновления доступны
через панель.
[Релизы Content Factory](https://github.com/ll-larr/content-factory/releases)
