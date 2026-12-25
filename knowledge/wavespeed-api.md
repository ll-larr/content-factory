# WaveSpeed API — контракт

Адаптер расположен в `scripts/factory/providers/wavespeed.py`. Пути моделей и параметры конкретных режимов объявляются в карточках `knowledge/images` и `knowledge/video`.

> ⚠️ Контракт собран по официальной документации (context7 `/websites/wavespeed_ai`,
> 2026-06-15) и **частично подтверждён живыми генерациями**: Vidu Q2 Turbo 2026-07-08,
> Seedance 1.5 Pro и Seedance 2.0 Fast 2026-08-01 — все три по v3 JSON. Не подтверждено
> живьём: 1080p-цены scaled-моделей и путь v1-multipart (см. «Сверить на спайке» ниже).

## Аутентификация
- Заголовок: `Authorization: Bearer ${WAVESPEED_API_KEY}` (ключ из env, не хардкодить).
- База: `https://api.wavespeed.ai/api/v3`.

## Сабмит задачи
`POST https://api.wavespeed.ai/api/v3/<model-path>` — **model-path лежит в карточке**
как `providers.wavespeed.id` (или `…tiers.<tier>.id`), напр.:
- `bytedance/seedance-2.0-fast/image-to-video`
- `vidu/q3/start-end-to-video`
- `kwaivgi/kling-v2.6-std/text-to-video`

Пример JSON для Kling 4.0 с двумя кадрами:
```json
{
  "prompt": "...",
  "aspect_ratio": "16:9",
  "duration": 5,
  "resolution": "720p",
  "image": "<start: URL | data-URI>",
  "last_image": "<end: URL | data-URI>"
}
```
- У большинства моделей редактирования референсы передаются массивом `images`. У Ideogram первый вход передаётся в `image`, дополнительные — в `reference_images`.
- Локальные файлы кодируются в `data:`-URI base64 (`BaseHTTPProvider._media`).

Ответ сабмита:
```json
{ "code": 200, "message": "success",
  "data": { "id": "task-abc123", "status": "created",
            "urls": { "get": "https://api.wavespeed.ai/api/v3/predictions/task-abc123/result" } } }
```
→ адаптер берёт `data.id`.

## Опрос результата
`GET https://api.wavespeed.ai/api/v3/predictions/<id>/result` (Bearer).
```json
{ "code": 200,
  "data": { "id": "task-abc123", "status": "completed",
            "outputs": ["https://cdn.../out.mp4"], "error": "" } }
```
- `data.status`: `created` / `processing` / `completed` / `failed`.
- `data.outputs[0]` — URL результата (пуст, пока не `completed`). Скачивается HTTP-ом.

## Баланс счёта

```
GET /api/v3/balance
```

Бесплатный запрос, подтверждён живьём 2026-09-04. Число
приходит в `data.balance`; адаптер терпит и плоскую форму `{"balance": ...}` на
верхнем уровне, потому что схема снята одним живым вызовом и может отличаться
между версиями API. Отсутствие числа — ошибка, а не ноль: ноль на экране панели
означал бы «денег нет», хотя мы просто не смогли спросить.

## Модели, добавленные 24.12.2026

Карточки с `providers.wavespeed.contract` описывают отдельные формы запроса для каждого поддерживаемого режима. `resolve_contract(card, params)` выбирает путь, собирает только его поля и рассчитывает стоимость. Эта функция используется для проверки, предпросмотра сметы и отправки. Локальные файлы читаются и кодируются только при отправке.

### Изображения

- С референсами используется маршрут редактирования, без референсов — генерация по тексту. У Seedream 5.5 и Ideogram 4.6 текстовый путь заканчивается названием модели.
- MAI-Image 2.7 в режиме редактирования принимает промпт и изображения. Размер и формат выходного кадра определяются по входам. В режиме генерации по тексту формат и разрешение задаёт проект.
- Krea V3 использует размер `W*H`. Для 720p отправляется `1280*720` или `720*1280` в зависимости от формата. WaveSpeed округляет каждую сторону до числа, кратного 16.
- Тир проекта передаётся как `quality` у GPT Image и Ideogram, `mode` у FLUX и `model` у Krea. Допустимые значения и значение по умолчанию хранятся в карточке.

### Видео

- Обычный отрезок передаёт начальный кадр в `image`. При поддержке завершения используется `last_image`, а для Vidu Q4 с двумя кадрами — отдельный путь `vidu/q4/start-end-to-video`, 4–15 секунд и разрешение от 720p.
- Для Seedance 2.6, Muse Video 2 и Vidu Q4 дополнительные референсы переключают запрос на `reference-to-video`. Начальный кадр ставится первым в список `reference_images` или `images`, промпт отсылает к нему как `@Image 1`, `@Image1` или `@1` соответственно. Первое изображение задаёт ориентир для композиции, совпадение начального кадра зависит от генерации. Для точного управления двумя концами отрезка есть отдельный режим с начальным и конечным кадрами. Комбинация дополнительных референсов с конечным кадром блокируется при проверке.
- Пресеты разрешения берутся из карточки. Kling 4.5 Preview работает в 480p или 1080p, Muse Video 2 в 720p, MAGI-2 в 1080p. У MiniMax H3 пресет проекта 720p переводится в нативный 768p. Стандартные размеры `1280x720`, `720x1280`, `1920x1080` и `1080x1920` используют соответствующие пресет и ориентацию.
- `generate_audio: false` передаётся, если поле поддерживается схемой. Для остальных видеоадаптер передаёт видео со звуком провайдера, если он входит в результат.

### Смета

Тарифы этих карточек сверены 24.12.2026 через `POST /api/v3/model/price` на синтетических входах. Смета использует сохранённые цены USD со скидками на дату сверки. Учитываются путь, разрешение, длительность, тир и число референсов согласно карточке. Например, Krea V3 с тремя изображениями и явным размером `1280*720` стоит $0.105469 по этому расчёту. Цена $0.48 в подборке для Krea относилась к автоматическому выходному размеру.

Смета считается локально. WaveSpeed пересчитывает цену при отправке, поэтому сумма может измениться после обновления тарифов или скидок. Карточки имеют статус `catalog` до подтверждения генерацией. [Документация Pricing API](https://wavespeed.ai/docs/pricing-api)

Для прежних карточек используются их `usd_per_sec`, `usd_per_image` и `res_mult`. В таких карточках `res_mult` относится к тарифу конкретной модели.

## Два стиля API — ОБА поддержаны адаптером (2026-06-16, context7)
Стиль и имена медиа-полей задаются в карточке (`providers.wavespeed`), смены кода не требуют:

1. **v3 JSON** (по умолчанию): `POST api/v3/<path>`; кадры — строковые поля изображения
   (URL/data-URI base64 через `_media`). Имена полей настраиваются:
   ```yaml
   wavespeed:
     id: "vidu/start-end-to-video-q2-turbo"
     media: { start: start_frame, end: end_frame }   # дефолт image / end_image
   ```
2. **v1 multipart** (`api: v1_multipart`): `POST api/v1/<path>` с **загрузкой файлов**
   кадров (`start_frame=@`/`end_frame=@`); локальные пути обязательны (http/data-URI → ошибка):
   ```yaml
   wavespeed: { id: "vidu/turbo/start-end-to-video", api: v1_multipart,
                media: { start: start_frame, end: end_frame } }
   ```
   Кодировщик — `WaveSpeedProvider._encode_multipart`; poll/result — общий v3
   `predictions/<id>/result`.

**Vidu Q2 Turbo** доступен обоими путями: v3 `vidu/start-end-to-video-q2-turbo`
(параметры: `start_frame`,`end_frame` required, `prompt`,`duration` 1–10,
`resolution` 540p/720p/1080p, `movement_amplitude`, `bgm`, `seed`) ИЛИ v1-multipart
`vidu/turbo/start-end-to-video`. В карточке по умолчанию — v3 JSON.

## Разрешение в прежних карточках

Схемы WaveSpeed строгие (`additionalProperties: false` во всех проверенных
2026-09-12): поле, которого у модели нет, — это HTTP 400, а не молчаливый игнор.
Конвейер же шлёт `resolution` и `aspect_ratio` всегда. Что с ними делать,
объявляет карточка (`providers.wavespeed`), а не ветвление по id в адаптере:

| Ключ | Смысл |
|---|---|
| `resolution_style: size` | схема знает только `size` «W*H» (flux, seedream v4.5, z-image) |
| `resolution_style: k` | k-нотация `0.5k/1k/2k/4k` (nano-banana, grok-imagine-image) |
| `resolution_style: map` + `resolution_map` | значения переводятся по таблице карточки |
| `resolution_style: omit` | ни `resolution`, ни `aspect_ratio` в схеме нет (kling) |
| `omit_aspect_ratio: true` | `resolution` передаётся, а формат наследуется из кадра (Grok Video) |

`map` появился 2026-09-12: у minimax-h3 сетка `480p/540p/768p/1080p`, и 720p в ней
НЕТ. «Ближайшее» адаптер выбирать не имеет права — молчаливый переход на 480p
означал бы оплату заказанного качества по факту другого; соответствие пишет человек
в карточке. Несоответствие ловится ДО сметы (`_provider_preflight`), а не отказом
сабмита посреди оплаченного батча.

## Каталог как источник цен (бесплатно)

`GET /api/v3/models` (Bearer) возвращает `model_id`, `base_price`, `type` и полную `api_schema` с полями, типами и ограничениями. Каталожная `base_price` отражает базовую цену провайдера. Для расчёта конкретного запроса используется Pricing API, поскольку разрешение, длительность и другие параметры могут менять цену.

### Подтверждено живьём — больше не проверять
- **Имена полей кадров в v3 JSON.** У Vidu Q2 Turbo это `image` / `last_image` (схема
  `/api/v3/models`, генерация 2026-07-08). Прежняя догадка `start_frame`/`end_frame`
  неверна — имена задаются в карточке полем `media`, у каждой модели свои.
- **Путь Seedance 2.0.** `bytedance/seedance-2.0-fast/image-to-video`, генерация
  2026-08-01. Прежняя догадка `bytedance/seedance-v2-fast/image-to-video` (через `v2`
  вместо `2.0`) неверна. Семейство `seedance-2.0-*` независимо подтверждено сторонним
  потребителем API: [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo)
  держит в конфиге `wavespeed_text_to_video_model = "bytedance/seedance-2.0-fast/text-to-video"`
  — тот же префикс, другой хвост под свою задачу.

### Сверить на спайке
- Ответ v1-multipart submit (предполагаем `{data:{id,urls.get}}`, как v3) и базовый URL
  v1 (`/api/v1` vs `/v1`, http vs https — в доке встречалось `http://api.wavespeed.ai/v1/...`).
- Цены 1080p у scaled-моделей: множители в карточках — из каталожной формулы, живой
  генерации в 1080p не было ни у одной видеомодели.
- Минимальная длительность отрезка. MoneyPrinterTurbo клампит запрос к
  `seedance-2.0-fast` в 4–15 секунд, то есть у их эндпоинта есть нижняя граница 4с.
  Наши отрезки — 5с (`quality_mode: high`) и 10с (`budget`), в диапазон попадают, но
  граница у image-to-video не проверена.
