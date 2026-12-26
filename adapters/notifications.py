"""
Монитор системных уведомлений Linux (D-Bus org.freedesktop.Notifications) для Мирель.

Перехватывает входящие уведомления (Telegram, Discord, система) с фильтрацией:
  - игнорирует собственные уведомления Мирель и OSD (громкость/яркость/Spotify);
  - скрывает коды подтверждения / банковские / парольные уведомления (privacy_blocklist);
  - дедуплицирует и ограничивает частоту озвучки (антиспам).
"""

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).resolve().parent.parent
LOG_FILE = BASE_DIR / "mirel.log"

_IGNORE_APPS = {
    "мирель", "mirel", "kira", "кира", "spotify", "volume", "brightness",
    "notify-send", "powerdevil", "networkmanager",
}
_SECRET_RE = re.compile(r"(?:\b\d{4,8}\b.{0,30}(?:код|code|otp|подтвержд|парол)|(?:код|code|otp|подтвержд).{0,30}\b\d{4,8}\b|парол|password|cvv|pin\b)", re.I)


def _log_notif(msg):
    line = f"[notify] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def parse_dbus_notify_block(lines):
    """Извлекает (app_name, summary, body) из блока вывода dbus-monitor для Notify."""
    strings = []
    for ln in lines:
        m = re.match(r'^\s*string\s+"(.*)"\s*$', ln)
        if m:
            strings.append(m.group(1).replace('\\"', '"'))
    # Формат Notify: app_name(0), icon(1), summary(2), body(3)
    if len(strings) < 3:
        return None
    app_name = strings[0].strip()
    summary = strings[2].strip() if len(strings) > 2 else ""
    body = strings[3].strip() if len(strings) > 3 else ""
    if not summary and not body:
        return None
    return app_name, summary, body


def start_notification_listener(on_notify, privacy_blocklist=None, stop_event=None):
    """Запускает фоновый слушатель dbus-monitor (только Linux). Возвращает Thread или None."""
    if IS_WINDOWS or not shutil.which("dbus-monitor"):
        return None

    blocklist = [str(w).lower() for w in (privacy_blocklist or ()) if w]
    last_sent_by_app = {}
    last_global_ts = 0.0
    last_sig = ("", 0.0)

    def _run():
        nonlocal last_global_ts, last_sig
        env = os.environ.copy()
        uid = os.getuid() if hasattr(os, "getuid") else 1000
        rdir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
        env["XDG_RUNTIME_DIR"] = rdir
        if not env.get("DBUS_SESSION_BUS_ADDRESS") and (Path(rdir) / "bus").exists():
            env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={rdir}/bus"

        try:
            proc = subprocess.Popen(
                [
                    "dbus-monitor",
                    "--session",
                    "type='method_call',interface='org.freedesktop.Notifications',member='Notify'",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
        except Exception as exc:
            _log_notif(f"dbus-monitor start error: {exc}")
            return

        _log_notif("dbus notification listener started")
        buf = []
        in_notify = False
        try:
            for raw in proc.stdout:
                if stop_event and stop_event.is_set():
                    break
                ln = raw.rstrip("\r\n")
                if "member=Notify" in ln:
                    in_notify = True
                    buf = []
                    continue
                if not in_notify:
                    continue
                buf.append(ln)
                if ln.startswith("   ]") or len(buf) >= 24:
                    # Дожидаемся хотя бы body после summary
                    if len(buf) >= 8 and (ln.strip().startswith("dict ") or ln.strip() == "]" or len(buf) >= 16):
                        parsed = parse_dbus_notify_block(buf)
                        in_notify = False
                        buf = []
                        if not parsed:
                            continue
                        app_name, summary, body = parsed
                        low_app = app_name.lower()
                        if any(ig in low_app for ig in _IGNORE_APPS):
                            continue
                        blob = f"{app_name} {summary} {body}".lower()
                        if _SECRET_RE.search(blob) or any(b in blob for b in blocklist):
                            _log_notif(f"skipped private/OTP notification app={app_name!r}")
                            continue
                        now = time.time()
                        sig = f"{low_app}:{summary[:40]}:{body[:40]}"
                        if sig == last_sig[0] and (now - last_sig[1]) < 15.0:
                            continue
                        if (now - last_global_ts) < 6.0 or (now - last_sent_by_app.get(low_app, 0.0)) < 12.0:
                            continue
                        last_sig = (sig, now)
                        last_global_ts = now
                        last_sent_by_app[low_app] = now
                        _log_notif(f"app={app_name!r} summary={summary[:60]!r}")
                        try:
                            on_notify(app_name, summary, body)
                        except Exception:
                            pass
        finally:
            try:
                proc.terminate()
            except Exception:
                pass

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t
