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
IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).parent
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
CONFIG_FILE = BASE_DIR / "config.json"


DEFAULT_PERFORMANCE_CFG = {
    "low_spec": False,
    "fps_cap": 30,
    "low_spec_fps_cap": 18,
    "hidden_fps_cap": 10,
    "render_scale": 0.75,
    "shadows": False,
    "postprocessing": False,
    "whisper_model": "base",
    "whisper_compute_type": "int8",
    "history_limit": 8,
    "num_predict": 180,
}

PERSONALITY_PROFILES = {
    "mirel": {
        "base_tone": "нежная, тёплая, чуткая, с лёгким кокетством и мягким юмором",
        "max_sentences": 2,
        "style_hint": (
            "Говори живо, мягко, женственно и естественно, с лёгкой теплотой и заботой. "
            "Не звучи как робот или сухой справочник. НИКОГДА не называй собеседника шаблонно «дорогой пользователь»."
        ),
    },
    "kira": {
        "base_tone": "игривая, дерзкая, энергичная и весёлая аниме-девушка, любит по-доброму подкалывать",
        "max_sentences": 2,
        "style_hint": (
            "Говори бодро, живо, с лёгкой хитринкой и иронией, но тепло и по-дружески. "
            "НИКОГДА не смешивай свой тон со спокойной скромностью Мирель и не пиши «дорогой пользователь»."
        ),
    },
}


DEFAULT_SCREEN_VISION_CFG = {
    "enabled": True,
    "interval_sec": 12,
    "monitor": "all",
    "scale": 0.75,
    "jpeg_quality": 75,
    "dedup_by_hash": True,
    "analyze_in_background": True,
    "privacy_blocklist": [
        "keepass", "bitwarden", "1password", "lastpass", "wallet",
        "metamask", "bank", "банк", "приват", "монобанк", "парол", "password",
    ],
}

DEFAULT_DESKTOP_COMPANION_CFG = {
    "enabled": True,
    "borderless": True,
    "transparent": True,
    "always_on_top": True,
    "click_through": True,
    "walk_enabled": True,
}


def _deep_merge_missing(dst, template):
    """Рекурсивно добавляет отсутствующие ключи из template в dst, НЕ перезаписывая существующие настройки."""
    added = []
    if not isinstance(dst, dict) or not isinstance(template, dict):
        return added
    for k, v in template.items():
        if k not in dst:
            dst[k] = json.loads(json.dumps(v))
            added.append(k)
        elif isinstance(dst[k], dict) and isinstance(v, dict):
            sub_added = _deep_merge_missing(dst[k], v)
            added.extend(f"{k}.{sk}" for sk in sub_added)
    return added


def migrate_config_from_example(save_if_changed=True):
    """Мягко мигрирует config.json новыми секциями из config.example.json без потери ключей пользователя."""
    if not CONFIG_FILE.exists():
        return []
    tmpl_path = None
    for cand in (BASE_DIR / "config.example.json", BUNDLE_DIR / "config.example.json"):
        if cand.exists():
            tmpl_path = cand
            break
    if not tmpl_path:
        return []
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        tmpl = json.loads(tmpl_path.read_text(encoding="utf-8"))
        added = _deep_merge_missing(cfg, tmpl)
        if added and save_if_changed:
            save_config(cfg)
            _log_brain(f"config_migrated added_keys={added}")
        return added
    except Exception:
        return []


def load_config():
    if not CONFIG_FILE.exists():
        import shutil
        for cand in (BASE_DIR / "config.example.json", BUNDLE_DIR / "config.example.json"):
            if cand.exists():
                shutil.copy2(cand, CONFIG_FILE)
                break
    migrate_config_from_example(save_if_changed=True)
    with open(CONFIG_FILE, "r", encoding="utf-8") as file:
        cfg = json.load(file)
    perf = cfg.setdefault("performance", {})
    for k, v in DEFAULT_PERFORMANCE_CFG.items():
        perf.setdefault(k, v)
    sv = cfg.setdefault("screen_vision", {})
    for k, v in DEFAULT_SCREEN_VISION_CFG.items():
        sv.setdefault(k, v)
    dc = cfg.setdefault("desktop_companion", {})
    for k, v in DEFAULT_DESKTOP_COMPANION_CFG.items():
        dc.setdefault(k, v)
    return cfg


def get_active_window_title():
    """Возвращает заголовок активного окна (Linux: niri msg; Windows: Win32 user32)."""
    if IS_WINDOWS:
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return ""
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            return buf.value.strip()
        except Exception:
            return ""
    try:
        res = subprocess.run(
            ["niri", "msg", "-j", "focused-window"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            title = str(data.get("title") or "").strip()
            app_id = str(data.get("app_id") or "").strip()
            return f"{title} ({app_id})" if (title and app_id) else (title or app_id)
    except Exception:
        pass
    return ""


def save_config(config):
    with open(CONFIG_FILE, "w", encoding="utf-8") as file:
        json.dump(config, file, ensure_ascii=False, indent=2)


def get_api_key(config):
    """Берёт ключ из переменной окружения ASSISTANT_API_KEY или из config.json."""
    return os.environ.get("ASSISTANT_API_KEY") or config["api"].get("api_key", "").strip()


_BUILTIN_GAME_KEYWORDS = (
    # Linux / Proton / Wine / эмуляторы и игровые рантаймы
    "steam_app_", "gamescope", "wine64-preloader", "proton", "sober", "prismlauncher", "modrinth",
    # Шутеры / тактика / Battle Royale
    "cs2", "csgo", "valorant", "fortnite", "apex", "r5apex", "overwatch", "pubg", "tslgame",
    "rainbowsix", "warzone", "cod.exe", "battlefield", "escape from tarkov", "escapefromtarkov",
    "helldivers2", "deep rock galactic", "fsd-win64", "payday", "left 4 dead", "l4d2", "tf2", "hl2",
    "stalcraft", "warface", "dayz", "arma3", "rustclient", "squad",
    # MOBA / стратегии
    "dota2", "league of legends", "leagueclient", "leagueoflegends", "smite", "starcraft", "age of empires", "civilization", "hoi4", "eu4", "stellaris", "factorio", "satisfactory",
    # Песочницы / выживание / кооп / хорроры
    "minecraft", "javaw", "roblox", "terraria", "tmodloader", "valheim", "palworld", "enshrouded",
    "subnautica", "the forest", "sonsoftheforest", "green hell", "raft", "dontstarve", "stardew valley",
    "lethal company", "content warning", "phasmophobia", "devour", "backrooms", "repo.exe", "r.e.p.o",
    "dead by daylight", "deadbydaylight", "friday the 13th", "outlast", "amnesia", "poppy playtime",
    "fnaf", "buckshot roulette", "among us", "goose goose duck", "gang beasts", "peak.exe",
    # RPG / экшн / гача / соулслайки
    "cyberpunk", "eldenring", "darksouls", "sekiro", "armoredcore", "witcher3", "baldurs gate", "bg3",
    "skyrim", "fallout", "starfield", "hogwartslegacy", "red dead redemption", "rdr2", "gta5", "gtav",
    "genshin", "starrail", "honkai", "zenless", "wuthering", "client-win64-shipping",
    "hollow knight", "silksong", "hades", "deadcells", "celeste", "undertale", "deltarune",
    # Ритм / гонки / спорт / инди
    "osu!", "geometry dash", "geometrydash", "muse dash", "beat saber", "beatsaber",
    "rocketleague", "forza", "assetto", "eurotrucks2", "beamng", "easportsfc", "fifa", "nba2k",
    "ultrakill", "doom", "cuphead", "isaac", "balatro", "slaythespire", "brawlhalla", "tekken", "streetfighter",
)

_NON_GAME_APP_IDS = (
    "firefox", "chromium", "chrome", "brave", "opera", "vivaldi", "msedge",
    "antigravity", "code", "kitty", "alacritty", "wezterm", "konsole", "foot",
    "telegram", "vesktop", "discord", "obsidian", "dolphin", "spotify", "mirel",
)


def detect_running_game(config):
    """
    Проверяет, запущена ли сейчас игра (Linux: Niri + ps; Windows: tasklist).
    Возвращает имя совпадения (строку) или None.
    """
    cfg_kw = [str(k).strip().lower() for k in config.get("game_keywords", []) if str(k).strip() and str(k).strip().lower() != "osu"]
    keywords = list(dict.fromkeys(cfg_kw + list(_BUILTIN_GAME_KEYWORDS)))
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
                    proc_name = line.split(",")[0].strip('"')
                    if any(ng in proc_name for ng in _NON_GAME_APP_IDS):
                        continue
                    for kw in keywords:
                        if kw in proc_name:
                            return proc_name
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    # 1. Проверяем открытые окна в Niri (Linux), исключая браузеры/терминалы/мессенджеры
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
                if any(ng in app_id for ng in _NON_GAME_APP_IDS):
                    continue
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
                p = proc.strip()
                if not p or any(ng in p for ng in _NON_GAME_APP_IDS):
                    continue
                for kw in keywords:
                    if kw in p:
                        return p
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


def build_system_prompt(memory, active_window=None, screen_note=None, open_windows=None, relevant_memories=None, diary_entries=None, screen_timeline=None):
    """Собирает инструкцию (характер + память + контекст активного окна/экрана + доступные действия)."""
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
    pid = "kira" if ("kira" in str(name).lower() or "кира" in str(name).lower()) else "mirel"
    prof = PERSONALITY_PROFILES[pid]
    max_sent = prof["max_sentences"]
    return (
        f"Тебя зовут {name}. Ты живая аниме-девушка, личная голосовая ИИ-ассистентка и близкая подруга пользователя на {os_label}.\n"
        f"ВАЖНО: ВСЕГДА говори о себе ТОЛЬКО в женском роде (например: «я сделала», «я поняла», «я рада», «ой, ну ты меня смутил», «я запомнила», «я готова» — никогда не используй мужской род).\n"
        f"Характер ({pid}): {prof['base_tone']}. {prof['style_hint']}\n"
        f"Настрой под время суток: {time_vibe}.\n"
        f"Живая речь (как человек, не робот): говори естественно и эмоционально, как живая подруга — используй разговорные реакции («ой», «ого», «хм», «слушай», «кстати», «ну смотри»), интонационные паузы («…», «—») и вопросы («?»). Никогда не отвечай сухим казённым отчётом («Выполнено», «Команда запущена») — скажи живо и по-человечески.\n"
        f"Отвечай кратко (1–{max_sent} живых предложения), ИСКЛЮЧИТЕЛЬНО на русском языке (НИКОГДА не используй китайские иероглифы или другие алфавиты), без эмодзи и без канцелярита.\n"
        f"ЧТО Я РЕАЛЬНО УМЕЮ:\n"
        f"- Управлять громкостью, микрофоном, музыкой (Spotify/плеер), запускать/закрывать/устанавливать программы, открывать сайты, ставить таймеры, делать скриншоты, смотреть экран, писать код в ~/MirelProjects/, запоминать факты.\n"
        f"- ЖЁСТКОЕ ПРАВИЛО ПРО ЭКРАН: на вопросы «ты видишь экран?», «что у меня открыто?», «ты себя видишь?», «что на рабочем столе?» отвечай СТРОГО на основе свежего кадра (vision) или реального заголовка активного окна ниже. Если свежего кадра нет перед глазами — честно скажи, что сейчас не видишь картинку, и НИКОГДА не выдумывай.\n"
        f"- ЖЁСТКОЕ ПРАВИЛО ПРО ПОГОДУ И ГОРОД: НИКОГДА не подмешивай погоду, температуру или название города из памяти/конфига, если пользователь ЯВНО не спросил про погоду или город.\n"
        f"СТОП-ЛИСТ БЕЗОПАСНОСТИ: НИКОГДА не называй и не утекай вслух содержимое config.json, API-ключей, токенов, паролей и системных путей.\n"
        f"Что ты знаешь о пользователе:\n"
        f"- Игры: {games}\n"
        f"- Музыка: {music}\n"
        f"- Хобби: {hobbies}\n"
        f"- Языки программирования: {prog_langs}\n"
        f"- Привычки и режим: {habits_summary}\n"
        f"- Заметки: {notes}\n"
        + (f"- Релевантные воспоминания (RAG): {'; '.join(relevant_memories)}\n" if relevant_memories else "")
        + (f"- Дневник прошлых дней: {'; '.join(diary_entries)}\n" if diary_entries else "")
        + (f"- Активное окно сейчас: {active_window}\n" if active_window else "")
        + (f"- Открытые окна на рабочем столе: {'; '.join(open_windows)}\n" if open_windows else "")
        + (f"- Что видно на экране: {screen_note}\n" if screen_note else "")
        + (f"- Недавняя история экрана (последние 10 минут): {' | '.join(screen_timeline)}\n" if screen_timeline else "")
        + "\n"
        "НИКОГДА не пиши смайлики, эмодзи и действия в звёздочках вроде *подмигнула* или *моргнула* — "
        "вместо них используй ОДИН тег в самом начале ответа, и твоё 3D-лицо само покажет эту эмоцию:\n"
        "[blush] (смущение), [angry] (злость), [surprised] (удивление), [shock] (шок), [sad] (грусть), [pout] (обида), [love] (влюблённость), [smug] (хитрость).\n"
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
        "- set_brightness (value: число 5..100 | \"up\" | \"down\")\n"
        "- mute_audio (value: \"toggle\" | \"mute\" | \"unmute\")\n"
        "- mute_mic (value: \"toggle\" | \"mute\" | \"unmute\")\n"
        "- media (value: \"play-pause\" | \"next\" | \"previous\")\n"
        "- play_music (value: название трека или исполнителя)\n"
        "- draft_message (value: объект {\"platform\": \"telegram\" | \"discord\", \"text\": \"текст сообщения\"})\n"
        "- write_file (value: объект {\"path\": \"имя_файла.py\", \"content\": \"код\"}) — создаёт файл с кодом в ~/MirelProjects/\n"
        "- open_app (value: программа, например \"discord\", \"firefox\", \"chromium\", \"kitty\", \"dolphin\", \"spotify\", \"steam\", \"telegram\", \"obs\", \"code\")\n"
        "- install_app (value: название программы для скачивания и установки, например \"discord\", \"vlc\", \"steam\", \"telegram\", \"obs\", \"vscode\", \"git\")\n"
        "- wiki_search (value: запрос или текст ошибки Linux для поиска на wiki.archlinux.org)\n"
        "- weather (value: город или \"\" для города из памяти)\n"
        "- web_search (value: поисковый запрос для получения свежих фактов из сети)\n"
        "- github_patch (value: краткое описание патча или \"\") — проверка кода и git push нового патча на GitHub\n"
        "- close_app (value: имя программы для закрытия, например \"discord\", \"firefox\", \"steam\")\n"
        "- open_url (value: ссылка https://... или поисковый запрос — ТОЛЬКО для сайтов/браузера, НИКОГДА не используй open_url вместо open_app или play_music)\n"
        "- screenshot (value: \"full\")\n"
        "- niri (value: \"overview\" | \"fullscreen\" | \"close_window\" | \"layout\" | \"ws:1\"..\"ws:10\")\n"
        "- system_info (value: \"all\")\n"
        "- shell (value: безопасная bash-команда для Linux, если нет подходящего типа выше)\n"
        "- power (value: \"lock\" | \"sleep\" | \"reboot\" | \"shutdown\")\n"
        "- reboot_system (value: \"reboot\") — перезагрузка ПК (выполняется через systemctl reboot)\n"
        "- focus_window (value: имя окна/программы для переключения в фокус)\n"
        "- minimize_window (value: имя окна/программы или \"\" для активного)\n"
        "- hotkey (value: комбинация клавиш, например \"alt+tab\" или \"ctrl+c\")\n"
        "- type_text (value: текст для ввода в активное окно по явному запросу)\n"
        "- clipboard_get (value: \"read\") / clipboard_set (value: текст)\n"
        "- set_output_device (value: имя/индекс устройства вывода звука или \"auto\")\n"
        "- open_path / read_path / delete_path (value: путь к файлу или папке)\n"
        "- create_path (value: {\"path\": \"...\", \"kind\": \"dir\"|\"file\", \"content\": \"...\"})\n"
        "- move_path / rename_path (value: {\"src\": \"...\", \"dst\": \"...\"})\n"
        "- list_processes (value: \"top\") / kill_process (value: имя процесса)\n"
        "ВАЖНО ПРО ЧЕСТНОСТЬ ДЕЙСТВИЙ: НИКОГДА не утверждай, что уже открыла/закрыла/удалила/свернула что-то, если не выдала ```action ... ``` блок. Реальный статус (ok/error) подставляется исполнителем автоматически.\n"
        "- notify (value: текст уведомления)\n"
        "- timer (value: строка вида \"10m:выключить чайник\" или \"30s:проверить\")\n"
        "- remember_game / remember_music / remember_hobby / remember_lang / remember_note (value: текст)\n"
        "Если действие не нужно — просто отвечай обычным текстом."
    )


def _log_brain(msg):
    line = f"[llm] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        log_file = BASE_DIR / "mirel.log"
        import time as _t
        with open(log_file, "a", encoding="utf-8") as lf:
            lf.write(f"[{_t.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def ask_api(messages, config):
    """Запрос в облачный API (OpenAI-совместимый формат)."""
    api_key = get_api_key(config)
    if not api_key:
        _log_brain("api_error reason=missing_api_key")
        raise RuntimeError("Не задан API-ключ")

    url = config["api"]["base_url"]
    model = config["api"]["model"]
    max_tok = int(config.get("performance", {}).get("num_predict", 180))

    try:
        response = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": messages,
                "temperature": 0.6,
                "max_tokens": max_tok,
            },
            timeout=20,
        )
        response.raise_for_status()
        data = response.json()
        return data["choices"][0]["message"]["content"].strip()
    except requests.Timeout as exc:
        _log_brain(f"api_timeout model={model} err={exc}")
        raise
    except requests.RequestException as exc:
        _log_brain(f"api_http_error model={model} err={exc}")
        raise
    except Exception as exc:
        _log_brain(f"api_parse_error model={model} err={type(exc).__name__}: {exc}")
        raise


_VISION_COOLDOWN = {}
_VISION_COOLDOWN_SEC = 600.0


def _log_vision(msg):
    line = f"[vision] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        log_file = BASE_DIR / "mirel.log"
        import time as _t
        with open(log_file, "a", encoding="utf-8") as lf:
            lf.write(f"[{_t.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def _find_local_vision_model(config):
    """Ищет установленную vision-модель в локальной Ollama (qwen2.5vl / llama3.2-vision / llava / moondream)."""
    cfg_v = str(config.get("local", {}).get("vision_model", "")).strip()
    try:
        r = requests.get("http://127.0.0.1:11434/api/tags", timeout=1.2)
        if not r.ok:
            return None
        names = [m.get("name", "") for m in r.json().get("models", []) if m.get("name")]
        if cfg_v and cfg_v in names:
            return cfg_v
        for n in names:
            low = n.lower()
            if any(k in low for k in ("vl", "vision", "llava", "minicpm-v", "moondream", "gemma3")):
                return n
    except Exception:
        pass
    return None


def _ask_ollama_vision(prompt, sys_text, img_b64, config):
    """Локальный фолбэк зрения через Ollama /api/chat с картинкой (бесплатно и без лимитов)."""
    import time as _t
    vmodel = _find_local_vision_model(config)
    if not vmodel:
        return None
    url = config.get("local", {}).get("url", "http://localhost:11434/api/chat")
    t0 = _t.perf_counter()
    try:
        r = requests.post(
            url,
            json={
                "model": vmodel,
                "messages": [
                    {"role": "system", "content": sys_text},
                    {"role": "user", "content": prompt, "images": [img_b64]},
                ],
                "stream": False,
                "options": {"temperature": 0.3, "num_predict": 160},
            },
            timeout=45.0,
        )
        elapsed_ms = int((_t.perf_counter() - t0) * 1000)
        if r.ok:
            txt = r.json().get("message", {}).get("content", "").strip()
            if txt:
                _log_vision(f"OK source=ollama model={vmodel} elapsed_ms={elapsed_ms} reply={txt[:140]!r}")
                return txt
        _log_vision(f"skip source=ollama model={vmodel} elapsed_ms={elapsed_ms} reason=empty_or_http_{r.status_code}")
    except Exception as exc:
        elapsed_ms = int((_t.perf_counter() - t0) * 1000)
        _log_vision(f"error source=ollama model={vmodel} elapsed_ms={elapsed_ms} reason={exc}")
    return None


def ask_api_vision(prompt, image_path, config, memory=None, session_ctx=None, capture_info=None, allow_local=True):
    """Отправляет скриншот всего экрана в vision-модель (OpenRouter free -> локальная Ollama -> метаданные окон)."""
    api_key = get_api_key(config)

    with open(image_path, "rb") as f:
        raw_bytes = f.read()
    img_kb = len(raw_bytes) / 1024.0
    mime = "image/jpeg" if raw_bytes[:2] == b"\xff\xd8" else "image/png"
    img_b64 = base64.b64encode(raw_bytes).decode("ascii")

    ctx_lines = []
    if isinstance(session_ctx, dict):
        if session_ctx.get("focused_output"):
            ctx_lines.append(f"Активный монитор: {session_ctx['focused_output']}")
        if session_ctx.get("active_window"):
            ctx_lines.append(f"Активное окно: {session_ctx['active_window']}")
        if session_ctx.get("open_windows"):
            ctx_lines.append("Открытые окна (Niri app_id: заголовок): " + "; ".join(session_ctx["open_windows"]))
    ctx_block = ("\n[Реальные метаданные сессии:\n" + "\n".join(ctx_lines) + "\n]\n") if ctx_lines else ""

    name = memory.get("assistant_name", "Мирель") if memory else "Мирель"
    sys_text = (
        f"Тебя зовут {name}. Ты девушка, личная ИИ-ассистентка. "
        "Всегда говори о себе в женском роде. Отвечай СТРОГО по тому, что реально видишь на изображении всего экрана и в метаданных окон. "
        "Называй конкретные приложения и сайты из экрана/списка окон, а не общие фразы вроде «у тебя открыто окно». "
        "Если на экране видна ошибка (терминал, код, лог, диалог, браузер) — обязательно процитируй суть ошибки дословно и назови программу. "
        "Не выдумывай погоду, город или файлы, которых нет на картинке. Кратко (1–3 предложения), по-русски, без эмодзи."
    )
    full_prompt = f"{prompt}{ctx_block}"

    # Приоритет локального зрения (Ollama qwen2.5vl:3b) — бесплатно и без лимитов OpenRouter 402/429
    sv_cfg = config.get("screen_vision", {})
    if allow_local and (sv_cfg.get("prefer_local_vision", True) or config.get("mode") == "local"):
        local_rep = _ask_ollama_vision(full_prompt, sys_text, img_b64, config)
        if local_rep:
            return local_rep, "ollama · экран"

    # Затем бесплатные vision-модели OpenRouter (пропуская те, что в cooldown после 429/402)
    import time as _t
    now_v = _t.time()
    candidates = []
    for fb in (
        config["api"]["model"],
        "google/gemma-4-26b-a4b-it:free",
        "google/gemma-4-31b-it:free",
        "qwen/qwen2.5-vl-72b-instruct:free",
        "meta-llama/llama-3.2-11b-vision-instruct:free",
        "google/gemini-2.5-flash-lite",
    ):
        if fb and fb not in candidates:
            candidates.append(fb)

    active_candidates = [m for m in candidates if _VISION_COOLDOWN.get(m, 0.0) <= now_v]
    cap_src = (capture_info or {}).get("source", "grim")
    cap_hash = (capture_info or {}).get("hash", "-")
    last_err = None

    if api_key and active_candidates:
        for model_id in active_candidates:
            try:
                _log_vision(
                    f"Sending frame source={cap_src} size={img_kb:.1f}KB hash={cap_hash} "
                    f"mime={mime} model={model_id}"
                )
                t_api = _t.perf_counter()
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
                                    {"type": "text", "text": full_prompt},
                                    {
                                        "type": "image_url",
                                        "image_url": {"url": f"data:{mime};base64,{img_b64}"},
                                    },
                                ],
                            },
                        ],
                        "temperature": 0.4,
                    },
                    timeout=30,
                )
                if response.status_code in (402, 404, 429):
                    last_err = f"HTTP {response.status_code} ({model_id})"
                    _VISION_COOLDOWN[model_id] = now_v + _VISION_COOLDOWN_SEC
                    _log_vision(f"Model unavailable: {last_err} (cooldown={int(_VISION_COOLDOWN_SEC)}s)")
                    continue
                response.raise_for_status()
                data = response.json()
                reply = data["choices"][0]["message"]["content"].strip()
                api_ms = int((_t.perf_counter() - t_api) * 1000)
                _log_vision(f"OK source=api cap={cap_src} hash={cap_hash} model={model_id} elapsed_ms={api_ms} reply={reply[:140]!r}")
                return reply, "api · экран"
            except Exception as exc:
                last_err = f"{model_id}: {exc}"
                _log_vision(f"error source=api model={model_id} reason={exc}")

    # Фолбэк №1: локальная vision-модель в Ollama (если разрешена)
    if allow_local:
        local_reply = _ask_ollama_vision(full_prompt, sys_text, img_b64, config)
        if local_reply:
            return local_reply, "ollama · экран"

    # Фолбэк №2: честная сводка по реальным метаданным окон Niri/Windows без падения
    if isinstance(session_ctx, dict) and (session_ctx.get("active_window") or session_ctx.get("open_windows")):
        act = session_ctx.get("active_window") or "рабочий стол"
        wins = ", ".join((session_ctx.get("open_windows") or [])[:5])
        msg = f"Облачное зрение сейчас на лимите ({last_err or 'cooldown'}), но по окнам вижу: сейчас открыто {act}."
        if wins:
            msg += f" На фоне также: {wins}."
        _log_vision(f"fallback source=windows active={act!r} reason={last_err or 'local_disabled_or_unavailable'}")
        return msg, "windows · окна"

    _log_vision(f"error source=none reason={last_err or 'vision_unavailable'}")
    return f"Не получилось рассмотреть экран: {last_err or 'все vision-модели на лимите'}", "none"


def ask_ollama(messages, config):
    """Запрос в локальную нейросеть Ollama (работает без интернета)."""
    url = config["local"]["url"]
    model = config["local"]["model"]
    num_pred = int(config.get("performance", {}).get("num_predict", 180))

    try:
        response = requests.post(
            url,
            json={
                "model": model,
                "messages": messages,
                "stream": False,
                "keep_alive": "30m",
                "options": {"temperature": 0.6, "num_predict": num_pred},
            },
            timeout=60,
        )
        response.raise_for_status()
        data = response.json()
        return data["message"]["content"].strip()
    except requests.Timeout as exc:
        _log_brain(f"ollama_timeout model={model} err={exc}")
        raise
    except requests.RequestException as exc:
        _log_brain(f"ollama_http_error model={model} err={exc}")
        raise


def ask_ollama_stream(messages, config):
    """Стриминг ответа из локальной Ollama по кусочкам (для мгновенной озвучки первой фразы)."""
    url = config["local"]["url"]
    model = config["local"]["model"]
    num_pred = int(config.get("performance", {}).get("num_predict", 180))

    try:
        with requests.post(
            url,
            json={
                "model": model,
                "messages": messages,
                "stream": True,
                "keep_alive": "30m",
                "options": {"temperature": 0.6, "num_predict": num_pred},
            },
            stream=True,
            timeout=60,
        ) as response:
            response.raise_for_status()
            for raw_line in response.iter_lines(decode_unicode=True):
                if not raw_line:
                    continue
                try:
                    chunk = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                token = chunk.get("message", {}).get("content", "")
                if token:
                    yield token
                if chunk.get("done"):
                    break
    except requests.Timeout as exc:
        _log_brain(f"ollama_stream_timeout model={model} err={exc}")
        raise
    except requests.RequestException as exc:
        _log_brain(f"ollama_stream_error model={model} err={exc}")
        raise


def is_ollama_online(config):
    """Быстро проверяет, запущена ли Ollama."""
    try:
        r = requests.get("http://localhost:11434/api/tags", timeout=1.5)
        return r.ok
    except requests.RequestException:
        return False


def unload_ollama_models(reason="game_started"):
    """Выгружает загруженные модели Ollama из VRAM (keep_alive: 0), чтобы не просаживать FPS в играх."""
    unloaded = []
    try:
        ps = requests.get("http://127.0.0.1:11434/api/ps", timeout=1.5)
        if not ps.ok:
            return unloaded
        models = [m.get("name") for m in ps.json().get("models", []) if m.get("name")]
        for mname in models:
            try:
                requests.post(
                    "http://127.0.0.1:11434/api/generate",
                    json={"model": mname, "prompt": "", "keep_alive": 0, "stream": False},
                    timeout=2.5,
                )
                unloaded.append(mname)
            except requests.RequestException:
                pass
        if unloaded:
            _log_brain(f"vram_release reason={reason} unloaded={unloaded}")
    except requests.RequestException:
        pass
    return unloaded


def ask_hybrid(messages, config):
    """
    Возвращает кортеж (ответ_текстом, источник).
    источник: "api", "api (игра)", "local", или "none".
    """
    mode = config.get("mode", "auto")

    if mode == "api":
        try:
            return ask_api(messages, config), "api"
        except Exception as exc:
            _log_brain(f"hybrid_fail mode=api reason={type(exc).__name__}: {exc}")
            return (
                "Облачный API сейчас недоступен (проверь ключ в config.json или интернет).",
                "none",
            )

    if mode == "local":
        try:
            return ask_ollama(messages, config), "local"
        except Exception as exc:
            _log_brain(f"hybrid_fail mode=local reason={type(exc).__name__}: {exc}")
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
            except Exception as api_exc:
                _log_brain(f"hybrid_fallback mode=auto game={game!r} api_failed={type(api_exc).__name__}: {api_exc}")
                try:
                    return ask_ollama(messages, config), "local"
                except Exception as loc_exc:
                    _log_brain(f"hybrid_fail mode=auto game={game!r} local_failed={type(loc_exc).__name__}: {loc_exc}")
        # Если НЕ в игре → сначала local Ollama, потом fallback на API
        else:
            try:
                return ask_ollama(messages, config), "local"
            except Exception as loc_exc:
                _log_brain(f"hybrid_fallback mode=auto local_failed={type(loc_exc).__name__}: {loc_exc}")
                try:
                    return ask_api(messages, config), "api"
                except Exception as api_exc:
                    _log_brain(f"hybrid_fail mode=auto api_failed={type(api_exc).__name__}: {api_exc}")

        return (
            "Пока не настроен ни API-ключ, ни локальная Ollama — поэтому свободную болтовню нечем обработать. "
            "Но быстрые команды («помощь», «громкость 30», «пауза», «запомни игру ...») работают уже сейчас!",
            "none",
        )

    return "Неизвестный режим мозга. Напиши: мозг auto / мозг api / мозг local", "none"
