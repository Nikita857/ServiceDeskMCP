# Диагностика Windows из чата ServiceDesk

**Мост — отдельный процесс `gateway-bridge.mjs` из этого репозитория.** Он принимает HTTP-запрос от Spring и вызывает `openclaw nodes invoke` на сервере Gateway. Привязка ПК в админке только определяет, чьему аккаунту доступны операции.

**Маршрут**

ServiceDesk → HTTPS на сервере Gateway → мост на `127.0.0.1:18870` → OpenClaw Gateway → Windows-узел.

Если OpenClaw уже видит ПК, а чат с Qwen работает, начните с шага 1. Настройки Qwen и MCP для заявок в этом случае менять не нужно.

## 1. Windows-ПК — подключить инструменты пилота

1. Скопируйте `mcp/diagnostics-pilot/protocol.mjs` и `mcp/diagnostics-pilot/windows-mcp.mjs` в `C:\ServiceDeskDiagnostics`.
2. Под учётной записью, которая запускает Windows-узел, выполните `openclaw config file`. Добавьте в этот конфиг запись ниже, сохранив существующие настройки. Путь к `node.exe` проверьте командой `(Get-Command node).Source`.

```json5
{
  nodeHost: {
    mcp: {
      servers: {
        "servicedesk-diagnostics": {
          command: "C:\\Program Files\\nodejs\\node.exe",
          args: ["C:\\ServiceDeskDiagnostics\\windows-mcp.mjs"],
          env: { SD_DESKTOP_APPROVAL_KEY: "КЛЮЧ_ПОДТВЕРЖДЕНИЙ" },
          toolFilter: { include: ["windows_version", "desktop_operation_catalog", "desktop_operation_run"] }
        }
      }
    }
  }
}
```

3. Для действий, меняющих состояние, сгенерируйте отдельный секрет командой `openssl rand -hex 32` на сервере. Передайте его Windows MCP как `SD_DESKTOP_APPROVAL_KEY` и Spring как `AI_AGENT_LOCAL_DESKTOP_APPROVAL_KEY`. Это ключ подтверждений, мосту он не нужен. Для одних проверок на чтение можно убрать `env` из примера и пропустить эту настройку.
4. Для прямых вызовов каталога и операций через мост отключите публикацию инструментов Windows-узлов для моделей на Gateway командой `openclaw config set gateway.nodes.pluginTools.enabled false --strict-json`. Настройка действует на все узлы этого Gateway. Затем добавьте `SD_DESKTOP_OPENCLAW_BRIDGE: "true"` в `env` сервера `servicedesk-diagnostics` на Windows. OpenClaw исключает инструменты с видимостью `app` даже из прямых вызовов. Этот режим делает их доступными для вызова мостом. Действия, меняющие состояние ПК, по-прежнему требуют подписанного подтверждения ServiceDesk.
5. Перезапустите установленный узел командой `openclaw node restart`. Если узел запущен в терминале, остановите его и запустите той же командой, что раньше.
6. Для перезапуска службы печати учётной записи процесса OpenClaw нужны Windows-права на запуск и остановку `Spooler`. Первую проверку делайте через чтение версии Windows, для него эти права не нужны.

## 2. Сервер Gateway — запустить мост и проверить его локально

Команды ниже — для Bash на сервере OpenClaw Gateway. Используйте ту же серверную учётную запись, под которой работает `openclaw nodes status --json`. Скопируйте на сервер `mcp/diagnostics-pilot/gateway-bridge.mjs` и `mcp/diagnostics-pilot/protocol.mjs` в один каталог, например `~/servicedesk-diagnostics`.

```bash
openclaw nodes status --json
cd ~/servicedesk-diagnostics
export SD_DIAGNOSTICS_NODE_ID='ПОЛНЫЙ_ID_WINDOWS_УЗЛА'
openssl rand -hex 32
read -rs -p 'Ключ моста: ' SD_DIAGNOSTICS_BRIDGE_KEY
printf '\n'
export SD_DIAGNOSTICS_BRIDGE_KEY
node gateway-bridge.mjs
```

Из `nodes status` возьмите полный ID подключённого узла из 64 строчных шестнадцатеричных символов. `openssl` выводит новый ключ. Сохраните его и вставьте на запросе `Ключ моста`. Через несколько шагов **тот же ключ** понадобится в `.env` ServiceDesk. Оставьте эту консоль открытой. Мост должен вывести `Diagnostics bridge listening on 127.0.0.1:18870`. Для постоянного запуска используйте свой менеджер служб и передайте ему эти же две переменные окружения.

В **другой консоли на сервере Gateway** задайте тот же ID, введите тот же ключ и проверьте чтение версии Windows.

```bash
SD_DIAGNOSTICS_NODE_ID='ПОЛНЫЙ_ID_WINDOWS_УЗЛА'
read -rs -p 'Ключ моста: ' SD_DIAGNOSTICS_BRIDGE_KEY
printf '\n'
curl -sS --max-time 30 -i -X POST http://127.0.0.1:18870/diagnostics/windows_version \
  -H "Authorization: Bearer $SD_DIAGNOSTICS_BRIDGE_KEY" \
  -H "X-Diagnostics-Node-Id: $SD_DIAGNOSTICS_NODE_ID"
```

Успех — `HTTP 200` и тело вроде `{"operation":"windows_version","output":"10.0.26100"}`. Если этого нет, сначала исправьте локальный вызов.

При `502` проверьте тот же инструмент напрямую через OpenClaw из этой консоли.

```bash
openclaw nodes invoke --json --node "$SD_DIAGNOSTICS_NODE_ID" \
  --command mcp.tools.call.v1 \
  --params '{"server":"servicedesk-diagnostics","tool":"windows_version","arguments":{}}'
```

Если CLI сообщает, что команда запрещена, откройте конфиг Gateway через `openclaw config file`. Проверьте, что `mcp.tools.call.v1` разрешена для узла и отсутствует в `gateway.nodes.commands.deny`. Если CLI не находит `servicedesk-diagnostics`, сверьте имя сервера из шага 1 и перезапустите Windows-узел.

Затем получите версии и отпечатки операций. В каталоге должны появиться в том числе `windows_version`, `restart_print_spooler` и `windows_time_zone`.

```bash
curl -fsS --max-time 30 -X POST http://127.0.0.1:18870/diagnostics/catalog \
  -H "Authorization: Bearer $SD_DIAGNOSTICS_BRIDGE_KEY" \
  -H "X-Diagnostics-Node-Id: $SD_DIAGNOSTICS_NODE_ID" \
  | jq -r '.[] | [.id, .version, .fingerprint] | join(":")'
```

Скопируйте строки выбранных операций в `AI_AGENT_LOCAL_DESKTOP_OPERATIONS` из шага 4 через запятую. Для пробы достаточно `windows_version`, `restart_print_spooler` и `windows_time_zone`. Изменение контракта меняет отпечаток. После обновления Windows-исполнителя пересмотрите изменившиеся операции и подтвердите нужные версии новым значением в ServiceDesk.

## 3. Сервер Gateway — дать Spring доступ к мосту

Если ServiceDesk в Docker, добавьте этот `location` в **существующий HTTPS-vhost на сервере Gateway**, например в тот же, через который Windows подключается к OpenClaw. Пример рассчитан на nginx, который работает на хосте сервера. У него `127.0.0.1:18870` указывает на мост. У nginx в контейнере upstream должен указывать на адрес моста, доступный из этого контейнера.

```nginx
location /diagnostics/ {
    proxy_pass http://127.0.0.1:18870;
    proxy_set_header Authorization $http_authorization;
    proxy_set_header X-Diagnostics-Node-Id $http_x_diagnostics_node_id;
    proxy_read_timeout 30s;
}
```

Проверьте nginx командой `sudo nginx -t` и примените изменения через `sudo systemctl reload nginx`, если nginx работает как служба systemd. Используйте HTTPS-имя, доступное из контейнера ServiceDesk, и сертификат, которому доверяет Java. Можно использовать внутреннее имя. Если Spring запущен напрямую на сервере Gateway в той же сетевой среде, укажите `http://127.0.0.1:18870` и пропустите настройку nginx. В Docker этот адрес указывает на сам контейнер Spring.

## 4. Сервер ServiceDesk — задать адрес, ключ и допуск операций

Если HTTPS моста подписан внутренним CA, поместите публичный сертификат CA в `openclaw/ca.crt` внутри тома `certs` основного Compose. Бэкенд видит его по пути `/app/certs/openclaw/ca.crt` и при запуске импортирует вместе с CA Elasticsearch в копию системного Java truststore. Пересоберите и пересоздайте бэкенд из основного `compose.yml`.

В корневом `.env` рядом с `compose.yml` добавьте блок ниже. `claw.example.test` — пример. Подставьте фактический адрес из предыдущего шага. В URL не добавляйте `/diagnostics`, Spring сам добавит этот путь.

```dotenv
AI_AGENT_LOCAL_DIAGNOSTICS_ENABLED=true
SD_DIAGNOSTICS_NODE_ID=ПОЛНЫЙ_ID_WINDOWS_УЗЛА
AI_AGENT_LOCAL_DIAGNOSTICS_BRIDGE_URL=https://claw.example.test
AI_AGENT_LOCAL_DIAGNOSTICS_BRIDGE_KEY=КЛЮЧ_ИЗ_ШАГА_2
AI_AGENT_LOCAL_DESKTOP_OPERATIONS=СТРОКИ_ИЗ_КАТАЛОГА_ЧЕРЕЗ_ЗАПЯТУЮ
AI_AGENT_LOCAL_DESKTOP_APPROVAL_KEY=КЛЮЧ_ПОДТВЕРЖДЕНИЙ_ИЗ_ШАГА_1
```

`SD_DIAGNOSTICS_NODE_ID` и значение ключа должны совпадать на обеих сторонах. `SD_DIAGNOSTICS_BRIDGE_KEY` — имя ключа на сервере Gateway, `AI_AGENT_LOCAL_DIAGNOSTICS_BRIDGE_KEY` — имя этого же ключа в ServiceDesk. Токены Gateway, llama-swap и MCP используются в других соединениях.
Пустой `AI_AGENT_LOCAL_DESKTOP_OPERATIONS` скрывает операции ПК в чате, даже если привязка уже есть.
Без ключа подтверждений доступны только операции на чтение. Текущий протокол каталога поддерживает операции без входных параметров.

Из каталога с `compose.yml` пересоздайте контейнеры. Команда с `--build` нужна при первом обновлении кода пилота.

```bash
docker compose config --quiet
docker compose up -d --build backend frontend
docker compose ps backend frontend
docker compose logs --tail=80 backend
```

Если код уже был собран и меняли только эти переменные, достаточно `docker compose up -d backend`. При включённой диагностике отсутствие URL или ключа останавливает запуск локального агента вместе со Spring. При `AI_AGENT_LOCAL_DIAGNOSTICS_ENABLED=false` диагностика выключена.

**Проверьте маршрут из контейнера Spring.** Команда берёт значения из окружения контейнера и выводит только HTTP-ответ проверки.

```bash
docker compose exec -T backend sh -c '
  curl -sS --max-time 30 -i -X POST "${AI_AGENT_LOCAL_DIAGNOSTICS_BRIDGE_URL%/}/diagnostics/catalog" \
    -H "Authorization: Bearer $AI_AGENT_LOCAL_DIAGNOSTICS_BRIDGE_KEY" \
    -H "X-Diagnostics-Node-Id: $SD_DIAGNOSTICS_NODE_ID"
'
```

## 5. Чат — проверить под привязанным пользователем

1. Если ПК уже привязан, пропустите этот шаг. Иначе откройте **Администрирование → Пользователи → Действия → ПК для ИИ-диагностики → Привязать ПК**. Сверьте ID узла.
2. Под этим пользователем откройте новый ИИ-чат и напишите «Проверь версию Windows на моём ПК». Дождитесь карточки с результатом.
3. На тестовом ПК попросите «Перезапусти службу печати на моём ПК». Сначала нажмите **Отклонить** и проверьте, что перезапуск не появился в журнале моста. В новом запросе нажмите **Выполнить один раз**. Ожидаемый результат — `Spooler=Running`. Перезапуск может прервать текущую печать.
4. Напишите «Проверь часовой пояс Windows». Этот обработчик подключается тем же каталогом без отдельного имени инструмента в Spring и без нового маршрута в мосте.

### Если не работает

| Где остановилось | Что проверить |
| --- | --- |
| Локальный запрос к мосту возвращает `401` | Сверьте ключ в запущенном процессе моста и консоли, из которой тестируете. |
| Мост возвращает `409` | Сверьте полный ID узла и заголовок `X-Diagnostics-Node-Id`. |
| Мост возвращает `502` | Проверьте его журнал. `invoke` указывает на сбой вызова CLI, `validate_result` на неожиданный ответ узла. Проверьте `openclaw nodes status --json` под учёткой процесса моста. Для пути к CLI можно задать `SD_DIAGNOSTICS_OPENCLAW_BIN`. |
| Локальный запрос работает, из контейнера нет | Проверьте DNS HTTPS-имени, маршрут до nginx, сертификат и передачу двух заголовков. |
| Curl из контейнера работает, в чате пусто | Проверьте привязку и журнал Spring. `Local agent round completed` с `toolCalls=0` означает, что Qwen ответил текстом. `Desktop operation dispatched` означает, что Spring начал вызов моста. При ошибке вроде `PKIX path building failed` проверьте сертификат в truststore Java. |
| Чтение работает, перезапуск не подтверждает результат | Проверьте права Windows-учётки на `Spooler` и состояние службы перед повторной попыткой. |

### Если чат или OpenClaw поднимаются с нуля

- Для Qwen через llama-swap задайте `AI_AGENT_ENABLED=true`, `AI_AGENT_PROVIDER=local`, `AI_AGENT_LOCAL_BASE_URL` с суффиксом `/v1`, `AI_AGENT_LOCAL_API_KEY` и `AI_AGENT_LOCAL_MODEL`. Возьмите ID модели из `GET /v1/models`. Включите `NEXT_PUBLIC_AGENT_ENABLED=true` и пересоберите фронтенд.
- Для серверного MCP заявок задайте `AI_AGENT_LOCAL_MCP_BASE_URL` без `/sse`, `AI_AGENT_LOCAL_MCP_EDGE_KEY` и `AI_AGENT_MCP_SERVICE_KEY`. Порядок запуска и настройки ключей есть в [гайде MCP ServiceDesk](../README.md#docker).
- Для нового OpenClaw Gateway настройте HTTPS/WSS, подключите Windows-узел через **Devices** и одобрите `mcp.tools.call.v1` для пилота. [Запуск Gateway](https://docs.openclaw.ai/cli/gateway/running) · [Подключение узла](https://docs.openclaw.ai/gateway/pairing) · [MCP на узле](https://docs.openclaw.ai/nodes/mcp-and-skills)

### Делегирование задачи OpenClaw

Когда мост подтвердил доступ к привязанному Windows-узлу, запросы на диагностику и работу с этим ПК по умолчанию делегируются OpenClaw. Spring передаёт исходный запрос и материал из MCP, если нашёл подходящий. Общие вопросы и просьбы дать инструкцию для самостоятельных действий остаются обычными запросами чата. Если мост недоступен при начале хода, чат показывает ранее настроенные операции из каталога. Для явного отключения делегирования задайте `AI_AGENT_LOCAL_DIAGNOSTICS_DELEGATION_ENABLED=false`.

При запуске моста рядом с Gateway нужны `gateway-bridge.mjs`, `openclaw-task.mjs` и `protocol.mjs`. Мост принимает `SD_OPENCLAW_TASK_AGENT` с идентификатором отдельного агента, `SD_OPENCLAW_TASK_GATEWAY_PORT` с портом loopback Gateway и `SD_OPENCLAW_TASK_GATEWAY_TOKEN` с локальным токеном Gateway.

Для агента `servicedesk-pc` отключите загрузку файлов его рабочей области в запросы модели. Это убирает инструкции инициализации агента из сеансов диагностики Windows.

```bash
openclaw config set agents.entries.servicedesk-pc.contextInjection never
```

До включения проверьте профиль агента и политику исполнения на Gateway и Windows. Gateway должен видеть один зарегистрированный Windows-узел с ID из привязки ServiceDesk. Профиль ограничивает доступ к этому узлу и задаёт доступные проверки. Для действий, меняющих состояние ПК, Gateway должен требовать подтверждения. Мост показывает в чате подтверждения для подготовленных команд перезапуска Spooler и чтения часового пояса `tzutil.exe /g`. Для чтения часового пояса можно запомнить согласие до завершения текущей задачи OpenClaw. [Политика инструментов](https://docs.openclaw.ai/gateway/config-tools/tool-policy) · [Подтверждения OpenClaw](https://docs.openclaw.ai/tools/exec-approvals)

Проверьте чат под привязанным пользователем. На запрос «После обновления перестал печатать принтер» сначала должен отобразиться поиск инструкции, затем ход проверок из Gateway. Для проверки карточки перезапуска сначала нажмите «Отклонить» и убедитесь, что агент зафиксировал отказ.

Локальные тесты моста и протокола из корня репозитория — `node --test mcp/diagnostics-pilot/diagnostics.test.mjs`.
