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
import threading
import webbrowser
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
APP_DIR = Path(__file__).parent
VENV_PYTHON = (
    APP_DIR / ".venv" / "Scripts" / "python.exe"
    if IS_WINDOWS
    else APP_DIR / ".venv" / "bin" / "python"
)
WORKER_SCRIPT = APP_DIR / "worker.py"

events_lock = threading.Lock()
events_queue = collections.deque(maxlen=200)
worker_proc = None
mic_active = False
PORT_FILE = Path("/tmp/mirel_3d_port")


def send_to_worker(payload):
    if worker_proc and worker_proc.stdin and worker_proc.poll() is None:
        try:
            worker_proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            worker_proc.stdin.flush()
        except OSError:
            pass


def read_worker_loop():
    for line in worker_proc.stdout:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        with events_lock:
            events_queue.append(ev)


class MirelHandler(http.server.SimpleHTTPRequestHandler):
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
        if self.path.startswith("/events"):
            with events_lock:
                batch = list(events_queue)
                events_queue.clear()
            self._json_response(batch)
            return
        super().do_GET()

    def do_POST(self):
        global mic_active
        data = self._read_body()
        if self.path == "/send":
            text = str(data.get("text", "")).strip()
            if text:
                send_to_worker({"cmd": "text", "text": text})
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
            send_to_worker({"cmd": "mic_start" if mic_active else "mic_stop"})
            self._json_response({"ok": True, "recording": mic_active})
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


def main():
    global worker_proc
    worker_env = os.environ.copy()
    worker_env["PYTHONUTF8"] = "1"
    worker_env["PYTHONIOENCODING"] = "utf-8"
    worker_proc = subprocess.Popen(
        [str(VENV_PYTHON), str(WORKER_SCRIPT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=str(APP_DIR),
        env=worker_env,
    )
    threading.Thread(target=read_worker_loop, daemon=True).start()

    handler = functools.partial(MirelHandler, directory=str(APP_DIR))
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
    if IS_WINDOWS:
        # Ищем Chrome / Edge / Brave на Windows и открываем как отдельное окно-приложение
        browser = None
        for candidate in (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ):
            if Path(candidate).exists():
                browser = candidate
                break
        if not browser:
            browser = shutil.which("chrome") or shutil.which("msedge")
        profile_dir = str(APP_DIR / ".win_browser_profile")
        try:
            if browser:
                proc = subprocess.Popen([
                    browser,
                    f"--app={url}",
                    f"--user-data-dir={profile_dir}",
                    "--window-size=440,760",
                    "--no-first-run",
                    "--no-default-browser-check",
                ])
                proc.wait()
            else:
                webbrowser.open(url)
                threading.Event().wait()
        except KeyboardInterrupt:
            pass
        finally:
            if worker_proc and worker_proc.poll() is None:
                worker_proc.terminate()
            httpd.shutdown()
        return

    profile_dir = "/tmp/mirel-3d-chromium-profile"
    try:
        proc = subprocess.Popen(
            [
                "chromium",
                f"--app={url}",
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
        webbrowser.open(url)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
    finally:
        PORT_FILE.unlink(missing_ok=True)
        if worker_proc and worker_proc.poll() is None:
            worker_proc.terminate()
        httpd.shutdown()


if __name__ == "__main__":
    main()
