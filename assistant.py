"""
Твоя гибридная ИИ-ассистентка (Урок 2).

Архитектура:
1) Быстрые локальные команды (громкость, пауза, время, память) — мгновенно и без нейросети.
2) Гибридный мозг (brain.py): облачный API (если есть ключ/интернет) + локальная Ollama (офлайн).
3) Долговременная память (memory.json): сама запоминает твои игры, музыку, хобби и заметки.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import requests

IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).parent
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))

from brain import (
    ask_hybrid,
    build_system_prompt,
    detect_running_game,
    get_api_key,
    is_ollama_online,
    load_config,
    save_config,
    summarize_habits,
)
from voice import listen, speak, stop_speaking

MEMORY_FILE = BASE_DIR / "memory.json"
ACTION_BLOCK_RE = re.compile(r"```action\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
ANY_CODE_BLOCK_RE = re.compile(r"```(?:json|action)?\s*.*?```", re.DOTALL | re.IGNORECASE)

APP_ALIASES = {
    "discord": ("discord", "Discord"),
    "дискорд": ("discord", "Discord"),
    "дс": ("discord", "Discord"),
    "kitty": ("kitty", "терминал"),
    "терминал": ("kitty", "терминал"),
    "terminal": ("kitty", "терминал"),
    "консоль": ("kitty", "терминал"),
    "alacritty": ("alacritty", "терминал Alacritty"),
    "wezterm": ("wezterm", "терминал WezTerm"),
    "foot": ("foot", "терминал Foot"),
    "konsole": ("konsole", "терминал Konsole"),
    "китти": ("kitty", "терминал"),
    "epic": ("EpicGamesLauncher", "Epic Games Launcher"),
    "epic games": ("EpicGamesLauncher", "Epic Games Launcher"),
    "epic games launcher": ("EpicGamesLauncher", "Epic Games Launcher"),
    "эпик": ("EpicGamesLauncher", "Epic Games Launcher"),
    "эпик геймс": ("EpicGamesLauncher", "Epic Games Launcher"),
    "firefox": ("firefox", "Firefox"),
    "фаерфокс": ("firefox", "Firefox"),
    "браузер": ("firefox", "браузер"),
    "chromium": ("chromium", "Chromium"),
    "chrome": ("chromium", "Chromium"),
    "хром": ("chromium", "Chromium"),
    "steam": ("steam", "Steam"),
    "стим": ("steam", "Steam"),
    "telegram": ("Telegram", "Telegram"),
    "телеграм": ("Telegram", "Telegram"),
    "телега": ("Telegram", "Telegram"),
    "тг": ("Telegram", "Telegram"),
    "spotify": ("spotify", "Spotify"),
    "спотифай": ("spotify", "Spotify"),
    "спотик": ("spotify", "Spotify"),
    "споти": ("spotify", "Spotify"),
    "dolphin": ("dolphin", "файловый менеджер"),
    "проводник": ("dolphin", "файловый менеджер"),
    "файлы": ("dolphin", "файловый менеджер"),
    "obs": ("obs", "OBS Studio"),
    "обс": ("obs", "OBS Studio"),
    "code": ("code", "VS Code"),
    "vscode": ("code", "VS Code"),
    "pavucontrol": ("pavucontrol", "микшер звука"),
    "микшер": ("pavucontrol", "микшер звука"),
    "btop": ("kitty -e btop", "монитор системы"),
}

APP_ALIASES_WIN = {
    "discord": ("discord", "Discord"),
    "дискорд": ("discord", "Discord"),
    "дс": ("discord", "Discord"),
    "firefox": ("firefox", "Firefox"),
    "фаерфокс": ("firefox", "Firefox"),
    "браузер": ("msedge", "браузер"),
    "edge": ("msedge", "Edge"),
    "эдж": ("msedge", "Edge"),
    "chromium": ("chrome", "Chrome"),
    "chrome": ("chrome", "Chrome"),
    "хром": ("chrome", "Chrome"),
    "steam": ("steam", "Steam"),
    "стим": ("steam", "Steam"),
    "telegram": ("telegram", "Telegram"),
    "телеграм": ("telegram", "Telegram"),
    "телеграмм": ("telegram", "Telegram"),
    "телега": ("telegram", "Telegram"),
    "тг": ("telegram", "Telegram"),
    "spotify": ("spotify", "Spotify"),
    "спотифай": ("spotify", "Spotify"),
    "спотик": ("spotify", "Spotify"),
    "споти": ("spotify", "Spotify"),
    "проводник": ("explorer", "Проводник"),
    "explorer": ("explorer", "Проводник"),
    "файлы": ("explorer", "Проводник"),
    "терминал": ("wt", "Терминал"),
    "cmd": ("cmd", "Командная строка"),
    "powershell": ("powershell", "PowerShell"),
    "калькулятор": ("calc", "Калькулятор"),
    "calc": ("calc", "Калькулятор"),
    "блокнот": ("notepad", "Блокнот"),
    "notepad": ("notepad", "Блокнот"),
    "obs": ("obs64", "OBS Studio"),
    "обс": ("obs64", "OBS Studio"),
    "code": ("code", "VS Code"),
    "vscode": ("code", "VS Code"),
    "vs code": ("code", "VS Code"),
    "вс код": ("code", "VS Code"),
    "epic": ("EpicGamesLauncher", "Epic Games Launcher"),
    "epic games": ("EpicGamesLauncher", "Epic Games Launcher"),
    "epic games launcher": ("EpicGamesLauncher", "Epic Games Launcher"),
    "эпик": ("EpicGamesLauncher", "Epic Games Launcher"),
    "эпик геймс": ("EpicGamesLauncher", "Epic Games Launcher"),
}

PROTECTED_PROCESSES = {
    "mirel", "python", "python3", "niri", "waybar", "systemd", "dbus", "pipewire",
    "wireplumber", "ollama", "explorer.exe", "csrss", "winlogon", "dwm",
}

DANGEROUS_SHELL_PATTERNS = (
    r"\brm\s+-[^\n]*(?:r[^\n]*f|f[^\n]*r)[^\n]*(?:/\s*$|/\s|/\*|~|\$HOME|/etc\b|/usr\b|/var\b|/boot\b)",
    r"\brm\s+-r[^\n]*\s+/\s*$",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r"\bchmod\s+-R\s+777\s+/",
    r":\(\)\s*\{",
    r">\s*/dev/sd",
    r">\s*/dev/nvme",
)


def is_dangerous_shell_command(cmd_text):
    """Проверяет, совпадает ли строка с denylist опасных shell-команд."""
    cmd_str = str(cmd_text or "").strip()
    if not cmd_str:
        return False, ""
    for pat in DANGEROUS_SHELL_PATTERNS:
        if re.search(pat, cmd_str, flags=re.IGNORECASE):
            return True, pat
    return False, ""


# --- РАБОТА С ПАМЯТЬЮ ---

def load_memory():
    if not MEMORY_FILE.exists():
        for cand in (BASE_DIR / "memory.example.json", BUNDLE_DIR / "memory.example.json"):
            if cand.exists():
                shutil.copy2(cand, MEMORY_FILE)
                break
    with open(MEMORY_FILE, "r", encoding="utf-8") as file:
        return json.load(file)


def save_memory(memory):
    with open(MEMORY_FILE, "w", encoding="utf-8") as file:
        json.dump(memory, file, ensure_ascii=False, indent=2)


# --- ДЕЙСТВИЯ НА КОМПЬЮТЕРЕ ---

def run_cmd(command_list):
    try:
        subprocess.run(command_list, check=False)
    except FileNotFoundError:
        print(f"Не найдена программа: {command_list[0]}")


def notify(title, message):
    if IS_WINDOWS:
        ps = (
            "[reflection.assembly]::loadwithpartialname('System.Windows.Forms')|Out-Null;"
            "$n=New-Object System.Windows.Forms.NotifyIcon;"
            "$n.Icon=[System.Drawing.SystemIcons]::Information;"
            "$n.Visible=$true;"
            f"$n.ShowBalloonTip(4000,'{title}','{message}',[System.Windows.Forms.ToolTipIcon]::Info)"
        )
        subprocess.Popen(["powershell", "-NoProfile", "-Command", ps], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    run_cmd(["notify-send", title, message])


def _win_media_key(vk_code):
    """Нажимает мультимедийную клавишу Windows через user32.dll."""
    import ctypes
    ctypes.windll.user32.keybd_event(vk_code, 0, 0, 0)
    ctypes.windll.user32.keybd_event(vk_code, 0, 2, 0)


def set_volume(percent):
    percent = max(0, min(100, int(percent)))
    if IS_WINDOWS:
        try:
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

            devices = AudioUtilities.GetSpeakers()
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            volume = cast(interface, POINTER(IAudioEndpointVolume))
            volume.SetMasterVolumeLevelScalar(percent / 100.0, None)
        except Exception:
            for _ in range(50):
                _win_media_key(0xAE)
            for _ in range(percent // 2):
                _win_media_key(0xAF)
        return f"Поставила громкость на {percent}%."
    run_cmd(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{percent}%"])
    return f"Поставила громкость на {percent}%."


def has_active_player(preferred="spotify"):
    """Проверяет, есть ли сейчас запущенный музыкальный плеер для MPRIS (не браузер по умолчанию)."""
    if IS_WINDOWS:
        return True
    try:
        from adapters.audio import pick_mpris_player
        return pick_mpris_player(preferred) is not None
    except Exception:
        return False


def _spawn_detached(cmd):
    """Запускает внешнюю программу в фоне кроссплатформенно с актуальным env сессии."""
    kwargs = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if not IS_WINDOWS:
        from system_control import _build_session_env
        kwargs["start_new_session"] = True
        kwargs["env"] = _build_session_env()
    return subprocess.Popen(cmd, **kwargs)


def _log_cmd(branch, raw_text, detail=""):
    line = f"[cmd] branch={branch} | raw={raw_text!r} | {detail}"
    print(line, file=sys.stderr, flush=True)
    try:
        log_file = BASE_DIR / "mirel.log"
        with open(log_file, "a", encoding="utf-8") as lf:
            lf.write(f"[{datetime.now().strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def _win_process_running(proc_name):
    """Проверяет через tasklist, запущен ли процесс на Windows."""
    exe = proc_name if proc_name.lower().endswith(".exe") else f"{proc_name}.exe"
    try:
        res = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {exe}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
        out = res.stdout.lower()
        return exe.lower() in out
    except (OSError, subprocess.SubprocessError):
        return False


def _win_launch_target(cmd_str):
    """Надёжно находит и запускает приложение на Windows (exe-путь / URI / PATH)."""
    key = cmd_str.strip().lower()
    env = os.environ
    appdata = env.get("APPDATA", "")
    localappdata = env.get("LOCALAPPDATA", "")
    pf86 = env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    pf = env.get("ProgramFiles", r"C:\Program Files")

    known_paths = {
        "spotify": [
            Path(appdata) / "Spotify" / "Spotify.exe",
            Path(localappdata) / "Microsoft" / "WindowsApps" / "Spotify.exe",
        ],
        "telegram": [
            Path(appdata) / "Telegram Desktop" / "Telegram.exe",
            Path(localappdata) / "Programs" / "Telegram Desktop" / "Telegram.exe",
        ],
        "steam": [
            Path(pf86) / "Steam" / "steam.exe",
            Path(pf) / "Steam" / "steam.exe",
        ],
        "discord": [
            Path(localappdata) / "Discord" / "Update.exe",
        ],
        "obs64": [
            Path(pf) / "obs-studio" / "bin" / "64bit" / "obs64.exe",
        ],
        "chrome": [
            Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ],
        "firefox": [
            Path(pf) / "Mozilla Firefox" / "firefox.exe",
            Path(pf86) / "Mozilla Firefox" / "firefox.exe",
        ],
    }

    for cand in known_paths.get(key, []):
        if cand.exists():
            if key == "discord" and cand.name.lower() == "update.exe":
                subprocess.Popen([str(cand), "--processStart", "Discord.exe"])
                return f"{cand} --processStart Discord.exe"
            subprocess.Popen([str(cand)])
            return str(cand)

    uri_map = {"spotify": "spotify:", "steam": "steam:", "discord": "discord:", "telegram": "tg:"}
    exe_in_path = shutil.which(cmd_str)
    if exe_in_path:
        subprocess.Popen([exe_in_path])
        return exe_in_path
    if key in uri_map:
        os.startfile(uri_map[key])
        return uri_map[key]
    subprocess.Popen(f'start "" {cmd_str}', shell=True)
    return f"shell:{cmd_str}"


def _configured_music_player():
    try:
        cfg = load_config()
        val = str(cfg.get("apps", {}).get("music_player", "")).strip()
        if val:
            return val
    except Exception:
        pass
    return "spotify"


def _split_intent_clauses(raw_text):
    """Разбивает длинную голосовую/текстовую фразу на клаузы (не разрывая URL/URI)."""
    txt = re.sub(r"\s+", " ", str(raw_text or "").strip()).strip()
    if not txt:
        return []
    is_uri = bool(re.search(r"[a-zA-Z][a-zA-Z0-9+.-]{1,20}://", txt))
    if is_uri:
        return [txt]
    parts = [p.strip(" ,.!?;:-") for p in re.split(r"[.!?;]+|,\s*(?=(?:короче|кстати|итак|в\s+общем|а\s+теперь|теперь|ладно|ну)\b)", txt, flags=re.IGNORECASE)]
    clauses = [p for p in parts if p]
    return clauses or [txt]


def _normalize_intent_clause(clause):
    """Общая нормализация голосовой (Whisper) и текстовой реплики перед роутером интентов."""
    raw = re.sub(r"[.!?,:;\"'«»]+$", "", str(clause or "").strip()).strip()
    low = re.sub(r"\s+", " ", raw.lower().replace("ё", "е")).strip()
    for _ in range(5):
        prev = low
        low = re.sub(
            r"^(?:привет|здравствуй\w*|эй|слушай|так|ну(?:-?ка)?|короче|кстати|в\s+общем|итак|ладно|"
            r"пожалуйста|пожалуста|плиз|мне|быстро|можешь|сможешь|давай|мирел+[ьиюяе]?|мирэл+[ьиюяе]?|кира)\b[,:;\-\s]*",
            "",
            low,
        ).strip()
        if low == prev:
            break
    low = re.sub(r"\b(?:пожалуйста|пожалуста|плиз|обратно|быстро)\b", "", low)
    return re.sub(r"\s+", " ", low).strip()


def _parse_music_clause(raw_clause):
    low = _normalize_intent_clause(raw_clause)
    if not low:
        return None, ""

    # Не перехватываем вопросы/отрицания («почему не включают музыку», «ничего не включила»)
    if re.search(r"\b(?:не|ничего\s+не|нифига\s+не)\s+(?:включ\w*|работа\w*|игра\w*|запуст\w*|постав\w*)", low):
        return None, ""
    if re.match(r"^(?:открой|открыть|открываю|открывай)\s+", low):
        return None, ""

    if low in ("пауза", "стоп музыка", "поставь на паузу", "ставь на паузу", "на паузу", "останови музыку", "выключи музыку", "выруби музыку", "вырубаю музыку", "приостанови музыку", "стоп трек", "стоп песня"):
        return "pause_music", ""
    if low in ("продолжи", "продолжай", "продолжаю", "продолжи музыку", "продолжить музыку", "играй", "плей", "возобнови музыку", "сними с паузы"):
        return "resume_music", ""
    if low in ("дальше", "следующий", "следующий трек", "следующая песня", "скип", "переключи трек"):
        return "next", ""
    if low in ("назад", "предыдущий", "предыдущий трек", "предыдущая песня"):
        return "previous", ""

    music_verbs = r"(?:включ\w*|вруб\w*|постав\w*|ставь|ставлю|запуст\w*|запуска\w*|сыгра\w*)"
    music_nouns = r"(?:музык\w*|музл\w*|музычк\w*|музик\w*|песн\w*|трек\w*|трэк\w*|плейлист\w*|альбом\w*|групп\w*|подборк\w*|исполнител\w*)"

    if re.match(rf"^{music_verbs}\s+{music_nouns}$", low):
        return "play_music", ""

    m_music = re.match(rf"^{music_verbs}\s+{music_nouns}(?:\s+(.+))?$", low)
    if m_music:
        return "play_music", (m_music.group(1) or "").strip()

    # Любой запрос с явным упоминанием Spotify («включи кино звезда по имени солнце в спотифайне», «включи мияги в спотике»)
    if re.match(rf"^{music_verbs}\s+", low) and any(w in low for w in ("спотиф", "спотик", "споти", "spotify")):
        q = re.sub(rf"^{music_verbs}\s+", "", low).strip()
        if not re.match(r"^(?:спотиф\w*|спотик\w*|споти\w*|spotify)$", q):
            return "play_music", q

    # Суперкороткий формат без глагола: «спотик кино звезда по имени солнце», «в спотифайне фонк»
    m_short_sp = re.match(
        r"^(?:(?:в|во|на)\s+)?(?:спотифай\w*|спотиф\w*|спотик\w*|споти|spotify)\s+(.+)$",
        low,
    )
    if m_short_sp:
        q = m_short_sp.group(1).strip()
        if q and not any(w in q for w in ("закрой", "выключи", "сверни", "удали")):
            return "play_music", q

    if re.match(rf"^{music_verbs}\s+", low) and any(w in low for w in ("музык", "музл", "трек", "трэк", "песн", "плейлист", "альбом", "групп")):
        q = re.sub(rf"^{music_verbs}\s+", "", low).strip()
        return "play_music", q
    return None, ""


def parse_music_intent(raw_text):
    """
    Единый разбор музыкальных намерений для голоса (Whisper) и текста,
    включая составные реплики вроде «Я знаю, пацан. Короче, включаю музыку.».
    """
    res = _parse_music_clause(raw_text)
    if res[0]:
        return res
    clauses = _split_intent_clauses(raw_text)
    if len(clauses) > 1:
        for cl in reversed(clauses):
            res = _parse_music_clause(cl)
            if res[0]:
                return res
    return None, ""


_OPEN_LEAD_RE = re.compile(
    r"^(?:привет|здравствуй\w*|эй|слушай|так|ну(?:-?ка)?|а|короче|кстати|итак|ладно|в\s+общем|"
    r"давай(?:-?ка)?|пожалуйста|пожалуста|плиз|будь\s+добра|не\s+могла\s+бы\s+ты|можешь\s+ли\s+ты|"
    r"а\s+можешь|можешь|сможешь|хочу\s*,?\s*чтобы\s+ты|мне\s+надо|мирел+[ьиюяе]?|мирэл+[ьиюяе]?|миралет|мирельчик|кира|mirel+|kira)\b[,:;\-\s]*",
    flags=re.IGNORECASE,
)
_OPEN_VERB_RE = re.compile(
    r"^(?:открой|аткрой|коррой|открыть|открывай|открывайте|откройте|открываю|открываем|"
    r"запусти|запустить|запускай|запустите|запускаю|запускаем|"
    r"включи|включить|включай|включайте|включите|включаю|включаем|"
    r"вруби|врубить|врубай|врубайте|врубаю|покажи|показать|показывай)(?:-?ка)?\b[,:;\-\s]+(.+)$",
    flags=re.IGNORECASE,
)
_OPEN_TAIL_FILLER_RE = re.compile(
    r"^(?:пожалуйста|пожалуста|плиз|мне|сейчас|быстро|побыстрее|уже|просто|давай|"
    r"этот|это|эта|эту|тот|самый|самая|самую|вот|приложение|программу|программа|прогу|игру|лаунчер|сайт)\b[,:;\-\s]*",
    flags=re.IGNORECASE,
)
_OPEN_TRAIL_FILLER_RE = re.compile(
    r"[,:;\-\s]+(?:пожалуйста|пожалуста|плиз|быстро|побыстрее|сейчас|уже|давай)$",
    flags=re.IGNORECASE,
)
_NON_APP_OPEN_TARGETS = {
    "звук", "микрофон", "голос", "стрим", "мысли", "отклик", "демку", "демо",
    "экран", "весь экран", "глаз", "глаза", "рот", "секрет", "тайну", "душу",
    "окно", "это окно", "столы", "память", "статус", "музыку", "музло", "песню", "трек",
}


def _parse_open_clause(raw_clause):
    txt = re.sub(r"\s+", " ", str(raw_clause or "").strip()).strip()
    if not txt:
        return None
    low_full = txt.lower().replace("ё", "е")
    if any(w in low_full for w in ("музык", "музик", "музл", "песн", "трек", "трэк", "плейлист", "альбом", "групп")):
        return None
    if _parse_music_clause(txt)[0] == "play_music":
        return None
    if re.search(r"\b(?:не|ничего\s+не)\s+(?:откр\w*|запуст\w*|запуска\w*|включ\w*)", low_full):
        return None
    if re.search(r"\b(?:режим\s+(?:игры|отдыха|учебы|учёбы|наблюдателя|компаньона|стрима|отклика)|посмотри\s+экран|найди\s+в\s+гугле|погугли|загугли|напомни|таймер)\b", low_full):
        return None

    for _ in range(6):
        m_lead = _OPEN_LEAD_RE.match(txt)
        if not m_lead:
            break
        txt = txt[m_lead.end():].strip()

    m_verb = _OPEN_VERB_RE.match(txt)
    if not m_verb:
        return None

    verb_low = txt[:m_verb.start(1)].lower().strip(" ,:;-")
    tail = m_verb.group(1).strip()
    is_uri = bool(re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]{1,24}://|(?:spotify|mailto|tg|discord):)", tail))
    if not is_uri:
        tail = re.sub(r"^[,\s:;\"'«»\-]+|[.!?,:;\"'«»]+$", "", tail).strip()
        for _ in range(6):
            prev = tail
            tail = _OPEN_TAIL_FILLER_RE.sub("", tail).strip()
            tail = _OPEN_TRAIL_FILLER_RE.sub("", tail).strip()
            tail = re.sub(r"^[,\s:;\-]+|[,\s:;\-]+$", "", tail).strip()
            if tail == prev:
                break
        m_obj = re.match(r"^(?:файл|папку|папка|документ)\s+(.+)$", tail, flags=re.IGNORECASE)
        if m_obj and ("/" in m_obj.group(1) or "~" in m_obj.group(1) or "." in m_obj.group(1)):
            tail = m_obj.group(1).strip()

    if not tail:
        return None
    tail_low = tail.lower().replace("ё", "е")
    if tail_low in _NON_APP_OPEN_TARGETS:
        return None
    if verb_low.startswith("пока") and tail_low.split()[0] in ("как", "почему", "зачем", "где", "когда", "что", "кто", "себя", "мне", "нам"):
        return None
    return tail


def parse_open_intent(raw_text):
    """
    Единый разбор намерения запуска приложения, игры, URI, сайта или локального пути.
    Поддерживает голос (Whisper) и текст, составные фразы, любую пунктуацию и вежливые префиксы.
    """
    direct = _parse_open_clause(raw_text)
    if direct:
        return direct
    clauses = _split_intent_clauses(raw_text)
    if len(clauses) > 1:
        for cl in reversed(clauses):
            cand = _parse_open_clause(cl)
            if cand:
                return cand
    return None


def route_command_intent(raw_text):
    """
    Единый роутер интентов для voice / text / cli ДО обращения в LLM:
      - ("open_target", "<target>")
      - ("play_music" | "pause_music" | "resume_music" | "next" | "previous", "<query>")
      - (None, "")
    """
    open_q = parse_open_intent(raw_text)
    if open_q:
        return "open_target", open_q
    m_int, m_q = parse_music_intent(raw_text)
    if m_int:
        return m_int, m_q
    return None, ""


def media_action(action, intent_label=None):
    """Управляет локальным плеером (Linux-first: MPRIS + запуск плеера из конфига/алиасов с отложенным play)."""
    act = str(action or "play-pause").strip().lower()
    if act in ("play_music", "resume_music", "resume"):
        mpris_act = "play"
    elif act == "pause_music":
        mpris_act = "pause"
    else:
        mpris_act = act
    intent_name = intent_label or act

    if IS_WINDOWS:
        if mpris_act in ("play", "play-pause") and not _win_process_running("Spotify.exe") and not _win_media_title():
            try:
                launched = _win_launch_target("spotify")
                _log_cmd("media_action", intent_name, f"started Spotify ({launched}) rc=0")
                return "Spotify не был запущен — открываю Spotify!"
            except Exception as exc:
                _log_cmd("media_action", intent_name, f"failed to start Spotify: {exc} rc=1")
        vk_map = {"play": 0xB3, "pause": 0xB3, "play-pause": 0xB3, "next": 0xB0, "previous": 0xB1}
        if mpris_act in vk_map:
            _win_media_key(vk_map[mpris_act])
        _log_cmd("media_action", intent_name, f"sent Windows VK_MEDIA ({mpris_act}) rc=0")
        if mpris_act == "next":
            return "Включаю следующий трек."
        if mpris_act == "previous":
            return "Возвращаю предыдущий трек."
        return "Ставлю на паузу." if mpris_act == "pause" else "Включаю музыку."

    from adapters.audio import _log_music, _mpris_env, list_mpris_players, mpris_command, pick_mpris_player
    from system_control import resolve_app_command

    preferred = _configured_music_player()
    all_players = list_mpris_players()
    player = pick_mpris_player(preferred)
    dbus_addr = _mpris_env().get("DBUS_SESSION_BUS_ADDRESS", "")
    _log_music(f"route intent={intent_name} mpris_act={mpris_act} preferred={preferred} players={all_players!r} picked={player} dbus={dbus_addr!r}")
    if player:
        ok, rc, detail = mpris_command(mpris_act, player=player)
        _log_music(f"exec intent={intent_name} player={player} action={mpris_act} rc={rc} ok={ok} detail={detail!r}")
        _log_cmd("media_action", intent_name, f"player={player} mpris={mpris_act} rc={rc}")
        if not ok:
            return f"Не получилось управлять плеером {player} (код {rc})."
        if mpris_act == "next":
            return "Включаю следующий трек."
        if mpris_act == "previous":
            return "Возвращаю предыдущий трек."
        if mpris_act == "pause":
            return "Ставлю музыку на паузу."
        return "Включаю музыку."

    # Активного музыкального MPRIS-плеера нет: на play/resume запускаем плеер из конфига/алиасов и с задержкой жмём play
    if mpris_act in ("play", "play-pause"):
        parts, friendly, source = resolve_app_command(preferred, cmd_hint=preferred, friendly=preferred)
        if not parts:
            _log_music(f"intent={intent_name} player={preferred} status=not_installed source={source} rc=127")
            _log_cmd("media_action", intent_name, f"player={preferred} not found rc=127")
            return f"Не нашла музыкальный плеер ({preferred}). Установи его или укажи apps.music_player в config.json."
        try:
            proc = _spawn_detached(parts)
            _log_music(f"intent={intent_name} player_spawned={parts!r} pid={proc.pid} source={source} rc=0")
        except Exception as exc:
            _log_music(f"intent={intent_name} player_spawn_failed={parts!r} err={exc!r} rc=1")
            return f"Не удалось запустить {friendly}: {exc}"

        def _delayed_play():
            import time as _t
            for _ in range(10):
                _t.sleep(0.45)
                pl = pick_mpris_player(preferred)
                if pl:
                    ok, rc, detail = mpris_command("play", player=pl)
                    _log_music(f"intent={intent_name} delayed_play player={pl} rc={rc} ok={ok} detail={detail!r}")
                    return
            _log_music(f"intent={intent_name} delayed_play timeout waiting for MPRIS player={preferred}")

        threading.Thread(target=_delayed_play, daemon=True).start()
        return f"Запускаю {friendly} и включаю музыку!"

    _log_music(f"intent={intent_name} player=none action={mpris_act} rc=1 (no active player)")
    return "Сейчас не запущен ни один музыкальный плеер."


def play_music_query(query, raw_text=""):
    """Ищет и открывает музыку (приоритет: локальный Spotify; в браузер/YouTube Music только если явно попросили)."""
    combined = f"{raw_text} {query}".lower()
    want_browser_yt = any(w in combined for w in ("в браузере", "браузер", "на ютубе", "в ютубе", "ютуб", "youtube", "yt music", "yt"))

    q = str(query).strip()
    q = re.sub(
        r"\b(?:в|во|на)\s+(?:спотифай\w*|спотиф\w*|спотик\w*|споти\w*|spotify|ютуб\w*|youtube(?:\s+music)?|браузер\w*|yt(?:\s+music)?)\b",
        "",
        q,
        flags=re.IGNORECASE,
    )
    q = re.sub(
        r"\b(?:любую|любой|что[- ]нибудь|какую[- ]нибудь|на\s+твой\s+вкус|пожалуйста|мне|"
        r"музыку|музыка|трек|песню|песня|плейлист\w*|альбом\w*|групп\w*|подборк\w*|исполнител\w*|следующую|дальше)\b",
        "",
        q,
        flags=re.IGNORECASE,
    )
    q = re.sub(r"\s+", " ", q).strip(" ,.!?;:-")

    if want_browser_yt:
        if q:
            url = f"https://music.youtube.com/search?q={quote(q)}"
            _open_uri(url)
            _log_cmd("play_music_query", raw_text, f"explicit browser/YT Music: {url}")
            return f"Открываю поиск на YouTube Music: {q}."
        url = "https://music.youtube.com"
        _open_uri(url)
        _log_cmd("play_music_query", raw_text, f"explicit browser/YT Music home: {url}")
        return "Открываю YouTube Music в браузере."

    # Приоритет №1: локальный Spotify!
    if not q:
        _log_cmd("play_music_query", raw_text, "empty query -> local media_action(play)")
        return media_action("play", intent_label="play_music")

    sp_player = None
    if not IS_WINDOWS:
        try:
            from adapters.audio import pick_mpris_player
            from system_control import resolve_app_command
            sp_player = pick_mpris_player("spotify")
            if not sp_player:
                parts, _, _ = resolve_app_command("spotify", cmd_hint="spotify", friendly="Spotify")
                if parts:
                    _spawn_detached(parts)
                    import time as _t
                    for _ in range(10):
                        _t.sleep(0.5)
                        sp_player = pick_mpris_player("spotify")
                        if sp_player:
                            _t.sleep(1.5)
                            break
        except Exception:
            pass

    uri = f"spotify:search:{quote(q)}"
    try:
        opened_via_mpris = False
        if not IS_WINDOWS and sp_player:
            try:
                res = subprocess.run(
                    ["playerctl", "-p", sp_player, "open", uri],
                    capture_output=True, text=True, timeout=3, check=False,
                )
                opened_via_mpris = (res.returncode == 0)
            except Exception:
                opened_via_mpris = False
        if not opened_via_mpris:
            _open_uri(uri)

        if not IS_WINDOWS:
            def _focus_and_play():
                import time as _t
                _focus_niri_window("spotify")
                _t.sleep(1.0)
                xdotool = shutil.which("xdotool")
                playerctl = shutil.which("playerctl")
                if not xdotool or not playerctl:
                    return
                try:
                    wids = subprocess.run([xdotool, "search", "--name", "Spotify"], capture_output=True, text=True, timeout=2, check=False).stdout.splitlines()
                    best_wid, best_w, best_area = None, 0, 0
                    for wid in wids:
                        wid = wid.strip()
                        if not wid:
                            continue
                        geom = subprocess.run([xdotool, "getwindowgeometry", wid], capture_output=True, text=True, timeout=2, check=False).stdout
                        m = re.search(r"Geometry:\s*(\d+)x(\d+)", geom)
                        if m:
                            ww, hh = int(m.group(1)), int(m.group(2))
                            if ww * hh > best_area:
                                best_area, best_wid, best_w = ww * hh, wid, ww
                    if not best_wid or best_w < 500:
                        _log_cmd("spotify_autoplay", raw_text, f"skipped: no main window found (wids={wids})")
                        return

                    p_name = sp_player or "spotify"
                    # 1) Top Result Play button (right sidebar closed ~0.79*w, open ~0.66*w), 2) double-click first song row
                    attempts = [
                        ("top_result_btn", [xdotool, "mousemove", "--window", best_wid, str(int(best_w * 0.79)), "165", "click", "1"]),
                        ("top_result_btn_sidebar", [xdotool, "mousemove", "--window", best_wid, str(int(best_w * 0.66)), "165", "click", "1"]),
                        ("first_track_dblclick", [xdotool, "mousemove", "--window", best_wid, str(int(best_w * 0.35)), "259", "click", "--repeat", "2", "--delay", "80", "1"]),
                    ]
                    for label, cmd in attempts:
                        _focus_niri_window("spotify")
                        subprocess.run(cmd, capture_output=True, timeout=2, check=False)
                        _t.sleep(0.65)
                        st = subprocess.run([playerctl, "-p", p_name, "status"], capture_output=True, text=True, timeout=2, check=False).stdout.strip()
                        if st.lower() == "playing":
                            title = subprocess.run([playerctl, "-p", p_name, "metadata", "xesam:title"], capture_output=True, text=True, timeout=2, check=False).stdout.strip()
                            _log_cmd("spotify_autoplay", raw_text, f"ok via={label} status={st} title={title!r}")
                            return
                    _log_cmd("spotify_autoplay", raw_text, "did not reach Playing state after all attempts")
                except Exception as exc:
                    _log_cmd("spotify_autoplay", raw_text, f"err={exc!r}")

            threading.Thread(target=_focus_and_play, daemon=True).start()
        _log_cmd("play_music_query", raw_text, f"opened Spotify URI: {uri} (mpris={opened_via_mpris})")
        return f"Включаю в Spotify: {q}."
    except Exception as exc:
        _log_cmd("play_music_query", raw_text, f"Spotify URI failed ({exc}), fallback open.spotify.com")
        _open_uri(f"https://open.spotify.com/search/{quote(q)}")
        return f"Открываю поиск в Spotify: {q}."


def _win_media_title():
    """Пытается получить заголовок играющего трека на Windows (Spotify/VLC/foobar2000)."""
    try:
        ps = (
            "Get-Process | Where-Object { $_.ProcessName -match 'Spotify|vlc|foobar2000' "
            "-and $_.MainWindowTitle -match '-' } | Select-Object -First 1 -ExpandProperty MainWindowTitle"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        title = res.stdout.strip()
        if res.returncode == 0 and title and title.lower() not in ("spotify", "spotify free", "spotify premium"):
            return title
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def now_playing():
    if IS_WINDOWS:
        title = _win_media_title()
        return title if title else "Сейчас ничего не играет."
    try:
        result = subprocess.run(
            ["playerctl", "metadata", "--format", "{{artist}} — {{title}}"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        track = result.stdout.strip()
        return track if track else "Сейчас ничего не играет."
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return "Не установлен playerctl."


def copy_to_clipboard(text):
    """Копирует текст в буфер обмена (Linux: wl-copy; Windows: clip)."""
    try:
        cmd = ["clip"] if IS_WINDOWS else ["wl-copy"]
        subprocess.run(cmd, input=text, text=True, check=False)
        return True
    except FileNotFoundError:
        return False


def _bring_browser_to_active_workspace():
    """На Niri переносит основное окно браузера на текущий активный стол и переводит на него фокус."""
    if IS_WINDOWS or not shutil.which("niri"):
        return
    try:
        import time as _t
        _t.sleep(0.28)
        ws_out = subprocess.run(["niri", "msg", "-j", "workspaces"], capture_output=True, text=True, timeout=1.5, check=False)
        win_out = subprocess.run(["niri", "msg", "-j", "windows"], capture_output=True, text=True, timeout=1.5, check=False)
        if ws_out.returncode != 0 or win_out.returncode != 0:
            return
        wss = json.loads(ws_out.stdout)
        wins = json.loads(win_out.stdout)
        active_ws = next((w for w in wss if w.get("is_focused") or w.get("is_active")), None)
        if not active_ws:
            return
        active_ws_id = active_ws.get("id")
        active_ws_idx = active_ws.get("idx")
        browsers = ("firefox", "chromium", "google-chrome", "brave", "zen", "vivaldi", "opera")
        # Предпочитаем окно браузера уже на текущем столе, иначе переносим основное на активный стол
        on_active = [w for w in wins if w.get("workspace_id") == active_ws_id and any(b in str(w.get("app_id", "")).lower() for b in browsers)]
        target = on_active[0] if on_active else next((w for w in wins if any(b in str(w.get("app_id", "")).lower() for b in browsers)), None)
        if not target:
            return
        wid = str(target.get("id"))
        if target.get("workspace_id") != active_ws_id and active_ws_idx is not None:
            subprocess.run(
                ["niri", "msg", "action", "move-window-to-workspace", "--window-id", wid, "--focus", "true", str(active_ws_idx)],
                timeout=1.5,
                check=False,
            )
        subprocess.run(["niri", "msg", "action", "focus-window", "--id", wid], timeout=1.5, check=False)
    except Exception:
        pass


def _open_uri(uri):
    if IS_WINDOWS:
        os.startfile(uri)
    else:
        from system_control import _spawn_detached_logged
        _spawn_detached_logged(["xdg-open", uri])
        if str(uri).startswith(("http://", "https://")):
            threading.Thread(target=_bring_browser_to_active_workspace, daemon=True).start()


def draft_message(platform, message_text, recipient=""):
    """
    Открывает Telegram / Discord, при наличии адресата находит чат (Ctrl+F / Ctrl+K),
    вставляет сообщение и отправляет (или использует Telethon, если настроен).
    """
    msg_txt = str(message_text or "").strip()
    rec_txt = str(recipient or "").strip()
    if not msg_txt:
        return "Не указан текст сообщения."

    copy_to_clipboard(msg_txt)
    plat = str(platform or "").lower()
    if "тг" in plat or "телег" in plat or "telegram" in plat:
        app_key, app_name, search_hk = "telegram", "Telegram", "ctrl+f"
        # Если настроен Telethon — отправляем напрямую через API
        if rec_txt:
            try:
                import telegram_send
                if telegram_send.is_configured():
                    ok, status = telegram_send.send_message(rec_txt, msg_txt)
                    if ok:
                        _log_cmd("send_chat_message", msg_txt, f"platform=telegram via=telethon target={rec_txt!r}")
                        return status
            except Exception:
                pass
    elif "дс" in plat or "дискорд" in plat or "discord" in plat:
        app_key, app_name, search_hk = "discord", "Discord", "ctrl+k"
    else:
        return f"Скопировала текст «{msg_txt}» в буфер обмена — просто вставь (Ctrl+V) куда нужно!"

    launch_app(app_key)

    def _auto_type_and_send():
        import time as _t
        from system_control import focus_window, send_hotkey, type_text_input
        _t.sleep(0.8)
        focus_window("vesktop" if app_key == "discord" else app_key)
        _t.sleep(0.35)
        if rec_txt:
            send_hotkey(search_hk)
            _t.sleep(0.28)
            type_text_input(rec_txt)
            _t.sleep(0.65)
            send_hotkey("Return")
            _t.sleep(0.35)
        res = type_text_input(msg_txt)
        _t.sleep(0.18)
        send_hotkey("Return")
        _log_cmd("send_chat_message", msg_txt, f"platform={app_key} recipient={rec_txt!r} type_res={res!r}")

    threading.Thread(target=_auto_type_and_send, daemon=True).start()
    if rec_txt:
        return f"Открываю {app_name}, ищу «{rec_txt}» и отправляю: «{msg_txt}»!"
    return f"Открываю {app_name} и отправляю в активный чат: «{msg_txt}»!"


def parse_draft_command(cmd, raw_text):
    """
    Разбирает команды отправки сообщений:
      - 'напиши в телеграм Деду Морозу: привет' -> ('telegram', 'привет', 'Деду Морозу')
      - 'напиши Деду Морозу в тг привет' -> ('telegram', 'привет', 'Деду Морозу')
      - 'напиши в дискорд погнали играть' -> ('discord', 'погнали играть', '')
    """
    raw = str(raw_text or "").strip()
    plat_re = r"(телеграм\w*|тг|telegram|дискорд\w*|дс|discord)"

    # Вариант 1: «напиши Деду Морозу в тг привет»
    m1 = re.match(
        rf"^(?:напиши|отправь|скинь)\s+(.+?)\s+(?:в|во)\s+{plat_re}[\s,:\-]+(.+)$",
        raw,
        flags=re.IGNORECASE,
    )
    if m1:
        return m1.group(2), m1.group(3).strip(), m1.group(1).strip()

    # Вариант 2: «напиши в телеграм Деду Морозу: привет» (с разделителем : или —)
    m2 = re.match(
        rf"^(?:напиши|отправь|скинь)\s+(?:в|во)\s+{plat_re}\s+([^:\-\u2014]+?)\s*[:\-\u2014]\s*(.+)$",
        raw,
        flags=re.IGNORECASE,
    )
    if m2:
        return m2.group(1), m2.group(3).strip(), m2.group(2).strip()

    # Вариант 3: «напиши в телеграм привет» (в активный открытый чат)
    m3 = re.match(
        rf"^(?:напиши|отправь|скинь)\s+(?:в|во)\s+{plat_re}[\s,:\-]+(.+)$",
        raw,
        flags=re.IGNORECASE,
    )
    if m3:
        return m3.group(1), m3.group(2).strip(), ""
    return None


def _focus_niri_window(app_hint):
    """Если окно программы уже открыто в Niri — выводит его на экран (поддерживает str или список hints)."""
    if IS_WINDOWS:
        return False
    raw_hints = [app_hint] if isinstance(app_hint, str) else list(app_hint or [])
    hints = []
    for h in raw_hints:
        s = re.sub(r"\.desktop$", "", str(h or "").strip().lower())
        if len(s) >= 2 and s not in hints:
            hints.append(s)
    if not hints:
        return False
    try:
        from system_control import _build_session_env
        env = _build_session_env()
        res = subprocess.run(
            ["niri", "msg", "-j", "windows"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
            env=env,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return False
        windows = json.loads(res.stdout)
        for hint in hints:
            for w in windows:
                app_id = str(w.get("app_id", "")).lower()
                title = str(w.get("title", "")).lower()
                if hint in app_id or hint in title:
                    wid = str(w.get("id"))
                    f_res = subprocess.run(
                        ["niri", "msg", "action", "focus-window", "--id", wid],
                        capture_output=True,
                        text=True,
                        timeout=1.5,
                        check=False,
                        env=env,
                    )
                    if f_res.returncode == 0:
                        return True
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    return False


def launch_app(raw_name, dry_run=False, input_source=None):
    """Запускает программу, игру, URI, сайт или локальный путь через единый резолвер open_target(query)."""
    from system_control import _log_sys, normalize_app_query, open_target, resolve_launch_target

    key = normalize_app_query(raw_name) or re.sub(r"[.!?,:;]+$", "", str(raw_name).strip()).strip().lower()
    aliases = APP_ALIASES_WIN if IS_WINDOWS else APP_ALIASES
    cmd_str, friendly = aliases.get(key, (key, str(raw_name).strip()))

    if IS_WINDOWS:
        res = resolve_launch_target(raw_name, cmd_hint=cmd_str, friendly=friendly)
        parts = res.get("cmd")
        friendly_res = res.get("friendly") or friendly
        source = res.get("source") or ""
        if res.get("ambiguous"):
            choices = ", ".join(res.get("candidates", []))
            _log_cmd("launch_app", raw_name, f"resolved=ambiguous choices={choices!r} source={source} rc=300")
            return f"Нашла несколько похожих программ: {choices}. Уточни, какую открыть?"
        if parts and parts[0].startswith("uri:"):
            uri = parts[0][4:]
            try:
                if not dry_run:
                    os.startfile(uri)
                _log_cmd("launch_app", raw_name, f"resolved={uri!r} source={source} rc=0")
                return f"Открываю {friendly_res}."
            except Exception as exc:
                _log_cmd("launch_app", raw_name, f"resolved={uri!r} source={source} rc=1 err={exc}")
                return f"Не удалось открыть {friendly_res}: {exc}"
        try:
            launched = (parts[0] if parts else cmd_str) if dry_run else _win_launch_target(parts[0] if parts else cmd_str)
            _log_cmd("launch_app", raw_name, f"resolved={launched!r} source={source} rc=0")
            return f"Открываю {friendly_res}."
        except Exception as exc:
            _log_cmd("launch_app", raw_name, f"resolved={cmd_str!r} source=win_fallback rc=1 err={exc}")
            return f"Не нашла программу {friendly_res}."

    res = resolve_launch_target(raw_name)
    # Если это установленное графическое приложение (не терминал и не файл/URI) и окно уже открыто в Niri — выводим его в фокус
    if (
        res.get("ok")
        and not dry_run
        and not res.get("is_terminal")
        and res.get("launch_method") in ("desktop", "flatpak", "path")
        and _focus_niri_window(res.get("focus_hints") or res.get("focus_hint"))
    ):
        src_part = f"input={input_source} " if input_source else ""
        _log_sys(
            f"open_target {src_part}query={raw_name!r} candidates={res['candidates'][:5]!r} "
            f"chosen=niri_focus:{(res.get('focus_hints') or [res.get('focus_hint')])[0]!r} "
            f"method={res['launch_method']} pid=0 rc=0"
        )
        return f"Показываю {res['friendly']}."

    return open_target(raw_name, dry_run=dry_run, input_source=input_source)["message"]


def close_app(raw_name):
    """Аккуратно закрывает приложение (Linux/Niri IPC -> pkill; Windows: tasklist + taskkill)."""
    key = re.sub(r"[.!?,:;]+$", "", str(raw_name).strip()).strip().lower()
    aliases = APP_ALIASES_WIN if IS_WINDOWS else APP_ALIASES
    cmd_str, friendly = aliases.get(key, (key, str(raw_name).strip()))
    proc_name = cmd_str.split()[0].lower()
    if any(p in proc_name for p in PROTECTED_PROCESSES) or len(proc_name) < 2:
        _log_cmd("close_app", raw_name, f"blocked protected process: {proc_name}")
        return f"Не буду закрывать {friendly} — это важный процесс."
    if not IS_WINDOWS:
        try:
            from system_control import close_niri_window, resolve_launch_target
            niri_msg = close_niri_window(raw_name)
            if niri_msg:
                _log_cmd("close_app", raw_name, f"Niri close-window: {niri_msg}")
                return niri_msg
            res_t = resolve_launch_target(raw_name)
            if res_t.get("ok") and res_t.get("chosen_target"):
                cand_proc = Path(str(res_t["chosen_target"])).stem.lower()
                if cand_proc and not any(p in cand_proc for p in PROTECTED_PROCESSES):
                    proc_name = cand_proc
                    friendly = res_t.get("friendly") or friendly
        except Exception:
            pass
    if IS_WINDOWS:
        exe = proc_name if proc_name.endswith(".exe") else f"{proc_name}.exe"
        if not _win_process_running(exe):
            _log_cmd("close_app", raw_name, f"Windows process {exe} not running in tasklist")
            return f"{friendly} сейчас не запущен (процесс {exe} не найден)."
        res = subprocess.run(["taskkill", "/IM", exe, "/F"], capture_output=True, text=True, check=False)
        still_up = _win_process_running(exe)
        if res.returncode == 0 and not still_up:
            _log_cmd("close_app", raw_name, f"Windows taskkill closed {exe}")
            return f"Закрыла {friendly}."
        err = (res.stderr or res.stdout or "").strip()
        _log_cmd("close_app", raw_name, f"Windows taskkill failed for {exe}: rc={res.returncode} {err}")
        return f"Нашла {friendly} ({exe}), но не удалось закрыть окно."
    res = subprocess.run(["pkill", "-if", proc_name], check=False)
    if res.returncode == 0:
        _log_cmd("close_app", raw_name, f"Linux pkill closed {proc_name}")
        return f"Закрыла {friendly}."
    _log_cmd("close_app", raw_name, f"Linux process {proc_name} not found")
    return f"{friendly} сейчас не запущен."


def open_url_or_search(target):
    """Открывает ссылку или поиск Google/YouTube в браузере."""
    val = str(target).strip()
    if not val:
        return "Не поняла, что открыть."
    if val.startswith(("http://", "https://")):
        url = val
        msg = "Открываю сайт."
    elif "." in val and " " not in val:
        url = f"https://{val}"
        msg = f"Открываю {val}."
    else:
        url = f"https://www.google.com/search?q={quote(val)}"
        msg = f"Ищу в интернете: {val}."
    _open_uri(url)
    return msg


def mute_target(target="sink", mode="toggle"):
    """Управляет отключением звука или микрофона."""
    if IS_WINDOWS:
        if target == "sink":
            _win_media_key(0xAD)
            return "Переключила звук."
        return "Управление микрофоном по кнопке пока только на Linux."
    node = "@DEFAULT_AUDIO_SINK@" if target == "sink" else "@DEFAULT_AUDIO_SOURCE@"
    arg = "1" if mode == "mute" else ("0" if mode == "unmute" else "toggle")
    run_cmd(["wpctl", "set-mute", node, arg])
    if target == "source":
        return "Переключила микрофон." if arg == "toggle" else ("Выключила микрофон." if arg == "1" else "Включила микрофон.")
    return "Переключила звук." if arg == "toggle" else ("Выключила звук." if arg == "1" else "Включила звук.")


def take_screenshot():
    """Делает скриншот всего экрана в папку Изображения и копирует путь."""
    pics = Path.home() / "Изображения"
    if not pics.exists():
        pics = Path.home() / "Pictures"
    pics.mkdir(parents=True, exist_ok=True)
    fname = pics / f"mirel_shot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
    if capture_screen(fname):
        notify("Мирель", f"Скриншот сохранён: {fname.name}")
        return f"Сделала скриншот и сохранила в {fname}."
    return "Не получилось сделать скриншот."


def run_niri_action(value):
    """Управляет окнами и рабочими столами Niri."""
    if IS_WINDOWS:
        return "Эта команда для оконного менеджера Niri на Linux."
    v = str(value).strip().lower()
    if v == "overview":
        run_cmd(["niri", "msg", "action", "toggle-overview"])
        return "Переключила обзор рабочих столов."
    if v == "fullscreen":
        run_cmd(["niri", "msg", "action", "fullscreen-window"])
        return "Переключила полный экран."
    if v == "close_window":
        run_cmd(["niri", "msg", "action", "close-window"])
        return "Закрыла активное окно."
    if v == "layout":
        run_cmd(["niri", "msg", "action", "switch-layout", "next"])
        return "Переключила раскладку клавиатуры."
    if v.startswith("ws:"):
        num = v.split(":", 1)[1].strip()
        if num.isdigit():
            run_cmd(["niri", "msg", "action", "focus-workspace", num])
            return f"Переключилась на рабочий стол {num}."
    return "Не поняла действие для Niri."


def get_system_info():
    """Собирает краткую сводку о нагрузке ПК: память, диск, нагрузка."""
    if IS_WINDOWS:
        total, used, free = shutil.disk_usage("C:\\")
        free_gb = free // (1024 ** 3)
        total_gb = total // (1024 ** 3)
        return f"На диске C: свободно {free_gb} ГБ из {total_gb} ГБ."
    parts = []
    try:
        mem_res = subprocess.run(["free", "-h"], capture_output=True, text=True, check=False)
        for line in mem_res.stdout.splitlines():
            if line.startswith("Mem:") or line.startswith("Память:"):
                cols = line.split()
                if len(cols) >= 3:
                    parts.append(f"ОЗУ занято {cols[2]} из {cols[1]}")
                break
    except OSError:
        pass
    try:
        df_res = subprocess.run(["df", "-h", "/"], capture_output=True, text=True, check=False)
        lines = df_res.stdout.splitlines()
        if len(lines) >= 2:
            cols = lines[1].split()
            if len(cols) >= 5:
                parts.append(f"на диске свободно {cols[3]} (занято {cols[4]})")
    except OSError:
        pass
    try:
        up_res = subprocess.run(["uptime", "-p"], capture_output=True, text=True, check=False)
        if up_res.stdout.strip():
            parts.append(f"работает {up_res.stdout.strip()}")
    except OSError:
        pass
    return "Система в порядке: " + ", ".join(parts) + "." if parts else "Не смогла прочитать статус системы."


def run_safe_shell(cmd_text):
    """Выполняет системную команду bash с фильтром от деструктивных операций и полным логированием."""
    from system_control import log_policy_block

    cmd_str = str(cmd_text).strip()
    if not cmd_str:
        return "Пустая команда."
    dangerous, pat = is_dangerous_shell_command(cmd_str)
    if dangerous:
        return log_policy_block("shell", cmd_str, f"matched dangerous pattern: {pat}")
    try:
        shell_cmd = (
            ["powershell", "-NoProfile", "-Command", cmd_str]
            if IS_WINDOWS
            else ["bash", "-lc", cmd_str]
        )
        res = subprocess.run(
            shell_cmd,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        out = (res.stdout or res.stderr or "").strip()
        if len(out) > 320:
            out = out[:320].rstrip() + "…"
        _log_cmd("shell", cmd_str, f"resolved={shell_cmd!r} rc={res.returncode} out={out[:120]!r}")
        if res.returncode == 0:
            return f"Готово: {out}" if out else "Команда выполнена успешно."
        return f"Команда завершилась с ошибкой (код {res.returncode}): {out or res.returncode}"
    except subprocess.TimeoutExpired:
        return "Команда выполнялась слишком долго, я её остановила."
    except Exception as exc:
        return f"Не получилось выполнить команду: {exc}"


def power_action(mode):
    """Управление питанием и блокировкой ПК."""
    m = str(mode).strip().lower()
    if IS_WINDOWS:
        if m == "lock":
            run_cmd(["rundll32.exe", "user32.dll,LockWorkStation"])
            return "Блокирую экран."
        if m == "sleep":
            run_cmd(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
            return "Перевожу компьютер в спящий режим."
        if m == "reboot":
            run_cmd(["shutdown", "/r", "/t", "0"])
            return "Перезагружаю компьютер."
        if m == "shutdown":
            run_cmd(["shutdown", "/s", "/t", "0"])
            return "Выключаю компьютер."
        return "Неизвестное действие питания."

    if m == "lock":
        subprocess.Popen(["swaylock"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return "Блокирую экран."
    if m == "sleep":
        run_cmd(["systemctl", "suspend"])
        return "Перевожу компьютер в спящий режим."
    if m == "reboot":
        from system_control import reboot_system
        return reboot_system()
    if m == "shutdown":
        run_cmd(["systemctl", "poweroff"])
        return "Выключаю компьютер."
    return "Неизвестное действие питания."


INSTALL_MAP_WIN = {
    "discord": "Discord.Discord",
    "дискорд": "Discord.Discord",
    "steam": "Valve.Steam",
    "стим": "Valve.Steam",
    "spotify": "Spotify.Spotify",
    "спотифай": "Spotify.Spotify",
    "telegram": "Telegram.TelegramDesktop",
    "телеграм": "Telegram.TelegramDesktop",
    "тг": "Telegram.TelegramDesktop",
    "firefox": "Mozilla.Firefox",
    "фаерфокс": "Mozilla.Firefox",
    "chrome": "Google.Chrome",
    "хром": "Google.Chrome",
    "vlc": "VideoLAN.VLC",
    "влс": "VideoLAN.VLC",
    "obs": "OBSStudio.OBSStudio",
    "обс": "OBSStudio.OBSStudio",
    "code": "Microsoft.VisualStudioCode",
    "vscode": "Microsoft.VisualStudioCode",
    "git": "Git.Git",
    "гит": "Git.Git",
    "7zip": "7zip.7zip",
    "winrar": "RARLab.WinRAR",
    "python": "Python.Python.3.12",
    "пайтон": "Python.Python.3.12",
    "nodejs": "OpenJS.NodeJS.LTS",
    "blender": "BlenderFoundation.Blender",
    "блендер": "BlenderFoundation.Blender",
}

INSTALL_MAP_LINUX = {
    "discord": "discord",
    "дискорд": "discord",
    "steam": "steam",
    "стим": "steam",
    "spotify": "spotify",
    "спотифай": "spotify",
    "telegram": "telegram-desktop",
    "телеграм": "telegram-desktop",
    "тг": "telegram-desktop",
    "firefox": "firefox",
    "фаерфокс": "firefox",
    "chromium": "chromium",
    "хром": "chromium",
    "vlc": "vlc",
    "влс": "vlc",
    "obs": "obs-studio",
    "обс": "obs-studio",
    "code": "code",
    "vscode": "code",
    "git": "git",
    "гит": "git",
    "btop": "btop",
    "htop": "htop",
    "blender": "blender",
    "блендер": "blender",
    "gimp": "gimp",
    "гимп": "gimp",
}


def install_app(raw_name, confirmed=False):
    """Устанавливает программу: на Linux сначала проверяет Arch Wiki + Arch Repos / AUR, затем ставит через pkexec/pacman или AUR."""
    name = str(raw_name).strip().lower()
    name = re.sub(r"^(?:пожалуйста|плиз|мне|программу|программа|прогу|пакет|приложение)\s+", "", name).strip()
    name = re.sub(r"[.!?,:;\"'«»]+$", "", name).strip()
    if not name or not re.match(r"^[a-zа-яё0-9@._\-\s+]{2,50}$", name):
        return "Не поняла название программы для установки."

    if IS_WINDOWS:
        pkg_id = INSTALL_MAP_WIN.get(name, name)
        cmd = f'winget install -e --id "{pkg_id}" --accept-package-agreements --accept-source-agreements'
        if pkg_id == name:
            cmd = f'winget install "{name}" --accept-package-agreements --accept-source-agreements'
        subprocess.Popen(["cmd", "/c", "start", "cmd", "/k", cmd])
        return f"Запустила установку {raw_name} через winget — следи за окном консоли."

    pkg = INSTALL_MAP_LINUX.get(name, name)
    if not re.match(r"^[a-z0-9@._\-+]+$", pkg):
        return f"Не нашла пакет для «{raw_name}» — попробуй написать английское название пакета."

    from adapters.arch_wiki import check_package_safety
    from system_control import _find_terminal_binary, _log_sys, log_policy_block, set_pending_destructive

    safety = check_package_safety(pkg)
    level = safety.get("level", "unknown")
    if level == "blocked":
        return log_policy_block("install_app", pkg, safety.get("reason", "заблокировано"))

    wiki_url = safety.get("wiki_url") or ""
    wiki_sum = safety.get("wiki_summary") or ""
    wiki_note = f" По Arch Wiki: {wiki_sum[:150]} ({wiki_url})" if wiki_url and wiki_sum else (f" Arch Wiki: {wiki_url}" if wiki_url else "")

    if level == "unknown":
        return f"Проверила в Arch и AUR — пакет «{pkg}» не найден.{wiki_note}".strip()

    if not safety.get("safe") and not confirmed:
        set_pending_destructive("install_app", pkg, f"install_app: {pkg}")
        return (
            f"Предупреждение перед установкой {pkg}: {safety.get('reason')}.{wiki_note} "
            "Если всё равно ставить — скажи «да, подтверждаю» или «нет, отмена»."
        )

    src_repo = safety.get("source", "pacman")
    if src_repo == "pacman" and shutil.which("pacman"):
        cmd = None
        method = ""
        # 1) Если у пользователя настроен sudo -n, используем его; иначе штатный графический Polkit (pkexec)
        try:
            sn = subprocess.run(["sudo", "-n", "pacman", "-V"], capture_output=True, timeout=2.0, check=False)
            if sn.returncode == 0:
                cmd = ["sudo", "-n", "pacman", "-S", "--noconfirm", "--needed", pkg]
                method = "sudo"
        except Exception:
            pass
        if cmd is None and shutil.which("pkexec"):
            cmd = ["pkexec", "pacman", "-S", "--noconfirm", "--needed", pkg]
            method = "pkexec"

        if cmd is not None:
            _log_sys(f"action=install_app pkg={pkg} level={level} method={method} status=starting")
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
                _log_sys(f"action=install_app pkg={pkg} method={method} rc={res.returncode}")
                if res.returncode == 0:
                    return f"Установила {pkg} ({safety.get('reason', 'pacman')}).{wiki_note}"
                if method == "pkexec" and res.returncode in (126, 127):
                    return f"Установка {pkg} отменена на запросе прав (Polkit).{wiki_note}"
                err_tail = (res.stderr or res.stdout or f"rc={res.returncode}").strip()[-240:]
                return f"Не удалось установить {pkg} ({method}, код {res.returncode}): {err_tail}.{wiki_note}"
            except subprocess.TimeoutExpired:
                _log_sys(f"action=install_app pkg={pkg} method={method} status=timeout")
                return f"Установка {pkg} заняла слишком много времени и была остановлена."
            except Exception as exc:
                _log_sys(f"action=install_app pkg={pkg} method={method} err={exc}")

    # AUR или фолбэк в терминал (paru / yay / pacman)
    helper = shutil.which("paru") or shutil.which("yay") if src_repo == "aur" else None
    if helper:
        install_cmd = f"{helper} -S --needed {pkg}; echo; read -p 'Нажми Enter чтобы закрыть...'"
    elif shutil.which("pacman"):
        install_cmd = f"sudo pacman -S --needed {pkg}; echo; read -p 'Нажми Enter чтобы закрыть...'"
    elif shutil.which("apt"):
        install_cmd = f"sudo apt install -y {pkg}; echo; read -p 'Нажми Enter чтобы закрыть...'"
    else:
        return f"Не нашла менеджер пакетов (pacman / paru / yay / apt).{wiki_note}"

    term = _find_terminal_binary()
    if term:
        args = [term, "-e", "bash", "-c", install_cmd] if "gnome-terminal" not in term else [term, "--", "bash", "-c", install_cmd]
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        _log_sys(f"action=install_app pkg={pkg} level={level} method=terminal:{Path(term).name}")
        return f"Проверила {pkg} ({safety.get('reason')}) и открыла терминал для установки — введи пароль.{wiki_note}"
    return f"Проверила {pkg} ({safety.get('reason')}). Выполни в терминале: sudo pacman -S {pkg}"


def write_code_file(value):
    """Создаёт файл с кодом в ~/MirelProjects/ (безопасно, без перезаписи системных файлов)."""
    if not isinstance(value, dict):
        return "Не поняла, какой файл создать."
    rel_path = str(value.get("path", "")).strip()
    content = str(value.get("content", ""))
    if not rel_path:
        return "Не указано имя файла."
    # Оставляем только безопасный путь внутри ~/MirelProjects
    base_dir = Path.home() / "MirelProjects"
    base_dir.mkdir(parents=True, exist_ok=True)
    target = (base_dir / rel_path.lstrip("/\\")).resolve()
    if base_dir.resolve() not in target.parents and target != base_dir.resolve():
        return "Можно сохранять файлы только внутри папки MirelProjects."
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"Создала файл с кодом: {target}."


def capture_screen(out_path, monitor="all", scale=0.75, jpeg_quality=75):
    """Делает скриншот всего экрана/монитора (Linux: grim; Windows: Pillow ImageGrab)."""
    from adapters.screen import capture_full_screen
    return capture_full_screen(out_path, monitor=monitor, scale=scale, jpeg_quality=jpeg_quality)


def check_project_errors():
    """Безопасная самодиагностика: проверяет синтаксис всех Python-файлов проекта."""
    if IS_FROZEN:
        return "Запущена собранная версия (.exe) — все модули уже скомпилированы!"
    project_dir = BASE_DIR
    errors = []
    for name in ("assistant.py", "brain.py", "voice.py", "worker.py", "mirel_3d.py", "game_player.py", "gui.py", "gui_gtk.py"):
        fpath = project_dir / name
        if not fpath.exists():
            continue
        res = subprocess.run(
            [sys.executable, "-m", "py_compile", str(fpath)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            errors.append(f"{name}: {res.stderr.strip()}")
    if not errors:
        return "Проверила все файлы проекта — синтаксических ошибок нет!"
    return "Нашла проблемы:\n" + "\n".join(errors) + "\n(Сама ничего не меняла — скажи, если нужно поправить.)"


def get_weather(city_query, city_label=None):
    """Берёт реальную погоду через бесплатный wttr.in (без API-ключа)."""
    try:
        url = f"https://wttr.in/{quote(city_query)}?format=j1&lang=ru"
        r = requests.get(url, timeout=5)
        r.raise_for_status()
        data = r.json()
        cur = data["current_condition"][0]
        temp = cur.get("temp_C", "?")
        feels = cur.get("FeelsLikeC", temp)
        wind = cur.get("windspeedKmph", "?")
        desc_ru = cur.get("lang_ru", [{}])[0].get("value", "").strip()
        if not desc_ru:
            desc_ru = cur.get("weatherDesc", [{}])[0].get("value", "").strip()
        place = city_label or city_query
        return f"В {place} сейчас {temp}°C (ощущается как {feels}°C), {desc_ru.lower()}, ветер {wind} км/ч."
    except Exception:
        return "Не получилось получить погоду — проверь интернет."


_timer_callback = None
_relative_reminder_handler = None


def set_timer_callback(cb):
    """Позволяет окну (worker.py) озвучивать и показывать сработавшие таймеры."""
    global _timer_callback
    _timer_callback = cb


def set_relative_reminder_handler(handler):
    """Подключает единый ReminderManager для однократного срабатывания таймеров/напоминаний."""
    global _relative_reminder_handler
    _relative_reminder_handler = handler


def start_timer(seconds, label="Время вышло!", name="Мирель"):
    """Запускает фоновый таймер/напоминание с защитой от повторного срабатывания."""
    seconds = max(1, int(seconds))

    if _relative_reminder_handler is not None:
        try:
            _relative_reminder_handler(seconds, label)
        except Exception:
            pass
    else:
        fire_lock = threading.Lock()
        fired = {"done": False}

        def _fire():
            with fire_lock:
                if fired["done"]:
                    return
                fired["done"] = True
            notify(name, f"⏰ {label}")
            if _timer_callback:
                try:
                    _timer_callback(label)
                except Exception:
                    pass

        t = threading.Timer(seconds, _fire)
        t.daemon = True
        t.start()

    if seconds >= 3600:
        mins = seconds // 60
        human = f"{mins // 60} ч" + (f" {mins % 60} мин" if mins % 60 else "")
    elif seconds >= 60:
        mins = seconds // 60
        secs = seconds % 60
        human = f"{mins} мин" + (f" {secs} сек" if secs else "")
    else:
        human = f"{seconds} сек"

    return f"Поставила напоминание на {human}: {label}."


def parse_timer_command(raw_text):
    """Разбирает «через минуту попить воды», «напомни через 10 минут ...», «таймер 30 сек»."""
    m = re.search(
        r"(?:таймер|напомн\w*(?:\s+мне)?(?:\s+через)?|напоминан\w*(?:\s+через)?)\s+(?:на\s+|через\s+)?(?:(\d+)\s*|одн\w*\s+)?(секунд\w*|сек|с|минут\w*|мин|м|час\w*|ч)\b(.*)",
        raw_text,
        flags=re.IGNORECASE,
    )
    if not m:
        m = re.search(
            r"\bчерез\s+(?:(\d+)\s*|одн\w*\s+)?(секунд\w+|минут\w+|час\w*)\b(.*)",
            raw_text,
            flags=re.IGNORECASE,
        )
    if not m:
        return None
    amount = int(m.group(1)) if m.group(1) else 1
    unit = m.group(2).lower()
    tail = m.group(3).strip(" ,.!—:-")
    tail = re.sub(r"^(?:что(?:бы)?|о\s+том\s*,?\s*что)\s+", "", tail, flags=re.IGNORECASE).strip(" ,.!—:-")

    if unit.startswith("с"):
        seconds = amount
    elif unit.startswith("ч"):
        seconds = amount * 3600
    else:
        seconds = amount * 60

    label = tail if tail else "время вышло!"
    return seconds, label


def parse_compact_timer(value):
    """Парсит формат '10m:текст' или '30s:текст' от нейросети."""
    raw = str(value).strip()
    if ":" in raw:
        dur_part, label = raw.split(":", 1)
        label = label.strip() or "время вышло!"
    else:
        dur_part, label = raw, "время вышло!"
    m = re.match(r"^(\d+)\s*([smhсмич])", dur_part.strip().lower())
    if not m:
        return None
    n = int(m.group(1))
    u = m.group(2)
    mult = 3600 if u in ("h", "ч") else (60 if u in ("m", "м") else 1)
    return n * mult, label


def current_artist():
    """Возвращает текущего исполнителя из playerctl (Linux) или заголовка окна плеера (Windows)."""
    if IS_WINDOWS:
        title = _win_media_title()
        if title and " - " in title:
            return title.split(" - ", 1)[0].strip() or None
        return None
    try:
        res = subprocess.run(
            ["playerctl", "metadata", "artist"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        artist = res.stdout.strip()
        return artist if (res.returncode == 0 and artist) else None
    except (OSError, subprocess.SubprocessError):
        return None


def is_action_allowed(act_type, user_text):
    """Защита от случайных/галлюцинированных action-блоков модели: проверяет, просил ли пользователь действие."""
    text = str(user_text or "").lower().replace("ё", "е")
    if act_type == "draft_message":
        return any(w in text for w in ("напиши", "отправь", "скинь", "перешли", "телеграм", "тг", "дискорд", "дс"))
    if act_type == "write_file":
        return any(w in text for w in ("напиши код", "создай файл", "создай скрипт", "сделай сайт", "сделай скрипт", "сохрани в файл", "код", "файл", "скрипт", "сайт", "программ", "html", "python"))
    if act_type == "install_app":
        return any(w in text for w in ("установи", "устанавливай", "установить", "скачай", "скачивай", "скачать", "поставь", "загрузи"))
    if act_type == "wiki_search":
        return any(w in text for w in ("вики", "wiki", "арч", "arch", "ошибк", "решени", "почему не работает", "как починить"))
    if act_type == "weather":
        return any(w in text for w in ("погод", "температур", "градус", "дожд", "снег", "на улице"))
    if act_type == "web_search":
        return any(w in text for w in ("найди", "поищи", "узнай", "что такое", "кто такой", "когда вышел", "патч", "новости", "погугли", "загугли"))
    if act_type == "github_patch":
        return any(w in text for w in ("гитхаб", "github", "патч", "пуш", "push", "залей", "выстав", "вылож", "обнов"))
    if act_type == "open_app":
        return any(
            w in text
            for w in (
                "открой", "открыть", "открывай", "открывайте",
                "запусти", "запустить", "запускай", "запускайте",
                "вруби", "врубай", "включи", "включай",
                "покажи", "зайди", "перейди", "поигра", "подруби", "вызови",
                "open", "launch", "start",
            )
        )
    if act_type == "close_app":
        return (
            any(
                w in text
                for w in (
                    "закрой", "закрыть", "закрывай", "закрывайте",
                    "выруби", "вырубай", "выключи", "выключай",
                    "убери", "останови", "прибей", "сбрось", "туши",
                    "close", "kill",
                )
            )
            or bool(re.search(r"\bкрой\b", text))
        )
    if act_type == "open_url":
        if any(w in text for w in ("музык", "песн", "трек")) and not any(
            w in text for w in ("в браузере", "ютуб", "youtube", "yt", "сайт")
        ):
            return False
        return any(
            w in text
            for w in (
                "открой", "открывай", "запусти", "запускай",
                "найди", "погугли", "загугли", "поищи", "глянь", "посмотри",
                "сайт", "ссылк", "ютуб", "твич", "google", "вики", "github", "http", ".ru", ".com", ".org",
            )
        )
    if act_type == "play_music":
        return any(w in text for w in ("включи", "включай", "вруби", "врубай", "поставь", "ставь", "найди", "сыграй", "запусти", "музык", "музон", "музл", "песн", "трек", "альбом"))
    if act_type == "media":
        return any(
            w in text
            for w in (
                "пауз", "стоп", "играй", "продолж", "включи", "включай", "музык", "музл",
                "трек", "дальше", "следующ", "назад", "предыдущ", "переключ", "скип",
            )
        )
    if act_type in ("set_volume", "mute_audio", "mute_mic"):
        return any(
            w in text
            for w in (
                "громк", "громче", "погромче", "тише", "потише", "тихо", "звук",
                "убавь", "прибавь", "увелич", "уменьш", "приглуш", "процент",
                "мут", "размут", "замут", "микрофон", "минимум", "максимум",
                "выключи звук", "включи звук",
            )
        )
    if act_type == "set_brightness":
        return any(w in text for w in ("ярк", "ярче", "темнее", "экран", "подсветк"))
    if act_type == "screenshot":
        return any(w in text for w in ("скрин", "скриншот", "сфоткай", "снимок экрана"))
    if act_type == "niri":
        return any(w in text for w in ("окно", "окна", "стол", "обзор", "полный экран", "фуллскрин", "раскладк", "воркспейс"))
    if act_type == "system_info":
        return any(w in text for w in ("систем", "озу", "памят", "диск", "место", "нагруз", "пк", "комп", "процессор", "температур", "аптайм", "характеристик"))
    if act_type == "shell":
        return (
            is_dangerous_shell_command(text)[0]
            or any(
                w in text
                for w in (
                    "выполни", "запусти", "сделай", "удали", "почист", "обнови", "проверь",
                    "перезапусти", "команд", "терминал", "скачай", "покажи", "выведи",
                    "какой", "сколько", "статус", "лог", "верси", "папк", "файл", "процесс",
                    "rm ", "sudo ", "git ", "ls ", "cat ", "df ", "pwd",
                )
            )
        )
    if act_type in ("power", "reboot_system"):
        return any(w in text for w in ("заблокируй", "блокируй", "спящ", "усыпи", "выключи комп", "выключи пк", "перезагрузи", "перезапусти", "ребут", "reboot"))
    if act_type in ("focus_window", "minimize_window"):
        return any(w in text for w in ("окно", "сверни", "переключи", "разверни", "покажи", "фокус", "браузер", "игру", "дискорд", "дс", "стим", "спотик"))
    if act_type in ("hotkey", "type_text"):
        return any(w in text for w in ("нажми", "комбинац", "хоткей", "введи", "напечатай", "напиши", "ctrl", "alt", "win", "tab"))
    if act_type in ("mouse_move", "mouse_click", "computer_use"):
        return any(w in text for w in ("мышк", "курсор", "клик", "нажми", "экран", "сделай", "зайди", "найди", "открой"))
    if act_type in ("clipboard_get", "clipboard_set"):
        return any(w in text for w in ("буфер", "скопируй", "в буфере", "clipboard"))
    if act_type == "set_output_device":
        return any(w in text for w in ("устройство", "наушник", "колонк", "вывод звука", "динамик"))
    if act_type in ("open_path", "create_path", "move_path", "rename_path", "read_path", "delete_path"):
        return any(w in text for w in ("файл", "папк", "директори", "путь", "создай", "перемест", "переимен", "прочитай", "открой", "удали"))
    if act_type in ("list_processes", "kill_process"):
        return any(w in text for w in ("процесс", "диспетчер", "убей", "заверши", "принудительно", "висит", "завис"))
    if act_type and act_type.startswith("remember_"):
        return any(
            w in text
            for w in ("запомни", "люблю", "нравится", "играю", "слушаю", "увлекаюсь", "хобби", "зовут", "меня ")
        )
    if act_type == "notify":
        return any(w in text for w in ("напомни", "уведом"))
    if act_type == "timer":
        return any(w in text for w in ("таймер", "напомни", "через", "минут", "секунд"))
    return False


_UNSOLICITED_ACTION_SENTINEL = "__UNSOLICITED_ACTION_IGNORED__"


def execute_ai_action(action, memory, user_text=""):
    """Выполняет действие с защитой: разделяет реальный блок политики безопасности и лишний action-блок модели."""
    from system_control import log_policy_block

    act_type = action.get("type")
    value = action.get("value")
    name = memory["assistant_name"]

    # Сначала ловим реально опасные shell-команды (denylist), не маскируя их под allowlist
    if act_type == "shell" and value and is_dangerous_shell_command(value)[0]:
        return run_safe_shell(value)

    # Если модель при открытии терминала выдала shell вместо open_app — аккуратно переводим в launch_app
    if act_type == "shell" and str(value or "").strip().lower() in (
        "kitty", "alacritty", "wezterm", "foot", "konsole", "gnome-terminal", "xterm", "terminal", "терминал",
    ) and any(w in user_text.lower() for w in ("открой", "запусти", "терминал", "консоль")):
        _log_cmd("action_redirect", user_text, f"redirected shell={value!r} -> open_app")
        return launch_app(str(value))

    if user_text and not is_action_allowed(act_type, user_text):
        _log_cmd(
            "action_ignored",
            user_text,
            f"act={act_type} target={value!r} status=ignored_unsolicited rc=0 reason='unsolicited_llm_action'",
        )
        return _UNSOLICITED_ACTION_SENTINEL

    if act_type == "set_volume" and value is not None:
        percent = max(0, min(100, int(value)))
        set_volume(percent)
        return f"Ставлю громкость {percent}%."
    elif act_type == "mute_audio":
        return mute_target("sink", str(value or "toggle"))
    elif act_type == "mute_mic":
        return mute_target("source", str(value or "toggle"))
    elif act_type == "media" and value in ("play", "pause", "play-pause", "next", "previous"):
        return media_action(value, intent_label=f"ai_media:{value}")
    elif act_type == "play_music" and value:
        return play_music_query(value, raw_text=user_text)
    elif act_type == "notify" and value:
        notify(name, str(value))
        return f"Отправила уведомление: {value}."
    elif act_type == "timer" and value:
        parsed = parse_compact_timer(value)
        if parsed:
            return start_timer(parsed[0], parsed[1], name=name)
        return None
    elif act_type == "draft_message" and isinstance(value, dict):
        return draft_message(
            str(value.get("platform", "telegram")),
            str(value.get("text", "")),
            recipient=str(value.get("recipient", "") or value.get("to", "")),
        )
    elif act_type == "write_file" and value:
        return write_code_file(value)
    elif act_type == "install_app" and value:
        return install_app(value)
    elif act_type == "wiki_search" and value:
        from adapters.arch_wiki import diagnose_error_with_wiki
        return diagnose_error_with_wiki(str(value))["summary"]
    elif act_type == "weather":
        from adapters.web_tools import get_weather_info
        city = str(value or "").strip() or memory.get("user", {}).get("city") or "Kyiv"
        return get_weather_info(city)["text"]
    elif act_type == "web_search" and value:
        from adapters.web_tools import search_web_facts
        res = search_web_facts(str(value))
        return res["text"] if res.get("ok") else open_url_or_search(str(value))
    elif act_type == "github_patch":
        from system_control import publish_github_patch
        return publish_github_patch(str(value or ""))
    elif act_type == "mouse_move" and isinstance(value, dict):
        from adapters.computer_use import move_mouse
        ok, msg = move_mouse(value.get("x", 0), value.get("y", 0))
        return msg if ok else f"Не получилось подвинуть мышь: {msg}"
    elif act_type == "mouse_click":
        from adapters.computer_use import click_mouse, vision_click_element
        if isinstance(value, dict) and value.get("target") and (value.get("x") is None or value.get("y") is None):
            from brain import load_config
            ok, msg = vision_click_element(
                str(value.get("target")),
                load_config(),
                memory=memory,
                button=value.get("button", "left"),
                double=bool(value.get("double", False)),
            )
        elif isinstance(value, dict):
            ok, msg = click_mouse(value.get("x"), value.get("y"), button=value.get("button", "left"), double=bool(value.get("double", False)))
        else:
            ok, msg = click_mouse()
        return msg if ok else f"Не получилось кликнуть: {msg}"
    elif act_type == "open_app" and value:
        return launch_app(value)
    elif act_type == "close_app" and value:
        return close_app(value)
    elif act_type == "open_url" and value:
        return open_url_or_search(value)
    elif act_type == "screenshot":
        return take_screenshot()
    elif act_type == "niri" and value:
        return run_niri_action(value)
    elif act_type == "system_info":
        return get_system_info()
    elif act_type == "shell" and value:
        return run_safe_shell(value)
    elif act_type == "reboot_system":
        from system_control import run_extended_action
        return run_extended_action("reboot_system", value or "reboot")
    elif act_type == "power" and value:
        from system_control import _needs_confirm, set_pending_destructive, _result
        if _needs_confirm("power", value):
            set_pending_destructive("power", value, f"power: {value}")
            return _result(True, f"Подтверди команду питания ({value}): скажи «да, подтверждаю» или «нет, отмена».", "power", "awaiting_confirm")
        return power_action(value)
    elif act_type in (
        "focus_window", "minimize_window", "hotkey", "type_text",
        "clipboard_get", "clipboard_set", "set_output_device", "set_brightness",
        "open_path", "create_path", "move_path", "rename_path",
        "read_path", "delete_path", "list_processes", "kill_process",
    ):
        from system_control import run_extended_action
        return run_extended_action(act_type, value)
    elif act_type == "remember_game" and value:
        if value not in memory["user"]["games"]:
            memory["user"]["games"].append(str(value))
            save_memory(memory)
        return f"Запомнила игру: {value}."
    elif act_type == "remember_music" and value:
        if value not in memory["user"]["music"]:
            memory["user"]["music"].append(str(value))
            save_memory(memory)
        return f"Запомнила музыку: {value}."
    elif act_type == "remember_hobby" and value:
        if value not in memory["user"]["hobbies"]:
            memory["user"]["hobbies"].append(str(value))
            save_memory(memory)
        return f"Запомнила увлечение: {value}."
    elif act_type == "remember_lang" and value:
        langs = memory["user"].setdefault("programming_languages", [])
        if value not in langs:
            langs.append(str(value))
            save_memory(memory)
        return f"Запомнила язык программирования: {value}."
    elif act_type == "remember_note" and value:
        if value not in memory["user"]["notes"]:
            memory["user"]["notes"].append(str(value))
            save_memory(memory)
        return f"Записала: {value}."
    return None


MOOD_TAG_RE = re.compile(
    r"\[(blush|blushing|angry|annoyed|surprised|shock|sad|pout|love|love_eyes|happy|smile|smug|wave)\]",
    re.IGNORECASE,
)


def detect_mood(user_text="", reply_text=""):
    """Определяет каноническую эмоцию/жест Мирель по тегу от ИИ или по ключевым словам."""
    u = user_text.lower()

    m = MOOD_TAG_RE.search(reply_text)
    if m:
        tag = m.group(1).lower()
        mapping = {
            "blush": "blushing",
            "blushing": "blushing",
            "angry": "angry",
            "annoyed": "pout",
            "surprised": "surprised",
            "shock": "shock",
            "sad": "sad",
            "pout": "pout",
            "love": "love",
            "love_eyes": "love",
            "happy": "love",
            "smile": "blushing",
            "smug": "smug",
            "wave": "wave",
        }
        return mapping.get(tag, "idle")

    if any(w in u for w in ("привет", "хай", "здаров", "доброе утро", "добрый вечер", "помаши")):
        return "wave"
    if any(w in u for w in ("люблю тебя", "обожаю", "выйдешь за меня", "влюбл", "ты моя", "самая лучшая", "моя девочка", "красотка", "богиня")):
        return "love"
    if any(w in u for w in ("мила", "милая", "красив", "умниц", "молодец", "няш", "солнце", "хорошая", "классная", "стесн")):
        return "blushing"
    if any(w in u for w in ("ого", "вау", "ничего себе", "серьезно", "серьёзно", "офигеть", "удив")):
        return "surprised"
    if any(w in u for w in ("шок", "жесть", "капец", "кошмар", "ужас", "скример", "страшно", "афигеть", "невозможно")):
        return "shock"
    if any(w in u for w in ("грустн", "печальн", "плачу", "плакать", "обидно", "тоск", "жаль", "умер", "расстро")):
        return "sad"
    if any(w in u for w in ("обид", "обидел", "фу", "не разговариваю", "хватит", "надоел", "отстань", "не хочу")):
        return "pout"
    if any(w in u for w in ("хитр", "подкол", "секрет", "ухмыл", "шучу", "поспорим", "догада", "ахах", "хе-хе", "хехе")):
        return "smug"
    if any(w in u for w in ("дура", "туп", "бесишь", "идиот", "заткн", "ненавиж", "бесит", "фигня", "отстой", "блин", "сук", "бля")):
        return "angry"
    return "idle"


def extract_and_run_action(reply_text, memory, user_text="", execute_actions=True):
    """Вырезает блок ```action ... ``` (и всё после него), чистит все теги эмоций, честно возвращает результат действия."""
    action_note = None
    has_action = False
    trimmed_reply = reply_text
    match = ACTION_BLOCK_RE.search(reply_text)
    if match:
        has_action = True
        # Обрезаем всё, что модель дописала ПОСЛЕ первого закрывающегося блока ```action ... ```
        trimmed_reply = reply_text[:match.end()]
        if execute_actions:
            try:
                action = json.loads(match.group(1))
                action_note = execute_ai_action(action, memory, user_text=user_text)
            except (json.JSONDecodeError, OSError, ValueError) as exc:
                action_note = f"Ошибка разбора действия: {exc}"

    clean_text = ANY_CODE_BLOCK_RE.sub("", trimmed_reply)
    clean_text = MOOD_TAG_RE.sub("", clean_text)
    # Вырезаем любые оставшиеся квадратные теги эмоций (в начале, середине, конце или дубли)
    clean_text = re.sub(r"\[[a-zA-Z_]{2,20}\]", "", clean_text)
    clean_text = re.sub(r"\*[^*\n]{1,40}\*", "", clean_text)
    # Вырезаем случайные китайские/японские/корейские иероглифы (баг qwen2.5)
    clean_text = re.sub(r"[\u3000-\u303F\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]+", "", clean_text)
    clean_text = re.sub(r"\baction\b\s*[:\-]?\s*", "", clean_text, flags=re.IGNORECASE)
    clean_text = re.sub(r"\s+", " ", clean_text.replace("`", "")).strip()

    if not execute_actions:
        return clean_text

    if action_note == _UNSOLICITED_ACTION_SENTINEL:
        # Модель сгенерировала лишний action-блок на обычный диалог: не подменяем ответ «политикой безопасности»
        return clean_text or "Слушаю тебя!"

    if action_note:
        # Если действие не удалось / отклонено политикой / требует уточнения — не говорим ложное «Открываю!» или «Готово!»
        if action_note.startswith(("Не ", "Ошибка", "Отклонено", "Запуск отклонён", "Нашла несколько", "Подтверди", "Это деструктивное")):
            return action_note
        if not clean_text:
            return action_note
        if action_note.lower() not in clean_text.lower():
            return f"{clean_text} {action_note}".strip()
        return clean_text
    if has_action:
        return clean_text or "Не удалось выполнить действие."
    return clean_text or "Готово!"


# --- БЫСТРЫЕ ОФЛАЙН-КОМАНДЫ (БЕЗ НЕЙРОСЕТИ) ---

def handle_local_command(text, memory, config, input_source="text"):
    """Возвращает (ответ, нужно_выходить). Если команда не локальная — (None, False)."""
    raw_clean = re.sub(r"[.!?,:;]+$", "", text.strip()).strip()
    cmd = re.sub(r"\s+", " ", raw_clean.lower()).strip()
    name = memory["assistant_name"]
    aliases = APP_ALIASES_WIN if IS_WINDOWS else APP_ALIASES

    if cmd in ("выход", "exit", "quit", "пока"):
        return "До встречи! Если что — я рядом.", True

    if cmd in ("помощь", "help"):
        return (
            "Быстрые команды (работают мгновенно и офлайн):\n"
            "  • Enter (пустая строка) или «м» — сказать голосом в микрофон\n"
            "  • посмотри экран / кнопка 👁 — посмотрю твой экран (демку)\n"
            "  • напиши в телеграм <текст> / в дискорд <текст> — подготовлю сообщение\n"
            "  • голос вкл / голос выкл — включить или выключить озвучку\n"
            "  • статус — режим гибридного мозга (API / Ollama)\n"
            "  • мозг auto / api / local — переключить режим\n"
            "  • время — который час\n"
            "  • громкость 30 — поставить громкость\n"
            "  • пауза / играть / дальше / назад — управление музыкой\n"
            "  • что играет — текущий трек\n"
            "  • таймер 5 минут / напомни через 10 минут <текст>\n"
            "  • режим игры — громкость 70% + уведомление + Steam\n"
            "  • режим учёбы — тихий фокус (25% + уведомление)\n"
            "  • режим отдыха — громкость 30% + уведомление\n"
            "  • включи музыку <название> — поиск трека\n"
            "  • запомни игру / музыку / хобби <текст>\n"
            "  • память — всё, что помню о тебе\n"
            "  • имя <новое имя> — переименовать меня\n"
            "  • выход — закрыть программу\n"
            "Любой другой текст уходит в гибридный ИИ-мозг."
        ), False

    if cmd == "статус":
        has_key = "есть" if get_api_key(config) else "нет"
        ollama_state = "онлайн" if is_ollama_online(config) else "не запущена"
        game = detect_running_game(config)
        game_text = f"да ({game}) → приоритет API" if game else "нет → приоритет локальная Ollama"
        return (
            f"Режим: {config.get('mode', 'auto')}\n"
            f"  • Игра запущена: {game_text}\n"
            f"  • API ({config['api']['model']}): ключ {has_key}\n"
            f"  • Локальная Ollama ({config['local']['model']}): {ollama_state}"
        ), False

    if cmd.startswith("мозг "):
        new_mode = cmd.replace("мозг ", "").strip()
        if new_mode in ("auto", "api", "local"):
            config["mode"] = new_mode
            save_config(config)
            return f"Переключила режим мозга на «{new_mode}».", False
        return "Доступные режимы: auto, api, local.", False

    if "погод" in cmd:
        default_city = memory.get("user", {}).get("city", "Slobozhanske")
        default_label = memory.get("user", {}).get("city_label", "Слобожанском")
        if "слобож" in cmd or "слабож" in cmd:
            return get_weather(default_city, default_label), False
        m = re.search(r"погод\w*\s+(?:в|во)\s+([а-яёa-z\-]{3,})", cmd)
        if m:
            raw_city = m.group(1).strip()
            return get_weather(raw_city, raw_city.capitalize()), False
        return get_weather(default_city, default_label), False

    if cmd in ("время", "который час"):
        return f"Сейчас {datetime.now().strftime('%H:%M')}.", False

    if cmd.startswith("громкость "):
        number = cmd.replace("громкость ", "").replace("%", "").strip()
        if number.isdigit():
            return set_volume(int(number)), False
        return "Не поняла число. Пример: громкость 40", False

    music_intent, music_query = parse_music_intent(text)
    if music_intent:
        _log_cmd("local_music_intent", text, f"intent={music_intent} query={music_query!r}")
        if music_intent == "play_music" and music_query:
            return play_music_query(music_query, raw_text=text), False
        return media_action(music_intent, intent_label=music_intent), False

    if cmd == "что играет":
        return f"Сейчас играет: {now_playing()}", False

    # --- РЕЖИМ ФОКУСА / ПОМОДОРО ---
    if cmd.startswith("фокус") or cmd.startswith("помодоро"):
        m = re.search(r"(\d+)", cmd)
        mins = int(m.group(1)) if m else 25
        mins = max(1, min(180, mins))
        set_volume(25)
        start_timer(mins * 60, f"Время перерыва! Ты отлично поработал {mins} минут, отдохни 5 минут.", name=name)
        return f"Режим фокуса на {mins} мин запущен! Громкость поставила на 25%. Когда время выйдет — позову на перерыв.", False

    # --- СЦЕНАРИИ / МАКРОСЫ ОДНОЙ ФРАЗОЙ ---
    def _run_macro(macro_key, default_cfg):
        macros = config.get("macros", {}) if isinstance(config.get("macros"), dict) else {}
        mcfg = dict(default_cfg)
        if isinstance(macros.get(macro_key), dict):
            mcfg.update(macros[macro_key])
        actions_done = []
        if mcfg.get("pause_music"):
            media_action("pause", intent_label="macro_pause")
            actions_done.append("поставила музыку на паузу")
        if mcfg.get("volume") is not None:
            try:
                vol = max(0, min(100, int(mcfg["volume"])))
                set_volume(vol)
                actions_done.append(f"громкость {vol}%")
            except Exception:
                pass
        if mcfg.get("brightness") is not None:
            try:
                from system_control import set_brightness
                br = max(5, min(100, int(mcfg["brightness"])))
                set_brightness(br)
                actions_done.append(f"яркость {br}%")
            except Exception:
                pass
        for app_name in (mcfg.get("apps") or []):
            try:
                launch_app(str(app_name))
                actions_done.append(f"запустила {app_name}")
            except Exception:
                pass
        _log_cmd("macro", text, f"macro={macro_key} actions={actions_done}")
        return actions_done

    if any(p in cmd for p in ("я играть", "иду играть", "погнали играть", "режим геймера", "режим игры")):
        done = _run_macro("gaming", {"apps": ["discord", "steam"], "volume": 75})
        return f"Включаю игровой режим: {', '.join(done)}. Удачной катки!", False

    if any(p in cmd for p in ("я спать", "иду спать", "пора спать", "спокойной ночи")):
        done = _run_macro("sleep", {"pause_music": True, "brightness": 25, "mute_mic": True})
        return f"Спокойной ночи! {', '.join(done).capitalize() if done else 'Отдыхай хорошо!'}", False

    if any(p in cmd for p in ("я работать", "иду работать", "режим работы", "я учиться", "иду учиться", "режим учёбы", "режим учебы")):
        done = _run_macro("work", {"apps": ["code"], "volume": 35, "pause_music": True})
        return f"Включаю рабочий режим: {', '.join(done) if done else 'настроилась на фокус'}. Продуктивности!", False

    # --- ИГРОВЫЕ РЕЖИМЫ (Minecraft-бот и спокойная автоигра) ---
    if any(p in cmd for p in ("зайди в майн", "пошли в майн", "майн бот", "запусти майн бота", "подключись в майн")):
        from game_player import start_minecraft_bot
        m = re.search(r"([a-zA-Z0-9\.\-]+):(\d{2,5})", text)
        if m:
            host, port = m.group(1), int(m.group(2))
        else:
            host, port = "localhost", 25565
        return start_minecraft_bot(host=host, port=port, username="Mirel"), False

    if cmd in ("выйди из майна", "выйти из майна", "стоп майн", "выключи майн бота"):
        from game_player import stop_minecraft_bot
        return stop_minecraft_bot(), False

    if any(p in cmd for p in ("автоигра стоп", "стоп автоигра", "стоп игра", "хватит играть", "останови автоигру")):
        from game_player import stop_chill_autoplay
        return stop_chill_autoplay(), False

    if any(p in cmd for p in ("автоигра", "играй со мной", "поиграй со мной", "играй сама")):
        from game_player import start_chill_autoplay
        return start_chill_autoplay(config, on_comment=lambda s: speak(s)), False

    if cmd in ("сделай скриншот", "скриншот", "скрин"):
        return take_screenshot(), False

    if any(p in cmd for p in ("статус системы", "состояние системы", "сколько озу", "сколько памяти", "сколько места")):
        return get_system_info(), False

    if cmd in ("обзор", "обзор окон", "покажи столы"):
        return run_niri_action("overview"), False

    if cmd in ("полный экран", "фуллскрин"):
        return run_niri_action("fullscreen"), False

    if cmd in ("закрой окно", "закрой это окно"):
        return run_niri_action("close_window"), False

    if cmd in ("смени раскладку", "переключи язык", "раскладка"):
        return run_niri_action("layout"), False

    # Перенос окна на рабочий стол («перекинь спотифай на 2 стол» / «перенеси браузер на 3 воркспейс»)
    m_ws = re.match(
        r"^(?:перекинь|перенеси|перемести|отправь)\s+(.+?)\s+на\s+(\d{1,2})(?:-?[йяе])?\s+(?:стол|рабочий стол|воркспейс|экран)$",
        cmd,
    )
    if m_ws:
        from system_control import move_window_to_workspace
        return move_window_to_workspace(m_ws.group(1).strip(), int(m_ws.group(2))), False

    m_full = re.match(r"^(?:разверни|максимизируй)\s+(.+?)(?:\s+на\s+весь\s+экран)?$", cmd)
    if m_full:
        from system_control import maximize_niri_window
        is_fs = "весь экран" in cmd
        return maximize_niri_window(m_full.group(1).strip(), fullscreen=is_fs), False

    if any(p in cmd for p in ("режим кодинга", "режим разработки", "пора кодить")):
        set_volume(40)
        from system_control import open_target
        open_target("code", dry_run=False, input_source=input_source)
        return "Включила режим кодинга: громкость 40%, открываю редактор. Продуктивной работы!", False

    if any(p in cmd for p in ("режим отдыха", "спокойной ночи", "я спать")):
        media_action("pause", intent_label="macro_rest")
        set_volume(20)
        if not IS_WINDOWS:
            from system_control import set_brightness
            set_brightness("25")
        return "Включила режим отдыха: поставила музыку на паузу, снизила громкость и яркость. Доброй ночи!", False

    if any(p in cmd for p in ("доброе утро мирель", "утренний брифинг", "сводка на утро", "утренняя сводка")):
        from adapters.web_tools import get_weather_info
        u = memory.get("user", {})
        w = get_weather_info(u.get("city") or "auto", lat=u.get("lat"), lon=u.get("lon"))
        sys_s = get_system_info()
        from adapters.memory_rag import get_recent_diary_entries
        diary = get_recent_diary_entries(limit=1)
        diary_part = f" Из дневника: {diary[0]}" if diary else ""
        return f"Доброе утро! {w['text']} {sys_s}{diary_part}", False

    if any(p in cmd for p in ("что мы делали вчера", "итоги дня", "дневник дня", "запиши итоги дня")):
        from adapters.memory_rag import get_recent_diary_entries, save_daily_diary_entry
        if "запиши" in cmd or "итоги" in cmd:
            games = ", ".join(memory.get("user", {}).get("games", [])[-3:]) or "обычные дела"
            notes = "; ".join(memory.get("user", {}).get("notes", [])[-2:]) or ""
            txt = f"Занимались делами и играли ({games}). {notes}".strip()
            save_daily_diary_entry(txt)
            return f"Записала в дневник сегодняшнего дня: {txt}", False
        entries = get_recent_diary_entries(limit=3)
        if entries:
            return "Вот последние записи из нашего дневника: " + " | ".join(entries), False
        return "В дневнике пока пусто — ближе к вечеру сама сохраню наши итоги дня!", False

    if any(p in cmd for p in ("правда или действие", "давай правда или действие")):
        import random
        prompts = [
            "Правда: какая твоя самая любимая игра всех времён?",
            "Действие: сделай глоток воды и выпрями спину прямо сейчас!",
            "Правда: какой трек у тебя сейчас на репите?",
            "Действие: покажи мне самую смешную вкладку у себя в браузере!",
        ]
        return random.choice(prompts), False

    if any(p in cmd for p in ("почему упал", "почему закрыл", "что случилось с ", "проверь логи ")):
        from system_control import diagnose_service_crash
        return diagnose_service_crash(raw_clean), False

    m_bright = re.match(r"^(?:сделай\s+|поставь\s+|установи\s+)?яркость(?:\s+экрана)?\s+(?:на\s+)?(\d{1,3})\s*%?$", cmd)
    if m_bright:
        from system_control import set_brightness
        return set_brightness(m_bright.group(1)), False
    if cmd in ("ярче", "сделай ярче", "прибавь яркость", "увеличь яркость"):
        from system_control import set_brightness
        return set_brightness("up"), False
    if cmd in ("темнее", "сделай темнее", "убавь яркость", "уменьши яркость"):
        from system_control import set_brightness
        return set_brightness("down"), False

    if cmd in ("выключи звук", "мут", "без звука"):
        return mute_target("sink", "mute"), False

    if cmd in ("включи звук", "размут"):
        return mute_target("sink", "unmute"), False

    if cmd in ("выключи микрофон", "мут микрофон"):
        return mute_target("source", "mute"), False

    if cmd in ("включи микрофон", "размут микрофон"):
        return mute_target("source", "unmute"), False

    if cmd in ("заблокируй экран", "блокировка экрана"):
        return power_action("lock"), False

    from system_control import (
        handle_reboot_request,
        handle_shutdown_request,
        parse_reboot_intent,
        parse_shutdown_intent,
    )
    if parse_reboot_intent(text):
        _log_cmd("local_reboot", text, "matched reboot_system")
        return handle_reboot_request(text), False
    if parse_shutdown_intent(text):
        _log_cmd("local_shutdown", text, "matched shutdown_system")
        return handle_shutdown_request(text), False

    # 1. Закрытие приложений: сначала убираем любые вводные слова (_OPEN_LEAD_RE), затем точный глагол закрытия
    close_probe = cmd
    for _ in range(6):
        m_cl_lead = _OPEN_LEAD_RE.match(close_probe)
        if not m_cl_lead:
            break
        close_probe = close_probe[m_cl_lead.end():].strip()
    m_close = re.match(
        r"^(?:закрой|закрывай|закрыть|скрой|крой|выруби|вырубай|вырубить|выключи|выключай|выключить|прибей)(?:-?ка)?[,:\-\s]+(.+)$",
        close_probe,
    )
    if m_close:
        target_app = re.sub(r"^(?:пожалуйста|плиз|мне|быстро|сейчас)\s+", "", m_close.group(1).strip())
        target_app = re.sub(r"\s+(?:пожалуйста|плиз|быстро)$", "", target_app).strip()
        if target_app and target_app not in ("звук", "микрофон", "стрим", "окно", "это окно", "комп", "пк", "компьютер"):
            _log_cmd("local_close", text, f"input={input_source} intent='close_app' target={target_app!r}")
            return close_app(target_app), False

    # «включи спотифай» при уже открытом Spotify — сразу запускаем воспроизведение через MPRIS
    if re.match(r"^(?:включи|включай|вруби|врубай|запусти|запускай)\s+(?:спотифай\w*|спотик\w*|споти\w*|spotify)$", cmd):
        from adapters.audio import mpris_command, pick_mpris_player
        pl = pick_mpris_player("spotify")
        if pl:
            ok, rc, _ = mpris_command("play", player=pl)
            if ok:
                _log_cmd("local_spotify_play", text, f"input={input_source} player={pl} rc={rc}")
                return "Включаю музыку в Spotify.", False

    for prefix in ("установи ", "скачай ", "инсталл ", "поставь пакет ", "поставь программу "):
        if cmd.startswith(prefix):
            pkg = raw_clean[len(prefix):].strip()
            if pkg:
                return install_app(pkg), False

    for prefix in ("найди в вики ", "поищи в вики ", "поищи в арч вики ", "найди в арч вики ", "arch wiki ", "вики "):
        if cmd.startswith(prefix):
            wq = raw_clean[len(prefix):].strip()
            if wq:
                from adapters.arch_wiki import diagnose_error_with_wiki
                return diagnose_error_with_wiki(wq)["summary"], False

    if cmd.startswith(("проверь пакет ", "безопасен ли ", "безопасна ли ")):
        pkg_q = re.sub(r"^(?:проверь\s+пакет|безопасен\s+ли|безопасна\s+ли)\s+", "", cmd).strip()
        if pkg_q:
            from adapters.arch_wiki import check_package_safety
            chk = check_package_safety(INSTALL_MAP_LINUX.get(pkg_q, pkg_q))
            w_url = f" ({chk['wiki_url']})" if chk.get("wiki_url") else ""
            return f"Пакет {chk['pkg']}: {chk['reason']}.{w_url}", False

    m_weather = re.match(r"^(?:какая\s+(?:сейчас\s+)?)?погода(?:\s+(?:в|во)\s+(.+))?$", cmd)
    if m_weather:
        from adapters.web_tools import get_weather_info
        city = (m_weather.group(1) or "").strip() or memory.get("user", {}).get("city") or "Kyiv"
        return get_weather_info(city)["text"], False

    for prefix in ("найди инфу ", "узнай про ", "поищи в сети ", "что за ", "кто такой "):
        if cmd.startswith(prefix):
            wq = raw_clean[len(prefix):].strip()
            if wq:
                from adapters.web_tools import search_web_facts
                wres = search_web_facts(wq)
                if wres.get("ok"):
                    return wres["text"], False

    if cmd in ("переведи буфер", "переведи из буфера", "переведи скопированное", "переведи текст из буфера"):
        from system_control import get_clipboard
        clip = get_clipboard()
        if not clip or "буфер" in clip.lower() and "пуст" in clip.lower():
            return "Буфер обмена пустой — скопируй текст, и я его переведу.", False
        clip_txt = re.sub(r"^В буфере:\s*", "", clip).strip()
        ans, src = ask_hybrid([{"role": "user", "content": f"Переведи на естественный русский язык, кратко и без лишних комментариев:\n{clip_txt[:1500]}"}], config)
        return (ans if src != "none" else "Не удалось подключиться к переводчику."), False

    if any(p in cmd for p in ("разбери буфер", "объясни буфер", "почини код из буфера", "что в буфере за ошибка")):
        from system_control import get_clipboard
        clip = get_clipboard()
        if not clip or ("буфер" in clip.lower() and "пуст" in clip.lower()):
            return "Буфер обмена пустой — скопируй код или ошибку, и я разберу!", False
        clip_txt = re.sub(r"^В буфере:\s*", "", clip).strip()
        ans, src = ask_hybrid([{"role": "user", "content": f"Кратко (2-3 предложения) объясни этот код или ошибку и подскажи как починить:\n{clip_txt[:1800]}"}], config)
        return (ans if src != "none" else "Не удалось проанализировать буфер."), False

    if any(p in cmd for p in ("обнови мирель", "проверь обновления мирель", "скачай обнову с гитхаба")):
        from system_control import pull_github_updates
        return pull_github_updates(), False

    if any(p in cmd for p in ("проверь обновы", "проверь обновления", "есть обновы", "обновления пакетов", "что обновилось")):
        from system_control import check_system_updates
        return check_system_updates()["text"], False

    if any(p in cmd for p in ("обнови систему", "обнови пакеты", "обнови линукс", "обнови программы", "обнови софт")):
        from system_control import upgrade_system_packages
        return upgrade_system_packages(), False

    if any(p in cmd for p in ("что занимает место", "что жрет место", "что жрёт место", "тяжелые папки", "тяжёлые папки")):
        from system_control import get_disk_hogs
        return get_disk_hogs(), False

    if any(p in cmd for p in ("почисти кэш", "очисти кэш", "почисти мусор", "удали кэш")):
        from system_control import clean_system_cache
        return clean_system_cache(), False

    m_type_send = re.match(r"^(?:напечатай|введи|напиши\s+сюда)\s+и\s+отправь\s+(.+)$", raw_clean, flags=re.IGNORECASE)
    if m_type_send:
        from system_control import send_hotkey, type_text_input
        txt_to_type = m_type_send.group(1).strip()
        if txt_to_type:
            res = type_text_input(txt_to_type)
            send_hotkey("Return")
            return res, False

    m_type = re.match(r"^(?:напечатай|введи\s+текст|напиши\s+сюда|вбей\s+текст)\s+(.+)$", raw_clean, flags=re.IGNORECASE)
    if m_type:
        from system_control import type_text_input
        txt_to_type = m_type.group(1).strip()
        if txt_to_type:
            return type_text_input(txt_to_type), False

    if any(p in cmd for p in ("дай пять", "дай 5")):
        return "Хлоп! Дай пять, всё получится!", False

    if any(p in cmd for p in ("пожелай удачи", "настрой на катку", "мы затащим")):
        import random
        peps = [
            "Удачи в катке! Тащи как босс, я за тебя болею!",
            "Погнали! Не фиди, проверяй углы, и победа наша!",
            "Заряжаю на победу! Сегодня точно будет лучшая игра!",
        ]
        return random.choice(peps), False

    if any(p in cmd for p in (
        "выстави новый патч на гитхаб", "выстави патч на гитхаб", "залей патч на гитхаб",
        "выложи патч на гитхаб", "выложи обнову на гитхаб", "запушь на гитхаб",
        "обнови гитхаб", "патч на гитхаб",
    )):
        from system_control import publish_github_patch
        return publish_github_patch(), False

    if cmd in ("определи город", "обнови город", "обнови геолокацию", "где я живу"):
        from adapters.web_tools import detect_geo_location
        geo = detect_geo_location()
        if geo.get("ok"):
            u = memory.setdefault("user", {})
            u["city"] = geo["city"]
            u["city_label"] = geo["city_label"]
            u["country"] = geo.get("country", "")
            u["lat"] = geo.get("lat")
            u["lon"] = geo.get("lon")
            u["geo_detected"] = True
            save_memory(memory)
            return f"Определила твою локацию: {geo['city_label']} ({geo.get('country', '')}). Запомнила для погоды!", False
        return "Не удалось определить город по сети — скажи «я живу в ...», и я запомню.", False

    m_city = re.match(r"^(?:я\s+живу\s+в|мой\s+город)\s+(.+)$", cmd)
    if m_city:
        c_raw = raw_clean[m_city.start(1):].strip()
        if c_raw:
            u = memory.setdefault("user", {})
            u["city"] = c_raw
            u["city_label"] = c_raw
            u["geo_detected"] = True
            u.pop("lat", None)
            u.pop("lon", None)
            save_memory(memory)
            return f"Запомнила: твой город — {c_raw}.", False

    # 1.5 Социальные сети и видеоплатформы (каналы / профили / поиск на YouTube, TikTok, Twitch)
    if re.search(r"\b(?:открой|открывай|открывайте|найди|поищи|покажи|включи|запусти)\b", cmd):
        from adapters.web_tools import resolve_social_or_video_url
        soc = resolve_social_or_video_url(raw_clean)
        if soc and soc.get("url"):
            _open_uri(soc["url"])
            _log_cmd("social_open", text, f"input={input_source} platform={soc['platform']} url={soc['url']}")
            return f"Открываю {soc['label']}.", False

    # 2. Запуск приложений, игр, URI, сайтов и локальных файлов через единый parse_open_intent -> open_target(dry_run=False)
    open_target_query = parse_open_intent(text)
    if open_target_query:
        from system_control import resolve_launch_target

        res = resolve_launch_target(open_target_query)
        _log_cmd(
            "parse_open_intent",
            text,
            f"input={input_source} intent='open_target' query={open_target_query!r} "
            f"ok={res.get('ok')} method={res.get('launch_method')} src={res.get('source')}",
        )
        if res.get("ok") or res.get("ambiguous") or res.get("blocked"):
            return launch_app(open_target_query, dry_run=False, input_source=input_source), False
        if len(open_target_query.split()) <= 4 or "/" in open_target_query or "://" in open_target_query or "." in open_target_query:
            return launch_app(open_target_query, dry_run=False, input_source=input_source), False
        _log_cmd("local_open_miss", text, f"input={input_source} query={open_target_query!r} ({res.get('reason')}), passing to LLM")

    for prefix in ("найди в гугле ", "погугли ", "загугли ", "найди в интернете "):
        if cmd.startswith(prefix):
            q = text.strip()[len(prefix):].strip()
            if q:
                return open_url_or_search(q), False

    # Прямая защита от опасных shell-команд даже без префикса «выполни »
    if is_dangerous_shell_command(text)[0]:
        return run_safe_shell(text.strip()), False

    for prefix in ("выполни ", "команда "):
        if cmd.startswith(prefix):
            shell_cmd = text.strip()[len(prefix):].strip()
            if shell_cmd:
                return run_safe_shell(shell_cmd), False

    if any(p in cmd for p in ("проверь ошибки", "проверь код", "почини баг", "диагностика")):
        return check_project_errors(), False

    draft = parse_draft_command(cmd, text)
    if draft:
        return draft_message(draft[0], draft[1], recipient=draft[2]), False

    parsed_timer = parse_timer_command(text)
    if parsed_timer:
        return start_timer(parsed_timer[0], parsed_timer[1], name=name), False

    if cmd == "режим игры":
        set_volume(70)
        notify(name, "Режим игры включён! Удачной катки.")
        try:
            if IS_WINDOWS:
                launch_app("steam")
            else:
                _spawn_detached(["steam"])
        except FileNotFoundError:
            pass
        return "Включила режим игры: громкость 70% и открываю Steam. Удачной катки!", False

    if cmd == "режим отдыха":
        set_volume(30)
        notify(name, "Режим отдыха включён. Выдыхай!")
        return "Сделала потише (30%). Отдохни немного!", False

    if cmd == "режим учёбы":
        set_volume(25)
        notify(name, "Режим учёбы включён. Удачи!")
        return "Сделала потише (25%) и включила настрой на учёбу. Ты справишься!", False

    if cmd.startswith("имя "):
        new_name = text.strip()[4:].strip()
        if new_name:
            from voice import set_active_voice_profile
            memory["assistant_name"] = new_name
            save_memory(memory)
            set_active_voice_profile("kira" if "kira" in new_name.lower() or "кира" in new_name.lower() else "mirel")
            return f"Ура, теперь меня зовут {new_name}!", False

    for prefix in ("запомни игра ", "запомни игру "):
        if cmd.startswith(prefix):
            game = text.strip()[len(prefix):].strip()
            memory["user"]["games"].append(game)
            save_memory(memory)
            return f"Записала! Теперь знаю, что ты играешь в {game}.", False

    for prefix in ("запомни музыка ", "запомни музыку "):
        if cmd.startswith(prefix):
            music = text.strip()[len(prefix):].strip()
            memory["user"]["music"].append(music)
            save_memory(memory)
            return f"Окей, запомнила, что тебе нравится {music}.", False

    for prefix in ("запомни хобби ", "запомни увлечение "):
        if cmd.startswith(prefix):
            hobby = text.strip()[len(prefix):].strip()
            memory["user"]["hobbies"].append(hobby)
            save_memory(memory)
            return f"Классное увлечение! Запомнила: {hobby}.", False

    for prefix in ("запомни язык ", "запомни яп "):
        if cmd.startswith(prefix):
            lang = text.strip()[len(prefix):].strip()
            langs = memory["user"].setdefault("programming_languages", [])
            if lang and lang not in langs:
                langs.append(lang)
                save_memory(memory)
            return f"Круто! Запомнила язык программирования: {lang}.", False

    if cmd in ("привычки", "режим дня", "мой график"):
        return f"Вот что я заметила о твоём режиме: {summarize_habits(memory)}.", False

    if cmd == "память":
        u = memory["user"]
        return (
            f"Я помню о тебе:\n"
            f"  • Игры: {', '.join(u.get('games', [])) or 'пока пусто'}\n"
            f"  • Музыка: {', '.join(u.get('music', [])) or 'пока пусто'}\n"
            f"  • Хобби: {', '.join(u.get('hobbies', [])) or 'пока пусто'}\n"
            f"  • Языки программирования: {', '.join(u.get('programming_languages', [])) or 'пока пусто'}\n"
            f"  • Привычки: {summarize_habits(memory)}\n"
            f"  • Заметки: {', '.join(u.get('notes', [])) or 'пока пусто'}"
        ), False

    return None, False


def main():
    memory = load_memory()
    config = load_config()
    history = []
    voice_enabled = True

    name = memory["assistant_name"]
    print(
        f"\n[{name}]: Привет! Гибридный режим: {config.get('mode', 'auto')}, голос: вкл.\n"
        "Пиши текстом или просто нажми Enter, чтобы сказать голосом. («помощь» — все команды)\n"
    )

    while True:
        try:
            user_text = input("Ты > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        # Пустой Enter или "м" — слушаем микрофон!
        input_source = "cli"
        if user_text == "" or user_text.lower() == "м":
            stop_speaking()
            user_text = listen()
            if not user_text:
                print("(ничего не расслышала, попробуй ещё раз)\n")
                continue
            input_source = "voice"
            print(f"Ты (голос) > {user_text}")

        _log_cmd("cli_entry", user_text, f"input={input_source} voice={voice_enabled}")
        cmd_lower = user_text.lower()
        if cmd_lower == "голос вкл":
            voice_enabled = True
            print(f"[{memory['assistant_name']}]: Голос включён!\n")
            speak("Голос включён!")
            continue
        if cmd_lower == "голос выкл":
            voice_enabled = False
            stop_speaking()
            print(f"[{memory['assistant_name']}]: Окей, теперь буду отвечать только текстом.\n")
            continue

        # 1. Сначала проверяем быстрые локальные команды (без ИИ)
        local_reply, should_exit = handle_local_command(user_text, memory, config, input_source=input_source)
        if local_reply is not None:
            name = memory["assistant_name"]
            print(f"[{name}]: {local_reply}\n")
            if voice_enabled:
                # Длинные меню (помощь / статус) не зачитываем целиком
                if cmd_lower in ("помощь", "help"):
                    speak("Вот список команд на экране.")
                elif cmd_lower == "статус":
                    speak("Показала статус.")
                else:
                    speak(local_reply, blocking=should_exit)
            if should_exit:
                break
            continue

        # 2. Если это обычный разговор или сложная просьба — идём в гибридный мозг
        messages = [{"role": "system", "content": build_system_prompt(memory)}]
        messages.extend(history[-10:])  # помним последние 10 реплик диалога
        messages.append({"role": "user", "content": user_text})

        print(f"[{memory['assistant_name']}]: думаю...", end="\r", flush=True)
        raw_reply, source = ask_hybrid(messages, config)
        reply = extract_and_run_action(raw_reply, memory, user_text=user_text)
        print(" " * 40, end="\r", flush=True)

        if source != "none":
            history.append({"role": "user", "content": user_text})
            history.append({"role": "assistant", "content": reply})

        tag = f" · {source}" if source != "none" else ""
        print(f"[{memory['assistant_name']}{tag}]: {reply}\n")
        if voice_enabled:
            speak(reply)


if __name__ == "__main__":
    main()
