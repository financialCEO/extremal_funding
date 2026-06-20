# Extreme Funding Research Recorder

Research-рекордер для сбора данных вокруг экстремального funding timestamp.

Проект только собирает публичные market data. Он не выставляет ордера, не использует private API keys и не содержит live trading strategy.

## Что Сейчас Делает

- Сканирует funding на Bybit, OKX и Gate.
- Добавляет событие в наблюдение, если `abs(funding) >= FUNDING_ENTER_THRESHOLD`.
- Убирает событие из наблюдения, если `abs(funding) < FUNDING_EXIT_THRESHOLD`.
- Записывает ticker и orderbook snapshots вокруг funding timestamp.
- Пишет данные в SQLite батчами.
- Строит HTML-отчеты по записанным событиям.

## Установка

```powershell
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
```

## Основной Запуск

```powershell
python -m app.main
```

Окно терминала нужно оставить открытым. Остановить можно через `Ctrl+C`.

При запуске daemon:

- делает initial scan по Bybit и OKX;
- запускает Gate full refresh через WebSocket `futures.tickers ["!all"]`;
- запускает постоянный GateDiscovery watcher, когда в БД появляются active Gate symbols;
- каждый час в `xx:30` делает плановый refresh;
- после выпадения монеты делает rescan только той биржи, где произошло выпадение;
- запускает recorder, когда event входит в окно записи `T-300s..T+300s`.

## Биржи

### Bybit

Scanner:

- REST `GET /v5/market/instruments-info?category=linear`
- REST `GET /v5/market/tickers?category=linear`

Recorder:

- WS `tickers.{symbol}`
- WS `orderbook.50.{symbol}`

Для Bybit добавлен safe rate limiter:

```text
BYBIT_SAFE_RPS=20
```

### OKX

Scanner:

- REST `GET /api/v5/public/instruments?instType=SWAP`
- REST `GET /api/v5/public/funding-rate?instId=ANY`
- REST `GET /api/v5/market/tickers?instType=SWAP`

Recorder:

- WS `tickers`
- WS `books`

OKX `books` может отдавать глубокий стакан, но в БД сохраняется top `ORDERBOOK_DEPTH`, по умолчанию 50 уровней.

Основные лимиты:

```text
OKX_PUBLIC_SAFE_RPS=8
OKX_FUNDING_SAFE_RPS=4
OKX_MAX_ACTIVE_RECORDERS=25
OKX_SAMPLE_INTERVAL_CORE_S=0.1
```

### Gate

Gate REST full scan не используется.

Gate устроен в два слоя:

1. `GateFullRefresh`

   - открывает временный WS `futures.tickers` с payload `["!all"]`;
   - собирает тикеры за окно `GATE_FULL_REFRESH_TIMEOUT_S`;
   - сортирует по funding;
   - кандидатов выше threshold пишет в `funding_events`;
   - для найденных кандидатов берет `funding_next_apply` через per-contract REST:
     `GET /futures/usdt/contracts/{symbol}`.

2. `GateDiscovery`

   - работает как постоянный watcher;
   - берет только active Gate symbols из БД;
   - следит за funding через WS `futures.tickers`;
   - если funding падает ниже exit threshold, помечает event как dropped.

Recorder:

- WS `futures.tickers`
- WS `futures.obu` с payload `ob.SYMBOL.50`

Основные настройки:

```text
GATE_FULL_REFRESH_TIMEOUT_S=60
GATE_MAX_ACTIVE_RECORDERS=50
GATE_WS_CONNECT_RPS=2
GATE_WS_PING_INTERVAL_S=25
GATE_WS_STALE_TIMEOUT_S=60
GATE_WS_REFRESH_INTERVAL_S=3600
GATE_CONTRACT_METADATA_TIMEOUT_S=3
GATE_CONTRACT_METADATA_SAFE_RPS=5
GATE_CONTRACT_METADATA_REFRESH_S=1800
```

## Rescan Логика

Rescan теперь идет по биржам, а не общим флагом на все сразу.

```text
Bybit event dropped -> rescan Bybit
OKX event dropped   -> rescan OKX
Gate event dropped  -> Gate full refresh
hourly xx:30        -> Bybit + OKX + Gate
```

Если Gate full refresh уже идет, второй такой же refresh не запускается.

## Статусы Event

`ELIGIBLE`

Монета подходит по funding. Event ждет окна записи.

`WATCHING`

Монета уже была взята в наблюдение. Funding упал ниже enter threshold, но еще не ниже exit threshold. Поэтому ее не добавляли бы как новую, но и выкидывать еще рано.

Пример:

```text
enter = 0.2%
exit  = 0.1%

0.25% -> ELIGIBLE
0.15% -> WATCHING
0.08% -> DROPPED_FUNDING_NORMALIZED
```

`CAPTURING_PRE`

Recorder уже стартовал и пишет данные до funding.

`FUNDING_MOMENT`

Зарезервированный статус под момент funding. Сейчас почти не используется как отдельный переход.

`CAPTURING_POST`

Recorder пишет данные после funding.

`RECORDED`

Окно записи закончено.

`DROPPED_FUNDING_NORMALIZED`

Funding упал ниже exit threshold, event больше не active.

`ERROR_API`

Ошибка API/WS/recorder.

`WAITING_FOR_CAPTURE` удален из active-статусов, потому что фактически дублировал `ELIGIBLE`.

## Запись Данных

Recorder включается только для event, который попал в окно:

```text
T-300s .. T+300s
```

Частота sampling:

```text
T-300s..T-120s    1 snapshot/sec
T-120s..T-10s     3 snapshots/sec
T-10s..T+15s      50 ms
T+15s..T+60s      100 ms
T+60s..T+300s     1 snapshot/sec
```

Для OKX core interval ограничен настройкой `OKX_SAMPLE_INTERVAL_CORE_S`, по умолчанию `0.1`, потому что обычный OKX `books` обновляется медленнее, чем Bybit/Gate.

Внутри схема такая:

```text
ws_reader
  -> raw_queue
  -> processor
  -> latest_state

sampler
  -> db_queue
  -> db_writer
  -> SQLite
```

WebSocket reader только быстро читает сообщения и кладет их в очередь. Тяжелая обработка и запись в SQLite идут отдельно.

## Таблицы

Основная база:

```text
data/extreme_funding.sqlite
```

Главные таблицы:

- `funding_events` - события funding по ключу `exchange + symbol + next_funding_ts`;
- `funding_observations` - журнал наблюдений funding;
- `market_snapshots` - ticker/price snapshots;
- `orderbook_snapshots` - orderbook snapshots.

SQLite файлы `*.sqlite-wal` и `*.sqlite-shm` являются служебными файлами WAL-режима.

## Ручные Команды

Bybit debug scan:

```powershell
python -m app.main_scan --top 30
```

Ручная запись ближайших eligible events:

```powershell
python -m app.main_record
```

Ручная запись конкретного event:

```powershell
python -m app.main_record --event-id 1
```

Обычно вручную запускать `main_record` не нужно. Основной режим - `python -m app.main`.

Gate top funding debug:

```powershell
python test_gate_top_funding.py --top 5 --timeout 20 --sort abs
```

Варианты сортировки:

```text
--sort abs       по модулю funding
--sort positive  самый высокий положительный funding
--sort negative  самый отрицательный funding
```

Этот скрипт использует Gate WS `!all`, затем для топа подтягивает `next_funding_ts` через per-contract REST.

## Качество Данных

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

## Визуальный Отчет

```powershell
python -m visual.visual_report --event-id 660
```

Файл сохраняется в:

```text
reports/events/<event_id>_<symbol>_visual_report.html
```

В отчете:

- price movement around funding;
- normalized directional move;
- spread around funding;
- orderbook depth around funding;
- market impact by position size;
- template PnL heatmap, если есть таблица `template_results`.

### Что означает каждый график одиночного отчета

На всех временных графиках:

- `seconds_to_funding < 0` — время до выплаты funding;
- `T=0` — funding timestamp;
- `seconds_to_funding > 0` — время после выплаты;
- затемненная зона `T-5s..T+5s` — наиболее шумный участок непосредственно вокруг funding.

#### 1. Price movement around funding

Показывает доступные ценовые ряды без нормализации:

- `Bid` — лучшая цена, по которой можно немедленно продать;
- `Ask` — лучшая цена, по которой можно немедленно купить;
- `Last price` — цена последней сделки;
- `Mark price` — расчетная цена биржи для PnL и ликвидаций;
- `Index price` — внешний индекс базового актива.

График нужен для просмотра движения цены, расхождения mark/index и скачков непосредственно около `T=0`. Здесь знак обычный: рост линии означает рост соответствующей цены, падение — снижение.

#### 2. Normalized directional move

Сначала рассчитывается средняя отображаемая цена:

```text
mid = (bid + ask) / 2
raw_move = (mid / mid_at_recording_start - 1) * 100
```

Затем знак разворачивается в сторону получателей funding:

- если funding отрицательный, shorts платят longs; рост цены выгоден longs и отображается как положительное движение;
- если funding положительный, longs платят shorts; падение цены выгодно shorts и отображается как положительное движение.

Итоговая интерпретация:

- значение выше нуля — цена движется в сторону получателей funding;
- значение ниже нуля — цена движется против получателей funding;
- `0%` — цена равна цене в начале записи.

Значение непосредственно перед funding и значение в конце записи имеют одну базу — первый snapshot. Их нельзя складывать: конечное значение уже показывает весь накопленный результат от начала записи.

#### 3. Spread around funding

Формула:

```text
spread_bps = (ask - bid) / ((ask + bid) / 2) * 10000
```

- маленький spread — дешевле войти или выйти market-ордером;
- большой spread — хуже ликвидность и выше немедленная стоимость исполнения;
- резкий рост около `T=0` означает, что маркет-мейкеры расширили котировки.

Обычно spread неотрицательный. Это стоимость, а не доходность: меньше — лучше.

#### 4. Orderbook depth around funding

Показывает суммарный notional уровней стакана внутри диапазонов `10`, `25`, `50` и `100 bps` от лучшей цены:

```text
level_notional = price * size
depth = сумма level_notional внутри выбранного диапазона
```

- `Bid depth` — ликвидность, доступная для market sell;
- `Ask depth` — ликвидность, доступная для market buy;
- большая depth обычно означает меньший ожидаемый impact;
- резкое падение depth около `T=0` означает, что ликвидность из стакана убрали.

Линии `50/100 bps` по умолчанию скрыты и включаются нажатием на легенду.

#### 5. Market impact by position size

Верхняя панель моделирует market buy через asks, нижняя — market sell через bids. Для каждого размера позиции уровни стакана последовательно забираются до заполнения всей суммы.

Для buy:

```text
buy_impact_bps = (average_fill_price - best_ask) / best_ask * 10000
```

Для sell:

```text
sell_impact_bps = (best_bid - average_fill_price) / best_bid * 10000
```

- `0 bps` — весь объем исполнился по лучшей цене;
- большее значение — пришлось пройти глубже по стакану, исполнение хуже;
- отрицательного impact здесь нет: функция ограничивает минимум нулем;
- разрыв линии означает, что сохраненной глубины стакана недостаточно для полного исполнения выбранной позиции.

Impact считается относительно лучшего bid/ask и не включает комиссии, funding и сам bid-ask spread как отдельную стоимость относительно mid-price.

#### 6. Template PnL heatmap

График не симулирует стратегию самостоятельно, а читает готовые строки из `template_results`:

- X — время выхода относительно `T=0`;
- Y — время входа относительно `T=0`;
- зеленая ячейка — положительный `net_return`;
- красная ячейка — отрицательный `net_return`;
- значение в ячейке — `net_return * 100`, то есть проценты.

Какие комиссии, funding и правила исполнения входят в `net_return`, зависит от скрипта, который заполнил `template_results`.

#### Ограничение размеров контрактов

Текущий расчет depth и impact предполагает, что raw `size` можно умножить на цену как количество базового актива. Для инструментов, где биржа передает размер в контрактах, нужен contract multiplier. Пока multiplier отдельно не сохраняется, абсолютные USDT-значения для таких инструментов следует считать приблизительными, особенно при сравнении разных бирж.

Если `template_results` еще нет, секция будет показана как placeholder.

### Общий Market Quality Overview

Построить общий отчет по всем событиям со статусом `RECORDED`:

```powershell
python -m visual.market_quality_overview
```

Скрипт не требует `event_id` и сохраняет результат в:

```text
reports/market_quality_overview.html
```

Отчет содержит четыре интерактивных графика:

- Buy impact с выбором размера позиции;
- Sell impact с выбором размера позиции;
- bid-ask Spread.
- Normalized directional move с линиями `P25`, `Median`, `P75`.

Для Normalized directional move положительное значение означает движение в сторону получателей funding, отрицательное — движение против них. В отличие от impact и spread, для знаковой метрики используются `P25/P75`: они показывают центральные 50% монет по обе стороны от медианы.

Один общий selector переключает все графики между `All exchanges`, `Bybit`, `OKX` и `Gate`. Сначала snapshots сворачиваются в секундные бакеты каждого event, затем events сворачиваются по symbol. Поэтому частота записи и повторные события одной монеты не дают ей лишнего веса. В режиме `All exchanges` каждая биржа получает одинаковый суммарный вес.

## Расчет Метрик Стакана

Если `orderbook_snapshots` уже есть, но depth/imbalance поля пустые:

```powershell
python calculate/backfill_orderbook_metrics.py
```

Сначала можно проверить dry-run:

```powershell
python calculate/backfill_orderbook_metrics.py --dry-run --limit 5
```

## Настройки

Основные:

```text
FUNDING_ENTER_THRESHOLD=0.002
FUNDING_EXIT_THRESHOLD=0.001
ORDERBOOK_DEPTH=50
QUEUE_MAXSIZE=100000
DB_BATCH_SIZE=200
DB_FLUSH_INTERVAL_S=0.25
EXTREME_FUNDING_DB=data/extreme_funding.sqlite
```

Bybit:

```text
BYBIT_SAFE_RPS=20
```

OKX:

```text
OKX_PUBLIC_SAFE_RPS=8
OKX_FUNDING_SAFE_RPS=4
OKX_MAX_ACTIVE_RECORDERS=25
OKX_ORDERBOOK_CHANNEL=books
OKX_SAMPLE_INTERVAL_CORE_S=0.1
```

Gate:

```text
GATE_FULL_REFRESH_TIMEOUT_S=60
GATE_MAX_ACTIVE_RECORDERS=50
GATE_WS_CONNECT_RPS=2
GATE_WS_PING_INTERVAL_S=25
GATE_WS_STALE_TIMEOUT_S=60
GATE_WS_REFRESH_INTERVAL_S=3600
GATE_CONTRACT_METADATA_TIMEOUT_S=3
GATE_CONTRACT_METADATA_SAFE_RPS=5
GATE_CONTRACT_METADATA_REFRESH_S=1800
```

Пример:

```powershell
$env:FUNDING_ENTER_THRESHOLD="0.002"
$env:FUNDING_EXIT_THRESHOLD="0.001"
python -m app.main
```

## Перед Ночным Прогоном

Рекомендуемый минимум:

```powershell
python -m app.main --help
python test_gate_top_funding.py --top 5 --timeout 20 --sort abs
```

Потом запуск:

```powershell
python -m app.main
```

На первый ночной прогон лучше оставить терминал видимым и утром проверить:

- нет ли повторяющихся ошибок reconnect;
- появились ли rows в `funding_events` по `bybit`, `okx`, `gate`;
- пишутся ли `market_snapshots` и `orderbook_snapshots` для событий, попавших в окно записи;
- не раздулась ли база сильнее ожидаемого.

## Ограничения

- Это research-инструмент, не торговый бот.
- Нет real orders.
- Нет private API keys.
- Нет real execution.
- Gate `!all` WS не гарантирует мгновенный полный список всех рынков. Он собирает обновления за окно времени `GATE_FULL_REFRESH_TIMEOUT_S`.
- Gate per-contract REST используется только для найденных кандидатов, чтобы получить точный `funding_next_apply`.
- Offline templates, fill model, MAE/MFE и итоговый template report пока не реализованы полностью.
