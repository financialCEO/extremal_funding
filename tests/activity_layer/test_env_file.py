from __future__ import annotations

import os
from pathlib import Path

from activity_layer.env_file import load_env_file


def test_load_env_file_sets_missing_keys(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join(
            [
                "# comment",
                "ACTIVITY_TELEGRAM_BOT_TOKEN=from-file",
                'ACTIVITY_TELEGRAM_CHAT_ID="12345"',
                "export ACTIVITY_TELEGRAM_PROXY=http://127.0.0.1:8080",
            ]
        ),
        encoding="utf-8",
    )
    os.environ.pop("ACTIVITY_TELEGRAM_BOT_TOKEN", None)
    os.environ.pop("ACTIVITY_TELEGRAM_CHAT_ID", None)
    os.environ.pop("ACTIVITY_TELEGRAM_PROXY", None)

    load_env_file(env_path)

    assert os.environ["ACTIVITY_TELEGRAM_BOT_TOKEN"] == "from-file"
    assert os.environ["ACTIVITY_TELEGRAM_CHAT_ID"] == "12345"
    assert os.environ["ACTIVITY_TELEGRAM_PROXY"] == "http://127.0.0.1:8080"


def test_load_env_file_does_not_override_existing(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("ACTIVITY_TELEGRAM_BOT_TOKEN=from-file\n", encoding="utf-8")
    os.environ["ACTIVITY_TELEGRAM_BOT_TOKEN"] = "from-shell"

    load_env_file(env_path)

    assert os.environ["ACTIVITY_TELEGRAM_BOT_TOKEN"] == "from-shell"


def test_load_env_file_missing_path_is_noop(tmp_path: Path) -> None:
    load_env_file(tmp_path / "missing.env")
