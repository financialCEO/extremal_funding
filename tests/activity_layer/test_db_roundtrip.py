from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import orjson

from activity_layer.db import ActivityDatabase
from activity_layer.models import (
    BasisSnapshotRow,
    FundingSnapshotRow,
    OrderbookFeatureRow,
    OrderbookSnapshotRawRow,
    ResolvedInstrument,
)


class ActivityDatabaseRoundTripTests(unittest.TestCase):
    def test_full_activity_recording_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            db = ActivityDatabase(Path(tmpdir) / "activity-roundtrip.db")
            db.init_schema()
            activity_id = db.insert_activity_event(
                exchange="bybit",
                activity_type="listing",
                rules_type="unknown",
                title="Bybit to List CAP (CAP) on Spot",
                url="https://example.com/cap",
                published_at=1_700_000_000_000,
                start_time=None,
                end_time=None,
                detected_symbols=["CAP"],
                needs_review=False,
                dedup_key="cap-listing",
                raw_type_key="new_listing",
                raw_tags_json='["listing"]',
            )
            symbol_id = db.upsert_activity_symbol(
                activity_id=activity_id,
                resolved=ResolvedInstrument(
                    exchange="bybit",
                    base_symbol="CAP",
                    spot_symbol="CAPUSDT",
                    perp_symbol="CAPUSDT",
                    has_spot=True,
                    has_perp=True,
                    status="spot_and_perp",
                    recording_enabled=True,
                ),
            )
            db.ensure_watchlist_entry(
                activity_symbol_id=symbol_id,
                exchange="bybit",
                base_symbol="CAP",
                spot_symbol="CAPUSDT",
                perp_symbol="CAPUSDT",
                activity_type="listing",
                recording_mode="listing_launch",
            )
            watchlist = db.get_active_watchlist()
            self.assertEqual(len(watchlist), 1)
            watchlist_id = int(watchlist[0]["id"])
            log_id = db.start_recording_log(
                activity_symbol_id=symbol_id,
                exchange="bybit",
                recording_status="active",
                recording_mode="listing_launch",
            )
            self.assertEqual(int(db.get_open_recording_log(symbol_id)["id"]), log_id)

            ts = 1_700_000_001_000
            db.insert_market_batch(
                [
                    OrderbookFeatureRow(
                        symbol_id,
                        ts,
                        "bybit",
                        100.0,
                        101.0,
                        100.5,
                        99.5024875622,
                        1000.0,
                        1200.0,
                        5.0,
                        6.0,
                        10.0,
                        12.0,
                    )
                ],
                [
                    OrderbookSnapshotRawRow(
                        symbol_id,
                        ts,
                        "bybit",
                        '[[100.0,2.0]]',
                        '[[101.0,3.0]]',
                        "ws",
                    )
                ],
                [FundingSnapshotRow(symbol_id, ts, "bybit", 0.0001, ts + 3_600_000)],
                [BasisSnapshotRow(symbol_id, ts, "bybit", 100.0, 100.5, 0.005, 50.0)],
            )
            db.touch_recording_log(log_id)
            db.append_recording_gap(
                log_id,
                {"from_ts": ts + 1, "to_ts": ts + 2, "reason": "test_gap"},
            )
            db.complete_recording_log(log_id)
            db.update_watchlist_status(watchlist_id, recording_status="completed")

            self.assertIsNone(db.get_open_recording_log(symbol_id))
            with db.connect() as conn:
                activity = conn.execute("SELECT * FROM activity_events WHERE id = ?", (activity_id,)).fetchone()
                symbol = conn.execute("SELECT * FROM activity_symbols WHERE id = ?", (symbol_id,)).fetchone()
                watch = conn.execute("SELECT * FROM activity_watchlist WHERE id = ?", (watchlist_id,)).fetchone()
                recording = conn.execute("SELECT * FROM recording_log WHERE id = ?", (log_id,)).fetchone()
                counts = {
                    table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                    for table in (
                        "orderbook_features",
                        "orderbook_snapshots_raw",
                        "funding_snapshots",
                        "basis_snapshots",
                    )
                }
                raw = conn.execute("SELECT * FROM orderbook_snapshots_raw").fetchone()

            self.assertEqual(orjson.loads(activity["detected_symbols_json"]), ["CAP"])
            self.assertEqual(symbol["status"], "spot_and_perp")
            self.assertEqual(watch["recording_status"], "completed")
            self.assertEqual(recording["recording_status"], "completed")
            self.assertIsNotNone(recording["ended_at"])
            self.assertEqual(recording["gap_count"], 1)
            self.assertEqual(orjson.loads(recording["gaps_json"])[0]["reason"], "test_gap")
            self.assertEqual(counts, {table: 1 for table in counts})
            self.assertEqual(orjson.loads(raw["raw_bids_json"]), [[100.0, 2.0]])
            self.assertEqual(raw["source"], "ws")


if __name__ == "__main__":
    unittest.main()
