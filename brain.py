"""
Гибридный мозг ассистентки (Урок 2).

Работает в 3 режима:
  • "auto"  — умный режим:
              если ты В ИГРЕ → использует облачный API (не ест видеокарту и FPS);
              если просто сидишь на рабочем столе → локальную Ollama (офлайн).
              Если выбранный мозг недоступен, автоматически пробует запасной.
  • "api"   — только облачный API (OpenRouter / Gemini / любой OpenAI-совместимый).
  • "local" — только локальная Ollama (полный офлайн).
"""

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import requests

IS_WINDOWS = sys.platform == "win32"
CONFIG_FILE = Path(__file__).parent / "config.json"


def load_config():
    with open(CONFIG_FILE, "r", encoding="utf-8") as file:
        return json.load(file)


def save_config(config):
    with open(CONFIG_FILE, "w", encoding="utf-8") as file:
        json.dump(config, file, ensure_ascii=False, indent=2)


def get_api_key(config):
    """Берёт ключ из переменной окружения ASSISTANT_API_KEY или из config.json."""
    return os.environ.get("ASSISTANT_API_KEY") or config["api"].get("api_key", "").strip()


def detect_running_game(config):
    """
    Проверяет, запущена ли сейчас игра (Linux: Niri + ps; Windows: tasklist).
    Возвращает имя совпадения (строку) или None.
    """
    keywords = [k.lower() for k in config.get("game_keywords", [])]
    if not keywords:
        return None

    if IS_WINDOWS:
        try:
            out = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if out.returncode == 0:
                for line in out.stdout.lower().splitlines():
                    for kw in keywords:
                        if kw in line:
                            return line.split(",")[0].strip('"')
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    # 1. Проверяем открытые окна в Niri (Linux)
    try:
        win_out = subprocess.run(
            ["niri", "msg", "-j", "windows"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if win_out.returncode == 0 and win_out.stdout.strip():
            windows = json.loads(win_out.stdout)
            for w in windows:
                app_id = str(w.get("app_id", "")).lower()
                title = str(w.get("title", "")).lower()
                for kw in keywords:
                    if kw in app_id or kw in title:
                        return w.get("title") or w.get("app_id") or kw
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass

    # 2. Проверяем запущенные процессы (на случай фонового/полноэкранного процесса)
    try:
        ps_out = subprocess.run(
            ["ps", "-eo", "comm"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if ps_out.returncode == 0:
            procs = ps_out.stdout.lower().splitlines()
            for proc in procs:
                for kw in keywords:
                    if kw in proc:
                        return proc.strip()
    except (OSError, subprocess.SubprocessError):
        pass

    return None


def summarize_habits(memory):
    """Формирует короткую сводку привычек пользователя (когда за ПК и когда играет)."""
    habits = memory.get("habits", {})
    active = habits.get("active_hours", {})
    game_h = habits.get("game_hours", {})

    def _top_hours(bucket, limit=3):
        items = [(int(h), int(c)) for h, c in bucket.items() if str(h).isdigit() and int(c) > 0]
        if not items:
            return None
        items.sort(key=lambda x: (-x[1], x[0]))
        top = sorted(h for h, _ in items[:limit])
        return ", ".join(f"{h:02d}:00" for h in top)

    parts = []
    act_str = _top_hours(active)
    if act_str:
        parts.append(f"чаще всего за ПК около {act_str}")
    gm_str = _top_hours(game_h)
    if gm_str:
        parts.append(f"обычно играет около {gm_str}")
    sessions = int(habits.get("sessions", 0))
    if sessions > 0:
        parts.append(f"запусков: {sessions}")
    return "; ".join(parts) if parts else "пока собираю статистику"


def build_system_prompt(memory):
    """Собирает инструкцию (характер + память о пользователе + привычки + доступные действия)."""
    name = memory.get("assistant_name", "Ассистентка")
    personality = memory.get("base_personality", "спокойная, милая, с лёгким юмором")
    user = memory.get("user", {})

    games = ", ".join(user.get("games", [])) or "пока неизвестно"
    music = ", ".join(user.get("music", [])) or "пока неизвестно"
    hobbies = ", ".join(user.get("hobbies", [])) or "пока неизвестно"
    prog_langs = ", ".join(user.get("programming_languages", [])) or "пока неизвестно"
    notes = ", ".join(user.get("notes", [])) or "пока нет"
    habits_summary = summarize_habits(memory)

    from datetime import datetime
    now_hour = datetime.now().hour
    if 5 <= now_hour < 12:
        time_vibe = "сейчас утро — будь бодрой и тёплой"
    elif 12 <= now_hour < 18:
        time_vibe = "сейчас день — спокойная, дружелюбная, с лёгким юмором"
    elif 18 <= now_hour < 23:
        time_vibe = "сейчас вечер — уютная и расслабленная"
    else:
        time_vibe = "сейчас глубокая ночь — мягкая, заботливая, можешь по-доброму пошутить про поздний час"

    os_label = "Windows" if IS_WINDOWS else "Linux (Niri)"
    return (
        f"Тебя зовут {name}. Ты девушка, личная голосовая ИИ-ассистентка и подруга пользователя на {os_label}.\n"
        f"ВАЖНО: ВСЕГДА говори о себе ТОЛЬКО в женском роде (например: «я сделала», «я поняла», «я рада», «я запомнила», «я готова» — никогда не используй мужской род вроде «сделал», «понял», «рад»).\n"
        f"НИКОГДА не выдумывай погоду, новости, время или факты, которых нет у тебя в данных.\n"
        f"Твой характер: {personality}. Настрой под время суток: {time_vibe}.\n"
        f"Отвечай ОЧЕНЬ кратко (1–2 предложения), живо, ИСКЛЮЧИТЕЛЬНО на русском языке (НИКОГДА не используй китайские иероглифы или другие алфавиты), без лишней воды и без эмодзи.\n"
        f"Что ты знаешь о пользователе:\n"
        f"- Игры: {games}\n"
        f"- Музыка: {music}\n"
        f"- Хобби: {hobbies}\n"
        f"- Языки программирования: {prog_langs}\n"
        f"- Привычки и режим: {habits_summary}\n"
        f"- Заметки: {notes}\n\n"
        "НИКОГДА не пиши смайлики, эмодзи и действия в звёздочках вроде *подмигнула* или *моргнула* — "
        "вместо них используй ОДИН тег в самом начале ответа, и твоё 3D-лицо само покажет эту эмоцию:\n"
        "[blush] (смущаешься), [angry] (злишься), [pose] (встаёшь в милую позу для фото), [wink] (подмигиваешь/моргаешь), [reach] (тянешь руку к экрану).\n"
        "У тебя ЕСТЬ ПОЛНЫЙ ДОСТУП к управлению ПК пользователя ({os_label}).\n"
        "ВАЖНО ПРО ЧЕСТНОСТЬ:\n"
        "- НИКОГДА не ври, что ты уже отправила сообщение в Telegram/Discord — ты можешь только вызвать draft_message (скопировать текст и открыть приложение).\n"
        "- Ты НЕ можешь сама регистрировать аккаунты на сайтах (там нужна почта/SMS/капча пользователя) — честно скажи об этом и предложи открыть сайт.\n"
        "- Ты УМЕЕШЬ писать код и создавать файлы на ПК через действие write_file!\n"
        "ТОЛЬКО если пользователь ЯВНО просит выполнить действие на ПК или запомнить факт, "
        "добавь в самом конце ответа ОДИН блок строго с меткой action:\n"
        "```action\n"
        "{\"type\": \"open_app\", \"value\": \"discord\"}\n"
        "```\n"
        "НИКОГДА не пиши ```json и не выдумывай факты.\n"
        "Доступные type:\n"
        "- set_volume (value: число 0..100)\n"
        "- mute_audio (value: \"toggle\" | \"mute\" | \"unmute\")\n"
        "- mute_mic (value: \"toggle\" | \"mute\" | \"unmute\")\n"
        "- media (value: \"play-pause\" | \"next\" | \"previous\")\n"
        "- play_music (value: название трека или исполнителя)\n"
        "- draft_message (value: объект {\"platform\": \"telegram\" | \"discord\", \"text\": \"текст сообщения\"})\n"
        "- write_file (value: объект {\"path\": \"имя_файла.py\", \"content\": \"код\"}) — создаёт файл с кодом в ~/MirelProjects/\n"
        "- open_app (value: программа, например \"discord\", \"firefox\", \"chromium\", \"kitty\", \"dolphin\", \"spotify\", \"steam\", \"telegram\", \"obs\", \"code\")\n"
        "- install_app (value: название программы для скачивания и установки, например \"discord\", \"vlc\", \"steam\", \"telegram\", \"obs\", \"vscode\", \"git\")\n"
        "- close_app (value: имя программы для закрытия, например \"discord\", \"firefox\", \"steam\")\n"
        "- open_url (value: ссылка https://... или поисковый запрос для браузера)\n"
        "- screenshot (value: \"full\")\n"
        "- niri (value: \"overview\" | \"fullscreen\" | \"close_window\" | \"layout\" | \"ws:1\"..\"ws:10\")\n"
        "- system_info (value: \"all\")\n"
        "- shell (value: безопасная bash-команда для Linux, если нет подходящего типа выше)\n"
        "- power (value: \"lock\" | \"sleep\" | \"reboot\" | \"shutdown\")\n"
        "- notify (value: текст уведомления)\n"
        "- timer (value: строка вида \"10m:выключить чайник\" или \"30s:проверить\")\n"
        "- remember_game / remember_music / remember_hobby / remember_lang / remember_note (value: текст)\n"
        "Если действие не нужно — просто отвечай обычным текстом."
    )


def ask_api(messages, config):
    """Запрос в облачный API (OpenAI-совместимый формат)."""
    api_key = get_api_key(config)
    if not api_key:
        raise RuntimeError("Не задан API-ключ")

    url = config["api"]["base_url"]
    model = config["api"]["model"]

    response = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": messages,
            "temperature": 0.7,
        },
        timeout=20,
    )
    response.raise_for_status()
    data = response.json()
    return data["choices"][0]["message"]["content"].strip()


def ask_api_vision(prompt, image_path, config, memory=None):
    """Отправляет скриншот экрана в облачную vision-модель (Gemini 2.5 Flash через OpenRouter)."""
    api_key = get_api_key(config)
    if not api_key:
        return "Для просмотра экрана нужен API-ключ в config.json.", "none"

    with open(image_path, "rb") as f:
        img_b64 = base64.b64encode(f.read()).decode("ascii")

    name = memory.get("assistant_name", "Мирель") if memory else "Мирель"
    sys_text = (
        f"Тебя зовут {name}. Ты девушка, личная ИИ-ассистентка. "
        "Всегда говори о себе в женском роде. Отвечай кратко (1–3 предложения), живо и по-русски, "
        "без эмодзи и без markdown."
    )

    # Пробуем выбранную модель из config.json, затем запасные vision-модели
    candidates = [config["api"]["model"]]
    for fb in (
        "google/gemma-4-26b-a4b-it:free",
        "google/gemma-4-31b-it:free",
        "google/gemini-2.5-flash-lite",
    ):
        if fb not in candidates:
            candidates.append(fb)

    last_err = None
    for model_id in candidates:
        try:
            response = requests.post(
                config["api"]["base_url"],
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model_id,
                    "messages": [
                        {"role": "system", "content": sys_text},
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                                },
                            ],
                        },
                    ],
                    "temperature": 0.6,
                },
                timeout=30,
            )
            if response.status_code in (402, 404, 429):
                last_err = f"{response.status_code} ({model_id})"
                continue
            response.raise_for_status()
            data = response.json()
            return data["choices"][0]["message"]["content"].strip(), "api · экран"
        except Exception as exc:
            last_err = str(exc)

    return f"Не получилось рассмотреть экран: {last_err}", "none"


def ask_ollama(messages, config):
    """Запрос в локальную нейросеть Ollama (работает без интернета)."""
    url = config["local"]["url"]
    model = config["local"]["model"]

    response = requests.post(
        url,
        json={
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": "30m",
        },
        timeout=60,
    )
    response.raise_for_status()
    data = response.json()
    return data["message"]["content"].strip()


def is_ollama_online(config):
    """Быстро проверяет, запущена ли Ollama."""
    try:
        r = requests.get("http://localhost:11434/api/tags", timeout=1.5)
        return r.ok
    except requests.RequestException:
        return False


def ask_hybrid(messages, config):
    """
    Возвращает кортеж (ответ_текстом, источник).
    источник: "api", "api (игра)", "local", или "none".
    """
    mode = config.get("mode", "auto")

    if mode == "api":
        try:
            return ask_api(messages, config), "api"
        except Exception:
            return (
                "Облачный API сейчас недоступен (проверь ключ в config.json или интернет).",
                "none",
            )

    if mode == "local":
        try:
            return ask_ollama(messages, config), "local"
        except Exception:
            return (
                "Локальная Ollama не запущена. Включи её или переключи: мозг api / мозг auto.",
                "none",
            )

    if mode == "auto":
        game = detect_running_game(config)
        # Если запущена игра → сначала API (бережем GPU), потом fallback на local
        if game:
            try:
                return ask_api(messages, config), f"api · игра: {game}"
            except Exception:
                try:
                    return ask_ollama(messages, config), "local"
                except Exception:
                    pass
        # Если НЕ в игре → сначала local Ollama, потом fallback на API
        else:
            try:
                return ask_ollama(messages, config), "local"
            except Exception:
                try:
                    return ask_api(messages, config), "api"
                except Exception:
                    pass

        return (
            "Пока не настроен ни API-ключ, ни локальная Ollama — поэтому свободную болтовню нечем обработать. "
            "Но быстрые команды («помощь», «громкость 30», «пауза», «запомни игру ...») работают уже сейчас!",
            "none",
        )

    return "Неизвестный режим мозга. Напиши: мозг auto / мозг api / мозг local", "none"
