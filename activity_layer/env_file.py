from __future__ import annotations

import logging
import os
from pathlib import Path


logger = logging.getLogger(__name__)


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def load_env_file(path: Path, *, override: bool = False) -> None:
    """Load KEY=VALUE pairs from a dotenv-style file into os.environ."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            logger.warning("Skipping invalid env line in %s: %s", path, raw_line)
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = _strip_quotes(value.strip())
        if override:
            os.environ[key] = value
        else:
            os.environ.setdefault(key, value)
    logger.debug("Loaded env file: %s", path)
