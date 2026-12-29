"""
Адаптер захвата всего рабочего стола / монитора и метаданных окон Niri (Linux-first).

Linux: grim (Wayland, сжатие JPEG + масштабирование) + niri msg -j (focused-output / focused-window / windows).
Windows (контракт второго этапа): mss / PIL.ImageGrab + Win32 GetForegroundWindow.
"""

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).resolve().parent.parent
LOG_FILE = BASE_DIR / "mirel.log"


def _log_screen(msg):
    line = f"[vision] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def _niri_json(args, timeout=1.5):
    try:
        res = subprocess.run(
            ["niri", "msg", "-j", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    except Exception:
        pass
    return None


def _is_blocked_text(text, blocklist):
    low = (text or "").lower()
    return any(str(w).lower() in low for w in (blocklist or ()) if w)


def get_niri_session_context(privacy_blocklist=None, max_windows=20):
    """Собирает активный монитор, активное окно (app_id + title) и список открытых ключевых окон Niri."""
    ctx = {
        "focused_output": "",
        "active_window": "",
        "active_app_id": "",
        "active_title": "",
        "open_windows": [],
        "privacy_blocked": False,
        "summary": "",
    }
    if IS_WINDOWS:
        try:
            from brain import get_active_window_title as _win_title
            win = _win_title()
            if _is_blocked_text(win, privacy_blocklist):
                ctx["privacy_blocked"] = True
                ctx["active_window"] = "[скрыто: приватное окно]"
            else:
                ctx["active_window"] = win
            ps_res = subprocess.run(
                [
                    "powershell", "-NoProfile", "-Command",
                    "Get-Process | Where-Object { $_.MainWindowTitle -ne '' } | Select-Object -First 20 ProcessName,MainWindowTitle | ForEach-Object { \"$($_.ProcessName): $($_.MainWindowTitle)\" }",
                ],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if ps_res.returncode == 0 and ps_res.stdout.strip():
                wins = []
                for ln in ps_res.stdout.splitlines():
                    s = ln.strip()
                    if not s or "мирель 3d" in s.lower() or _is_blocked_text(s, privacy_blocklist):
                        continue
                    wins.append(s[:80])
                ctx["open_windows"] = wins[:max_windows]
        except Exception:
            pass
        return ctx

    if not IS_WINDOWS:
        from adapters.wm_linux import get_wm_session_context
        return get_wm_session_context(privacy_blocklist=privacy_blocklist, max_windows=max_windows)

    out_data = _niri_json(["focused-output"])
    if isinstance(out_data, dict):
        ctx["focused_output"] = str(out_data.get("name") or "").strip()

    fw = _niri_json(["focused-window"])
    if isinstance(fw, dict):
        title = str(fw.get("title") or "").strip()
        app_id = str(fw.get("app_id") or "").strip()
        if _is_blocked_text(title, privacy_blocklist) or _is_blocked_text(app_id, privacy_blocklist):
            ctx["privacy_blocked"] = True
            ctx["active_window"] = "[скрыто: приватное окно]"
            ctx["summary"] = "Активное окно: [скрыто: приватное окно]"
            return ctx
        ctx["active_title"] = title
        ctx["active_app_id"] = app_id
        if "мирель" in title.lower() or "mirel" in app_id.lower() or "mirel" in title.lower():
            ctx["active_window"] = "окно Мирель 3D (поверх рабочего стола)"
        elif title and app_id:
            ctx["active_window"] = f"{title} ({app_id})"
        else:
            ctx["active_window"] = title or app_id

    wins = _niri_json(["windows"])
    open_list = []
    seen = set()
    if isinstance(wins, list):
        # Сначала фокусное окно, потом остальные (исключая сам оверлей Мирель и приватные окна)
        ordered = sorted(wins, key=lambda w: (not bool(w.get("is_focused")), int(w.get("id") or 0)))
        for w in ordered:
            t = str(w.get("title") or "").strip()
            aid = str(w.get("app_id") or "").strip()
            if not t and not aid:
                continue
            if "local.mirel.overlay" in aid.lower() or "мирель 3d" in t.lower():
                continue
            if _is_blocked_text(t, privacy_blocklist) or _is_blocked_text(aid, privacy_blocklist):
                continue
            label = f"{aid}: {t[:60]}" if (aid and t) else (aid or t[:60])
            if label not in seen:
                seen.add(label)
                open_list.append(label)
            if len(open_list) >= max_windows:
                break
    ctx["open_windows"] = open_list

    parts = []
    if ctx["focused_output"]:
        parts.append(f"Монитор: {ctx['focused_output']}")
    if ctx["active_window"]:
        parts.append(f"Активное окно: {ctx['active_window']}")
    if open_list:
        parts.append(f"Открыты окна: {'; '.join(open_list)}")
    ctx["summary"] = " | ".join(parts)
    return ctx


def get_active_window_title():
    """Возвращает заголовок + app_id активного окна (совместимость со старыми вызовами)."""
    return get_niri_session_context().get("active_window", "")


def capture_screen_detailed(out_path, monitor="all", scale=0.75, jpeg_quality=75, focused_output=""):
    """
    Захватывает весь рабочий стол или выбранный монитор в сжатый JPEG/PNG.
    Возвращает dict: ok, path, source, monitor, size_bytes, hash, error.
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if IS_WINDOWS:
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab(all_screens=True).convert("RGB")
            img.thumbnail((1600, 900))
            img.save(out, format="JPEG", quality=int(jpeg_quality))
            raw = out.read_bytes()
            return {
                "ok": len(raw) > 1000,
                "path": str(out),
                "source": "pil:all_screens",
                "monitor": "all_screens",
                "size_bytes": len(raw),
                "hash": hashlib.sha256(raw).hexdigest()[:16],
                "error": "",
            }
        except Exception as exc:
            return {"ok": False, "path": str(out), "source": "pil", "monitor": "all", "size_bytes": 0, "hash": "", "error": str(exc)}

    mon = str(monitor or "all").strip()
    target_output = ""
    if mon.lower() == "focused":
        target_output = focused_output or get_niri_session_context().get("focused_output", "")
    elif mon.lower() not in ("all", "auto", ""):
        target_output = mon

    fmt = "jpeg" if out.suffix.lower() in (".jpg", ".jpeg") else "png"
    base_args = ["grim", "-t", fmt]
    if fmt == "jpeg":
        base_args += ["-q", str(max(30, min(95, int(jpeg_quality))))]
    sc = float(scale or 1.0)
    if 0.25 <= sc < 0.99:
        base_args += ["-s", f"{sc:.2f}"]

    def _run_grim(output_name):
        args = list(base_args)
        if output_name:
            args += ["-o", output_name]
        args.append(str(out))
        return subprocess.run(args, capture_output=True, text=True, timeout=5, check=False)

    try:
        from adapters.wm_linux import detect_wm_info
        wm_info = detect_wm_info(log=False)
        tool = wm_info.get("capabilities", {}).get("screenshot_tool", "grim")
        if tool == "none":
            return {"ok": False, "path": str(out), "source": "none", "monitor": target_output or "all", "size_bytes": 0, "hash": "", "error": "no screenshot utility (grim/spectacle/scrot/maim) installed"}

        used_src = tool
        if tool == "grim":
            res = _run_grim(target_output)
            used_mon = target_output or "all"
            if res.returncode != 0 and target_output:
                res = _run_grim("")
                used_mon = "all"
            used_src = f"grim:{used_mon}"
        else:
            used_mon = "all"
            if tool == "spectacle":
                cmd = ["spectacle", "-b", "-n", "-o", str(out)]
            elif tool == "gnome-screenshot":
                cmd = ["gnome-screenshot", "-f", str(out)]
            elif tool == "scrot":
                cmd = ["scrot", "-o", str(out)]
            elif tool == "maim":
                cmd = ["maim", str(out)]
            else:
                cmd = ["import", "-window", "root", str(out)]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=6, check=False)

        if res.returncode != 0 or not out.exists():
            err = (res.stderr or f"rc={res.returncode}").strip()
            return {"ok": False, "path": str(out), "source": used_src, "monitor": used_mon, "size_bytes": 0, "hash": "", "error": err}
        raw = out.read_bytes()
        if len(raw) < 500:
            return {"ok": False, "path": str(out), "source": used_src, "monitor": used_mon, "size_bytes": len(raw), "hash": "", "error": "empty frame"}
        frame_hash = hashlib.sha256(raw).hexdigest()[:16]
        return {
            "ok": True,
            "path": str(out),
            "source": used_src,
            "monitor": used_mon,
            "size_bytes": len(raw),
            "hash": frame_hash,
            "error": "",
        }
    except Exception as exc:
        return {"ok": False, "path": str(out), "source": "screen", "monitor": target_output or "all", "size_bytes": 0, "hash": "", "error": str(exc)}


def capture_full_screen(out_path, monitor="all", scale=0.75, jpeg_quality=75):
    """Сохраняет снимок всего рабочего стола/монитора в out_path (bool)."""
    info = capture_screen_detailed(out_path, monitor=monitor, scale=scale, jpeg_quality=jpeg_quality)
    return bool(info.get("ok"))
