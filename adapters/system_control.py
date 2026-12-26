"""
Единый фасад управления системой (Linux-first, контракт для Windows).

Переиспользует проверенную реализацию из корневого system_control.py,
чтобы ядро работало через единый интерфейс adapters.system_control.
"""

from system_control import (
    consume_pending_destructive,
    focus_window,
    get_clipboard,
    kill_process,
    list_processes,
    minimize_window,
    run_extended_action,
    set_clipboard,
    set_output_device,
)

__all__ = [
    "consume_pending_destructive",
    "focus_window",
    "get_clipboard",
    "kill_process",
    "list_processes",
    "minimize_window",
    "run_extended_action",
    "set_clipboard",
    "set_output_device",
]
