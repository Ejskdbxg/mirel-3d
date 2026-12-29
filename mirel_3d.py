#!/usr/bin/env python3
"""
Главный 3D-лаунчер Мирель (основное приложение).

Запускает:
  1) фоновый ИИ-движок worker.py (Ollama/API, Whisper, Piper, память, погода, таймеры, зрение);
  2) локальный HTTP-сервер с REST-мостом (/events, /send, /mic_start, /mic_stop, /screen, /voice_toggle);
  3) компактное 3D-окно в стиле Obsidian через Chromium (--app).
"""

import collections
import functools
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = getattr(sys, "frozen", False)
APP_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).parent
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
VENV_PYTHON = (
    APP_DIR / ".venv" / "Scripts" / "python.exe"
    if IS_WINDOWS
    else APP_DIR / ".venv" / "bin" / "python"
)
WORKER_SCRIPT = APP_DIR / "worker.py"

events_lock = threading.Lock()
events_queue = collections.deque(maxlen=200)
worker_proc = None
_shutting_down = False
_quit_requested = False
_worker_cmd_cache = None
_worker_env_cache = None
_worker_restart_lock = threading.Lock()
_worker_restart_times = []
mic_active = False
fear_state = {"fear_level": 0.0, "trigger": "calm", "detail": "", "source": "none", "updated_at": 0.0}
fear_lock = threading.Lock()
music_state = {"playing": False, "music_active": False, "beat_energy": 0.0, "gaming_safe": False, "updated_at": 0.0}
music_lock = threading.Lock()
mic_mute_state = {"muted": False, "dnd": False, "hotkey": "Ctrl+Shift+M"}
mic_mute_lock = threading.Lock()
overlay_visible_desired = True
reminders_snapshot = {"active": None, "queue_count": 0, "items": [], "signboard": {"enabled": True, "default_text": "Выпрями спину!", "auto_hide_sec": 18}}
reminders_lock = threading.Lock()
session_info_cache = {}
PORT_FILE = Path(tempfile.gettempdir()) / "mirel_3d_port"
LOCK_FILE = Path(tempfile.gettempdir()) / "mirel_3d_instance.lock"
PID_FILE = Path(tempfile.gettempdir()) / "mirel_3d.pid"
_INSTANCE_LOCK_FD = None


def _stop_worker_proc():
    global worker_proc, _shutting_down
    _shutting_down = True
    proc = worker_proc
    if proc is None:
        return
    try:
        from adapters.overlay import _log_overlay
        _log_overlay(f"[worker] stopping pid={proc.pid} reason=shutdown")
    except Exception:
        pass
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()
    except Exception:
        pass


def _win_lock_fd(fd):
    import msvcrt
    fd.seek(0)
    msvcrt.locking(fd.fileno(), msvcrt.LK_NBLCK, 1)


def _win_unlock_fd(fd):
    import msvcrt
    try:
        fd.seek(0)
        msvcrt.locking(fd.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


def _acquire_single_instance_lock(replace=False):
    """
    Атомарно удерживает single-instance lock ДО загрузки Whisper/TTS/Qt.
    По умолчанию отбрасывает повторные вызовы с явным логом в mirel.log;
    при replace=True (--replace) аккуратно завершает предыдущий экземпляр.
    """
    global _INSTANCE_LOCK_FD
    from adapters.overlay import _log_overlay
    import time as _time

    if IS_WINDOWS:
        fd = open(LOCK_FILE, "a+", encoding="utf-8")
        try:
            _win_lock_fd(fd)
        except OSError:
            old_pid = None
            for p in (PID_FILE, LOCK_FILE):
                try:
                    txt = p.read_text(encoding="utf-8").strip()
                    if txt.isdigit():
                        old_pid = int(txt)
                        break
                except OSError:
                    pass
            if not replace:
                _log_overlay(f"single-instance: duplicate launch dropped (active pid={old_pid or 'unknown'}, lock={LOCK_FILE})")
                fd.close()
                sys.exit(0)
            if old_pid and old_pid != os.getpid():
                _log_overlay(f"single-instance: replacing active mirel_3d pid={old_pid}")
                subprocess.run(["taskkill", "/PID", str(old_pid), "/T", "/F"], capture_output=True, timeout=3, check=False)
            acquired = False
            for _ in range(30):
                _time.sleep(0.1)
                try:
                    _win_lock_fd(fd)
                    acquired = True
                    break
                except OSError:
                    pass
            if not acquired:
                _log_overlay(f"single-instance: previous instance pid={old_pid} did not release lock, exiting")
                fd.close()
                sys.exit(0)
        fd.seek(0)
        fd.truncate()
        fd.write(str(os.getpid()))
        fd.flush()
        _INSTANCE_LOCK_FD = fd
        try:
            PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
        except OSError:
            pass
        return

    try:
        import fcntl
    except ImportError:
        return

    fd = open(LOCK_FILE, "a+", encoding="utf-8")
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        old_pid = None
        for p in (PID_FILE, LOCK_FILE):
            try:
                txt = p.read_text(encoding="utf-8").strip()
                if txt.isdigit():
                    old_pid = int(txt)
                    break
            except OSError:
                pass

        if not replace:
            _log_overlay(
                f"single-instance: duplicate launch dropped (active pid={old_pid or 'unknown'}, lock={LOCK_FILE})"
            )
            fd.close()
            sys.exit(0)

        # Режим --replace: останавливаем старый процесс и ждём освобождения lock
        if old_pid and old_pid != os.getpid():
            _log_overlay(f"single-instance: replacing active mirel_3d pid={old_pid}")
            try:
                os.kill(old_pid, 15)
            except OSError:
                pass
        acquired = False
        for _ in range(30):
            _time.sleep(0.1)
            try:
                fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                pass
        if not acquired:
            _log_overlay(f"single-instance: previous instance pid={old_pid} did not release lock, exiting")
            fd.close()
            sys.exit(0)

    fd.seek(0)
    fd.truncate()
    fd.write(str(os.getpid()))
    fd.flush()
    _INSTANCE_LOCK_FD = fd
    try:
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _peek_single_instance_busy():
    """Быстрая проверка до execv: занят ли lock другим живым процессом."""
    if IS_WINDOWS:
        try:
            with open(LOCK_FILE, "a+", encoding="utf-8") as fd:
                try:
                    _win_lock_fd(fd)
                    _win_unlock_fd(fd)
                    return False, None
                except OSError:
                    pid_txt = ""
                    for p in (PID_FILE, LOCK_FILE):
                        try:
                            t = p.read_text(encoding="utf-8").strip()
                            if t.isdigit():
                                pid_txt = t
                                break
                        except OSError:
                            pass
                    return True, pid_txt or "unknown"
        except OSError:
            return False, None
    try:
        import fcntl
    except ImportError:
        return False, None
    try:
        with open(LOCK_FILE, "a+", encoding="utf-8") as fd:
            try:
                fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
                return False, None
            except BlockingIOError:
                pid_txt = ""
                for p in (PID_FILE, LOCK_FILE):
                    try:
                        t = p.read_text(encoding="utf-8").strip()
                        if t.isdigit():
                            pid_txt = t
                            break
                    except OSError:
                        pass
                return True, pid_txt or "unknown"
    except OSError:
        return False, None


def _ensure_overlay_desktop_entry():
    """Создаёт desktop-файл для xdg-desktop-portal, чтобы Qt не падал с QDBusError."""
    if IS_WINDOWS:
        return
    try:
        apps_dir = Path.home() / ".local" / "share" / "applications"
        apps_dir.mkdir(parents=True, exist_ok=True)
        desk = apps_dir / "local.mirel.overlay.desktop"
        if not desk.exists():
            desk.write_text(
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=Мирель 3D\n"
                f"Exec={APP_DIR / 'start-mirel.sh'}\n"
                "Icon=applications-multimedia\n"
                "Terminal=false\n"
                "NoDisplay=true\n"
                "StartupWMClass=local.mirel.overlay\n",
                encoding="utf-8",
            )
    except OSError:
        pass


def _start_worker_proc(worker_cmd=None, worker_env=None, reason="startup"):
    global worker_proc, _worker_cmd_cache, _worker_env_cache
    from adapters.overlay import _log_overlay
    if worker_cmd is not None:
        _worker_cmd_cache = list(worker_cmd)
    if worker_env is not None:
        _worker_env_cache = dict(worker_env)
    cmd = _worker_cmd_cache
    env = _worker_env_cache
    if not cmd:
        _log_overlay(f"[worker] start_failed reason=no_cmd trigger={reason}")
        return None
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=str(APP_DIR),
        env=env,
    )
    worker_proc = proc
    _log_overlay(f"[worker] started pid={proc.pid} reason={reason}")
    threading.Thread(target=read_worker_loop, args=(proc,), daemon=True).start()
    return proc


def _ensure_worker_alive(reason="unexpected_exit"):
    global worker_proc
    import time as _time
    from adapters.overlay import _log_overlay
    if _shutting_down:
        return False
    with _worker_restart_lock:
        if worker_proc is not None and worker_proc.poll() is None:
            return True
        now = _time.time()
        _worker_restart_times[:] = [t for t in _worker_restart_times if (now - t) < 60.0]
        if len(_worker_restart_times) >= 4:
            _log_overlay(f"[worker] restart_aborted reason=crash_loop_4_in_60s trigger={reason}")
            return False
        _worker_restart_times.append(now)
        attempt = len(_worker_restart_times)
        _log_overlay(f"[worker] auto_restart attempt={attempt} reason={reason}")
    _time.sleep(0.8)
    if _shutting_down:
        return False
    return _start_worker_proc(reason=f"restart_{attempt}:{reason}") is not None


def send_to_worker(payload):
    from adapters.overlay import _log_overlay
    proc = worker_proc
    if proc is None or proc.stdin is None or proc.poll() is not None:
        rc = proc.poll() if proc is not None else None
        _log_overlay(f"[worker] send_skipped reason=worker_not_running rc={rc} payload={list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__}")
        threading.Thread(target=_ensure_worker_alive, args=(f"send_dead_rc_{rc}",), daemon=True).start()
        return
    try:
        proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proc.stdin.flush()
    except OSError as exc:
        _log_overlay(f"[worker] disconnect reason=send_pipe_broken err={exc}")
        threading.Thread(target=_ensure_worker_alive, args=("send_pipe_broken",), daemon=True).start()


def read_worker_loop(proc=None):
    from adapters.overlay import _log_overlay
    target = proc or worker_proc
    if target is None or target.stdout is None:
        return
    for line in target.stdout:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("event") == "quit":
            global _quit_requested
            _quit_requested = True
            _log_overlay("[worker] quit event received -> shutting down overlay")
        elif ev.get("event") == "mic_state":
            with mic_mute_lock:
                mic_mute_state["muted"] = bool(ev.get("muted", False))
                mic_mute_state["dnd"] = bool(ev.get("dnd", False))
                if ev.get("hotkey"):
                    mic_mute_state["hotkey"] = str(ev.get("hotkey"))
        elif ev.get("event") == "music":
            import time as _time
            active_flag = bool(ev.get("music_active", ev.get("playing", False)))
            with music_lock:
                music_state.update({
                    "playing": active_flag,
                    "music_active": active_flag,
                    "beat_energy": float(ev.get("beat_energy", 0.0) or 0.0) if active_flag else 0.0,
                    "gaming_safe": bool(ev.get("gaming_safe", False)),
                    "updated_at": _time.time(),
                })
        elif ev.get("event") == "reminders_state":
            with reminders_lock:
                if isinstance(ev.get("state"), dict):
                    reminders_snapshot.update(ev["state"])
        elif ev.get("event") == "overlay_visibility":
            global overlay_visible_desired
            overlay_visible_desired = bool(ev.get("visible", True))
        with events_lock:
            events_queue.append(ev)
    rc = target.poll()
    if not _shutting_down:
        _log_overlay(f"[worker] disconnect reason=stdout_eof rc={rc} pid={target.pid}")
        _ensure_worker_alive(f"stdout_eof_rc_{rc}")


class MirelHandler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path):
        # Сначала ищем файл рядом с .exe (APP_DIR), затем во встроенных ресурсах (BUNDLE_DIR)
        rel = super().translate_path(path)
        try:
            rel_part = Path(rel).relative_to(Path(self.directory))
        except ValueError:
            return rel
        ext_cand = APP_DIR / rel_part
        if ext_cand.exists():
            return str(ext_cand)
        return str(BUNDLE_DIR / rel_part)

    def _json_response(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def do_GET(self):
        if self.path.startswith("/gallery/"):
            client_ip = str((self.client_address or ("", 0))[0] or "")
            if client_ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                self._json_response({"error": "localhost only"}, status=403)
                return
            from drawing_engine import resolve_gallery_file
            fname = self.path[len("/gallery/"):].split("?", 1)[0]
            fpath = resolve_gallery_file(fname)
            if not fpath:
                self._json_response({"error": "not found"}, status=404)
                return
            ctype = "image/svg+xml" if fpath.suffix.lower() == ".svg" else "image/png"
            data = fpath.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path.startswith("/mic_state"):
            with mic_mute_lock:
                self._json_response(dict(mic_mute_state))
            return
        if self.path.startswith("/events"):
            with events_lock:
                batch = list(events_queue)
                events_queue.clear()
            self._json_response(batch)
            return
        if self.path.startswith("/models"):
            models = {}
            for root in (BUNDLE_DIR, APP_DIR):
                assets_dir = root / "assets"
                models_dir = assets_dir / "models"
                if assets_dir.exists():
                    for p in sorted(assets_dir.glob("*.vrm")):
                        models[p.stem] = {"name": p.stem, "url": f"../assets/{p.name}"}
                if models_dir.exists():
                    for p in sorted(models_dir.glob("*.vrm")):
                        models[p.stem] = {"name": p.stem, "url": f"../assets/models/{p.name}"}
            (APP_DIR / "assets" / "models").mkdir(parents=True, exist_ok=True)
            self._json_response(list(models.values()))
            return
        if self.path.startswith("/companion"):
            from brain import load_config
            cfg = load_config()
            comp = dict(cfg.get("desktop_companion", {"enabled": True, "walk_enabled": False, "transparent": True}))
            comp["walk_enabled"] = False
            self._json_response(comp)
            return
        if self.path.startswith("/fear_state"):
            with fear_lock:
                self._json_response(dict(fear_state))
            return
        if self.path.startswith("/music_state"):
            import time as _time
            with music_lock:
                if music_state.get("music_active") and (_time.time() - float(music_state.get("updated_at", 0.0))) > 7.5:
                    music_state["playing"] = False
                    music_state["music_active"] = False
                    music_state["beat_energy"] = 0.0
                self._json_response(dict(music_state))
            return
        if self.path.startswith("/mc_status"):
            from adapters.minecraft_bridge import get_status
            self._json_response(get_status())
            return
        if self.path.startswith("/overlay_config"):
            from adapters.overlay import get_overlay_config
            from brain import load_config
            cfg = load_config()
            self._json_response({
                "overlay": get_overlay_config(),
                "signboard": cfg.get("signboard", {"enabled": True, "default_text": "Выпрями спину!", "auto_hide_sec": 18}),
                "session": dict(session_info_cache),
            })
            return
        if self.path.startswith("/reminders"):
            with reminders_lock:
                self._json_response(dict(reminders_snapshot))
            return
        if self.path.startswith("/memory"):
            mem_file = APP_DIR / "memory.json"
            try:
                mem = json.loads(mem_file.read_text(encoding="utf-8")) if mem_file.exists() else {}
            except Exception:
                mem = {}
            self._json_response(mem)
            return
        super().do_GET()

    def do_POST(self):
        global mic_active
        data = self._read_body()
        if self.path == "/send":
            text = str(data.get("text", "")).strip()
            if text:
                send_to_worker({"cmd": "text", "text": text, "source": str(data.get("source") or "text")})
            self._json_response({"ok": True})
        elif self.path == "/vision_pause":
            # Всегда активное зрение — пауза отключена
            send_to_worker({"cmd": "vision_pause", "paused": False})
            self._json_response({"ok": True, "paused": False})
        elif self.path == "/fear_event":
            import time as _time
            level = max(0.0, min(1.0, float(data.get("fear_level", 0.0) or 0.0)))
            trigger = str(data.get("trigger", "unknown")).strip().lower()[:40]
            detail = str(data.get("detail", "")).strip()[:120]
            source = str(data.get("source", "minecraft")).strip()[:32]
            hp = data.get("hp")
            with fear_lock:
                fear_state.update({
                    "fear_level": level,
                    "trigger": trigger,
                    "detail": detail,
                    "source": source,
                    "updated_at": _time.time(),
                })
            send_to_worker({
                "cmd": "fear_event",
                "fear_level": level,
                "trigger": trigger,
                "detail": detail,
                "source": source,
                "hp": hp,
            })
            self._json_response({"ok": True, "fear_level": level, "trigger": trigger})
        elif self.path == "/mc_event":
            from adapters.minecraft_bridge import process_mc_event
            ev_type = str(data.get("event", "status")).strip().lower()
            res = process_mc_event(ev_type, data)
            if not res.get("suppressed"):
                send_to_worker({
                    "cmd": "mc_event",
                    "event_type": ev_type,
                    "detail": res.get("detail", ""),
                    "hp": data.get("hp"),
                    "time_of_day": data.get("time_of_day"),
                })
            self._json_response(res)
        elif self.path == "/companion":
            from brain import load_config, save_config
            cfg = load_config()
            dc = cfg.setdefault("desktop_companion", {})
            for k in ("enabled", "walk_enabled", "transparent", "borderless", "always_on_top", "click_through"):
                if k in data:
                    dc[k] = bool(data[k])
            save_config(cfg)
            self._json_response({"ok": True, "desktop_companion": dc})
        elif self.path == "/memory":
            mem_file = APP_DIR / "memory.json"
            try:
                existing = json.loads(mem_file.read_text(encoding="utf-8")) if mem_file.exists() else {}
            except Exception:
                existing = {}
            if isinstance(data.get("user"), dict):
                existing.setdefault("user", {})
                for key in ("city", "city_label", "games", "music", "hobbies", "programming_languages", "notes"):
                    if key in data["user"]:
                        existing["user"][key] = data["user"][key]
            mem_file.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
            send_to_worker({"cmd": "memory_reload"})
            self._json_response({"ok": True})
        elif self.path == "/character":
            char_id = str(data.get("character", "mirel")).lower()
            send_to_worker({"cmd": "character", "character": char_id})
            self._json_response({"ok": True})
        elif self.path == "/react":
            kind = str(data.get("kind", "pat")).lower()
            send_to_worker({"cmd": "react", "kind": kind})
            self._json_response({"ok": True})
        elif self.path == "/reminders":
            send_to_worker({"cmd": "reminders", **data})
            self._json_response({"ok": True})
        elif self.path == "/signboard":
            send_to_worker({"cmd": "signboard", **data})
            self._json_response({"ok": True})
        elif self.path == "/mic_start":
            mic_active = True
            send_to_worker({"cmd": "mic_start"})
            self._json_response({"ok": True})
        elif self.path == "/mic_stop":
            mic_active = False
            send_to_worker({"cmd": "mic_stop"})
            self._json_response({"ok": True})
        elif self.path == "/mic_toggle":
            mic_active = not mic_active
            send_to_worker({"cmd": "mic_mute_toggle"})
            self._json_response({"ok": True, "recording": mic_active})
        elif self.path == "/mic_mute_toggle":
            send_to_worker({"cmd": "mic_mute_toggle"})
            with mic_mute_lock:
                self._json_response({"ok": True, **mic_mute_state})
        elif self.path == "/dnd_toggle":
            send_to_worker({"cmd": "dnd_toggle"})
            with mic_mute_lock:
                self._json_response({"ok": True, **mic_mute_state})
        elif self.path == "/screen":
            send_to_worker({"cmd": "screen", "with_audio": bool(data.get("with_audio", True))})
            self._json_response({"ok": True})
        elif self.path == "/wake_toggle":
            send_to_worker({"cmd": "wake_toggle", "enabled": bool(data.get("enabled", False))})
            self._json_response({"ok": True})
        elif self.path == "/watch_toggle":
            send_to_worker({"cmd": "watch_toggle", "enabled": bool(data.get("enabled", False))})
            self._json_response({"ok": True})
        elif self.path == "/voice_toggle":
            send_to_worker({"cmd": "voice_toggle", "enabled": bool(data.get("enabled", True))})
            self._json_response({"ok": True})
        elif self.path == "/log_3d":
            from adapters.overlay import _log_overlay
            items = data.get("items")
            if isinstance(items, list):
                for item in items[-20:]:
                    msg = str(item).strip()
                    if msg:
                        print(f"[3D] {msg}", file=sys.stderr, flush=True)
                        if "[perf]" in msg or "spawn_emerge" in msg or "music_ui_reset" in msg:
                            _log_overlay(msg)
            else:
                msg = str(data.get("msg", "")).strip()
                if msg:
                    print(f"[3D] {msg}", file=sys.stderr, flush=True)
                    if "[perf]" in msg or "spawn_emerge" in msg or "music_ui_reset" in msg:
                        _log_overlay(msg)
            self._json_response({"ok": True})
        else:
            self._json_response({"error": "not found"}, status=404)

    def log_message(self, format, *args):
        pass


class ThreadedServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _get_lan_ip():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def _ensure_user_files():
    """При первом запуске создаёт config.json и memory.json рядом с .exe из шаблонов."""
    for target_name, tmpl_name in (("config.json", "config.example.json"), ("memory.json", "memory.example.json")):
        dst = APP_DIR / target_name
        if not dst.exists():
            for cand in (APP_DIR / tmpl_name, BUNDLE_DIR / tmpl_name):
                if cand.exists():
                    shutil.copy2(cand, dst)
                    break


def _launch_pyqt6_overlay(url, session_info=None):
    """Запускает прозрачный рабочий оверлей (Wayland / Niri + X11) через PyQt6 + QWebEngineView.
    Возвращает True, если оверлей отработал, или False, если PyQt6 не установлен.
    """
    _ensure_overlay_desktop_entry()
    try:
        from PyQt6.QtCore import QCoreApplication, Qt, QTimer, QUrl
        from PyQt6.QtGui import QColor, QCursor, QGuiApplication
        from PyQt6.QtWebEngineWidgets import QWebEngineView
        from PyQt6.QtWidgets import QApplication, QMainWindow
    except ImportError:
        return False

    import random
    from adapters.overlay import compute_overlay_geometry, get_overlay_config

    ov_cfg = get_overlay_config()
    alpha_ok = bool((session_info or {}).get("alpha_supported", True)) and bool(ov_cfg.get("desktop_overlay", True))
    if (session_info or {}).get("backend") == "wayland":
        os.environ.setdefault("QT_QPA_PLATFORM", "wayland")
    chromium_flags = "--enable-webgl --ignore-gpu-blocklist --enable-transparent-visuals --enable-gpu-rasterization"
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", chromium_flags)
    hit_test_ms = max(100, int(ov_cfg.get("hit_test_ms", 200) or 200))
    # Устанавливаем app_id ДО конструктора QApplication, чтобы избежать QDBusError повторной регистрации
    QCoreApplication.setApplicationName("Mirel3D")
    QGuiApplication.setDesktopFileName("local.mirel.overlay")
    app = QApplication(sys.argv)
    primary = QGuiApplication.primaryScreen()
    geo = primary.availableGeometry() if primary else None
    init_geom = compute_overlay_geometry(
        geo.width() if geo else 1920,
        geo.height() if geo else 1080,
        scale=primary.devicePixelRatio() if primary else 1.0,
        ov_cfg=ov_cfg,
        origin_x=geo.left() if geo else 0,
        origin_y=geo.top() if geo else 0,
        monitor_name=primary.name() if primary else "primary",
        log=True,
    )

    class MirelOverlay(QMainWindow):
        def __init__(self):
            super().__init__()
            self._drag_pos = None
            self._click_through = False
            self._screen_idx = 0
            self._patrol_dir = 1
            self._patrol_pause_until = 0.0
            self._walk_paused_js = False
            self._gaming_safe_js = False
            self.setWindowTitle("Мирель 3D")
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, True)
            self.setMouseTracking(True)
            if alpha_ok:
                self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                self.setStyleSheet("background: transparent;")
            self._fixed_geom = dict(init_geom)
            self.setFixedSize(init_geom["width"], init_geom["height"])
            self.move(init_geom["x"], init_geom["y"])

            self.view = QWebEngineView(self)
            self.view.setMouseTracking(True)
            if alpha_ok:
                self.view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                self.view.setStyleSheet("background: transparent;")
                self.view.page().setBackgroundColor(QColor(0, 0, 0, 0))
            preset_q = init_geom["preset"]
            self.view.setUrl(QUrl(f"{url}?overlay=1&alpha={1 if alpha_ok else 0}&preset={preset_q}"))
            self.setCentralWidget(self.view)
            self._alpha_logged = False
            self.view.loadFinished.connect(self._on_view_loaded)

            # Троттленный hit-test для пропуска кликов сквозь пустой прозрачный фон (без спама IPC)
            self._hit_timer = QTimer(self)
            self._hit_timer.timeout.connect(self._update_click_through)
            self._hit_timer.start(hit_test_ms)
            try:
                from PyQt6.QtGui import QKeySequence, QShortcut
                from brain import load_config as _lc
                hk = str(_lc().get("audio", {}).get("mute_hotkey", "Ctrl+Shift+M") or "Ctrl+Shift+M")
                self._mute_shortcut = QShortcut(QKeySequence(hk), self)
                self._mute_shortcut.activated.connect(lambda: send_to_worker({"cmd": "mic_mute_toggle"}))
            except Exception:
                pass
            # Авто-пересчёт размера и позиции при смене разрешения монитора (например, Mod+Alt+R)
            try:
                if primary:
                    primary.availableGeometryChanged.connect(lambda _g: self._reapply_monitor_geometry())
                app.primaryScreenChanged.connect(lambda _s: self._reapply_monitor_geometry())
            except Exception:
                pass
            # Полный запрет на циклический roam/hop/move: окно жёстко закреплено в _fixed_geom

        def _reapply_monitor_geometry(self):
            try:
                scr = QGuiApplication.primaryScreen()
                if not scr:
                    return
                g = scr.availableGeometry()
                new_geom = compute_overlay_geometry(
                    g.width(),
                    g.height(),
                    scale=scr.devicePixelRatio(),
                    ov_cfg=get_overlay_config(),
                    origin_x=g.left(),
                    origin_y=g.top(),
                    monitor_name=scr.name(),
                    log=True,
                )
                self._fixed_geom = dict(new_geom)
                self.setFixedSize(new_geom["width"], new_geom["height"])
                self.move(new_geom["x"], new_geom["y"])
            except Exception:
                pass

        def _on_view_loaded(self, ok):
            if self._alpha_logged:
                return
            self._alpha_logged = True
            from adapters.overlay import _log_overlay
            alpha_bits = self.windowHandle().format().alphaBufferSize() if self.windowHandle() else -1
            flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
            _log_overlay(
                f"window_ready qt_platform={QGuiApplication.platformName()} size={self.width()}x{self.height()} "
                f"alpha_requested={alpha_ok} surface_alpha_bits={alpha_bits} hit_test_ms={hit_test_ms} "
                f"fps={ov_cfg.get('fps', 45)} render_scale={ov_cfg.get('render_scale', 0.85)} flags={flags!r} load_ok={ok}"
            )
            QTimer.singleShot(1400, self._log_webgl_diag)

        def _log_webgl_diag(self):
            try:
                self.view.page().runJavaScript(
                    "window.__mirelPerfDiag ? window.__mirelPerfDiag() : null",
                    self._write_webgl_diag,
                )
            except Exception:
                pass

        def _write_webgl_diag(self, diag):
            if not isinstance(diag, dict):
                return
            from adapters.overlay import _log_overlay
            _log_overlay(
                f"[perf] webgl={diag.get('renderer', '?')} dpr={diag.get('dpr')} render_scale={diag.get('renderScale')} "
                f"canvas={diag.get('canvasW')}x{diag.get('canvasH')} drawingBuffer={diag.get('drawingW')}x{diag.get('drawingH')} "
                f"toneMapping={diag.get('toneMapping')} anisotropy={diag.get('anisotropy')} "
                f"frame_ms={diag.get('avgFrameMs')} hit_ms={diag.get('avgHitMs')} fps_cap={diag.get('fpsCap')}"
            )

        def _active_screen_geometry(self):
            all_screens = QGuiApplication.screens()
            if not all_screens:
                return None
            # Привязка к текущему монитору (где находится окно Мирель)
            cur = self.screen() or QGuiApplication.screenAt(self.geometry().center())
            if cur and cur in all_screens:
                self._screen_idx = all_screens.index(cur)
                return cur.availableGeometry()
            return all_screens[self._screen_idx % len(all_screens)].availableGeometry()

        def _step_screen_walk(self):
            return

        def _on_walk_state(self, st):
            if isinstance(st, dict):
                self._walk_paused_js = bool(st.get("paused", False))
                self._gaming_safe_js = bool(st.get("gamingSafe", False))

        def _set_click_through(self, enable):
            try:
                if enable == self._click_through:
                    return
                self._click_through = enable
                self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enable)
                self.view.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enable)
                if QGuiApplication.platformName() != "wayland":
                    self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, enable)
                    self.show()
            except RuntimeError:
                pass

        def _update_click_through(self):
            try:
                if _quit_requested:
                    self.close()
                    QApplication.quit()
                    return
                if self.isVisible() != bool(overlay_visible_desired):
                    if overlay_visible_desired:
                        self.show()
                    else:
                        self.hide()
                if not overlay_visible_desired:
                    return
                if self._drag_pos is not None:
                    return
                if not (session_info or {}).get("click_through_supported", True):
                    self._set_click_through(False)
                    return
                local = self.mapFromGlobal(QCursor.pos())
                if not self.rect().contains(local):
                    self._set_click_through(True)
                    return
                js = f"window.__mirelHitTest ? Boolean(window.__mirelHitTest({local.x()}, {local.y()})) : true"
                self.view.page().runJavaScript(js, lambda hit: self._set_click_through(not bool(hit)))
            except Exception:
                pass

        def _hop_screen_edge(self):
            return

        def moveEvent(self, event):
            super().moveEvent(event)
            if QGuiApplication.platformName() != "wayland" and getattr(self, "_fixed_geom", None):
                fx = int(self._fixed_geom["x"])
                fy = int(self._fixed_geom["y"])
                if abs(self.x() - fx) > 2 or abs(self.y() - fy) > 2:
                    self.move(fx, fy)

        def mousePressEvent(self, event):
            self._drag_pos = None
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event):
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event):
            self._drag_pos = None
            super().mouseReleaseEvent(event)

        def closeEvent(self, event):
            from adapters.overlay import _log_overlay
            _log_overlay("window_closed -> stopping worker and quitting overlay")
            _stop_worker_proc()
            QApplication.quit()
            super().closeEvent(event)

    win = MirelOverlay()
    app.aboutToQuit.connect(_stop_worker_proc)
    win.show()
    app.exec()
    return True


def _start_global_mute_hotkey_listener(hotkey_str="Ctrl+Shift+M"):
    """На Windows регистрирует глобальный хоткей (по умолчанию Ctrl+Shift+M) для Mute/Unmute даже вне фокуса."""
    if not IS_WINDOWS:
        return
    def _win_hotkey_loop():
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            parts = [p.strip().lower() for p in str(hotkey_str or "Ctrl+Shift+M").replace("-", "+").split("+") if p.strip()]
            mods = 0x4000  # MOD_NOREPEAT
            if "ctrl" in parts or "control" in parts:
                mods |= 0x0002
            if "shift" in parts:
                mods |= 0x0004
            if "alt" in parts:
                mods |= 0x0001
            if "win" in parts or "super" in parts:
                mods |= 0x0008
            vk_key = ord("M")
            for p in parts:
                if len(p) == 1 and p.isalnum():
                    vk_key = ord(p.upper())
            if not user32.RegisterHotKey(None, 1, mods, vk_key):
                return
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == 0x0312 and msg.wParam == 1:
                    send_to_worker({"cmd": "mic_mute_toggle"})
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            pass
    threading.Thread(target=_win_hotkey_loop, daemon=True).start()


def main():
    global worker_proc
    if "--worker" in sys.argv:
        import worker as _worker_mod
        _worker_mod.main()
        return
    if "--doctor-wm" in sys.argv:
        from linux.wm_doctor import main as _wm_doctor_main
        sys.exit(_wm_doctor_main())
    if "--test-draw" in sys.argv:
        from drawing_engine import generate_doodle, load_gallery_index
        art = generate_doodle(mood="happy", topic="Тестовый рисунок")
        items = load_gallery_index()
        print(f"[test-draw] OK file={art['filename']} engine={art['engine']} url={art['url']} gallery_count={len(items)}")
        return
    if "--test-mic" in sys.argv:
        from adapters.audio import list_input_sources, probe_mic_level
        from voice import get_audio_config
        in_dev = get_audio_config().get("input_device", "auto")
        print("[mic-test] Sources:", list_input_sources())
        print("[mic-test] Probe 1.2s:", probe_mic_level(1.2, input_device=in_dev))
        return
    if "--test-voice" in sys.argv:
        import voice as _voice_mod
        _voice_mod.check_tts_models(verbose=True)
        print("[1/2] Testing primary TTS...")
        _voice_mod.speak("Привет, я Мирель! Проверка основного голоса.", blocking=True)
        if IS_WINDOWS:
            print("[2/2] Testing Windows SAPI fallback...")
            ok = _voice_mod._win_sapi_speak("Проверка запасного голоса Виндоус.")
            print("SAPI result:", ok)
        return

    replace_mode = "--replace" in sys.argv
    if not replace_mode:
        busy, active_pid = _peek_single_instance_busy()
        if busy:
            from adapters.overlay import _log_overlay
            _log_overlay(f"single-instance: duplicate launch dropped before venv/Qt (active pid={active_pid}, lock={LOCK_FILE})")
            return

    if not IS_FROZEN and VENV_PYTHON.exists() and Path(sys.executable).resolve() != VENV_PYTHON.resolve():
        # Автопереключение на .venv, где установлены PyQt6, QtWebEngine, Silero и Whisper
        if "--no-venv-reexec" not in sys.argv:
            os.execv(str(VENV_PYTHON), [str(VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:], "--no-venv-reexec"])

    _acquire_single_instance_lock(replace=replace_mode)
    _ensure_user_files()
    worker_env = os.environ.copy()
    worker_env["PYTHONUTF8"] = "1"
    worker_env["PYTHONIOENCODING"] = "utf-8"
    if IS_FROZEN:
        worker_cmd = [sys.executable, "--worker"]
    else:
        py_exe = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
        worker_cmd = [py_exe, str(WORKER_SCRIPT)]

    _start_worker_proc(worker_cmd=worker_cmd, worker_env=worker_env, reason="startup")
    try:
        from brain import load_config as _lc
        _start_global_mute_hotkey_listener(str(_lc().get("audio", {}).get("mute_hotkey", "Ctrl+Shift+M")))
    except Exception:
        pass
    import signal

    def _graceful_exit(_signum, _frame):
        _stop_worker_proc()
        PORT_FILE.unlink(missing_ok=True)
        PID_FILE.unlink(missing_ok=True)
        sys.exit(0)

    try:
        signal.signal(signal.SIGTERM, _graceful_exit)
        signal.signal(signal.SIGINT, _graceful_exit)
    except Exception:
        pass

    handler = functools.partial(MirelHandler, directory=str(BUNDLE_DIR))
    try:
        httpd = ThreadedServer(("0.0.0.0", 8765), handler)
    except OSError:
        httpd = ThreadedServer(("0.0.0.0", 0), handler)
    port = httpd.server_address[1]
    lan_ip = _get_lan_ip()
    try:
        PORT_FILE.write_text(str(port), encoding="utf-8")
    except OSError:
        pass
    url = f"http://127.0.0.1:{port}/viewer3d/index.html"
    phone_url = f"http://{lan_ip}:{port}/viewer3d/index.html"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    print(f"✦ Мирель 3D запущена: {url}")
    print(f"📱 С телефона (в том же Wi-Fi): {phone_url}")
    from adapters.overlay import _log_overlay, launch_overlay, detect_session_info
    session_info_cache.clear()
    session_info_cache.update(detect_session_info())
    try:
        if launch_overlay(url, mirel_launcher=_launch_pyqt6_overlay, session_info=session_info_cache):
            PORT_FILE.unlink(missing_ok=True)
            PID_FILE.unlink(missing_ok=True)
            _stop_worker_proc()
            httpd.shutdown()
            return
        _log_overlay("fallback: PyQt6 недоступен, запускаю Chromium --app")
    except Exception as exc:
        import traceback
        _log_overlay(f"PyQt6 overlay crash ({type(exc).__name__}: {exc}), falling back to browser")
        _log_overlay(traceback.format_exc().strip())

    profile_dir = str(Path(tempfile.gettempdir()) / "mirel-3d-chromium-profile")
    try:
        proc = subprocess.Popen(
            [
                "chromium",
                f"--app={url}?overlay=1&alpha=0",
                f"--user-data-dir={profile_dir}",
                "--window-size=440,760",
                "--class=Mirel3D",
                "--no-first-run",
                "--no-default-browser-check",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc.wait()
    except FileNotFoundError:
        webbrowser.open(f"{url}?overlay=1&alpha=0")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
    finally:
        PORT_FILE.unlink(missing_ok=True)
        PID_FILE.unlink(missing_ok=True)
        _stop_worker_proc()
        httpd.shutdown()


if __name__ == "__main__":
    main()
