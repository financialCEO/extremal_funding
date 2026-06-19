Ты — coding agent. Нужно добавить в проект модуль визуального анализа funding events.

Контекст проекта:
У меня есть research-бот для проверки гипотезы Extreme Funding Crowd Flow.
Recorder уже собирает данные вокруг funding timestamp:

* funding_events
* market_snapshots
* orderbook_snapshots
* template_results, если уже есть

Главная задача:
Сделать красивые, информативные, интерактивные графики для анализа одного funding event.
Графики должны помогать глазами понять:

* был ли pre-funding push
* был ли post-funding unwind
* где именно произошло движение
* расширялся ли spread
* высыхала ли ликвидность
* какой был orderbook impact
* какие template windows давали лучший/худший результат

Важно:
Не делать “сырые закорючки”.
Графики должны быть визуально приятными, читаемыми и пригодными для анализа.
Использовать тёмную тему, аккуратные подписи, hover tooltips и вертикальную линию funding timestamp T=0.

Библиотеки:
Использовать:

* pandas для загрузки/обработки данных
* plotly для интерактивных графиков
* plotly.graph_objects для сложных графиков и heatmap
* plotly.express можно использовать для простых случаев
  Опционально:
* kaleido для PNG export
* jinja2 для общего HTML report, только если это не усложнит проект

Не использовать:

* seaborn
* сложные dashboard frameworks
* Dash / Streamlit на первом этапе
* frontend/react
* matplotlib для основной версии, если plotly справляется лучше

Файлы:
Добавить модуль:
app/visual_report.py

Можно добавить:
app/plot_utils.py

Выход:
reports/events/<event_id>_<symbol>_visual_report.html

Если проще:
Сначала можно сохранять каждый график отдельным HTML:
reports/events/<event_id>_<symbol>*01_price.html
reports/events/<event_id>*<symbol>_02_bid_ask.html
...
Но предпочтительно сделать один общий HTML report по event.

Общий стиль графиков:

* dark theme
* plotly template: "plotly_dark"
* width примерно 1200–1400 px
* height примерно 500–700 px
* x-axis = seconds_to_funding
* добавить вертикальную линию x=0 с подписью "Funding T=0"
* добавить shaded uncertainty zone для Bybit: x from -5 to +5 seconds
* добавить подпись "Bybit uncertainty zone T-5s..T+5s"
* hovermode = "x unified" для line charts
* легенда должна быть читаемой
* оси должны иметь понятные названия
* графики должны иметь заголовок с symbol, exchange, funding_rate_final, funding timestamp

Нужно сделать 6 графиков.

==================================================
GRAPH 1 — Price movement around funding
=======================================

Цель:
Показать форму движения цены вокруг funding:

* был ли выкуп/продавливание до T
* был ли откат после T
* где был пик/дно
* случилось ли основное движение в T±5s

Данные:
market_snapshots:

* seconds_to_funding
* bid
* ask
* last_price, если есть
* mark_price, если есть
* index_price, если есть

Что рисовать:
Line chart.

X:
seconds_to_funding

Y:
price

Линии:

* bid
* ask
* last_price, если есть
* mark_price, если есть
* index_price, если есть

Важно:

* bid и ask показывать как две линии
* last_price можно сделать более тонкой линией
* mark/index можно сделать пунктиром, если удобно
* добавить vertical line at T=0
* добавить shaded Bybit uncertainty zone T-5..T+5

Интерпретация:
Этот график должен показывать “фильм цены” вокруг funding.

==================================================
GRAPH 2 — Normalized directional move
=====================================

Цель:
Показать движение в сторону получателей funding в единой логике для positive и negative funding.

Формула:
recipient_direction:

* if funding_rate_final < 0: +1
* if funding_rate_final > 0: -1

Для визуала можно использовать executable reference price:

* для простого визуала использовать bid/ask midpoint, рассчитанный только для отображения:
  display_mid = (bid + ask) / 2
* это НЕ используется для PnL, только для визуализации формы движения

normalized_move_pct:
recipient_direction * (display_mid / display_mid_at_start - 1) * 100

Где display_mid_at_start — первый snapshot в выбранном окне event.

Line chart.

X:
seconds_to_funding

Y:
normalized_move_pct

Интерпретация:

* линия растёт до T => цена идёт в сторону funding receivers
* линия падает после T => возможный unwind/reversal

Важно:
Подписать на графике:
"Positive = move toward funding receivers"

==================================================
GRAPH 3 — Spread around funding
===============================

Цель:
Показать, насколько грязным было исполнение вокруг funding.

Данные:
market_snapshots:

* bid
* ask

Расчёты:
display_mid = (bid + ask) / 2
spread_bps = (ask - bid) / display_mid * 10000

Line chart.

X:
seconds_to_funding

Y:
spread_bps

Интерпретация:

* низкий spread => исполнение потенциально нормальное
* spike spread около T => движение может быть неторгуемым
* если spread резко вырос в T±5s, это важный риск

Добавить:

* horizontal reference lines, если удобно:
  10 bps
  25 bps
  50 bps
  100 bps
  Но не перегружать.

==================================================
GRAPH 4 — Orderbook depth around funding
========================================

Цель:
Показать, высыхала ли ликвидность в стакане вокруг funding.

Важно:
Depth — это НЕ traded volume.
Depth — это resting liquidity в стакане рядом с ценой.

Данные:
orderbook_snapshots:

* seconds_to_funding
* bid_depth_10bps
* ask_depth_10bps
* bid_depth_25bps
* ask_depth_25bps
* bid_depth_50bps
* ask_depth_50bps
* bid_depth_100bps
* ask_depth_100bps

Основной график:
Line chart.

X:
seconds_to_funding

Y:
depth_usdt

Линии основной версии:

* bid_depth_10bps
* ask_depth_10bps
* bid_depth_25bps
* ask_depth_25bps

Опционально:
Сделать toggle/legend для 50bps и 100bps, но не перегружать.

Интерпретация:

* высокая линия => рядом с ценой есть ликвидность
* провал линии около T => стакан высох
* bid_depth важен для sell / short / close long
* ask_depth важен для buy / long / close short

Важно:
График должен быть line chart, НЕ bar chart.
Не делать гистограмму.
Нужно показать изменение ликвидности по времени.

==================================================
GRAPH 5 — Market impact by position size
========================================

Цель:
Показать, насколько плохо нас исполнят при разных размерах позиции.

Данные:
orderbook_snapshots:

* raw_bids_json
* raw_asks_json
* seconds_to_funding

Нужно использовать fill model:
estimate_market_fill(side, position_size_usd, orderbook)

Для каждого snapshot рассчитать:

* buy_impact_bps для размеров 100, 500, 1000, 2000, 5000 USDT
* sell_impact_bps для размеров 100, 500, 1000, 2000, 5000 USDT

Сделать минимум два графика:
5A — Buy impact
5B — Sell impact

Если нужно строго 6 общих графиков, можно объединить:

* один chart с dropdown/toggle или
* два подграфика в одном HTML section

Line chart.

X:
seconds_to_funding

Y:
impact_bps

Линии:

* 100 USDT
* 500 USDT
* 1000 USDT
* 2000 USDT
* 5000 USDT

Интерпретация:

* impact около 0 => размер почти не двигает цену
* impact растёт => исполнение становится хуже
* spike около T => в зоне funding стакан стал опасным

Важно:
Если orderbook не хватает для размера, ставить NaN или помечать invalid, чтобы график не врал.

==================================================
GRAPH 6 — Template PnL heatmap
==============================

Цель:
Показать, какие entry/exit windows дали лучший net result.

Данные:
template_results:

* event_id
* template_name
* entry_offset_s
* exit_offset_s
* position_size_usd
* net_return
* funding_payment_risk
* funding_uncertainty_zone
* is_valid

Сделать heatmap для выбранного:

* template_name
* position_size_usd

По умолчанию:

* template A pre_push_only, position_size_usd = 1000
  Если нет таких данных, выбрать первый доступный template/size.

Heatmap:
X:
exit_offset_s

Y:
entry_offset_s

Color:
net_return_pct = net_return * 100

Цветовая логика:

* положительное = зелёное
* отрицательное = красное
* около нуля = тёмное/нейтральное
* использовать спокойную тёмную цветовую палитру
* не делать кислотные цвета
* центр color scale = 0

Hover:
Показывать:

* entry_offset_s
* exit_offset_s
* net_return %
* funding_payment_risk
* funding_uncertainty_zone
* is_valid
* invalid_reason, если есть

Важно:
Если simulation invalid, отображать как пустую/серую клетку или отдельную отметку.
Если funding risk true, добавить визуальную пометку в hover или annotation.

Интерпретация:
Heatmap должна быстро показывать:

* какие окна входа/выхода работали
* где edge пропадает
* где результат только внутри опасной funding-zone
* какие клетки invalid из-за нехватки ликвидности

==================================================
Report layout
=============

Сделать HTML report по одному event:

Вверху:

* symbol
* exchange
* event_id
* funding_rate_detected
* funding_rate_final
* funding timestamp
* snapshot count
* orderbook snapshot count
* data quality status

Потом секции:

1. Price movement around funding
2. Normalized directional move
3. Spread around funding
4. Orderbook depth around funding
5. Market impact by position size
6. Template PnL heatmap

В каждой секции:

* график
* короткая текстовая интерпретация 2–4 строки, сгенерированная простыми правилами

Примеры rule-based интерпретаций:

* "Spread spiked inside T±5s uncertainty zone."
* "Bid depth dropped sharply before funding."
* "Most of the directional move happened before T."
* "Post-funding move happened mostly inside the uncertainty zone."
* "1000 USDT impact stayed low, but 5000 USDT impact became high near T."

Не использовать LLM для интерпретаций внутри кода.
Только deterministic rule-based comments.

==================================================
CLI
===

Добавить команду:

python app/visual_report.py --event-id 123

Опционально:

python app/visual_report.py --event-id 123 --template A_pre_push_only --size 1000

Опционально:

python app/visual_report.py --symbol STGUSDT

Но обязательный MVP:
--event-id

==================================================
Data handling
=============

Загружать данные из SQLite:
data/extreme_funding.sqlite

Нужно аккуратно обработать случаи:

* нет market_snapshots
* нет orderbook_snapshots
* нет template_results
* нет index/mark/last
* пустые raw_bids_json/raw_asks_json
* недостаточно snapshots в micro-window

Если данных нет:

* не падать
* показать предупреждение в report
* пропустить соответствующий график или сделать placeholder section

==================================================
Visual quality requirements
===========================

Графики должны быть красивыми и читаемыми:

* dark theme
* аккуратные линии
* readable hover
* не перегружать 20 линиями сразу
* названия осей понятные
* вертикальная линия T=0 обязательна
* uncertainty zone T-5..T+5 обязательна для Bybit
* report должен открываться в браузере без дополнительных действий
* HTML должен сохраняться в reports/events/

Не делай “просто чтобы работало”.
Сделай так, чтобы это реально можно было глазами анализировать.

==================================================
Development order
=================

1. Добавь зависимости pandas и plotly.
2. Создай app/visual_report.py.
3. Сделай загрузку event + snapshots из SQLite.
4. Сделай helper для добавления vertical T=0 и uncertainty zone.
5. Сделай Graph 1 price movement.
6. Сделай Graph 3 spread.
7. Сделай Graph 4 depth.
8. Сделай Graph 5 impact by size.
9. Сделай Graph 6 heatmap, если template_results есть.
10. Сделай Graph 2 normalized directional move.
11. Собери всё в один HTML report.
12. Добавь README-инструкцию, как запустить.

Перед изменениями:
Кратко объясни план.

После изменений:
Напиши:

* какие файлы изменил
* какие графики добавил
* какие команды запускать
* какие данные нужны
* какие ограничения остались
