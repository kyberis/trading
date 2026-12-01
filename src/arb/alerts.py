"""Telegram alerts (optional). Falls back to logging when not configured."""

from __future__ import annotations

import logging

import httpx

from arb.config import Settings

log = logging.getLogger(__name__)


def notify(settings: Settings, text: str) -> None:
    log.info("ALERT: %s", text)
    if not (settings.telegram_token and settings.telegram_chat_id):
        return
    try:
        httpx.post(
            f"https://api.telegram.org/bot{settings.telegram_token}/sendMessage",
            json={"chat_id": settings.telegram_chat_id, "text": f"[arb] {text}"},
            timeout=10,
        )
    except httpx.HTTPError as e:  # alerts must never crash the bot
        log.warning("telegram failed: %s", e)
