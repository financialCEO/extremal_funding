MEXC Activity Layer источники:

1. Activity / announcements
- Использовать GET /api/v3/announcements.
- Поля: title, postTime, url, language.
- postTime приходит как Unix timestamp в миллисекундах.
- Лимит: 5 requests / 2 seconds.
- По умолчанию опрашивать раз в 30–60 секунд.
- Режим 10 секунд разрешить только как aggressive/live listing mode.

2. Spot instruments
- Использовать GET /api/v3/exchangeInfo.
- Нужные поля: symbol, status, baseAsset, quoteAsset, isSpotTradingAllowed, firstOpenTime.
- Weight(IP): 25.
- Использовать для проверки, существует ли spot-пара.
- Не дёргать слишком часто; базовый интервал 1–5 минут нормальный, можно 5–15 минут в спокойном режиме.

3. Futures/perp instruments
- Использовать futures contract detail.
- Нужные поля: symbol, baseCoin, quoteCoin, futureType, state, isNew, apiAllowed, openingTime, showBeforeOpen.
- Лимит: 10 times / 2 seconds.
- Использовать для проверки, есть ли perp/swap и открыт ли он.

4. Futures/perp funding
- Использовать GET /api/v1/contract/funding_rate/{symbol}.
- Нужные поля: symbol, fundingRate, nextSettleTime, timestamp.
- Лимит: 20 times / 2 seconds.
- idxPrice и fairPrice в funding table не писать.

5. Futures/perp orderbook
- Использовать futures WebSocket channel sub.depth.
- Обновления приходят каждые 200 ms.
- В ответе есть asks, bids, version, cts, ts.
- В базу писать не каждый push, а snapshot по локальному интервалу:
  normal mode: 60 sec
  funding_window/listing_launch: 1 sec

6. Spot orderbook для basis
- Использовать spot partial book depth stream.
- Максимум 30 subscriptions на одно spot WS connection.
- Spot стакан в DB не писать.
- Держать последний spot best bid/ask в памяти.
- Использовать только для расчёта spot_mid и basis.

7. Spot WebSocket
- Одно spot WS connection поддерживает максимум 30 subscriptions.
- Соединение живёт максимум 24 часа.
- Если нет валидной подписки — сервер отключает через 30 секунд.
- Если подписка успешна, но нет data flow — отключение через минуту.
- Нужно обрабатывать ping/reconnect.

8. Futures WebSocket
- Использовать отдельное соединение для futures/perp.
- Точный лимит subscriptions/connections для futures WS нужно либо найти в docs, либо проверить probe-тестом.
- До подтверждения лимитов использовать консервативный config:
  max_symbols_per_connection: 20–30
  separate spot/perp connections
  reconnect/backoff

---

OKX Activity Layer источники:

1. Instruments / listings status
- Использовать GET /api/v5/public/instruments.
- Нужен для проверки, есть ли spot и swap/futures инструмент.
- Для новых инструментов смотреть статус/время листинга, если поле доступно.
- Дополнительно можно использовать websocket instruments channel, если нужно ловить обновления инструментов.

2. OKX orderbook для perp/swap
- Использовать WS public order book channel.
- Для MVP достаточно `books` или `books5`.
- `books`: 400 уровней, initial snapshot + incremental updates примерно каждые 100 ms.
- `books5`: 5 уровней snapshot, примерно каждые 100 ms.
- Для расчёта depth/impact лучше `books`, если доступно и стабильно.
- В DB писать не каждый push, а snapshot по локальному интервалу:
  normal mode: 60 sec
  funding_window/listing_launch: 1 sec.

3. OKX spot price для basis
- Для basis нужен spot_mid.
- Можно брать spot orderbook/ticker по spot instrument.
- Spot стакан в DB не писать.
- Держать последний spot best bid/ask в памяти и использовать только для расчёта basis.

4. OKX funding
- Можно использовать public funding-rate channel или REST funding endpoint.
- Нужные поля: instId, fundingRate, nextFundingTime/fundingTime, ts.
- Для funding table писать только funding_rate и next_funding_time.
- OKX также может отдавать premium в funding-rate payload, но premium — это отдельный показатель, не заменять им spot/perp basis без отдельного решения.

5. OKX WebSocket limits
- Connection limit: 3 requests/sec based on IP.
- Subscribe/unsubscribe/login requests: 480 per hour per connection.
- Если нет сообщений дольше 30 sec, нужно ping/pong и reconnect logic.
- Для orderbook лучше распределять много symbols по нескольким соединениям, если канал/лимит этого требует.

---

Bybit Activity Layer источники:

1. Instruments
- Использовать GET /v5/market/instruments-info.
- Для spot: category=spot.
- Для USDT perpetual: category=linear.
- Нужные поля: symbol, status, baseCoin, quoteCoin, launchTime, contractType, fundingInterval, isPreListing/preListingInfo.
- Использовать для проверки, есть ли spot и perp, и открыт ли инструмент.

2. Perp orderbook
- Использовать public WebSocket orderbook stream.
- Topic: orderbook.{depth}.{symbol}.
- Для MVP использовать depth 50 или 200.
- Linear/Inverse frequencies:
  level 1: 10 ms
  level 50: 20 ms
  level 200: 100 ms
  level 1000: 200 ms
- В DB писать не каждый push, а snapshot по локальному интервалу:
  normal mode: 60 sec
  funding_window/listing_launch: 1 sec.

3. Spot price для basis
- Можно использовать spot ticker или spot orderbook stream.
- Spot ticker даёт bid/ask/last.
- Spot стакан в DB не писать.
- Держать последний spot best bid/ask в памяти и использовать только для spot_mid.

4. Bybit ticker / basis / funding
- REST GET /v5/market/tickers покрывает spot и linear/inverse.
- Для linear/inverse response есть:
  fundingRate
  nextFundingTime
  basisRate
  basis
  bid1Price
  ask1Price
- WS ticker тоже отдаёт fundingRate, nextFundingTime, bid1/ask1, mark/index и basisRate для futures.
- Если `basis` / `basisRate` реально приходит и не пустой — можно использовать как direct basis в `basis_snapshots`.
- Если `basis` / `basisRate` пустой или неприменим для конкретного perp — считать basis самому:
  basis = perp_mid / spot_mid - 1.

5. Bybit funding
- Можно брать из ticker для текущего fundingRate и nextFundingTime.
- Funding history endpoint нужен только для истории/backfill, не для live MVP.

6. Bybit WebSocket notes
- Orderbook stream приходит как snapshot/delta.
- Нужно правильно применять delta:
  size=0 → удалить уровень
  новый price → добавить
  существующий price → обновить
- Если приходит новый snapshot, локальный стакан перезаписать.

---

# Event / announcements источники для Activity Layer

## Bybit announcements

Документация:

```text
https://bybit-exchange.github.io/docs/v5/announcement
```

Endpoint:

```text
GET /v5/announcements/index
```

Полный URL:

```text
https://api.bybit.com/v5/announcements/index
```

Использование:

```text
Основной источник Bybit activity/listing/campaign events.
HTML announcements.bybit.com не парсить в MVP, если API работает.
```

Параметры:

```text
locale — обязательный, например en-US
type — необязательный фильтр типа анонса
tag — необязательный фильтр тега
page — номер страницы
limit — размер страницы, default 20
```

Нужные поля из ответа:

```text
title
description
type.title
type.key
tags
url
dateTimestamp
startDateTimestamp
endDateTimestamp
publishTime
```

Правила:

```text
1. Использовать url + publishTime или url + title как dedup key.
2. Сохранять type.key и tags как raw поля/JSON, даже если классификатор пока их не использует.
3. Если type.key = latest_activities, startDateTimestamp/endDateTimestamp могут быть полезны как start_time/end_time.
4. Если start/end пустые или не подходят — start_time/end_time оставить NULL и потом пытаться извлечь из текста article body.
5. Опрос по умолчанию: 30–60 секунд.
6. Агрессивный режим 10 секунд включать только вручную.
```

## OKX announcements / listings

У OKX в MVP считать, что официального public announcements REST endpoint нет. Для Activity Layer использовать HTML-страницы Help Center.

Главные страницы:

```text
https://www.okx.com/help/section/announcements-latest-announcements
https://www.okx.com/help/section/announcements-new-listings
https://www.okx.com/help/category/announcements
https://www.okx.com/help/category/listings
https://www.okx.com/help
```

Дополнительный источник, если получится нормально парсить:

```text
https://www.okx.com/campaign-center/campaigns
```

Правила для OKX:

```text
1. Сначала парсить latest announcements и new listings.
2. Из list page доставать article title, article URL, published_at, category/source page.
3. Потом открывать article URL и извлекать body text.
4. Классифицировать activity по title + body text.
5. Dedup key: article URL. Если URL нестабилен, fallback: title + published_at.
6. Campaign center считать optional/fallback, потому что страница может быть динамической или требовать сессию.
7. Если HTML пустой/сломался/структура изменилась — не падать, а писать warning в лог и продолжать остальные источники.
8. Опрос OKX Help pages: 60–120 секунд, не чаще в MVP.
```

Что искать в OKX title/body:

```text
spot trade-to-earn
trade and share
spot trading competition
will launch ... for spot trading
to list ... perpetual futures
to list ... expiry perps
launchpool / jumpstart / earn / staking
snapshot / hold / balance
```

Важно:

```text
OKX article может быть не только spot listing. Там могут быть:
- spot listing
- trade-to-earn campaign
- perpetual futures listing
- expiry perps / X-Perp
- equity perps
- API/trading updates

Для Activity Layer сохранять все релевантные activity/articles, но market recording запускать только если instrument resolver подтвердил spot + perp/swap.
```
