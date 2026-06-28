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

- **Статус:** `open`
- **Приоритет:** `P1`
- **Контекст:** `classifier.py::extract_symbols()` и fallback `classified.detected_symbols or [raw.title]` в `main.py`.
- **Проблема:** extractor понимает только `ABCUSDT`, `ABC-USDT-SWAP`, `ABC_USDT`. Заголовок `Bybit to List CAP (CAP) on Spot` не даёт symbol; весь title передаётся как `base_symbol` и остаётся `waiting_for_instrument`.
- **Что исправить:**
  1. Добавить exchange-specific шаблоны `List NAME (ABC)`, `New Listing: ABC...`, а также извлечение из tags/article body.
  2. Проверять кандидатов по instrument indexes и отбрасывать служебные слова/числа.
  3. Если symbol не найден, сохранить activity с `needs_review=1` и уведомить, но не создавать `activity_symbol` из полного title.
  4. Добавить fixture-тесты реальных Bybit/MEXC/OKX titles, нескольких symbols и неоднозначных скобок.
- **Критерий готовности:** `Bybit to List CAP (CAP) on Spot` даёт base `CAP`; общий анонс не создаёт фиктивный symbol.

---

### AL-014 — WS recorder принимает устаревший стакан как актуальный

- **Статус:** `open`
- **Приоритет:** `P1`
- **Контекст:** `exchanges/common/orderbook_state.py`, `activity_layer/market/provider.py::get_perp_book()` и WS processors.
- **Проблема:** проверяется только `state.is_ready`; давность последнего update не контролируется. После остановки сообщений/reconnect recorder может писать последний стакан как новые snapshots.
- **Подтверждено тестом:** state с `is_ready=True` и заведомо старым `ts_exchange=1` был возвращён как нормальный WS book.
- **Что исправить:**
  1. Хранить локальный timestamp последнего успешно применённого snapshot/delta.
  2. Ввести configurable stale threshold по бирже/режиму.
  3. При stale не записывать старые levels: вернуть unavailable, выполнить контролируемый REST fallback либо записать gap/source status.
  4. Проверять freshness по каждому symbol, не по последнему сообщению общей connection.
  5. После reconnect сбрасывать `is_ready` до нового snapshot.
  6. Добавить тесты stale state, reconnect без snapshot и замолчавшего отдельного symbol.
- **Критерий готовности:** старый state не создаёт snapshot с текущим `ts`; после нового snapshot запись восстанавливается.

---

### AL-015 — MEXC shard не освобождает symbols

- **Статус:** `open`
- **Приоритет:** `P2`
- **Контекст:** `activity_layer/market/ws_pool.py::release()` и `activity_layer/market/ws_mexc.py::MexcShardPool`.
- **Проблема:** `release()` удаляет refs/book/quote, но symbol остаётся в `symbol_shard` и `MexcShardRuntime.symbols`, занимая лимит и участвуя в reconnect/resubscribe.
- **Подтверждено тестом:** после `ensure()` + `release()` `BTC_USDT` и `BTCUSDT` остались в futures/spot shard maps.
- **Что исправить:**
  1. Добавить `MexcShardPool.unassign(symbol)`.
  2. При последнем ref удалить symbol и переподписать только затронутый shard.
  3. Пустой shard остановить, дождаться task и удалить runtime.
  4. Gap записывать только для log IDs затронутого shard, не для всех MEXC recordings.
  5. Добавить тесты shared refs, removal последнего ref, пустого shard и повторного назначения.
- **Критерий готовности:** после release последнего watchlist symbol отсутствует в shard maps/следующей подписке; пустой shard не держит task.

---

### AL-016 — WS остаётся активным после выхода из fast mode

- **Статус:** `open`
- **Приоритет:** `P2`
- **Контекст:** `activity_layer/recorder.py`, `_resolve_transport()`, market loops и `release_ws()`.
- **Проблема:** после `ws_warmup`/`funding_window` подписка не освобождается при возврате в `normal`; `release_ws()` вызывается только при полном завершении recorder.
- **Что исправить:**
  1. Централизованно отслеживать transport каждого watchlist и переходы `REST -> warmup/WS -> REST`.
  2. На переходе в REST вызывать `release_ws()` один раз, без гонки между orderbook и basis loops.
  3. Сохранить новый warmup перед следующим funding window.
  4. Добавить тест последовательности modes и числа subscriptions до/во время/после окна.
- **Критерий готовности:** после funding window subscriptions очищены; перед следующим окном WS снова прогревается и получает snapshot.

---

### AL-017 — Transient API error может остановить весь daemon

- **Статус:** `open`
- **Приоритет:** `P1`
- **Контекст:** `main.py::_instrument_refresh_loop()`, `InstrumentResolver.refresh()` и `ActivityRecorder._record_symbol()`.
- **Проблемы:** ошибка refresh одной биржи завершает task и через общий `gather` отменяет daemon; единичная recorder-ошибка переводит watchlist в permanent `failed`.
- **Что исправить:**
  1. Выполнять refresh изолированно по биржам.
  2. После transient network/API errors продолжать loop с bounded exponential backoff.
  3. Добавить supervisor/restart долгоживущих tasks либо обработку исключений внутри каждого loop.
  4. Разделить transient и terminal recorder errors; `failed` ставить только после лимита последовательных ошибок или некорректного контракта данных.
  5. При восстановимой ошибке сохранять open log и recording gap.
  6. Добавить тест падения каждого client и восстановления без остановки остальных tasks.
- **Критерий готовности:** timeout Bybit не останавливает OKX/MEXC, writer и watchlist sync; после восстановления Bybit продолжает автоматически.

---

### AL-018 — Нет автоматических тестов Activity Layer

- **Статус:** `open`
- **Приоритет:** `P2`
- **Контекст:** `python -m unittest discover -v` завершился с `Ran 0 tests`; compile/import smoke проходит, но бизнес-контракты не защищены.
- **Что исправить:**
  1. Добавить `tests/activity_layer/` без live network по умолчанию.
  2. Покрыть classifier/symbol extraction, instrument indexes/pagination, announcement fixtures, DB round-trip, batch writer failure/shutdown, orderbook snapshot/delta, WS freshness, shard lifecycle и recorder mode transitions.
  3. Live-smoke Bybit/OKX/MEXC вынести в отдельную opt-in команду/marker.
  4. Зафиксировать команду тестов в README; новый test framework/dependency сначала отдельно согласовать.
  5. Добавить compile/import smoke и `git diff --check` в локальную/CI-проверку.
- **Критерий готовности:** одна команда запускает ненулевой набор детерминированных тестов без сети; AL-009—AL-017 имеют regression coverage.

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
