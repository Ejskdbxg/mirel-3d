#!/usr/bin/env python3
"""Диагностика оконного менеджера, композитора и системных утилит на Linux."""

import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from adapters.wm_linux import detect_wm_info, get_wm_session_context


def main():
    info = detect_wm_info(log=False)
    ctx = get_wm_session_context()
    print("=== Mirel-3D Linux WM / Compositor Doctor ===")
    print(f"session_type: {info['session_type']}")
    print(f"wm:           {info['wm']}")
    print(f"wayland:      {info['wayland_display'] or '-'}")
    print(f"display:      {info['display'] or '-'}")
    print("\nCapabilities:")
    for k, v in info["capabilities"].items():
        print(f"  {k}: {v}")
    print("\nDetected Tools:")
    print("  " + ", ".join(f"{k}={'OK' if v else 'no'}" for k, v in info["tools"].items()))
    print("\nActive Session Probe:")
    print(json.dumps({
        "active_window": ctx["active_window"],
        "is_fullscreen": ctx["is_fullscreen"],
        "focused_output": ctx["focused_output"],
        "open_windows_count": len(ctx["open_windows"]),
    }, ensure_ascii=False, indent=2))
    if info["notes"]:
        print("\nNotes:")
        for n in info["notes"]:
            print(f"  - {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
