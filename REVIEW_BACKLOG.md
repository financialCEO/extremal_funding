# Review Backlog — вопросы и плановые правки

Живой список вопросов, уточнений и изменений, которые всплывают при разборе проекта.
Сюда записываем **контекст**, **решение** (если уже принято) и **статус** — без срочной реализации, пока не дойдём до блока целиком.

## Как пользоваться

1. В чате разбираем файл / модуль / настройку.
2. В этот файл **добавляю только то, что ты явно попросишь записать** — сам пункты не создаю.
3. **Закрытые вопросы** (получили ответ, правка в коде не нужна) **сюда не пишем** — они остаются только в чате.
4. Когда готов править код — берём пункт со статусом `decided` или `open` и делаем отдельной задачей.

### Статусы

| Статус | Значение |
|--------|----------|
| `open` | Вопрос задан, решение не принято |
| `decided` | Решение принято, код ещё не меняли |
| `deferred` | Осознанно отложено (сначала просмотр всего проекта) |
| `done` | Реализовано в коде |

### Приоритет (опционально)

- `P1` — баг или явно неверное поведение
- `P2` — улучшение после согласованного решения
- `P3` — косметика / документация / комментарии

---

## Activity Layer — config и daemon

### AL-001 — Интервал опроса анонсов

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `announcement_poll_interval_s` в `activity_layer/config.py` (дефолт 45 с). В `main.py` `_poll_announcements()` вызывается каждый проход daemon (`daemon_loop_interval_s` = 5 с); `poll_interval` не используется. Отдельный `okx_help_poll_interval_s` (90 с) в config **нигде не подключён** — убрать.
- **Решение (уточнено):**
  - **все биржи** (Bybit, OKX, MEXC) — **один общий интервал: раз в час** (3600 с);
  - раз в час: fetch по всем enabled exchanges → dedup → новые события в БД;
  - **`aggressive_listing_mode` / `announcement_aggressive_poll_interval_s` для анонсов не нужны** — aggressive относится к частоте записи стакана (`listing_launch` в recorder), не к поиску анонсов;
  - отдельные интервалы по биржам (OKX 90 с и т.п.) — **не делаем**;
  - `end_time` / не пересматривать завершённые кампании — отдельно (AL-003), к hourly poll не смешивать.
- **Правка (когда дойдём):**
  1. `config.py`: дефолт `ACTIVITY_ANNOUNCEMENT_POLL_INTERVAL_S=3600`; удалить `announcement_aggressive_poll_interval_s`, `aggressive_listing_mode`, `okx_help_poll_interval_s`;
  2. `main.py`: `_last_announcement_poll_ms` + `_poll_announcements_if_needed()` (паттерн как у instruments); первый опрос при старте сразу;
  3. `daemon_loop` не трогать — sync recorders по-прежнему каждые 5 с (AL-002);
  4. README / changelog — убрать упоминания aggressive announcement poll.

---

### AL-002 — Главный daemon loop (`daemon_loop_interval_s`)

- **Статус:** `done`
- **Приоритет:** `P2`
- **Контекст:** раньше один `while True` с `sleep(5)` вызывал instruments, announcements и sync recorders в одном тике.
- **Решение:** три независимых asyncio-task в `main.py`:
  - `instrument_refresh` — сразу при старте, далее каждые 300 с;
  - `announcement_poll` — сразу при старте, далее каждые 3600 с;
  - `watchlist_sync` — каждые 5 с (`daemon_loop_interval_s`);
  - `batch_writer` — отдельная задача как и раньше.
- **Правка:** `_interruptible_sleep()` для остановки по `_stop_event`; при shutdown — cancel всех task'ов.

---

### AL-003 — `end_time` и повторный опрос анонсов

- **Статус:** `done`
- **Приоритет:** `P2`
- **Контекст:** `end_time` в `activity_events` — метаданные кампании (Bybit: `endDateTimestamp`). Dedup по `exchange + dedup_key` не вставляет дубликат.
- **Вопрос был:** после hourly poll — достаточно dedup, или нужна логика «`end_time < now` → skip» при опросе?
- **Решение:** **hourly + dedup достаточно** для ленты анонсов. API раз в час → парсим весь ответ → `activity_exists` → только новое в пайплайн. Отдельная логика skip по `end_time` при опросе **не нужна** (экономии нет: список с биржи всё равно целиком).
- **Роль `end_time`:** не для опроса, а для **остановки записи рынка** — см. **AL-005**.

---

## Activity Layer — instrument resolver

### AL-004 — Pre-listing: инструмент ещё не на бирже

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** при листинге монеты ещё нет в API → `continue` в `main.py`, watchlist не создаётся. При следующем hourly опросе `activity_exists` блокирует re-resolve — цепочка обрывается навсегда.
- **Решение:**
  - **Retry только для `activity_type = listing`**, не для кампаний/конкурсов.
  - **Не listing**, монеты нет в API → `instrument_not_found`, **без retry**; странные кейсы — `needs_review` / Telegram, ручная проверка.
  - При listing без spot+perp → `activity_symbols.status = waiting_for_instrument` (не `instrument_not_found`).
  - **Re-resolve каждые 300 с** — в `_instrument_refresh_loop` сразу после `resolver.refresh()` (вариант B), не каждые 5 с.
  - Запрос только по pending: `status = waiting_for_instrument`, нет строки в watchlist, кампания не протухла (`end_time IS NULL OR end_time > now`) — защита от частных случаев.
  - При `spot_and_perp` → `ensure_watchlist_entry` → `watchlist_sync` (5 с) → recorder → **`recording_started`** в Telegram.
  - **Отдельный Telegram при waiting → watchlist не нужен** — достаточно `recording_started` от recorder.
- **Правка (когда дойдём):**
  1. `main.py` `_process_activity`: для listing без пары — upsert с `waiting_for_instrument`, не silent `continue`.
  2. `db.py`: `get_symbols_waiting_for_instrument()` (+ join `activity_events` для `activity_type`, `end_time`).
  3. `main.py`: `_retry_pending_instruments()` после refresh в `_instrument_refresh_loop`.
  4. При успешном resolve → `ensure_watchlist` с `recording_mode=listing_launch`.
  5. Индекс на `activity_symbols(status)` — по желанию при реализации.

---

## Activity Layer — recorder

### AL-005 — Корректное завершение записи (watchlist + recording_log)

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `recorder.py`, `db.py`, `main.py`, `activity_watchlist`, `recording_log`.
- **Правила завершения:**
  - **listing** → стоп через `listing_launch_duration_s` (30 мин), reason `listing_launch_expired`;
  - **все остальные типы** → стоп при `end_time <= now` (читается из БД на каждой итерации loop — live edit);
  - **без `end_time`** (не listing) → запись стартует; алерт `#missing_end_time` один раз в hourly `_process_activity`;
  - listing / unclassified / airdrop / launchpool — по тем же правилам (listing = только TTL).
- **Реализация:**
  - `recorder._stop_reason()` + `_check_and_finalize()` в каждом loop до/после fetch;
  - `complete_recording_log()`, `get_activity_end_time_for_symbol()` в `db.py`;
  - watchlist → `completed`, `recording_log.ended_at`, Telegram `#recording_completed`;
  - прерываемый sleep через `asyncio.Event` на символ;
  - рестарт: `get_open_recording_log()` — продолжение сессии без нового `recording_started`;
  - `missing_end_time` — только в `_process_activity` (hourly), не в 5-секундном цикле.

---

### AL-006 — `recording_mode` в БД vs `_resolve_mode()`

- **Статус:** `done`
- **Приоритет:** `P2`
- **Контекст:** `recorder._resolve_mode()` — источник правды для интервалов; `activity_watchlist.recording_mode` застывал при создании.
- **Решение:** вариант A — отдельная asyncio-task `recording_mode_sync` каждые **10 с** (`ACTIVITY_RECORDING_MODE_SYNC_INTERVAL_S`); `recorder.sync_recording_modes()` вызывает `_resolve_mode()` для активных записей, UPDATE в watchlist **только при смене** mode; `recording_log` не трогаем.

---

### AL-007 — Перейти с REST на WebSocket для market data

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `activity_layer/market/` — гибрид REST + WebSocket для market data (AL-007).
- **Реализовано (2026-06):**
  - `exchanges/` — low-level WS-клиенты и парсеры (Bybit, OKX, MEXC futures JSON + MEXC spot protobuf);
  - `activity_layer/market/ws_pool.py` + `ws_loop.py`, `ws_bybit.py`, `ws_okx.py`, `ws_mexc.py` — shared WS pool, reconnect, gap в `recording_log`;
  - `MarketDataLayer` / `recorder._resolve_transport()` — `normal` → REST (60 s), `listing_launch` / `funding_window` → WS (1 s resample из RAM), `ws_warmup` за 20 s до funding window (connect WS, чтение ещё REST);
  - perp orderbook: WS для Bybit, OKX, MEXC; funding — **всегда REST**;
  - MEXC spot bid/ask для basis — WS (protobuf); OKX spot — WS (`tickers`, см. **AL-008**); Bybit spot — REST.
- **Зависимость:** `protobuf>=5.27.0` (MEXC spot `.pb` channels).
- **Документация:** раздел «WebSocket hybrid» в корневом `README.md`.

---

### AL-008 — OKX: REST в fast mode (basis) vs rate limits

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** после AL-007 perp orderbook для OKX в fast mode шёл через WS, но basis loop (1/s) тянул spot по REST ticker — риск упираться в `OKX_PUBLIC_SAFE_RPS`.
- **Реализовано (2026-06):**
  - OKX spot bid/ask для basis — **WS** channel `tickers` на том же `okx_ws_public_url`, что и `books`; котировки в `ws_pool._spot_quotes`, resubscribe при add/remove spot;
  - `provider.fetch_basis_inputs` — WS spot для OKX и MEXC в fast mode, REST fallback только если quote ещё нет;
  - `RestProvider` — `RateLimiterRegistry`: `bybit/public`, `okx/public`, `okx/funding`, `mexc/spot`, `mexc/futures`; MEXC defaults **10/s** (без weighted limiter);
  - basis для OKX/MEXC **не** дергает `/public/funding-rate` (только Bybit использует `direct_basis` из REST);
  - funding snapshots — по-прежнему REST в отдельном `_funding_loop` (45–60 s в fast mode).
- **Сознательно не делали:** Bybit spot WS; weighted MEXC spot limiter; OKX funding через WS.
- **Документация:** раздел «WebSocket hybrid» в `README.md`.

---

## Activity Layer — результаты полного ревью 2026-06-28

### AL-009 — Instrument resolver выбирает не USDT perpetual

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `activity_layer/instrument_resolver.py`, функции `_refresh_bybit()`, `_bybit_index()` и `_mexc_perp_index()`.
- **Проблема:** индексы строятся только по `baseCoin`. Если у монеты есть несколько quote/contract-вариантов, более поздняя строка ответа молча перезаписывает правильный USDT perpetual.
- **Подтверждено live-тестом:**
  - Bybit `BTC` разрешился как spot `BTCUSD1` и perp `BTCUSDT-31JUL26` вместо `BTCUSDT`;
  - MEXC `BTC` разрешился как perp `BTC_USD1` вместо `BTC_USDT`;
  - Bybit linear endpoint вернул 500 строк и непустой `nextPageCursor`, который сейчас игнорируется.
- **Реализовано (2026-06):**
  - Bybit spot: только `status=Trading` + `quoteCoin=USDT`;
  - Bybit linear: только `LinearPerpetual` + `settleCoin=USDT`; dated futures исключены;
  - пагинация `instruments-info` по `nextPageCursor`;
  - MEXC perp: `quoteCoin=USDT`, `settleCoin=USDT`, symbol `BASE_USDT`;
  - коллизии base→symbol: warning, первый кандидат не перезаписывается;
  - fixture-тесты: `tests/activity_layer/test_instrument_resolver.py` (9 tests).
- **Критерий готовности:** Bybit BTC → `BTCUSDT/BTCUSDT`, MEXC BTC → `BTCUSDT/BTC_USDT`; dated/USDC/USD1 инструменты не попадают в индекс.

---

### AL-010 — MEXC announcements возвращает 0 событий

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `activity_layer/exchange_announcements/mexc_announcements.py`, `_iter_items()`.
- **Проблема:** текущий API отвечает HTTP 200 структурой `data[].details[]`. Парсер ожидает плоский `data`, передаёт в `_parse_item()` групповые объекты без `title` и получает пустой результат.
- **Подтверждено live-тестом:** endpoint содержал реальные анонсы, а `MexcAnnouncementClient.fetch_latest()` вернул `count=0`.
- **Реализовано (2026-06):**
  - live API: `{code, msg, data: [{details: [...], totalPage}], timestamp}` — анонсы в `data[].details[]`;
  - `_iter_items()` flatten `details[]` + backward compat с плоским `data`/`result`/`announcements`;
  - проверка `code != 0` → warning и пустой список;
  - warning при HTTP 200 / непустом payload, но 0 распарсенных items;
  - fixture-тесты: `tests/activity_layer/test_mexc_announcements.py`.
- **Критерий готовности:** `data[0].details[0]` создаёт `RawActivity` с корректными `title`, `url`, `postTime`, `language` и стабильным `dedup_key`.

---

### AL-011 — OKX announcements не проходит redirect и locale URL

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `activity_layer/exchange_announcements/okx_announcements.py`, `fetch_latest()` и `_parse_help_html()`.
- **Проблема:** страницы отвечают HTTP 302 на `/en-eu/help/...`, но клиент не использует `follow_redirects=True`. После ручного redirect HTML непустой, однако regex принимает только `href="/help/..."` и также возвращает 0.
- **Реализовано (2026-06), шаги 1–4:**
  - `follow_redirects=True` на `httpx.AsyncClient`;
  - regex + `normalize_okx_help_url()` для `/help/...`, `/{locale}/help/...` и абсолютных OKX URL; section/category ссылки отфильтрованы;
  - убран слишком узкий фильтр `announcement in href | listing in title`;
  - warning при непустом HTML и 0 распарсенных статей;
  - fixture-тесты: `tests/activity_layer/test_okx_announcements.py`.
- **Отложено:** шаг 5 — fetch article body (отдельно от AL-013).
- **Заметка live:** `help/category/listings` → 404 (логируется, остальные 3 страницы работают).
- **Критерий готовности:** live/fixture-проверка возвращает непустой список уникальных OKX `RawActivity` с рабочими article URL.

---

### AL-012 — Batch writer теряет rows при ошибке и shutdown

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `activity_layer/batch_writer.py` (`_consumer`, `_flusher`, `_flush`) и shutdown в `activity_layer/main.py`.
- **Проблемы:** buffers очищаются до успешной записи; четыре таблицы пишутся отдельными транзакциями; consumer прекращает работу с непустой queue; daemon сразу отменяет writer task без drain/final flush.
- **Подтверждено тестами:** воспроизведены потеря элемента в queue при stop и потеря funding buffer при искусственной ошибке записи raw orderbook.
- **Реализовано (2026-06):**
  - `ActivityBatchWriter.shutdown()` — `queue.join()` → sentinel → final `_flush_all()`;
  - `ActivityRecorder.shutdown()` + `main._graceful_shutdown()` — recorders stop → writer drain → `stop_event` → без cancel writer до drain;
  - buffers pop **после** успешного `insert_market_batch`; retry с exponential backoff (5 попыток);
  - `db.insert_market_batch()` — одна SQLite-транзакция на batch (4 таблицы);
  - тесты: `tests/activity_layer/test_batch_writer.py`.
- **Ограничение:** hard kill / power loss — потеря данных в RAM (осознанно, без persistent queue).
- **Критерий готовности:** после graceful shutdown число enqueue rows равно числу строк БД; injected DB failure не удаляет rows и не оставляет непредусмотренный partial batch.

---

### AL-013 — Listing без `ABCUSDT` в title теряет symbol

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `classifier.py::extract_symbols()` и fallback `classified.detected_symbols or [raw.title]` в `main.py`.
- **Проблема:** extractor понимает только `ABCUSDT`, `ABC-USDT-SWAP`, `ABC_USDT`. Заголовок `Bybit to List CAP (CAP) on Spot` не даёт symbol; весь title передаётся как `base_symbol` и остаётся `waiting_for_instrument`.
- **Реализовано (2026-06):**
  - `extract_symbols`: USDT-pair → base, listing-паттерны `(TICKER)` / `New Listing:`, stop-words;
  - `needs_review` = unclassified или пустой `detected_symbols`;
  - `main._process_activity`: убран fallback `[raw.title]`; `symbol_not_detected` vs `unclassified_activity`; early return без `activity_symbols`;
  - тесты: `tests/activity_layer/test_classifier.py`.
- **Критерий готовности:** `Bybit to List CAP (CAP) on Spot` даёт base `CAP`; общий анонс не создаёт фиктивный symbol.

---

### AL-014 — WS recorder принимает устаревший стакан как актуальный

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `exchanges/common/orderbook_state.py`, `activity_layer/market/provider.py::get_perp_book()` и WS processors.
- **Проблема:** проверяется только `state.is_ready`; давность последнего update не контролируется. После остановки сообщений/reconnect recorder может писать последний стакан как новые snapshots.
- **Реализовано (2026-06):**
  - `LiveOrderbookState.updated_at_ms` + `invalidate()`; freshness helper `is_book_fresh()`;
  - `get_perp_book` / spot WS quotes: не отдавать данные старше `ACTIVITY_WS_BOOK_STALE_THRESHOLD_S` (default **3 s**);
  - reconnect Bybit/OKX/MEXC → `invalidate_books` / `invalidate_spot_quotes` до нового snapshot;
  - gap `ws_stale` **не** добавляли (skip tick через пустой book достаточно);
  - тесты: `tests/activity_layer/test_orderbook_freshness.py`.
- **Критерий готовности:** старый state не создаёт snapshot с текущим `ts`; после нового snapshot запись восстанавливается.

---

### AL-015 — MEXC shard не освобождает symbols

- **Статус:** `done`
- **Приоритет:** `P2`
- **Контекст:** `activity_layer/market/ws_pool.py::release()` и `activity_layer/market/ws_mexc.py::MexcShardPool`.
- **Проблема:** `release()` удаляет refs/book/quote, но symbol остаётся в `symbol_shard` и `MexcShardRuntime.symbols`, занимая лимит и участвуя в reconnect/resubscribe.
- **Реализовано (2026-06):**
  - `MexcShardPool.unassign()` / `finalize_empty_shard()` / `resubscribe_shard()`;
  - `WsPool.release()` для MEXC — unassign perp+spot, resubscribe только затронутый shard, пустой shard останавливается;
  - MEXC gap — `_active_log_ids_for_symbols()` только для symbol'ов упавшего shard;
  - тесты: `tests/activity_layer/test_mexc_shard_pool.py`.
- **Критерий готовности:** после release последнего watchlist symbol отсутствует в shard maps/следующей подписке; пустой shard не держит task.

---

### AL-016 — WS остаётся активным после выхода из fast mode

- **Статус:** `done`
- **Приоритет:** `P2`
- **Контекст:** `activity_layer/recorder.py`, `_resolve_transport()`, market loops и `release_ws()`.
- **Проблема:** после `ws_warmup`/`funding_window` подписка не освобождалась при возврате в `normal`; `release_ws()` вызывался только при полном завершении recorder.
- **Реализовано (2026-06):**
  - `_sync_ws_transport()` с per-watchlist lock и `_active_transport`;
  - orderbook/basis loops вызывают sync вместо прямого `ensure_ws`;
  - переход `ws`/`ws_warmup` → `rest` → `release_ws` один раз; `rest` → `ws`/`ws_warmup` → `ensure_ws`;
  - `ws` ↔ `ws_warmup` без лишних ensure/release;
  - тесты: `tests/activity_layer/test_ws_transport_sync.py`.
- **Критерий готовности:** после funding window subscriptions очищены; перед следующим окном WS снова прогревается и получает snapshot.

---

### AL-017 — Transient API error может остановить весь daemon

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `main.py::_instrument_refresh_loop()`, `InstrumentResolver.refresh()` и `ActivityRecorder._record_symbol()`.
- **Проблема:** ошибка refresh одной биржи завершала task и через общий `gather` отменяла daemon; единичная recorder-ошибка переводила watchlist в permanent `failed`.
- **Реализовано (2026-06):**
  - `ExchangeHealthTracker` + `run_guarded_loop` (`activity_layer/resilience.py`);
  - isolated `refresh_exchange()` per exchange; skip/down/backoff; Telegram `exchange_down` / `exchange_recovered`;
  - guarded daemon loops; announcement poll + per-activity try/except;
  - recorder per-tick try/except, gaps `tick_error`, consecutive error limit, `_fail_recording` + Telegram;
  - `release_ws_for_exchange()` при exchange down;
  - config: `ACTIVITY_EXCHANGE_*`, `ACTIVITY_DAEMON_LOOP_ERROR_*`, `ACTIVITY_RECORDER_MAX_CONSECUTIVE_ERRORS`;
  - тесты: `test_exchange_health.py`, `test_daemon_resilience.py`, `test_recorder_resilience.py`.
- **Критерий готовности:** timeout Bybit не останавливает OKX/MEXC, writer и watchlist sync; после восстановления Bybit продолжает автоматически.

---

### AL-018 — Нет автоматических тестов Activity Layer

- **Статус:** `done`
- **Приоритет:** `P2`
- **Контекст:** `tests/activity_layer/`, `python -m pytest tests/activity_layer/`.
- **Проблема:** изначально `python -m unittest discover -v` давал `Ran 0 tests`; бизнес-контракты Activity Layer не были защищены offline-тестами.
- **Реализовано (2026-06):**
  - `tests/activity_layer/` — **85** детерминированных тестов без live network;
  - команда: `python -m pytest tests/activity_layer/ -q`;
  - покрытие через AL-009—AL-019: classifier, instrument resolver/pagination, MEXC/OKX announcement fixtures, batch writer shutdown/retry/fatal, WS freshness, MEXC shard lifecycle, WS transport sync, exchange health, daemon isolated refresh, recorder tick resilience.
  - `test_orderbook_parsers.py` — Bybit/OKX snapshot+delta и MEXC full-depth snapshot, защита от out-of-order timestamp, invalid messages и восстановление после gap invalidation;
  - `test_db_roundtrip.py` — полный SQLite lifecycle: activity → symbol → watchlist → recording log → четыре типа market samples → completion;
  - `test_recorder_mode_transitions.py` — mock-time lifecycle `normal → ws_warmup → funding_window → normal` с проверкой intervals и WS release;
  - `test_live_smoke.py` — **6** opt-in REST/WS smoke-тестов Bybit/OKX/MEXC; default suite их пропускает, запуск через `--run-live -m live`;
  - `requirements-dev.txt`, секция тестов в README и GitHub Actions workflow: compile/import smoke + offline pytest + `git diff --check`.
- **Критерий готовности:** одна команда запускает ненулевой набор детерминированных тестов без сети; AL-009—AL-017 имеют regression coverage — **выполнен**.
- **Дополнительный хвост ревьюера:** выполнен 2026-06-28; offline `85 passed, 6 skipped`, opt-in live `6 passed`.

---

### AL-019 — Batch writer fatal shutdown при persistent DB failure

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `activity_layer/batch_writer.py`, `main.py::_run_batch_writer()`.
- **Проблема:** при длительном падении flush строки копились в RAM/queue, recorder'ы зависали на полной очереди без явного stop.
- **Реализовано (2026-06):**
  - счётчик consecutive flush failures; после лимита → `BatchWriterFatalError`;
  - Telegram `batch_writer_fatal` + graceful shutdown daemon;
  - config `ACTIVITY_WRITER_MAX_CONSECUTIVE_FLUSH_FAILURES` (default 10);
  - тесты: `test_batch_writer.py::BatchWriterFatalTests`.
- **Критерий готовности:** SQLite недоступна N flush-циклов подряд → Telegram + shutdown, не silent queue overflow.

---

### AL-020 — Фильтр свежести анонсов и отложенный старт листинга

- **Статус:** `done`
- **Приоритет:** `P1`
- **Контекст:** `activity_layer/activity_filter.py`, `main.py::_process_activity()`, OKX help parser, `db.get_active_watchlist()`.
- **Проблема:** первый poll забирал исторический backlog (Bybit до мая, OKX — все help-статьи с `published_at=now()`), шёл spam в Telegram; будущие листинги сразу попадали в запись.
- **Реализовано (2026-06):**
  - `ACTIVITY_ANNOUNCEMENT_MAX_AGE_DAYS` (default 3) — skip ingest + Telegram для старых `published_at`;
  - `ACTIVITY_LISTING_MAX_PAST_DAYS` (default 3) — skip listing с прошедшим `start_time`;
  - skip без `published_at` и `start_time` (`missing_event_time`);
  - OKX: убран 404 URL `/help/category/listings`, 404 → warning без traceback; `published_at` из HTML рядом со ссылкой, не `now_ms()`;
  - будущий listing: symbol в БД, watchlist/recording только когда `start_time <= now` (+ retry в instrument refresh);
  - Telegram `unclassified_activity`, `missing_end_time`, `symbol_not_detected` **не отключались**;
  - тесты: `test_activity_filter.py`, обновлён `test_okx_announcements.py`.
- **Критерий готовности:** повторный cold start не тащит майские Bybit/OKX backlog; future listing ждёт `start_time`; live Telegram-поведение сохранено для принятых событий.

---

## Шаблон для новых записей

```markdown
### XX-NNN — Краткий заголовок

- **Статус:** `open` | `decided` | `deferred` | `done`
- **Приоритет:** `P1` | `P2` | `P3`
- **Контекст:** какой файл / настройка / поведение
- **Вопрос:** что неясно
- **Ответ / решение:** …
- **Правка (когда дойдём):** …
```

---

## Funding recorder (`app/`)

_Пока пусто — пункты добавляю только по твоей просьбе._

---

## Общее / инфраструктура

_Пока пусто — пункты добавляю только по твоей просьбе._
