# Расчет данных и стратегий

Папка содержит офлайн-расчеты по уже записанной SQLite-базе. Эти скрипты не участвуют в live-сборе данных и не мешают WebSocket-рекордерам.

## Одна команда для полного расчета

Для конкретного события:

```powershell
python -m calculate.run_calculations --event-id 47
```

Команда последовательно:

1. досчитывает отсутствующие метрики стакана;
2. рассчитывает все стратегии из `templates.md`;
3. записывает результаты в `template_results`;
4. пересобирает HTML-отчет события.

Уже готовые метрики и полностью рассчитанные события пропускаются. Для принудительного повторного backtest используется `--force-backtest`, а для запуска без HTML-отчета — `--no-report`.

Без `--event-id` обрабатываются все события со статусом `RECORDED`:

```powershell
python -m calculate.run_calculations
```

При массовом запуске HTML для каждого события автоматически не строится.

## Файлы

### `backfill_orderbook_metrics.py`

Читает сохраненные `raw_bids_json` и `raw_asks_json` из `orderbook_snapshots` и заполняет depth/imbalance-поля. Обрабатывает только строки, где метрики еще отсутствуют.

Отдельный запуск:

```powershell
python -m calculate.backfill_orderbook_metrics --event-id 47
python -m calculate.backfill_orderbook_metrics --dry-run --limit 5
```

### `backtest_templates.py`

Исполняет пять стратегий из `templates.md` на исторических стаканах. Цена сделки считается как VWAP по доступным уровням стакана; учитываются funding, taker-комиссии, стопы и недостаточная глубина.

Результат каждой комбинации `event + strategy + position size + parameters` сохраняется отдельной строкой в `template_results`. `params_json` хранит параметры, `params_hash` защищает от дублей, `engine_version` позволяет пересчитать результаты после изменения логики движка.

### `run_calculations.py`

Оркестратор двух расчетов выше. Это основной файл, который следует запускать в обычной работе.

## Как читать `template_results`

- `gross_return` — ценовой результат вместе с funding, до комиссий;
- `funding_income` — отдельно выделенная часть результата от funding;
- `fees` — сумма taker-комиссий;
- `net_return` — итог после комиссий;
- `stopped` и `stop_phase` — сработал ли стоп и на какой фазе;
- `is_valid = 0` — комбинацию нельзя честно рассчитать, например, не хватило глубины или снимка на нужном времени;
- `invalid_reason` — конкретная причина;
- `price_entry`, `price_reverse`, `price_exit` — VWAP фактических операций по сохраненному стакану.
