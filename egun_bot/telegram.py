"""Minimaler Client für die Telegram Bot API."""

from __future__ import annotations

import time

import requests


class TelegramError(RuntimeError):
    pass


class Telegram:
    def __init__(self, token: str, chat_id: str = "", session=None, sleep=time.sleep):
        self._base = f"https://api.telegram.org/bot{token}"
        self._chat_id = chat_id
        self._session = session or requests.Session()
        self._sleep = sleep

    def send(self, text: str) -> None:
        self._call("sendMessage", {"chat_id": self._chat_id, "text": text})

    def chats(self) -> dict[str, str]:
        """Chats, die dem Bot zuletzt geschrieben haben: Chat-ID -> Name."""
        found = {}
        for update in self._call("getUpdates", {}):
            chat = update.get("message", {}).get("chat")
            if chat:
                found[str(chat["id"])] = chat.get("first_name") or chat.get("title") or "?"
        return found

    def _call(self, method: str, payload: dict):
        for attempt in range(3):
            try:
                response = self._session.post(f"{self._base}/{method}", json=payload, timeout=20)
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
