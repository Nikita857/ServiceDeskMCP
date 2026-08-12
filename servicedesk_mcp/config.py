"""Конфигурация сервера: пути, лимиты, адреса бэкенда. Состояния здесь нет."""
import os
from typing import Optional

import httpx

# poppler нужен только pdf2image и только на Windows. Раньше os.add_dll_directory
# вызывался безусловно и ронял импорт модуля на Linux (AttributeError) и на машине
# без poppler (FileNotFoundError).
POPPLER_PATH: Optional[str] = None
_poppler_candidate = os.environ.get("POPPLER_BIN", r"C:\poppler\Library\bin")
if os.name == "nt" and os.path.isdir(_poppler_candidate):
    POPPLER_PATH = _poppler_candidate
    os.add_dll_directory(POPPLER_PATH)
    os.environ["PATH"] = POPPLER_PATH + os.pathsep + os.environ.get("PATH", "")

# Пути считаем от корня проекта, а не от текущей рабочей директории процесса,
# иначе запуск сервера из другой папки ломает поиск инструкций.
#
# Корень — это каталог НАД пакетом (там же, где лежал прежний mcp.py). Так расположение
# my_app_instructions относительно сервера не изменилось при разбиении на модули.
_PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_DIR = os.path.abspath(
    os.environ.get("INSTRUCTIONS_DIR", os.path.join(_PROJECT_DIR, "my_app_instructions"))
)
IMAGES_DIR = os.path.abspath(
    os.environ.get("INSTRUCTIONS_IMAGES_DIR", os.path.join(_PROJECT_DIR, "my_app_instructions_images"))
)

ALLOWED_EXTENSIONS = (".pdf", ".txt")

# Скриншоты уезжают в ответ тула как base64 внутри текста (так их забирает
# YandexAiAgentLlmGateway), поэтому каждая картинка — это реальные токены в контексте.
# Отсюда: по умолчанию не отдаём их пачкой, а поштучно.
INCLUDE_SCREENSHOTS_BY_DEFAULT = False
MAX_INLINE_SCREENSHOTS = 1

# Высота рендера в пикселях. Задаётся напрямую вместо dpi: pdf2image умеет
# масштабировать на этапе рендера (-scale-to-y), поэтому большой dpi с последующим
# thumbnail() был чистой тратой CPU и памяти при том же результате.
#
# Целая страница A4 при высоте 400px — это ~282px в ширину на весь лист: встроенный
# в неё скриншот интерфейса ужимается примерно в 4 раза и становится нечитаемым.
# Поэтому показывать пользователю нужно не страницу, а саму встроенную картинку
# (get_instruction_image) — она лежит в PDF в исходном разрешении.
SCREENSHOT_MAX_HEIGHT = 1000
EXPORT_MAX_HEIGHT = 800
JPEG_QUALITY = 65

# Отдельные настройки для фрагмента (встроенной картинки): её показывают пользователю,
# поэтому качество важнее экономии — она всё равно меньше целой страницы.
FRAGMENT_MAX_HEIGHT = 1000
FRAGMENT_JPEG_QUALITY = 82

# Ограничители, чтобы один вызов не съел всю память и всё время.
MAX_PAGES_PER_RENDER = 50
RENDER_CHUNK_SIZE = 10
MAX_SEARCH_MATCHES_PER_FILE = 3
MAX_EMBEDDED_IMAGES = 50
SEARCH_SNIPPET_RADIUS = 50

# Ниже этого размера картинка почти наверняка декоративная (маркер списка, логотип,
# линейка) — в каталоге такие не показываем, чтобы модель не выбрала их вместо скриншота.
MIN_MEANINGFUL_IMAGE_PX = 80

# --- Расшифровка видео ---
#
# Видео лежат отдельно от инструкций: в BASE_DIR попадает только результат расшифровки,
# иначе search_instructions начнёт натыкаться на .mp4 и пытаться извлечь из них текст.
VIDEO_DIR = os.path.abspath(
    os.environ.get("VIDEOS_DIR", os.path.join(_PROJECT_DIR, "my_app_videos"))
)
VIDEO_EXTENSIONS = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".mp3", ".wav", ".m4a", ".ogg")

# Отдельный ffmpeg не нужен: faster-whisper тянет PyAV, а тот несёт в себе библиотеки
# ffmpeg и декодирует видеоконтейнеры сам.
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")
WHISPER_DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")
# int8 — единственный вменяемый вариант на CPU: float16 там не поддерживается,
# а float32 занимает вчетверо больше памяти при той же точности распознавания.
WHISPER_COMPUTE_TYPE = os.environ.get("WHISPER_COMPUTE_TYPE", "int8")
WHISPER_LANGUAGE = os.environ.get("WHISPER_LANGUAGE", "ru")

# Расшифровка часового видео на CPU идёт десятки минут и занимает всю память под модель,
# поэтому: одна задача за раз и потолок на длительность.
MAX_VIDEO_DURATION_SECONDS = int(os.environ.get("MAX_VIDEO_DURATION_SECONDS", 3 * 60 * 60))

# Готовые задачи держим в памяти, чтобы модель успела спросить результат.
TRANSCRIPTION_JOB_TTL_SECONDS = 24 * 60 * 60

# Суффикс в имени файла — чтобы и модель, и человек в list_instructions сразу видели,
# что это расшифровка, а не написанная руками инструкция.
TRANSCRIPT_SUFFIX = " (расшифровка видео)"

# --- Распознавание текста на сканах (OCR) ---
#
# Отсканированная инструкция — это PDF, внутри которого вместо текста лежат картинки
# страниц. pypdf извлекает из неё пустоту, поэтому search_instructions такой файл просто
# не находит, а модель уверенно отвечает «в инструкциях этого нет». Лечится распознаванием
# текста: страницы рендерятся в картинки и прогоняются через Tesseract.
#
# Tesseract — внешняя программа, как и poppler. Её нужно поставить на машину сервера
# (Windows: установщик UB Mannheim, обязательно с галочкой Russian language data).
_tesseract_default = (r"C:\Program Files\Tesseract-OCR\tesseract.exe"
                      if os.name == "nt" else "tesseract")
TESSERACT_CMD = os.environ.get("TESSERACT_CMD", _tesseract_default)

# rus+eng, а не просто rus: в инструкциях к оборудованию сплошь латинские обозначения
# режимов, артикулы и названия кнопок, и на чисто русской модели они превращаются в кашу.
TESSERACT_LANG = os.environ.get("TESSERACT_LANG", "rus+eng")

# Качество распознавания упирается в разрешение рендера. 300 dpi — стандарт для OCR:
# ниже начинают сыпаться мелкие цифры и индексы, выше растёт время без выигрыша в точности.
OCR_DPI = int(os.environ.get("OCR_DPI", 300))

# Страница A4 при 300 dpi в оттенках серого — это ~8 МБ в памяти. Держим в работе
# несколько штук, а не весь документ.
OCR_PAGE_CHUNK = 5

# Скан на 500 страниц — это часы работы; лучше честно отказаться, чем занять сервер
# до вечера. Границу можно поднять переменной окружения.
MAX_OCR_PAGES = int(os.environ.get("MAX_OCR_PAGES", 300))

# Признак «страница — скан»: осмысленный текстовый слой даёт хотя бы пару строк.
# Единичные символы попадаются и на сканах — их оставляет колонтитул или номер страницы.
OCR_MIN_CHARS_PER_PAGE = 40

# Как и у расшифровки видео, результат кладётся в папку инструкций отдельным .txt —
# оттуда его сразу видят search_instructions и read_instruction.
OCR_SUFFIX = " (распознанный текст)"

OCR_JOB_TTL_SECONDS = 24 * 60 * 60

# --- Сетевые параметры сервера ---
#
# FastMCP всегда передаёт host/port в Settings() явными kwargs (см. FastMCP.__init__),
# поэтому переменные окружения вида FASTMCP_HOST сами по себе не подхватываются —
# нужно читать их здесь и прокидывать в build_server()/run() руками.
MCP_HOST = os.environ.get("MCP_HOST", "127.0.0.1")
MCP_PORT = int(os.environ.get("MCP_PORT", 8000))

# --- Создание тикетов ---
#
# Тикет создаётся обычным POST /api/v1/tickets под JWT самого пользователя, а не через
# отдельный «служебный» эндпоинт: так бесплатно работают RBAC (PERM_TICKET_CREATE),
# bean-валидация, события RabbitMQ, Envers и индексация в Elasticsearch — ровно как при
# создании тикета из интерфейса. Свой эндпоинт пришлось бы аутентифицировать заново.
#
# URL внутренний: сюда ходит сам MCP-сервер, а не Yandex. В docker-compose это имя
# сервиса бэкенда, а не публичный адрес.
API_BASE_URL = os.environ.get("SERVICEDESK_API_URL", "http://192.168.0.71:2007").rstrip("/")
CREATE_TICKET_URL = f"{API_BASE_URL}/api/v1/tickets"

# Берём полный список (CategoryDetailResponse), а не /user-selectable: только в детальном
# DTO есть recommendedLineId, а он и определяет маршрутизацию (см. _pick_category).
# Фильтр userSelectable/GENERAL делаем здесь же, чтобы модель не видела скрытых категорий.
CATEGORIES_URL = f"{API_BASE_URL}/api/v1/categories"

# Вызов тула блокирует ход LLM-хода: зависший запрос к бэкенду = зависший ответ агента.
API_TIMEOUT = httpx.Timeout(15.0, connect=5.0)

# --- Служебная аутентификация MCP -> бэкенд (замена JWT из аргумента тула) ---
#
# Аутентификация двухфакторная, и роли факторов разные:
#
# 1. MCP_SERVICE_KEY — общий статический секрет с бэкендом (ai.agent.mcp.service-key /
#    AI_AGENT_MCP_SERVICE_KEY). Необходим, но недостаточен. Он никогда не покидает пару
#    «MCP ↔ бэкенд» и не попадает к провайдеру LLM.
# 2. Пер-ходовой токен — приходит аргументом тула из переменной промпта и определяет,
#    от чьего имени выполняется запрос. Живёт минуты и привязан к конкретному диалогу,
#    поэтому его утечка в историю промптов у провайдера не даёт действовать за
#    произвольного пользователя.
#
# Всё это собирается в servicedesk_mcp/auth.py — единственном месте, где строятся
# заголовки исходящих запросов к бэкенду.
MCP_SERVICE_KEY = os.environ.get("MCP_SERVICE_KEY", "")
MCP_SERVICE_KEY_HEADER = "X-MCP-Service-Key"
MCP_TURN_TOKEN_HEADER = "X-MCP-Turn-Token"

# Форма пер-ходового токена: sdt_ + 32 буквоцифры (см. McpTurnTokenService на бэкенде).
# Префикс нужен, чтобы отличать его от JWT без похода в сеть — на этом различении
# держится независимый выкат бэкенда и MCP.
TURN_TOKEN_PREFIX = "sdt_"
TURN_TOKEN_BODY_LENGTH = 32

# DEPRECATED: старая схема, где личность выводилась из присланного id диалога —
# предъявитель служебного ключа мог назвать любой. Удаляется вместе с JWT-веткой в auth.py.
MCP_CONVERSATION_ID_HEADER = "X-MCP-Conversation-Id"

TICKET_TITLE_MAX = 250
TICKET_LINK_MAX = 1000
VALID_PRIORITIES = ("LOW", "MEDIUM", "HIGH", "URGENT")

# Модель повторяет вызов, если ответ показался ей неудачным (обрыв стрима, таймаут на
# её стороне), — а тикет к этому моменту уже создан. Держим короткую память «этот же
# пользователь только что просил ровно такой же тикет» и отдаём тот же номер вместо
# второго дубля в очереди поддержки.
TICKET_DEDUPE_TTL_SECONDS = 300

# Справочник категорий меняется вручную и очень редко, а нужен на каждом создании тикета.
# Кэш общий на процесс: getAllCategories не фильтрует по пользователю, ответ у всех один.
CATEGORIES_CACHE_TTL_SECONDS = 600

# --- Справочник сотрудников ---
#
# GET /api/v1/users/directory (UserController) — облегчённый эндпоинт без ролей/permissions,
# доступен с USER_READ (есть у ROLE_USER), в отличие от /api/v1/admin/users, который требует
# USER_MANAGE и вернул бы 403 рядовому сотруднику. Ответ не зависит от того, кто спрашивает,
# поэтому кэшируется так же, как справочник категорий.
USERS_DIRECTORY_URL = f"{API_BASE_URL}/api/v1/users/directory"
USERS_DIRECTORY_PAGE_SIZE = int(os.environ.get("USERS_DIRECTORY_PAGE_SIZE", 400))
USERS_DIRECTORY_CACHE_TTL_SECONDS = 600

# --- Заполнение документов (Word/Excel) ---
#
# Шаблон приходит вложением в чат агента: бэкенд кладёт его в MinIO и отдаёт модели
# file_id прямо в тексте промпта. Сам файл MCP-сервер качает у бэкенда под JWT
# пользователя — тем же способом и с теми же проверками прав, что и создание тикета.
AGENT_FILE_CONTENT_URL = f"{API_BASE_URL}/api/v1/agent/files/{{file_id}}/content"
AGENT_FILE_UPLOAD_URL = f"{API_BASE_URL}/api/v1/agent/files/generated"

# Заполнение из шаблона на диске сервера (fill_template) идёт без вложения пользователя,
# поэтому бэкенду нечего резолвить как sourceFileId — вместо него шлём conversationId,
# и права проверяются по владению диалогом.
AGENT_FILE_UPLOAD_FROM_TEMPLATE_URL = f"{API_BASE_URL}/api/v1/agent/files/generated-from-template"

# Файл на десяток мегабайт по локальной сети едет заметно дольше JSON'а с категориями,
# поэтому таймаут свой, а не API_TIMEOUT.
DOCUMENT_TIMEOUT = httpx.Timeout(60.0, connect=5.0)

# --- Название диалога ---
#
# Диалог создаётся фронтом без названия (title=null, в сайдбаре — «Без темы»), автогенерации
# на фронте нет. Агент сам придумывает короткое название по первому сообщению пользователя
# и вызывает set_conversation_title — обычный PATCH под JWT пользователя, права те же,
# что и на сам чат (PERM_AI_AGENT_USE), отдельного эндпоинта для агента заводить не пришлось.
CONVERSATION_TITLE_URL_TEMPLATE = f"{API_BASE_URL}/api/v1/agent/conversations/{{conversation_id}}/title"
CONVERSATION_TITLE_MAX = 250

# .doc и .xls (бинарный формат до Office 2007) не поддерживаются — движок (officecli)
# читает только форматы Office Open XML.
DOCUMENT_EXTENSIONS = (".docx", ".xlsx", ".pptx")
MAX_DOCUMENT_BYTES = int(os.environ.get("MAX_DOCUMENT_BYTES", 20 * 1024 * 1024))

# officecli (github.com/iOfficeAI/OfficeCLI) — движок заполнения docx/xlsx/pptx, см.
# documents/officecli.py. Самодостаточный бинарник без Office; по умолчанию берём с PATH —
# именно туда его кладёт официальный установщик (~/.local/bin на Linux/macOS,
# %LOCALAPPDATA%\OfficeCLI на Windows), как TESSERACT_CMD выше для tesseract.
OFFICECLI_BIN = os.environ.get("OFFICECLI_BIN", "officecli")

# Скачанный шаблон живёт в кэше между вызовами: inspect_document и fill_document идут
# подряд в одном ходе модели и качали бы один и тот же файл дважды.
DOCUMENT_CACHE_TTL_SECONDS = 600

# Заготовленные бланки (приказы, акты и т.п.), которые администратор кладёт на сервер
# заранее — агент заполняет их без вложения от пользователя. Отдельная папка от
# my_app_instructions: иначе search_instructions начал бы находить .docx/.xlsx как
# текстовые инструкции и пытался бы извлекать из них текст.
TEMPLATES_DIR = os.path.abspath(
    os.environ.get("DOCUMENT_TEMPLATES_DIR", os.path.join(_PROJECT_DIR, "my_app_document_templates"))
)

# Карта документа уходит в контекст модели целиком, поэтому её размер ограничен.
# Бланк на пару страниц укладывается с запасом; на выгрузке из 1С на 5000 строк
# показываем начало и честно говорим, что дальше строки такие же.
MAX_MAP_PARAGRAPHS = 200
MAX_MAP_TABLE_ROWS = 30
MAX_MAP_SHEET_ROWS = 60
MAX_MAP_SHEET_COLUMNS = 30
MAX_MAP_SLIDES = 60
MAX_MAP_SHAPES_PER_SLIDE = 30
MAP_TEXT_LIMIT = 300

# Потолки на одну правку и на пачку: защита от того, что модель вывалит в документ
# весь свой контекст.
MAX_EDITS_PER_CALL = 500
MAX_EDIT_VALUE_LENGTH = 5000
MAX_EXTRA_ROWS = 200
MAX_EXTRA_PARAGRAPHS = 100
MAX_EXTRA_SLIDES = 50
