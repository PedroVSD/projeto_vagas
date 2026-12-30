"""Adapter Telegram (Bot API)."""

from __future__ import annotations

import logging
import time
from html import escape
from typing import Any

import httpx

from app.core.runtime_config import get_config
from app.notifications.base import NotificationProvider

logger = logging.getLogger(__name__)

_last_telegram_send: float = 0.0

# status -> texto do botão
BUTTONS = {"saved": "Salvar", "applied": "Candidatei", "dismissed": "Descartar"}


def job_buttons(job_id: int, prefix: str = "") -> list[dict[str, str]]:
    return [
        {"text": f"{prefix if i == 0 else ''}{label}", "callback_data": f"job:{job_id}:{status}"}
        for i, (status, label) in enumerate(BUTTONS.items())
    ]


class TelegramProvider(NotificationProvider):
    name = "telegram"

    def __init__(self, bot_token: str | None = None, chat_id: str | None = None):
        s = get_config()
        self.enabled = s.telegram_enabled
        self.throttle = s.telegram_throttle_seconds
        self.buttons = s.telegram_buttons
        self.bot_token = bot_token or s.telegram_bot_token
        self.chat_id = chat_id or s.telegram_chat_id

    def is_enabled(self) -> bool:
        return bool(self.enabled and self.bot_token and self.chat_id)

    def _keyboard(self, payload: dict[str, Any]) -> list[list[dict[str, str]]]:
        if not self.buttons:
            return []
        if payload.get("buttons"):
            return payload["buttons"]
        if payload.get("job_id"):
            return [job_buttons(payload["job_id"])]
        # no resumo, uma linha por vaga, com o número dela na lista
        return [
            job_buttons(job_id, prefix=f"{i}. ")
            for i, job_id in enumerate(payload.get("job_ids") or [], 1)
        ]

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
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        # o limite do Telegram (4096) conta o texto já sem as tags
        subject = subject[:500]
        room = 4000 - len(subject)
        if len(body) > room:
            body = body[:room] + "\n... [cortado]"
        keyboard = self._keyboard(payload)

        def _post(text: str, parse_mode: str | None) -> httpx.Response:
            message: dict[str, object] = {
                "chat_id": self.chat_id,
                "text": text,
                "disable_web_page_preview": True,
            }
            if parse_mode:
                message["parse_mode"] = parse_mode
            if keyboard:
                message["reply_markup"] = {"inline_keyboard": keyboard}
            with httpx.Client(timeout=10) as c:
                return c.post(url, json=message)

        try:
            html_text = f"<b>{escape(subject, quote=False)}</b>\n\n{escape(body, quote=False)}"
            r = _post(html_text, "HTML")
            if r.status_code == 400:
                logger.warning("Telegram recusou a formatação: reenviando como texto puro")
                r = _post(f"{subject}\n\n{body}", None)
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
