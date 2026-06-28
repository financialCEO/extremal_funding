from __future__ import annotations

import logging

import httpx

from activity_layer.config import ActivitySettings
from activity_layer.db import ActivityDatabase


logger = logging.getLogger(__name__)


class TelegramNotifier:
    def __init__(self, settings: ActivitySettings, db: ActivityDatabase) -> None:
        self.settings = settings
        self.db = db

    @property
    def enabled(self) -> bool:
        return bool(self.settings.telegram_bot_token and self.settings.telegram_chat_id)

    async def notify(
        self,
        *,
        notification_type: str,
        message: str,
        activity_id: int | None = None,
        activity_symbol_id: int | None = None,
        exchange: str | None = None,
    ) -> None:
        if not self.enabled:
            logger.info("Telegram disabled; %s: %s", notification_type, message)
            return
        url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
        payload = {
            "chat_id": self.settings.telegram_chat_id,
            "text": message,
            "disable_web_page_preview": False,
        }
        proxy = self.settings.telegram_proxy.strip() or None
        async with httpx.AsyncClient(
            timeout=self.settings.http_timeout_s,
            proxy=proxy,
        ) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
        self.db.insert_telegram_notification(
            activity_id=activity_id,
            activity_symbol_id=activity_symbol_id,
            exchange=exchange,
            notification_type=notification_type,
            message=message,
        )
        logger.info("Telegram notification sent: %s", notification_type)
