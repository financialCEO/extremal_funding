from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _float_env(name: str, default: float) -> float:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    return float(raw_value)


def _int_env(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    return int(raw_value)


@dataclass(frozen=True)
class Settings:
    project_root: Path = PROJECT_ROOT
    data_dir: Path = PROJECT_ROOT / "data"
    reports_dir: Path = PROJECT_ROOT / "reports"
    db_path: Path = Path(os.getenv("EXTREME_FUNDING_DB", PROJECT_ROOT / "data" / "extreme_funding.sqlite"))
    manual_candidates_path: Path = PROJECT_ROOT / "data" / "manual_candidates.json"

    bybit_rest_base_url: str = os.getenv("BYBIT_REST_BASE_URL", "https://api.bybit.com")
    bybit_ws_public_linear_url: str = os.getenv(
        "BYBIT_WS_PUBLIC_LINEAR_URL",
        "wss://stream.bybit.com/v5/public/linear",
    )

    funding_enter_threshold: float = _float_env("FUNDING_ENTER_THRESHOLD", 0.002)
    funding_exit_threshold: float = _float_env("FUNDING_EXIT_THRESHOLD", 0.001)

    capture_pre_window_s: float = _float_env("CAPTURE_PRE_WINDOW_S", 300.0)
    capture_core_start_s: float = _float_env("CAPTURE_CORE_START_S", -10.0)
    capture_core_end_s: float = _float_env("CAPTURE_CORE_END_S", 15.0)
    capture_post_fast_end_s: float = _float_env("CAPTURE_POST_FAST_END_S", 60.0)
    capture_post_window_s: float = _float_env("CAPTURE_POST_WINDOW_S", 300.0)

    sample_interval_early_s: float = _float_env("SAMPLE_INTERVAL_EARLY_S", 1.0)
    sample_interval_pre_s: float = _float_env("SAMPLE_INTERVAL_PRE_S", 1.0 / 3.0)
    sample_interval_core_s: float = _float_env("SAMPLE_INTERVAL_CORE_S", 0.05)
    sample_interval_post_fast_s: float = _float_env("SAMPLE_INTERVAL_POST_FAST_S", 0.1)
    sample_interval_post_s: float = _float_env("SAMPLE_INTERVAL_POST_S", 1.0)

    orderbook_depth: int = _int_env("ORDERBOOK_DEPTH", 50)
    queue_maxsize: int = _int_env("QUEUE_MAXSIZE", 100_000)
    db_batch_size: int = _int_env("DB_BATCH_SIZE", 200)
    db_flush_interval_s: float = _float_env("DB_FLUSH_INTERVAL_S", 0.25)

    scan_rescan_min_interval_s: float = _float_env("SCAN_RESCAN_MIN_INTERVAL_S", 300.0)
    scan_hourly_minute: int = _int_env("SCAN_HOURLY_MINUTE", 30)
    daemon_loop_interval_s: float = _float_env("DAEMON_LOOP_INTERVAL_S", 5.0)
    http_timeout_s: float = _float_env("HTTP_TIMEOUT_S", 10.0)


settings = Settings()
