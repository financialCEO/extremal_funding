Ты — coding agent. Помоги мне построить MVP research-бота для проверки гипотезы Extreme Funding Crowd Flow.

Контекст гипотезы:
Экстремальный funding может создавать краткосрочный поток участников вокруг funding timestamp.
При отрицательном funding longs получают выплату, shorts платят. Возможный паттерн: перед funding участники покупают perp, чтобы получить выплату, цена выкупается вверх; после funding эти longs могут закрываться, и цена откатывает вниз.
При положительном funding логика зеркальная.

Важно:
Это гипотеза для сбора статистики, а не готовая торговая стратегия.
Никакого real execution.
Никаких API keys для торговли.
Никаких реальных ордеров.

Главная архитектурная идея:
Сначала делаем чистый recorder данных.
Потом делаем offline template simulator.

Recorder НЕ должен содержать торговую стратегию.
Recorder только находит funding event и записывает рынок вокруг funding timestamp.
Все торговые идеи должны накладываться позже как offline templates на уже записанные данные.

Почему так:
Нужно сначала понять форму движения вокруг funding:

* когда начинается pre-funding move
* происходит ли dump/pump в первые секунды после funding
* успевает ли движение пройти до safe window
* расширяется ли spread
* исчезает ли ликвидность
* есть ли edge после bid/ask, orderbook impact, fees, slippage и funding-risk

Ограничения по сложности:
Пиши простой, читаемый Python.
Не используй сложные конструкции, если без них можно обойтись.
Не использовать SQLAlchemy, FastAPI, Redis, Docker, Kubernetes, Celery, multiprocessing, сложные generic/type gymnastics, dependency injection frameworks.

Можно использовать:

* Python 3.11+
* sqlite3
* asyncio, потому что нужен WebSocket
* websockets или aiohttp для WebSocket
* httpx или aiohttp для REST requests
* dataclasses
* pathlib
* decimal
* datetime
* time
* json
* csv
* logging
* pandas только для offline report/analyze, если это реально упрощает анализ

Начальный scope:

1. Начать только с Bybit linear USDT perpetuals.
2. CoinGlass использовать только как scanner candidates, если API доступен.
3. Если CoinGlass API недоступен или требует ключ, сделать fallback: ручной ввод candidates через JSON/CSV файл.
4. Истина для проверки события — данные самой биржи Bybit:

   * symbol exists
   * funding rate
   * next funding timestamp
   * best bid
   * best ask
   * last price, если доступен
   * index price, если доступен
   * mark price, если доступен
   * orderbook levels
5. Не строить сложную symbol registry на первом этапе. Для MVP достаточно Bybit symbols + простая нормализация base_asset из symbol.

Чего НЕ делать в MVP:

* Не считать и не хранить basis.
* Не считать и не хранить premium.
* Не использовать basis/premium как фильтр или сигнал.
* Не считать raw_mid_return.
* Не использовать mid price для симуляции исполнения.
* Не хранить funding_rate_current в каждом market snapshot, если он не приходит бесплатно вместе с ticker.
* Не вшивать торговые стратегии в recorder.
* Не делать real trading execution.
* Не делать API key order placement.

Почему не basis:
Для MVP достаточно хранить perp bid/ask, index price и mark price.
Если позже понадобится basis, его можно вручную рассчитать из уже сохранённых raw fields.
Но в текущем MVP basis не нужен как отдельная сущность.

Database schema:

Table funding_events:
Одна строка = одно funding-событие.

Fields:

* id
* source
* exchange
* symbol
* base_asset
* quote_asset
* funding_rate_detected
* funding_rate_final
* next_funding_ts
* detected_ts
* status
* skip_reason
* raw_source_json
* raw_exchange_json

Meaning:

* funding_rate_detected = funding, который был при обнаружении события
* funding_rate_final = funding, который подтвердили ближе к funding timestamp
* next_funding_ts = центральная точка T для всех расчётов
* status = состояние события
* skip_reason = почему событие пропущено
* raw json сохранять для дебага

Funding event statuses:

* DISCOVERED
* VERIFIED_ON_EXCHANGE
* ELIGIBLE
* WAITING_FOR_CAPTURE
* CAPTURING_PRE
* FUNDING_MOMENT
* CAPTURING_POST
* RECORDED
* ANALYZED
* SKIPPED_LOW_LIQUIDITY
* SKIPPED_SYMBOL_NOT_FOUND
* SKIPPED_FUNDING_TOO_SMALL
* SKIPPED_BAD_SPREAD
* ERROR_API
* ERROR_TIME_MISMATCH

Table market_snapshots:
Одна строка = один снимок best bid/ask/ticker вокруг funding.

Fields:

* id
* event_id
* ts_local
* ts_exchange, если доступен
* seconds_to_funding
* bid
* ask
* last_price, если доступен
* mark_price, если доступен
* index_price, если доступен
* raw_ticker_json, optional

Do not store mid as required field.
If needed for display only, mid can be calculated later:
mid = (bid + ask) / 2

Do not store spread_bps as required field.
Spread can be calculated later from bid/ask:
spread = ask - bid
spread_pct = (ask - bid) / ((ask + bid) / 2)
spread_bps = spread_pct * 10000

Table orderbook_snapshots:
Одна строка = один снимок стакана вокруг funding.

Fields:

* id
* event_id
* ts_local
* ts_exchange, если доступен
* seconds_to_funding
* raw_bids_json
* raw_asks_json
* top_n_levels
* bid_depth_10bps
* ask_depth_10bps
* bid_depth_25bps
* ask_depth_25bps
* bid_depth_50bps
* ask_depth_50bps
* bid_depth_100bps
* ask_depth_100bps
* imbalance_10bps
* imbalance_25bps

Important:
raw_bids_json and raw_asks_json are important because simulator needs to walk through orderbook levels and estimate average fill price for different position sizes.
Depth and imbalance fields are diagnostic summaries.
If it is simpler, first store raw orderbook JSON, then calculate depth/imbalance later in analyzer.

bps explanation:
1 bps = 0.01%
10 bps = 0.10%
25 bps = 0.25%
50 bps = 0.50%
100 bps = 1.00%

Table template_results:
Одна строка = один результат offline template simulation для одного event.

Fields:

* id
* event_id
* template_name
* direction
* entry_offset_s
* exit_offset_s
* position_size_usd
* entry_fill_price
* exit_fill_price
* entry_impact_bps
* exit_impact_bps
* gross_executable_return
* fee_return
* slippage_buffer_return
* funding_payment_return
* net_return
* mae_return
* mfe_return
* hit_stop
* hit_take_profit
* actual_exit_reason
* actual_exit_offset_s
* funding_payment_risk
* funding_uncertainty_zone
* is_valid
* invalid_reason

Definitions:
gross_executable_return = return calculated using simulated executable entry and exit prices from bid/ask/orderbook, before fees, extra slippage buffer and funding payment adjustment.
It already includes spread and orderbook impact because entry_fill_price and exit_fill_price come from orderbook walking.

net_return = gross_executable_return - fee_return - slippage_buffer_return + funding_payment_return

Do not subtract impact twice.
Impact is already inside entry_fill_price and exit_fill_price.
entry_impact_bps and exit_impact_bps are diagnostic fields only.

Direction:

* long = +1
* short = -1

For long:

* entry_fill_price = average buy price from asks
* exit_fill_price = average sell price into bids
* gross_executable_return = exit_fill_price / entry_fill_price - 1

For short:

* entry_fill_price = average sell price into bids
* exit_fill_price = average buy price from asks
* gross_executable_return = -(exit_fill_price / entry_fill_price - 1)

MAE/MFE:
Do not calculate MAE/MFE using mid price.
Calculate MAE/MFE using executable close price at every snapshot between entry and exit.

For long:

* at each snapshot, estimate close_fill_price by selling position_size_usd into bids
* unrealized_return = close_fill_price / entry_fill_price - 1

For short:

* at each snapshot, estimate close_fill_price by buying back through asks
* unrealized_return = -(close_fill_price / entry_fill_price - 1)

Then:

* mfe_return = max(unrealized_return over snapshots between entry and exit)
* mae_return = min(unrealized_return over snapshots between entry and exit)

If stop-loss or take-profit is simulated:

* walk through snapshots in chronological order
* calculate executable unrealized_return at each snapshot
* if stop threshold is hit first, actual_exit_reason = STOP_LOSS
* if take-profit threshold is hit first, actual_exit_reason = TAKE_PROFIT
* if neither is hit, actual_exit_reason = TIME_EXIT

Funding payment uncertainty rules:

For Bybit:

* opening/closing within 5 seconds before or after funding time does not guarantee whether the position is included in the current funding cycle.
* Treat T-5s to T+5s as uncertainty zone.
* Treat exits at or before T-10s as safer for avoiding funding.
* Treat entries after T+6s as cleaner post-funding entries.

For Binance later:

* there is a 15-second deviation in actual funding fee transaction time.
* Treat T-15s to T+15s as uncertainty zone.
* Treat exits at or before T-20s as safer for avoiding funding.
* Treat entries after T+16s/T+20s as cleaner post-funding entries.

Simulation rule:
If a simulated position is open through T, or opens/closes inside the uncertainty zone, set funding_payment_risk = true.
If position is definitely held through T, apply funding payment to funding_payment_return.
If position is on the paying side, funding_payment_return is negative.
If position is on the receiving side, funding_payment_return is positive.
For clean crowd-flow analysis, also report price-only result separately from funding-adjusted result.

Data collection logic:

Phase 1 — Event discovery:

1. Load candidates from CoinGlass or manual_candidates.json.
2. For each candidate:

   * verify symbol on Bybit
   * get funding info from Bybit
   * get next funding timestamp
   * get current bid/ask/orderbook
   * calculate spread and rough depth
3. Candidate is eligible if:

   * abs(funding_rate) >= configured threshold
   * next_funding_time is within configured window
   * symbol exists on Bybit
   * spread from bid/ask is not too wide
   * orderbook depth is acceptable
4. If eligible, insert event into funding_events.
5. If not eligible, insert or log skipped event with skip_reason.

Manual candidates format:
data/manual_candidates.json

Example:
[
{
"exchange": "bybit",
"symbol": "STGUSDT",
"funding_rate_detected": -0.02,
"source": "manual"
}
]

Phase 2 — Pure recorder:
Recorder must not contain strategy logic.
Recorder only records market data around funding timestamp.

Capture frequency:

* normal pre-window: T-120s to T-10s, save 1 snapshot per second
* micro-window: T-10s to T+15s, save every 100–250 ms if possible
* normal post-window: T+15s to T+300s, save 1 snapshot per second

If 100–250 ms is too complex for the first version, implement 1 second first, but structure recorder so micro-frequency can be added later.

WebSocket requirements:

* Use Bybit public WebSocket market data.
* Subscribe to ticker/orderbook for selected symbol during capture window.
* Maintain latest ticker state and latest orderbook state.
* Save current ticker + current orderbook snapshot to SQLite according to capture frequency.
* Add reconnect logic, but keep it simple.
* If WebSocket fails, mark event as ERROR_API or record partial data with clear status.

Use REST only for:

* verification
* fallback
* server time
* initial ticker/orderbook check
* occasional sanity checks

Server time:

* Use exchange server time where possible.
* Store ts_local and ts_exchange if available.
* seconds_to_funding should be calculated relative to exchange funding timestamp.
* If exchange time is unavailable, use local time but mark this clearly.

Phase 3 — Data quality check:
Before running templates, check:

* event has enough snapshots before T and after T
* event has snapshots inside micro-window
* event has orderbook data
* event has no large timestamp gaps
* event has bid/ask data
* event has raw orderbook data
  If data quality is bad, mark template simulations as invalid or partial.

Direction normalization:
Use simple readable functions.

Function get_recipient_direction(funding_rate):

* funding_rate < 0 => +1 because longs receive funding and expected pre-move is up
* funding_rate > 0 => -1 because shorts receive funding and expected pre-move is down
* funding_rate == 0 => 0

Function get_pre_push_position_direction(funding_rate):

* funding_rate < 0 => long
* funding_rate > 0 => short

Function get_post_unwind_position_direction(funding_rate):

* funding_rate < 0 => short
* funding_rate > 0 => long

Phase 4 — Offline template simulation:
Templates are not live strategies.
Templates are offline tests applied to recorded data.

Template A — pre_push_only:
Goal: catch movement before funding in the direction of funding receivers.
Negative funding:

* long before funding
* exit before funding
  Positive funding:
* short before funding
* exit before funding

Entry offsets:

* T-120s
* T-60s
* T-30s
* T-15s
* T-10s

Exit offsets:

* safer exits: T-30s, T-20s, T-15s, T-10s
* research-only exits: T-8s, T-6s, T-5s, T-3s, T-2s, T-1s

Template B — post_unwind_only:
Goal: catch reversal after funding.
Negative funding:

* short after funding
  Positive funding:
* long after funding

Entry offsets:

* research/aggressive entries: T+1s, T+3s, T+5s
* cleaner Bybit entries: T+6s, T+10s, T+15s, T+30s

Exit offsets:

* T+10s
* T+30s
* T+60s
* T+120s
* T+300s

Template C — anticipatory_unwind:
Goal: enter reversal direction shortly before funding and hold after funding.
Negative funding:

* short before funding
  Positive funding:
* long before funding

Entry offsets:

* T-10s
* T-8s
* T-6s
* T-5s
* T-3s
* T-2s
* T-1s

Exit offsets:

* T+1s
* T+3s
* T+5s
* T+10s
* T+30s
* T+60s
* T+120s

Important:
This template has funding_payment_risk.
Run both:

1. price_only_research_result
2. funding_adjusted_result
   Also run worst-case funding assumption for positions inside uncertainty zone.

Template D1 — combo_safe:
Goal:

* enter pre-push before funding
* exit before funding outside uncertainty zone
* enter post-unwind after uncertainty zone
* exit after reversal window

This template does not intentionally hold through funding.

Template D2 — combo_aggressive:
Goal:

* enter pre-push before funding
* flip into reversal before funding or inside uncertainty zone
* hold after funding

This template has funding_payment_risk.
Run both price-only and funding-adjusted variants.
Also run worst-case funding assumption.

Position sizes:
Run all relevant templates for:

* 100 USDT
* 500 USDT
* 1000 USDT
* 2000 USDT
* 5000 USDT

Fees and slippage:
Use configurable fees and slippage buffer.
Default conservative round trip cost can be set to 0.20%.
But do not confuse:

* spread and orderbook impact are included through entry_fill_price and exit_fill_price
* fee_return is separate
* slippage_buffer_return is extra conservative buffer
* funding_payment_return is separate

Orderbook impact function:
Implement a simple function:
estimate_market_fill(side, position_size_usd, orderbook)

For buy:

* walk asks from best ask upward
* calculate average fill price
* if not enough liquidity, return invalid

For sell:

* walk bids from best bid downward
* calculate average fill price
* if not enough liquidity, return invalid

Return:

* average_fill_price
* impact_bps versus best bid/ask
* is_valid
* invalid_reason

Reports:
Create offline report after events are recorded.

Report should show:

* events_count
* valid_templates_count
* invalid_templates_count
* template_name
* position_size_usd
* win_rate
* mean_net_return
* median_net_return
* p25_net_return
* p75_net_return
* worst_trade
* best_trade
* average_entry_impact_bps
* average_exit_impact_bps
* average_fee_return
* average_slippage_buffer_return
* average_funding_payment_return
* average_mae_return
* average_mfe_return
* stop_loss_hit_rate
* take_profit_hit_rate
* funding_payment_risk_count
* uncertainty_zone_count

Also show per event:

* exchange
* symbol
* funding_rate_detected
* funding_rate_final
* next_funding_ts
* best template result
* worst template result
* whether strongest move happened before T, inside T±5s, or after T+5s
* notes about invalid/high-impact simulations

Do not report mid-based returns.
Do not report basis/premium.

Important engineering requirements:

* Add clear logging.
* Every skipped event must have skip_reason.
* Every invalid template simulation must have invalid_reason.
* Every API response that matters should be optionally saved as raw JSON.
* Config should be in one simple config.py or config.json.
* Do not hide errors silently.
* Do not overengineer.
* First make a working simple version, then improve.

Suggested file structure:

extreme_funding_research/
app/
config.py
main_scan.py
main_record.py
main_analyze.py
bybit_rest_client.py
bybit_ws_client.py
coinglass_client.py
db.py
models.py
scanner.py
recorder.py
data_quality.py
fill_model.py
template_engine.py
report.py
utils.py
data/
extreme_funding.sqlite
manual_candidates.json
reports/
report.md
README.md

Development order:

1. Create project structure.
2. Create SQLite schema.
3. Build Bybit REST client:

   * server time
   * list symbols
   * get funding info
   * get ticker
   * get orderbook
4. Build manual_candidates.json fallback.
5. Build scanner that verifies candidates on Bybit.
6. Build pure Bybit WebSocket recorder:

   * subscribe to ticker/orderbook
   * maintain latest state
   * save snapshots around T
   * no strategy logic
7. Build data quality checker.
8. Build fill model using orderbook snapshots.
9. Build offline template engine.
10. Build MAE/MFE calculation using executable close prices, not mid.
11. Build funding payment risk/adjustment logic.
12. Build report generator.
13. Add README with how to run:

* scan
* record
* analyze

Before coding each major part, briefly explain the plan.
After coding, explain:

* what changed
* how to run it
* what assumptions were made
* what is not implemented yet

Final goal:
Collect 30–50 extreme funding events and check if there is a realistic net edge after bid/ask spread, orderbook impact, fees, slippage buffer, and funding payment risk.

The first priority is not finding a perfect strategy.
The first priority is building a reliable dataset around funding timestamp, then applying templates offline.
