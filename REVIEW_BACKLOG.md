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
