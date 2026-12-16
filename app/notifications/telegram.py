"""Adapter Telegram (Bot API)."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from app.core.runtime_config import get_config
from app.notifications.base import NotificationProvider

logger = logging.getLogger(__name__)

_last_telegram_send: float = 0.0


class TelegramProvider(NotificationProvider):
    name = "telegram"

    def __init__(self, bot_token: str | None = None, chat_id: str | None = None):
        s = get_config()
        self.enabled = s.telegram_enabled
        self.throttle = s.telegram_throttle_seconds
        self.bot_token = bot_token or s.telegram_bot_token
        self.chat_id = chat_id or s.telegram_chat_id

    def is_enabled(self) -> bool:
        return bool(self.enabled and self.bot_token and self.chat_id)

    def send(self, payload: dict[str, Any]) -> bool:
        if not self.is_enabled():
            logger.info("Telegram desativado ou sem token/chat")
            return False

        global _last_telegram_send
        throttle = self.throttle
        now = time.time()
        elapsed = now - _last_telegram_send
        if _last_telegram_send > 0 and elapsed < throttle:
            wait = throttle - elapsed
            logger.info("Telegram throttling: aguardando %.1fs", wait)
            time.sleep(wait)

        from app.notifications.formatting import format_job_message

        subject, body = format_job_message(payload, payload.get("score"))
        # Telegram API: sendMessage
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        text = f"{subject}\n\n{body}"
        # corta em 4096 chars (limite Telegram)
        if len(text) > 4000:
            text = text[:4000] + "\n... [cortado]"

        # Markdown quebra com caracteres especiais (*_`[): se falhar, reenvia como texto puro
        def _post(parse_mode: str | None) -> httpx.Response:
            message: dict[str, object] = {
                "chat_id": self.chat_id,
                "text": text,
                "disable_web_page_preview": True,
            }
            if parse_mode:
                message["parse_mode"] = parse_mode
            with httpx.Client(timeout=10) as c:
                return c.post(url, json=message)

        try:
            # 1ª tentativa: Markdown (formatação **)
            r = _post(None if payload.get("body") else "Markdown")
            if r.status_code == 400:
                # log corpo do erro para diagnóstico (ex: can't parse entities)
                try:
                    err_data = r.json()
                    logger.warning("Telegram 400 Markdown: %s -> retry plain", err_data)
                except Exception:
                    logger.warning("Telegram 400 Markdown text: %s -> retry plain", r.text[:500])
                # 2ª tentativa: sem parse_mode (plain)
                r = _post(None)
            r.raise_for_status()
            data = r.json()
            if not data.get("ok"):
                logger.warning("Telegram api não ok: %s", data)
                return False
            logger.info("Telegram enviado")
            _last_telegram_send = time.time()
            return True
        except httpx.HTTPStatusError as e:
            # não logar a exceção: a URL dela contém o token do bot
            logger.warning("Telegram recusou o envio: HTTP %s", e.response.status_code)
            return False
        except Exception as e:
            logger.warning("Telegram send falhou: %s", str(e).replace(str(self.bot_token), "***"))
            return False
