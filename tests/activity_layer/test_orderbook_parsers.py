from __future__ import annotations

import unittest
from unittest.mock import patch

from exchanges.bybit.orderbook import apply_bybit_orderbook_message
from exchanges.common.orderbook_state import LiveOrderbookState
from exchanges.mexc.orderbook import apply_mexc_futures_depth_message
from exchanges.okx.orderbook import apply_okx_orderbook_message


class BybitOrderbookParserTests(unittest.TestCase):
    def test_snapshot_and_delta_merge(self) -> None:
        state = LiveOrderbookState("BTCUSDT")
        snapshot = {
            "topic": "orderbook.50.BTCUSDT",
            "type": "snapshot",
            "ts": 1000,
            "data": {
                "s": "BTCUSDT",
                "u": 10,
                "b": [["100", "2"], ["99", "3"]],
                "a": [["101", "4"], ["102", "5"]],
            },
        }
        delta = {
            "topic": "orderbook.50.BTCUSDT",
            "type": "delta",
            "ts": 1001,
            "data": {
                "s": "BTCUSDT",
                "u": 11,
                "b": [["100", "0"], ["98", "7"]],
                "a": [["101", "6"]],
            },
        }

        with patch("exchanges.bybit.orderbook.now_ms", side_effect=[2000, 2001]):
            self.assertTrue(apply_bybit_orderbook_message(state, snapshot))
            self.assertTrue(apply_bybit_orderbook_message(state, delta))

        self.assertEqual(state.levels()[0], [(99.0, 3.0), (98.0, 7.0)])
        self.assertEqual(state.levels()[1], [(101.0, 6.0), (102.0, 5.0)])
        self.assertEqual(state.ts_exchange, 1001)
        self.assertEqual(state.updated_at_ms, 2001)

    def test_message_for_other_symbol_does_not_mutate_state(self) -> None:
        state = LiveOrderbookState("BTCUSDT")
        state.bids = {"100": "1"}
        message = {
            "topic": "orderbook.50.ETHUSDT",
            "type": "snapshot",
            "ts": 1000,
            "data": {"s": "ETHUSDT", "b": [["200", "1"]], "a": [["201", "1"]]},
        }

        self.assertFalse(apply_bybit_orderbook_message(state, message))
        self.assertEqual(state.bids, {"100": "1"})

    def test_snapshot_recovers_state_after_gap_invalidation(self) -> None:
        state = LiveOrderbookState("BTCUSDT")
        state.bids = {"90": "9"}
        state.asks = {"110": "9"}
        state.is_ready = True
        state.invalidate()
        snapshot = {
            "topic": "orderbook.50.BTCUSDT",
            "type": "snapshot",
            "ts": 3000,
            "data": {"s": "BTCUSDT", "b": [["100", "1"]], "a": [["101", "2"]]},
        }

        with patch("exchanges.bybit.orderbook.now_ms", return_value=3001):
            self.assertTrue(apply_bybit_orderbook_message(state, snapshot))

        self.assertTrue(state.is_ready)
        self.assertEqual(state.levels(), ([(100.0, 1.0)], [(101.0, 2.0)]))

    def test_out_of_order_delta_is_ignored(self) -> None:
        state = LiveOrderbookState("BTCUSDT")
        state.bids = {"100": "1"}
        state.asks = {"101": "1"}
        state.is_ready = True
        state.ts_exchange = 2000
        delta = {
            "topic": "orderbook.50.BTCUSDT",
            "type": "delta",
            "ts": 1999,
            "data": {"s": "BTCUSDT", "b": [["100", "0"]], "a": [["102", "2"]]},
        }

        self.assertFalse(apply_bybit_orderbook_message(state, delta))
        self.assertEqual(state.levels(), ([(100.0, 1.0)], [(101.0, 1.0)]))


class OkxOrderbookParserTests(unittest.TestCase):
    def test_snapshot_and_update_merge(self) -> None:
        state = LiveOrderbookState("BTC-USDT-SWAP")
        snapshot = {
            "arg": {"channel": "books", "instId": "BTC-USDT-SWAP"},
            "action": "snapshot",
            "data": [
                {
                    "ts": "1000",
                    "bids": [["100", "2", "0", "1"], ["99", "3", "0", "1"]],
                    "asks": [["101", "4", "0", "1"]],
                }
            ],
        }
        update = {
            "arg": {"channel": "books", "instId": "BTC-USDT-SWAP"},
            "action": "update",
            "data": [
                {
                    "ts": "1001",
                    "bids": [["100", "0", "0", "0"], ["98", "8", "0", "1"]],
                    "asks": [["101", "5", "0", "1"], ["102", "6", "0", "1"]],
                }
            ],
        }

        with patch("exchanges.okx.orderbook.now_ms", side_effect=[2000, 2001]):
            self.assertTrue(apply_okx_orderbook_message(state, snapshot))
            self.assertTrue(apply_okx_orderbook_message(state, update))

        self.assertEqual(state.levels()[0], [(99.0, 3.0), (98.0, 8.0)])
        self.assertEqual(state.levels()[1], [(101.0, 5.0), (102.0, 6.0)])
        self.assertEqual(state.ts_exchange, 1001)

    def test_non_book_channel_is_ignored(self) -> None:
        state = LiveOrderbookState("BTC-USDT-SWAP")
        message = {
            "arg": {"channel": "tickers", "instId": "BTC-USDT-SWAP"},
            "data": [{"ts": "1000", "bids": [["100", "1"]], "asks": []}],
        }
        self.assertFalse(apply_okx_orderbook_message(state, message))
        self.assertFalse(state.is_ready)

    def test_snapshot_replaces_state_after_gap_invalidation(self) -> None:
        state = LiveOrderbookState("BTC-USDT-SWAP")
        state.bids = {"90": "9"}
        state.asks = {"110": "9"}
        state.is_ready = True
        state.invalidate()
        snapshot = {
            "arg": {"channel": "books", "instId": "BTC-USDT-SWAP"},
            "action": "snapshot",
            "data": [{"ts": "3000", "bids": [["100", "1"]], "asks": [["101", "2"]]}],
        }

        with patch("exchanges.okx.orderbook.now_ms", return_value=3001):
            self.assertTrue(apply_okx_orderbook_message(state, snapshot))

        self.assertEqual(state.levels(), ([(100.0, 1.0)], [(101.0, 2.0)]))

    def test_out_of_order_update_is_ignored(self) -> None:
        state = LiveOrderbookState("BTC-USDT-SWAP")
        state.bids = {"100": "1"}
        state.asks = {"101": "1"}
        state.is_ready = True
        state.ts_exchange = 2000
        update = {
            "arg": {"channel": "books", "instId": "BTC-USDT-SWAP"},
            "action": "update",
            "data": [{"ts": "1999", "bids": [["100", "0"]], "asks": [["102", "2"]]}],
        }

        self.assertFalse(apply_okx_orderbook_message(state, update))
        self.assertEqual(state.levels(), ([(100.0, 1.0)], [(101.0, 1.0)]))


class MexcOrderbookParserTests(unittest.TestCase):
    def test_full_depth_push_replaces_previous_snapshot(self) -> None:
        state = LiveOrderbookState("BTC_USDT")
        first = {
            "channel": "push.depth",
            "symbol": "BTC_USDT",
            "data": {
                "cts": 1000,
                "bids": [[100, 2, 3], [99, 1, 4]],
                "asks": [[101, 2, 5]],
            },
        }
        second = {
            "channel": "push.depth",
            "symbol": "BTC_USDT",
            "data": {
                "cts": 1001,
                "bids": [[98, 1, 7]],
                "asks": [[102, 1, 8]],
            },
        }

        with patch("exchanges.mexc.orderbook.now_ms", side_effect=[2000, 2001]):
            self.assertTrue(apply_mexc_futures_depth_message(state, first))
            self.assertTrue(apply_mexc_futures_depth_message(state, second))

        self.assertEqual(state.levels(), ([(98.0, 7.0)], [(102.0, 8.0)]))
        self.assertEqual(state.ts_exchange, 1001)
        self.assertEqual(state.updated_at_ms, 2001)

    def test_wrong_symbol_and_malformed_depth_are_rejected(self) -> None:
        state = LiveOrderbookState("BTC_USDT")
        wrong_symbol = {
            "channel": "push.depth",
            "symbol": "ETH_USDT",
            "data": {"bids": [[100, 1, 2]], "asks": [[101, 1, 2]]},
        }
        malformed = {"channel": "push.depth", "symbol": "BTC_USDT", "data": []}

        self.assertFalse(apply_mexc_futures_depth_message(state, wrong_symbol))
        self.assertFalse(apply_mexc_futures_depth_message(state, malformed))
        self.assertFalse(state.is_ready)

    def test_out_of_order_full_snapshot_is_ignored(self) -> None:
        state = LiveOrderbookState("BTC_USDT")
        state.bids = {"100": "1"}
        state.asks = {"101": "1"}
        state.is_ready = True
        state.ts_exchange = 2000
        message = {
            "channel": "push.depth",
            "symbol": "BTC_USDT",
            "data": {"cts": 1999, "bids": [[98, 1, 7]], "asks": [[102, 1, 8]]},
        }

        self.assertFalse(apply_mexc_futures_depth_message(state, message))
        self.assertEqual(state.levels(), ([(100.0, 1.0)], [(101.0, 1.0)]))


if __name__ == "__main__":
    unittest.main()
