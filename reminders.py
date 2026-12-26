"""
Менеджер очереди карточек напоминаний и оверлей-таблички (signboard) для Mirel-3D.

Особенности:
  - однократное срабатывание (at-most-once) с атомарным переходом статуса
    pending -> triggered -> completed (или переносом fire_at для repeat_daily) под Lock;
  - дедупликация по (reminder_id, fire_at) в памяти и на диске (переживает рестарт воркера);
  - строго один поток планировщика на процесс (single-instance);
  - показ карточек по одной из очереди (dismiss / next открывает следующую);
  - голосовое объявление без обрыва текущего TTS (interrupt=False);
  - поддержка авто-скрытия и ручного закрытия таблички (signboard).
"""

import collections
import json
import re
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - не-POSIX окружение
    fcntl = None

BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
LOG_FILE = BASE_DIR / "mirel.log"
CONFIG_FILE = BASE_DIR / "config.json"
DEFAULT_DISPATCHED_FILE = Path(tempfile.gettempdir()) / "mirel_reminders_dispatched.json"

_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_STATE = {
    "thread": None,
    "stop_event": None,
    "manager": None,
    "starts": 0,
    "active_ticks": 0,
}


def _log_rem(msg):
    line = f"[reminder] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def get_scheduler_stats():
    """Возвращает статистику single-instance планировщика напоминаний."""
    with _SCHEDULER_LOCK:
        th = _SCHEDULER_STATE["thread"]
        return {
            "running": bool(th is not None and th.is_alive()),
            "starts": _SCHEDULER_STATE["starts"],
            "active_ticks": _SCHEDULER_STATE["active_ticks"],
        }


def _parse_hhmm(hhmm):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(hhmm or ""))
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh, mm
    return None


def _compute_daily_fire_at(hhmm, ref_dt=None, allow_same_minute=True):
    parsed = _parse_hhmm(hhmm)
    if not parsed:
        return None
    hh, mm = parsed
    now_dt = ref_dt or datetime.now()
    cand = now_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if cand < now_dt:
        same_min = allow_same_minute and (cand.hour == now_dt.hour and cand.minute == now_dt.minute)
        if not same_min:
            cand = cand + timedelta(days=1)
    return cand.timestamp()


class ReminderManager:
    def __init__(self, on_trigger=None, on_board_update=None, dispatched_file=None, config_file=None):
        self._lock = threading.Lock()
        self._queue = collections.deque()
        self._active = None
        self._dispatched_keys = set()  # {(str(reminder_id), int(fire_at))}
        self._tick_count = 0
        self.on_trigger = on_trigger
        self.on_board_update = on_board_update
        self._dispatched_file = Path(dispatched_file) if dispatched_file else DEFAULT_DISPATCHED_FILE
        self._config_file = Path(config_file) if config_file else CONFIG_FILE
        self.items = []
        self.signboard_cfg = {
            "enabled": True,
            "default_text": "Выпрями спину!",
            "auto_hide_sec": 18,
        }
        self.enabled = True
        self.reload_from_config()

    def reload_from_config(self):
        with self._lock:
            try:
                if self._config_file.exists():
                    cfg = json.loads(self._config_file.read_text(encoding="utf-8"))
                    rem_cfg = cfg.get("reminders", {})
                    if isinstance(rem_cfg, dict):
                        self.enabled = bool(rem_cfg.get("enabled", True))
                        raw_items = rem_cfg.get("items", [])
                        if isinstance(raw_items, list):
                            self.items = [self._norm_item(x, idx) for idx, x in enumerate(raw_items) if isinstance(x, dict)]
                    sb_cfg = cfg.get("signboard", {})
                    if isinstance(sb_cfg, dict):
                        self.signboard_cfg.update(sb_cfg)
            except Exception as exc:
                _log_rem(f"config load warning: {exc}")

    def _norm_item(self, item, idx=0):
        rem_id = str(item.get("id") or f"rem_{idx}_{int(time.time() * 1000) % 10000}")
        hhmm = str(item.get("time", "")).strip()
        repeat_daily = bool(item.get("repeat_daily", True))
        enabled = bool(item.get("enabled", True))
        ephemeral = bool(item.get("ephemeral", False))
        raw_status = str(item.get("status", "")).strip().lower()
        if raw_status in ("pending", "triggered", "completed"):
            status = raw_status
        else:
            status = "pending" if enabled else "completed"

        raw_fire_at = item.get("fire_at")
        fire_at = float(raw_fire_at) if raw_fire_at not in (None, "") else None
        if fire_at is None and hhmm:
            fire_at = _compute_daily_fire_at(hhmm, allow_same_minute=True)

        last_fired_raw = item.get("last_fired_at")
        last_fired_at = int(round(float(last_fired_raw))) if last_fired_raw not in (None, "") else None

        return {
            "id": rem_id,
            "time": hhmm,
            "fire_at": fire_at,
            "text": str(item.get("text", "")).strip() or "Напоминание",
            "repeat_daily": repeat_daily,
            "enabled": enabled,
            "status": status,
            "last_fired_at": last_fired_at,
            "ephemeral": ephemeral,
        }

    def _save_to_config(self):
        try:
            cfg = json.loads(self._config_file.read_text(encoding="utf-8")) if self._config_file.exists() else {}
            persist_items = [dict(x) for x in self.items if not x.get("ephemeral")]
            cfg["reminders"] = {"enabled": self.enabled, "items": persist_items}
            self._config_file.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            _log_rem(f"config save warning: {exc}")

    def _claim_persisted_dispatched(self, rem_id, fire_at_key):
        """Атомарно проверяет и резервирует (reminder_id, fire_at) в общем файле дедупликации."""
        key_str = f"{rem_id}::{int(fire_at_key)}"
        now_ts = time.time()
        lock_path = self._dispatched_file.with_suffix(".lock")
        try:
            self._dispatched_file.parent.mkdir(parents=True, exist_ok=True)
            with open(lock_path, "a+", encoding="utf-8") as lf:
                if fcntl is not None:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                try:
                    data = {}
                    if self._dispatched_file.exists():
                        try:
                            raw = json.loads(self._dispatched_file.read_text(encoding="utf-8"))
                            if isinstance(raw, dict):
                                data = raw
                        except Exception:
                            data = {}
                    # Чистим старые записи старше 48 часов
                    pruned = {
                        k: v for k, v in data.items()
                        if isinstance(v, (int, float)) and (now_ts - float(v)) < 172800.0
                    }
                    if key_str in pruned:
                        return False
                    pruned[key_str] = round(now_ts, 3)
                    tmp_path = self._dispatched_file.with_suffix(".tmp")
                    tmp_path.write_text(json.dumps(pruned, ensure_ascii=False), encoding="utf-8")
                    tmp_path.replace(self._dispatched_file)
                    return True
                finally:
                    if fcntl is not None:
                        fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        except Exception as exc:
            _log_rem(f"dispatched ledger warning: {exc}")
            return True

    def add_reminder(self, hhmm, text, repeat_daily=True, enabled=True, fire_at=None):
        with self._lock:
            item = self._norm_item(
                {
                    "time": hhmm,
                    "fire_at": fire_at,
                    "text": text,
                    "repeat_daily": repeat_daily,
                    "enabled": enabled,
                    "status": "pending" if enabled else "completed",
                },
                len(self.items),
            )
            self.items.append(item)
            self._save_to_config()
        _log_rem(
            f"added reminder_id={item['id']} time={item['time']} fire_at={item['fire_at']} "
            f"daily={item['repeat_daily']} text={item['text']!r}"
        )
        return dict(item)

    def add_relative_reminder(self, seconds, text, rem_id=None):
        """Добавляет однократное напоминание с точным fire_at = now + seconds."""
        delay = max(0.2, float(seconds))
        fire_at = time.time() + delay
        with self._lock:
            item = self._norm_item(
                {
                    "id": rem_id or f"rel_{int(time.time() * 1000)}_{len(self.items)}",
                    "time": "",
                    "fire_at": fire_at,
                    "text": text,
                    "repeat_daily": False,
                    "enabled": True,
                    "status": "pending",
                    "ephemeral": True,
                },
                len(self.items),
            )
            self.items.append(item)
        _log_rem(
            f"scheduled_relative reminder_id={item['id']} fire_at={int(round(fire_at))} "
            f"delay_sec={delay:.1f} text={item['text']!r}"
        )
        if callable(self.on_board_update):
            self.on_board_update(self.get_state())
        return dict(item)

    def toggle_reminder(self, rem_id, enabled=None):
        with self._lock:
            for it in self.items:
                if it["id"] == rem_id:
                    new_en = (not it["enabled"]) if enabled is None else bool(enabled)
                    it["enabled"] = new_en
                    if new_en:
                        it["status"] = "pending"
                        if it.get("time"):
                            it["fire_at"] = _compute_daily_fire_at(it["time"], allow_same_minute=True)
                    else:
                        it["status"] = "completed"
                    self._save_to_config()
                    _log_rem(f"toggled reminder_id={rem_id} enabled={it['enabled']} status={it['status']}")
                    return dict(it)
        return None

    def enqueue(self, item, announce=True, fire_at_key=None):
        rem_id = str(item.get("id") or "manual_rem")
        if fire_at_key is None and item.get("fire_at") not in (None, ""):
            fire_at_key = int(round(float(item["fire_at"])))

        with self._lock:
            if fire_at_key is not None:
                dedup_key = (rem_id, int(fire_at_key))
                if self._active and str(self._active.get("id")) == rem_id and self._active.get("_fire_at_key") == int(fire_at_key):
                    _log_rem(f"dedup_skip_enqueue reminder_id={rem_id} fire_at={fire_at_key} reason=active")
                    return False
                if any(str(q.get("id")) == rem_id and q.get("_fire_at_key") == int(fire_at_key) for q in self._queue):
                    _log_rem(f"dedup_skip_enqueue reminder_id={rem_id} fire_at={fire_at_key} reason=queued")
                    return False

            queued_item = dict(item)
            if fire_at_key is not None:
                queued_item["_fire_at_key"] = int(fire_at_key)

            if self._active is None:
                self._active = queued_item
                show_now = dict(self._active)
            else:
                if not any(q.get("id") == queued_item.get("id") and q.get("text") == queued_item.get("text") for q in self._queue):
                    self._queue.append(queued_item)
                show_now = None
            qlen = len(self._queue)

        if show_now is not None:
            ticks = self._tick_count
            _log_rem(
                f"enqueue_active reminder_id={rem_id} fire_at={fire_at_key} "
                f"text={show_now.get('text')!r} queue_len={qlen} active_ticks={ticks}"
            )
            if callable(self.on_trigger):
                self.on_trigger(show_now, announce=announce)
            if callable(self.on_board_update):
                self.on_board_update(self.get_state())
        return True

    def dismiss_or_next(self):
        """Закрывает текущую карточку напоминания и сразу открывает следующую из очереди."""
        with self._lock:
            closed = self._active
            self._active = self._queue.popleft() if self._queue else None
            next_item = dict(self._active) if self._active else None
            qlen = len(self._queue)
        if closed:
            _log_rem(f"dismissed reminder_id={closed.get('id')} next_id={next_item.get('id') if next_item else None} remaining={qlen}")
        if next_item is not None and callable(self.on_trigger):
            self.on_trigger(next_item, announce=True)
        if callable(self.on_board_update):
            self.on_board_update(self.get_state())
        return self.get_state()

    def get_state(self):
        with self._lock:
            return {
                "enabled": self.enabled,
                "active": dict(self._active) if self._active else None,
                "queue_count": len(self._queue),
                "items": [dict(x) for x in self.items],
                "signboard": dict(self.signboard_cfg),
            }

    def check_tick(self, now_dt=None, now_ts=None):
        """Проверяет расписание напоминаний с защитой at-most-once под блокировкой."""
        if not self.enabled:
            return 0
        now = now_dt or datetime.now()
        cur_ts = float(now_ts if now_ts is not None else now.timestamp())
        hhmm = now.strftime("%H:%M")
        to_fire = []
        changed = False

        with self._lock:
            self._tick_count += 1
            ticks = self._tick_count
            for it in self.items:
                if not it.get("enabled", True):
                    continue
                if it.get("status", "pending") != "pending":
                    continue

                target_fire_at = None
                raw_fa = it.get("fire_at")
                if raw_fa not in (None, ""):
                    cand_fa = float(raw_fa)
                    if cur_ts < cand_fa:
                        continue
                    # Если ежедневное напоминание по HH:MM пролежало в конфиге с прошлого дня/часа — переносим на завтра
                    if it.get("repeat_daily", True) and it.get("time") and (cur_ts - cand_fa) > 90.0:
                        next_fa = _compute_daily_fire_at(it["time"], ref_dt=now, allow_same_minute=True)
                        if next_fa is not None:
                            it["fire_at"] = next_fa
                            changed = True
                        if it.get("time") != hhmm:
                            continue
                        cand_fa = now.replace(second=0, microsecond=0).timestamp()
                    target_fire_at = cand_fa
                elif it.get("time") == hhmm:
                    target_fire_at = now.replace(second=0, microsecond=0).timestamp()
                else:
                    continue

                fire_at_key = int(round(target_fire_at))
                dedup_key = (str(it["id"]), fire_at_key)
                if dedup_key in self._dispatched_keys:
                    continue
                if not self._claim_persisted_dispatched(it["id"], fire_at_key):
                    self._dispatched_keys.add(dedup_key)
                    _log_rem(f"dedup_skip reminder_id={it['id']} fire_at={fire_at_key} reason=persisted_ledger")
                    continue

                # Атомарно помечаем/переносим ДО отправки в TTS!
                self._dispatched_keys.add(dedup_key)
                it["last_fired_at"] = fire_at_key
                if it.get("repeat_daily", True):
                    next_day_ref = datetime.fromtimestamp(max(cur_ts, target_fire_at)) + timedelta(days=1)
                    next_fa = _compute_daily_fire_at(it.get("time", hhmm), ref_dt=next_day_ref, allow_same_minute=True)
                    it["fire_at"] = next_fa if next_fa is not None else (target_fire_at + 86400.0)
                    it["status"] = "pending"
                else:
                    it["status"] = "triggered"
                    it["enabled"] = False
                if not it.get("ephemeral"):
                    changed = True
                to_fire.append((it, dict(it), fire_at_key))

            if changed:
                self._save_to_config()

        for orig_it, snapshot_it, fire_at_key in to_fire:
            sched_ticks = max(ticks, _SCHEDULER_STATE["active_ticks"])
            _log_rem(
                f"trigger_start reminder_id={snapshot_it['id']} fire_at={fire_at_key} "
                f"status={snapshot_it['status']} active_ticks={sched_ticks} text={snapshot_it['text']!r}"
            )
            try:
                self.enqueue(snapshot_it, announce=True, fire_at_key=fire_at_key)
            finally:
                with self._lock:
                    if not orig_it.get("repeat_daily", True):
                        orig_it["status"] = "completed"
                        orig_it["enabled"] = False
                        if not orig_it.get("ephemeral"):
                            self._save_to_config()
                    final_status = orig_it.get("status", "completed")
                _log_rem(
                    f"trigger_done reminder_id={snapshot_it['id']} fire_at={fire_at_key} "
                    f"status={final_status} active_ticks={sched_ticks}"
                )
        return len(to_fire)

    def start_scheduler(self, interval_sec=0.5):
        """Запускает строго один поток планировщика на процесс (single-instance)."""
        interval = max(0.1, float(interval_sec))
        with _SCHEDULER_LOCK:
            th = _SCHEDULER_STATE["thread"]
            if th is not None and th.is_alive():
                _log_rem(
                    f"scheduler duplicate start blocked (single-instance); "
                    f"starts={_SCHEDULER_STATE['starts']} active_ticks={_SCHEDULER_STATE['active_ticks']}"
                )
                return False

            stop_evt = threading.Event()
            _SCHEDULER_STATE["stop_event"] = stop_evt
            _SCHEDULER_STATE["manager"] = self
            _SCHEDULER_STATE["starts"] += 1
            starts = _SCHEDULER_STATE["starts"]

            def _loop():
                while not stop_evt.is_set():
                    with _SCHEDULER_LOCK:
                        _SCHEDULER_STATE["active_ticks"] += 1
                        cur_ticks = _SCHEDULER_STATE["active_ticks"]
                    try:
                        self.check_tick()
                    except Exception as exc:
                        _log_rem(f"scheduler tick error (active_ticks={cur_ticks}): {exc}")
                    stop_evt.wait(interval)

            new_th = threading.Thread(target=_loop, name="mirel-reminder-scheduler", daemon=True)
            _SCHEDULER_STATE["thread"] = new_th
            new_th.start()
            _log_rem(
                f"scheduler_started interval={interval}s starts={starts} "
                f"active_ticks={_SCHEDULER_STATE['active_ticks']}"
            )
            return True

    def stop_scheduler(self):
        """Останавливает активный поток планировщика."""
        with _SCHEDULER_LOCK:
            stop_evt = _SCHEDULER_STATE["stop_event"]
            th = _SCHEDULER_STATE["thread"]
            if stop_evt is not None:
                stop_evt.set()
            _SCHEDULER_STATE["thread"] = None
            _SCHEDULER_STATE["stop_event"] = None
            _SCHEDULER_STATE["manager"] = None
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.5)
        _log_rem(f"scheduler_stopped active_ticks={_SCHEDULER_STATE['active_ticks']}")
