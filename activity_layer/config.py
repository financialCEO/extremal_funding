from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from activity_layer.env_file import load_env_file


PROJECT_ROOT = Path(__file__).resolve().parents[1]
_env_file_override = os.getenv("ACTIVITY_ENV_FILE", "").strip()
load_env_file(
    Path(_env_file_override) if _env_file_override else PROJECT_ROOT / ".env",
)
SUPPORTED_ACTIVITY_EXCHANGES = frozenset({"bybit", "okx", "mexc"})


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
    unknown = exchanges - SUPPORTED_ACTIVITY_EXCHANGES
    if unknown:
        raise ValueError(f"{name} contains unsupported exchanges: {sorted(unknown)}")
    if not exchanges:
        raise ValueError(f"{name} must contain at least one exchange")
    return exchanges


@dataclass(frozen=True)
class ActivitySettings:
    project_root: Path = PROJECT_ROOT
    data_dir: Path = PROJECT_ROOT / "data"
    db_path: Path = Path(
        os.getenv("ACTIVITY_LAYER_DB", PROJECT_ROOT / "data" / "activity_layer.db")
    )
    enabled_exchanges: frozenset[str] = _exchange_set_env(
        "ACTIVITY_ENABLED_EXCHANGES",
        "bybit,okx,mexc",
    )
    http_timeout_s: float = _float_env("ACTIVITY_HTTP_TIMEOUT_S", 30.0)
    daemon_loop_interval_s: float = _float_env("ACTIVITY_DAEMON_LOOP_INTERVAL_S", 5.0)
    recording_mode_sync_interval_s: float = _float_env(
        "ACTIVITY_RECORDING_MODE_SYNC_INTERVAL_S", 10.0
    )

    announcement_poll_interval_s: float = _float_env("ACTIVITY_ANNOUNCEMENT_POLL_INTERVAL_S", 3600.0)
    instrument_refresh_interval_s: float = _float_env("ACTIVITY_INSTRUMENT_REFRESH_INTERVAL_S", 300.0)
    announcement_max_age_days: float = _float_env("ACTIVITY_ANNOUNCEMENT_MAX_AGE_DAYS", 3.0)
    listing_max_past_days: float = _float_env("ACTIVITY_LISTING_MAX_PAST_DAYS", 3.0)

    flush_every_sec: float = _float_env("ACTIVITY_FLUSH_EVERY_SEC", 5.0)
    flush_max_rows: int = _int_env("ACTIVITY_FLUSH_MAX_ROWS", 1000)
    queue_maxsize: int = _int_env("ACTIVITY_QUEUE_MAXSIZE", 50_000)

    normal_orderbook_interval_s: float = _float_env("ACTIVITY_NORMAL_ORDERBOOK_INTERVAL_S", 60.0)
    normal_basis_interval_s: float = _float_env("ACTIVITY_NORMAL_BASIS_INTERVAL_S", 60.0)
    normal_funding_interval_s: float = _float_env("ACTIVITY_NORMAL_FUNDING_INTERVAL_S", 300.0)

    funding_window_orderbook_interval_s: float = _float_env(
        "ACTIVITY_FUNDING_WINDOW_ORDERBOOK_INTERVAL_S", 1.0
    )
    funding_window_basis_interval_s: float = _float_env("ACTIVITY_FUNDING_WINDOW_BASIS_INTERVAL_S", 1.0)
    funding_window_funding_interval_s: float = _float_env(
        "ACTIVITY_FUNDING_WINDOW_FUNDING_INTERVAL_S", 45.0
    )
    funding_window_before_s: float = _float_env("ACTIVITY_FUNDING_WINDOW_BEFORE_S", 600.0)
    funding_window_after_s: float = _float_env("ACTIVITY_FUNDING_WINDOW_AFTER_S", 600.0)

    listing_launch_orderbook_interval_s: float = _float_env(
        "ACTIVITY_LISTING_LAUNCH_ORDERBOOK_INTERVAL_S", 1.0
    )
    listing_launch_basis_interval_s: float = _float_env("ACTIVITY_LISTING_LAUNCH_BASIS_INTERVAL_S", 1.0)
    listing_launch_funding_interval_s: float = _float_env(
        "ACTIVITY_LISTING_LAUNCH_FUNDING_INTERVAL_S", 60.0
    )
    listing_launch_duration_s: float = _float_env("ACTIVITY_LISTING_LAUNCH_DURATION_S", 1800.0)

    extreme_funding_threshold: float = _float_env("ACTIVITY_EXTREME_FUNDING_THRESHOLD", 0.01)

    bybit_rest_base_url: str = os.getenv("BYBIT_REST_BASE_URL", "https://api.bybit.com")
    bybit_ws_public_linear_url: str = os.getenv(
        "BYBIT_WS_PUBLIC_LINEAR_URL",
        "wss://stream.bybit.com/v5/public/linear",
    )
    okx_rest_base_url: str = os.getenv("OKX_REST_BASE_URL", "https://www.okx.com")
    okx_ws_public_url: str = os.getenv(
        "OKX_WS_PUBLIC_URL",
        "wss://ws.okx.com:8443/ws/v5/public",
    )
    okx_orderbook_channel: str = os.getenv("OKX_ORDERBOOK_CHANNEL", "books")
    mexc_rest_base_url: str = os.getenv("MEXC_REST_BASE_URL", "https://api.mexc.com")
    mexc_futures_base_url: str = os.getenv("MEXC_FUTURES_BASE_URL", "https://contract.mexc.com")
    mexc_futures_ws_url: str = os.getenv(
        "MEXC_FUTURES_WS_URL",
        "wss://contract.mexc.com/edge",
    )
    mexc_spot_ws_url: str = os.getenv(
        "MEXC_SPOT_WS_URL",
        "wss://wbs-api.mexc.com/ws",
    )

    bybit_announcements_locale: str = os.getenv("BYBIT_ANNOUNCEMENTS_LOCALE", "en-US")

    telegram_bot_token: str = os.getenv("ACTIVITY_TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("ACTIVITY_TELEGRAM_CHAT_ID", "")
    telegram_proxy: str = os.getenv("ACTIVITY_TELEGRAM_PROXY", "")

    bybit_safe_rps: float = _float_env("BYBIT_SAFE_RPS", 20.0)
    okx_public_safe_rps: float = _float_env("OKX_PUBLIC_SAFE_RPS", 8.0)
    okx_funding_safe_rps: float = _float_env("OKX_FUNDING_SAFE_RPS", 4.0)
    mexc_safe_rps: float = _float_env("MEXC_SAFE_RPS", 10.0)
    mexc_futures_safe_rps: float = _float_env("MEXC_FUTURES_SAFE_RPS", 10.0)

    orderbook_raw_depth: int = _int_env("ACTIVITY_ORDERBOOK_RAW_DEPTH", 50)
    ws_compute_warn_ratio: float = _float_env("ACTIVITY_WS_COMPUTE_WARN_RATIO", 0.8)
    ws_warmup_before_s: float = _float_env("ACTIVITY_WS_WARMUP_BEFORE_S", 20.0)
    ws_reconnect_initial_s: float = _float_env("ACTIVITY_WS_RECONNECT_INITIAL_S", 3.0)
    ws_reconnect_max_s: float = _float_env("ACTIVITY_WS_RECONNECT_MAX_S", 30.0)
    ws_okx_ping_interval_s: float = _float_env("ACTIVITY_WS_OKX_PING_INTERVAL_S", 15.0)
    ws_okx_stale_timeout_s: float = _float_env("ACTIVITY_WS_OKX_STALE_TIMEOUT_S", 30.0)
    ws_book_stale_threshold_s: float = _float_env("ACTIVITY_WS_BOOK_STALE_THRESHOLD_S", 3.0)
    mexc_ws_max_subs_per_connection: int = _int_env("ACTIVITY_MEXC_WS_MAX_SUBS_PER_CONNECTION", 30)
    mexc_ws_ping_interval_s: float = _float_env("ACTIVITY_MEXC_WS_PING_INTERVAL_S", 15.0)

    exchange_max_consecutive_failures: int = _int_env("ACTIVITY_EXCHANGE_MAX_CONSECUTIVE_FAILURES", 3)
    exchange_backoff_initial_s: float = _float_env("ACTIVITY_EXCHANGE_BACKOFF_INITIAL_S", 30.0)
    exchange_backoff_max_s: float = _float_env("ACTIVITY_EXCHANGE_BACKOFF_MAX_S", 600.0)
    daemon_loop_error_backoff_initial_s: float = _float_env(
        "ACTIVITY_DAEMON_LOOP_ERROR_BACKOFF_INITIAL_S", 5.0
    )
    daemon_loop_error_backoff_max_s: float = _float_env(
        "ACTIVITY_DAEMON_LOOP_ERROR_BACKOFF_MAX_S", 60.0
    )
    recorder_max_consecutive_errors: int = _int_env("ACTIVITY_RECORDER_MAX_CONSECUTIVE_ERRORS", 10)
    writer_max_consecutive_flush_failures: int = _int_env(
        "ACTIVITY_WRITER_MAX_CONSECUTIVE_FLUSH_FAILURES", 10
    )


settings = ActivitySettings()
