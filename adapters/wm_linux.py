#!/usr/bin/env python3
"""
Адаптер оконных менеджеров и композиторов Linux (Wayland: Niri, Hyprland, sway,
wlroots, KDE/GNOME + X11: i3, bspwm, XFCE, generic).

Отвечает за:
  - детект XDG_SESSION_TYPE и конкретного композитора/WM;
  - определение capabilities (overlay_click_through, active_window, fullscreen_detect, global_hotkey, screenshot_tool);
  - унифицированный сбор активного окна, открытых окон и признака fullscreen с жёсткими таймаутами;
  - безопасный fallback без падения воркера/оверлея.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).resolve().parent.parent
LOG_FILE = BASE_DIR / "mirel.log"


def _log_wm(msg):
    line = f"[wm] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def _run_json(cmd, timeout=1.2):
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    except Exception:
        pass
    return None


def _run_text(cmd, timeout=1.2):
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def detect_wm_info(log=False):
    """Определяет session_type, wm и capabilities на Linux (или windows на Win32)."""
    if IS_WINDOWS:
        return {
            "session_type": "windows",
            "wm": "dwm",
            "wayland_display": "",
            "display": "",
            "capabilities": {
                "overlay_click_through": True,
                "active_window": True,
                "fullscreen_detect": True,
                "global_hotkey": True,
                "screenshot_tool": "pil",
            },
            "tools": {"pil": True},
            "notes": [],
        }

    wayland_disp = os.environ.get("WAYLAND_DISPLAY", "").strip()
    x11_disp = os.environ.get("DISPLAY", "").strip()
    xdg_type = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").strip().lower()

    if wayland_disp or xdg_type == "wayland":
        session_type = "wayland"
    elif x11_disp or xdg_type == "x11":
        session_type = "x11"
    else:
        session_type = "headless"

    wm = "unknown"
    if session_type == "wayland":
        if os.environ.get("NIRI_SOCKET") or "niri" in desktop or (shutil.which("niri") and _run_text(["niri", "msg", "-j", "focused-output"])):
            wm = "niri"
        elif os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or "hyprland" in desktop:
            wm = "hyprland"
        elif os.environ.get("SWAYSOCK") or "sway" in desktop:
            wm = "sway"
        elif any(k in desktop for k in ("kde", "plasma", "kwin")):
            wm = "kde"
        elif "gnome" in desktop:
            wm = "gnome"
        elif desktop:
            wm = desktop.split(":")[0]
        else:
            wm = "wlroots"
    elif session_type == "x11":
        if "i3" in desktop or os.environ.get("I3SOCK"):
            wm = "i3"
        elif "bspwm" in desktop:
            wm = "bspwm"
        elif "xfce" in desktop:
            wm = "xfce"
        elif any(k in desktop for k in ("kde", "plasma")):
            wm = "kde"
        elif "gnome" in desktop:
            wm = "gnome"
        elif shutil.which("xprop"):
            wm_name = _run_text(["xprop", "-root", "_NET_WM_NAME"])
            low_wm = wm_name.lower()
            for cand in ("i3", "bspwm", "xfwm4", "kwin", "mutter", "openbox", "awesome"):
                if cand in low_wm:
                    wm = "xfce" if cand == "xfwm4" else ("kde" if cand == "kwin" else ("gnome" if cand == "mutter" else cand))
                    break
            if wm == "unknown":
                wm = desktop.split(":")[0] if desktop else "x11"
        else:
            wm = desktop.split(":")[0] if desktop else "x11"

    tools = {
        "niri": bool(shutil.which("niri")),
        "hyprctl": bool(shutil.which("hyprctl")),
        "swaymsg": bool(shutil.which("swaymsg")),
        "xdotool": bool(shutil.which("xdotool")),
        "xprop": bool(shutil.which("xprop")),
        "wmctrl": bool(shutil.which("wmctrl")),
        "grim": bool(shutil.which("grim")),
        "spectacle": bool(shutil.which("spectacle")),
        "gnome-screenshot": bool(shutil.which("gnome-screenshot")),
        "scrot": bool(shutil.which("scrot")),
        "maim": bool(shutil.which("maim")),
        "import": bool(shutil.which("import")),
    }

    # Screenshot tool priority by session/WM
    screenshot_tool = "none"
    if session_type == "wayland":
        for t in ("grim", "spectacle", "gnome-screenshot"):
            if tools[t]:
                screenshot_tool = t
                break
    elif session_type == "x11":
        for t in ("scrot", "maim", "import", "spectacle", "gnome-screenshot", "grim"):
            if tools[t]:
                screenshot_tool = t
                break

    active_win_ok = (
        (wm == "niri" and tools["niri"])
        or (wm == "hyprland" and tools["hyprctl"])
        or (wm == "sway" and tools["swaymsg"])
        or (session_type == "x11" and (tools["xdotool"] or tools["xprop"]))
    )

    # On Wayland, global hotkeys are owned by the compositor (e.g. Niri/Hyprland/Sway calling toggle-mic.sh)
    global_hotkey_mode = "compositor_bind" if session_type == "wayland" else ("x11_shortcut" if session_type == "x11" else "none")
    click_through_ok = (session_type == "x11") or (wm in ("niri", "hyprland", "sway", "kde", "wlroots"))

    notes = []
    if session_type == "wayland" and wm in ("gnome", "unknown"):
        notes.append("GNOME/unknown Wayland may restrict always-on-top/click-through; using safe companion window fallback.")
    if session_type == "wayland" and not tools["grim"] and screenshot_tool == "none":
        notes.append("Install grim (or spectacle/gnome-screenshot) for screen_vision captures.")
    if session_type == "wayland":
        notes.append("Global hotkey on Wayland should bind Mod+Shift+M -> toggle-mic.sh (see linux/ examples).")

    info = {
        "session_type": session_type,
        "wm": wm,
        "wayland_display": wayland_disp,
        "display": x11_disp,
        "capabilities": {
            "overlay_click_through": click_through_ok,
            "active_window": active_win_ok,
            "fullscreen_detect": active_win_ok,
            "global_hotkey": global_hotkey_mode,
            "screenshot_tool": screenshot_tool,
        },
        "tools": tools,
        "notes": notes,
    }
    if log:
        caps = info["capabilities"]
        _log_wm(
            f"wm={wm} session_type={session_type} click_through={caps['overlay_click_through']} "
            f"active_window={caps['active_window']} fullscreen_detect={caps['fullscreen_detect']} "
            f"global_hotkey={caps['global_hotkey']} screenshot_tool={caps['screenshot_tool']}"
        )
    return info


def _is_blocked(text, blocklist):
    low = (text or "").lower()
    return any(str(w).lower() in low for w in (blocklist or ()) if w)


def _sway_walk_windows(node, out_list):
    if not isinstance(node, dict):
        return
    if node.get("type") in ("con", "floating_con") and (node.get("name") or node.get("app_id")):
        out_list.append(node)
    for key in ("nodes", "floating_nodes"):
        for ch in node.get(key) or []:
            _sway_walk_windows(ch, out_list)


def get_wm_session_context(privacy_blocklist=None, max_windows=20):
    """
    Унифицированный контекст активного окна/монитора/полноэкранного режима под Niri, Hyprland, Sway и X11.
    """
    ctx = {
        "wm": "unknown",
        "session_type": "unknown",
        "focused_output": "",
        "active_window": "",
        "active_app_id": "",
        "active_title": "",
        "is_fullscreen": False,
        "open_windows": [],
        "privacy_blocked": False,
        "summary": "",
    }
    if IS_WINDOWS:
        return ctx

    info = detect_wm_info(log=False)
    wm = info["wm"]
    ctx["wm"] = wm
    ctx["session_type"] = info["session_type"]

    # 1. Niri
    if wm == "niri" and info["tools"].get("niri"):
        out_data = _run_json(["niri", "msg", "-j", "focused-output"])
        if isinstance(out_data, dict):
            ctx["focused_output"] = str(out_data.get("name") or "").strip()
        fw = _run_json(["niri", "msg", "-j", "focused-window"])
        if isinstance(fw, dict):
            title = str(fw.get("title") or "").strip()
            app_id = str(fw.get("app_id") or "").strip()
            if _is_blocked(title, privacy_blocklist) or _is_blocked(app_id, privacy_blocklist):
                ctx["privacy_blocked"] = True
                ctx["active_window"] = "[скрыто: приватное окно]"
                ctx["summary"] = "Активное окно: [скрыто: приватное окно]"
                return ctx
            ctx["active_title"] = title
            ctx["active_app_id"] = app_id
            ctx["is_fullscreen"] = bool(fw.get("is_fullscreen", False))
            if "мирель" in title.lower() or "mirel" in app_id.lower() or "mirel" in title.lower():
                ctx["active_window"] = "окно Мирель 3D (поверх рабочего стола)"
            elif title and app_id:
                ctx["active_window"] = f"{title} ({app_id})"
            else:
                ctx["active_window"] = title or app_id

        wins = _run_json(["niri", "msg", "-j", "windows"])
        if isinstance(wins, list):
            ordered = sorted(wins, key=lambda w: (not bool(w.get("is_focused")), int(w.get("id") or 0)))
            seen = set()
            for w in ordered:
                t = str(w.get("title") or "").strip()
                aid = str(w.get("app_id") or "").strip()
                if not t and not aid:
                    continue
                if "local.mirel.overlay" in aid.lower() or "мирель 3d" in t.lower():
                    continue
                if _is_blocked(t, privacy_blocklist) or _is_blocked(aid, privacy_blocklist):
                    continue
                label = f"{aid}: {t[:60]}" if (aid and t) else (aid or t[:60])
                if label not in seen:
                    seen.add(label)
                    ctx["open_windows"].append(label)
                if len(ctx["open_windows"]) >= max_windows:
                    break

    # 2. Hyprland
    elif wm == "hyprland" and info["tools"].get("hyprctl"):
        aw = _run_json(["hyprctl", "-j", "activewindow"])
        if isinstance(aw, dict):
            title = str(aw.get("title") or "").strip()
            app_id = str(aw.get("class") or aw.get("initialClass") or "").strip()
            if _is_blocked(title, privacy_blocklist) or _is_blocked(app_id, privacy_blocklist):
                ctx["privacy_blocked"] = True
                ctx["active_window"] = "[скрыто: приватное окно]"
                ctx["summary"] = "Активное окно: [скрыто: приватное окно]"
                return ctx
            ctx["active_title"] = title
            ctx["active_app_id"] = app_id
            ctx["is_fullscreen"] = bool(aw.get("fullscreen", 0))
            ctx["active_window"] = f"{title} ({app_id})" if (title and app_id) else (title or app_id)
        clients = _run_json(["hyprctl", "-j", "clients"])
        if isinstance(clients, list):
            seen = set()
            for c in clients:
                t = str(c.get("title") or "").strip()
                aid = str(c.get("class") or "").strip()
                if not t and not aid or "mirel" in aid.lower() or "мирель 3d" in t.lower():
                    continue
                if _is_blocked(t, privacy_blocklist) or _is_blocked(aid, privacy_blocklist):
                    continue
                lbl = f"{aid}: {t[:60]}" if (aid and t) else (aid or t[:60])
                if lbl not in seen:
                    seen.add(lbl)
                    ctx["open_windows"].append(lbl)
                if len(ctx["open_windows"]) >= max_windows:
                    break

    # 3. Sway
    elif wm == "sway" and info["tools"].get("swaymsg"):
        tree = _run_json(["swaymsg", "-t", "get_tree"])
        nodes = []
        _sway_walk_windows(tree, nodes)
        seen = set()
        for n in nodes:
            t = str(n.get("name") or "").strip()
            aid = str(n.get("app_id") or (n.get("window_properties") or {}).get("class") or "").strip()
            if n.get("focused"):
                if _is_blocked(t, privacy_blocklist) or _is_blocked(aid, privacy_blocklist):
                    ctx["privacy_blocked"] = True
                    ctx["active_window"] = "[скрыто: приватное окно]"
                    return ctx
                ctx["active_title"] = t
                ctx["active_app_id"] = aid
                ctx["is_fullscreen"] = int(n.get("fullscreen_mode") or 0) > 0
                ctx["active_window"] = f"{t} ({aid})" if (t and aid) else (t or aid)
            if "mirel" in aid.lower() or "мирель 3d" in t.lower():
                continue
            if _is_blocked(t, privacy_blocklist) or _is_blocked(aid, privacy_blocklist):
                continue
            lbl = f"{aid}: {t[:60]}" if (aid and t) else (aid or t[:60])
            if lbl and lbl not in seen and len(ctx["open_windows"]) < max_windows:
                seen.add(lbl)
                ctx["open_windows"].append(lbl)

    # 4. X11 fallback (i3 / bspwm / XFCE / generic X11)
    elif info["session_type"] == "x11" and info["tools"].get("xdotool"):
        wid = _run_text(["xdotool", "getactivewindow"])
        if wid:
            title = _run_text(["xdotool", "getwindowname", wid])
            if _is_blocked(title, privacy_blocklist):
                ctx["privacy_blocked"] = True
                ctx["active_window"] = "[скрыто: приватное окно]"
                return ctx
            ctx["active_title"] = title
            ctx["active_window"] = title
            if info["tools"].get("xprop"):
                xp = _run_text(["xprop", "-id", wid, "_NET_WM_STATE"])
                ctx["is_fullscreen"] = "_NET_WM_STATE_FULLSCREEN" in xp

    parts = []
    if ctx["focused_output"]:
        parts.append(f"Монитор: {ctx['focused_output']}")
    if ctx["active_window"]:
        parts.append(f"Активное окно: {ctx['active_window']}")
    if ctx["open_windows"]:
        parts.append(f"Открыты окна: {'; '.join(ctx['open_windows'])}")
    ctx["summary"] = " | ".join(parts)
    return ctx
