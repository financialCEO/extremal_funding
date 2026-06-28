from __future__ import annotations

import asyncio
import unittest
from unittest.mock import ANY, MagicMock

from activity_layer.config import ActivitySettings
from activity_layer.market.ws_mexc import MexcShardPool
from activity_layer.market.ws_pool import WsPool, _Subscription
from exchanges.common.orderbook_state import LiveOrderbookState


class MexcShardPoolUnassignTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pool = MexcShardPool(
            ActivitySettings(),
            loop_name_prefix="test_mexc_futures",
            record_gaps=True,
        )

    def test_unassign_removes_symbol_from_maps(self) -> None:
        self.pool.assign("BTC_USDT")
        result = self.pool.unassign("BTC_USDT")
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.remove_shard)
        self.assertNotIn("BTC_USDT", self.pool.symbol_shard)
        self.assertIn(0, self.pool.shards)
        self.assertEqual(self.pool.shards[0].symbols, set())
        self.assertTrue(self.pool.shards[0].stop.is_set())

    def test_unassign_keeps_symbol_when_shard_still_has_subscribers(self) -> None:
        self.pool.assign("BTC_USDT")
        self.pool.assign("ETH_USDT")
        result = self.pool.unassign("BTC_USDT")
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.resubscribe)
        self.assertFalse(result.remove_shard)
        self.assertNotIn("BTC_USDT", self.pool.symbol_shard)
        self.assertIn("ETH_USDT", self.pool.symbol_shard)
        self.assertEqual(self.pool.shards[0].symbols, {"ETH_USDT"})

    def test_unassign_unknown_symbol_returns_none(self) -> None:
        self.assertIsNone(self.pool.unassign("MISSING_USDT"))


class MexcShardPoolFinalizeTests(unittest.IsolatedAsyncioTestCase):
    async def test_finalize_empty_shard_stops_task(self) -> None:
        pool = MexcShardPool(
            ActivitySettings(),
            loop_name_prefix="test_mexc_finalize",
            record_gaps=True,
        )
        pool.assign("BTC_USDT")
        shard = pool.shards[0]
        started = asyncio.Event()
        release = asyncio.Event()

        async def fake_loop() -> None:
            started.set()
            await release.wait()

        shard.task = asyncio.create_task(fake_loop())
        await started.wait()

        action = pool.unassign("BTC_USDT")
        self.assertIsNotNone(action)
        assert action is not None
        release.set()
        await pool.finalize_empty_shard(action.shard_id)

        self.assertNotIn(0, pool.shards)
        self.assertTrue(shard.task.done())


def _seed_mexc_subscription(
    pool: WsPool,
    *,
    watchlist_id: int,
    log_id: int,
    perp_symbol: str,
    spot_symbol: str,
) -> None:
    pool._subscriptions[watchlist_id] = _Subscription(
        watchlist_id=watchlist_id,
        log_id=log_id,
        exchange="mexc",
        perp_symbol=perp_symbol,
        topic=perp_symbol,
        spot_symbol=spot_symbol,
    )
    pool._symbol_refs.setdefault(("mexc", perp_symbol), set()).add(watchlist_id)
    pool._books[("mexc", perp_symbol)] = LiveOrderbookState(symbol=perp_symbol)
    pool._mexc_futures.assign(perp_symbol)
    pool._spot_symbol_refs.setdefault(("mexc", spot_symbol), set()).add(watchlist_id)
    pool._mexc_spot.assign(spot_symbol)


class WsPoolMexcReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_release_last_watchlist_unassigns_mexc_symbols(self) -> None:
        pool = WsPool(ActivitySettings(), MagicMock())
        _seed_mexc_subscription(
            pool,
            watchlist_id=1,
            log_id=100,
            perp_symbol="BTC_USDT",
            spot_symbol="BTCUSDT",
        )
        self.assertIn("BTC_USDT", pool._mexc_futures.symbol_shard)
        self.assertIn("BTCUSDT", pool._mexc_spot.symbol_shard)

        await pool.release(1)

        self.assertNotIn("BTC_USDT", pool._mexc_futures.symbol_shard)
        self.assertNotIn("BTCUSDT", pool._mexc_spot.symbol_shard)
        self.assertEqual(pool._mexc_futures.shards, {})
        self.assertEqual(pool._mexc_spot.shards, {})

    async def test_release_shared_symbol_keeps_shard_until_last_ref(self) -> None:
        pool = WsPool(ActivitySettings(), MagicMock())
        for watchlist_id in (1, 2):
            _seed_mexc_subscription(
                pool,
                watchlist_id=watchlist_id,
                log_id=100 + watchlist_id,
                perp_symbol="BTC_USDT",
                spot_symbol="BTCUSDT",
            )

        await pool.release(1)
        self.assertIn("BTC_USDT", pool._mexc_futures.symbol_shard)
        self.assertIn(0, pool._mexc_futures.shards)

        await pool.release(2)
        self.assertNotIn("BTC_USDT", pool._mexc_futures.symbol_shard)
        self.assertEqual(pool._mexc_futures.shards, {})


class WsPoolMexcGapTests(unittest.TestCase):
    def test_active_log_ids_for_symbols_filters_by_perp(self) -> None:
        pool = WsPool(ActivitySettings(), MagicMock())
        pool._subscriptions = {
            1: _Subscription(
                watchlist_id=1,
                log_id=101,
                exchange="mexc",
                perp_symbol="BTC_USDT",
                topic="BTC_USDT",
                spot_symbol="BTCUSDT",
            ),
            2: _Subscription(
                watchlist_id=2,
                log_id=202,
                exchange="mexc",
                perp_symbol="CAP_USDT",
                topic="CAP_USDT",
                spot_symbol="CAPUSDT",
            ),
        }

        log_ids = pool._active_log_ids_for_symbols("mexc", {"BTC_USDT"})
        self.assertEqual(log_ids, [101])

    def test_record_gaps_uses_provided_log_ids(self) -> None:
        db = MagicMock()
        pool = WsPool(ActivitySettings(), db)
        pool._record_gaps("mexc", 1, 2, log_ids=[101, 202])
        self.assertEqual(db.append_recording_gap.call_count, 2)
        db.append_recording_gap.assert_any_call(101, ANY)


if __name__ == "__main__":
    unittest.main()
