# servicedesk-mcp

MCP-сервер для ИИ-агента [ServiceDesk](https://github.com/Nikita857/ServiceDesk) —
самостоятельный сервис, к которому локальный агент подключается по Streamable HTTP.
Запуск отдельного экземпляра описан в разделе [MCP DEV](#mcp-dev-на-сервере-с-отдельным-servicedesk).

| Группа | Тулы |
|---|---|
| База знаний RAGFlow | `ragflow_list_datasets`, `ragflow_list_documents`, `ragflow_search`, `ragflow_get_chunk`, `ragflow_list_document_chunks`, `ragflow_download_document`, `ragflow_get_image`, совместимый `search_ragflow` |
| Заявки | `list_my_tickets`, `get_my_ticket_stats`, `get_ticket_details`, `get_ticket_messages`, `get_ticket_status_history`, `list_ticket_categories`, `create_ticket` |
| Документы (вложение пользователя) | `inspect_document`, `fill_document` |
| Документы (шаблон с сервера) | `list_document_templates`, `inspect_template`, `fill_template` |
| Дата | `get_current_date` |

Системный промпт агента — в `agent-system-prompt.md`. Приложением он не читается: боевой
промпт живёт в Yandex AI Studio, здесь его версионируемая копия.

Локальные инструменты инструкций, OCR и видео больше не регистрируются в MCP. Их исходный код и файлы сохранены. Документы для поиска и OCR следует загружать и обрабатывать в RAGFlow.

Инструменты чтения заявок работают от имени владельца хода. `list_my_tickets(page=0, page_size=10)` и `get_my_ticket_stats()` используют данные текущего пользователя. `get_ticket_details(ticket_id)`, `get_ticket_messages(ticket_id, page=0, page_size=10)` и `get_ticket_status_history(ticket_id, page=0, page_size=10)` возвращают данные заявки в пределах прав пользователя, проверяемых ServiceDesk. Страницы начинаются с нуля, размер — от 1 до 20. Переписка сортируется от новых сообщений к старым, история статусов — от старых к новым. Доступ к внутренним сообщениям определяется правами пользователя. Для получения полного контекста учитывай пагинацию. API истории отдаёт все события MCP, который разбивает их на страницы.

## Установка

```bash
pip install -e ".[dev]"                # сервер + тесты
pip install -e ".[dev,transcribe]"     # плюс расшифровка видео
pip install -e ".[dev,ocr]"            # плюс распознавание сканов
pip install -e ".[dev,documents]"      # плюс заполнение бланков Word/Excel
```

Отдельный `ffmpeg` не нужен: `faster-whisper` тянет PyAV, а тот несёт библиотеки ffmpeg
в себе. Для рендера страниц PDF нужен **poppler** (`pdf2image`), для распознавания сканов —
**Tesseract** (см. ниже).

## Запуск

```bash
servicedesk-mcp          # либо python -m servicedesk_mcp.server
```

Основной транспорт — Streamable HTTP, URL `https://sd.bormash.ru/mcp`. Ответы JSON, без хранения HTTP-сессии. Для старых клиентов сохранены `/sse` и `/messages/`. Оба транспорта требуют `X-MCP-Edge-Key` на nginx.

Обновляйте MCP вместе с Java-клиентом, который передаёт Bearer при каждом вызове инструмента. Старый клиент сможет прочитать каталог, но вызовы получат 401. Перенесите изменения CORS из примера в рабочий конфиг nginx. Для локального агента задайте `AI_AGENT_LOCAL_MCP_BASE_URL=https://sd.bormash.ru` без пути и `AI_AGENT_LOCAL_MCP_EDGE_KEY` через секреты окружения. Клиент добавляет `/mcp` сам.

## Docker

Стек — два независимых от backend контейнера:

1. **mcp** (`servicedesk-mcp`, uvicorn) — слушает `0.0.0.0:8001` внутри
   контейнера, но порт наружу не публикуется вообще — достать его может только
   `mcp-nginx` по DNS-имени сервиса внутри docker-сети.
2. **mcp-nginx** (`nginx:alpine`) — единственное, что видно снаружи: терминирует TLS
   и перед проксированием на `mcp:8001` проверяет заголовок `X-MCP-Edge-Key`, иначе
   отдаёт 401. Токен конкретного хода проверяет Python-приложение.

И сертификат, и сам конфиг `mcp-nginx` кладутся в `docker/nginx/` руками, в git не
попадают (см. `.gitignore`) — никакого `envsubst`/шаблонов на старте контейнера нет,
`compose.yml` монтирует оба файла напрямую как есть:

```bash
cp .env.example .env                                  # SERVICEDESK_API_URL / MCP_SERVICE_KEY
cp docker/nginx/mcp.conf.example docker/nginx/mcp.conf # и вписать секрет вместо REPLACE_WITH_SECRET
cp <откуда_есть> docker/nginx/certs/fullchain.pem
cp <откуда_есть> docker/nginx/certs/privkey.pem
docker compose up -d --build
```

**`docker/nginx/mcp.conf` должен существовать до первого запуска** — если файла нет,
Docker при монтировании создаст на его месте пустую директорию, и nginx откажется
стартовать (`conf.d/mcp.conf` перестанет быть файлом). При обновлении сертификата или
секрета — перезаписать файлы и `docker compose restart mcp-nginx`. На уровне API `mcp`
по-прежнему независим — к бэкенду обращается как внешний клиент, по
`SERVICEDESK_API_URL`, без `depends_on` и общего docker-compose файла.

`compose.yml` подключает оба контейнера к сети `backend_servicedesk-net` как
`external: true` — она уже создана стеком ServiceDesk (`backend/compose.yml`, `name:
backend`), поднимать этот стек нужно после него. Наружу публикуется только `443` у
`mcp-nginx`. Раньше этот порт занимал посторонний `apache2` и стек публиковался на
`8443`; `apache2` остановлен, порт освободился. Если его когда-нибудь придётся вернуть —
менять порт в `compose.yml` и обновить базовый URL Java-клиента.

Каталоги данных (`INSTRUCTIONS_DIR` и т.п.) зафиксированы в образе на `/app/data/...`
и монтируются с хоста bind-mount'ом из `MCP_FILES_DIR` — корня, внутри которого лежат
папки `my_app_instructions`, `my_app_instructions_images`, `my_app_videos`,
`my_app_document_templates`. Так инструкции и шаблоны кладутся обычным копированием в
папку, а не через `docker cp` в именованный volume.

Монтируются **на запись**: сервер пишет туда кэш отрендеренных страниц, расшифровки
видео и распознанные тексты сканов. Формат пути зависит от того, откуда запускается
`docker compose`: из WSL/Linux-шелла — `/mnt/d/servicedesk/mcp-files`, из PowerShell —
`D:/servicedesk/mcp-files`. Ошибиться здесь легко и диагностируется плохо: Docker молча
создаст пустую директорию по несуществующему пути, и агент просто не увидит ни одной
инструкции. Проверка после старта:

```bash
docker compose exec mcp ls /app/data/instructions
```

Кэш моделей faster-whisper остаётся именованным volume (`mcp-whisper-cache`) — это
машинный кэш на ~500 МБ, на хосте он только мусорил бы, но без него модель качается
заново на каждый рестарт.

## Аутентификация MCP → бэкенд

Оба транспорта используют одну схему. Nginx проверяет `X-MCP-Edge-Key` на каждом запросе.
Без пользовательского токена разрешены только `initialize`, `notifications/initialized`,
`ping` и `tools/list`. Успешный ping подтверждает доступность MCP, но не проверяет
доступ к инструментам от имени пользователя.

Для вызова инструмента или чтения ресурса клиент передаёт `Authorization: Bearer <turn-token>`
в заголовке каждого POST (включая `/messages/` для SSE). Сессионные cookie и JWT не используются.
Токен хода выдаёт ServiceDesk. Он привязан к владельцу и диалогу, поэтому статического
ключа интеграции внешнему клиенту недостаточно.

Перед выполнением MCP отправляет `POST /api/v1/internal/mcp/introspect` на `SERVICEDESK_API_URL`.
Используйте HTTPS с доверенным сертификатом. Заголовки `X-MCP-Service-Key` и `X-MCP-Turn-Token`
содержат соответственно `MCP_SERVICE_KEY` и токен текущего хода. Служебный ключ должен
совпадать с `AI_AGENT_MCP_SERVICE_KEY` бэкенда. При активном токене бэкенд возвращает
`userId` и `conversationId`. Результат хранится только в текущем запросе. Параметры
`token` и `conversation_id` не входят в схемы инструментов.

При неверном токене сервер возвращает 401, при запрете доступа — 403, при недоступности
интроспекции или некорректном ответе — 503. Максимальный размер JSON-RPC сообщения — 1 МиБ.

### Индикатор MCP

Точка показывает результат ping. Замок показывает готовность служебного канала.
После успешного ping бэкенд запрашивает у MCP `GET /health/auth` с ключом nginx.
MCP проверяет свой ключ через `POST /api/v1/internal/mcp/readiness`. Бэкенд
записывает и читает отдельный ключ Redis с TTL 10 секунд. Ответ 204 означает
готовность. Проверка не выпускает пользовательский токен и не подтверждает права
конкретного сотрудника. Результат общий для всех чатов и кешируется на 30 секунд.

## Каталоги

| Переменная | По умолчанию | Что там |
|---|---|---|
| `INSTRUCTIONS_DIR` | `./my_app_instructions` | исходные инструкции (.pdf, .txt) и расшифровки видео |
| `INSTRUCTIONS_IMAGES_DIR` | `./my_app_instructions_images` | кэш отрендеренных страниц и извлечённых картинок |
| `VIDEOS_DIR` | `./my_app_videos` | видеозаписи для расшифровки |
| `DOCUMENT_TEMPLATES_DIR` | `./my_app_document_templates` | готовые бланки (.docx, .xlsx, .pptx) для `fill_template` — положить сюда файл и он сразу виден в `list_document_templates` |

Пути считаются от каталога **над** пакетом — там же, где лежит этот README.

## Переменные окружения

| Переменная | По умолчанию | Комментарий |
|---|---|---|
| `MCP_HOST` | `127.0.0.1` | FastMCP сам переменные `FASTMCP_*` не читает, host/port нужно передавать явно (см. `server.py::main`). В образе Docker — `0.0.0.0` (периметр не на loopback, а на `mcp-nginx`, см. «Docker» выше) |
| `MCP_PORT` | `8000` | В образе Docker — `8001` |
| `SERVICEDESK_API_URL` | `http://192.168.0.71:2007` | бэкенд ServiceDesk; сюда ходит MCP-сервер, а не Yandex |
| `MCP_SERVICE_KEY` | *(пусто)* | общий секрет с бэкендом (`ai.agent.mcp.service-key`) — первый из двух факторов аутентификации server-to-server, см. `McpServiceAuthFilter` в бэкенде и раздел «Аутентификация MCP → бэкенд» ниже. Без него тулы, ходящие в бэкенд, отвечают «служебный доступ не настроен» |
| `POPPLER_BIN` | `C:\poppler\Library\bin` | применяется только на Windows |
| `WHISPER_MODEL` | `small` | `tiny`/`base`/`small`/`medium`/`large-v3` |
| `WHISPER_DEVICE` | `cpu` | `cuda`, если есть видеокарта |
| `WHISPER_COMPUTE_TYPE` | `int8` | на CPU других разумных вариантов нет |
| `WHISPER_LANGUAGE` | `ru` | |
| `MAX_VIDEO_DURATION_SECONDS` | `10800` | потолок длительности одной записи |
| `TESSERACT_CMD` | `C:\Program Files\Tesseract-OCR\tesseract.exe` | на Linux — просто `tesseract` |
| `TESSERACT_LANG` | `rus+eng` | языки распознавания, `+` — перечисление |
| `OCR_DPI` | `300` | разрешение рендера страницы перед распознаванием |
| `MAX_OCR_PAGES` | `300` | потолок страниц в одном документе |
| `OFFICECLI_BIN` | `officecli` | путь к бинарнику [OfficeCLI](https://github.com/iOfficeAI/OfficeCLI) (заполнение docx/xlsx/pptx), см. «Заполнение документов» |

## Расшифровка видео в сохранённом коде Legacy

Этот инструмент отключён в каталоге MCP. Описание ниже оставлено для сопровождающих исходного кода.

`transcribe_video("урок.mp4")` кладёт результат в папку инструкций как
`урок (расшифровка видео).txt`, после чего запись доступна обычному `search_instructions`.
В строках проставлено время от начала записи — по нему пользователю можно назвать момент.

Инструмент **не ждёт** окончания работы: вызов тула блокирует ход модели, а расшифровка
идёт минутами. Первый вызов запускает задачу, повторный с тем же именем показывает
готовность. Одновременно выполняется одна расшифровка — модель распознавания занимает
всю память и весь CPU.

Состояние задач живёт в памяти процесса: перезапуск сервера теряет незавершённую работу,
и следующий вызов начнёт её заново. Готовый файл при этом не бьётся — запись атомарная.

## Распознавание сканов в сохранённом коде Legacy

Этот инструмент отключён в каталоге MCP. Для текущей базы знаний используется OCR в RAGFlow.

Отсканированная инструкция — это PDF, внутри которого вместо текста лежат картинки
страниц. `pypdf` достаёт из неё пустоту, поэтому `search_instructions` такой файл не
находит, а модель уверенно отвечает «в инструкциях этого нет».

Лечится так: `read_instruction` и `search_instructions` сами замечают, что текстового
слоя нет, и прямо в ответе предлагают модели вызвать `ocr_instruction("станок.pdf")`.
Тул рендерит страницы в 300 dpi и прогоняет через Tesseract, а результат кладёт в папку
инструкций как `станок (распознанный текст).txt` — дальше по нему работают обычные поиск
и чтение. Страницы, где текстовый слой есть (титул, оглавление), берутся как есть и
через распознавание не гоняются.

Как и расшифровка видео, инструмент **не ждёт** окончания работы: первый вызов запускает
задачу, повторный с тем же именем показывает процент. Одновременно распознаётся один
документ. Картинки и схемы в текст не попадают — их по-прежнему показывают из исходного
PDF через `get_page_screenshot`.

### Установка Tesseract

* **Windows:** установщик [UB Mannheim](https://github.com/UB-Mannheim/tesseract/wiki),
  в списке компонентов обязательно отметить **Russian** в *Additional language data*.
  Путь по умолчанию (`C:\Program Files\Tesseract-OCR`) сервер знает; другой указывается
  в `TESSERACT_CMD`.
* **Linux:** `apt install tesseract-ocr tesseract-ocr-rus`.

Проверить, что всё на месте: `tesseract --list-langs` — в списке должны быть `rus` и `eng`.
Без языкового пакета распознавание не падает, а молча выдаёт латиницу вместо кириллицы,
поэтому сервер проверяет наличие языков сам и отказывается работать без них.

## Заполнение документов

Пользователь прикладывает в чат агента бланк (`.docx`/`.xlsx`/`.pptx`) и диктует данные —
агент возвращает заполненный файл. Бэкенд кладёт вложение в MinIO и подставляет в текст
промпта строку «Пользователь приложил файл: заказ-наряд.docx, file_id=42»; сам файл
MCP-сервер качает у бэкенда с токеном хода (`GET /api/v1/agent/files/{id}/content`),
а результат заливает обратно (`POST /api/v1/agent/files/generated`) и получает ссылку на
скачивание.

Движок — [OfficeCLI](https://github.com/iOfficeAI/OfficeCLI), самодостаточный бинарник без
Office (`servicedesk_mcp/documents/officecli.py`, через клиент `officecli-sdk`). Заполнение
**адресное**, а не поиском-заменой: Word дробит текст абзаца по runs, и написанное в
редакторе `Заказчик: ______` физически лежит в файле несколькими кусками XML — замена по
подстроке либо не срабатывает, либо сносит форматирование. Поэтому `inspect_document`
отдаёт модели карту (`p3` — абзац, `t0:r2:c1` — ячейка таблицы Word, `Лист!B4` — ячейка
Excel, `s1:sh2` — текстовый объект слайда PowerPoint), а `fill_document` применяет правки по
этим адресам. Значение пишется в первый run абзаца/шейпа — так переживают шрифт, кегль и
жирность поля.

Что нужно знать:

* Позиции, которых больше, чем строк в бланке, добавляются через `extra_rows_json`
  (`{"t0": 3}`, только Word) — строка копируется с оформлением последней, а не создаётся
  пустой. Аналогично `extra_paragraphs_json` (число новых пустых абзацев в конец Word-документа)
  и `extra_slides_json` (число новых слайдов в PowerPoint, каждый с одним пустым текстовым
  объектом `sh0`). Все три параметра применяются ДО правок из `edits_json` в том же вызове —
  можно сразу же адресовать только что добавленный абзац/слайд/строку.
* У каждой правки в `edits_json` есть необязательный блок `format` —
  `{"bold": true, "italic": true, "underline": true, "color": "FF0000", "fill": "yellow"}`.
  `bold`/`italic`/`underline`/`color` пишутся в officecli как run-свойства и одинаково
  работают в Word и PowerPoint. `fill` (заливка текста) — только в Word и только именем
  цвета из фиксированного набора officecli (`yellow`, `green`, `cyan`, `magenta`, `blue`,
  `red`, `darkblue`, `darkcyan`, `darkgreen`, `darkmagenta`, `darkred`, `darkyellow`,
  `darkgray`, `lightgray`, `black`, `white`) — HEX не поддерживается, PowerPoint не умеет
  заливку текста вовсе; оба случая уходят в `warnings`, а не молча теряются. В Excel формат
  транслируется в свои имена свойств (`font.bold`, `font.color`, `fill` как заливка ячейки —
  на ячейке голый `color` officecli отвергает как двусмысленный с `fill`).
* В Excel числа записываются числами («12 500,50» → `12500.5`), иначе формула «Итого»
  превращается в `#VALUE!`. Формулы книги сохраняются.
* Старые `.doc`/`.xls`/`.ppt` не поддерживаются: формат определяется по содержимому архива,
  а не по расширению, и переименованный файл честно отвергается.
* Ссылку на готовый файл модель в ответ не переписывает — она воспроизводит длинную
  подписанную строку ненадёжно. Тул отдаёт маркер `[[SD_FILE|url|имя]]`, а бэкенд
  (`YandexAiAgentLlmGateway`) достаёт его из сырого результата тулкола и сам прикрепляет
  ссылку к ответу — тем же приёмом, что и base64-картинки.

### Установка OfficeCLI

* **Docker:** ставится на этапе сборки образа (см. `Dockerfile`) — версия и SHA256 зафиксированы явно.
* **Windows (dev):** скачать `officecli-win-x64.exe` с [релизов](https://github.com/iOfficeAI/OfficeCLI/releases)
  и указать путь в `OFFICECLI_BIN`.
* **Linux (не Docker):** официальный установщик — `curl -fsSL https://d.officecli.ai/install.sh | bash`,
  ставит в `~/.local/bin` (на `PATH` — `OFFICECLI_BIN` можно не трогать).

Сервер всегда работает с уже установленным бинарником (`auto_install=False`) и не пытается
скачать его сам в рантайме — только явная установка одним из способов выше.

Проверить, что всё на месте: `officecli --version`.

## Тесты

```bash
python -m pytest -q
```

Тесты заявок и видео не требуют ни `pypdf`/`PIL`/`pdf2image`, ни SDK `mcp`, ни модели
распознавания — недостающие зависимости подменяются заглушками в `conftest.py`, а тесты,
которым нужен настоящий сервер, скипаются. Половина «инструкций» тестами не покрыта:
менять её без ручной проверки на машине с poppler нельзя.

## MCP DEV на сервере с отдельным ServiceDesk

Для тестового MCP достаточно отдельного репозитория. В каталоге рядом с работающим
ServiceDesk выполните:

```bash
git clone https://github.com/Nikita857/ServiceDeskMCP.git servicedesk-mcp-dev
cd servicedesk-mcp-dev
umask 077
cp -n .env.dev.example .env.dev
```

В `.env.dev` укажите:

- `DEV_API_HOST` — DNS-имя или IPv4 локального ServiceDesk, доступного **с сервера**.
  Укажите адрес без схемы, пути и порта. Не используйте адрес или DNS-алиас прода.
- `DEV_API_TLS_NAME` — DNS-имя из сертификата для SNI, проверки сертификата и заголовка
  Host. Например, если тестовый nginx доступен по IP, а сертификат выдан на
  `sd.bormash.ru`, укажите IP в `DEV_API_HOST` и `sd.bormash.ru` в `DEV_API_TLS_NAME`.
  Шлюз подключается по `DEV_API_HOST`. Если имена совпадают, оставьте это поле пустым.
- `DEV_API_PORT` — HTTPS-порт этого ServiceDesk, например `2007` или `443`.
- `DEV_TLS_DIR` — абсолютный путь на сервере к каталогу с `fullchain.pem` и
  `privkey.pem` для `sd.bormash.ru`. Оба файла монтируются только для чтения.
- `DEV_API_CA_FILE` — путь к набору доверенных CA на сервере для проверки сертификата
  локального ServiceDesk. Если используется свой УЦ, укажите PEM его цепочки доверия.
- `DEV_MCP_EDGE_KEY` и `DEV_MCP_SERVICE_KEY` — два отдельных секрета DEV.
  Для каждого выполните `openssl rand -hex 32`. Не используйте ключи продакшена.

Запуск из каталога с `compose.dev.yml` на сервере:

```bash
dev() { docker compose -p servicedesk-mcp-dev --env-file .env.dev -f compose.dev.yml "$@"; }
dev config -q
dev up -d --build
dev ps
dev exec gateway-dev nginx -t
dev logs --tail=30 gateway-dev mcp-dev
```

Открывайте TCP 8443 только для нужных сетей. У проекта свои тома данных и кэша.
При первом запуске инструкции и шаблоны отсутствуют. Копии тестовых файлов можно
положить в `/app/data/instructions`, `/app/data/instructions_images`, `/app/data/videos`
и `/app/data/document_templates` контейнера `mcp-dev`. Пользователь `mcp` должен
иметь доступ к этим файлам. Модели распознавания видео нужно подготовить заранее,
поскольку контейнер Python подключён только к внутренней сети.

На локальном бэкенде с провайдером `local` настройте:

```dotenv
AI_AGENT_LOCAL_MCP_BASE_URL=https://sd.bormash.ru:8443
AI_AGENT_LOCAL_MCP_EDGE_KEY=<значение DEV_MCP_EDGE_KEY>
AI_AGENT_MCP_SERVICE_KEY=<значение DEV_MCP_SERVICE_KEY>
```

Перезапустите локальный бэкенд с новыми переменными. Для проверки из локального
ServiceDesk откройте чат и дождитесь зелёной точки и замка. Запросите текущую
дату через инструмент и список категорий из тестовой базы.

Внешние адреса — `https://sd.bormash.ru:8443/mcp` и `https://sd.bormash.ru:8443/health/auth`.
Их обслуживает `gateway-dev`. Внутри сети DEV обмен Python и nginx идёт по HTTP.
У nginx отдельный неопубликованный порт 8081 для запросов Python к `/api/v1/`.
Дальше nginx подключается по HTTPS к указанному DEV-бэкенду с проверкой сертификата.
При недоступности локального бэкенда переключения на прод нет.

Все клиенты одного экземпляра используют **один** ServiceDesk для выдачи и проверки
токенов хода. Для вызова инструмента стороннему клиенту нужны и заголовок
`X-MCP-Edge-Key`, и действующий Bearer от этого ServiceDesk. Служебный ключ
хранится только на серверной стороне. Поддержки входа через OAuth в этом профиле нет.

Для остановки используйте `dev down` без `-v`. Для обновления отдельного репозитория
на ветке `main` выполните `git pull --ff-only` и `dev up -d --build`.

## Зеркало PyPI для dev

В `compose.dev.yml` для Python-пакетов по умолчанию используется зеркало Tsinghua.
Для другого зеркала укажи в `.env.dev` публичный URL индекса без паролей и токенов.

```dotenv
MCP_PIP_INDEX_URL=https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple
MCP_PIP_TIMEOUT=60
```

Переменные относятся только к сборке. Для возврата на PyPI задай `MCP_PIP_INDEX_URL=https://pypi.org/simple`.
При изменении только Python-кода Docker переиспользует слой зависимостей. Первая сборка требует сети.
Для обычной сборки Dockerfile по умолчанию использует PyPI.

## RAGFlow 1.1.0 и локальный агент ServiceDesk

В обычном режиме задай переменные в `.env`, в dev используй только `.env.dev`.
Укажи корень сервиса без `/api/v1`. Старое имя `RAGFLOW_URL` остаётся запасным.

```dotenv
RAGFLOW_BASE_URL=https://ragflow.corp.example
RAGFLOW_API_KEY=<вставить локально>
RAGFLOW_SHARED_DATASET_IDS=kb1,kb2
RAGFLOW_USER_DATASETS='{"42":["kb3"]}'
RAGFLOW_LOCAL_RERANK_IDS=local-reranker
RAGFLOW_MAX_DOCUMENT_BYTES=104857600
```

- Общие базы доступны всем авторизованным пользователям агента. Дополнительные базы задаются по ID пользователя ServiceDesk. Для закрытой установки оставь общий список пустым и задай персональные разрешения. Разрешение на базу распространяется на все её документы, видимые сервисной учётной записи RAGFlow. Разделяй материалы с разными правами по базам. Без разрешённых баз инструменты не регистрируются.
- Изолируй MCP и RAGFlow во внутреннем контуре. Разрешай доступ только локальному клиенту ServiceDesk. Не подключай этот экземпляр к облачному Hub. Настрой локальные embeddings, OCR, LLM и reranker в RAGFlow и запрети внешний исходящий трафик. Список разрешённых rerank_id задаётся через запятую. Настройки провайдеров самого RAGFlow MCP не проверяет.
- В dev шлюз принимает только GET разрешённых путей и POST retrieval на внутреннем порту 8082. Ключ передаётся MCP, шлюз проксирует заголовок Bearer. Для работы вложений нужен обновлённый backend и исправная проверка TLS обратного вызова ServiceDesk. Пересоздай оба dev-сервиса из каталога MCP.

```powershell
docker compose -p servicedesk-mcp-dev --env-file .env.dev -f compose.dev.yml up -d --build --force-recreate
```

### Контракт MCP

| Инструмент и параметры | Ответ |
|---|---|
| `ragflow_list_datasets()` | datasets с dataset_id, name, description, document_count и metadata |
| `ragflow_list_documents(dataset_id, name="", page=1, page_size=10, file_type="", document_id="")` | documents, total, page. Подстрока названия, расширение или ID. Поля документа — dataset_id, document_id, name, size, type, metadata |
| `ragflow_search(question, dataset_ids=null, document_ids=null, similarity_threshold=0.2, keywords_similarity_weight=0.3, page=1, page_size=5, knn_top_k=1024, rerank_id=null)` | chunks, total, page. Вес ключевых слов 0 для векторного поиска, между 0 и 1 для гибридного |
| `ragflow_get_chunk(dataset_id, document_id, chunk_id)` | Один чанк |
| `ragflow_list_document_chunks(dataset_id, document_id, page=1, page_size=5, keywords="")` | chunks, total, page. Для соседних фрагментов листай без фильтра |
| `ragflow_download_document(dataset_id, document_id)` | Оригинал документа в текущем диалоге |
| `ragflow_get_image(dataset_id, document_id, chunk_id, image_id="", position_index=null)` | Одно изображение по image_id либо PNG области PDF по индексу positions с нуля |
| `ragflow_inspect_image(dataset_id, document_id, chunk_id, image_id="", position_index=null)` | Предпросмотр изображения для локального backend. Не отправляет изображение пользователю |
| `search_ragflow(query, limit=5)` | Старый формат results с text, document, document_id и chunk_id |

Страницы выдачи начинаются с 1, page_size от 1 до 20. Чанк содержит chunk_id, content (до 4000 символов), truncated, dataset_id, document_id, document_name, document_metadata, image_id, positions, pages, similarity, vector_similarity и term_similarity. Недоступные оценки и image_id равны null. При пустом pages страницу не указывай. Для PDF каждая рамка имеет вид [страница с 1, левая, правая, верхняя, нижняя]. Координаты в пунктах PDF от левого верхнего угла. Для других форматов не интерпретируй рамки как страницы.

Ответ вложения содержит dataset_id, document_id, image_id, filename, mime_type, size в байтах и attachment. Для иллюстрации добавляется chunk_id, для вырезки также position. Ссылка в маркере `[[SD_FILE|url|имя]]` подписана MinIO на 90 минут. LocalToolCallbacks извлекает её из текста до передачи результата модели. Этот клиент читает только TextContent. Нативные ImageContent и resource_link не требуются для отображения в ServiceDesk. Не передавай подписанную ссылку третьим лицам. После истечения срока запроси файл заново.

Для предварительного выбора изображения локальный агент вызывает `ragflow_inspect_image`. MCP проверяет доступ, скачивает только выбранную картинку или область PDF и возвращает backend уменьшенный JPEG до 1280 пикселей и 1 МиБ. Backend отдельно передаёт его в ту же локальную модель, получает описание и возвращает его агенту. Бинарные данные не добавляются в ответ чата и текстовый результат для агента. После этого агент прикрепляет выбранный оригинал через `ragflow_get_image`. За один ход разрешены до трёх визуальных проверок. Если модель не поддерживает изображения или запрос не удался, агент получает сообщение о недоступности проверки. Не подключай этот инструмент к внешнему MCP Hub, если данные должны оставаться внутри инфраструктуры.

Для AtomicChat Qwen4 GGUF у llama-server должен быть подключён совместимый проектор изображений через `--mmproj`. Наличие модели в GGUF само по себе не подтверждает, что проектор загружен. При отсутствии vision инструмент поиска и обычная отправка файлов продолжают работать, а визуальная проверка сообщает об ошибке.

Лимит скачивания исходного документа — 100 МиБ по умолчанию, задаётся через `RAGFLOW_MAX_DOCUMENT_BYTES`. Для извлечённых изображений и результата вырезки действует лимит 20 МиБ. На стороне ServiceDesk для PDF и изображений, переданных авторизованным MCP, действует отдельный `AI_AGENT_GENERATED_MEDIA_MAX_BYTES`, по умолчанию 100 МиБ. Для Office действует прежний `AI_AGENT_FILE_MAX_BYTES`, по умолчанию 20 МиБ. Общие лимиты загрузки ServiceDesk и шлюзов также должны пропускать файл с запасом под multipart. Увеличение лимита MCP само по себе не меняет лимиты ServiceDesk или nginx. Поддерживаются PDF, DOCX, XLSX, PNG, JPEG, BMP, GIF и WebP. Исходники не конвертируются. Временный файл удаляется при закрытии, результирующие вложения хранятся как файлы диалога. Дедупликация вложений действует в рамках одного хода до 60 секунд в процессе MCP. Если нет image_id и подходящих координат, вырезка недоступна. Для вырезки нужен локальный Poppler. Ошибки доступа и JSON вместо файла не создают вложение.

Если вложение не появилось, повтори запрос и посмотри журналы MCP и dev-шлюза:

```powershell
docker compose -p servicedesk-mcp-dev --env-file .env.dev -f compose.dev.yml logs --tail 150 mcp-dev gateway-dev
```

`RAGFlow request failed` указывает на запрос MCP к RAGFlow, `ServiceDesk attachment upload failed` — на передачу скачанного файла из MCP в ServiceDesk. Для HTTP-ошибок записывается статус, для сетевых ошибок — тип исключения. Проверяй также журнал backend и доступность подписанного URL MinIO из браузера пользователя. Не публикуй журналы без проверки на конфиденциальные данные. Снимок доступен только по найденному изображению или координатам фрагмента, произвольную страницу по её номеру этот инструмент пока не показывает.

### Примеры аргументов tools/call

Вместо демонстрационных идентификаторов подставляй значения, полученные предыдущим вызовом. Запрашивай только относящееся к ответу изображение. Скачивай оригинал по просьбе пользователя.

```json
[
  {"name":"ragflow_list_datasets","arguments":{}},
  {"name":"ragflow_list_documents","arguments":{"dataset_id":"kb1","name":"насос","file_type":"pdf"}},
  {"name":"ragflow_search","arguments":{"question":"Где сливной клапан?","dataset_ids":["kb1"],"document_ids":["d1"]}},
  {"name":"ragflow_get_chunk","arguments":{"dataset_id":"kb1","document_id":"d1","chunk_id":"c1"}},
  {"name":"ragflow_list_document_chunks","arguments":{"dataset_id":"kb1","document_id":"d1","page":2}},
  {"name":"ragflow_get_image","arguments":{"dataset_id":"kb1","document_id":"d1","chunk_id":"c1","image_id":"kb1-i1"}},
  {"name":"ragflow_get_image","arguments":{"dataset_id":"kb1","document_id":"d1","chunk_id":"c1","position_index":0}},
  {"name":"ragflow_download_document","arguments":{"dataset_id":"kb1","document_id":"d1"}}
]
```

Проверка без рабочей базы — `python -m unittest discover -s tests -p test_ragflow.py`. Используются MockTransport, локальный ASGI и синтетический PDF.

См. [REST API](https://ragflow.io/docs/v1.1.0/http_api_reference), [маршруты](https://github.com/infiniflow/ragflow/blob/43ee1ef65c11b15f6979c7a487fed7cc47a3da98/internal/router/router.go#L213-L220), [преобразование рамок](https://github.com/infiniflow/ragflow/blob/43ee1ef65c11b15f6979c7a487fed7cc47a3da98/internal/parser/parser/pdf_external_block.go#L340-L345).

## Справочник сотрудников

`list_users(name="", department="", position="", page=0, page_size=50)` ищет активных сотрудников по подстроке ФИО, названия отдела и должности без учёта регистра. Фильтры необязательные и объединяются условием «и»; страницы нумеруются с нуля, размер от 1 до 100. Ответ содержит общее количество совпадений и номер следующей страницы. Например: `list_users(department="ИТ", position="инженер", page=0, page_size=20)`.

MCP передаёт фильтры в `GET /api/v1/users/directory/search`, поэтому для поиска необходимо обновить и backend, и MCP-сервер. Запросы без фильтров используют совместимый маршрут `/api/v1/users/directory`. Доступ проверяется от имени пользователя с правом `PERM_USER_READ`; кэш страницы ограничен текущим токеном хода и параметрами запроса.
