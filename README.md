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

- делает initial scan по биржам из `ENABLED_EXCHANGES`;
- по умолчанию запускает только Bybit и OKX;
- Gate full refresh и GateDiscovery запускаются только если в `ENABLED_EXCHANGES` добавлен `gate`;
- каждый час в `xx:30` делает плановый refresh;
- после выпадения монеты делает rescan только той биржи, где произошло выпадение;
- запускает recorder, когда event входит в окно записи `T-300s..T+300s`.

Активные биржи задаются через переменную окружения:

```text
ENABLED_EXCHANGES=bybit,okx
```

Gate сейчас выключен по умолчанию из-за нестабильного WebSocket. Его код, старые events и отчёты не удалены. Для временного возврата Gate:

```powershell
$env:ENABLED_EXCHANGES="bybit,okx,gate"
python -m app.main
```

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
hourly xx:30        -> все биржи из ENABLED_EXCHANGES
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

График читает готовые расчеты из `template_results`. Над ним находятся selector стратегии, размера позиции, стопа и дополнительных параметров выбранной стратегии:

- каждая ячейка — отдельная комбинация времени входа и выхода;
- X — время выхода относительно `T=0`: `T+20s` означает выход через 20 секунд после funding;
- Y — время входа относительно `T=0`: `T-30s` означает вход за 30 секунд до funding;
- зеленая ячейка — положительный `net_return`;
- красная ячейка — отрицательный `net_return`;
- серый крест — комбинацию нельзя рассчитать; причина указана в hover;
- значение в ячейке — итоговая доходность после funding и комиссий.

Все ячейки имеют одинаковый размер. Расстояние между `T+20s` и `T+40s` визуально такое же, как между `T+40s` и `T+120s`: это таблица вариантов, а не непрерывная временная шкала.

В hover показываются gross result, funding, комиссии, VWAP входа/разворота/выхода, стоп и причина выхода. Расчет использует taker fee `0.055%` на каждую операцию и реальное прохождение сохраненных уровней стакана.

##### Что означает каждая стратегия

Во всех названиях `T=0` — момент выплаты funding. Сначала определяется сторона, которая получает выплату:

- при отрицательном funding получатель — `long`;
- при положительном funding получатель — `short`.

Например, «войти в сторону получателя» при funding `-0.5%` означает открыть `long`, а при funding `+0.5%` — открыть `short`.

**1. Вход и выход до funding (`PRE_ONLY`)**

Позиция открывается в сторону получателя funding, например в `T-30s`, и закрывается еще до выплаты, например в `T-2s`. Позиция не пересекает `T=0`, поэтому сам funding не начисляется. Стратегия проверяет только движение цены перед funding за вычетом двух taker-комиссий.

**2. Удержание через funding (`HOLD_THROUGH_FUNDING`)**

Позиция открывается в сторону получателя до funding, остается открытой непосредственно в `T=0` и закрывается после выплаты. Например: вход в `long` на `T-30s`, получение отрицательного funding в `T=0`, выход из `long` на `T+20s`. Итог состоит из движения цены, полученного funding и двух taker-комиссий. Если стоп закрыл позицию до `T=0`, funding не добавляется.

**3. Сделка после funding (`POST_REVERSAL_ONLY`)**

До `T=0` позиция не открывается. После funding стратегия входит против бывших получателей выплаты, рассчитывая на обратное движение цены после закрытия переполненных позиций. Например, после отрицательного funding получателями были `long`, поэтому стратегия открывает `short` в `T+5s` и закрывает его позже. Funding здесь не начисляется.

**4. Вход до funding и разворот (`PRE_THEN_REVERSE`)**

Сначала позиция открывается в сторону получателя и удерживается через `T=0`. После получения funding она полностью разворачивается: старая позиция закрывается и сразу открывается такая же позиция в противоположную сторону. Например: `long` с `T-30s`, в `T+5s` закрытие `long` и открытие `short`, затем закрытие `short` через выбранное время удержания. Учитываются четыре taker-операции: вход, закрытие первой позиции, открытие обратной и финальный выход.

Доступное время финального выхода: `T+10`, `T+30`, `T+50`, `T+60`, `T+100`, `T+120`, `T+200` и `T+300` секунд. Время удержания обратной позиции вычисляется автоматически. Например, разворот в `T+10s` и выход в `T+300s` означают удержание `290s`. Поэтому стратегия никогда не запрашивает snapshot позже границы записи `T+300s`.

**5. Вход до funding и условный разворот (`PRE_THEN_CONDITIONAL_REVERSE`)**

Начало такое же: вход в сторону получателя и удержание через `T=0`. Но после funding разворот выполняется только при подтверждении движения против получателей. Например, в `T+5s` цена проверяется относительно `T=0`; если обратное движение достигло выбранного порога `5/10/20 bps`, позиция разворачивается. Если подтверждения нет, исходная позиция просто закрывается в момент проверки и обратная сделка не открывается.

Стоп `None/50/80 bps` применяется отдельно к позиции до funding и к позиции после разворота. Все входы, выходы и развороты моделируются как market/taker-сделки по сохраненному стакану.

#### Ограничение размеров контрактов

Текущий расчет depth и impact предполагает, что raw `size` можно умножить на цену как количество базового актива. Для инструментов, где биржа передает размер в контрактах, нужен contract multiplier. Пока multiplier отдельно не сохраняется, абсолютные USDT-значения для таких инструментов следует считать приблизительными, особенно при сравнении разных бирж.

Если `template_results` еще нет, секция будет показана как placeholder. Заполнить таблицу и сразу пересобрать отчет можно одной командой:

```powershell
python -m calculate.run_calculations --event-id 47
```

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

Основной запуск для конкретного события:

```powershell
python -m calculate.run_calculations --event-id 47
```

Он досчитывает только отсутствующие метрики стакана, запускает пять стратегий из `templates.md`, сохраняет комбинации в `template_results` и пересобирает event HTML. Уже полностью рассчитанные события пропускаются.

Обработать все события со статусом `RECORDED` без массовой генерации HTML:

```powershell
python -m calculate.run_calculations
```

Запустить только backfill метрик или сначала проверить dry-run:

```powershell
python -m calculate.backfill_orderbook_metrics
python -m calculate.backfill_orderbook_metrics --dry-run --limit 5
```

Подробное назначение файлов и полей: `calculate/README.md`.

## Reasoning Bundle И Index Dashboard

Это отдельная офлайн-аналитика поверх уже записанной базы. Она не участвует в live-записи, не подключается к биржам и не меняет исходную SQLite-базу.

Обычный путь работы:

```powershell
cd 'D:\. PROJECTS\extremal_funding'
python -m for_reasoning.run_backtest
python -m for_reasoning.dependency_dashboard
```

Первый шаг, `for_reasoning.run_backtest`, читает все `funding_events` со статусом `RECORDED`, применяет стратегии и execution models:

- `fee_only`;
- `fee_plus_spread`;
- `fee_plus_spread_plus_impact`.

Результаты сохраняются в:

```text
reports/new_reasoning_bundle/
```

Удалять папку перед повторным запуском обычно не нужно. `run_backtest` заново перезаписывает свои основные файлы: `event_trades.csv`, `strategy_results.csv`, `market_quality.csv`, `summary.json` и `README_REASONING.md`. Старые лишние файлы с другими именами, если они были вручную добавлены в эту папку, автоматически не удаляются.

Главные файлы bundle:

- `README_REASONING.md` - методология и краткое описание расчета;
- `summary.json` - агрегированные выводы;
- `strategy_results.csv` - одна строка на `strategy + params + exchange + symbol + notional_usd + execution_model`;
- `event_trades.csv` - одна строка на один рассчитанный event-trade;
- `market_quality.csv` - качество рынка, spread/impact/depth-признаки.

Эти CSV - не временный мусор. Это основной расчетный слой:

- `event_trades.csv` нужен, чтобы можно было проверять каждую сделку/event отдельно, искать winners/losers, делать outlier-check и validation;
- `strategy_results.csv` нужен для быстрых агрегатов по стратегиям, биржам, символам, размерам позиции и execution model;
- `market_quality.csv` нужен как отдельный слой качества рынка: spread, impact, доступность bid/ask/orderbook.

Их можно отдавать reasoning-агенту напрямую, открывать в Excel/Pandas или использовать как источник для следующих отчетов.

Второй шаг, `for_reasoning.dependency_dashboard`, читает готовые CSV из `reports/new_reasoning_bundle/` и строит интерактивный HTML:

```text
reports/dependency_dashboard/index.html
```

Дополнительно dashboard сохраняет два производных CSV:

```text
reports/dependency_dashboard/event_features.csv
reports/dependency_dashboard/dependency_summary.csv
```

Они нужны не для нового backtest, а для объяснимости и отладки самого dashboard:

- `event_features.csv` - расширенная таблица признаков для графиков. Она собирает вместе event-level result, funding, spread/impact buckets, normalized path features и cost breakdown. Поэтому файл может быть очень большим;
- `dependency_summary.csv` - уже сгруппированные зависимости: средний результат по funding buckets, spread buckets, impact buckets, exchange, strategy и другим разрезам.

Если коротко:

```text
new_reasoning_bundle/*.csv      -> результаты расчетов и источник правды
dependency_dashboard/*.csv      -> подготовленные данные для index.html
dependency_dashboard/index.html -> визуальный exploratory dashboard
```

Открыть файл можно напрямую:

```powershell
Start-Process .\reports\dependency_dashboard\index.html
```

Если HTML тяжелый и браузер открывает его медленно, удобнее запустить локальный сервер:

```powershell
python -m http.server 8765 --bind 127.0.0.1 --directory reports\dependency_dashboard
```

И открыть:

```text
http://127.0.0.1:8765/index.html
```

### Чем `calculate` отличается от `for_reasoning`

`calculate.run_calculations` - рабочий калькулятор для базы и одиночных HTML-отчетов. Он досчитывает orderbook metrics, пишет результаты стратегий в таблицу `template_results` и может пересобрать `reports/events/<event_id>_..._visual_report.html`.

`for_reasoning.run_backtest` - отдельный исследовательский backtest для больших сравнений и передачи данных reasoning-агенту. Он не пишет в `template_results`, не изменяет SQLite и складывает результаты только в CSV/JSON внутри `reports/new_reasoning_bundle/`.

Коротко:

```text
app.main                    -> записывает market/orderbook данные в SQLite
calculate.run_calculations  -> считает метрики и template_results для visual_report
visual.visual_report        -> строит HTML по одному event_id
visual.market_quality_overview -> строит общий market quality HTML
for_reasoning.run_backtest  -> создает CSV/JSON bundle для анализа всех recorded events
for_reasoning.dependency_dashboard -> строит reports/dependency_dashboard/index.html
```

## Настройки

Основные:

```text
ENABLED_EXCHANGES=bybit,okx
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
- Backtest моделирует исполнение по сохраненному стакану, но не учитывает latency, очередь заявок и реальное проскальзывание между snapshots.

## Activity Layer

Отдельный режим в ветке `ActivityLayer`. Он не меняет старую funding-базу и работает параллельно с `python -m app.main`.

Главная идея:

```text
activity найдено
→ symbol извлечён
→ проверили spot + perp/swap
→ если есть оба — symbol попадает в watchlist и запускается запись
→ если только spot или только perp — activity сохраняется, но market recording не стартует
```

Отдельная база:

```text
data/activity_layer.db
```

Таблицы:

```text
activity_events
activity_symbols
activity_watchlist
orderbook_features
orderbook_snapshots_raw
funding_snapshots
basis_snapshots
recording_log
telegram_notifications
```

Что пишется в MVP:

```text
perp/swap orderbook features + raw snapshots (top-N bids/asks)
funding snapshots
basis snapshots
```

Spot orderbook в базу не пишется. Он нужен только как источник `spot_mid` для `basis`.

### Запуск

Секреты (Telegram, прокси) храни в `.env` в корне проекта — файл уже в `.gitignore`.
Шаблон: скопируй `.env.example` → `.env` и заполни.

```powershell
cd 'd:\. PROJECTS\extremal_funding'
Copy-Item .env.example .env
# отредактируй .env — ACTIVITY_TELEGRAM_* и ACTIVITY_TELEGRAM_PROXY
.\.venv\Scripts\activate
python -m activity_layer.main
```

Переменные из shell имеют приоритет над `.env`. Альтернативный файл: `ACTIVITY_ENV_FILE=d:\path\activity.env` (только из shell).

### Тесты Activity Layer

Dev-зависимости устанавливаются отдельно от runtime:

```powershell
python -m pip install -r requirements-dev.txt
```

Детерминированный offline-suite не обращается к биржам и запускается одной командой:

```powershell
python -m pytest tests/activity_layer -q
```

Live-smoke для публичных REST/WS Bybit, OKX и MEXC помечен marker `live`, по умолчанию
пропускается и запускается только явно:

```powershell
python -m pytest tests/activity_layer/test_live_smoke.py -q --run-live -m live
```

Live-smoke требует доступ в интернет и может падать из-за региональных ограничений,
maintenance или временной недоступности конкретной биржи; в CI запускается только offline-suite.

**Чеклист перед продом:**

```text
1. python -m pip install -r requirements-dev.txt   — один раз на машине
2. python -m pytest tests/activity_layer -q          — обязательно (85 passed, 6 skipped live)
3. python -m activity_layer.main                     — daemon с ACTIVITY_* и Telegram
4. live-smoke (--run-live -m live)                   — опционально, перед первым деплоем WS
```

CI (`.github/workflows/activity-layer-tests.yml`): compileall + import smoke + offline pytest на push/PR.

Полезные env:

```text
ACTIVITY_LAYER_DB=data/activity_layer.db
ACTIVITY_ENABLED_EXCHANGES=bybit,okx,mexc
ACTIVITY_HTTP_TIMEOUT_S=30
ACTIVITY_ANNOUNCEMENT_POLL_INTERVAL_S=3600
ACTIVITY_ANNOUNCEMENT_MAX_AGE_DAYS=3
ACTIVITY_LISTING_MAX_PAST_DAYS=3
ACTIVITY_INSTRUMENT_REFRESH_INTERVAL_S=300
ACTIVITY_DAEMON_LOOP_INTERVAL_S=5
ACTIVITY_RECORDING_MODE_SYNC_INTERVAL_S=10
ACTIVITY_WS_WARMUP_BEFORE_S=20
ACTIVITY_WS_BOOK_STALE_THRESHOLD_S=3
ACTIVITY_EXCHANGE_MAX_CONSECUTIVE_FAILURES=3
ACTIVITY_EXCHANGE_BACKOFF_INITIAL_S=30
ACTIVITY_EXCHANGE_BACKOFF_MAX_S=600
ACTIVITY_DAEMON_LOOP_ERROR_BACKOFF_INITIAL_S=5
ACTIVITY_DAEMON_LOOP_ERROR_BACKOFF_MAX_S=60
ACTIVITY_RECORDER_MAX_CONSECUTIVE_ERRORS=10
ACTIVITY_WRITER_MAX_CONSECUTIVE_FLUSH_FAILURES=10
ACTIVITY_WS_RECONNECT_INITIAL_S=3
ACTIVITY_WS_RECONNECT_MAX_S=30
BYBIT_WS_PUBLIC_LINEAR_URL=wss://stream.bybit.com/v5/public/linear
OKX_WS_PUBLIC_URL=wss://ws.okx.com:8443/ws/v5/public
OKX_ORDERBOOK_CHANNEL=books
MEXC_FUTURES_WS_URL=wss://contract.mexc.com/edge
MEXC_SPOT_WS_URL=wss://wbs-api.mexc.com/ws
ACTIVITY_MEXC_WS_MAX_SUBS_PER_CONNECTION=30
ACTIVITY_TELEGRAM_BOT_TOKEN=
ACTIVITY_TELEGRAM_CHAT_ID=
ACTIVITY_TELEGRAM_PROXY=http://127.0.0.1:8080
```

Если Telegram env не заданы, уведомления только пишутся в лог.

`ACTIVITY_TELEGRAM_PROXY` — опционально. Только для запросов к `api.telegram.org` (биржи и WS через прокси **не** идут). Пусто — прямое подключение.

Форматы:

```text
http://host:port
http://user:pass@host:port
socks5://host:port          — нужен httpx[socks] из requirements.txt
socks5://user:pass@host:port
```

Daemon поднимает **6** asyncio-task в `gather`:

```text
batch_writer              — drain queue → SQLite (отдельный task, fatal при persistent DB failure)
instrument_refresh          — per-exchange refresh, 300 с
announcement_poll         — Bybit/OKX/MEXC, 3600 с (первый сразу при старте)
watchlist_sync            — старт/стоп recorder task'ов, 5 с
recording_mode_sync       — normal ↔ ws_warmup ↔ funding_window, 10 с
```

Recorder task'ы на символ **не** входят в этот `gather`: `watchlist_sync` создаёт их по мере появления записей в `activity_watchlist`.

Фоновые loop'ы обёрнуты в `run_guarded_loop`: при неожиданной ошибке — backoff и retry, daemon не падает мгновенно.

### Graceful shutdown (Ctrl+C)

При остановке (`Ctrl+C`, SIGINT) daemon не обрывает запись мгновенно. Порядок в `main._graceful_shutdown()`:

```text
1. recorder.shutdown()  — дождаться активных recording task'ов
2. writer.shutdown()    — drain queue → flush buffers → commit в БД
3. stop_event + cancel фоновых loop'ов (instruments, announcements, watchlist sync)
```

**Recorder может ждать долго.** `ActivityRecorder.shutdown()` вызывает `asyncio.gather` по всем `_record_symbol` task'ам и не делает `task.cancel()`. Каждый task завершается только когда сработает `_stop_reason`:

| Тип activity | Когда запись останавливается |
|--------------|------------------------------|
| `listing` | Истекло окно `listing_launch` с момента `recording_started` (по умолчанию **30 мин**, `ACTIVITY_LISTING_LAUNCH_DURATION_S=1800`) |
| campaign / trade-to-earn | `end_time` activity в прошлом |
| Уже завершённый символ | Task уже не в `_tasks` — shutdown проходит сразу |

Пока запись идёт, loop'ы продолжают tick'и с интервалами текущего mode (`listing_launch` / `funding_window` — orderbook+basis **1 с**, funding **30–60 с**; `normal` — до **60/300 с**). Новые samples попадают в queue и будут дописаны на шаге 2.

**Практически:** если остановить daemon сразу после старта записи листинга, shutdown может занять до ~30 минут (остаток окна `listing_launch`), а не секунды. Для campaign — до наступления `end_time`. Hard kill (закрытие терминала / выключение ПК) — данные в RAM могут не попасть в БД; это осознанное ограничение (см. AL-012).

После завершения recorder'а `batch_writer` дописывает queue и buffers одной транзакцией (`insert_market_batch`) с retry.

**Batch writer fatal (AL-019).** Если flush в SQLite падает подряд `ACTIVITY_WRITER_MAX_CONSECUTIVE_FLUSH_FAILURES` раз (default 10), writer бросает `BatchWriterFatalError` → Telegram `batch_writer_fatal` → graceful shutdown всего daemon. Это защита от silent overflow queue при недоступной БД.

### Устойчивость (resilience)

**Exchange down (AL-017).** `ExchangeHealthTracker` считает consecutive failures per exchange (instrument refresh, announcement poll, recorder ticks). После лимита (`ACTIVITY_EXCHANGE_MAX_CONSECUTIVE_FAILURES`, default 3) биржа помечается *down* с exponential backoff до `ACTIVITY_EXCHANGE_BACKOFF_MAX_S`. Пока down:

```text
instrument refresh и announcement poll для биржи пропускаются
recorder tick'и для символов этой биржи пропускаются
WS для биржи release'ится (не держим мёртвые подписки)
```

При восстановлении — Telegram `exchange_recovered`. Ошибка одной биржи не валит остальные.

**Recorder tick errors.** Ошибка одного tick'а (REST timeout, parse и т.д.) → gap `tick_error` в `recording_log`, счётчик consecutive errors. Пустой стакан — **не** ошибка (пишутся NULL features). После `ACTIVITY_RECORDER_MAX_CONSECUTIVE_ERRORS` подряд — `_fail_recording` для символа.

**WS transport sync (AL-016).** `_sync_ws_transport()` с per-watchlist lock: при переходе в fast mode (`listing_launch`, `funding_window`, `ws_warmup`) — `ensure_ws` один раз; при возврате в `normal` — `release_ws` один раз. Переход `ws_warmup ↔ funding_window` не дёргает connect/disconnect.

**Freshness (AL-014).** WS orderbook и spot quotes старше `ACTIVITY_WS_BOOK_STALE_THRESHOLD_S` (default 3 s) не используются — tick пропускается или fallback на REST (spot). Парсеры в `exchanges/*/orderbook.py` игнорируют delta/snapshot с `ts < state.ts_exchange` (out-of-order после reconnect).

**Freshness (AL-020).** На ingest пропускаются анонсы старше `ACTIVITY_ANNOUNCEMENT_MAX_AGE_DAYS` и листинги с прошедшим `start_time` (старше `ACTIVITY_LISTING_MAX_PAST_DAYS`). Будущий листинг сохраняется в БД, но watchlist/recording стартует не раньше `start_time`. `unclassified` / `missing_end_time` / `symbol_not_detected` в Telegram для **принятых** событий не отключены.

### Источники activity

Подробные ссылки и правила опроса бирж лежат в:

```text
activity_layer/SOURCES.md
```

Сейчас реализовано:

```text
Bybit announcements REST: GET /v5/announcements/index
OKX Help Center HTML pages
MEXC announcements REST: GET /api/v3/announcements
```

### Частоты записи

`normal`:

```text
orderbook_features: 60 sec
basis_snapshots: 60 sec
funding_snapshots: 300 sec
```

`funding_window` (T-10m → T+10m):

```text
orderbook_features: 1 sec
basis_snapshots: 1 sec
funding_snapshots: 30-60 sec
```

`listing_launch` (первые 10-30 минут после листинга):

```text
orderbook_features: 1 sec
basis_snapshots: 1 sec
funding_snapshots: 60 sec
```

### Архитектура записи

```text
announcement pollers
→ classifier + instrument resolver
→ activity_watchlist
→ recorder loops
→ queue
→ RAM buffers
→ batch writer
→ activity_layer.db
```

### WebSocket hybrid (market data)

Гибрид REST + WebSocket (`activity_layer/market/`). WS держит последний стакан/котировку в RAM; в SQLite пишется **resample** по интервалу mode — не каждый push.

**Transport по mode (`recorder._resolve_transport`):**

| Mode | Orderbook / perp_mid | Spot (basis) | Funding |
|------|----------------------|--------------|---------|
| `normal` | REST, 60 s | REST | REST |
| `listing_launch`, `funding_window` | **WS**, 1 s | WS¹ / REST² | REST |
| `ws_warmup` (за 20 s до funding window) | connect WS, чтение **REST** | REST | REST |

¹ MEXC и OKX: spot bid/ask для basis — **WS** (MEXC protobuf `bookTicker`, OKX channel `tickers` на том же conn, что `books`).  
² Bybit spot — REST (`/v5/market/tickers`).

**Биржи (perp orderbook по WS):**

```text
Bybit  — wss://stream.bybit.com/v5/public/linear  (orderbook.{depth}.{symbol})
OKX    — wss://ws.okx.com:8443/ws/v5/public       (books + tickers для spot basis)
MEXC   — wss://contract.mexc.com/edge             (futures depth JSON)
MEXC   — wss://wbs-api.mexc.com/ws                  (spot bookTicker protobuf, только basis)
```

**Поведение:**

- Shared `WsPool`: одно соединение на Bybit/OKX; MEXC — shard'ы до 30 подписок на conn (futures и spot отдельно).
- Reconnect с backoff; при disconnect — gap в `recording_log` (`reason: ws_disconnect`), без REST fallback 1/s в fast mode.
- REST fallback для spot — только если WS-котировка ещё не пришла (OKX/MEXC).
- `RestProvider` — `RateLimiterRegistry` (bybit/okx/mexc spot+futures); MEXC по умолчанию **10 req/s** на bucket.
- Сырые top-N уровней стакана — `orderbook_snapshots_raw` (`source`: `rest` | `ws`); агрегаты — `orderbook_features`.

**Модули:**

```text
activity_layer/market/ws_pool.py   — подписки, _books, shutdown
activity_layer/market/ws_loop.py   — multiplex recv / stop / resubscribe
activity_layer/market/ws_bybit.py
activity_layer/market/ws_okx.py
activity_layer/market/ws_mexc.py
exchanges/                         — WS clients + message parsers
```

Funding snapshots **всегда** через REST (`/market/tickers`, `/public/funding-rate` и т.д.) — отдельно от WS pool.

### Telegram

Основные типы (MVP):

```text
unclassified_activity
recording_started
extreme_funding_detected
```

Дополнительно (resilience):

```text
exchange_down          — биржа помечена down после N ошибок подряд
exchange_recovered     — биржа снова отвечает
batch_writer_fatal     — SQLite flush failed N раз → daemon останавливается
```

### Отличие от funding-режима

```text
app.main                 -> extreme funding around funding timestamp
activity_layer.main      -> exchange campaigns / listings / trade-to-earn
extreme_funding.sqlite   -> старая research-база funding recorder
activity_layer.db        -> новая база activity layer
```

Подробный changelog первой реализации: `ACTIVITY_LAYER_CHANGELOG.md`.
