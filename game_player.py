"""
Игровой модуль Мирель:
1) Minecraft-компаньон (Mineflayer бот): заходит на локальный/LAN сервер, бегает за тобой,
   прыгает, добывает дерево и общается в чате.
2) Спокойная автоигра / копайлот по экрану (визуальные новеллы, пошаговые игры, Stardew Valley):
   смотрит скриншот, комментирует и (если установлен pyautogui) мягко кликает/нажимает клавиши.
   НИКОГДА не используется в шутерах и играх с античитом!
"""

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).parent
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
MC_BOT_DIR = (BASE_DIR / "minecraft_bot") if (BASE_DIR / "minecraft_bot").exists() else (BUNDLE_DIR / "minecraft_bot")

_mc_proc = None
_autoplay_stop = threading.Event()
_autoplay_thread = None

# Игры с античитом / быстрые шутеры — строго не трогаем
ANTI_CHEAT_KEYWORDS = (
    "valorant", "cs2", "csgo", "fortnite", "apex", "rust", "pubg",
    "overwatch", "warzone", "escape from tarkov", "rainbow six", "battleye", "easyanticheat",
)


def start_minecraft_bot(host="localhost", port=25565, username="Mirel"):
    """Запускает Mineflayer-бота на локальный или указанный Minecraft-сервер."""
    global _mc_proc
    if _mc_proc and _mc_proc.poll() is None:
        return "Я уже в Minecraft! Чтобы отключить — напиши «выйди из майна»."

    node = shutil.which("node")
    if not node:
        return (
            "Для захода в Minecraft нужен Node.js (он пока не установлен). "
            "Поставь его с nodejs.org (или winget install OpenJS.NodeJS.LTS / sudo pacman -S nodejs npm), "
            f"потом в папке {MC_BOT_DIR} выполни: npm install"
        )

    if not (MC_BOT_DIR / "node_modules" / "mineflayer").exists():
        return (
            f"Бот Minecraft уже подготовлен в папке {MC_BOT_DIR}, "
            "но нужно один раз докачать его библиотеку: открой там терминал и напиши `npm install`."
        )

    try:
        _mc_proc = subprocess.Popen(
            [node, str(MC_BOT_DIR / "bot.js"), "--host", str(host), "--port", str(port), "--user", str(username)],
            cwd=str(MC_BOT_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return f"Захожу в Minecraft на {host}:{port} как {username}! В чате игры пиши: !ко мне, !стой, !прыжок, !дерево."
    except OSError as exc:
        return f"Не удалось запустить Minecraft-бота: {exc}"


def stop_minecraft_bot():
    """Отключает Minecraft-бота."""
    global _mc_proc
    if _mc_proc and _mc_proc.poll() is None:
        _mc_proc.terminate()
        _mc_proc = None
        return "Вышла из Minecraft."
    return "Я сейчас и не в Minecraft."


def _capture_screen_path():
    """Делает быстрый временный скриншот экрана (Linux + Windows)."""
    import tempfile
    out_path = Path(tempfile.gettempdir()) / "mirel_game_frame.jpg"
    if IS_WINDOWS:
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab().convert("RGB")
            img.thumbnail((1280, 720))
            img.save(out_path, format="JPEG", quality=75)
            return out_path
        except Exception:
            return None
    try:
        subprocess.run(["grim", "-t", "jpeg", "-q", "70", str(out_path)], timeout=4, check=True)
        return out_path
    except Exception:
        return None


def _parse_move_json(raw):
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return {"say": (raw or "").strip()[:140], "action": "wait"}
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"say": (raw or "").strip()[:140], "action": "wait"}


def _perform_safe_input(move):
    """Выполняет мягкий клик или клавишу (только для новелл/пошаговых игр и если есть pyautogui)."""
    act = str(move.get("action", "wait")).lower()
    if act == "wait":
        return False
    try:
        import pyautogui
        pyautogui.FAILSAFE = True
        w, h = pyautogui.size()
        if act == "click":
            rx = float(move.get("x", 0.5))
            ry = float(move.get("y", 0.5))
            if 0.02 <= rx <= 0.98 and 0.02 <= ry <= 0.98:
                pyautogui.click(int(rx * w), int(ry * h))
                return True
        elif act == "key":
            key = str(move.get("key", "")).lower().strip()
            allowed_keys = {
                "space", "enter", "up", "down", "left", "right",
                "w", "a", "s", "d", "e", "1", "2", "3", "4", "tab",
            }
            if key in allowed_keys:
                pyautogui.press(key)
                return True
    except Exception:
        return False
    return False


def start_chill_autoplay(config, on_comment=None, interval=6.0):
    """Запускает спокойный режим автоигры (новеллы, пошаговые, Stardew Valley)."""
    global _autoplay_thread
    if _autoplay_thread and _autoplay_thread.is_alive():
        return "Режим спокойной автоигры уже работает! Чтобы выключить — напиши «автоигра стоп»."

    from brain import ask_api_vision, detect_running_game
    running = (detect_running_game(config) or "").lower()
    if any(k in running for k in ANTI_CHEAT_KEYWORDS):
        return f"Не могу включать автоигру в «{running}» — там античит, за это могут забанить!"

    _autoplay_stop.clear()

    def _loop():
        prompt = (
            "Ты Мирель — девушка-компаньон, играешь вместе с пользователем в спокойную игру "
            "(визуальная новелла, Stardew Valley или пошаговая игра). "
            "Посмотри на экран и верни ТОЛЬКО JSON без markdown:\n"
            '{"say": "короткая живая реплика на русском (до 12 слов)", '
            '"action": "click"|"key"|"wait", "x": 0.5, "y": 0.5, "key": "space"}\n'
            "Если не уверена, какой ход лучше — ставь action: wait."
        )
        while not _autoplay_stop.is_set():
            frame = _capture_screen_path()
            if frame and frame.exists():
                try:
                    raw_res = ask_api_vision(prompt, str(frame), config)
                    raw = raw_res[0] if isinstance(raw_res, tuple) else str(raw_res)
                    move = _parse_move_json(raw)
                    say = str(move.get("say", "")).strip()
                    acted = _perform_safe_input(move)
                    if say and on_comment:
                        on_comment(say + (" [сделала ход]" if acted else ""))
                except Exception:
                    pass
            _autoplay_stop.wait(interval)

    _autoplay_thread = threading.Thread(target=_loop, daemon=True)
    _autoplay_thread.start()
    return (
        "Включила режим спокойной автоигры (визуальные новеллы, пошаговые, Stardew Valley)! "
        "Буду смотреть экран, комментировать и подсказывать (или кликать, если установлен `pyautogui`). "
        "Чтобы остановить — напиши «автоигра стоп»."
    )


def stop_chill_autoplay():
    """Останавливает спокойную автоигру."""
    _autoplay_stop.set()
    return "Остановила автоигру."
