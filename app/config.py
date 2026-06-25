from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SUPPORTED_EXCHANGES = frozenset({"bybit", "okx", "gate"})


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


def _exchange_set_env(name: str, default: str) -> frozenset[str]:
    raw_value = os.getenv(name, default)
    exchanges = frozenset(
        item.strip().lower() for item in raw_value.split(",") if item.strip()
    )
    unknown = exchanges - SUPPORTED_EXCHANGES
    if unknown:
        raise ValueError(f"{name} contains unsupported exchanges: {sorted(unknown)}")
    if not exchanges:
        raise ValueError(f"{name} must contain at least one exchange")
    return exchanges


@dataclass(frozen=True)
class Settings:
    project_root: Path = PROJECT_ROOT
    data_dir: Path = PROJECT_ROOT / "data"
    reports_dir: Path = PROJECT_ROOT / "reports"
    db_path: Path = Path(
        os.getenv(
            "EXTREME_FUNDING_DB", PROJECT_ROOT / "data" / "extreme_funding.sqlite"
        )
    )
    manual_candidates_path: Path = PROJECT_ROOT / "data" / "manual_candidates.json"
    enabled_exchanges: frozenset[str] = _exchange_set_env(
        "ENABLED_EXCHANGES",
        "okx",  # add/remove exchanges here
    )

    bybit_rest_base_url: str = os.getenv("BYBIT_REST_BASE_URL", "https://api.bybit.com")
    bybit_ws_public_linear_url: str = os.getenv(
        "BYBIT_WS_PUBLIC_LINEAR_URL",
        "wss://stream.bybit.com/v5/public/linear",
    )
    okx_rest_base_url: str = os.getenv("OKX_REST_BASE_URL", "https://www.okx.com")
    okx_ws_public_url: str = os.getenv(
        "OKX_WS_PUBLIC_URL", "wss://ws.okx.com:8443/ws/v5/public"
    )
    okx_orderbook_channel: str = os.getenv("OKX_ORDERBOOK_CHANNEL", "books")
    gate_ws_public_usdt_url: str = os.getenv(
        "GATE_WS_PUBLIC_USDT_URL",
        "wss://fx-ws.gateio.ws/v4/ws/usdt",
    )
    gate_rest_base_url: str = os.getenv(
        "GATE_REST_BASE_URL", "https://api.gateio.ws/api/v4"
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

    bybit_safe_rps: float = _float_env("BYBIT_SAFE_RPS", 20.0)
    okx_public_safe_rps: float = _float_env("OKX_PUBLIC_SAFE_RPS", 8.0)
    okx_funding_safe_rps: float = _float_env("OKX_FUNDING_SAFE_RPS", 4.0)
    okx_max_active_recorders: int = _int_env("OKX_MAX_ACTIVE_RECORDERS", 25)
    okx_sample_interval_core_s: float = _float_env("OKX_SAMPLE_INTERVAL_CORE_S", 0.1)
    gate_ws_connect_rps: float = _float_env("GATE_WS_CONNECT_RPS", 2.0)
    gate_max_discovery_symbols_per_connection: int = _int_env(
        "GATE_MAX_DISCOVERY_SYMBOLS_PER_CONNECTION",
        50,
    )
    gate_max_active_recorders: int = _int_env("GATE_MAX_ACTIVE_RECORDERS", 50)
    gate_ws_ping_interval_s: float = _float_env("GATE_WS_PING_INTERVAL_S", 25.0)
    gate_ws_stale_timeout_s: float = _float_env("GATE_WS_STALE_TIMEOUT_S", 60.0)
    gate_ws_refresh_interval_s: float = _float_env("GATE_WS_REFRESH_INTERVAL_S", 3600.0)
    gate_funding_interval_h: int = _int_env("GATE_FUNDING_INTERVAL_H", 8)
    gate_contract_metadata_timeout_s: float = _float_env(
        "GATE_CONTRACT_METADATA_TIMEOUT_S", 3.0
    )
    gate_contract_metadata_safe_rps: float = _float_env(
        "GATE_CONTRACT_METADATA_SAFE_RPS", 5.0
    )
    gate_contract_metadata_refresh_s: float = _float_env(
        "GATE_CONTRACT_METADATA_REFRESH_S", 1800.0
    )
    gate_full_refresh_timeout_s: float = _float_env("GATE_FULL_REFRESH_TIMEOUT_S", 60.0)


settings = Settings()
