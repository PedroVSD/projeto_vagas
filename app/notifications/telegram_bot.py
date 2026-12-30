"""Recebe os cliques nos botões do Telegram e atualiza o andamento da vaga.

Usa long polling (a aplicação pergunta ao Telegram), então nada precisa ficar exposto à
internet. Só cliques vindos do chat configurado são aceitos.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from typing import Any

import httpx

from app.core.database import SessionLocal
from app.core.runtime_config import get_config
from app.models.job import Job
from app.notifications.telegram import BUTTONS
from app.services.applications import set_status

logger = logging.getLogger(__name__)

POLL_SECONDS = 25
RETRY_SECONDS = 15
MARK = "✓ "
DONE = {
    "saved": "Vaga salva",
    "applied": "Candidatura registrada",
    "dismissed": "Vaga descartada",
    "interview": "Entrevista registrada",
    "closed": "Candidatura encerrada",
    "new": "Marcação desfeita",
}
# botões dos lembretes, além dos de BUTTONS
FOLLOWUP = ("interview", "closed")
# repetir o clique desfaz: volta para nova, ou para candidatura enviada
UNDO = {"interview": "applied", "closed": "applied"}
_DATA = re.compile(rf"job:(\d{{1,9}}):({'|'.join((*BUTTONS, *FOLLOWUP))})")


def apply_click(data: str) -> tuple[str, str | None]:
    """Aplica o clique; repetir o mesmo botão desfaz. Retorna (aviso, status atual)."""
    match = _DATA.fullmatch(data)
    if not match:
        return "Botão desconhecido", None
    with SessionLocal() as db:
        job = db.get(Job, int(match[1]))
        if job is None:
            return "Essa vaga não existe mais", None
        status = match[2]
        set_status(job, UNDO.get(status, "new") if job.status == status else status)
        db.commit()
        return DONE[job.status], job.status


def mark_keyboard(keyboard: list[list[dict]], data: str, status: str) -> list[list[dict]]:
    """Destaca o botão do status atual na linha da vaga clicada."""
    prefix = data.rsplit(":", 1)[0] + ":"
    marked = []
    for row in keyboard:
        new_row = []
        for button in row:
            if str(button.get("callback_data", "")).startswith(prefix):
                text = button["text"].removeprefix(MARK)
                current = button["callback_data"] == prefix + status
                button = {**button, "text": MARK + text if current else text}
            new_row.append(button)
        marked.append(new_row)
    return marked


class TelegramBot:
    def __init__(self, should_run: Callable[[], bool]):
        self._should_run = should_run
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._offset: int | None = None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="telegram-bot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                cfg = get_config()
                ready = cfg.telegram_enabled and cfg.telegram_buttons and cfg.telegram_chat_id
                if ready and cfg.telegram_bot_token and self._should_run():
                    self.poll(cfg.telegram_bot_token, cfg.telegram_chat_id)
                    continue
            except Exception as e:
                # só o tipo: a mensagem do httpx traz a URL, que contém o token
                logger.warning("Leitura dos botões do Telegram falhou: %s", type(e).__name__)
            self._stop.wait(RETRY_SECONDS)

    def poll(self, token: str, chat_id: str) -> None:
        """Espera por cliques e trata os que chegarem."""
        with httpx.Client(
            base_url=f"https://api.telegram.org/bot{token}/", timeout=POLL_SECONDS + 10
        ) as client:
            params: dict[str, Any] = {
                "timeout": POLL_SECONDS,
                "allowed_updates": ["callback_query"],
            }
            if self._offset is not None:
                params["offset"] = self._offset
            response = client.post("getUpdates", json=params)
            response.raise_for_status()
            for update in response.json().get("result", []):
                self._offset = update["update_id"] + 1
                if click := update.get("callback_query"):
                    self._handle(client, click, chat_id)

    def _handle(self, client: httpx.Client, click: dict, chat_id: str) -> None:
        message = click.get("message") or {}
        chat = message.get("chat") or {}
        if chat_id not in (str(chat.get("id")), f"@{chat.get('username')}"):
            logger.warning("Clique ignorado: veio de um chat não configurado")
            return
        data = str(click.get("data") or "")
        try:
            text, status = apply_click(data)
        except Exception as e:
            logger.warning("Clique não aplicado: %s", type(e).__name__)
            text, status = "Não consegui salvar. Tente de novo.", None
        try:
            client.post(
                "answerCallbackQuery", json={"callback_query_id": click["id"], "text": text}
            )
            keyboard = (message.get("reply_markup") or {}).get("inline_keyboard")
            if status and keyboard:
                client.post(
                    "editMessageReplyMarkup",
                    json={
                        "chat_id": chat["id"],
                        "message_id": message["message_id"],
                        "reply_markup": {"inline_keyboard": mark_keyboard(keyboard, data, status)},
                    },
                )
        except httpx.HTTPError as e:
            # o status já foi salvo; só a resposta visual se perdeu
            logger.warning("Resposta ao clique falhou: %s", type(e).__name__)
