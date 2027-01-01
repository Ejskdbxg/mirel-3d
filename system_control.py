"""
Модуль полного управления ПК и системой для Mirel-3D (Windows + Linux).

Поддерживает:
  - окна и программы: запуск, фокус, сворачивание, закрытие по имени или пути;
  - звук и медиа: выбор устройства вывода (поверх базовых volume/mute/media в assistant.py);
  - ввод: горячие клавиши (hotkey) и ввод текста (type_text) по явному запросу;
  - файлы и папки: open_path, create_path, move_path, rename_path, read_path, delete_path;
  - система: clipboard_get/set, list_processes, kill_process, power (с флагом confirm_destructive).

Все вызовы логируются в mirel.log с реальным статусом (ok/error + detail),
чтобы модель не врала о выполнении. Ошибки доступа/отсутствующих утилит
не роняют worker.py или viewer3d.
"""

import difflib
import json
import os
import re
import shlex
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
LOG_FILE = BASE_DIR / "mirel.log"
CONFIG_FILE = BASE_DIR / "config.json"
APP_ALIASES_FILE = BASE_DIR / "config" / "app_aliases.json"
APP_ALIASES_BUNDLE_FILE = BUNDLE_DIR / "config" / "app_aliases.json"
APP_ALIASES_USER_FILE = BASE_DIR / "config" / "app_aliases.user.json"

# Защита от убийства критических системных процессов Windows / Linux
PROTECTED_PROCESSES = {
    "system", "smss.exe", "csrss.exe", "wininit.exe", "services.exe",
    "lsass.exe", "svchost.exe", "winlogon.exe", "explorer.exe", "dwm.exe",
    "init", "systemd", "kthreadd", "sshd",
}

# Denylist опасных системных утилит и shell-инъекций при запуске программ
DENY_SYSTEM_COMMANDS = {
    "rm", "rmdir", "mkfs", "dd", "fdisk", "parted", "gdisk", "wipefs",
    "shred", "sfdisk", "format", "sudo", "su", "doas", "pkexec", "passwd",
    "chmod", "chown", "chgrp", "useradd", "userdel", "usermod", "groupadd",
    "iptables", "nft", "ufw", "modprobe", "insmod", "rmmod", "systemctl",
    "shutdown", "poweroff", "halt", "reboot", "init", "telinit",
    "kill", "pkill", "killall", "sh", "bash", "zsh", "dash", "fish",
}
SHELL_INJECTION_RE = re.compile(r"(?:[;&|`<>]|\$\(|\r|\n|\x00)")

# Посторонние системные лаунчеры: никогда не выбираются как фолбэк/нечёткое совпадение
UNRELATED_LAUNCHER_BLACKLIST = {
    "cachyos-hello", "org.cachyos.hello", "cachyos-pi", "cachy-hub",
    "gnome-tour", "org.gnome.tour", "yelp", "cachyos",
}

DEFAULT_SCAN_DIRS = [
    "~/Applications",
    "~/Games",
    "~/MirelProjects",
    "~/Проекты",
    "~/.local/bin",
]

DEFAULT_WEB_FALLBACKS = {
    "spotify": "https://open.spotify.com",
    "youtube": "https://www.youtube.com",
    "youtube music": "https://music.youtube.com",
    "yt music": "https://music.youtube.com",
    "twitch": "https://www.twitch.tv",
    "discord": "https://discord.com/app",
    "telegram": "https://web.telegram.org",
    "yandex music": "https://music.yandex.ru",
    "яндекс музыка": "https://music.yandex.ru",
    "vk": "https://vk.com",
    "вк": "https://vk.com",
    "chatgpt": "https://chatgpt.com",
    "github": "https://github.com",
    "notion": "https://www.notion.so",
    "epic games": "https://store.epicgames.com",
}

_INDEX_LOCK = threading.Lock()
_INDEX_CACHE = {"ts": 0.0, "entries": []}
_INDEX_TTL_SEC = 20.0
_SESSION_ENV_CACHE = {"ts": 0.0, "vars": {}}

_pending_destructive = None


def _build_session_env():
    """Собирает актуальное окружение Wayland/Niri/DBus сессии для надёжного спавна GUI/URI."""
    env = os.environ.copy()
    uid = os.getuid() if hasattr(os, "getuid") else 1000
    runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    if Path(runtime_dir).exists():
        env["XDG_RUNTIME_DIR"] = runtime_dir

    needed = ("WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "NIRI_SOCKET")
    if any(not env.get(k) for k in needed):
        now = time.time()
        if (now - _SESSION_ENV_CACHE["ts"]) > 15.0:
            found = {}
            try:
                res = subprocess.run(
                    ["systemctl", "--user", "show-environment"],
                    capture_output=True,
                    text=True,
                    timeout=1.0,
                    check=False,
                )
                if res.returncode == 0:
                    for line in res.stdout.splitlines():
                        if "=" in line:
                            k, v = line.split("=", 1)
                            if k in (*needed, "PATH", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE"):
                                found[k] = v
            except Exception:
                pass
            _SESSION_ENV_CACHE["vars"] = found
            _SESSION_ENV_CACHE["ts"] = now
        for k, v in _SESSION_ENV_CACHE["vars"].items():
            if not env.get(k) and v:
                env[k] = v

    rdir = Path(env.get("XDG_RUNTIME_DIR", runtime_dir))
    if not env.get("DBUS_SESSION_BUS_ADDRESS") and (rdir / "bus").exists():
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={rdir / 'bus'}"
    if not env.get("WAYLAND_DISPLAY") and rdir.exists():
        socks = sorted(p.name for p in rdir.glob("wayland-*") if not p.name.endswith(".lock"))
        if socks:
            env["WAYLAND_DISPLAY"] = socks[0]
    if not env.get("NIRI_SOCKET") and rdir.exists():
        nsocks = sorted(str(p) for p in rdir.glob("niri.*.sock"))
        if nsocks:
            env["NIRI_SOCKET"] = nsocks[0]
    if not env.get("DISPLAY") and Path("/tmp/.X11-unix").exists():
        xsocks = sorted(Path("/tmp/.X11-unix").glob("X*"))
        if xsocks:
            env["DISPLAY"] = ":" + xsocks[0].name.lstrip("X")
    return env


def _find_terminal_binary():
    """Находит установленный терминал на Linux (предпочитает apps.terminal -> kitty -> alacritty -> wezterm)."""
    sc_cfg = get_system_control_config()
    pref = str(sc_cfg.get("apps", {}).get("terminal", "")).strip()
    cands = ([pref] if pref else []) + [
        "kitty", "alacritty", "wezterm", "foot", "konsole", "gnome-terminal", "xterm", "x-terminal-emulator",
    ]
    for c in cands:
        p = c if (Path(c).is_absolute() and Path(c).exists()) else shutil.which(c)
        if p:
            return p
    return None


def _log_sys(msg):
    line = f"[sys] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def get_system_control_config():
    defaults = {
        "confirm_destructive": True,
        "require_confirm_reboot": True,
        "log_actions": True,
        "apps": {"terminal": "", "epic_games": ""},
        "scan_dirs": list(DEFAULT_SCAN_DIRS),
        "game_dirs": [],
        "web_fallbacks": dict(DEFAULT_WEB_FALLBACKS),
    }
    try:
        if CONFIG_FILE.exists():
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            sc = cfg.get("system_control", {})
            if isinstance(sc, dict):
                for k, v in sc.items():
                    if k == "web_fallbacks" and isinstance(v, dict):
                        defaults["web_fallbacks"] = {**defaults["web_fallbacks"], **{str(kk).lower(): str(vv) for kk, vv in v.items()}}
                    elif k in ("scan_dirs", "game_dirs") and isinstance(v, list):
                        defaults[k] = [str(x) for x in v if str(x).strip()]
                    else:
                        defaults[k] = v
            if isinstance(cfg.get("apps"), dict):
                defaults["apps"] = {**defaults["apps"], **cfg["apps"]}
    except Exception:
        pass
    return defaults


def log_policy_block(action_name, target, reason):
    """Явно логирует отказ политики безопасности в stderr и mirel.log и возвращает текст для модели."""
    _log_sys(f"action={action_name} target={target!r} status=denied rc=403 reason={reason!r}")
    return f"Отклонено политикой безопасности ({action_name}): {reason}"


def _find_desktop_entry(desktop_names):
    """Ищет .desktop файл в системных и пользовательских директориях Linux."""
    if IS_WINDOWS:
        return None
    dirs = [
        Path.home() / ".local" / "share" / "applications",
        Path("/usr/share/applications"),
        Path("/usr/local/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
        Path.home() / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
    ]
    for d in dirs:
        if not d.exists():
            continue
        for name in desktop_names:
            cand = d / name
            if cand.exists():
                return cand
    return None


def _parse_desktop_file(desktop_path):
    """Читает поля [Desktop Entry] из .desktop файла."""
    info = {
        "path": str(desktop_path),
        "filename": desktop_path.name,
        "stem": desktop_path.stem,
        "name": "",
        "name_ru": "",
        "generic": "",
        "wmclass": "",
        "exec_parts": [],
        "terminal": False,
        "nodisplay": False,
        "hidden": False,
        "type": "Application",
    }
    in_main = False
    try:
        for raw_line in desktop_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                in_main = (line == "[Desktop Entry]")
                continue
            if not in_main or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k == "Name":
                info["name"] = v
            elif k == "Name[ru]":
                info["name_ru"] = v
            elif k == "GenericName":
                info["generic"] = v
            elif k == "StartupWMClass":
                info["wmclass"] = v
            elif k == "Type":
                info["type"] = v
            elif k == "Terminal":
                info["terminal"] = v.lower() == "true"
            elif k == "NoDisplay":
                info["nodisplay"] = v.lower() == "true"
            elif k == "Hidden":
                info["hidden"] = v.lower() == "true"
            elif k == "Exec":
                try:
                    parts = [p for p in shlex.split(v) if not re.match(r"^%[a-zA-Z]$", p)]
                except ValueError:
                    parts = [p for p in v.split() if not p.startswith("%")]
                info["exec_parts"] = parts
    except OSError:
        pass
    return info


def _parse_desktop_exec(desktop_path):
    """Извлекает Exec= команду из .desktop файла (убирает %u/%U/%f/%F)."""
    return _parse_desktop_file(desktop_path).get("exec_parts", [])


def _is_unrelated_launcher(ident_text):
    low = str(ident_text or "").lower()
    return any(b in low for b in UNRELATED_LAUNCHER_BLACKLIST)


def _strip_launch_strip_chars(s):
    return re.sub(r"[\s._\-]+", " ", str(s or "").lower().replace("ё", "е")).strip()


def _build_windows_target_index():
    """Индексирует ярлыки меню «Пуск» (.lnk), установленные .exe и PATH на Windows 10/11."""
    sc_cfg = get_system_control_config()
    entries = []
    seen = set()
    env = os.environ
    roots = [
        Path(env.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(env.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(env.get("LOCALAPPDATA", "")) / "Programs",
    ]
    for d in sc_cfg.get("scan_dirs", []):
        p = Path(os.path.expanduser(str(d)))
        if p.exists():
            roots.append(p)

    for root in roots:
        if not str(root) or not root.exists():
            continue
        try:
            for item in root.rglob("*"):
                if not item.is_file():
                    continue
                suf = item.suffix.lower()
                if suf not in (".lnk", ".exe", ".bat", ".cmd"):
                    continue
                low_stem = item.stem.lower()
                if any(bad in low_stem for bad in ("uninstall", "удалить", "setup", "readme", "help", "updater")):
                    continue
                key = str(item).lower()
                if key in seen:
                    continue
                seen.add(key)
                meth = "win_shortcut" if suf == ".lnk" else "win_exe"
                entries.append({
                    "name": item.stem,
                    "norm_name": normalize_app_query(item.stem),
                    "target": str(item),
                    "cmd": [str(item)],
                    "exec_cmd": [str(item)],
                    "method": meth,
                    "aliases": [normalize_app_query(item.stem), low_stem],
                    "focus_hints": [item.stem, item.name],
                    "is_terminal": any(t in low_stem for t in ("cmd", "powershell", "terminal", "wt")),
                })
        except OSError:
            continue

    for exe in ("notepad.exe", "calc.exe", "mspaint.exe", "explorer.exe", "cmd.exe", "powershell.exe", "wt.exe", "msedge.exe", "chrome.exe", "firefox.exe", "code.exe"):
        found = shutil.which(exe)
        if found and found.lower() not in seen:
            seen.add(found.lower())
            stem = Path(found).stem
            entries.append({
                "name": stem,
                "norm_name": normalize_app_query(stem),
                "target": found,
                "cmd": [found],
                "exec_cmd": [found],
                "method": "path",
                "aliases": [normalize_app_query(stem), stem.lower()],
                "focus_hints": [stem, Path(found).name],
                "is_terminal": stem.lower() in ("cmd", "powershell", "wt"),
            })
    return entries


def build_target_index(force=False):
    """Собирает единый индекс целей запуска: .desktop, Flatpak, PATH, scan_dirs (Linux) или Start Menu/.exe (Windows)."""
    now = time.time()
    with _INDEX_LOCK:
        if not force and _INDEX_CACHE["entries"] and (now - _INDEX_CACHE["ts"]) < _INDEX_TTL_SEC:
            return list(_INDEX_CACHE["entries"])
    if IS_WINDOWS:
        entries = _build_windows_target_index()
        with _INDEX_LOCK:
            _INDEX_CACHE["ts"] = now
            _INDEX_CACHE["entries"] = list(entries)
        return entries

    sc_cfg = get_system_control_config()
    entries = []
    seen_targets = set()

    # 1. User + System + Flatpak .desktop файлы
    desktop_dirs = [
        Path.home() / ".local" / "share" / "applications",
        Path("/usr/local/share/applications"),
        Path("/usr/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
        Path.home() / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
    ]
    seen_desktop_names = set()
    for d in desktop_dirs:
        if not d.exists():
            continue
        for p in sorted(d.glob("*.desktop")):
            if p.name in seen_desktop_names:
                continue
            seen_desktop_names.add(p.name)
            meta = _parse_desktop_file(p)
            if meta["hidden"] or meta["nodisplay"] or meta["type"] != "Application":
                continue
            if not meta["exec_parts"]:
                continue
            exec_parts = list(meta["exec_parts"])
            term_bin = _find_terminal_binary() if meta["terminal"] else None
            if meta["terminal"] and term_bin:
                cmd = [term_bin, "-e", *exec_parts]
                exec_fallback = list(cmd)
            else:
                cmd = ["gtk-launch", p.name] if shutil.which("gtk-launch") else list(exec_parts)
                exec_fallback = list(exec_parts)
            friendly = meta["name_ru"] or meta["name"] or meta["stem"]
            names = [
                meta["stem"],
                meta["filename"],
                meta["name"],
                meta["name_ru"],
                meta["wmclass"],
                Path(exec_parts[0]).name,
            ]
            names = [n for n in dict.fromkeys(x.strip() for x in names if x and x.strip())]
            focus_hints = [
                h for h in dict.fromkeys(x.strip() for x in (meta["wmclass"], meta["stem"], Path(exec_parts[0]).name, friendly) if x and x.strip())
                if not h.endswith(".desktop") and len(h) >= 2
            ]
            t_key = f"desktop:{p.name}"
            if t_key in seen_targets:
                continue
            seen_targets.add(t_key)
            entries.append({
                "kind": "desktop",
                "launch_method": "desktop",
                "target": p.name,
                "cmd": cmd,
                "exec_cmd": exec_fallback,
                "friendly": friendly,
                "names": names,
                "focus_hints": focus_hints,
                "terminal": meta["terminal"],
                "unrelated": _is_unrelated_launcher(f"{p.stem} {friendly}"),
                "priority": 100,
            })

    # 2. Flatpak приложения
    if shutil.which("flatpak"):
        try:
            res = subprocess.run(
                ["flatpak", "list", "--app", "--columns=application,name"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    cols = [c.strip() for c in line.split("\t") if c.strip()]
                    if not cols:
                        continue
                    app_id = cols[0]
                    app_name = cols[1] if len(cols) > 1 else app_id.rsplit(".", 1)[-1]
                    t_key = f"flatpak:{app_id}"
                    if t_key in seen_targets:
                        continue
                    seen_targets.add(t_key)
                    names = [app_name, app_id, app_id.rsplit(".", 1)[-1]]
                    entries.append({
                        "kind": "flatpak",
                        "launch_method": "flatpak",
                        "target": app_id,
                        "cmd": ["flatpak", "run", app_id],
                        "friendly": app_name,
                        "names": [n for n in dict.fromkeys(names) if n],
                        "terminal": False,
                        "unrelated": _is_unrelated_launcher(f"{app_id} {app_name}"),
                        "priority": 92,
                    })
        except Exception:
            pass

    # 3. Директории игр / AppImage / пользовательских скриптов (scan_dirs + game_dirs, до 2 уровней)
    scan_dirs = list(dict.fromkeys(list(sc_cfg.get("scan_dirs", DEFAULT_SCAN_DIRS)) + list(sc_cfg.get("game_dirs", []))))
    skip_dirs = {".git", ".venv", "venv", "__pycache__", "node_modules", "prefixes", "umu"}
    for raw_dir in scan_dirs:
        base_d = Path(os.path.expandvars(os.path.expanduser(raw_dir)))
        if not base_d.exists() or not base_d.is_dir():
            continue
        try:
            children = list(base_d.iterdir())
        except OSError:
            continue
        queue_items = [(c, 1) for c in children]
        while queue_items:
            p, depth = queue_items.pop(0)
            if p.name.startswith(".") or p.name in skip_dirs:
                continue
            if p.is_dir():
                if depth < 2:
                    try:
                        for sub in p.iterdir():
                            queue_items.append((sub, depth + 1))
                    except OSError:
                        pass
                continue
            low_name = p.name.lower()
            if low_name.endswith(".desktop"):
                meta = _parse_desktop_file(p)
                if meta["exec_parts"] and not meta["hidden"]:
                    cmd = list(meta["exec_parts"])
                    friendly = meta["name"] or p.stem
                    entries.append({
                        "kind": "local_desktop",
                        "launch_method": "desktop",
                        "target": str(p),
                        "cmd": cmd,
                        "friendly": friendly,
                        "names": [p.stem, friendly],
                        "terminal": meta["terminal"],
                        "unrelated": False,
                        "priority": 88,
                    })
            elif low_name.endswith(".appimage") or (os.access(p, os.X_OK) and low_name.endswith((".sh", ".bin", ".x86_64", ""))):
                if low_name.endswith((".log", ".txt", ".md", ".json", ".py", ".png", ".jpg", ".mp4", ".7z", ".zip", ".vrm")):
                    continue
                if p.stem.lower() in DENY_SYSTEM_COMMANDS:
                    continue
                entries.append({
                    "kind": "scan_bin",
                    "launch_method": "path",
                    "target": str(p),
                    "cmd": [str(p)],
                    "friendly": p.stem,
                    "names": [p.name, p.stem],
                    "terminal": False,
                    "unrelated": False,
                    "priority": 82,
                })

    # 4. Бинарники из PATH
    for raw_pdir in os.environ.get("PATH", "").split(os.pathsep):
        if not raw_pdir:
            continue
        pdir = Path(raw_pdir)
        if not pdir.exists() or not pdir.is_dir():
            continue
        try:
            for item in pdir.iterdir():
                if item.name.startswith("."):
                    continue
                low_bin = item.name.lower()
                if low_bin in DENY_SYSTEM_COMMANDS:
                    continue
                try:
                    if not item.is_file() or not os.access(item, os.X_OK):
                        continue
                except OSError:
                    continue
                t_key = f"path:{item.name}"
                if t_key in seen_targets:
                    continue
                seen_targets.add(t_key)
                entries.append({
                    "kind": "path",
                    "launch_method": "path",
                    "target": str(item),
                    "cmd": [str(item)],
                    "friendly": item.name,
                    "names": [item.name],
                    "terminal": False,
                    "unrelated": _is_unrelated_launcher(item.name),
                    "priority": 70,
                })
        except OSError:
            continue

    with _INDEX_LOCK:
        _INDEX_CACHE["ts"] = now
        _INDEX_CACHE["entries"] = entries
    return list(entries)


_RU_LAT_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n",
    "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y",
    "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _to_latin_phonetic(s):
    """Мягкая транслитерация кириллицы в латиницу для матчинга .desktop/PATH/Niri по русскому голосу."""
    low = str(s or "").lower().replace("ё", "e")
    out = []
    for ch in low:
        out.append(_RU_LAT_MAP.get(ch, ch))
    res = "".join(out)
    res = res.replace("ay", "y").replace("ey", "e").replace("ks", "x").replace("kv", "q")
    return _strip_launch_strip_chars(res)


def _score_index_entry(query_norm, entry):
    """Оценивает уверенность совпадения запроса с элементом индекса (0..1), включая транслитерацию и опечатки."""
    q_clean = _strip_launch_strip_chars(query_norm)
    if not q_clean:
        return 0.0
    q_lat = _to_latin_phonetic(q_clean) if re.search(r"[а-я]", q_clean) else q_clean
    q_variants = [q_clean]
    if q_lat != q_clean:
        q_variants.append(q_lat)
        if "f" in q_lat:
            q_variants.append(q_lat.replace("f", "ph"))
    q_tokens = q_clean.split()
    q_lat_tokens = q_lat.split()

    # Посторонние системные лаунчеры (CachyOS Hello и т.п.) не матчатся без явного упоминания cachyos/cachy
    if entry.get("unrelated"):
        if not ("cachy" in q_clean or "cachyos" in q_clean):
            return 0.0

    best = 0.0
    for raw_name in entry.get("names", []):
        n_clean = _strip_launch_strip_chars(raw_name)
        if not n_clean:
            continue
        n_lat = _to_latin_phonetic(n_clean) if re.search(r"[а-я]", n_clean) else n_clean
        n_variants = [n_clean] if n_lat == n_clean else [n_clean, n_lat]
        for qv in q_variants:
            for nv in n_variants:
                penalty = 0.03 if (qv != q_clean or nv != n_clean) else 0.0
                if qv == nv:
                    best = max(best, 1.0 - penalty)
                    continue
                if qv.replace(" ", "") == nv.replace(" ", ""):
                    best = max(best, 0.96 - penalty)
                    continue
                if len(qv) >= 3 and nv.startswith(qv) and (len(nv) == len(qv) or nv[len(qv)] in " -_."):
                    best = max(best, 0.88 - penalty)
                    continue
                if len(qv) >= 3 and qv in nv.split():
                    best = max(best, 0.84 - penalty)
                    continue
                if len(qv) >= 4 and len(nv) >= 4:
                    ratio = difflib.SequenceMatcher(None, qv, nv).ratio()
                    if ratio >= 0.76:
                        best = max(best, ratio * 0.92 - penalty)
                    elif len(q_tokens) >= 2 and (all(t in nv for t in q_tokens) or all(t in nv for t in q_lat_tokens)):
                        best = max(best, 0.80 - penalty)
    return best


def normalize_app_query(raw):
    """Нормализует запрос запуска: lower, ё->е, обрезка пунктуации, глаголов и вежливых слов."""
    raw_str = str(raw or "").strip()
    if re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]{1,24}://|(?:spotify|mailto|tg|discord):)", raw_str):
        return raw_str
    txt = raw_str.lower().replace("ё", "е")
    txt = re.sub(r"[.!?,:;\"'«»()]+", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    lead_fillers = (
        r"(?:привет|здравствуй|эй|слушай|так|ну|ну-ка|давай|давай-ка|пожалуйста|пожалуста|плиз|"
        r"будь\s+добра|не\s+могла\s+бы\s+ты|можешь\s+ли\s+ты|можешь|сможешь|хочу|мне|сейчас|быстро|"
        r"побыстрее|уже|просто|ка|этот|это|эта|эту|тот|самый|самая|самую|вот|мирель|мирэль|мирельчик|кира|mirel|kira)"
    )
    open_verbs = (
        r"(?:открой|открыть|открывай|открывайте|откройте|запусти|запустить|запускай|запускайте|запустите|"
        r"включи|включить|включай|включайте|включите|вруби|врубить|врубай|врубайте|покажи|показать|показывай)(?:-?ка)?"
    )
    obj_nouns = r"(?:приложение|программу|программа|прогу|игру|игра|лаунчер|сайт|папку|папка|файл)"
    for _ in range(6):
        prev = txt
        txt = re.sub(rf"^(?:{lead_fillers}|{open_verbs}|{obj_nouns})\b[\s\-]*", "", txt).strip()
        if txt == prev:
            break
    for _ in range(3):
        prev = txt
        txt = re.sub(r"\s+(?:пожалуйста|пожалуста|плиз|быстро|побыстрее|сейчас|уже|давай)$", "", txt).strip()
        if txt == prev:
            break
    return txt


def load_user_aliases():
    """Загружает config/app_aliases.user.json: плоские маппинги {'steam': 'steam://open/main', ...} и dict-группы."""
    flat_map = {}
    group_map = {}
    if not APP_ALIASES_USER_FILE.exists():
        return flat_map, group_map
    try:
        user_data = json.loads(APP_ALIASES_USER_FILE.read_text(encoding="utf-8"))
        if isinstance(user_data, dict):
            for k, val in user_data.items():
                nk = str(k or "").strip().lower().replace("ё", "е")
                if not nk:
                    continue
                if isinstance(val, str) and val.strip():
                    flat_map[nk] = val.strip()
                elif isinstance(val, dict):
                    group_map[k] = val
    except Exception as exc:
        _log_sys(f"warn load user aliases {APP_ALIASES_USER_FILE}: {exc}")
    return flat_map, group_map


def load_app_aliases():
    """Загружает config/app_aliases.json + пользовательские dict-группы из config/app_aliases.user.json."""
    merged = {}
    for cand in (APP_ALIASES_BUNDLE_FILE, APP_ALIASES_FILE):
        if cand.exists():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    merged.update(data)
                break
            except Exception as exc:
                _log_sys(f"warn load {cand}: {exc}")
    _, user_groups = load_user_aliases()
    for grp, val in user_groups.items():
        if grp in merged and isinstance(merged[grp], dict):
            base_entry = dict(merged[grp])
            if "aliases" in val:
                base_entry["aliases"] = list(dict.fromkeys(list(base_entry.get("aliases", [])) + list(val.get("aliases", []))))
            for k in ("friendly", "linux_candidates", "win_candidates", "web_fallback"):
                if k in val:
                    base_entry[k] = val[k]
            merged[grp] = base_entry
        else:
            merged[grp] = val
    return merged


def _match_alias_group(norm_key, aliases_db):
    """Ищет точный, префиксный или нечёткий (Whisper/опечатки) матч группы алиасов."""
    if not norm_key:
        return None, None, []
    # 1. Точное совпадение по алиасу или имени группы
    for grp_id, entry in aliases_db.items():
        if not isinstance(entry, dict):
            continue
        aliases = [str(a).lower().replace("ё", "е").strip() for a in entry.get("aliases", [])]
        if norm_key == grp_id.lower() or norm_key in aliases:
            return grp_id, entry, []
    # 2. Префиксное / подстрочное совпадение (если длина >= 2)
    if len(norm_key) >= 2:
        matches = []
        for grp_id, entry in aliases_db.items():
            if not isinstance(entry, dict):
                continue
            aliases = [str(a).lower().replace("ё", "е").strip() for a in entry.get("aliases", [])]
            if any(a.startswith(norm_key) or norm_key in a.split() for a in aliases):
                matches.append((grp_id, entry))
        if len(matches) == 1:
            return matches[0][0], matches[0][1], []
        if len(matches) > 1:
            return None, None, matches
    # 3. Нечёткий поиск (для опечаток и оговорок Whisper вроде «спотифайн» -> «спотифай», «не грамм» -> «телеграм»)
    if len(norm_key) >= 4:
        q_lat = _to_latin_phonetic(norm_key) if re.search(r"[а-я]", norm_key) else norm_key
        best_grp = None
        best_entry = None
        best_sc = 0.0
        for grp_id, entry in aliases_db.items():
            if not isinstance(entry, dict):
                continue
            cands = [grp_id.lower()] + [str(a).lower().replace("ё", "е").strip() for a in entry.get("aliases", [])]
            for a in cands:
                if len(a) < 3:
                    continue
                sc = difflib.SequenceMatcher(None, norm_key, a).ratio()
                if q_lat != norm_key:
                    a_lat = _to_latin_phonetic(a) if re.search(r"[а-я]", a) else a
                    sc = max(sc, difflib.SequenceMatcher(None, q_lat, a_lat).ratio() - 0.02)
                if sc > best_sc:
                    best_sc = sc
                    best_grp = grp_id
                    best_entry = entry
        if best_sc >= 0.78 and best_grp:
            return best_grp, best_entry, []
    return None, None, []


def _probe_candidate_on_os(cand):
    """Проверяет один кандидат (.desktop / PATH / абсолютный путь). Возвращает (parts, source, exec_cmd, focus_hints)."""
    c = str(cand or "").strip()
    if not c:
        return None, None, None, []
    if IS_WINDOWS:
        expanded = os.path.expandvars(os.path.expanduser(c))
        p = Path(expanded)
        if p.exists():
            return [str(p)], f"win_path:{p.name}", [str(p)], [p.stem, p.name]
        w = shutil.which(expanded) or shutil.which(f"{expanded}.exe")
        if w:
            wp = Path(w)
            return [w], f"win_which:{wp.name}", [w], [wp.stem, wp.name]
        return None, None, None, []

    def _from_desktop(desk):
        meta = _parse_desktop_file(desk)
        exec_parts = list(meta.get("exec_parts") or [])
        if not exec_parts:
            return None, None, None, []
        if meta.get("terminal"):
            term_bin = _find_terminal_binary()
            if term_bin:
                tcmd = [term_bin, "-e", *exec_parts]
                return tcmd, f"desktop_term:{desk.name}", tcmd, [Path(exec_parts[0]).name, desk.stem]
        hints = [h for h in dict.fromkeys(x.strip() for x in (meta.get("wmclass", ""), desk.stem, Path(exec_parts[0]).name) if x and x.strip())]
        if shutil.which("gtk-launch"):
            return ["gtk-launch", desk.name], f"desktop:{desk.name}", exec_parts, hints
        return exec_parts, f"desktop_exec:{desk.name}", exec_parts, hints

    if c.endswith(".desktop"):
        desk = _find_desktop_entry([c])
        if desk:
            return _from_desktop(desk)
        return None, None, None, []
    if Path(c).is_absolute() and Path(c).exists():
        return [c], f"path:{c}", [c], [Path(c).name]
    in_path = shutil.which(c)
    if in_path:
        # Если для бинарника есть .desktop с wmclass, подсказки всё равно работают по имени
        return [in_path], f"PATH:{in_path}", [in_path], [Path(in_path).name]
    desk = _find_desktop_entry([f"{c}.desktop", f"{c.lower()}.desktop"])
    if desk:
        return _from_desktop(desk)
    return None, None, None, []


def _resolve_local_path_target(raw_str):
    """Проверяет, является ли запрос локальным путём (домашняя папка / проекты / AppImage / файл)."""
    s = str(raw_str or "").strip().strip("\"'«»")
    if not s or any(ch in s for ch in ("\r", "\n", "\x00")):
        return None
    looks_like_path = (
        s.startswith(("~/", "/", "./", "../"))
        or "/" in s
        or s.lower().endswith((".appimage", ".desktop", ".sh", ".py", ".txt", ".md", ".pdf", ".png", ".jpg", ".mp4"))
    )
    if not looks_like_path:
        return None

    expanded = Path(os.path.expandvars(os.path.expanduser(s)))
    search_roots = [
        expanded,
        Path.home() / s,
        Path.home() / "MirelProjects" / s,
        Path.home() / "Проекты" / s,
        Path.home() / "Games" / s,
        Path.home() / "Applications" / s,
        Path.home() / "Downloads" / s,
        Path.home() / "Загрузки" / s,
        Path.home() / "Documents" / s,
        Path.home() / "Документы" / s,
        Path.home() / "Desktop" / s,
        Path.home() / "Рабочий стол" / s,
        BASE_DIR / s,
    ]
    target = None
    for cand in search_roots:
        try:
            if cand.exists():
                target = cand.resolve()
                break
        except OSError:
            continue
    if target is None:
        return {"missing_path": str(expanded)}

    low = target.name.lower()
    if low.endswith(".desktop"):
        cmd = ["gtk-launch", target.name] if shutil.which("gtk-launch") else _parse_desktop_exec(target)
        return {
            "ok": bool(cmd),
            "cmd": cmd,
            "friendly": target.stem,
            "launch_method": "desktop",
            "chosen_target": str(target),
            "source": f"local_desktop:{target}",
        }
    if low.endswith(".appimage") or (target.is_file() and os.access(target, os.X_OK) and low.endswith((".sh", ".bin", ".x86_64", ""))):
        if not low.endswith((".py", ".txt", ".md", ".json", ".log", ".png", ".jpg", ".jpeg", ".mp4", ".html")):
            if target.stem.lower() in DENY_SYSTEM_COMMANDS:
                return {"blocked": True, "reason": f"системная команда {target.name!r} в denylist"}
            return {
                "ok": True,
                "cmd": [str(target)],
                "friendly": target.name,
                "launch_method": "path",
                "chosen_target": str(target),
                "source": f"local_exec:{target}",
            }
    return {
        "ok": True,
        "cmd": ["xdg-open", str(target)],
        "friendly": target.name,
        "launch_method": "xdg",
        "chosen_target": str(target),
        "source": f"xdg_path:{target}",
    }


def _match_web_fallback(raw_name, norm_key, grp_id, grp_entry, sc_cfg):
    """Ищет веб-фолбэк для сервисов без нативного клиента."""
    if grp_entry and grp_entry.get("web_fallback"):
        return str(grp_entry["web_fallback"]), str(grp_entry.get("friendly") or grp_id)
    wf_map = sc_cfg.get("web_fallbacks", {})
    for key_cand in (grp_id, norm_key, str(raw_name or "").strip().lower()):
        if key_cand and key_cand in wf_map and str(wf_map[key_cand]).strip():
            return str(wf_map[key_cand]).strip(), str(raw_name or key_cand).strip()
    return None, None


def resolve_launch_target(raw_name, cmd_hint="", friendly="", _alias_depth=0):
    """
    Единый резолвер целей запуска в строгом порядке:
      1) exact / alias (config/app_aliases.user.json, затем config/app_aliases.json и config.apps);
      2) .desktop (user / system / flatpak);
      3) PATH / game_dirs / scan_dirs (и Flatpak);
      4) URI / URL / локальный путь через xdg-open (без залипания на Spotify и без фолбэка на CachyOS Hello).
    """
    raw_str = str(raw_name or "").strip()
    norm_key = normalize_app_query(raw_str)
    sc_cfg = get_system_control_config()
    apps_cfg = sc_cfg.get("apps", {})

    def _make(ok=False, blocked=False, ambiguous=False, cmd=None, exec_cmd=None, fr=None, method="none", target="", cands=None, src="", reason="", is_term=False, focus_hints=None):
        f_hints = list(focus_hints or [])
        if not f_hints:
            if cmd and method not in ("desktop", "uri", "xdg", "web_fallback"):
                f_hints = [Path(cmd[0]).name]
            elif target and str(target).endswith(".desktop"):
                f_hints = [Path(str(target)).stem]
            elif target:
                f_hints = [str(target)]
            elif norm_key:
                f_hints = [norm_key]
        return {
            "ok": ok,
            "blocked": blocked,
            "ambiguous": ambiguous,
            "cmd": cmd,
            "exec_cmd": exec_cmd,
            "friendly": fr or friendly or raw_str,
            "launch_method": method,
            "chosen_target": target,
            "candidates": list(cands or []),
            "source": src,
            "reason": reason,
            "is_terminal": is_term,
            "focus_hint": f_hints[0] if f_hints else "",
            "focus_hints": [h for h in f_hints if h],
        }

    # 0. Проверка на shell-инъекции (URI с '&' разрешены на шаге URI, кроме управляющих символов)
    is_uri_literal = bool(re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]{1,24}://|(?:spotify|mailto|tg|discord):)", raw_str))
    if not is_uri_literal and SHELL_INJECTION_RE.search(raw_str):
        return _make(blocked=True, method="blocked", reason="обнаружены запрещённые спецсимволы shell-инъекции")
    if is_uri_literal and any(ch in raw_str for ch in ("\r", "\n", "\x00")):
        return _make(blocked=True, method="blocked", reason="недопустимые символы в URI")

    # 1a. Пользовательские точные/плоские алиасы из config/app_aliases.user.json (ВЫСШИЙ ПРИОРИТЕТ)
    if _alias_depth < 2:
        user_flat, _ = load_user_aliases()
        raw_low = raw_str.lower().replace("ё", "е").strip()
        mapped_target = user_flat.get(raw_low) or user_flat.get(norm_key)
        if mapped_target:
            sub = resolve_launch_target(mapped_target, cmd_hint=mapped_target, friendly=friendly or raw_str, _alias_depth=_alias_depth + 1)
            sub["source"] = f"user_alias:{norm_key or raw_low} -> {sub.get('source') or mapped_target}"
            if raw_str and (not sub.get("friendly") or sub.get("friendly") == mapped_target):
                sub["friendly"] = friendly or raw_str
            if sub.get("ok") or sub.get("blocked"):
                return sub

    # 1b. Групповые алиасы (app_aliases.json + user dict-группы) и прямой config.apps
    aliases_db = load_app_aliases()
    grp_id, grp_entry, multi_matches = _match_alias_group(norm_key, aliases_db)
    is_term = bool(grp_id == "terminal" or norm_key in ("терминал", "terminal", "консоль", "console", "kitty", "alacritty", "wezterm", "foot", "konsole", "китти"))

    if multi_matches:
        opts = [str(e.get("friendly") or gid) for gid, e in multi_matches[:5]]
        return _make(
            ambiguous=True,
            cmd=[f"ambiguous:{', '.join(opts)}"],
            fr=friendly or norm_key,
            method="ambiguous",
            cands=opts,
            src=f"ambiguous_alias:{','.join(opts)}",
            reason="несколько похожих алиасов",
        )

    tried_cands = []
    if grp_id and grp_entry:
        grp_friendly = str(grp_entry.get("friendly") or friendly or grp_id)
        cfg_override = str(apps_cfg.get(grp_id, "")).strip()
        if cfg_override:
            tried_cands.append(cfg_override)
            parts, src, ecmd, fhints = _probe_candidate_on_os(cfg_override)
            if parts:
                meth = "desktop" if "desktop" in src else "path"
                return _make(ok=True, cmd=parts, exec_cmd=ecmd, fr=grp_friendly, method=meth, target=parts[0] if meth == "path" else src, cands=tried_cands, src=f"config.apps.{grp_id}:{src}", is_term=is_term, focus_hints=fhints)

        cands = grp_entry.get("win_candidates" if IS_WINDOWS else "linux_candidates", [])
        if IS_WINDOWS and grp_id == "epic_games":
            env = os.environ
            for base in (env.get("ProgramFiles(x86)", ""), env.get("ProgramFiles", ""), env.get("LOCALAPPDATA", "")):
                if base:
                    for rel in (
                        Path("Epic Games") / "Launcher" / "Portal" / "Binaries" / "Win64" / "EpicGamesLauncher.exe",
                        Path("Epic Games") / "Launcher" / "Portal" / "Binaries" / "Win32" / "EpicGamesLauncher.exe",
                    ):
                        cand = Path(base) / rel
                        if cand.exists():
                            return _make(ok=True, cmd=[str(cand)], fr=grp_friendly, method="path", target=str(cand), cands=[str(cand)], src=f"win_path:{cand}")
            return _make(ok=True, cmd=["uri:com.epicgames.launcher://"], fr=grp_friendly, method="uri", target="com.epicgames.launcher://", src="win_uri:com.epicgames.launcher://")

        for cand in cands:
            tried_cands.append(cand)
            parts, src, ecmd, fhints = _probe_candidate_on_os(cand)
            if parts:
                if parts[0] == "flatpak" or "flatpak/exports" in str(parts[0]):
                    meth = "flatpak"
                elif "desktop" in src or parts[0] == "gtk-launch":
                    meth = "desktop"
                else:
                    meth = "path"
                return _make(ok=True, cmd=parts, exec_cmd=ecmd, fr=grp_friendly, method=meth, target=cand, cands=tried_cands, src=f"alias:{grp_id} -> {src}", is_term=is_term, focus_hints=fhints)

        idx_entries = build_target_index()
        for cand in cands:
            for ent in idx_entries:
                if cand.lower() in [n.lower() for n in ent["names"]]:
                    return _make(ok=True, cmd=ent["cmd"], exec_cmd=ent.get("exec_cmd"), fr=grp_friendly, method=ent["launch_method"], target=ent["target"], cands=tried_cands + [ent["target"]], src=f"index:{ent['kind']}:{ent['target']}", is_term=is_term, focus_hints=ent.get("focus_hints"))

        wf_url, wf_fr = _match_web_fallback(raw_str, norm_key, grp_id, grp_entry, sc_cfg)
        if wf_url:
            return _make(
                ok=True,
                cmd=[wf_url] if IS_WINDOWS else ["xdg-open", wf_url],
                fr=wf_fr or grp_friendly,
                method="web_fallback",
                target=wf_url,
                cands=tried_cands + [wf_url],
                src=f"web_fallback:{grp_id}->{wf_url}",
            )
        return _make(ok=False, fr=grp_friendly, method="none", cands=tried_cands, src=f"alias:{grp_id}_missing", reason=f"кандидаты не найдены ({', '.join(cands[:3])})")

    if norm_key in apps_cfg and str(apps_cfg[norm_key]).strip():
        ov = str(apps_cfg[norm_key]).strip()
        parts, src, ecmd, fhints = _probe_candidate_on_os(ov)
        if parts:
            meth = "desktop" if "desktop" in src else "path"
            return _make(ok=True, cmd=parts, exec_cmd=ecmd, fr=friendly or norm_key, method=meth, target=ov, cands=[ov], src=f"config.apps:{src}", is_term=is_term, focus_hints=fhints)

    # 2. Denylist опасных системных команд (до запуска любых бинарников/путей)
    first_tok = (norm_key.split()[0] if norm_key else "").lower()
    if not is_uri_literal and (first_tok in DENY_SYSTEM_COMMANDS or norm_key in DENY_SYSTEM_COMMANDS):
        return _make(blocked=True, method="blocked", reason=f"команда {first_tok!r} запрещена denylist безопасности")

    if not raw_str or (not is_uri_literal and not norm_key):
        return _make(ok=False, method="none", reason="пустая цель запуска")

    # 3. .desktop (user / system / flatpak) -> PATH / game_dirs / scan_dirs (Flatpak)
    idx_entries = build_target_index()
    scored_desktop = []
    scored_other = []
    weak_hints = []
    for ent in idx_entries:
        sc = _score_index_entry(norm_key, ent)
        if sc >= 0.72:
            if ent["launch_method"] == "desktop":
                scored_desktop.append((sc, ent["priority"], ent))
            else:
                scored_other.append((sc, ent["priority"], ent))
        elif sc >= 0.45 and not ent.get("unrelated"):
            weak_hints.append((sc, ent["friendly"]))

    scored_desktop.sort(key=lambda x: (-round(x[0], 3), -x[1], x[2]["friendly"]))
    scored_other.sort(key=lambda x: (-round(x[0], 3), -x[1], x[2]["friendly"]))
    scored = scored_desktop if scored_desktop else scored_other

    top_cands = [f"{e['friendly']}({e['launch_method']}:{s:.2f})" for s, _, e in (scored_desktop + scored_other)[:5]]
    if scored:
        best_sc, _, best_ent = scored[0]
        close_others = [
            e for s, _, e in scored[1:5]
            if (best_sc - s) <= 0.03 and e["friendly"].lower() != best_ent["friendly"].lower() and best_sc < 0.96
        ]
        if close_others:
            opts = list(dict.fromkeys([best_ent["friendly"]] + [e["friendly"] for e in close_others]))[:5]
            return _make(
                ambiguous=True,
                cmd=[f"ambiguous:{', '.join(opts)}"],
                fr=friendly or norm_key,
                method="ambiguous",
                cands=top_cands,
                src=f"ambiguous_index:{','.join(opts)}",
                reason="несколько похожих приложений",
            )
        return _make(
            ok=True,
            cmd=best_ent["cmd"],
            exec_cmd=best_ent.get("exec_cmd"),
            fr=best_ent["friendly"],
            method=best_ent["launch_method"],
            target=best_ent["target"],
            cands=top_cands,
            src=f"index:{best_ent['kind']}:{best_ent['target']}",
            is_term=bool(best_ent.get("terminal")) or is_term,
            focus_hints=best_ent.get("focus_hints"),
        )

    # Прямая проверка точного бинарника в PATH
    hint_tokens = str(cmd_hint or norm_key).split()
    if not is_uri_literal and hint_tokens and hint_tokens[0].lower() not in DENY_SYSTEM_COMMANDS:
        in_path = shutil.which(hint_tokens[0])
        if in_path and not _is_unrelated_launcher(in_path):
            cmd = [in_path] + hint_tokens[1:]
            return _make(ok=True, cmd=cmd, fr=friendly or Path(in_path).name, method="path", target=in_path, cands=[in_path], src=f"PATH:{in_path}", is_term=is_term)

    # 4. URI / URL / локальный путь через xdg-open
    if is_uri_literal:
        method = "xdg" if raw_str.startswith(("http://", "https://")) else "uri"
        return _make(
            ok=True,
            cmd=[raw_str] if IS_WINDOWS else ["xdg-open", raw_str],
            fr=friendly or raw_str,
            method=method,
            target=raw_str,
            cands=[raw_str],
            src=f"{method}:{raw_str}",
        )

    if re.match(r"^[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(?:/[^\s]*)?$", raw_str) and not raw_str.lower().endswith((".desktop", ".appimage", ".sh", ".exe", ".py", ".txt", ".md")):
        url = f"https://{raw_str}"
        return _make(
            ok=True,
            cmd=[url] if IS_WINDOWS else ["xdg-open", url],
            fr=raw_str,
            method="uri",
            target=url,
            cands=[url],
            src=f"uri:{url}",
        )

    if not IS_WINDOWS:
        path_res = _resolve_local_path_target(raw_str)
        if path_res is not None:
            if path_res.get("blocked"):
                return _make(blocked=True, method="blocked", reason=path_res["reason"])
            if path_res.get("missing_path"):
                mp = path_res["missing_path"]
                return _make(ok=False, method="none", cands=[mp], src="missing_path", reason=f"Путь не найден: {mp}")
            if path_res.get("ok"):
                return _make(
                    ok=True,
                    cmd=path_res["cmd"],
                    fr=path_res["friendly"],
                    method=path_res["launch_method"],
                    target=path_res["chosen_target"],
                    cands=[path_res["chosen_target"]],
                    src=path_res["source"],
                )

    # Веб-фолбэк для сервисов без нативного клиента
    wf_url, wf_fr = _match_web_fallback(raw_str, norm_key, None, None, sc_cfg)
    if wf_url:
        return _make(
            ok=True,
            cmd=[wf_url] if IS_WINDOWS else ["xdg-open", wf_url],
            fr=wf_fr or norm_key,
            method="web_fallback",
            target=wf_url,
            cands=[wf_url],
            src=f"web_fallback:{wf_url}",
        )

    # Показываем слабые совпадения только как подсказки, не запуская их
    weak_hints.sort(key=lambda x: -x[0])
    hint_names = list(dict.fromkeys(h for _, h in weak_hints))[:4]
    return _make(
        ok=False,
        fr=friendly or raw_str,
        method="none",
        cands=hint_names,
        src="not_found",
        reason=f"приложение, URI или файл {raw_str!r} не найдено",
    )


def _spawn_detached_logged(cmd_list):
    """Запускает процесс с актуальным env сессии, start_new_session=True, без shell=True и с реальным логом stderr/rc."""
    import tempfile as _tmp

    env = _build_session_env()
    err_path = None
    err_f = None
    try:
        err_f = _tmp.NamedTemporaryFile(mode="w+", prefix="mirel_spawn_", suffix=".log", delete=False)
        err_path = err_f.name
        proc = subprocess.Popen(
            cmd_list,
            stdout=subprocess.DEVNULL,
            stderr=err_f,
            start_new_session=True,
            shell=False,
            env=env,
        )
    except Exception:
        if err_f is not None:
            try:
                err_f.close()
            except Exception:
                pass
        if err_path:
            try:
                Path(err_path).unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        if err_f is not None:
            try:
                err_f.close()
            except Exception:
                pass

    rc = None
    try:
        rc = proc.wait(timeout=0.25)
    except subprocess.TimeoutExpired:
        rc = None  # Процесс продолжает работать в фоне

    err_txt = ""
    if err_path:
        try:
            err_txt = Path(err_path).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            err_txt = ""
        try:
            Path(err_path).unlink(missing_ok=True)
        except OSError:
            pass

    effective_rc = 0 if rc is None else int(rc)
    _log_sys(
        f"popen cmd={cmd_list!r} dry_run=False pid={proc.pid} rc={effective_rc} stderr={err_txt[:300]!r}"
    )
    return proc.pid, effective_rc, err_txt[:300], env


def open_target(query, cmd_hint="", friendly="", dry_run=False, input_source=None):
    """
    Единый резолвер и запускатель без shell=True и без ложных фолбэков.
    Логирует в mirel.log input_source, query, candidates, chosen, method, pid/rc, env/stderr и возвращает структурированный результат.
    """
    res = resolve_launch_target(query, cmd_hint=cmd_hint, friendly=friendly)
    cands_str = res["candidates"][:5]

    def _ret(ok, msg, chosen=None, method=res.get("launch_method", "none"), pid=None, rc=1, err_detail=""):
        err_part = f" stderr={err_detail!r}" if err_detail else ""
        src_part = f"input={input_source} " if input_source else ""
        _log_sys(
            f"open_target {src_part}query={query!r} candidates={cands_str!r} chosen={chosen!r} "
            f"method={method} dry_run={bool(dry_run)} pid={pid} rc={rc}{err_part}"
        )
        return {
            "ok": ok,
            "message": msg,
            "query": query,
            "input_source": input_source or "",
            "candidates": cands_str,
            "chosen": chosen,
            "method": method,
            "pid": pid,
            "rc": rc,
            "is_terminal": bool(res.get("is_terminal")),
            "focus_hint": res.get("focus_hint", ""),
            "focus_hints": res.get("focus_hints", []),
            "friendly": res.get("friendly", str(query)),
            "source": res.get("source", ""),
        }

    if res.get("blocked"):
        return _ret(False, f"Запуск отклонён политикой безопасности: {res['reason']}.", None, "blocked", None, 403)

    if res.get("ambiguous"):
        choices = ", ".join(cands_str)
        return _ret(False, f"Нашла несколько похожих вариантов: {choices}. Уточни, что открыть?", None, "ambiguous", None, 300)

    if not res.get("ok") or not res.get("cmd"):
        if cands_str:
            hints = ", ".join(cands_str)
            msg = f"Не нашла «{res['friendly']}» (похожие: {hints})."
        else:
            msg = f"Не нашла «{res['friendly']}»: {res['reason']}."
        return _ret(False, msg, None, "none", None, 404)

    chosen = res["chosen_target"]
    method = res["launch_method"]
    if dry_run:
        _log_sys(
            f"popen cmd={res['cmd']!r} dry_run=True pid=dry_run rc=0 stderr=''"
        )
        return _ret(True, f"[dry-run] Открываю {res['friendly']} ({method}: {chosen}).", chosen, method, "dry_run", 0)

    try:
        pid, rc, err_txt, sess_env = _spawn_detached_logged(res["cmd"])
        # Если gtk-launch упал с ненулевым кодом — сразу пробуем прямой Exec= из .desktop с тем же env сессии
        if rc != 0 and res["cmd"][0] == "gtk-launch" and res.get("exec_cmd"):
            _log_sys(
                f"open_target fallback query={query!r} gtk_launch_rc={rc} stderr={err_txt!r} "
                f"retrying_exec={res['exec_cmd']!r} wayland={sess_env.get('WAYLAND_DISPLAY')!r}"
            )
            pid, rc, err_txt, sess_env = _spawn_detached_logged(res["exec_cmd"])
            if rc == 0:
                chosen = " ".join(res["exec_cmd"])
        if rc != 0:
            _log_sys(
                f"open_target spawn_failed query={query!r} cmd={res['cmd']!r} rc={rc} "
                f"wayland={sess_env.get('WAYLAND_DISPLAY')!r} dbus={sess_env.get('DBUS_SESSION_BUS_ADDRESS')!r} stderr={err_txt!r}"
            )
            reason = err_txt or f"процесс завершился с кодом {rc}"
            return _ret(False, f"Не удалось открыть {res['friendly']} (rc={rc}): {reason}.", chosen, method, pid, rc, err_txt)

        msg = (
            f"Локальный клиент не найден — открываю веб-версию {res['friendly']}."
            if method == "web_fallback"
            else f"Открываю {res['friendly']}."
        )
        return _ret(True, msg, chosen, method, pid, 0, err_txt)
    except FileNotFoundError as exc:
        return _ret(False, f"Не удалось запустить {res['friendly']}: файл не найден ({chosen}).", chosen, method, -1, 127, str(exc))
    except PermissionError as exc:
        return _ret(False, f"Нет прав на запуск {res['friendly']}: {exc}", chosen, method, -1, 13, str(exc))
    except Exception as exc:
        return _ret(False, f"Ошибка запуска {res['friendly']}: {exc}", chosen, method, -1, 1, str(exc))


def launch_target(raw_name, cmd_hint="", friendly="", dry_run=False, input_source=None):
    """Возвращает человекочитаемое сообщение от open_target(raw_name)."""
    return open_target(raw_name, cmd_hint=cmd_hint, friendly=friendly, dry_run=dry_run, input_source=input_source)["message"]


def resolve_app_command(raw_name, cmd_hint="", friendly=""):
    """Совместимая обёртка над resolve_launch_target -> (cmd_list_or_none, friendly_name, source_note)."""
    res = resolve_launch_target(raw_name, cmd_hint=cmd_hint, friendly=friendly)
    if res.get("blocked"):
        _log_sys(f"resolve_app query={raw_name!r} candidates=[] chosen=None method=blocked rc=403 reason={res['reason']!r}")
        return None, res["friendly"], f"blocked:{res['reason']}"
    if res.get("ambiguous"):
        _log_sys(f"resolve_app query={raw_name!r} candidates={res['candidates']!r} chosen=None method=ambiguous rc=300")
        return res["cmd"], res["friendly"], res["source"]
    if res.get("ok") and res.get("cmd"):
        _log_sys(
            f"resolve_app query={raw_name!r} candidates={res['candidates'][:5]!r} "
            f"chosen={res['chosen_target']!r} method={res['launch_method']} rc=0"
        )
        return res["cmd"], res["friendly"], res["source"]
    _log_sys(
        f"resolve_app query={raw_name!r} candidates={res['candidates'][:5]!r} "
        f"chosen=None method=none rc=404 reason={res['reason']!r}"
    )
    return None, res["friendly"], res["source"] or res["reason"]


def _result(ok, message, action_name="", detail=""):
    status = "ok" if ok else "error"
    sc_cfg = get_system_control_config()
    if sc_cfg.get("log_actions", True):
        _log_sys(f"action={action_name} status={status} msg={message!r} detail={str(detail)[:160]!r}")
    return message


def set_pending_destructive(action_type, value, summary):
    global _pending_destructive
    _pending_destructive = {
        "type": action_type,
        "value": value,
        "summary": summary,
        "ts": time.time(),
    }


def consume_pending_destructive(confirm_text):
    """Проверяет ответ пользователя на ожидающее деструктивное действие."""
    global _pending_destructive
    if not _pending_destructive:
        return None
    if time.time() - _pending_destructive["ts"] > 45.0:
        _pending_destructive = None
        return None
    low = (confirm_text or "").strip().lower()
    if any(w in low for w in ("да", "подтверждаю", "выполняй", "точно", "ok", "ок", "yes", "перезагружай", "перезагрузи", "ребутай", "ребутни", "выключай", "выключи", "вырубай", "выруби")):
        pending = _pending_destructive
        _pending_destructive = None
        return pending
    if any(w in low for w in ("нет", "отмена", "отмени", "стой", "не надо", "no")):
        _pending_destructive = None
        return {"cancelled": True}
    return None


def _needs_confirm(action_type, value):
    sc_cfg = get_system_control_config()
    if action_type in ("shutdown_system",) or (action_type == "power" and str(value).lower() == "shutdown"):
        return bool(sc_cfg.get("require_confirm_shutdown", sc_cfg.get("confirm_destructive", True)))
    if action_type == "reboot_system" or (action_type == "power" and str(value).lower() in ("reboot", "restart")):
        return bool(sc_cfg.get("require_confirm_reboot", sc_cfg.get("confirm_destructive", True)))
    if not sc_cfg.get("confirm_destructive", True):
        return False
    if action_type == "delete_path":
        return True
    if action_type == "power" and str(value).lower() in ("shutdown", "reboot", "restart"):
        return True
    if action_type == "kill_process":
        return True
    return False


_REBOOT_INTENT_RE = re.compile(
    r"^(?:мирель|кира|эй|пожалуйста|[,\s])*"
    r"(?:"
    r"(?:перезагрузи|перезагрузить|перезапусти|перезапустить|ребутни|ребутнуть|ребутай)\s+(?:пожалуйста\s+)?(?:мне\s+)?(?:пк|комп|компьютер|систему|ноут|ноутбук)"
    r"|(?:сделай|выполни)\s+ребут(?:\s+(?:пк|компьютера|системы))?"
    r"|ребут(?:\s+(?:пк|системы))?"
    r"|reboot(?:\s+(?:system|pc))?"
    r")(?:\s+без\s+подтверждения)?[\s!?.]*$",
    flags=re.IGNORECASE,
)

_SHUTDOWN_INTENT_RE = re.compile(
    r"^(?:мирель|кира|эй|пожалуйста|[,\s])*"
    r"(?:"
    r"(?:выключи|выключить|выключай|выруби|вырубить|вырубай|потуши|отключи)\s+(?:пожалуйста\s+)?(?:мне\s+)?(?:пк|комп|компьютер|систему|ноут|ноутбук)"
    r"|заверши(?:ть)?\s+работу(?:\s+(?:пк|компьютера|системы))?"
    r"|(?:shutdown|poweroff)(?:\s+(?:system|pc))?"
    r")(?:\s+без\s+подтверждения)?[\s!?.]*$",
    flags=re.IGNORECASE,
)


def parse_reboot_intent(raw_text):
    """Определяет явную команду перезагрузки ПК («перезагрузи ПК», «ребутни систему»)."""
    txt = str(raw_text or "").strip()
    if not txt:
        return False
    return bool(_REBOOT_INTENT_RE.match(txt))


def reboot_system(dry_run=False):
    """Выполняет перезагрузку системы через systemctl reboot (Linux) или shutdown /r (Windows)."""
    if IS_WINDOWS:
        cmd = ["shutdown", "/r", "/t", "0"]
        if dry_run:
            return _result(True, f"[dry-run] Готова выполнить: {' '.join(cmd)}", "reboot_system", "dry_run")
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=6, check=False)
            if res.returncode == 0:
                return _result(True, "Перезагружаю компьютер…", "reboot_system", "rc=0")
            err = (res.stderr or res.stdout or f"rc={res.returncode}").strip()
            return _result(False, f"Ошибка перезагрузки ({err}).", "reboot_system", err)
        except Exception as exc:
            return _result(False, f"Ошибка перезагрузки: {exc}", "reboot_system", exc)

    systemctl_bin = shutil.which("systemctl")
    if dry_run:
        avail = bool(systemctl_bin)
        _log_sys(f"action=reboot_system target='systemctl reboot' status=dry_run systemctl_found={avail}")
        if not avail:
            return _result(False, "[dry-run] systemctl не найден в PATH.", "reboot_system", "missing_systemctl")
        return _result(True, f"[dry-run] Ветка reboot_system готова: {systemctl_bin} reboot", "reboot_system", "dry_run_ok")

    if not systemctl_bin:
        return _result(False, "Не найдена команда systemctl для перезагрузки.", "reboot_system", "missing_systemctl")

    try:
        res = subprocess.run([systemctl_bin, "reboot"], capture_output=True, text=True, timeout=6, check=False)
        if res.returncode == 0:
            return _result(True, "Перезагружаю компьютер…", "reboot_system", "systemctl reboot rc=0")
        err_txt = (res.stderr or res.stdout or f"rc={res.returncode}").strip()
        low_err = err_txt.lower()
        if any(w in low_err for w in ("interactive authentication", "access denied", "polkit", "permission", "not authorized")):
            _log_sys(f"action=reboot_system status=error rc={res.returncode} reason=polkit_denied detail={err_txt!r}")
            return (
                f"Не хватило прав (polkit) для перезагрузки через systemctl reboot: {err_txt}. "
                "Нужны права polkit/systemd-logind или правило sudoers."
            )
        _log_sys(f"action=reboot_system status=error rc={res.returncode} detail={err_txt!r}")
        return f"Не удалось перезагрузить систему (systemctl reboot, rc={res.returncode}): {err_txt}"
    except Exception as exc:
        _log_sys(f"action=reboot_system status=exception detail={exc!r}")
        return f"Ошибка вызова systemctl reboot: {exc}"


def handle_reboot_request(raw_text="", dry_run=False, force=False):
    """Точка входа для reboot_system с учётом system_control.require_confirm_reboot."""
    sc_cfg = get_system_control_config()
    need_confirm = bool(sc_cfg.get("require_confirm_reboot", sc_cfg.get("confirm_destructive", True)))
    if "без подтверждения" in str(raw_text or "").lower():
        force = True
    if need_confirm and not force:
        set_pending_destructive("reboot_system", "reboot", "reboot_system: systemctl reboot")
        _log_sys(f"action=reboot_system status=awaiting_confirm raw={raw_text!r}")
        return "Подтверди перезагрузку ПК (systemctl reboot): скажи «да, подтверждаю» или «нет, отмена»."
    return reboot_system(dry_run=dry_run)


def parse_shutdown_intent(raw_text):
    """Определяет явную команду выключения ПК («выключи ПК», «выруби комп»)."""
    txt = str(raw_text or "").strip()
    if not txt:
        return False
    return bool(_SHUTDOWN_INTENT_RE.match(txt))


def _power_systemctl(subcmd, action_name, action_verb, dry_run=False):
    """Выполняет системную команду питания (reboot / poweroff) через systemctl."""
    systemctl_bin = shutil.which("systemctl")
    if dry_run:
        avail = bool(systemctl_bin)
        _log_sys(f"action={action_name} target='systemctl {subcmd}' status=dry_run systemctl_found={avail}")
        if not avail:
            return _result(False, f"[dry-run] systemctl не найден в PATH.", action_name, "missing_systemctl")
        return _result(True, f"[dry-run] Ветка {action_name} готова: {systemctl_bin} {subcmd}", action_name, "dry_run_ok")

    if not systemctl_bin:
        return _result(False, f"Не найдена команда systemctl ({subcmd}).", action_name, "missing_systemctl")

    try:
        res = subprocess.run([systemctl_bin, subcmd], capture_output=True, text=True, timeout=6, check=False)
        if res.returncode == 0:
            return _result(True, f"{action_verb} компьютер…", action_name, f"systemctl {subcmd} rc=0")
        err_txt = (res.stderr or res.stdout or f"rc={res.returncode}").strip()
        low_err = err_txt.lower()
        if any(w in low_err for w in ("interactive authentication", "access denied", "polkit", "permission", "not authorized")):
            _log_sys(f"action={action_name} status=error rc={res.returncode} reason=polkit_denied detail={err_txt!r}")
            return (
                f"Не хватило прав (polkit) для systemctl {subcmd}: {err_txt}. "
                "Нужны права polkit/systemd-logind или правило sudoers."
            )
        _log_sys(f"action={action_name} status=error rc={res.returncode} detail={err_txt!r}")
        return f"Не удалось выполнить systemctl {subcmd} (rc={res.returncode}): {err_txt}"
    except Exception as exc:
        _log_sys(f"action={action_name} status=exception detail={exc!r}")
        return f"Ошибка вызова systemctl {subcmd}: {exc}"


def shutdown_system(dry_run=False):
    """Выключает систему через systemctl poweroff (Linux) или shutdown /s (Windows)."""
    if IS_WINDOWS:
        cmd = ["shutdown", "/s", "/t", "0"]
        if dry_run:
            return _result(True, f"[dry-run] Готова выполнить: {' '.join(cmd)}", "shutdown_system", "dry_run")
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=6, check=False)
            if res.returncode == 0:
                return _result(True, "Выключаю компьютер…", "shutdown_system", "rc=0")
            err = (res.stderr or res.stdout or f"rc={res.returncode}").strip()
            return _result(False, f"Ошибка выключения ({err}).", "shutdown_system", err)
        except Exception as exc:
            return _result(False, f"Ошибка выключения: {exc}", "shutdown_system", exc)
    return _power_systemctl("poweroff", "shutdown_system", "Выключаю", dry_run=dry_run)


def handle_shutdown_request(raw_text="", dry_run=False, force=False):
    """Точка входа для shutdown_system с учётом system_control.require_confirm_shutdown / confirm_destructive."""
    sc_cfg = get_system_control_config()
    need_confirm = bool(sc_cfg.get("require_confirm_shutdown", sc_cfg.get("confirm_destructive", True)))
    if "без подтверждения" in str(raw_text or "").lower():
        force = True
    if need_confirm and not force:
        set_pending_destructive("shutdown_system", "shutdown", "shutdown_system: systemctl poweroff")
        _log_sys(f"action=shutdown_system status=awaiting_confirm raw={raw_text!r}")
        return "Подтверди выключение ПК (systemctl poweroff): скажи «да, подтверждаю» или «нет, отмена»."
    return shutdown_system(dry_run=dry_run)


# ─── Окна: фокус, сворачивание, переключение ───

def _niri_match_windows(query):
    """Находит окна в Niri по имени/алиасу/app_id/заголовку (с транслитом, алиасами и нечётким поиском)."""
    q = str(query or "").strip()
    if not q or IS_WINDOWS or not shutil.which("niri"):
        return []
    norm_q = normalize_app_query(q)
    hints = [q.lower(), norm_q]
    lat_q = _to_latin_phonetic(norm_q or q)
    if lat_q:
        hints.append(lat_q)
    try:
        res_t = resolve_launch_target(q)
        for h in (res_t.get("focus_hints") or []):
            if h:
                hints.append(str(h).lower())
        if res_t.get("chosen_target"):
            hints.append(Path(str(res_t["chosen_target"])).stem.lower())
    except Exception:
        pass
    hints = [h for h in dict.fromkeys(hints) if len(h) >= 2]
    try:
        out = subprocess.run(["niri", "msg", "-j", "windows"], capture_output=True, text=True, timeout=2, check=False)
        if out.returncode != 0 or not out.stdout.strip():
            return []
        windows = json.loads(out.stdout)
        matched = []
        for w in windows:
            app_id = str(w.get("app_id", ""))
            title = str(w.get("title", ""))
            if app_id in ("local.mirel.overlay", "Mirel3D"):
                continue
            hay = f"{app_id} {title}".lower()
            if any(h in hay for h in hints):
                matched.append(w)
        if matched:
            return matched

        # Нечёткий фолбэк по app_id и заголовку окна (например, Whisper «пинь геймс» -> «Epic Games Launcher»)
        best_w = None
        best_sc = 0.0
        for w in windows:
            app_id = str(w.get("app_id", ""))
            title = str(w.get("title", ""))
            if app_id in ("local.mirel.overlay", "Mirel3D"):
                continue
            for cand in (app_id, title):
                c_clean = _strip_launch_strip_chars(cand)
                if not c_clean:
                    continue
                for h in hints:
                    sc = difflib.SequenceMatcher(None, h, c_clean).ratio()
                    if len(h) >= 4 and len(c_clean) >= 4:
                        for part in c_clean.split():
                            if len(part) >= 4:
                                sc = max(sc, difflib.SequenceMatcher(None, h, part).ratio() * 0.95)
                    if sc > best_sc:
                        best_sc = sc
                        best_w = w
        if best_sc >= 0.66 and best_w is not None:
            return [best_w]
        return []
    except Exception:
        return []


def focus_window(query):
    """Переводит окно в фокус по имени/заголовку/алиасу (Windows + Linux/Niri)."""
    q = str(query or "").strip()
    if not q:
        return _result(False, "Не указано имя окна.", "focus_window")
    try:
        if IS_WINDOWS:
            safe_q = q.replace("'", "''")
            ps = (
                f"$w = (Get-Process | Where-Object {{ $_.MainWindowTitle -like '*{safe_q}*' -or $_.ProcessName -like '*{safe_q}*' }} | Select-Object -First 1);"
                "if ($w) { $ws = New-Object -ComObject WScript.Shell; $ws.AppActivate($w.Id) | Out-Null; Write-Output $w.MainWindowTitle } else { exit 2 }"
            )
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=4, check=False)
            if res.returncode == 0:
                return _result(True, f"Переключила фокус на «{res.stdout.strip() or q}».", "focus_window")
            return _result(False, f"Окно «{q}» не найдено.", "focus_window", res.stderr)
        wins = _niri_match_windows(q)
        if wins:
            w = wins[0]
            wid = str(w.get("id"))
            subprocess.run(["niri", "msg", "action", "focus-window", "--id", wid], timeout=2, check=False)
            return _result(True, f"Переключила фокус на «{w.get('title') or w.get('app_id')}».", "focus_window")
        return _result(False, f"Окно «{q}» не найдено.", "focus_window")
    except Exception as exc:
        return _result(False, f"Ошибка фокусировки окна: {exc}", "focus_window", exc)


def close_niri_window(query):
    """Аккуратно закрывает окно в Niri по имени/алиасу через IPC."""
    wins = _niri_match_windows(query)
    if not wins:
        return None
    w = wins[0]
    wid = str(w.get("id"))
    label = str(w.get("title") or w.get("app_id") or query)
    res = subprocess.run(["niri", "msg", "action", "close-window", "--id", wid], capture_output=True, text=True, timeout=2, check=False)
    if res.returncode == 0:
        _log_sys(f"action=close_window id={wid} app={w.get('app_id')!r} rc=0")
        return _result(True, f"Закрыла {label}.", "close_app")
    return None


def move_window_to_workspace(query, ws_idx):
    """Переносит указанное окно (или активное) на заданный рабочий стол Niri."""
    if IS_WINDOWS or not shutil.which("niri"):
        return _result(False, "Перенос окон между столами доступен только на Linux/Niri.", "move_window_ws")
    try:
        idx = max(1, min(10, int(ws_idx)))
        if query and query.strip() not in ("это окно", "текущее окно", "окно", ""):
            wins = _niri_match_windows(query)
            if not wins:
                return _result(False, f"Окно «{query}» не найдено в Niri.", "move_window_ws")
            wid = str(wins[0].get("id"))
            subprocess.run(["niri", "msg", "action", "focus-window", "--id", wid], timeout=2, check=False)
            label = str(wins[0].get("title") or wins[0].get("app_id") or query)
        else:
            label = "текущее окно"
        res = subprocess.run(["niri", "msg", "action", "move-column-to-workspace", str(idx)], capture_output=True, text=True, timeout=2, check=False)
        if res.returncode != 0:
            res = subprocess.run(["niri", "msg", "action", "move-window-to-workspace", str(idx)], capture_output=True, text=True, timeout=2, check=False)
        if res.returncode == 0:
            _log_sys(f"action=move_window_ws target={label!r} ws={idx} rc=0")
            return _result(True, f"Перенесла {label} на {idx}-й рабочий стол.", "move_window_ws")
        return _result(False, f"Не удалось перенести окно: {res.stderr.strip() or res.returncode}", "move_window_ws")
    except Exception as exc:
        return _result(False, f"Ошибка переноса окна: {exc}", "move_window_ws", exc)


def maximize_niri_window(query="", fullscreen=False):
    """Разворачивает окно в Niri на максимум столбца или в полный экран."""
    if IS_WINDOWS or not shutil.which("niri"):
        return _result(False, "Управление окнами Niri доступно только на Linux.", "niri")
    if query and query.strip() not in ("это окно", "окно", "текущее окно"):
        wins = _niri_match_windows(query)
        if wins:
            subprocess.run(["niri", "msg", "action", "focus-window", "--id", str(wins[0].get("id"))], timeout=2, check=False)
    act = "fullscreen-window" if fullscreen else "maximize-column"
    res = subprocess.run(["niri", "msg", "action", act], capture_output=True, text=True, timeout=2, check=False)
    if res.returncode == 0:
        return _result(True, "Развернула окно на весь экран." if fullscreen else "Развернула окно.", "niri")
    return _result(False, f"Не удалось развернуть окно: {res.stderr.strip() or res.returncode}", "niri")


def diagnose_service_crash(target_query):
    """Проверяет свежие логи journalctl по приложению/сервису и ищет причину падения в Arch Wiki."""
    q = str(target_query or "").strip()
    if IS_WINDOWS or not shutil.which("journalctl"):
        return _result(False, "Чтение journalctl доступно только на Linux.", "diagnose_crash")
    hints = [t for t in re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9._\-]{3,}", q.lower()) if t not in ("почему", "упал", "упала", "упало", "закрылся", "случилось", "логи", "лог", "проверь", "ошибка")]
    lat_hints = [_to_latin_phonetic(h) if re.search(r"[а-я]", h) else h for h in hints]
    search_terms = list(dict.fromkeys([h for h in (hints + lat_hints) if len(h) >= 3]))
    try:
        res = subprocess.run(
            ["journalctl", "--user", "-n", "60", "--no-pager", "-p", "err..warning"],
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
        lines = [l.strip() for l in (res.stdout or "").splitlines() if l.strip()]
        if search_terms:
            matched = [l for l in lines if any(t in l.lower() for t in search_terms)]
        else:
            matched = lines[-5:]
        if not matched and search_terms:
            # Берём и обычные сообщения без -p err
            res2 = subprocess.run(["journalctl", "--user", "-n", "80", "--no-pager"], capture_output=True, text=True, timeout=4.0, check=False)
            matched = [l.strip() for l in (res2.stdout or "").splitlines() if any(t in l.lower() for t in search_terms)]
        snippet = matched[-1][:220] if matched else ""
        from adapters.arch_wiki import diagnose_error_with_wiki
        wiki = diagnose_error_with_wiki(f"{snippet} {' '.join(lat_hints)}".strip() or q)
        if snippet:
            msg = f"Нашла в логах: {snippet}."
            if wiki.get("ok"):
                msg += f" {wiki['summary']}"
            return _result(True, msg, "diagnose_crash")
        if wiki.get("ok"):
            return _result(True, f"Свежих ошибок в journalctl не видно, но по Arch Wiki: {wiki['summary']}", "diagnose_crash")
        return _result(True, f"В свежих логах journalctl ошибок по «{q}» не нашла.", "diagnose_crash")
    except Exception as exc:
        return _result(False, f"Ошибка чтения логов journalctl: {exc}", "diagnose_crash", exc)


def get_pc_health_alert():
    """Проверяет температуру CPU/GPU, свободную RAM и место на /; возвращает предупреждение только при проблеме."""
    if IS_WINDOWS:
        return None
    alerts = []
    # 1. Диск /
    try:
        du = shutil.disk_usage("/")
        free_gb = du.free / (1024 ** 3)
        if free_gb < 4.0:
            alerts.append(f"на диске осталось мало места ({free_gb:.1f} ГБ) — можно почистить кэш pacman")
    except OSError:
        pass
    # 2. RAM (/proc/meminfo)
    try:
        mem_total = 0
        mem_avail = 0
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                mem_total = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                mem_avail = int(line.split()[1])
        if mem_total > 0 and (mem_avail / mem_total) < 0.08:
            alerts.append(f"свободной памяти осталось меньше 8% ({mem_avail // 1024} МБ)")
    except Exception:
        pass
    # 3. Температуры (/sys/class/thermal)
    try:
        max_temp = 0.0
        for tp in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
            try:
                val = int(tp.read_text(encoding="utf-8").strip()) / 1000.0
                if 20.0 <= val <= 130.0 and val > max_temp:
                    max_temp = val
            except Exception:
                pass
        if max_temp >= 90.0:
            alerts.append(f"высокая температура процессора/датчика: {max_temp:.0f}°C")
    except Exception:
        pass
    if not alerts:
        return None
    return "Ой, проверь ПК: " + "; ".join(alerts) + "."


def publish_github_patch(commit_msg=""):
    """Проверяет синтаксис, коммитит изменения (без секретов из .gitignore) и пушит новый патч на GitHub."""
    if not shutil.which("git"):
        return _result(False, "Не найден git в системе.", "github_patch")
    if not (BASE_DIR / ".git").exists():
        return _result(False, "Папка проекта не привязана к git-репозиторию.", "github_patch")

    try:
        st = subprocess.run(["git", "status", "--porcelain"], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=6, check=False)
        if st.returncode != 0:
            return _result(False, f"Ошибка git status: {st.stderr.strip()}", "github_patch")
        changed_lines = [l for l in st.stdout.splitlines() if l.strip()]
        if not changed_lines:
            return _result(True, "На GitHub уже актуальная версия — новых изменений для патча нет.", "github_patch")

        # 1. Проверка синтаксиса всех .py файлов перед отправкой патча
        py_files = [str(p) for p in sorted(BASE_DIR.glob("*.py")) + sorted((BASE_DIR / "adapters").glob("*.py"))]
        if py_files:
            comp = subprocess.run([sys.executable, "-m", "py_compile", *py_files], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=20, check=False)
            if comp.returncode != 0:
                err = (comp.stderr or comp.stdout or "").strip()[:240]
                return _result(False, f"Патч отменён: ошибка синтаксиса перед пушем: {err}", "github_patch")

        # 2. Индексируем изменения с соблюдением .gitignore и жёсткой проверкой, что секреты не попали
        subprocess.run(["git", "add", "-A"], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=10, check=False)
        forbidden = {"config.json", "memory.json", "memory_rag.db", "history.json", "mirel.log", "telegram.session", "telegram_config.json", "config/app_aliases.user.json"}
        cached = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=6, check=False)
        staged = [f.strip() for f in cached.stdout.splitlines() if f.strip()]
        for sf in list(staged):
            if sf in forbidden or sf.startswith(("dist/", ".venv/", "data/")) or "credentials" in sf or "token" in sf:
                subprocess.run(["git", "reset", "HEAD", "--", sf], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=5, check=False)
                staged.remove(sf)
        if not staged:
            return _result(True, "После фильтрации личных файлов нечего коммитить на GitHub.", "github_patch")

        # 3. Коммит и пуш в текущую ветку
        br = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=4, check=False)
        branch = br.stdout.strip() or "main"
        summary_files = ", ".join(staged[:4]) + (f" (+{len(staged) - 4})" if len(staged) > 4 else "")
        msg = str(commit_msg or "").strip() or f"Mirel patch {time.strftime('%Y-%m-%d %H:%M')}: {summary_files}"
        cm = subprocess.run(["git", "commit", "-m", msg], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=12, check=False)
        if cm.returncode != 0:
            err = (cm.stderr or cm.stdout or "").strip()[:240]
            return _result(False, f"Не удалось создать коммит: {err}", "github_patch")

        ps = subprocess.run(["git", "push", "origin", branch], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=30, check=False)
        if ps.returncode != 0:
            err = (ps.stderr or ps.stdout or "").strip()[:260]
            _log_sys(f"action=github_patch status=push_error branch={branch} err={err!r}")
            return _result(False, f"Коммит создан локально, но git push не прошёл (проверь токен/доступ к GitHub): {err}", "github_patch")

        rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=4, check=False)
        short_sha = rev.stdout.strip() or "ok"
        _log_sys(f"action=github_patch status=pushed branch={branch} commit={short_sha} files={len(staged)}")
        return _result(True, f"Выложила новый патч на GitHub (ветка {branch}, коммит {short_sha}, файлов: {len(staged)}).", "github_patch")
    except Exception as exc:
        return _result(False, f"Ошибка публикации патча на GitHub: {exc}", "github_patch", exc)


def pull_github_updates():
    """Безопасно подтягивает обновления с GitHub (git pull --ff-only), не трогая config.json и memory.json, и перечисляет что обновилось."""
    if not shutil.which("git"):
        return _result(False, "Не найден git в системе.", "github_pull")
    if not (BASE_DIR / ".git").exists():
        return _result(False, "Эта папка не является git-репозиторием.", "github_pull")
    try:
        br = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=4, check=False)
        branch = br.stdout.strip() or "main"
        old_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=4, check=False).stdout.strip()
        res = subprocess.run(["git", "pull", "--ff-only", "origin", branch], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=25, check=False)
        out = (res.stdout or res.stderr or "").strip()
        if res.returncode != 0:
            _log_sys(f"action=github_pull status=error branch={branch} detail={out[:200]!r}")
            return _result(False, f"Не удалось обновиться с GitHub: {out[:200]}", "github_pull")
        new_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=4, check=False).stdout.strip()
        _log_sys(f"action=github_pull status=ok branch={branch} out={out[:120]!r}")
        migrated_keys = []
        try:
            from brain import migrate_config_from_example
            migrated_keys = migrate_config_from_example(save_if_changed=True)
        except Exception:
            pass
        if old_head and new_head and old_head == new_head:
            extra = f" Конфиг дополнен: {', '.join(migrated_keys)}." if migrated_keys else ""
            return _result(True, f"У тебя уже стоит самая свежая версия Мирель!{extra}", "github_pull")
        changelog = ""
        if old_head and new_head:
            lg = subprocess.run(["git", "log", "--oneline", "-n", "3", f"{old_head}..{new_head}"], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=4, check=False)
            lines = [l.strip() for l in lg.stdout.splitlines() if l.strip()]
            if lines:
                changelog = " Что нового: " + "; ".join(lines) + "."
        if migrated_keys:
            changelog += f" Новые настройки в config.json: {', '.join(migrated_keys)}."
        return _result(True, f"Обновила Мирель с GitHub ({branch})!{changelog}", "github_pull")
    except Exception as exc:
        return _result(False, f"Ошибка обновления с GitHub: {exc}", "github_pull", exc)


_IMPORTANT_PKG_RE = re.compile(
    r"^(?:linux(?:-cachyos|-zen|-lts)?|mesa|vulkan|nvidia|amd|pipewire|wireplumber|niri|wayland|qt6|python|firefox|discord|vesktop|telegram|spotify|steam|obs|pacman)$",
    re.I,
)


def _check_windows_winget_updates():
    """Проверяет доступные обновления программ на Windows через winget upgrade."""
    winget_bin = shutil.which("winget")
    if not winget_bin:
        return {"ok": False, "count": 0, "highlights": [], "text": "Менеджер пакетов winget не найден на этом ПК."}
    try:
        kwargs = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 25,
            "check": False,
        }
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        res = subprocess.run([winget_bin, "upgrade", "--accept-source-agreements"], **kwargs)
    except Exception as exc:
        return {"ok": False, "count": 0, "highlights": [], "text": f"Не удалось проверить обновления через winget: {exc}"}

    raw_lines = [ln.rstrip() for ln in (res.stdout or "").splitlines()]
    sep_idx = -1
    for i, ln in enumerate(raw_lines):
        if re.match(r"^-{5,}\s*$", ln.strip()):
            sep_idx = i
            break

    packages = []
    if sep_idx >= 0:
        for ln in raw_lines[sep_idx + 1:]:
            s = ln.strip()
            if not s:
                break
            low = s.lower()
            if re.match(r"^\d+\s+(upgrade|upgrades|обновлен)", low) or "available" in low and "  " not in s:
                break
            cols = re.split(r"\s{2,}", s)
            if len(cols) >= 2 and cols[0]:
                packages.append(cols[0])

    total = len(packages)
    if total == 0:
        return {"ok": True, "count": 0, "highlights": [], "text": "Все программы через winget уже обновлены до последних версий!"}

    highlights = [p for p in packages if _IMPORTANT_PKG_RE.search(p)]
    top_show = highlights[:5] or packages[:5]
    hl_part = f" Важные: {', '.join(top_show)}." if top_show else ""
    msg = f"Через winget доступно обновлений программ: {total}.{hl_part} Если хочешь обновить — скажи «обнови программы»."
    _log_sys(f"action=check_updates_win total={total} highlights={top_show!r}")
    return {"ok": True, "count": total, "highlights": top_show, "text": msg}


def check_system_updates():
    """Проверяет доступные обновления пакетов (Linux: pacman/AUR, Windows: winget) и выделяет важные пакеты."""
    if IS_WINDOWS:
        return _check_windows_winget_updates()
    lines = []
    try:
        if shutil.which("checkupdates"):
            res = subprocess.run(["checkupdates", "--nocolor"], capture_output=True, text=True, timeout=18, check=False)
            if res.returncode in (0, 2):
                lines = [l.strip() for l in res.stdout.splitlines() if l.strip()]
        elif shutil.which("pacman"):
            res = subprocess.run(["pacman", "-Qu"], capture_output=True, text=True, timeout=8, check=False)
            if res.returncode == 0:
                lines = [l.strip() for l in res.stdout.splitlines() if l.strip()]
    except Exception as exc:
        return {"ok": False, "count": 0, "highlights": [], "text": f"Не удалось проверить обновления: {exc}"}

    aur_lines = []
    helper = shutil.which("paru") or shutil.which("yay")
    if helper:
        try:
            r_aur = subprocess.run([helper, "-Qua"], capture_output=True, text=True, timeout=12, check=False)
            if r_aur.returncode == 0:
                aur_lines = [l.strip() for l in r_aur.stdout.splitlines() if l.strip()]
        except Exception:
            pass

    all_updates = lines + aur_lines
    total = len(all_updates)
    if total == 0:
        return {"ok": True, "count": 0, "highlights": [], "text": "Все пакеты системы уже обновлены до последних версий!"}

    highlights = []
    other = []
    for ln in all_updates:
        pkg = ln.split()[0]
        if _IMPORTANT_PKG_RE.match(pkg) or pkg.startswith(("linux-", "mesa-", "nvidia-", "qt6-")):
            highlights.append(ln)
        else:
            other.append(pkg)

    top_show = [h.split()[0] for h in highlights[:5]] or other[:5]
    hl_part = f" Важные: {', '.join(top_show)}." if top_show else ""
    aur_part = f" (включая {len(aur_lines)} из AUR)" if aur_lines else ""
    msg = f"Доступно обновлений пакетов: {total}{aur_part}.{hl_part} Если хочешь обновить — скажи «обнови систему»."
    _log_sys(f"action=check_updates total={total} aur={len(aur_lines)} highlights={top_show!r}")
    return {"ok": True, "count": total, "highlights": top_show, "text": msg}


def upgrade_system_packages():
    """Запускает обновление системы/программ (Linux: paru/yay/pacman -Syu, Windows: winget upgrade --all)."""
    if IS_WINDOWS:
        winget_bin = shutil.which("winget")
        if not winget_bin:
            return _result(False, "Менеджер пакетов winget не найден на этом ПК.", "upgrade_system")
        try:
            subprocess.Popen(
                ["cmd", "/c", "start", "Mirel - Обновление программ", "cmd", "/k",
                 "winget upgrade --all --accept-package-agreements --accept-source-agreements"],
                shell=False,
            )
            _log_sys("action=upgrade_system_win tool=winget")
            return _result(True, "Открыла окно консоли для обновления программ через winget.", "upgrade_system")
        except Exception as exc:
            return _result(False, f"Не удалось запустить winget upgrade: {exc}", "upgrade_system", exc)
    from adapters.arch_wiki import check_arch_news_warnings
    news_warns = check_arch_news_warnings(limit=3)
    warn_note = f" Внимание, в новостях Arch есть важное предупреждение: {news_warns[0]}." if news_warns else ""

    helper = shutil.which("paru") or shutil.which("yay")
    if helper:
        cmd = f"{Path(helper).name} -Syu; echo; read -p 'Готово! Нажми Enter чтобы закрыть...'"
    elif shutil.which("pacman"):
        cmd = "sudo pacman -Syu; echo; read -p 'Готово! Нажми Enter чтобы закрыть...'"
    else:
        return _result(False, "Не найден менеджер пакетов pacman/paru/yay.", "upgrade_system")

    term = _find_terminal_binary()
    if term:
        args = [term, "-e", "bash", "-c", cmd] if "gnome-terminal" not in term else [term, "--", "bash", "-c", cmd]
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        _log_sys(f"action=upgrade_system terminal={Path(term).name} news_warnings={len(news_warns)}")
        return _result(True, f"Открыла терминал для обновления системы ({'paru/yay' if helper else 'pacman -Syu'}).{warn_note}", "upgrade_system")
    return _result(False, f"Выполни в терминале: {'paru -Syu' if helper else 'sudo pacman -Syu'}.{warn_note}", "upgrade_system")


def get_disk_hogs():
    """Показывает самые тяжёлые папки в домашней директории и размер кэша pacman."""
    if IS_WINDOWS:
        return "Анализ тяжёлых папок сейчас доступен на Linux."
    try:
        res = subprocess.run(
            ["bash", "-lc", f"du -x -h --max-depth=1 {shlex.quote(str(Path.home()))} 2>/dev/null | sort -hr | head -n 6"],
            capture_output=True,
            text=True,
            timeout=25.0,
            check=False,
        )
        top = []
        for ln in res.stdout.splitlines():
            p = ln.strip().split(None, 1)
            if len(p) == 2 and p[1] != str(Path.home()):
                top.append(f"{Path(p[1]).name}: {p[0]}")
        du = shutil.disk_usage("/")
        free_gb = du.free / (1024 ** 3)
        pac_cache = ""
        if Path("/var/cache/pacman/pkg").exists():
            pr = subprocess.run(["du", "-sh", "/var/cache/pacman/pkg"], capture_output=True, text=True, timeout=6.0, check=False)
            if pr.returncode == 0 and pr.stdout.strip():
                pac_cache = f" Кэш pacman: {pr.stdout.split()[0]}."
        return f"Свободно на /: {free_gb:.1f} ГБ.{pac_cache} Самые тяжёлые папки: {', '.join(top[:5])}."
    except Exception as exc:
        return f"Не удалось проверить место на диске: {exc}"


def clean_system_cache():
    """Безопасно чистит кэш миниатюр, старый mirel.log и кэш pacman (paccache -rk2)."""
    if IS_WINDOWS:
        return "Очистка кэша сейчас поддерживается на Linux."
    freed = []
    # 1. Миниатюры ~/.cache/thumbnails
    thumbs = Path.home() / ".cache" / "thumbnails"
    if thumbs.exists():
        try:
            shutil.rmtree(thumbs, ignore_errors=True)
            thumbs.mkdir(parents=True, exist_ok=True)
            freed.append("миниатюры ~/.cache/thumbnails")
        except Exception:
            pass
    # 2. Урезаем mirel.log, если > 2 МБ
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2 * 1024 * 1024:
        try:
            tail_lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-1500:]
            LOG_FILE.write_text("\n".join(tail_lines) + "\n", encoding="utf-8")
            freed.append("старые строки mirel.log")
        except Exception:
            pass
    # 3. paccache -rk2 через pkexec (оставляет 2 последние версии пакетов)
    if shutil.which("paccache") and shutil.which("pkexec"):
        try:
            r = subprocess.run(["pkexec", "paccache", "-rk2"], capture_output=True, text=True, timeout=60.0, check=False)
            if r.returncode == 0:
                freed.append("кэш pacman (paccache -rk2)")
        except Exception:
            pass
    if freed:
        _log_sys(f"action=clean_cache cleaned={freed!r}")
        return "Почистила кэш: " + ", ".join(freed) + "."
    return "Кэш и так почти пустой, чистить нечего."


def set_brightness(value):
    """Устанавливает или регулирует яркость экрана (Linux: brightnessctl; Windows: WMI)."""
    raw = str(value or "").strip().lower()
    if IS_WINDOWS:
        try:
            if raw in ("up", "brighter", "ярче", "+"):
                ps = "$b=(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightness).CurrentBrightness; $n=[Math]::Min(100,$b+10); (Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,$n); Write-Output $n"
            elif raw in ("down", "darker", "темнее", "тише", "-"):
                ps = "$b=(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightness).CurrentBrightness; $n=[Math]::Max(5,$b-10); (Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,$n); Write-Output $n"
            else:
                m = re.search(r"(\d{1,3})", raw)
                if not m:
                    return _result(False, f"Не поняла уровень яркости: {raw}.", "set_brightness")
                pct = max(5, min(100, int(m.group(1))))
                ps = f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{pct}); Write-Output {pct}"
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=4, check=False)
            if res.returncode == 0:
                return _result(True, f"Яркость экрана: {res.stdout.strip() or raw}%.", "set_brightness")
            return _result(False, "Монитор не поддерживает программную яркость WMI.", "set_brightness", res.stderr)
        except Exception as exc:
            return _result(False, f"Ошибка яркости Windows: {exc}", "set_brightness", exc)
    bctl = shutil.which("brightnessctl")
    if not bctl:
        return _result(False, "Не найдена утилита brightnessctl.", "set_brightness")
    try:
        if raw in ("up", "brighter", "ярче", "+"):
            arg = "+10%"
        elif raw in ("down", "darker", "темнее", "тише", "-"):
            arg = "10%-"
        else:
            m = re.search(r"(\d{1,3})", raw)
            if not m:
                return _result(False, f"Не поняла уровень яркости: {raw}.", "set_brightness")
            pct = max(5, min(100, int(m.group(1))))
            arg = f"{pct}%"
        res = subprocess.run([bctl, "set", arg], capture_output=True, text=True, timeout=3, check=False)
        if res.returncode == 0:
            _log_sys(f"action=set_brightness arg={arg} rc=0")
            return _result(True, f"Яркость экрана: {arg}.", "set_brightness")
        return _result(False, f"Не удалось изменить яркость (rc={res.returncode}): {res.stderr.strip() or res.stdout.strip()}", "set_brightness")
    except Exception as exc:
        return _result(False, f"Ошибка яркости: {exc}", "set_brightness", exc)


def minimize_window(query=""):
    """Сворачивает указанное или активное окно (Windows: SW_MINIMIZE; Linux: Niri/xdotool)."""
    q = str(query or "").strip()
    try:
        if IS_WINDOWS:
            safe_q = q.replace("'", "''")
            if q:
                ps = (
                    f"$sig='[DllImport(\"user32.dll\")] public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);';"
                    f"Add-Type -MemberDefinition $sig -Name WinAPI -Namespace M;"
                    f"$p = Get-Process | Where-Object {{ $_.MainWindowTitle -like '*{safe_q}*' -or $_.ProcessName -like '*{safe_q}*' }} | Select-Object -First 1;"
                    f"if ($p -and $p.MainWindowHandle -ne 0) {{ [M.WinAPI]::ShowWindowAsync($p.MainWindowHandle, 6) | Out-Null; Write-Output $p.MainWindowTitle }} else {{ exit 2 }}"
                )
            else:
                ps = (
                    "$sig='[DllImport(\"user32.dll\")] public static extern IntPtr GetForegroundWindow(); "
                    "[DllImport(\"user32.dll\")] public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);';"
                    "Add-Type -MemberDefinition $sig -Name WinAPI2 -Namespace M;"
                    "$h = [M.WinAPI2]::GetForegroundWindow(); [M.WinAPI2]::ShowWindowAsync($h, 6) | Out-Null; Write-Output 'active'"
                )
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=4, check=False)
            if res.returncode == 0:
                return _result(True, f"Свернула окно «{res.stdout.strip() or q or 'активное'}».", "minimize_window")
            return _result(False, f"Не удалось свернуть окно «{q}».", "minimize_window", res.stderr)
        return _result(False, "Сворачивание окон на Niri не поддерживается (можно переключить воркспейс или закрыть).", "minimize_window")
    except Exception as exc:
        return _result(False, f"Ошибка сворачивания: {exc}", "minimize_window", exc)


# ─── Горячие клавиши и ввод текста ───

def send_hotkey(keys_str):
    """Нажимает комбинацию клавиш (Wayland: wtype/ydotool; Windows/X11: pyautogui)."""
    raw = str(keys_str or "").strip().lower()
    if not raw:
        return _result(False, "Не указана комбинация клавиш.", "hotkey")
    parts = [p.strip() for p in raw.replace("-", "+").split("+") if p.strip()]
    if not IS_WINDOWS and os.environ.get("WAYLAND_DISPLAY"):
        wtype_bin = shutil.which("wtype")
        if wtype_bin:
            mod_map = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift", "win": "logo", "super": "logo", "meta": "logo"}
            mods = [mod_map[p] for p in parts if p in mod_map]
            keys = [p for p in parts if p not in mod_map]
            if keys:
                cmd = [wtype_bin]
                for m in mods:
                    cmd += ["-M", m]
                for k in keys:
                    cmd += ["-k", k]
                for m in reversed(mods):
                    cmd += ["-m", m]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)
                if res.returncode == 0:
                    return _result(True, f"Нажала комбинацию {'+'.join(parts)}.", "hotkey")
        return _result(False, "Для горячих клавиш на Wayland установи `wtype` (sudo pacman -S wtype).", "hotkey")
    try:
        import pyautogui
        pyautogui.FAILSAFE = True
        pyautogui.hotkey(*parts)
        return _result(True, f"Нажала комбинацию {'+'.join(parts)}.", "hotkey")
    except ImportError:
        return _result(False, "Для горячих клавиш нужен wtype (Wayland) или pyautogui.", "hotkey")
    except Exception as exc:
        return _result(False, f"Ошибка нажатия клавиш: {exc}", "hotkey", exc)


def type_text_input(text):
    """Вводит текст в активное окно (Wayland: wtype/wl-copy; Windows: pyautogui)."""
    txt = str(text or "")
    if not txt:
        return _result(False, "Пустой текст для ввода.", "type_text")
    if not IS_WINDOWS and os.environ.get("WAYLAND_DISPLAY"):
        wtype_bin = shutil.which("wtype")
        if wtype_bin:
            if any(ord(c) > 127 for c in txt) and shutil.which("wl-copy"):
                set_clipboard(txt)
                res = subprocess.run([wtype_bin, "-M", "ctrl", "-k", "v", "-m", "ctrl"], capture_output=True, text=True, timeout=3, check=False)
            else:
                res = subprocess.run([wtype_bin, txt], capture_output=True, text=True, timeout=3, check=False)
            if res.returncode == 0:
                return _result(True, "Ввела текст.", "type_text", f"len={len(txt)}")
        return _result(False, "Для ввода текста на Wayland установи `wtype` (sudo pacman -S wtype).", "type_text")
    try:
        import pyautogui
        pyautogui.FAILSAFE = True
        if IS_WINDOWS and any(ord(c) > 127 for c in txt):
            set_clipboard(txt)
            pyautogui.hotkey("ctrl", "v")
        else:
            pyautogui.write(txt, interval=0.01)
        return _result(True, "Ввела текст.", "type_text", f"len={len(txt)}")
    except ImportError:
        return _result(False, "Для ввода текста нужен wtype (Wayland) или pyautogui.", "type_text")
    except Exception as exc:
        return _result(False, f"Ошибка ввода текста: {exc}", "type_text", exc)


# ─── Буфер обмена ───

def read_clipboard_raw():
    """Возвращает сырой текст буфера обмена (Windows: Get-Clipboard; Linux: wl-paste/xclip)."""
    try:
        if IS_WINDOWS:
            res = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard"], capture_output=True, text=True, timeout=3, check=False)
            return res.stdout.strip() if res.returncode == 0 else ""
        if shutil.which("wl-paste"):
            res = subprocess.run(["wl-paste", "--no-newline"], capture_output=True, text=True, timeout=2, check=False)
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        if shutil.which("xclip"):
            res = subprocess.run(["xclip", "-o", "-selection", "clipboard"], capture_output=True, text=True, timeout=2, check=False)
            if res.returncode == 0:
                return res.stdout.strip()
    except Exception:
        pass
    return ""


def get_clipboard():
    try:
        if IS_WINDOWS:
            res = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard"], capture_output=True, text=True, timeout=3, check=False)
            txt = res.stdout.strip()
            return _result(True, f"В буфере обмена: {txt[:220]}" if txt else "Буфер обмена пуст.", "clipboard_get")
        if shutil.which("wl-paste"):
            res = subprocess.run(["wl-paste", "--no-newline"], capture_output=True, text=True, timeout=2, check=False)
            txt = res.stdout.strip()
            return _result(True, f"В буфере обмена: {txt[:220]}" if txt else "Буфер обмена пуст.", "clipboard_get")
        return _result(False, "Не найдена утилита чтения буфера обмена (wl-paste).", "clipboard_get")
    except Exception as exc:
        return _result(False, f"Ошибка чтения буфера: {exc}", "clipboard_get", exc)


def set_clipboard(text):
    txt = str(text or "")
    try:
        if IS_WINDOWS:
            subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ([Console]::In.ReadToEnd())"], input=txt, text=True, timeout=3, check=False)
            return _result(True, "Скопировала текст в буфер обмена.", "clipboard_set", f"len={len(txt)}")
        if shutil.which("wl-copy"):
            subprocess.run(["wl-copy"], input=txt, text=True, timeout=2, check=False)
            return _result(True, "Скопировала текст в буфер обмена.", "clipboard_set", f"len={len(txt)}")
        return _result(False, "Не найдена утилита wl-copy.", "clipboard_set")
    except Exception as exc:
        return _result(False, f"Ошибка записи буфера: {exc}", "clipboard_set", exc)


# ─── Устройства вывода звука ───

def set_output_device(device_name):
    """Меняет устройство вывода звука в конфиге Мирель (audio.output_device)."""
    dev = str(device_name or "auto").strip()
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
        cfg.setdefault("audio", {})["output_device"] = dev
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        return _result(True, f"Устройство вывода звука Мирель переключено на: {dev}.", "set_output_device")
    except Exception as exc:
        return _result(False, f"Не удалось сменить устройство вывода: {exc}", "set_output_device", exc)


# ─── Файлы и папки ───

def _expand_path(raw):
    return Path(os.path.expandvars(os.path.expanduser(str(raw or "").strip())))


def open_path(raw_path):
    p = _expand_path(raw_path)
    if not p.exists():
        return _result(False, f"Путь не найден: {p}", "open_path")
    try:
        if IS_WINDOWS:
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=_build_session_env())
        return _result(True, f"Открыла: {p.name}", "open_path", str(p))
    except Exception as exc:
        return _result(False, f"Не удалось открыть {p}: {exc}", "open_path", exc)


def create_path(payload):
    """Создаёт файл или папку. payload: {path, kind: 'file'|'dir', content?: ''} или строка пути."""
    try:
        if isinstance(payload, dict):
            p = _expand_path(payload.get("path", ""))
            kind = str(payload.get("kind", "dir" if not p.suffix else "file")).lower()
            content = str(payload.get("content", ""))
        else:
            p = _expand_path(payload)
            kind = "file" if p.suffix else "dir"
            content = ""
        if kind == "dir":
            p.mkdir(parents=True, exist_ok=True)
            return _result(True, f"Создала папку: {p}", "create_path")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return _result(True, f"Создала файл: {p}", "create_path")
    except Exception as exc:
        return _result(False, f"Ошибка создания: {exc}", "create_path", exc)


def move_or_rename_path(payload, action_name="move_path"):
    if not isinstance(payload, dict) or not payload.get("src") or not payload.get("dst"):
        return _result(False, "Нужны поля src и dst.", action_name)
    src = _expand_path(payload["src"])
    dst = _expand_path(payload["dst"])
    if not src.exists():
        return _result(False, f"Источник не найден: {src}", action_name)
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return _result(True, f"Переместила {src.name} → {dst}.", action_name)
    except Exception as exc:
        return _result(False, f"Ошибка перемещения: {exc}", action_name, exc)


def read_path(raw_path):
    p = _expand_path(raw_path)
    if not p.exists():
        return _result(False, f"Путь не найден: {p}", "read_path")
    try:
        if p.is_dir():
            items = sorted(x.name for x in p.iterdir())[:25]
            return _result(True, f"Содержимое {p.name}: {', '.join(items) or 'пусто'}.", "read_path")
        text = p.read_text(encoding="utf-8", errors="replace")[:400]
        return _result(True, f"Начало файла {p.name}: {text}", "read_path")
    except Exception as exc:
        return _result(False, f"Не удалось прочитать {p}: {exc}", "read_path", exc)


def delete_path(raw_path):
    p = _expand_path(raw_path)
    if not p.exists():
        return _result(False, f"Путь не найден: {p}", "delete_path")
    if p in (Path("/"), Path.home(), Path("C:\\")):
        return _result(False, "Отказано: защита от удаления корневой/домашней папки.", "delete_path")
    try:
        if p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink()
        return _result(True, f"Удалила: {p}", "delete_path")
    except Exception as exc:
        return _result(False, f"Ошибка удаления: {exc}", "delete_path", exc)


# ─── Процессы ───

def list_processes(limit=12):
    try:
        if IS_WINDOWS:
            ps = f"Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First {int(limit)} -ExpandProperty ProcessName"
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=4, check=False)
            names = [x.strip() for x in res.stdout.splitlines() if x.strip()]
        else:
            res = subprocess.run(["ps", "-eo", "comm", "--sort=-%mem"], capture_output=True, text=True, timeout=2, check=False)
            names = [x.strip() for x in res.stdout.splitlines()[1:int(limit) + 1] if x.strip()]
        return _result(True, f"Топ процессов: {', '.join(names)}.", "list_processes")
    except Exception as exc:
        return _result(False, f"Ошибка списка процессов: {exc}", "list_processes", exc)


def kill_process(proc_name):
    target = str(proc_name or "").strip()
    low = target.lower()
    if not target:
        return _result(False, "Не указано имя процесса.", "kill_process")
    if low in PROTECTED_PROCESSES:
        return _result(False, f"Заблокировано: {target} — системный процесс.", "kill_process")
    try:
        if IS_WINDOWS:
            img = target if low.endswith(".exe") else f"{target}.exe"
            res = subprocess.run(["taskkill", "/F", "/IM", img], capture_output=True, text=True, timeout=4, check=False)
            if res.returncode == 0:
                return _result(True, f"Завершила процесс {img}.", "kill_process")
            return _result(False, f"Не удалось завершить {img}: {res.stderr.strip() or res.stdout.strip()}", "kill_process")
        res = subprocess.run(["pkill", "-f", target], capture_output=True, text=True, timeout=3, check=False)
        if res.returncode == 0:
            return _result(True, f"Завершила процесс {target}.", "kill_process")
        return _result(False, f"Процесс {target} не найден.", "kill_process")
    except Exception as exc:
        return _result(False, f"Ошибка завершения процесса: {exc}", "kill_process", exc)


def run_extended_action(action_type, value):
    """Единая точка входа для расширенных action-команд system_control."""
    if _needs_confirm(action_type, value):
        summary = f"{action_type}: {value}"
        set_pending_destructive(action_type, value, summary)
        return _result(
            True,
            f"Это деструктивное действие ({summary}). Скажи «да, подтверждаю» или «нет, отмена».",
            action_type,
            "awaiting_confirm",
        )
    if action_type == "reboot_system":
        return reboot_system()
    if action_type == "shutdown_system":
        return shutdown_system()
    if action_type == "set_brightness":
        return set_brightness(value)
    if action_type == "focus_window":
        return focus_window(value)
    if action_type == "minimize_window":
        return minimize_window(value)
    if action_type == "hotkey":
        return send_hotkey(value)
    if action_type == "type_text":
        return type_text_input(value)
    if action_type == "clipboard_get":
        return get_clipboard()
    if action_type == "clipboard_set":
        return set_clipboard(value)
    if action_type == "set_output_device":
        return set_output_device(value)
    if action_type == "open_path":
        return open_path(value)
    if action_type == "create_path":
        return create_path(value)
    if action_type == "move_path":
        return move_or_rename_path(value, "move_path")
    if action_type == "rename_path":
        return move_or_rename_path(value, "rename_path")
    if action_type == "read_path":
        return read_path(value)
    if action_type == "delete_path":
        return delete_path(value)
    if action_type == "list_processes":
        return list_processes()
    if action_type == "kill_process":
        return kill_process(value)
    return None
