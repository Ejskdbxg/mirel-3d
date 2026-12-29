#!/usr/bin/env python3
"""
Опциональная read-only интеграция с Google Calendar API для Мирель.

Особенности:
  - Строго read-only (scopes=["https://www.googleapis.com/auth/calendar.readonly"]).
  - Секреты (credentials/token) хранятся локально и НЕ коммитятся / НЕ пакуются в сборки.
  - При отсутствии токена, credentials или google-api-python-client тихо переходит в disabled/mock-режим.
  - Кеширует события по TTL и явно логирует ошибки сети/квот.
"""

import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).resolve().parent.parent
CONFIG_FILE = BASE_DIR / "config.json"
LOG_FILE = BASE_DIR / "mirel.log"

_CACHE_LOCK = threading.Lock()
_CACHE = {
    "ts": 0.0,
    "events": [],
    "mode": "disabled",
    "error": "",
}


def _log_cal(msg):
    line = f"[calendar] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def get_calendar_config():
    defaults = {
        "enabled": False,
        "scopes": ["https://www.googleapis.com/auth/calendar.readonly"],
        "lookahead_hours": 12,
        "dnd_before_minutes": 10,
        "cache_ttl_seconds": 180,
        "credentials_path": "data/google_calendar_credentials.json",
        "token_path": "data/google_calendar_token.json",
        "mock_events": [],
    }
    try:
        if CONFIG_FILE.exists():
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            cal = cfg.get("calendar", {})
            if isinstance(cal, dict):
                defaults.update(cal)
    except Exception:
        pass
    return defaults


def _resolve_local_secret(rel_or_abs):
    p = Path(str(rel_or_abs or "").strip())
    if not str(p):
        return None
    return p if p.is_absolute() else (BASE_DIR / p)


def _parse_event_dt(dt_obj):
    if not isinstance(dt_obj, dict):
        return None
    raw = dt_obj.get("dateTime") or dt_obj.get("date")
    if not raw:
        return None
    try:
        txt = str(raw).strip()
        if txt.endswith("Z"):
            txt = txt[:-1] + "+00:00"
        dt = datetime.fromisoformat(txt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return dt.astimezone()
    except Exception:
        return None


def fetch_upcoming_events(force=False):
    """
    Возвращает dict: {"mode": "google"|"mock"|"disabled"|"error", "events": [...], "cached": bool, "error": str}.
    Никогда не бросает исключения наружу.
    """
    cfg = get_calendar_config()
    ttl = max(15, int(cfg.get("cache_ttl_seconds", 180) or 180))
    now_mono = time.monotonic()

    with _CACHE_LOCK:
        if not force and _CACHE["ts"] > 0.0 and (now_mono - _CACHE["ts"]) < ttl:
            return {
                "mode": _CACHE["mode"],
                "events": list(_CACHE["events"]),
                "cached": True,
                "error": _CACHE["error"],
            }

    if not cfg.get("enabled", False):
        mock_ev = cfg.get("mock_events") or []
        mode = "mock" if mock_ev else "disabled"
        with _CACHE_LOCK:
            _CACHE.update({"ts": now_mono, "events": list(mock_ev), "mode": mode, "error": ""})
        return {"mode": mode, "events": list(mock_ev), "cached": False, "error": ""}

    token_path = _resolve_local_secret(cfg.get("token_path"))
    cred_path = _resolve_local_secret(cfg.get("credentials_path"))

    if not token_path or not token_path.exists():
        mock_ev = cfg.get("mock_events") or []
        mode = "mock" if mock_ev else "disabled"
        _log_cal(f"status={mode} reason=missing_token path={token_path}")
        with _CACHE_LOCK:
            _CACHE.update({"ts": now_mono, "events": list(mock_ev), "mode": mode, "error": "missing_token"})
        return {"mode": mode, "events": list(mock_ev), "cached": False, "error": "missing_token"}

    try:
        from google.oauth2.credentials import Credentials  # type: ignore
        from google.auth.transport.requests import Request  # type: ignore
        from googleapiclient.discovery import build  # type: ignore
    except ImportError as exc:
        _log_cal(f"status=disabled reason=missing_google_libs detail={exc}")
        with _CACHE_LOCK:
            _CACHE.update({"ts": now_mono, "events": [], "mode": "disabled", "error": "missing_google_libs"})
        return {"mode": "disabled", "events": [], "cached": False, "error": "missing_google_libs"}

    scopes = list(cfg.get("scopes") or ["https://www.googleapis.com/auth/calendar.readonly"])
    # Принудительно остаёмся в read-only контуре
    scopes = [s for s in scopes if "readonly" in str(s)] or ["https://www.googleapis.com/auth/calendar.readonly"]

    try:
        creds = Credentials.from_authorized_user_file(str(token_path), scopes)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
                try:
                    token_path.write_text(creds.to_json(), encoding="utf-8")
                except OSError:
                    pass
            else:
                _log_cal(f"status=disabled reason=token_invalid_or_expired cred={cred_path}")
                with _CACHE_LOCK:
                    _CACHE.update({"ts": now_mono, "events": [], "mode": "disabled", "error": "token_invalid"})
                return {"mode": "disabled", "events": [], "cached": False, "error": "token_invalid"}

        service = build("calendar", "v3", credentials=creds, cache_discovery=False)
        now_utc = datetime.now(timezone.utc)
        lookahead = max(1, int(cfg.get("lookahead_hours", 12) or 12))
        time_min = now_utc.isoformat()
        time_max = (now_utc + timedelta(hours=lookahead)).isoformat()

        res = (
            service.events()
            .list(
                calendarId="primary",
                timeMin=time_min,
                timeMax=time_max,
                maxResults=8,
                singleEvents=True,
                orderBy="startTime",
            )
            .execute()
        )
        items = res.get("items", [])
        events = []
        for it in items:
            sdt = _parse_event_dt(it.get("start"))
            events.append({
                "id": str(it.get("id") or ""),
                "summary": str(it.get("summary") or "Событие").strip(),
                "start_iso": sdt.isoformat() if sdt else "",
                "start_ts": sdt.timestamp() if sdt else 0.0,
            })
        _log_cal(f"fetch ok mode=google count={len(events)} lookahead_h={lookahead}")
        with _CACHE_LOCK:
            _CACHE.update({"ts": now_mono, "events": events, "mode": "google", "error": ""})
        return {"mode": "google", "events": list(events), "cached": False, "error": ""}
    except Exception as exc:
        err_txt = f"{type(exc).__name__}: {exc}"
        _log_cal(f"fetch error mode=error err={err_txt}")
        with _CACHE_LOCK:
            _CACHE.update({"ts": now_mono, "events": [], "mode": "error", "error": err_txt})
        return {"mode": "error", "events": [], "cached": False, "error": err_txt}


def check_event_soon(force=False):
    """
    Проверяет, есть ли ближайшее событие в пределах dnd_before_minutes.
    Возвращает (is_soon: bool, next_event: dict | None, minutes_left: float | None).
    """
    cfg = get_calendar_config()
    dnd_min = float(cfg.get("dnd_before_minutes", 10) or 10)
    res = fetch_upcoming_events(force=force)
    events = res.get("events") or []
    now_ts = time.time()
    best_ev = None
    best_min = None
    for ev in events:
        ts = float(ev.get("start_ts") or 0.0)
        if ts <= 0:
            continue
        diff_min = (ts - now_ts) / 60.0
        if -5.0 <= diff_min <= max(1.0, dnd_min):
            if best_min is None or diff_min < best_min:
                best_min = diff_min
                best_ev = ev
    return (best_ev is not None), best_ev, best_min
