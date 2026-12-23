"""Minimaler Client für die Telegram Bot API."""

from __future__ import annotations

import time
from collections.abc import Iterable

import requests


class TelegramError(RuntimeError):
    pass


class Telegram:
    def __init__(self, token: str, chat_id: str = "", session=None, sleep=time.sleep):
        self._base = f"https://api.telegram.org/bot{token}"
        self._chat_id = chat_id
        self._session = session or requests.Session()
        self._sleep = sleep
        self._offset = 0

    def send(self, text: str, buttons: Iterable[tuple[str, str]] = ()) -> None:
        """Sendet eine Nachricht. buttons: (Beschriftung, Aktion)"""
        payload = {"chat_id": self._chat_id, "text": text}
        if buttons:
            payload["reply_markup"] = {
                "inline_keyboard": [[{"text": t, "callback_data": d}] for t, d in buttons]
            }
        self._call("sendMessage", payload)

    def presses(self, wait_seconds: int) -> list[str]:
        """Wartet auf Knopfdrücke und gibt deren Aktionen zurück."""
        actions = []
        updates = self._call("getUpdates", {
            "offset": self._offset, "timeout": wait_seconds,
            "allowed_updates": ["callback_query"],
        }, timeout=wait_seconds + 20)
        for update in updates:
            self._offset = update["update_id"] + 1
            query = update.get("callback_query")
            if not query:
                continue
            # Nur der eingetragene Chat darf den Bot steuern.
            chat = query.get("message", {}).get("chat", {}).get("id")
            if str(chat) != self._chat_id:
                continue
            actions.append(query.get("data", ""))
            try:  # beendet die Ladeanzeige am Knopf
                self._call("answerCallbackQuery", {"callback_query_id": query["id"]})
            except TelegramError:
                pass  # nur Anzeige, zum Beispiel weil der Knopfdruck zu alt ist
        return actions

    def chats(self) -> dict[str, str]:
        """Chats, die dem Bot zuletzt geschrieben haben: Chat-ID -> Name."""
        found = {}
        for update in self._call("getUpdates", {"allowed_updates": ["message"]}):
            chat = update.get("message", {}).get("chat")
            if chat:
                found[str(chat["id"])] = chat.get("first_name") or chat.get("title") or "?"
        return found

    def _call(self, method: str, payload: dict, timeout: int = 20):
        for attempt in range(3):
            try:
                response = self._session.post(f"{self._base}/{method}", json=payload, timeout=timeout)
                body = response.json()
            except (requests.RequestException, ValueError) as exc:
                # Die URL enthält das Token. Deshalb nur den Fehlertyp ausgeben und
                # die ursprüngliche Ausnahme nicht anhängen.
                raise TelegramError(f"Telegram nicht erreichbar ({type(exc).__name__})") from None
            if body.get("ok"):
                return body["result"]
            if response.status_code == 429 and attempt < 2:
                self._sleep(body.get("parameters", {}).get("retry_after", 5))
                continue
            break
        raise TelegramError(f"Telegram lehnt ab: {body.get('description', 'unbekannter Fehler')}")
