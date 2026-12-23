"""
Опциональная автоотправка сообщений в Telegram через официальный Telethon API.

Как включить один раз:
  1. Установи: .venv/bin/pip install telethon
  2. Возьми api_id и api_hash на https://my.telegram.org (раздел API development tools)
  3. Впиши их в telegram_config.json:
       {"api_id": 123456, "api_hash": "твой_api_hash"}
  4. Запусти один раз: .venv/bin/python telegram_send.py --login
     (введи номер и код из Telegram — создастся локальная сессия telegram.session).
"""

import asyncio
import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent
CFG_FILE = BASE_DIR / "telegram_config.json"
SESSION_PATH = str(BASE_DIR / "telegram")


def is_configured():
    return CFG_FILE.exists() and Path(f"{SESSION_PATH}.session").exists()


async def _send_async(target, text):
    from telethon import TelegramClient

    cfg = json.loads(CFG_FILE.read_text(encoding="utf-8"))
    async with TelegramClient(SESSION_PATH, int(cfg["api_id"]), cfg["api_hash"]) as client:
        await client.send_message(target, text)


def send_message(target, text):
    """Отправляет сообщение в Telegram. Возвращает (успешно, текст_статуса)."""
    if not CFG_FILE.exists():
        return False, "Не создан telegram_config.json (смотри инструкцию в telegram_send.py)."
    try:
        asyncio.run(_send_async(target, text))
        return True, f"Отправила в Telegram ({target}): «{text}»."
    except Exception as exc:
        return False, f"Не удалось отправить в Telegram: {exc}"


if __name__ == "__main__":
    if "--login" in sys.argv:
        if not CFG_FILE.exists():
            print("Сначала создай telegram_config.json с api_id и api_hash.")
            sys.exit(1)
        from telethon import TelegramClient

        cfg = json.loads(CFG_FILE.read_text(encoding="utf-8"))
        client = TelegramClient(SESSION_PATH, int(cfg["api_id"]), cfg["api_hash"])
        client.start()
        print("Готово! Сессия Telegram сохранена.")
        client.disconnect()
