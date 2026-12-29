"""
Адаптер прозрачного рабочего оверлея (Linux-first: Wayland / Niri + X11).

Реализует:
  - авто-детект сессии (WAYLAND_DISPLAY, XDG_SESSION_TYPE, XDG_CURRENT_DESKTOP);
  - подсказки и проверку правил для Niri / Wayland-композиторов (window-rule / opacity / layer-shell);
  - логирование статуса альфа-канала и бэкенда в mirel.log;
  - безопасный фолбэк без падений, если PyQt6 / композиторская прозрачность недоступны.
"""

import json
import os
import shutil
import sys
import time
from pathlib import Path

BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent.parent
LOG_FILE = BASE_DIR / "mirel.log"
CONFIG_FILE = BASE_DIR / "config.json"


def _log_overlay(msg):
    line = f"[overlay] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


DEFAULT_FRAMING_PRESETS = {
    "waist_up": {"height_fraction": 0.50, "cam_dist": 1.65, "span_m": 0.80, "top_pad": 0.08, "emerge_drop": 0.58},
    "half_body": {"height_fraction": 0.60, "cam_dist": 2.18, "span_m": 1.08, "top_pad": 0.08, "emerge_drop": 0.78},
    "full_body": {"height_fraction": 0.70, "cam_dist": 3.15, "span_m": 1.64, "top_pad": 0.09, "emerge_drop": 0.94},
}


def get_overlay_config():
    defaults = {
        "desktop_overlay": True,
        "framing_preset": "half_body",
        "height_fraction": 0.58,
        "aspect_ratio": 0.64,
        "margin_px": 20,
        "framing_presets": {k: dict(v) for k, v in DEFAULT_FRAMING_PRESETS.items()},
        "spawn_emerge_ms": 1400,
        "transparency_fallback": True,
        "fps": 45,
        "render_scale": 1.0,
        "hit_test_ms": 200,
        "pat_throttle_ms": 60,
        "max_pat_hearts": 8,
        "pat_zone": {
            "enabled": True,
            "head_y_offset": 0.03,
            "rub_threshold_px": 58,
            "voice_cooldown_sec": 6.0,
        },
    }
    try:
        if CONFIG_FILE.exists():
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            ov = cfg.get("overlay", {})
            if isinstance(ov, dict):
                for k in (
                    "desktop_overlay", "framing_preset", "height_fraction", "aspect_ratio", "margin_px",
                    "spawn_emerge_ms", "transparency_fallback",
                    "fps", "render_scale", "hit_test_ms", "pat_throttle_ms", "max_pat_hearts",
                ):
                    if k in ov:
                        defaults[k] = ov[k]
                if isinstance(ov.get("framing_presets"), dict):
                    for pname, pval in ov["framing_presets"].items():
                        if isinstance(pval, dict):
                            base_p = defaults["framing_presets"].setdefault(pname, {})
                            base_p.update(pval)
                if isinstance(ov.get("pat_zone"), dict):
                    defaults["pat_zone"].update(ov["pat_zone"])
    except Exception:
        pass
    # Безопасный потолок для render_scale и fps, чтобы не вернуть лаги
    try:
        defaults["render_scale"] = round(max(0.6, min(1.25, float(defaults.get("render_scale", 1.0)))), 2)
    except Exception:
        defaults["render_scale"] = 1.0
    try:
        defaults["fps"] = max(15, min(90, int(defaults.get("fps", 45))))
    except Exception:
        defaults["fps"] = 45
    return defaults


def compute_overlay_geometry(screen_w, screen_h, scale=1.0, ov_cfg=None, origin_x=0, origin_y=0, monitor_name="primary", log=True):
    """Автоматически подбирает размер и фиксированную позицию оверлея под разрешение монитора, DPI и пресет."""
    cfg = ov_cfg or get_overlay_config()
    sw = max(640, int(screen_w))
    sh = max(480, int(screen_h))
    dpr = max(0.75, min(3.0, float(scale or 1.0)))

    preset_name = str(cfg.get("framing_preset", "half_body")).strip().lower()
    presets = cfg.get("framing_presets", DEFAULT_FRAMING_PRESETS)
    preset = presets.get(preset_name) or DEFAULT_FRAMING_PRESETS["half_body"]

    base_frac = float(preset.get("height_fraction", cfg.get("height_fraction", 0.60)))
    # Авто-подстройка доли экрана под высоту/разрешение монитора:
    # на компактных экранах (<=820px) чуть крупнее, на 1440p/4K чуть компактнее
    if sh <= 820:
        h_frac = min(0.74, base_frac + 0.06)
    elif sh >= 1800:
        h_frac = max(0.46, base_frac - 0.08)
    elif sh >= 1350:
        h_frac = max(0.50, base_frac - 0.04)
    else:
        h_frac = base_frac
    h_frac = max(0.40, min(0.82, h_frac))

    aspect = max(0.52, min(0.80, float(cfg.get("aspect_ratio", 0.64))))
    margin = max(8, min(64, int(cfg.get("margin_px", 20))))

    min_h = int(380 * min(1.20, max(0.9, 1.0 / (dpr ** 0.15))))
    win_h = max(min_h, min(int(sh * 0.84), int(round(sh * h_frac))))
    win_w = max(270, min(int(sw * 0.36), int(round(win_h * aspect))))
    # Если экран узкий (например, 4:3 1440x1080), подравниваем высоту под ширину
    if win_w == int(sw * 0.36) and win_h > int(win_w / aspect):
        win_h = max(min_h, int(round(win_w / aspect)))

    x = int(origin_x) + max(margin, sw - win_w - margin)
    y = int(origin_y) + max(margin, sh - win_h - margin)

    geom = {
        "monitor": str(monitor_name or "primary"),
        "screen_w": sw,
        "screen_h": sh,
        "scale": round(dpr, 2),
        "preset": preset_name,
        "width": win_w,
        "height": win_h,
        "x": x,
        "y": y,
        "margin_px": margin,
    }
    if log:
        _log_overlay(
            f"geometry monitor={geom['monitor']} avail={sw}x{sh} scale={geom['scale']} "
            f"window={win_w}x{win_h}@({x},{y}) preset={preset_name}"
        )
    return geom


def is_pyqt6_available():
    try:
        import PyQt6.QtWebEngineWidgets  # noqa: F401
        import PyQt6.QtWidgets  # noqa: F401
        return True
    except ImportError:
        return False


def has_layer_shell_support():
    """Проверяет наличие layer-shell поддержки (pyqt6-layershell / gtk-layer-shell)."""
    import importlib.util
    for mod in ("PyQt6LayerShell", "layershellqt"):
        if importlib.util.find_spec(mod) is not None:
            return True
    return False


def detect_session_info():
    """Авто-детект Wayland / Niri / X11, интерпретатора Python и возможностей прозрачного оверлея."""
    from adapters.wm_linux import detect_wm_info
    wm_info = detect_wm_info(log=True)
    caps = wm_info.get("capabilities", {})

    wayland = os.environ.get("WAYLAND_DISPLAY", "").strip()
    xdg_type = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").strip().lower()
    if sys.platform == "win32":
        backend = "windows"
        compositor = "dwm"
    else:
        backend = wm_info.get("session_type") or ("wayland" if (wayland or xdg_type == "wayland") else ("x11" if os.environ.get("DISPLAY") else "headless"))
        compositor = wm_info.get("wm") or desktop or backend
    pyqt_ok = is_pyqt6_available()
    layer_shell = has_layer_shell_support()
    alpha_supported = pyqt_ok and backend in ("wayland", "x11", "windows")
    click_through_supported = bool(caps.get("overlay_click_through", True))
    if not click_through_supported:
        _log_overlay(f"wm={compositor}: native click-through/always-on-top limited; using safe companion window fallback")
    if backend == "wayland" and caps.get("global_hotkey") == "compositor_bind":
        _log_overlay(f"hotkey note: Wayland ({compositor}) uses compositor bind -> toggle-mic.sh (local QShortcut active when focused)")
    py_exe = sys.executable
    venv_py = BASE_DIR / ".venv" / "bin" / "python"

    qt_ver = ""
    if pyqt_ok:
        try:
            from PyQt6.QtCore import QT_VERSION_STR
            qt_ver = QT_VERSION_STR
        except Exception:
            pass

    niri_rules_ok = False
    niri_alpha_rules_ok = False
    niri_rules_path = Path.home() / ".config" / "niri" / "cfg" / "rules.kdl"
    if "niri" in compositor and niri_rules_path.exists():
        try:
            txt = niri_rules_path.read_text(encoding="utf-8", errors="replace")
            niri_rules_ok = ("Мирель 3D" in txt) or ("local.mirel.overlay" in txt)
            niri_alpha_rules_ok = niri_rules_ok and ("draw-border-with-background false" in txt) and ("clip-to-geometry false" in txt)
        except OSError:
            pass

    fallback_reason = ""
    if not pyqt_ok:
        fallback_reason = f"PyQt6/QtWebEngine missing in {py_exe}"
    elif backend == "headless":
        fallback_reason = "no WAYLAND_DISPLAY or DISPLAY in environment"

    info = {
        "backend": backend,
        "wayland_display": wayland,
        "desktop": compositor,
        "python": py_exe,
        "qt_version": qt_ver,
        "pyqt6": pyqt_ok,
        "layer_shell": layer_shell,
        "alpha_supported": alpha_supported,
        "click_through_supported": click_through_supported,
        "wm_capabilities": caps,
        "niri_rules_ok": niri_rules_ok,
        "niri_alpha_rules_ok": niri_alpha_rules_ok,
        "fallback_reason": fallback_reason,
    }
    _log_overlay(
        f"session python={py_exe} qt={qt_ver or '-'} backend={backend} wayland={wayland or '-'} "
        f"desktop={compositor} pyqt6={pyqt_ok} alpha={alpha_supported} "
        f"layer_shell={layer_shell} niri_rules={niri_rules_ok} niri_alpha={niri_alpha_rules_ok}"
    )
    if "niri" in compositor and not niri_alpha_rules_ok:
        _log_overlay(
            "hint: в ~/.config/niri/cfg/rules.kdl для 'Мирель 3D' / 'local.mirel.overlay' "
            "должны быть clip-to-geometry false и draw-border-with-background false"
        )
    if fallback_reason:
        hint_venv = f" (найден {venv_py}, запускай через него)" if venv_py.exists() and Path(py_exe).resolve() != venv_py.resolve() else ""
        _log_overlay(f"transparency fallback reason={fallback_reason}{hint_venv}")
    return info


def launch_overlay(url, mirel_launcher=None, session_info=None):
    """Запускает прозрачный оверлей на Linux (Wayland/Niri + X11) с безопасным фолбэком."""
    info = session_info if isinstance(session_info, dict) and session_info else detect_session_info()
    if not info.get("pyqt6"):
        return False
    if callable(mirel_launcher):
        return bool(mirel_launcher(url, session_info=info))
    return False
