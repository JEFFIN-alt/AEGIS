"""Telegram bridge CLI: python -m aegis.telegram_bridge

Relays Telegram messages to AEGIS chat. Proposal actions are NOT executed
from Telegram; the bot replies telling you to approve in the AEGIS UI.
Token from TELEGRAM_BOT_TOKEN env; restrict with TELEGRAM_ALLOWED_CHAT_ID.
"""
from __future__ import annotations

import time

from .assistant import telegram_poll_once
from .brain import GatewayChatBackend, chat_intent, chat_reply


def respond(text: str) -> str:
    intent = chat_intent(text)
    if intent is not None:
        return ("Proposal ready: " + intent["proposal"]["summary"] +
                "\nApprove it in the AEGIS UI (localhost) — Telegram cannot approve actions.")
    try:
        return chat_reply(text, [], GatewayChatBackend())["message"]
    except Exception as exc:
        return f"AEGIS unavailable: {exc}"


def main() -> None:
    print("AEGIS Telegram bridge running. Ctrl+C to stop.")
    offset = None
    while True:
        try:
            offset = telegram_poll_once(respond, offset=offset)
        except Exception as exc:
            print(f"poll error: {exc}")
            time.sleep(5)
        time.sleep(2)


if __name__ == "__main__":
    main()
