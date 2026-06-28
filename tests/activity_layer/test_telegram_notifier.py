from __future__ import annotations

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

from activity_layer.config import ActivitySettings
from activity_layer.telegram_notifier import TelegramNotifier


def test_notify_uses_proxy_when_configured() -> None:
    settings = replace(
        ActivitySettings(),
        telegram_bot_token="token",
        telegram_chat_id="123",
        telegram_proxy="socks5://127.0.0.1:1080",
    )
    notifier = TelegramNotifier(settings, db=MagicMock())
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    async def run() -> None:
        with patch("activity_layer.telegram_notifier.httpx.AsyncClient", return_value=mock_client) as client_cls:
            await notifier.notify(notification_type="test", message="hello")
        client_cls.assert_called_once_with(
            timeout=settings.http_timeout_s,
            proxy="socks5://127.0.0.1:1080",
        )

    asyncio.run(run())


def test_notify_without_proxy() -> None:
    settings = replace(
        ActivitySettings(),
        telegram_bot_token="token",
        telegram_chat_id="123",
        telegram_proxy="",
    )
    notifier = TelegramNotifier(settings, db=MagicMock())
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    async def run() -> None:
        with patch("activity_layer.telegram_notifier.httpx.AsyncClient", return_value=mock_client) as client_cls:
            await notifier.notify(notification_type="test", message="hello")
        client_cls.assert_called_once_with(
            timeout=settings.http_timeout_s,
            proxy=None,
        )

    asyncio.run(run())
