#!/usr/bin/env python3
"""
Универсальный мост для любых Forge / NeoForge / Fabric модпаков без установки Java-мода.

Читает в реальном времени latest.log активного инстанса Minecraft (PrismLauncher,
Freesm, Modrinth, CurseForge, .minecraft) и отправляет события страха/игры в Mirel-3D.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import Request, urlopen

FEAR_RE = re.compile(
    r"(whisper|footstep|behind you|watching|don't look|run|hide|scream|static|dweller|stalker|"
    r"herobrine|man from the fog|cave dweller|midnight lurker|anomaly|шепот|шёпот|шаг[иа]|сзади|смотрит|беги|прячься|крик)",
    re.IGNORECASE,
)
DEATH_RE = re.compile(
    r"(was slain by|blown up by|fell from a high place|drowned|burned to death|died|убит|погиб|взорван крипером)",
    re.IGNORECASE,
)
CREEPER_RE = re.compile(r"(creeper|крипер)", re.IGNORECASE)


def get_bridge_url():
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


def find_latest_minecraft_log():
    home = Path.home()
    candidates = [
        home / ".minecraft" / "logs" / "latest.log",
        home / ".local" / "share" / "PrismLauncher" / "instances",
        home / ".local" / "share" / "FreesmLauncher" / "instances",
        home / ".var" / "app" / "org.prismlauncher.PrismLauncher" / "data" / "PrismLauncher" / "instances",
    ]
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA", ""))
        candidates = [
            appdata / ".minecraft" / "logs" / "latest.log",
            appdata / "PrismLauncher" / "instances",
            appdata / "FreesmLauncher" / "instances",
            appdata / "ModrinthApp" / "profiles",
        ]

    logs = []
    for c in candidates:
        if not c.exists():
            continue
        if c.is_file():
            logs.append(c)
        else:
            for p in c.glob("*/minecraft/logs/latest.log"):
                logs.append(p)
            for p in c.glob("*/.minecraft/logs/latest.log"):
                logs.append(p)
            for p in c.glob("*/logs/latest.log"):
                logs.append(p)
    if not logs:
        return None
    return max(logs, key=lambda p: p.stat().st_mtime)


def post_json(path, payload):
    url = f"{get_bridge_url()}{path}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(req, timeout=0.8):
            return True
    except Exception:
        return False


def watch_log(log_path, loader="forge", stop_event=None):
    p = Path(log_path)
    if not p.exists():
        return False
    last_fear_ts = 0.0
    pos = p.stat().st_size
    while stop_event is None or not stop_event.is_set():
        try:
            cur_size = p.stat().st_size
            if cur_size < pos:
                pos = 0
            if cur_size > pos:
                with p.open("r", encoding="utf-8", errors="replace") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
                for line in chunk.splitlines():
                    now = time.time()
                    if DEATH_RE.search(line):
                        post_json("/mc_event", {"event": "death", "detail": line[-100:], "connected": True})
                        post_json("/fear_event", {"source": loader, "fear_level": 0.95, "trigger": "damage", "detail": "Смерть в сборке!"})
                        last_fear_ts = now
                    elif CREEPER_RE.search(line) and (now - last_fear_ts) > 3.0:
                        post_json("/mc_event", {"event": "creeper_near", "detail": line[-100:], "connected": True})
                        post_json("/fear_event", {"source": loader, "fear_level": 0.85, "trigger": "entity_close", "detail": "Крипер рядом!"})
                        last_fear_ts = now
                    elif FEAR_RE.search(line) and (now - last_fear_ts) > 2.0:
                        post_json("/fear_event", {"source": loader, "fear_level": 0.78, "trigger": "anomaly_message", "detail": line[-100:]})
                        last_fear_ts = now
        except Exception:
            pass
        time.sleep(0.5)
    return True


def main():
    parser = argparse.ArgumentParser(description="Mirel-3D Forge/NeoForge/Fabric log bridge")
    parser.add_argument("--log", default="", help="Путь к latest.log")
    parser.add_argument("--loader", default="forge", help="forge / neoforge / fabric")
    args = parser.parse_args()
    lp = Path(args.log) if args.log else find_latest_minecraft_log()
    if not lp or not lp.exists():
        print("Не найден latest.log Minecraft (укажи --log путь/к/latest.log)")
        return 1
    print(f"[Mirel Forge Bridge] Слежу за {lp} (loader={args.loader}) -> {get_bridge_url()}")
    watch_log(lp, loader=args.loader)
    return 0


if __name__ == "__main__":
    sys.exit(main())
