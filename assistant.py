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

MEMORY_FILE = Path(__file__).parent / "memory.json"
ACTION_BLOCK_RE = re.compile(r"```action\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
ANY_CODE_BLOCK_RE = re.compile(r"```(?:json|action)?\s*.*?```", re.DOTALL | re.IGNORECASE)

APP_ALIASES = {
    "discord": ("discord", "Discord"),
    "дискорд": ("discord", "Discord"),
    "kitty": ("kitty", "терминал"),
    "терминал": ("kitty", "терминал"),
    "китти": ("kitty", "терминал"),
    "firefox": ("firefox", "Firefox"),
    "фаерфокс": ("firefox", "Firefox"),
    "браузер": ("firefox", "браузер"),
    "chromium": ("chromium", "Chromium"),
    "хром": ("chromium", "Chromium"),
    "steam": ("steam", "Steam"),
    "стим": ("steam", "Steam"),
    "telegram": ("Telegram", "Telegram"),
    "телеграм": ("Telegram", "Telegram"),
    "тг": ("Telegram", "Telegram"),
    "spotify": ("spotify", "Spotify"),
    "спотифай": ("spotify", "Spotify"),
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
    "firefox": ("firefox", "Firefox"),
    "фаерфокс": ("firefox", "Firefox"),
    "браузер": ("msedge", "браузер"),
    "chromium": ("chrome", "Chrome"),
    "хром": ("chrome", "Chrome"),
    "steam": ("steam", "Steam"),
    "стим": ("steam", "Steam"),
    "telegram": ("telegram", "Telegram"),
    "телеграм": ("telegram", "Telegram"),
    "тг": ("telegram", "Telegram"),
    "spotify": ("spotify", "Spotify"),
    "спотифай": ("spotify", "Spotify"),
    "проводник": ("explorer", "Проводник"),
    "файлы": ("explorer", "Проводник"),
    "терминал": ("wt", "Терминал"),
    "калькулятор": ("calc", "Калькулятор"),
    "блокнот": ("notepad", "Блокнот"),
    "obs": ("obs64", "OBS Studio"),
    "обс": ("obs64", "OBS Studio"),
    "code": ("code", "VS Code"),
    "vscode": ("code", "VS Code"),
}

PROTECTED_PROCESSES = {
    "mirel", "python", "python3", "niri", "waybar", "systemd", "dbus", "pipewire",
    "wireplumber", "ollama", "explorer.exe", "csrss", "winlogon", "dwm",
}

DANGEROUS_SHELL_PATTERNS = (
    r"\brm\s+-[^\n]*r[^\n]*f[^\n]*(?:/\s*$|/\*|~|\$HOME)",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r"\bchmod\s+-R\s+777\s+/",
    r":\(\)\s*\{",
    r">\s*/dev/sd",
    r">\s*/dev/nvme",
)


# --- РАБОТА С ПАМЯТЬЮ ---

def load_memory():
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


def has_active_player():
    """Проверяет, есть ли сейчас запущенный медиаплеер для playerctl."""
    if IS_WINDOWS:
        return True
    try:
        res = subprocess.run(
            ["playerctl", "-l"],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 0 and bool(res.stdout.strip())
    except FileNotFoundError:
        return False


def media_action(action):
    """Управляет музыкой. На Windows отправляет системные медиа-клавиши."""
    if IS_WINDOWS:
        vk_map = {"play-pause": 0xB3, "next": 0xB0, "previous": 0xB1}
        if action in vk_map:
            _win_media_key(vk_map[action])
        if action == "next":
            return "Включаю следующий трек."
        if action == "previous":
            return "Возвращаю предыдущий трек."
        return "Переключаю воспроизведение."

    if not has_active_player():
        if action == "play-pause":
            subprocess.Popen(
                ["spotify"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return "Сейчас ничего не играло — открываю Spotify!"
        return "Сейчас не запущен ни один плеер."
    run_cmd(["playerctl", action])
    if action == "next":
        return "Включаю следующий трек."
    if action == "previous":
        return "Возвращаю предыдущий трек."
    return "Переключаю воспроизведение."


def play_music_query(query, raw_text=""):
    """Ищет и открывает музыку по названию (в Spotify или на YouTube Music), вычищая лишние слова."""
    combined = f"{raw_text} {query}".lower()
    use_spotify = any(w in combined for w in ("спотиф", "spotify"))

    q = str(query).strip()
    # Убираем лишние слова-паразиты из запроса
    q = re.sub(
        r"\b(?:в|во|на)\s+(?:спотифай\w*|спотиф\w*|spotify|ютуб\w*|youtube(?:\s+music)?)\b",
        "",
        q,
        flags=re.IGNORECASE,
    )
    q = re.sub(
        r"\b(?:любую|любой|что[- ]нибудь|какую[- ]нибудь|на\s+твой\s+вкус|пожалуйста|мне|музыку|трек|песню)\b",
        "",
        q,
        flags=re.IGNORECASE,
    )
    q = re.sub(r"\s+", " ", q).strip(" ,.!?-")

    if not q:
        return media_action("play-pause")

    if use_spotify:
        uri = f"spotify:search:{quote(q)}"
        try:
            _open_uri(uri)
            return f"Открываю поиск в Spotify: {q}."
        except Exception:
            _open_uri(f"https://open.spotify.com/search/{quote(q)}")
            return f"Открываю поиск в Spotify: {q}."

    _open_uri(f"https://music.youtube.com/search?q={quote(q)}")
    return f"Открываю поиск музыки: {q}."


def now_playing():
    try:
        result = subprocess.run(
            ["playerctl", "metadata", "--format", "{{artist}} — {{title}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        track = result.stdout.strip()
        return track if track else "Сейчас ничего не играет."
    except FileNotFoundError:
        return "Не установлен playerctl."


def copy_to_clipboard(text):
    """Копирует текст в буфер обмена (Linux: wl-copy; Windows: clip)."""
    try:
        cmd = ["clip"] if IS_WINDOWS else ["wl-copy"]
        subprocess.run(cmd, input=text, text=True, check=False)
        return True
    except FileNotFoundError:
        return False


def _open_uri(uri):
    if IS_WINDOWS:
        os.startfile(uri)
    else:
        subprocess.Popen(["xdg-open", uri], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def draft_message(platform, message_text):
    """Копирует готовый текст в буфер обмена и открывает нужное приложение (Telegram / Discord)."""
    copy_to_clipboard(message_text)
    plat = platform.lower()
    if "тг" in plat or "телег" in plat or "telegram" in plat:
        app_key, app_name = "telegram", "Telegram"
    elif "дс" in plat or "дискорд" in plat or "discord" in plat:
        app_key, app_name = "discord", "Discord"
    else:
        return f"Скопировала текст «{message_text}» в буфер обмена — просто вставь (Ctrl+V) куда нужно!"
    launch_app(app_key)
    return f"Скопировала «{message_text}» и открываю {app_name}. Выбери чат и нажми Ctrl+V!"


def parse_draft_command(cmd, raw_text):
    """Разбирает 'напиши в телеграм привет' или 'напиши в дискорд погнали играть'."""
    m = re.match(
        r"^(?:напиши|отправь)\s+(?:в|во)\s+(телеграм\w*|тг|telegram|дискорд\w*|дс|discord)\s+(.+)$",
        raw_text.strip(),
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    return m.group(1), m.group(2).strip()


def _focus_niri_window(app_hint):
    """Если окно программы уже открыто в Niri — выводит его на экран."""
    if IS_WINDOWS:
        return False
    hint = app_hint.lower()
    try:
        res = subprocess.run(
            ["niri", "msg", "-j", "windows"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return False
        windows = json.loads(res.stdout)
        for w in windows:
            app_id = str(w.get("app_id", "")).lower()
            title = str(w.get("title", "")).lower()
            if hint in app_id or hint in title:
                wid = str(w.get("id"))
                subprocess.run(["niri", "msg", "action", "focus-window", "--id", wid], check=False)
                return True
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    return False


def launch_app(raw_name):
    """Запускает программу или выводит уже открытое окно на экран."""
    key = str(raw_name).strip().lower()
    aliases = APP_ALIASES_WIN if IS_WINDOWS else APP_ALIASES
    cmd_str, friendly = aliases.get(key, (str(raw_name).strip(), str(raw_name).strip()))
    if IS_WINDOWS:
        try:
            subprocess.Popen(cmd_str, shell=True)
            return f"Открываю {friendly}."
        except Exception:
            return f"Не нашла программу {friendly}."
    # Сначала пробуем сфокусировать уже открытое окно
    if _focus_niri_window(cmd_str.split()[0]):
        return f"Показываю {friendly}."
    parts = cmd_str.split()
    try:
        subprocess.Popen(
            parts,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return f"Открываю {friendly}."
    except FileNotFoundError:
        return f"Не нашла программу {friendly}."


def close_app(raw_name):
    """Аккуратно закрывает приложение (с защитой системных процессов и самой Мирель)."""
    key = str(raw_name).strip().lower()
    aliases = APP_ALIASES_WIN if IS_WINDOWS else APP_ALIASES
    cmd_str, friendly = aliases.get(key, (key, str(raw_name).strip()))
    proc_name = cmd_str.split()[0].lower()
    if any(p in proc_name for p in PROTECTED_PROCESSES) or len(proc_name) < 2:
        return f"Не буду закрывать {friendly} — это важный процесс."
    if IS_WINDOWS:
        exe = proc_name if proc_name.endswith(".exe") else f"{proc_name}.exe"
        res = subprocess.run(["taskkill", "/IM", exe, "/F"], capture_output=True, check=False)
        return f"Закрыла {friendly}." if res.returncode == 0 else f"{friendly} сейчас не запущен."
    res = subprocess.run(["pkill", "-if", proc_name], check=False)
    if res.returncode == 0:
        return f"Закрыла {friendly}."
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
    """Выполняет системную команду bash с фильтром от деструктивных операций."""
    cmd_str = str(cmd_text).strip()
    if not cmd_str:
        return "Пустая команда."
    for pat in DANGEROUS_SHELL_PATTERNS:
        if re.search(pat, cmd_str, flags=re.IGNORECASE):
            return "Эта команда слишком опасна для диска — не буду её запускать."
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
        if res.returncode == 0:
            return f"Готово: {out}" if out else "Команда выполнена успешно."
        return f"Команда завершилась с ошибкой: {out or res.returncode}"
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
        run_cmd(["systemctl", "reboot"])
        return "Перезагружаю компьютер."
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


def install_app(raw_name):
    """Устанавливает программу через winget (Windows) или pacman/apt (Linux)."""
    name = str(raw_name).strip().lower()
    if not name or not re.match(r"^[a-zа-яё0-9._\-\s]{2,40}$", name):
        return "Не поняла название программы для установки."

    if IS_WINDOWS:
        pkg_id = INSTALL_MAP_WIN.get(name, name)
        cmd = f'winget install -e --id "{pkg_id}" --accept-package-agreements --accept-source-agreements'
        if pkg_id == name:
            cmd = f'winget install "{name}" --accept-package-agreements --accept-source-agreements'
        subprocess.Popen(["cmd", "/c", "start", "cmd", "/k", cmd])
        return f"Запустила установку {raw_name} через winget — следи за окном консоли."

    pkg = INSTALL_MAP_LINUX.get(name, name)
    if not re.match(r"^[a-z0-9._\-+]+$", pkg):
        return f"Не нашла пакет для «{raw_name}» — попробуй написать английское название."

    if shutil.which("pacman"):
        install_cmd = f"sudo pacman -S --needed {pkg}; echo; read -p 'Нажми Enter чтобы закрыть...'"
    elif shutil.which("apt"):
        install_cmd = f"sudo apt install -y {pkg}; echo; read -p 'Нажми Enter чтобы закрыть...'"
    else:
        return "Не нашла менеджер пакетов (pacman / apt)."

    term = shutil.which("kitty") or shutil.which("alacritty") or shutil.which("gnome-terminal")
    if term:
        args = [term, "-e", "bash", "-c", install_cmd] if "gnome-terminal" not in term else [term, "--", "bash", "-c", install_cmd]
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return f"Открыла терминал для установки {pkg} — введи пароль, чтобы продолжить."
    return f"Выполни в терминале: sudo pacman -S {pkg}"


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


def capture_screen(out_path):
    """Делает скриншот экрана (Linux: grim; Windows: Pillow ImageGrab)."""
    if IS_WINDOWS:
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab()
            img.save(str(out_path))
            return True
        except Exception:
            return False
    try:
        res = subprocess.run(["grim", str(out_path)], capture_output=True, timeout=5, check=False)
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def check_project_errors():
    """Безопасная самодиагностика: проверяет синтаксис всех Python-файлов проекта."""
    project_dir = Path(__file__).parent
    errors = []
    for name in ("assistant.py", "brain.py", "voice.py", "worker.py", "mirel_3d.py", "gui_gtk.py"):
        fpath = project_dir / name
        if not fpath.exists():
            continue
        res = subprocess.run(
            ["python3", "-m", "py_compile", str(fpath)],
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


def set_timer_callback(cb):
    """Позволяет окну (worker.py) озвучивать и показывать сработавшие таймеры."""
    global _timer_callback
    _timer_callback = cb


def start_timer(seconds, label="Время вышло!", name="Мирель"):
    """Запускает фоновый таймер с уведомлением и коллбэком."""
    seconds = max(1, int(seconds))

    def _fire():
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

    return f"Поставила таймер на {human}: {label}."


def parse_timer_command(raw_text):
    """Разбирает фразы вроде «напомни через 10 минут выключить чайник» или «таймер 30 сек»."""
    m = re.search(
        r"(?:таймер|напомни\s+через)\s+(?:на\s+)?(\d+)\s*(секунд\w*|сек|с|минут\w*|мин|м|час\w*|ч)\b(.*)",
        raw_text,
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    amount = int(m.group(1))
    unit = m.group(2).lower()
    tail = m.group(3).strip(" ,.-—:")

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
    """Возвращает текущего исполнителя из playerctl (или None)."""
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
    """Защита от случайных действий: проверяет, действительно ли пользователь просил это сделать."""
    text = user_text.lower()
    if act_type == "draft_message":
        return any(w in text for w in ("напиши", "отправь", "скинь", "телеграм", "тг", "дискорд", "дс"))
    if act_type == "write_file":
        return any(w in text for w in ("напиши код", "создай файл", "создай скрипт", "сделай сайт", "сделай скрипт", "код", "файл", "скрипт", "сайт", "программ"))
    if act_type == "install_app":
        return any(w in text for w in ("установи", "установить", "скачай", "скачать", "поставь", "загрузи"))
    if act_type == "open_app":
        return any(w in text for w in ("открой", "открыть", "запусти", "запустить", "вруби", "включи", "покажи"))
    if act_type == "close_app":
        return any(w in text for w in ("закрой", "закрыть", "выруби", "выключи", "убери", "останови"))
    if act_type == "open_url":
        return any(w in text for w in ("открой", "найди", "погугли", "загугли", "поищи", "сайт", "ютуб", "твич", "google"))
    if act_type == "play_music":
        return any(w in text for w in ("включи", "вруби", "поставь", "найди", "сыграй", "музык", "песн", "трек"))
    if act_type == "media":
        return any(
            w in text
            for w in (
                "пауз", "стоп", "играй", "продолжи", "включи", "музык",
                "трек", "дальше", "следующ", "назад", "предыдущ", "переключи",
            )
        )
    if act_type in ("set_volume", "mute_audio", "mute_mic"):
        return any(w in text for w in ("громк", "тише", "громче", "звук", "убавь", "прибавь", "процент", "мут", "микрофон", "выключи звук", "включи звук"))
    if act_type == "screenshot":
        return any(w in text for w in ("скрин", "скриншот", "сфоткай экран", "снимок экрана"))
    if act_type == "niri":
        return any(w in text for w in ("окно", "стол", "обзор", "полный экран", "раскладк", "воркспейс"))
    if act_type == "system_info":
        return any(w in text for w in ("систем", "озу", "памят", "диск", "место", "нагруз", "пк", "комп"))
    if act_type == "shell":
        return any(w in text for w in ("выполни", "запусти", "сделай", "удали", "почист", "обнови", "проверь", "перезапусти", "команд", "терминал", "скачай"))
    if act_type == "power":
        return any(w in text for w in ("заблокируй", "блокируй", "спящ", "усыпи", "выключи комп", "выключи пк", "перезагрузи"))
    if act_type and act_type.startswith("remember_"):
        return any(
            w in text
            for w in ("запомни", "люблю", "нравится", "играю", "слушаю", "увлекаюсь", "хобби")
        )
    if act_type == "notify":
        return any(w in text for w in ("напомни", "уведом"))
    if act_type == "timer":
        return any(w in text for w in ("таймер", "напомни", "через", "минут", "секунд"))
    return False


def execute_ai_action(action, memory, user_text=""):
    """Выполняет действие с защитой и возвращает понятную русскую фразу для ответа."""
    act_type = action.get("type")
    value = action.get("value")
    name = memory["assistant_name"]

    if user_text and not is_action_allowed(act_type, user_text):
        return None

    if act_type == "set_volume" and value is not None:
        percent = max(0, min(100, int(value)))
        set_volume(percent)
        return f"Ставлю громкость {percent}%."
    elif act_type == "mute_audio":
        return mute_target("sink", str(value or "toggle"))
    elif act_type == "mute_mic":
        return mute_target("source", str(value or "toggle"))
    elif act_type == "media" and value in ("play-pause", "next", "previous"):
        return media_action(value)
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
        return draft_message(str(value.get("platform", "telegram")), str(value.get("text", "")))
    elif act_type == "write_file" and value:
        return write_code_file(value)
    elif act_type == "install_app" and value:
        return install_app(value)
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
    elif act_type == "power" and value:
        return power_action(value)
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


MOOD_TAG_RE = re.compile(r"\[(blush|angry|pose|wink|wave|happy|yawn|reach|smile)\]", re.IGNORECASE)


def detect_mood(user_text="", reply_text=""):
    """Определяет эмоцию/позу Мирель по тегу от ИИ, эмодзи или по ключевым словам."""
    u = user_text.lower()
    r = reply_text.lower()
    if any(w in u for w in ("снима", "сниму", "фотка", "фото", "камер", "в позу", "позу", "позируй", "попозируй")) and "экран" not in u:
        return "pose"
    if any(w in u for w in ("сфоткаю", "сфоткать тебя", "сфоткай себя")):
        return "pose"
    if any(w in u for w in ("потянись", "дотянись", "протяни руку", "вытяни руку", "потрогай", "тронь", "коснись", "дай руку", "руку мне", "подойди ближе", "стань ближе", "подойди ко мне", "тронь монитор", "тронь экран")):
        return "reach"

    m = MOOD_TAG_RE.search(reply_text)
    if m:
        tag = m.group(1).lower()
        mapping = {
            "blush": "blushing",
            "angry": "angry",
            "pose": "pose",
            "wink": "wink",
            "wave": "wave",
            "happy": "happy",
            "yawn": "yawn",
            "reach": "reach",
        }
        return mapping.get(tag, "idle")

    if any(w in u for w in ("привет", "хай", "здаров", "доброе утро", "добрый вечер", "помаши", "пока", "до встречи")):
        return "wave"
    if any(w in u for w in ("ура", "кайф", "имба", "огонь", "супер", "попрыгай", "порадуйся")):
        return "happy"
    if any(w in u for w in ("зевн", "зевай", "спать хочу", "устала")):
        return "yawn"
    if "😉" in reply_text or ";)" in reply_text or any(w in r for w in ("подмиг", "моргн", "морга")):
        return "wink"
    if any(w in u for w in ("подмигн", "моргн", "поморгай")):
        return "wink"
    if any(w in u for w in ("мила", "милая", "красив", "умниц", "молодец", "люблю", "лучшая", "крутая", "няш", "солнце", "хорошая")):
        return "blushing"
    if any(w in u for w in ("дура", "туп", "бесишь", "идиот", "заткн", "ненавиж", "бесит", "фигня", "отстой", "блин", "сук", "бля")):
        return "angry"
    return "idle"


def extract_and_run_action(reply_text, memory, user_text=""):
    """Вырезает блок ```action ... ``` и теги эмоций, безопасно выполняет действие."""
    action_note = None
    match = ACTION_BLOCK_RE.search(reply_text)
    if match:
        try:
            action = json.loads(match.group(1))
            action_note = execute_ai_action(action, memory, user_text=user_text)
        except (json.JSONDecodeError, OSError, ValueError):
            pass

    clean_text = ANY_CODE_BLOCK_RE.sub("", reply_text)
    clean_text = MOOD_TAG_RE.sub("", clean_text)
    clean_text = re.sub(r"\*[^*\n]{1,40}\*", "", clean_text)
    # Вырезаем случайные китайские/японские/корейские иероглифы (баг qwen2.5)
    clean_text = re.sub(r"[\u3000-\u303F\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]+", "", clean_text)
    clean_text = re.sub(r"\baction\b\s*[:\-]?\s*", "", clean_text, flags=re.IGNORECASE)
    clean_text = re.sub(r"\s+", " ", clean_text.replace("`", "")).strip()

    if action_note and not clean_text:
        return action_note
    if action_note and action_note.lower() not in clean_text.lower():
        return f"{clean_text} {action_note}".strip()
    return clean_text or "Готово!"


# --- БЫСТРЫЕ ОФЛАЙН-КОМАНДЫ (БЕЗ НЕЙРОСЕТИ) ---

def handle_local_command(text, memory, config):
    """Возвращает (ответ, нужно_выходить). Если команда не локальная — (None, False)."""
    cmd = text.strip().lower()
    name = memory["assistant_name"]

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

    if cmd in ("пауза", "играть", "плей"):
        return media_action("play-pause"), False

    if cmd in ("дальше", "следующий"):
        return media_action("next"), False

    if cmd in ("назад", "предыдущий"):
        return media_action("previous"), False

    for prefix in ("включи музыку ", "включи трек ", "включи песню ", "вруби ", "включи ", "открой в спотифай ", "открой в спотифае "):
        if cmd.startswith(prefix):
            query = text.strip()[len(prefix):].strip()
            if "спотиф" in cmd or prefix.startswith("включи ") or prefix.startswith("вруби "):
                return play_music_query(query, raw_text=text), False

    if cmd == "что играет":
        return f"Сейчас играет: {now_playing()}", False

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

    for prefix in ("закрой ", "выруби ", "выключи "):
        if cmd.startswith(prefix):
            target_app = text.strip()[len(prefix):].strip()
            if target_app and target_app not in ("звук", "микрофон", "стрим", "комп", "пк", "компьютер"):
                return close_app(target_app), False

    for prefix in ("установи ", "скачай ", "инсталл "):
        if cmd.startswith(prefix):
            pkg = text.strip()[len(prefix):].strip()
            if pkg:
                return install_app(pkg), False

    for prefix in ("открой ", "запусти "):
        if cmd.startswith(prefix) and "спотифа" not in cmd:
            target = text.strip()[len(prefix):].strip()
            if target:
                if target.startswith(("http://", "https://")) or ("." in target and " " not in target):
                    return open_url_or_search(target), False
                if target.lower() in APP_ALIASES:
                    return launch_app(target), False

    for prefix in ("найди в гугле ", "погугли ", "загугли ", "найди в интернете "):
        if cmd.startswith(prefix):
            q = text.strip()[len(prefix):].strip()
            if q:
                return open_url_or_search(q), False

    for prefix in ("выполни ", "команда "):
        if cmd.startswith(prefix):
            shell_cmd = text.strip()[len(prefix):].strip()
            if shell_cmd:
                return run_safe_shell(shell_cmd), False

    if any(p in cmd for p in ("проверь ошибки", "проверь код", "почини баг", "диагностика")):
        return check_project_errors(), False

    draft = parse_draft_command(cmd, text)
    if draft:
        return draft_message(draft[0], draft[1]), False

    parsed_timer = parse_timer_command(text)
    if parsed_timer:
        return start_timer(parsed_timer[0], parsed_timer[1], name=name), False

    if cmd == "режим игры":
        set_volume(70)
        notify(name, "Режим игры включён! Удачной катки.")
        try:
            subprocess.Popen(
                ["steam"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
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
            memory["assistant_name"] = new_name
            save_memory(memory)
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
        if user_text == "" or user_text.lower() == "м":
            stop_speaking()
            user_text = listen()
            if not user_text:
                print("(ничего не расслышала, попробуй ещё раз)\n")
                continue
            print(f"Ты (голос) > {user_text}")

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
        local_reply, should_exit = handle_local_command(user_text, memory, config)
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
