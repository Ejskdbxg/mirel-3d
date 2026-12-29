"""
Адаптер моста Minecraft (Linux-first, изолирован от основного цикла).

Поддерживает:
  - подключение к локальному / LAN-серверу через minecraft_bot/bot.js (Mineflayer)
    или приём событий напрямую через HTTP POST /mc_event (от Fabric/NeoForge/тест-сервера);
  - режимы: "observer" (только телеметрия и чат) | "companion_bot" (активный напарник);
  - команды: follow_me, guard_area, drop_items, status;
  - события: night, low_hp, creeper_near, death с настраиваемым кулдауном.

Любые сбои логируются в mirel.log и никогда не роняют viewer3d или TTS.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).parent.parent
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
LOG_FILE = BASE_DIR / "mirel.log"
CONFIG_FILE = BASE_DIR / "config.json"
MC_BOT_DIR = (BASE_DIR / "minecraft_bot") if (BASE_DIR / "minecraft_bot").exists() else (BUNDLE_DIR / "minecraft_bot")

_mc_proc = None
_mc_lock = threading.Lock()
_last_event_ts = {}
_mc_state = {
    "connected": False,
    "mode": "companion_bot",
    "host": "localhost",
    "port": 25565,
    "username": "Mirel",
    "version": "auto",
    "hp": 20,
    "time_of_day": 0,
    "last_event": "none",
    "last_detail": "",
    "updated_at": 0.0,
}


def _log_mc(msg):
    line = f"[mc_bridge] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def get_mc_config():
    defaults = {
        "host": "localhost",
        "port": 25565,
        "username": "Mirel",
        "version": "auto",
        "loader": "auto",
        "mode": "companion_bot",
        "event_cooldown_sec": 5.0,
    }
    try:
        if CONFIG_FILE.exists():
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            mc = cfg.get("minecraft", {})
            if isinstance(mc, dict):
                defaults.update(mc)
    except Exception:
        pass
    return defaults


def _get_bridge_url():
    port = 8765
    try:
        pf = Path(tempfile.gettempdir()) / "mirel_3d_port"
        if pf.exists():
            raw = pf.read_text(encoding="utf-8").strip()
            if raw.isdigit():
                port = int(raw)
    except OSError:
        pass
    return f"http://127.0.0.1:{port}"


def get_status():
    with _mc_lock:
        return dict(_mc_state)


def set_mode(mode):
    m = str(mode or "companion_bot").strip().lower()
    if m not in ("observer", "companion_bot"):
        return "Доступные режимы Minecraft: observer или companion_bot."
    with _mc_lock:
        _mc_state["mode"] = m
    _send_bot_stdin({"cmd": "set_mode", "mode": m})
    _log_mc(f"mode switched -> {m}")
    return f"Режим моста Minecraft: {m}."


def _send_bot_stdin(payload):
    with _mc_lock:
        proc = _mc_proc
    if proc and proc.poll() is None and proc.stdin:
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            return True
        except OSError as exc:
            _log_mc(f"stdin write error: {exc}")
    return False


def _read_bot_stdout_loop(proc):
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            if line.startswith("[Mirel MC]"):
                _log_mc(line)
                if "зашла в игру" in line.lower():
                    with _mc_lock:
                        _mc_state["connected"] = True
                        _mc_state["updated_at"] = time.time()
                elif "отключилась" in line.lower() or "кикнули" in line.lower():
                    with _mc_lock:
                        _mc_state["connected"] = False
                        _mc_state["updated_at"] = time.time()
    except Exception as exc:
        _log_mc(f"stdout loop ended: {exc}")
    finally:
        with _mc_lock:
            _mc_state["connected"] = False


def start_forge_log_bridge(loader="forge", log_path=""):
    """Запускает безболезненный мост по latest.log для любых Forge / NeoForge / Fabric модпаков."""
    global _mc_proc
    script = MC_BOT_DIR / "forge_log_bridge.py"
    if not script.exists():
        return "Не найден minecraft_bot/forge_log_bridge.py."
    cmd = [sys.executable, str(script), "--loader", str(loader or "forge")]
    if log_path:
        cmd += ["--log", str(log_path)]
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(MC_BOT_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        with _mc_lock:
            _mc_proc = proc
            _mc_state["connected"] = True
            _mc_state["mode"] = "observer"
        _log_mc(f"started forge_log_bridge loader={loader} pid={proc.pid}")
        return f"Подключила мост сборки ({loader}) — слежу за логом Minecraft и реагирую на события/хоррор-моды!"
    except Exception as exc:
        _log_mc(f"forge_log_bridge error: {exc}")
        return f"Ошибка запуска моста сборки: {exc}"


def connect(host=None, port=None, username=None, version=None, mode=None):
    """Запускает Mineflayer-мост к локальному/LAN-серверу или Forge/NeoForge log-bridge."""
    global _mc_proc
    cfg = get_mc_config()
    loader = str(cfg.get("loader", "auto") or "auto").lower()
    if loader == "forge":
        return start_forge_log_bridge(loader="forge")
    h = str(host or cfg.get("host", "localhost"))
    p = int(port or cfg.get("port", 25565))
    u = str(username or cfg.get("username", "Mirel"))
    v = str(version or cfg.get("version", "auto"))
    m = str(mode or cfg.get("mode", "companion_bot")).lower()
    if m not in ("observer", "companion_bot"):
        m = "companion_bot"

    with _mc_lock:
        _mc_state.update({
            "host": h, "port": p, "username": u, "version": v, "mode": m,
            "updated_at": time.time(),
        })
        if _mc_proc and _mc_proc.poll() is None:
            return f"Мост Minecraft уже активен ({h}:{p}, режим {m})."

    node = shutil.which("node")
    if not node:
        _log_mc("node not found, falling back to forge_log_bridge")
        return start_forge_log_bridge(loader=loader if loader != "auto" else "forge")

    if not (MC_BOT_DIR / "node_modules" / "mineflayer").exists():
        _log_mc(f"mineflayer missing in {MC_BOT_DIR}, falling back to forge_log_bridge")
        return start_forge_log_bridge(loader=loader if loader != "auto" else "forge")

    try:
        bridge_url = _get_bridge_url()
        proc = subprocess.Popen(
            [
                node, str(MC_BOT_DIR / "bot.js"),
                "--host", h, "--port", str(p), "--user", u,
                "--version", v, "--mode", m, "--bridge", bridge_url,
            ],
            cwd=str(MC_BOT_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        with _mc_lock:
            _mc_proc = proc
        threading.Thread(target=_read_bot_stdout_loop, args=(proc,), daemon=True).start()
        _log_mc(f"started bot.js host={h} port={p} user={u} version={v} mode={m} bridge={bridge_url}")
        return f"Подключаюсь к Minecraft {h}:{p} ({m}). Если сервер оффлайн — ядро не упадёт."
    except Exception as exc:
        _log_mc(f"connect error: {exc}")
        return f"Ошибка запуска моста Minecraft: {exc}"


def disconnect():
    global _mc_proc
    with _mc_lock:
        proc = _mc_proc
        _mc_proc = None
        _mc_state["connected"] = False
    if proc and proc.poll() is None:
        try:
            proc.terminate()
            _log_mc("disconnected bot.js")
        except Exception as exc:
            _log_mc(f"disconnect warning: {exc}")
        return "Отключила мост Minecraft."
    return "Мост Minecraft сейчас не запущен."


def say_in_chat(text):
    """Отправляет живую реплику Мирель прямо в чат Minecraft."""
    clean = str(text or "").replace("\n", " ").strip()
    if not clean:
        return False
    return _send_bot_stdin({"cmd": "say", "text": clean[:220]})


def send_command(command, arg=""):
    """Выполняет команду компаньона: follow_me, guard_area, drop_items, build_house, gather_wood, status."""
    cmd = str(command or "").strip().lower()
    st = get_status()
    if cmd == "status":
        hp = st.get("hp", "?")
        state_lbl = "подключена" if st.get("connected") else "ожидание телеметрии"
        _send_bot_stdin({"cmd": "status"})
        return f"Minecraft ({st.get('mode')}): {state_lbl}, сервер {st.get('host')}:{st.get('port')}, HP={hp}, последнее событие={st.get('last_event')}."

    if cmd not in ("follow_me", "guard_area", "drop_items", "build_house", "gather_wood", "set_home", "go_home", "deposit_chest", "stop"):
        return f"Неизвестная команда Minecraft: {cmd}."

    if st.get("mode") == "observer":
        _log_mc(f"command={cmd} skipped in observer mode")
        return "Сейчас включён режим observer (только наблюдение без действий бота)."

    if _send_bot_stdin({"cmd": cmd, "arg": str(arg or "")}):
        _log_mc(f"command={cmd} sent via stdin")
        replies = {
            "follow_me": "Иду за тобой в Minecraft!",
            "guard_area": "Охраняю эту точку!",
            "drop_items": "Скидываю вещи на землю!",
            "build_house": "Начинаю помогать строить дом в Minecraft!",
            "gather_wood": "Бегу рубить дерево в Minecraft!",
            "set_home": "Запомнила координаты нашего дома в Minecraft!",
            "go_home": "Возвращаюсь домой на базу в Minecraft!",
            "deposit_chest": "Складываю ресурсы в ближайший сундук!",
            "stop": "Остановилась на месте.",
        }
        return replies.get(cmd, "Команда отправлена.")

    _log_mc(f"command={cmd} failed: bot not running")
    return "Бот Minecraft сейчас не подключён к серверу (но приём событий /mc_event работает)."


def process_mc_event(event_type, payload=None):
    """Обрабатывает событие (night, low_hp, creeper_near, death) с антиспам-кулдауном."""
    payload = payload if isinstance(payload, dict) else {}
    ev = str(event_type or "status").strip().lower()
    cfg = get_mc_config()
    cooldown = float(cfg.get("event_cooldown_sec", 5.0))
    now = time.time()

    with _mc_lock:
        if "hp" in payload and payload["hp"] is not None:
            _mc_state["hp"] = payload["hp"]
        if "time_of_day" in payload and payload["time_of_day"] is not None:
            _mc_state["time_of_day"] = payload["time_of_day"]
        if "connected" in payload:
            _mc_state["connected"] = bool(payload["connected"])
        _mc_state["last_event"] = ev
        _mc_state["last_detail"] = str(payload.get("detail", ""))[:120]
        _mc_state["updated_at"] = now

    if ev == "status":
        return {"accepted": True, "event": ev, "suppressed": True}

    prev = _last_event_ts.get(ev, 0.0)
    if (now - prev) < cooldown:
        return {"accepted": True, "event": ev, "suppressed": True}
    _last_event_ts[ev] = now
    _log_mc(f"event={ev} detail={payload.get('detail', '')!r} hp={payload.get('hp')}")
    return {"accepted": True, "event": ev, "suppressed": False, "detail": str(payload.get("detail", ""))}
