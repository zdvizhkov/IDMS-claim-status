# 8:34 23.09.2025  
  Расписание и окно

  - Инициализация (однократно): запрос за 24 часа, секунд нет: Start=now_utc-24h, End=now_utc, формат YYYY-MM-DDTHH:MM:00.000Z. Ничего
  не сохраняем по заявкам; считаем max_seen_createTime.
  - Дальше каждые 10 минут: Start=WM_minute, End=now_minute. Я добавлю защитный overlap 1 мин (Start = max(WM_minute-1m, now_minute-
  24h)) чтобы не потерять записи на границе минут при усечении секунд. Если хотите, можно выставить overlap=0.
  - Обновление WM: после каждого опроса WM = max(WM, max(createTime в ответе)), для запроса используем WM, усечённый до минут.

  Хранилище (SQLite)

  - claims: суррогатный PK id; логическая уникальность — (unique_id, create_time_utc). Поля: code/dist/status/fees/currency/message/
  create_time_utc/part_outputs_json, first_seen_at_utc, last_seen_at_utc, first_poll_id, last_poll_id, last_payload_json.
  - poll_claims (история): poll_id, claim_id, create_time_utc, payload_json; PK(poll_id, claim_id).
  - state: key PK, value (сюда кладём watermark в ISO-8601, с секундами).

  Поток обработки

  - Каждый запуск пишет строку в polls (видно “дату выполнения запроса”) и полный снимок payload в poll_claims (видно, в каком запросе
  запись вернулась).
  - claims обновляется через upsert по unique_id; хранит полный последний payload и метки first/last seen.
  - Формат времён в БД — UTC ISO-8601; в запросах — до минут, .000Z.

  Гарды и нюансы

  - Без дробления окна. Кэп по глубине: не дальше 24h назад от текущего запуска.
  - Риск “поздних” записей с createTime < WM: их не будет видно при чистой схеме WM→now. Поэтому предлагаю минимальный overlap=1m (можно
  0/5/10м по вашему выбору).
  - Если начальный 24h-опрос вернул 0 записей — WM ставлю в now_minute-24h, чтобы следующее окно всё равно накрывало последние сутки.

  План реализации

  - Схема БД + состояние watermark.
  - Клиент API (POST, таймауты, повторы) + округление времени до минут.
  - Режим seed-only (24h, только обновить WM и polls).
  - Регулярный опрос: окно WM→now, запись истории и полных данных, обновление WM.
  - CLI и инструкция для Windows Task Scheduler.

  Готов сгенерировать скрипты в проекте (Python, без внешних зависимостей). Подтвердите:

  - overlap минут на границе: 1 мин устраивает?
  - Оставляем кап по глубине 24 часа от текущего опроса?
  - Можно приступить к созданию файлов в папке проекта?
  
# 8:34 23.09.2025
Двигаемся с фиксированным окном 24 часа и явной фиксацией “последней даты результата” для анализа неупорядоченной выдачи.

  Что считаем “последней датой результата”

  - Водяной знак WM = максимальный createTime среди всех ранее увиденных записей (по всему горизонту наблюдений).
  - Перед КАЖДЫМ вызовом читаем WM и сохраняем его в запись опроса как wm_before_utc.
  - После обработки ответа пересчитываем WM как максимум из старого WM и всех createTime текущего ответа и сохраняем как wm_after_utc.

  Окно запросов

  - Каждые 10 минут запрашиваем строго последние 24 часа: Start=now_utc_minus_24h, End=now_utc, оба с точностью до минуты (YYYY-MM-
  DDTHH:MM:00.000Z).
  - Окно не дробим.

  Дедуп и история

  - Уникальность записи заявки: по паре (uniqueIdentification, createTime); допускаются несколько строк на один uniqueIdentification,
    если отличаются createTime.
  - История присутствия в ответах: таблица poll_claims (многие-ко-многим) — “какая запись в каком опросе вернулась” + полный снимок
  payload на момент опроса.

  Как обнаруживаем «непоследовательные» попадания

  - На каждом опросе считаем:
      - resp_max_create_time_utc и resp_min_create_time_utc — мин/макс из текущего ответа.
      - backfill_present — есть ли новые записи (впервые увиденные), у которых createTime < wm_before_utc.
      - backfill_new_count — сколько таких новых.
  - Это сразу показывает, что система вернула новые объекты “назад по времени” относительно последнего ранее увиденного результата.

  Схема SQLite (файл в папке проекта, например data/idms.sqlite)

  - polls:
      - id PK, executed_at_utc, window_start_utc, window_end_utc,
      - wm_before_utc, wm_after_utc,
      - resp_min_create_time_utc, resp_max_create_time_utc,
      - http_status, duration_ms, record_count, new_count, backfill_new_count, backfill_present, error_text.
  - claims (PK id, уникальность по (unique_id, create_time_utc)):
      - ключевые поля ответа (code/dist/status/fees/currency/message/create_time_utc/part_outputs_json),
      - first_seen_at_utc, last_seen_at_utc, first_poll_id, last_poll_id,
      - last_payload_json (полный последний payload).
  - poll_claims:
      - poll_id, claim_id, create_time_utc, payload_json, PK(poll_id,claim_id).
  - state:
      - key PK, value — сюда кладём wm_max_seen_create_time_utc.
  - Индексы: claims(create_time_utc), claims(unique_id), poll_claims(claim_id), polls(executed_at_utc).

  Поток обработки одного опроса

  - now_utc_minute = utcnow() с обнулением секунд/микросекунд.
  - Читаем wm_before = state['wm_max_seen_create_time_utc'] (если нет — NULL).
  - Пишем черновик polls с executed_at_utc, window_start_utc=now-24h, window_end_utc=now, wm_before_utc.
  - Делаем POST с телом: DistCode, StartDate, EndDate (до минут).
  - Если ошибка — пишем error_text, http_status, завершаем.
  - Обрабатываем data:
      - Для каждой пары (uniqueIdentification, createTime) делаем upsert в claims (полезные поля + last_payload_json), проставляя first_seen_at_utc/
  last_seen_at_utc, first_poll_id/last_poll_id.
      - Вставляем строку в poll_claims с полным payload_json (история).
      - Считаем new_count, backfill_new_count (новая запись с createTime < wm_before).
      - Отслеживаем resp_min_create_time_utc, resp_max_create_time_utc.
  - Обновляем WM: wm_after = max(wm_before, resp_max_create_time_utc) и пишем в state.
  - Завершаем polls: проставляем статусы/счётчики и wm_after_utc.

  Что вы увидите для анализа

  - “Дата выполнения запроса” — polls.executed_at_utc.
  - “Дата создания ответа” — poll_claims.create_time_utc для каждой записи + агрегаты в polls.resp_min/resp_max.
  - Появление “запоздалых” новых записей — флаг backfill_present и список таких записей запросом:
      - SELECT c.code, c.create_time_utc, p.executed_at_utc FROM poll_claims pc JOIN polls p ON p.id=pc.poll_id JOIN claims c ON
  c.id=pc.claim_id WHERE p.id=? AND c.first_poll_id=p.id AND c.create_time_utc < p.wm_before_utc;

  Реализация

  - Язык: Python 3.x, стандартная библиотека (sqlite3, urllib.request, json, datetime), без внешних зависимостей.
  - Структура:
      - api_client.py — POST, таймауты, ISO-формат до минут.
      - storage.py — схема БД, state/WM, upsert’ы, запись истории.
      - poller.py — расчёт окна 24h, метрики backfill, обновление WM.
      - main.py — CLI: seed (инициализация БД) и poll (один опрос).
  - Конфиг через аргументы/ENV: --url, --auth, --dist, --db ./data/idms.sqlite, --timeout, --retries.

  Дальше

  - Если всё ок по логике (окно=24ч, WM только для аналитики, хранить полные payload’ы и историю), дампаю скелет проекта и скрипты.
  Нужны:
      - DistCode (у вас 26014) и актуальный X-DMS-Auth — передадите при запуске.
      - Подтверждение пути БД: data/idms.sqlite в корне проекта — устраивает?
	  
# 10:47 23.09.2025
> Implemented the project in D:\Projects\Python\Infotech\IDMSClaimStatus.

  What I Built

  - 24h window polling every 10 minutes with minute precision.
  - Full payload storage and per-poll history.
  - Watermark tracking (max createTime) to detect non-sequential arrivals.
  - SQLite schema and a simple CLI (seed and poll modes).

  Files

  - README.md: usage, scheduler, and schema overview.
  - main.py: CLI entry (seed, poll).
  - api_client.py: POST with minute-rounded window, retries, timeout.
  - poller.py: seed/poll flows, watermark logic, backfill detection, history.
  - storage.py: SQLite schema, upserts, state, poll bookkeeping.

  How It Works

  - Window: always last 24h; times sent as YYYY-MM-DDTHH:MM:00.000Z.
  - Each run records:
      - poll execution time and window;
      - wm_before and wm_after;
      - response min/max createTime;
      - counts for total/new/backfill.
  - Data:
      - claims: one row per uniqueIdentification (dedup), full last payload.
      - poll_claims: history of which claims appeared in which poll (full snapshot).

  Run

  - Seed watermark (optional, 24h scan without storing claims/history):
      - python main.py seed --url https://idms.global-dft.com/afterSales/internal/api/v1/Anonymous/EaiGetOverseasClaimStatus --auth
  MTEyNTF8Q0xGOEFKNWw= --dist 26014 --db data/idms.sqlite
  - Poll once (stores data, updates WM):
      - python main.py poll --url https://idms.global-dft.com/afterSales/internal/api/v1/Anonymous/EaiGetOverseasClaimStatus --auth
  MTEyNTF8Q0xGOEFKNWw= --dist 26014 --db data/idms.sqlite
  - Schedule in Windows Task Scheduler to run the poll command every 10 minutes.

  Notes

  - DB path defaults to data/idms.sqlite in the project folder.
  - Backfill detection: new records with createTime < wm_before are flagged in polls.backfill_*.
  - All timestamps stored in UTC ISO-8601; request timestamps rounded to minutes.

  Want me to add a small helper script to list “backfill” records per poll, or sample SQL queries inside README?
  
# 10:58 23.09.2025
  Готово. Добавил поддержку .env без внешних зависимостей и обновил документацию.

  Что сделано

  - Новый парсер .env без зависимостей: env_loader.py (прочитает KEY=VALUE, игнорирует #, поддерживает export, кавычки).
  - main.py: читает .env (по умолчанию из текущей папки или путь через --env) и собирает конфиг по приоритету: CLI > .env > дефолты.
  - README.md: обновил разделы с .env и примерами запуска.
  - Добавлен пример файла .env.example.

  Переменные в .env

  - IDMS_URL — URL API
  - IDMS_AUTH — токен для X-DMS-Auth
  - DIST_CODE — код дистрибьютора
  - DB_PATH — путь к БД SQLite (например, data/idms.sqlite)
  - TIMEOUT — таймаут HTTP (сек, по умолчанию 15)
  - RETRIES — число ретраев (по умолчанию 2)

  Файлы

  - .env.example
  - env_loader.py
  - main.py
  - README.md

  Запуск

  - Через .env в корне проекта:
      - python main.py seed --env .env
      - python main.py poll --env .env
  - Явно без .env:
      - python main.py poll --url <URL> --auth <TOKEN> --dist <DIST_CODE> [--db data/idms.sqlite]
  - Windows Task Scheduler (каждые 10 мин):
      - C:\Python311\python.exe D:\Projects\Python\Infotech\IDMSClaimStatus\main.py poll --env D:
  \Projects\Python\Infotech\IDMSClaimStatus\.env
  
# 11:01 23.09.2025
  Добавил готовые команды и скрипт для Планировщика задач Windows.

  Новые файлы

  - scripts/register_task.ps1 — регистрирует задачу, повтор каждые 10 минут:
      - Параметры: -TaskName, -PythonPath, -ProjectDir, -EnvPath (опц.), -DbPath (опц.)
      - По умолчанию: C:\Python311\python.exe, D:\Projects\Python\Infotech\IDMSClaimStatus, .env и data\idms.sqlite

  Быстрый запуск

  - PowerShell (рекомендуется):
      - pwsh -File D:\Projects\Python\Infotech\IDMSClaimStatus\scripts\register_task.ps1 -TaskName IDMSClaimPoller -PythonPath C:\Python311\python.exe -ProjectDir D:\Projects\Python\Infotech\IDMSClaimStatus
  - Однострочник (schtasks):
      - schtasks /Create /TN "IDMSClaimPoller" /SC MINUTE /MO 10 /TR "\"C:\Python311\python.exe\" \"D:
  \Projects\Python\Infotech\IDMSClaimStatus\main.py\" poll --env \"D:\Projects\Python\Infotech\IDMSClaimStatus\.env\" --db \"D:
  \Projects\Python\Infotech\IDMSClaimStatus\data\idms.sqlite\"" /F

  Примечание

  - Указал абсолютный путь к БД в аргументах, чтобы избежать проблем с рабочей директорией в Планировщике. Если используете только .env,
  сделайте DB_PATH абсолютным путем.
  
# 11:11 23.09.2025
  Ниже — как программа работает “с нуля” и дальше по расписанию.

  Стартовая Настройка

  - Конфиг берётся из .env (или из флагов CLI); главные параметры: IDMS_URL, IDMS_AUTH, DIST_CODE, DB_PATH.
  - БД SQLite создаётся в проекте (по умолчанию data/idms.sqlite), схема и служебное состояние инициализируются.

  Первый Запуск (seed) — рекомендуемый

  - Командой python main.py seed --env .env отправляется запрос за последние 24 часа (время только до минут, …:MM:00.000Z).
  - В таблицу polls записывается факт опроса: время запроса, окно, wm_before_utc (что было до запроса, обычно пусто), статистика ответа
  (min/max createTime, счётчики).
  - Водяной знак (WM) устанавливается как максимальный createTime из ответа (wm_after_utc). Заявки и история при seed не сохраняются —
  только WM и метрики опроса.

  Первый Запуск (poll) — если без seed

  - Командой python main.py poll --env .env сразу запрашиваются последние 24 часа.
  - В polls пишется запись с окном, wm_before_utc (если была), метриками ответа.
  - Каждая запись из data сохраняется:
      - В claims — одна строка на uniqueIdentification (дедупликация); сохраняются все поля и полный последний payload, проставляются
  first_seen_at_utc и last_seen_at_utc.
      - В poll_claims — история “эта заявка была в этом опросе” с полным snapshot payload.
  - WM обновляется до максимального createTime из ответа (wm_after_utc).

  Дальнейшие Запуски (каждые 10 минут)

  - Всегда один запрос за последние 24 часа: StartDate = now_utc - 24h, EndDate = now_utc (секунды = 00).
  - Перед вызовом фиксируется wm_before_utc (максимальный createTime, увиденный ранее).
  - После ответа:
      - Сохраняются/обновляются claims и добавляется история в poll_claims.
      - Вычисляются метрики: минимум/максимум createTime в ответе, сколько новых заявок (впервые увиденных), и сколько из них
  “запоздалые” — с createTime < wm_before_utc.
      - WM обновляется до максимального createTime ответа (wm_after_utc) и пишется в состояние.

  Что Хранится для Анализа

  - polls: каждый опрос с полями executed_at_utc, window_start_utc, window_end_utc, wm_before_utc, wm_after_utc,
  resp_min_create_time_utc, resp_max_create_time_utc, record_count, new_count, backfill_new_count, backfill_present, http_status,
  api_status_code.
  - claims: агрегированная карточка заявки по uniqueIdentification (все основные поля + last_payload_json, first_seen_at_utc,
  last_seen_at_utc, create_time_utc оригинальный).
  - poll_claims: история присутствия заявок в конкретных опросах с полным payload_json.

  Как Видеть “Непоследовательные” Появления

  - Для каждого опроса сравниваем wm_before_utc и новые записи: если есть “новые” с createTime < wm_before_utc, это backfill. Счётчики и
  флаг лежат в строке polls.
  - История в poll_claims позволяет отследить, в каком именно опросе каждая запись впервые появилась и с каким createTime.

  Временные Зоны и Формат

  - Все времени — UTC. В запросах — округление до минут, формат YYYY-MM-DDTHH:MM:00.000Z. В БД — ISO-8601 UTC.

  Отказоустойчивость

  - HTTP таймаут и 2 повторные попытки; при ошибке пишется статус/текст в polls.error_text, данные заявок не трогаются, WM не меняется.

  Планировщик

  - Рекомендуется однократно выполнить seed, затем создать задачу, которая каждые 10 минут вызывает poll (PowerShell-скрипт scripts/
  register_task.ps1 делает это за вас).

  Если хотите, добавлю в README несколько удобных SQL‑запросов для выборки backfill‑случаев и распределения лагов.
  
# 11:20 23.09.2025
  Добавил раздел с готовыми SQL-запросами в README для анализа backfill и лагов.

  - Сводка по опросам: последние 50 опросов с окнами, wm_before/after, min/max createTime, счётчиками и статусами.
  - Backfill в конкретном опросе: новые заявки, чей createTime меньше wm_before данного опроса.
  - Лаг по заявкам в минутах: createTime → first_seen_at.
  - Аппроксимация p50/p95 лага (SQLite без встроенных перцентилей).
  - Гистограмма лага по 10-минутным бинам.
  - Первое появление заявок в заданном интервале по времени выполнения опросов.
  - Таймлайн присутствия одной заявки (по unique_id) через poll_claims.

  Файл: README.md. Хотите добавить ещё выборки (например, по коду дистрибьютора/статусу)?
  
# 11:28 23.09.2025
  Коротко: да, будет. Проект опирается только на стандартную библиотеку, и после маленькой доработки парсинга времени он полностью
  совместим с Python 3.13.

  Что учёл для 3.13

  - stdlib только: sqlite3, urllib.request, json, datetime, argparse, dataclasses — всё есть в 3.13.
  - Исправил парсинг createTime: ответы содержат 7+ знаков после секунды (например, .8120898). В 3.13 datetime.fromisoformat
  поддерживает до микросекунд (6 знаков), поэтому я добавил нормализацию — дробную часть обрезаем/дополняем до 6 знаков. Это уже внесено
  в poller.py.

  Итог

  - Совместимость 3.13 подтверждаю.
  - Никаких внешних зависимостей не требуется.
  - Точки риска закрыты (долгая дробная часть у createTime). Если появится другой формат времени, он попадёт в fallback, и мы это увидим
  в polls.error_text.
  
# 23:04 23.09.2025
  Готово. Внёс изменения и авто‑миграцию схемы.

  Что изменил

  - Время запуска с секундами:
      - poller.py:19 теперь использует now = datetime.now(...).replace(microsecond=0) через \_utc_now_seconds().
      - Поле executed_at_utc записывается как YYYY-MM-DDTHH:MM:SSZ.
  - Сохранение заголовков и тела запроса:
      - Добавил в таблицу polls колонки request_headers_json и request_body_json. Авто‑миграция добавит их в
  существующие БД.
      - В poller.py формируются и сохраняются оба поля при каждом запуске.
  - Хэширование токена:
      - Перед сохранением заголовков значение X-DMS-Auth хэшируется SHA-256 и сохраняется в том же ключе. В реальный
  запрос уходит исходный токен.

  Где правки

  - poller.py:16, 61–85, 108–133, 154–181: секунды для executed_at_utc, сбор и сохранение req_headers/req_body с хешем
  токена.
  - storage.py:27–58, 62–78, 99–118: новые поля в polls, лёгкая миграция PRAGMA table_info(...) + ALTER TABLE, расширен
  begin_poll(...).
  - README.md: уточнено про секунды и про сохранение метаданных запроса с хешированием авторизации.

  Как применится миграция

  - Ничего делать не нужно: при первом запуске приложение само добавит новые колонки, если их нет.

  Как проверить

  - После следующего запуска выполните в SQLite:
      - SELECT executed_at_utc, request_headers_json, request_body_json FROM polls ORDER BY id DESC LIMIT 1;
      - В request_headers_json значение X-DMS-Auth должно быть вида sha256:<...>.

  Нужно ещё что-то изменить в формате сохранения (например, выделить поле X-DMS-Auth-Hash отдельно или маскировать часть
  токена иначе)?
  
# 7:32 24.09.2025
  Убрал поддержку HOURS и перевёл lookback полностью на минуты.

  Сделано

  - CLI/ENV: только --lookback-minutes и LOOKBACK_MINUTES (по умолчанию 1440). Параметры --lookback-hours /
  LOOKBACK_HOURS удалены.
  - Логика: в poller.py оба режима (seed и poll) используют минутный lookback.
  - Документация: README.md, .env, .env.example обновлены (минуты, без упоминания HOURS).

  Файлы

  - main.py: простая резолюция lookback_minutes из CLI/ENV; без совместимости с HOURS.
  - poller.py: start_dt = now - timedelta(minutes=lookback_minutes).
  - README.md, .env, .env.example: отражают новые параметры.

  Что вам учесть

  - Если планировщик использует .env, ничего менять не нужно (в .env уже LOOKBACK_MINUTES=1440).
  - Если передаёте через командную строку — используйте --lookback-minutes N.
  
# 12:12 24.09.2025
  Сделал: теперь для каждого опроса сохраняются полный ответные заголовки и тело.

  Что изменено

  - Хранение ответа:
      - Добавлены колонки в polls: response_headers_json и response_body_text.
      - Авто‑миграция добавляет их в существующую БД при запуске.
      - Сохраняются и при успехе, и при HTTP‑ошибках.
  - Клиент API:
  Файлы

  - storage.py:59, 71, 83, 101 — новые колонки и авто‑миграция; 121 — расширен finalize_poll.
  - api_client.py:11, 38 — расширен ApiResult; 49–70, 72–85 — сбор заголовков/тела.
  - poller.py:139–152, 212–219 — доп. запись ответа при ошибках; 173–190, 302–314 — запись ответа при успехе.
  - README.md: обновлено описание схемы и поведения.

  Проверка

  - SELECT-проба:
      - SELECT id, executed_at_utc, http_status, substr(response_body_text,1,200) AS body_snippet FROM polls ORDER BY id
  DESC LIMIT 1;
      - SELECT json_extract(response_headers_json, '$.\"Content-Type\"') FROM polls ORDER BY id DESC LIMIT 1;

  Напоминание по приватности

  - Токен запроса в request_headers_json сохраняется как sha256:<хэш>, сам секрет не хранится.
  - Ответные заголовки и тело пишутся полностью — БД может расти быстрее. Если нужно, включу усечение/ротацию.

# 12:46 24.09.2025
  Переделал схему и логику под уникальность по паре (uniqueIdentification, CreateTime) и добавил суррогатный
  PK.

  Что изменено

  - Схема claims:
      - Добавлен id INTEGER PRIMARY KEY AUTOINCREMENT.
      - Введено ограничение UNIQUE(unique_id, create_time_utc).
      - Индексы: claims(create_time_utc), claims(unique_id).
  - Схема poll_claims:
      - Теперь хранит claim_id вместо unique_id.
      - PK (poll_id, claim_id), FK claim_id -> claims(id).
      - Индекс poll_claims(claim_id).
  - Upsert заявки:
      - storage.upsert_claim(...) -> (claim_id, was_new).
      - Ищем/обновляем по (unique_id, create_time_utc), вставляем при отсутствии.
  - История опросов:
      - insert_poll_claim(conn, poll_id, claim_id, ...) пишет claim_id.
  - Poller:
      - Использует новый upsert_claim, сохраняет claim_id в историю.
  - Документация обновлена (README, notes).

  Файлы

  - storage.py:1–120, 217–321 — новая схема, индексы, upsert с возвратом claim_id, запись истории с claim_id.
  - poller.py:274–302, 300 — вызов upsert_claim и insert_poll_claim с claim_id.
  - README.md:60–68, 146–153 — описал surrogate PK и claim_id в poll_claims, обновил SQL-примеры.
  - notes.md: разделы про схему/логику обновлены.

  Как запускать

  - Удалите старую БД и просто запустите задачу заново — ensure_schema создаст новую схему.
  - Проверка, что дубликатов нет:
      - SELECT unique_id, create_time_utc, COUNT(*) c FROM claims GROUP BY 1,2 HAVING c>1; (должно вернуть 0 строк).

  Замечание

  - Для записей с create_time_utc IS NULL SQLite не может жёстко обеспечить уникальность через UNIQUE (NULL не равны
  друг другу). Код всё равно делает upsert и не создаёт дублей для NULL, но при параллельных запусках теоретически
  возможно. Если хотите запретить NULL и всегда хранить ISO‑время — скажите, включу NOT NULL/валидацию.
  
# 15:20 26.09.2025
  Готово: добавил новый режим диапазона.

  Что появилось

  - Новая команда: range — опрос по явному окну UTC (сохранение claims и истории).
  - Окно запроса округляется до минут и отправляется как YYYY-MM-DDTHH:MM:00.000Z.
  - Watermark не понижается: повышается только если resp_max больше текущего WM.

  Где менять/смотреть

  - CLI: main.py
      - range + аргументы --from-utc и --to-utc (UTC ISO-8601).
  - Логика: poller.py
      - run_range_once(...) — полный цикл с метаданными, апсертом, историей, метриками и безопасным WM.
  - Документация: README.md и AGENTS.md обновлены.

  Как запустить «вчера (UTC)»

  - Пример: python main.py range --env .env --from-utc 2025-09-25T00:00:00Z --to-utc 2025-09-26T00:00:00Z

  Примечания

  - Все времена — UTC. Если передаёте с часовым поясом, он нормализуется к UTC.
  - Результаты и метрики смотрите в таблице polls (в т.ч. backfill_present, backfill_new_count).
  - Если вовсе не хотите двигать WM при анализе, используйте копию БД для экспериментов.

  Изменённые файлы

  - main.py
  - poller.py
  - README.md
  - AGENTS.md