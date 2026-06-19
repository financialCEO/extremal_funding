# Calculate utilities

Папка для отдельных утилит, которые работают с уже записанной SQLite-базой.

Эти скрипты не являются частью live recorder. Их можно запускать отдельно после сбора данных.

## backfill_orderbook_metrics.py

Считает диагностические метрики стакана из уже сохранённых `raw_bids_json` и `raw_asks_json` в таблице `orderbook_snapshots`.

Заполняет поля:

- `bid_depth_10bps`
- `ask_depth_10bps`
- `bid_depth_25bps`
- `ask_depth_25bps`
- `bid_depth_50bps`
- `ask_depth_50bps`
- `bid_depth_100bps`
- `ask_depth_100bps`
- `imbalance_10bps`
- `imbalance_25bps`

Запуск из корня проекта:

```powershell
python calculate/backfill_orderbook_metrics.py
```

Пробный запуск без записи:

```powershell
python calculate/backfill_orderbook_metrics.py --dry-run
```

Посчитать только один event:

```powershell
python calculate/backfill_orderbook_metrics.py --event-id 660
```
