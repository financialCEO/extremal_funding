# Extreme Funding Research Recorder

MVP-рекордер для проверки гипотезы: может ли экстремальный funding создавать краткосрочное движение толпы вокруг funding timestamp.

Проект только собирает данные. Он не выставляет ордера, не использует торговые API-ключи и не содержит live trading strategy.

## Что делает v1

- Сканирует Bybit linear tickers через `GET /v5/market/tickers?category=linear`.
- Фильтрует только торгуемые USDT linear perpetuals через `GET /v5/market/instruments-info?category=linear`.
- Добавляет монеты в наблюдение, если `abs(fundingRate) >= 0.002`, то есть funding по модулю не меньше 0.2%.
- Убирает активные монеты из наблюдения, если `abs(fundingRate) < 0.001`, то есть funding по модулю упал ниже 0.1%.
- Пишет публичные WebSocket ticker и `orderbook.50` данные вокруг funding timestamp.
- Применяет `snapshot` и `delta` обновления стакана в памяти.
- Записывает в SQLite не каждую delta, а готовые sampled snapshots батчами.

## Установка

```powershell
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
```

## Сканирование монет

Основной режим использования — запустить один долгоживущий процесс:

```powershell
python -m app.main
```

Он сам:

- делает scan при старте;
- добавляет монеты с funding по модулю от `0.2%`;
- держит отдельный WebSocket ticker watcher для каждой активной монеты watchlist;
- если funding у наблюдаемой монеты падает ниже `0.1%`, помечает её как выбывшую и запрашивает re-scan;
- запускает recorder, когда funding timestamp попадает в окно записи;
- пишет ticker/orderbook через WebSocket;
- делает re-scan каждый час в `xx:30`;
- делает re-scan после завершения записи или после выбывания монеты по funding ниже `0.1%`.

Окно терминала с этой командой нужно оставить открытым. Остановить можно через `Ctrl+C`.

## Ручные команды для отладки

Эти команды не основной режим, а способ проверить отдельные части системы.

```powershell
python -m app.main_scan --top 30
```

Команда создаёт или обновляет базу `data/extreme_funding.sqlite`, получает список Bybit linear tickers, сортирует их по модулю funding и печатает топ кандидатов.

Если funding у монеты выше порога `0.2%`, она добавляется в `funding_events` как `ELIGIBLE`.

## Запись данных

Записать ближайшие eligible events, у которых funding timestamp находится в окне записи:

```powershell
python -m app.main_record
```

Записать конкретное событие по `event_id`:

```powershell
python -m app.main_record --event-id 1
```

Обычно вручную запускать `main_record` не нужно. Это полезно только если хочешь проверить конкретное событие из базы.

Recorder использует два публичных WebSocket-соединения:

- `tickers.{symbol}` — funding rate, next funding time, mark/index price, bid/ask.
- `orderbook.50.{symbol}` — стакан глубиной 50 уровней в каждую сторону.

## Как устроена запись

Внутри используется producer-consumer схема на `asyncio`:

```text
ticker_ws_reader
  -> ticker_raw_queue
  -> ticker_processor
  -> latest_ticker_state

orderbook_ws_reader
  -> orderbook_raw_queue
  -> orderbook_processor
  -> latest_orderbook_state

sampler
  -> db_queue
  -> db_writer
  -> SQLite
```

WebSocket reader только быстро читает сообщение и кладёт его в очередь. Тяжёлая работа не делается прямо внутри чтения WebSocket.

Orderbook processor применяет `snapshot` и `delta` к локальному стакану в памяти. Sampler по таймеру копирует текущий ticker и текущий стакан. DB writer пишет эти snapshots в SQLite батчами.

## Частота записи

Настройки по умолчанию:

- `T-300s..T-120s`: 1 snapshot/sec
- `T-120s..T-10s`: 3 snapshots/sec
- `T-10s..T+15s`: 50 ms
- `T+15s..T+60s`: 100 ms
- `T+60s..T+300s`: 1 snapshot/sec

В горячем окне `T-10s..T+15s` запись идёт максимально часто, чтобы потом можно было построить нормальную картину движения и стакана.

## Проверка качества данных

```powershell
python -m app.main_quality --event-id 1
```

Проверяется:

- есть ли snapshots до funding;
- есть ли snapshots в горячем окне `T-10s..T+15s`;
- есть ли snapshots после funding;
- есть ли bid/ask;
- есть ли orderbook data;
- есть ли большие разрывы между snapshots.

## Визуальный отчёт по event

Создать интерактивный HTML-отчёт по одному funding event:

```powershell
python app/visual_report.py --event-id 660
```

Файл будет сохранён в:

```text
reports/events/<event_id>_<symbol>_visual_report.html
```

В отчёт входят:

- price movement around funding;
- normalized directional move;
- spread around funding;
- orderbook depth around funding;
- market impact by position size;
- template PnL heatmap, если есть таблица `template_results`.

Если `template_results` ещё нет, соответствующая секция будет показана как placeholder, а остальные графики построятся нормально.

## Настройки

Настройки можно менять через переменные окружения:

- `FUNDING_ENTER_THRESHOLD`, по умолчанию `0.002`
- `FUNDING_EXIT_THRESHOLD`, по умолчанию `0.001`
- `SAMPLE_INTERVAL_CORE_S`, по умолчанию `0.05`
- `ORDERBOOK_DEPTH`, по умолчанию `50`
- `DB_BATCH_SIZE`, по умолчанию `200`
- `DB_FLUSH_INTERVAL_S`, по умолчанию `0.25`
- `EXTREME_FUNDING_DB`, по умолчанию `data/extreme_funding.sqlite`

Пример:

```powershell
$env:FUNDING_ENTER_THRESHOLD="0.008"
$env:FUNDING_EXIT_THRESHOLD="0.004"
python -m app.main_scan --top 30
```

## Что пока не реализовано

- Offline templates A-D.
- Fill model и симуляция исполнения через стакан.
- MAE/MFE.
- Funding payment risk adjustment.
- Итоговый Markdown report по результатам шаблонов.
- CoinGlass integration.

## Важные ограничения

- Это research-инструмент, а не торговый бот.
- Никаких real orders.
- Никаких private API keys.
- Никакого real execution.
- Recorder не должен содержать торговую стратегию.
- Все торговые идеи должны проверяться позже offline на уже записанных данных.
