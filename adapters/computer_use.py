"""
Автономный GUI-агент (Computer Use) и управление мышкой/клавиатурой для Мирель (Linux Wayland/X11 + Windows).

Позволяет:
  - двигать курсор, кликать (ЛКМ/ПКМ/двойной клик) и скроллить (Wayland: ydotool; X11: xdotool; Windows: pyautogui);
  - выполнять многошаговые задачи на экране (скриншот -> Vision выбирает действие -> клик/печать -> проверка).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).resolve().parent.parent
LOG_FILE = BASE_DIR / "mirel.log"


def _log_cu(msg):
    line = f"[computer_use] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def get_screen_dimensions():
    """Возвращает (width, height) активного монитора."""
    if IS_WINDOWS:
        try:
            import pyautogui
            w, h = pyautogui.size()
            if int(w) > 0 and int(h) > 0:
                return int(w), int(h)
        except Exception:
            pass
        try:
            import ctypes
            user32 = ctypes.windll.user32
            w, h = int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
            if w > 0 and h > 0:
                return w, h
        except Exception:
            pass
        return 1920, 1080
    if shutil.which("niri"):
        try:
            r = subprocess.run(["niri", "msg", "-j", "focused-output"], capture_output=True, text=True, timeout=1.5, check=False)
            if r.returncode == 0 and r.stdout.strip():
                d = json.loads(r.stdout)
                log = d.get("logical") or {}
                w = int(log.get("width") or 0)
                h = int(log.get("height") or 0)
                if w > 0 and h > 0:
                    return w, h
        except Exception:
            pass
    if shutil.which("xdotool"):
        try:
            r = subprocess.run(["xdotool", "getdisplaygeometry"], capture_output=True, text=True, timeout=1.5, check=False)
            if r.returncode == 0 and r.stdout.strip():
                parts = r.stdout.strip().split()
                if len(parts) >= 2:
                    return int(parts[0]), int(parts[1])
        except Exception:
            pass
    return 1920, 1080


def _check_mouse_backend():
    if IS_WINDOWS:
        return "pyautogui", ""
    if os.environ.get("WAYLAND_DISPLAY"):
        if shutil.which("ydotool"):
            return "ydotool", ""
        return None, "Для управления мышкой на Wayland установи `ydotool` (sudo pacman -S ydotool && sudo systemctl enable --now ydotool)."
    if shutil.which("xdotool"):
        return "xdotool", ""
    return None, "Не найден xdotool или ydotool для управления мышкой."


def move_mouse(x, y):
    """Перемещает курсор мыши в абсолютные координаты (x, y)."""
    xi, yi = max(0, int(round(x))), max(0, int(round(y)))
    backend, err = _check_mouse_backend()
    if not backend:
        return False, err
    try:
        if backend == "ydotool":
            r = subprocess.run(["ydotool", "mousemove", "--absolute", "-x", str(xi), "-y", str(yi)], capture_output=True, text=True, timeout=3, check=False)
            if r.returncode == 0:
                return True, f"Курсор на ({xi}, {yi})"
            return False, (r.stderr or r.stdout or f"ydotool rc={r.returncode}").strip()
        if backend == "xdotool":
            r = subprocess.run(["xdotool", "mousemove", str(xi), str(yi)], capture_output=True, text=True, timeout=3, check=False)
            return r.returncode == 0, (r.stderr or "").strip()
        import pyautogui
        pyautogui.moveTo(xi, yi, duration=0.12)
        return True, f"Курсор на ({xi}, {yi})"
    except Exception as exc:
        return False, str(exc)


def click_mouse(x=None, y=None, button="left", double=False):
    """Кликает мышкой по координатам (или в текущей позиции)."""
    if x is not None and y is not None:
        ok, msg = move_mouse(x, y)
        if not ok:
            return False, msg
        time.sleep(0.06)
    backend, err = _check_mouse_backend()
    if not backend:
        return False, err
    btn = str(button or "left").lower()
    try:
        if backend == "ydotool":
            code = "0xC0" if btn == "left" else ("0xC1" if btn == "right" else "0xC2")
            cmd = ["ydotool", "click", code] if not double else ["ydotool", "click", "--repeat", "2", code]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)
            return r.returncode == 0, (r.stderr or f"click {btn}").strip()
        if backend == "xdotool":
            bnum = "1" if btn == "left" else ("3" if btn == "right" else "2")
            cmd = ["xdotool", "click", "--repeat", "2", bnum] if double else ["xdotool", "click", bnum]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)
            return r.returncode == 0, (r.stderr or "").strip()
        import pyautogui
        if double:
            pyautogui.doubleClick(button=btn)
        else:
            pyautogui.click(button=btn)
        return True, f"Клик {btn}"
    except Exception as exc:
        return False, str(exc)


def scroll_mouse(delta=-3):
    """Скроллит колесом мыши (отрицательное вниз, положительное вверх)."""
    backend, err = _check_mouse_backend()
    if not backend:
        return False, err
    d = int(delta)
    try:
        if backend == "ydotool":
            r = subprocess.run(["ydotool", "mousemove", "-w", "--", "0", str(d)], capture_output=True, text=True, timeout=3, check=False)
            return r.returncode == 0, (r.stderr or "").strip()
        if backend == "xdotool":
            btn = "4" if d > 0 else "5"
            r = subprocess.run(["xdotool", "click", "--repeat", str(abs(d)), btn], capture_output=True, text=True, timeout=3, check=False)
            return r.returncode == 0, (r.stderr or "").strip()
        import pyautogui
        pyautogui.scroll(d * 120)
        return True, f"Скролл {d}"
    except Exception as exc:
        return False, str(exc)


def run_computer_use_task(goal, config, memory, stop_event=None, max_steps=6):
    """
    Пошаговый цикл GUI-агента:
      скриншот -> Vision выбирает JSON-действие -> мышка/клавиатура -> следующий шаг.
    """
    from adapters.screen import capture_screen_detailed, get_niri_session_context
    from brain import ask_api_vision
    from system_control import send_hotkey, type_text_input

    sw, sh = get_screen_dimensions()
    history_steps = []
    sv_cfg = config.get("screen_vision", {})
    blocklist = sv_cfg.get("privacy_blocklist", [])

    _log_cu(f"start goal={goal!r} screen={sw}x{sh} max_steps={max_steps}")

    for step in range(1, max_steps + 1):
        if stop_event and stop_event.is_set():
            return "Остановила управление экраном по твоей команде."

        session_ctx = get_niri_session_context(privacy_blocklist=blocklist)
        if session_ctx.get("privacy_blocked"):
            return "Открыто приватное окно из блок-листа — остановила управление экраном."

        tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        shot_path = Path(tmp.name)
        tmp.close()
        try:
            cap = capture_screen_detailed(
                shot_path,
                monitor="focused" if session_ctx.get("focused_output") else "all",
                scale=1.0,
                jpeg_quality=80,
                focused_output=session_ctx.get("focused_output", ""),
            )
            if not cap.get("ok"):
                return f"Не удалось снять экран на шаге {step}: {cap.get('error')}"

            prompt = (
                f"Ты GUI-агент на экране {sw}x{sh}. Цель пользователя: «{goal}».\n"
                f"Шаг {step}/{max_steps}. Предыдущие шаги: {history_steps[-3:] or 'нет'}.\n"
                "Верни ТОЛЬКО ОДИН валидный JSON-объект следующего действия без лишнего текста:\n"
                '{"action": "click"|"double_click"|"move"|"type"|"hotkey"|"scroll"|"done"|"fail", '
                '"x": 0, "y": 0, "text": "", "keys": "", "delta": -3, "reason": "коротко зачем"}\n'
                f"Координаты x (0..{sw}), y (0..{sh}) указывай по центру нужного элемента на картинке."
            )
            raw_ans, src = ask_api_vision(prompt, shot_path, config, memory=memory, session_ctx=session_ctx, capture_info=cap)
        finally:
            shot_path.unlink(missing_ok=True)

        if src in ("none", "local · окна"):
            return f"Для автономного управления мышкой по экрану нужна рабочая Vision-модель ({raw_ans})."

        m = re.search(r"\{.*\}", raw_ans, re.S)
        if not m:
            _log_cu(f"step={step} unparsed reply={raw_ans[:120]!r}")
            return f"Не смогла разобрать действие на шаге {step}: {raw_ans[:140]}"

        try:
            act = json.loads(m.group(0))
        except json.JSONDecodeError:
            return f"Ошибка формата шага {step}."

        kind = str(act.get("action", "")).lower().strip()
        reason = str(act.get("reason", "")).strip()
        _log_cu(f"step={step} action={kind} data={act}")

        if kind == "done":
            return f"Готово! {reason or 'Задача на экране выполнена.'}"
        if kind == "fail":
            return f"Остановилась: {reason or 'не вижу как выполнить дальше.'}"

        if kind in ("click", "double_click", "move"):
            x = act.get("x", sw // 2)
            y = act.get("y", sh // 2)
            if kind == "move":
                ok, res_msg = move_mouse(x, y)
            else:
                ok, res_msg = click_mouse(x, y, double=(kind == "double_click"))
            if not ok:
                return f"Не могу двигать мышкой: {res_msg}"
            history_steps.append(f"{kind}({x},{y}): {reason}")
        elif kind == "type":
            txt = str(act.get("text", ""))
            type_text_input(txt)
            history_steps.append(f"type({txt[:30]!r})")
        elif kind == "hotkey":
            keys = str(act.get("keys", ""))
            send_hotkey(keys)
            history_steps.append(f"hotkey({keys})")
        elif kind == "scroll":
            delta = int(act.get("delta", -3) or -3)
            ok, res_msg = scroll_mouse(delta)
            if not ok:
                return f"Не могу скроллить: {res_msg}"
            history_steps.append(f"scroll({delta})")
        else:
            return f"Неизвестное GUI-действие: {kind}"

        time.sleep(0.9)

    return f"Сделала {max_steps} шагов по экрану ({'; '.join(history_steps[-2:])}). Проверь результат!"


def vision_click_element(target_desc, config, memory=None, button="left", double=False):
    """
    Одношаговый умный клик по элементу интерфейса через Vision:
    делает свежий скриншот -> находит координаты элемента -> кликает мышкой.
    """
    from adapters.screen import capture_screen_detailed, get_niri_session_context
    from brain import ask_api_vision

    desc = str(target_desc or "").strip()
    if not desc:
        return False, "Не указано, куда именно нажать на экране."

    backend, err = _check_mouse_backend()
    if not backend:
        return False, err

    sv_cfg = (config or {}).get("screen_vision", {})
    blocklist = sv_cfg.get("privacy_blocklist", [])
    session_ctx = get_niri_session_context(privacy_blocklist=blocklist)
    if session_ctx.get("privacy_blocked"):
        return False, "Открыто приватное окно из блок-листа — не смотрю и не кликаю по экрану."

    sw, sh = get_screen_dimensions()
    tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
    shot_path = Path(tmp.name)
    tmp.close()

    try:
        cap = capture_screen_detailed(
            shot_path,
            monitor="focused" if session_ctx.get("focused_output") else "all",
            scale=1.0,
            jpeg_quality=85,
            focused_output=session_ctx.get("focused_output", ""),
        )
        if not cap.get("ok"):
            return False, f"Не удалось сделать скриншот: {cap.get('error')}"

        iw, ih = sw, sh
        try:
            from PIL import Image
            with Image.open(shot_path) as im:
                iw, ih = im.size
        except Exception:
            pass

        prompt = (
            f"Найди на скриншоте элемент интерфейса: «{desc}».\n"
            f"Размер этого изображения: {iw}x{ih} пикселей (x от 0 до {iw}, y от 0 до {ih}).\n"
            "Верни ТОЛЬКО ОДИН валидный JSON-объект без лишнего текста:\n"
            '{"found": true, "x": 123, "y": 456, "label": "короткое название элемента"}\n'
            'Если элемента нет на экране, верни: {"found": false, "x": 0, "y": 0, "label": ""}'
        )
        raw_ans, src = ask_api_vision(
            prompt,
            shot_path,
            config,
            memory=memory,
            session_ctx=session_ctx,
            capture_info=cap,
        )
    finally:
        shot_path.unlink(missing_ok=True)

    if src in ("none", "local · окна"):
        return False, f"Для поиска элемента на экране нужна рабочая Vision-модель ({raw_ans})."

    m = re.search(r"\{.*\}", str(raw_ans or ""), re.S)
    if not m:
        _log_cu(f"vision_click unparsed target={desc!r} reply={str(raw_ans)[:140]!r}")
        return False, f"Не смогла разобрать координаты элемента «{desc}»."

    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return False, f"Некорректный ответ Vision для «{desc}»."

    if not data.get("found"):
        _log_cu(f"vision_click not_found target={desc!r} src={src}")
        return False, f"Не нашла на экране «{desc}»."

    try:
        ix = float(data.get("x", 0))
        iy = float(data.get("y", 0))
    except (TypeError, ValueError):
        return False, f"Vision вернула странные координаты для «{desc}»."

    sx = max(0, min(sw - 1, int(round(ix * sw / max(1, iw)))))
    sy = max(0, min(sh - 1, int(round(iy * sh / max(1, ih)))))
    label = str(data.get("label") or desc).strip()

    ok, click_msg = click_mouse(sx, sy, button=button, double=double)
    _log_cu(f"vision_click target={desc!r} img=({ix},{iy})/{iw}x{ih} screen=({sx},{sy})/{sw}x{sh} ok={ok} src={src}")
    if not ok:
        return False, f"Нашла «{label}» ({sx}, {sy}), но не смогла кликнуть: {click_msg}"
    action_word = "Дважды нажала" if double else ("Нажала ПКМ" if str(button).lower() == "right" else "Нажала")
    return True, f"{action_word} на «{label}» ({sx}, {sy})."
