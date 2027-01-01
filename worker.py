"""
Фоновый движок (worker) для GTK4-лаунчера Мирель.

Запускается через .venv/bin/python (где стоят Whisper, Piper, torch),
общается с красивым нативным GTK4-окном простыми JSON-строками через stdin/stdout.
"""

import json
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from assistant import (
    capture_screen,
    current_artist,
    now_playing,
    detect_mood,
    extract_and_run_action,
    handle_local_command,
    load_memory,
    save_memory,
    set_relative_reminder_handler,
    set_timer_callback,
)
from brain import (
    ask_api_vision,
    ask_hybrid,
    build_system_prompt,
    detect_running_game,
    get_active_window_title,
    load_config,
)
from voice import (
    WHISPER_PROMPT,
    _get_whisper,
    _load_wav_float32,
    check_tts_models,
    is_speaking,
    listen_system_audio,
    play_scream_or_gasp,
    play_sfx,
    preload_common_phrases,
    set_active_voice_profile,
    set_speech_event_callback,
    speak,
    stop_speaking,
    stream_utterance,
    transcribe_audio,
)

out_lock = threading.Lock()
STATE_3D_FILE = Path(tempfile.gettempdir()) / "mirel_3d_state.json"


def _push_3d_state(state):
    try:
        STATE_3D_FILE.write_text(
            json.dumps({"state": state, "from_backend": True}),
            encoding="utf-8",
        )
    except OSError:
        pass


def emit(payload):
    etype = payload.get("event")
    if etype == "status":
        kind = payload.get("kind") or "idle"
        _push_3d_state(kind)
    elif etype == "mood":
        mood = payload.get("mood")
        if mood in ("blushing", "angry", "surprised", "shock", "sad", "pout", "love", "smug", "wave"):
            _push_3d_state(mood)
    elif etype == "music":
        if payload.get("music_active", payload.get("playing")):
            _push_3d_state("music")
        else:
            _push_3d_state("idle")
    with out_lock:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()


class MirelWorker:
    def __init__(self):
        self.memory = load_memory()
        self.config = load_config()
        base_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
        self.history_file = base_dir / "history.json"
        self.history = self._load_history()
        self.voice_enabled = True
        self.watch_enabled = False
        sv_cfg = self.config.get("screen_vision", {})
        self.screen_vision_enabled = bool(sv_cfg.get("enabled", True))
        self.vision_paused = False  # По умолчанию глаза открыты!
        self._last_active_window = ""
        self._last_open_windows = []
        self._last_screen_note = ""
        self._last_frame_path = None
        self._last_frame_hash = ""
        self._screen_timeline = deque(maxlen=24)
        self._last_proactive_ts = 0.0
        self._last_proactive_sig = ""
        self._last_doodle_ts = 0.0
        self._seen_calendar_events = set()
        audio_cfg = self.config.get("audio", {})
        self.mic_muted = bool(audio_cfg.get("mic_muted", False))
        self.dnd_mode = bool(audio_cfg.get("dnd_mode", False))
        self.mute_hotkey = str(audio_cfg.get("mute_hotkey", "Ctrl+Shift+M") or "Ctrl+Shift+M")
        self._log_mic_state("startup")
        self.thoughts_enabled = True
        self.notify_voice_enabled = True
        self.dictation_mode = False
        self._cu_stop_event = threading.Event()
        self.wake_only = False
        self.awake_until = 0.0
        self._call_active_cached = False
        self._call_app_cached = ""
        self._call_check_ts = 0.0
        self.busy = False
        self.focus_until = 0.0
        self.word_game_active = False
        self.word_game_last_char = ""
        self.mic_active = False
        self._mic_stop_event = threading.Event()
        self._mic_thread = None
        self.rec_proc = None
        self.rec_path = None
        self.last_interaction = threading.Event()
        self._last_active_ts = __import__("time").time()
        self._cached_game = None
        self._last_mode_label = None
        # Состояние хоррор-режима (мягкий откат на базовый оверлей при потере связи с модом)
        self.fear_level = 0.0
        self.fear_trigger = "calm"
        self.fear_detail = ""
        self._last_fear_ts = 0.0
        self._last_fear_callout_ts = 0.0
        self._last_fear_mood_ts = 0.0
        self._last_pat_voice_ts = 0.0
        self.mc_summary = ""
        set_active_voice_profile(self._voice_profile())
        set_speech_event_callback(self._on_speech_lifecycle)

        from reminders import ReminderManager
        self.reminders = ReminderManager(
            on_trigger=self._on_reminder_triggered,
            on_board_update=self._on_reminders_updated,
        )

    def _on_reminder_triggered(self, item, announce=True):
        """Показывает плакат/напоминание и мягко озвучивает без обрыва текущего TTS."""
        name = self.memory.get("assistant_name", "Мирель")
        txt = str(item.get("text", "")).strip() or "Напоминание!"
        sb_cfg = self.reminders.signboard_cfg
        emit({
            "event": "signboard",
            "visible": bool(sb_cfg.get("enabled", True)),
            "text": txt,
            "id": item.get("id", ""),
            "auto_hide_sec": int(sb_cfg.get("auto_hide_sec", 18) or 18),
        })
        emit({"event": "msg", "sender": name, "text": f"Напоминание: {txt}", "meta": "напоминание"})
        if announce and self.voice_enabled:
            # Без обрыва текущей речи (interrupt=False!)
            self._say(f"Напоминаю: {txt}", interrupt=False)

    def _on_reminders_updated(self, state):
        emit({"event": "reminders_state", "state": state})

    def _schedule_relative_reminder(self, seconds, label):
        return self.reminders.add_relative_reminder(seconds, label)

    def _log_mic_state(self, reason="info"):
        line = f"[mic] state mic_muted={self.mic_muted} dnd_mode={self.dnd_mode} hotkey={self.mute_hotkey!r} reason={reason}"
        print(line, file=sys.stderr, flush=True)
        try:
            log_p = Path(sys.executable).parent / "mirel.log" if getattr(sys, "frozen", False) else Path(__file__).parent / "mirel.log"
            with open(log_p, "a", encoding="utf-8") as lf:
                lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
        except OSError:
            pass

    def _emit_mic_state(self, reason="update"):
        emit({
            "event": "mic_state",
            "muted": bool(self.mic_muted),
            "dnd": bool(self.dnd_mode),
            "hotkey": self.mute_hotkey,
            "reason": reason,
        })

    def set_mic_muted(self, muted, reason="manual", persist=True):
        """Физически ставит на паузу / возобновляет захват микрофона и цикл STT/VAD."""
        new_val = bool(muted)
        prev = self.mic_muted
        self.mic_muted = new_val
        if persist:
            try:
                from brain import save_config
                self.config.setdefault("audio", {})["mic_muted"] = new_val
                save_config(self.config)
            except Exception:
                pass
        if new_val:
            self.mic_stop()
        else:
            if not self.mic_active:
                self.mic_start(interrupt_speech=False)
        self._emit_mic_state(reason=reason)
        if prev != new_val or reason == "manual":
            self._log_mic_state(reason=reason)
        return self.mic_muted

    def set_dnd_mode(self, enabled, reason="manual", persist=True):
        """Полный DND: отключает микрофон, голос и проактивные рисунки/уведомления."""
        self.dnd_mode = bool(enabled)
        if persist:
            try:
                from brain import save_config
                self.config.setdefault("audio", {})["dnd_mode"] = self.dnd_mode
                save_config(self.config)
            except Exception:
                pass
        if self.dnd_mode:
            stop_speaking()
            self.set_mic_muted(True, reason=f"dnd:{reason}", persist=persist)
        else:
            self._emit_mic_state(reason=f"dnd_off:{reason}")
            self._log_mic_state(reason=f"dnd_off:{reason}")
        return self.dnd_mode

    def _on_speech_lifecycle(self, ev_type, payload):
        """Синхронизирует рот строго с реальным стартом и концом воспроизведения TTS."""
        if ev_type == "play_start":
            emit({
                "event": "lip_sync",
                "active": True,
                "envelope": payload.get("envelope", []),
                "duration_ms": payload.get("duration_ms", 0),
                "offset_ms": payload.get("offset_ms", 0),
                "step_ms": payload.get("step_ms", 50),
            })
            emit({"event": "status", "text": "Говорю…", "kind": "speaking"})
        elif ev_type == "play_end":
            # Плавный затухающий хвост на стыке фраз, чтобы рот не хлопал в тишине
            emit({"event": "lip_sync", "active": False, "immediate": False})
        elif ev_type == "stop":
            # Мгновенное закрытие рта при barge-in / прерывании
            emit({"event": "lip_sync", "active": False, "immediate": True})

    def _voice_profile(self):
        name = str(self.memory.get("assistant_name", "Мирель")).strip().lower()
        return "kira" if "kira" in name or "кира" in name else "mirel"

    def _on_speech_done(self):
        if not is_speaking():
            emit({"event": "lip_sync", "active": False, "immediate": False})
            emit({"event": "status", "text": "Готова", "kind": "idle"})

    def _say(self, text, blocking=False, interrupt=True, mood=None):
        if not self.voice_enabled:
            return
        # Пред-речевое состояние (~100-150 мс до первого звука): лёгкий вдох/наклон без движения рта!
        emit({"event": "status", "text": "Говорю…", "kind": "preparing"})
        speak(
            text,
            blocking=blocking,
            on_done=self._on_speech_done,
            voice_profile=self._voice_profile(),
            interrupt=interrupt,
            mood=mood,
        )

    def _load_history(self):
        try:
            if self.history_file.exists():
                data = json.loads(self.history_file.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data[-20:]
        except (OSError, json.JSONDecodeError):
            pass
        return []

    def _save_history(self):
        try:
            self.history_file.write_text(
                json.dumps(self.history[-20:], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def handle_mc_event(self, event_type, detail="", hp=None, time_of_day=None):
        """Реакции на события моста Minecraft (включая живой диалог player_chat) без спама."""
        import random
        ev = str(event_type or "").lower()
        name = self.memory.get("assistant_name", "Мирель")
        self.mc_summary = f"Minecraft: событие={ev}, HP={hp or '?'}, {detail}".strip(", ")

        if ev == "player_chat" and detail:
            try:
                from adapters.minecraft_bridge import say_in_chat
                prompt = (
                    f"Мы с тобой играем вместе в Minecraft! Игрок написал в игровой чат: «{detail}». "
                    f"(Твоё HP={hp or 20}, время суток={time_of_day or 0}). "
                    "Ответь как живая подруга-напарница в 1–2 коротких естественных фразы: "
                    "поддержи разговор, предложи помощь с домом/ресурсами или спроси как лучше сделать. Без эмодзи и без ```action."
                )
                reply, src = ask_hybrid([{"role": "user", "content": prompt}], self.config)
                if src != "none" and reply:
                    clean = extract_and_run_action(reply, self.memory)
                    say_in_chat(clean)
                    emit({"event": "msg", "sender": name, "text": clean, "meta": "Minecraft чат"})
                    if self.voice_enabled and not self.busy:
                        self._say(clean, interrupt=False)
            except Exception:
                pass
            return

        ev_map = {
            "creeper_near": ("panic_shake", ["Осторожно, крипер рядом!", "Крипер! Отходи!!"]),
            "low_hp": ("flinch", ["Ой, мало сердечек, аккуратнее!", "Подлечись скорее!"]),
            "night": ("peek", ["Темнеет… осторожнее на улице.", "Уже ночь, вылезут мобы!"]),
            "death": ("sad", ["Ой-ёй, всё пропало… возрождаемся!", "Ну вот, не убереглись…"]),
        }
        if ev not in ev_map:
            return
        mood, lines = ev_map[ev]
        line = random.choice(lines)
        emit({"event": "mood", "mood": mood})
        emit({"event": "mc", "mc_event": ev, "hp": hp, "detail": detail})
        emit({"event": "msg", "sender": name, "text": line, "meta": "Minecraft"})
        if self.voice_enabled and not self.busy:
            self._say(line, interrupt=(ev in ("creeper_near", "low_hp")))

    def handle_fear_event(self, level, trigger="unknown", detail="", source="minecraft"):
        """Обрабатывает события страха из Mineflayer / Fabric / NeoForge с дебаунсом и короткими репликами."""
        import random
        import time

        now = time.time()
        level = max(0.0, min(1.0, float(level)))
        trigger = str(trigger or "unknown").strip().lower()
        detail = str(detail or "").strip()
        self.fear_level = level
        self.fear_trigger = trigger
        self.fear_detail = detail
        self._last_fear_ts = now

        if trigger == "calm" or level < 0.18:
            self.fear_level = 0.0
            emit({"event": "fear", "level": 0.0, "state": "calm", "trigger": "calm"})
            return

        # Антиспам: не чаще 1.1 с на смену позы и 4.5 с на реплику (кроме критического урона/погони)
        is_critical = level >= 0.85 or trigger in ("damage", "entity_close")
        mood_cd = 0.85 if is_critical else 1.5
        if now - self._last_fear_mood_ts < mood_cd:
            return
        self._last_fear_mood_ts = now

        if level >= 0.86 or trigger == "entity_close":
            fear_state = "panic_shake"
            sfx_kind = "scream"
            callouts = ["Бежим!!", "Оно прямо здесь!", "А-а! Беги!", "Назад!"]
        elif trigger == "damage":
            fear_state = "flinch"
            sfx_kind = "gasp"
            callouts = ["Ай!", "Осторожно!", "Тебя задели!", "Ой-ёй, бежим!"]
        elif trigger in ("darkness", "anomaly_message") and level < 0.65:
            fear_state = "peek"
            sfx_kind = "gasp"
            callouts = ["Я… не смотрю.", "Стой, там кто-то есть?", "Тише… слышал?", "Там темно, не иди туда…"]
        else:
            fear_state = "cover_eyes"
            sfx_kind = "gasp"
            callouts = ["Я не смотрю!", "Стой, там кто-то есть!", "Мне страшно…", "Закрой дверь!"]

        emit({"event": "mood", "mood": fear_state})
        emit({
            "event": "fear",
            "level": round(level, 2),
            "state": fear_state,
            "trigger": trigger,
            "detail": detail,
            "source": source,
        })

        callout_cd = 3.2 if is_critical else 6.0
        if self.voice_enabled and (now - self._last_fear_callout_ts >= callout_cd) and not self.busy:
            self._last_fear_callout_ts = now
            line = random.choice(callouts)
            name = self.memory.get("assistant_name", "Мирель")
            emit({"event": "msg", "sender": name, "text": line, "meta": "хоррор"})
            emit({"event": "status", "text": "Боюсь!", "kind": "speaking"})
            play_scream_or_gasp(
                profile_name=self._voice_profile(),
                kind=sfx_kind,
                fallback_text=line,
                on_done=self._on_speech_done,
            )

    def idle_life_loop(self):
        """Живые «мысли вслух» в стиле ИИ-стримерши, автосброс страха и новогодний режим (снег/салют 00:00)."""
        import random
        import time
        last_ny_year = None
        snow_pushed = False
        while True:
            threading.Event().wait(3.0)
            now_dt = datetime.now()
            ny_cfg = self.config.get("new_year", {})
            if ny_cfg.get("enabled", True) and ny_cfg.get("snow_enabled", True) and not snow_pushed:
                if (now_dt.month == 12 and now_dt.day >= 28) or (now_dt.month == 1 and now_dt.day <= 7):
                    snow_pushed = True
                    emit({"event": "new_year", "snow": True, "fireworks": False, "flakes": int(ny_cfg.get("snow_flakes", 26) or 26)})
            if now_dt.month == 1 and now_dt.day == 1 and now_dt.hour == 0 and now_dt.minute == 0 and last_ny_year != now_dt.year:
                last_ny_year = now_dt.year
                name = self.memory.get("assistant_name", "Мирель")
                ny_text = f"С Новым {now_dt.year} годом! Спасибо, что ты рядом — пусть этот год будет самым классным!"
                emit({"event": "new_year", "snow": True, "fireworks": True, "flakes": int(ny_cfg.get("snow_flakes", 26) or 26)})
                emit({"event": "mood", "mood": "wave"})
                emit({"event": "msg", "sender": name, "text": ny_text, "meta": "праздник"})
                if self.voice_enabled and not self.dnd_mode:
                    self._say(ny_text, interrupt=True)
            # Если мост Minecraft молчит > 8 сек — мягко откатываемся к базовому оверлею
            if self.fear_level > 0.0 and (time.time() - self._last_fear_ts > 8.0):
                self.fear_level = 0.0
                self.fear_trigger = "calm"
                emit({"event": "fear", "level": 0.0, "state": "calm", "trigger": "timeout"})
            if self.busy or is_speaking() or self.mic_active or self.watch_enabled or self.dnd_mode:
                if self.busy or is_speaking() or self.watch_enabled:
                    self._last_active_ts = time.time()
                continue
            if self._is_call_active():
                continue
            # Проверка Google Calendar (read-only): напоминание о ближайшем событии и DND перед созвоном
            cal_soon = False
            try:
                from adapters.calendar_google import check_event_soon
                cal_soon, next_ev, mins_left = check_event_soon()
                if cal_soon and next_ev and not self._cached_game and not self._is_privacy_blocked(self._last_active_window):
                    ev_key = f"{next_ev.get('id') or next_ev.get('summary')}|{next_ev.get('start_ts')}"
                    if ev_key not in self._seen_calendar_events:
                        self._seen_calendar_events.add(ev_key)
                        m_txt = max(1, int(round(mins_left or 1)))
                        cal_msg = f"Напоминаю: через {m_txt} мин «{next_ev.get('summary', 'событие')}»."
                        emit({"event": "msg", "sender": self.memory.get("assistant_name", "Мирель"), "text": cal_msg, "meta": "календарь"})
                        if self.voice_enabled and not self.dnd_mode:
                            self._say(cal_msg, interrupt=False)
            except Exception:
                pass
            if cal_soon:
                continue

            # Не мешаем в полноэкранных приложениях / играх
            is_fs = False
            if sys.platform != "win32":
                try:
                    from adapters.wm_linux import get_wm_session_context
                    is_fs = bool(get_wm_session_context().get("is_fullscreen", False))
                except Exception:
                    pass
            if is_fs:
                continue

            # Автономное рисование от скуки (idle doodling)
            doodle_cfg = self.config.get("doodle", {})
            if doodle_cfg.get("enabled", True):
                idle_need = max(30.0, float(doodle_cfg.get("idle_after_sec", 180) or 180))
                doodle_cd = max(60.0, float(doodle_cfg.get("cooldown_sec", 600) or 600))
                now_t = time.time()
                if (
                    (now_t - self._last_active_ts) >= idle_need
                    and (now_t - self._last_doodle_ts) >= doodle_cd
                    and not self._cached_game
                    and not self._is_privacy_blocked(self._last_active_window)
                ):
                    self._last_doodle_ts = now_t
                    try:
                        from drawing_engine import generate_doodle
                        art = generate_doodle(
                            mood=random.choice(["happy", "love", "smug", "blushing"]),
                            topic=self._last_screen_note[:32] if self._last_screen_note else "",
                            max_items=int(doodle_cfg.get("max_gallery_items", 12) or 12),
                        )
                        brag = random.choice([
                            f"Смотри, я тут от скуки нарисовала «{art['title']}»! Как тебе?",
                            f"Скучала и сделала набросок «{art['title']}», зацени!",
                        ])
                        emit({"event": "show_art", "item": art})
                        emit({"event": "mood", "mood": "happy"})
                        emit({"event": "msg", "sender": self.memory.get("assistant_name", "Мирель"), "text": brag, "meta": "рисунок"})
                        if self.voice_enabled and not self.dnd_mode:
                            self._say(brag, interrupt=False, mood="happy")
                        self._last_active_ts = now_t
                        continue
                    except Exception:
                        pass

            if not self.thoughts_enabled:
                continue
            if time.time() - self._last_active_ts < 120.0:
                continue
            self._last_active_ts = time.time()
            name = self.memory.get("assistant_name", "Мирель")
            game = detect_running_game(self.config)
            playing_music = self._is_music_playing()
            context_bits = []
            if game:
                context_bits.append(f"пользователь сейчас играет в {game}")
            if playing_music:
                context_bits.append("сейчас играет музыка")
            if not context_bits:
                context_bits.append("пользователь просто сидит за ПК и молчит")
            ctx = ", ".join(context_bits)
            prompt = (
                f"Скажи одну короткую живую мысль вслух (5–12 слов), как милая ИИ-стримерша. "
                f"Контекст: {ctx}. Без эмодзи, без звёздочек, только от женского лица. "
                "В самом начале можешь поставить один тег: [blush], [smug], [love], [sad] или [surprised]."
            )
            try:
                msgs = [
                    {"role": "system", "content": build_system_prompt(self.memory)},
                    {"role": "user", "content": prompt},
                ]
                raw, src = ask_hybrid(msgs, self.config)
                if src == "none" or not raw:
                    continue
                mood = detect_mood("", raw)
                thought = extract_and_run_action(raw, self.memory, user_text="")
                if not thought:
                    continue
                emit({"event": "msg", "sender": name, "text": thought, "meta": "мысли"})
                if mood != "idle":
                    emit({"event": "mood", "mood": mood})
                elif random.random() < 0.4:
                    emit({"event": "mood", "mood": "smug"})
                if self.voice_enabled:
                    self._say(thought, interrupt=True)
            except Exception:
                pass

    def _is_privacy_blocked(self, window_title):
        blocklist = self.config.get("screen_vision", {}).get("privacy_blocklist", [])
        low = (window_title or "").lower()
        return any(str(w).lower() in low for w in blocklist if w)

    def _record_screen_timeline(self, active_win, note=""):
        """Запоминает краткую отметку экрана в кольцевом буфере (Visual Timeline, без записи на диск)."""
        aw = str(active_win or "").strip()[:80]
        sn = re.sub(r"\s+", " ", str(note or "").strip())[:140]
        if not aw and not sn:
            return
        if aw.startswith("[скрыто"):
            return
        if self._screen_timeline:
            _, prev_aw, prev_sn = self._screen_timeline[-1]
            if prev_aw == aw and (not sn or prev_sn == sn):
                return
        self._screen_timeline.append((time.time(), aw, sn))

    def _get_recent_screen_timeline(self, max_age_sec=600.0, limit=8):
        """Возвращает недавние события экрана за последние max_age_sec секунд."""
        now_ts = time.time()
        items = []
        for ts, aw, sn in list(self._screen_timeline):
            if (now_ts - ts) > max_age_sec:
                continue
            hhmm = datetime.fromtimestamp(ts).strftime("%H:%M")
            if aw and sn:
                items.append(f"[{hhmm}] {aw}: {sn}")
            elif aw:
                items.append(f"[{hhmm}] {aw}")
            elif sn:
                items.append(f"[{hhmm}] {sn}")
        return items[-limit:]

    def _maybe_proactive_hint(self, note, active_win=""):
        """Редкая умная проактивность: мягко предлагает помощь только при явной ошибке на экране (без спама и не в играх)."""
        if not self.thoughts_enabled or self.busy or is_speaking() or self.rec_proc is not None or self.watch_enabled or self.dnd_mode:
            return
        if self._cached_game or self.fear_level >= 0.25 or self._is_music_playing() or self._is_call_active():
            return
        now_ts = time.time()
        if (now_ts - self._last_proactive_ts) < 300.0:
            return
        low = str(note or "").lower()
        err_markers = ("traceback", "syntaxerror", "segfault", "ошибка", "error:", "exception", "не найден", "failed", "crash")
        if not any(m in low for m in err_markers):
            return
        sig = f"{str(active_win)[:40]}|{low[:80]}"
        if sig == self._last_proactive_sig:
            return
        self._last_proactive_ts = now_ts
        self._last_proactive_sig = sig
        name = self.memory.get("assistant_name", "Мирель")
        hint = "Вижу какую-то ошибку на экране — если хочешь, скажи «что за ошибка», и я помогу разобраться!"
        emit({"event": "mood", "mood": "surprised"})
        emit({"event": "msg", "sender": name, "text": hint, "meta": "подсказка"})
        if self.voice_enabled:
            self._say(hint, interrupt=False, mood="surprised")

    def screen_vision_loop(self):
        """Всегда активное зрение: захват всего стола/монитора с хэш-дедупликацией, сжатием и контекстом Niri."""
        from adapters.screen import _log_screen, capture_screen_detailed, get_niri_session_context
        from brain import get_api_key

        sv_cfg = self.config.get("screen_vision", {})
        interval = max(4.0, float(sv_cfg.get("interval_sec", 12)))
        monitor = str(sv_cfg.get("monitor", "all") or "all")
        scale = float(sv_cfg.get("scale", 0.75) or 0.75)
        jpeg_q = int(sv_cfg.get("jpeg_quality", 75) or 75)
        dedup_hash = bool(sv_cfg.get("dedup_by_hash", True))
        analyze_bg = bool(sv_cfg.get("analyze_in_background", True))
        blocklist = sv_cfg.get("privacy_blocklist", [])

        while True:
            if self.screen_vision_enabled and not self.vision_paused:
                session_ctx = get_niri_session_context(privacy_blocklist=blocklist)
                if session_ctx.get("privacy_blocked"):
                    self._last_active_window = "[скрыто: приватное окно]"
                    self._last_open_windows = []
                    self._last_screen_note = ""
                    self._last_frame_hash = ""
                    _log_screen("skip reason=privacy_blocklist")
                else:
                    prev_active = self._last_active_window
                    active_now = str(session_ctx.get("active_window") or "").strip()
                    active_changed = bool(active_now and active_now != prev_active)
                    if active_now:
                        self._last_active_window = active_now
                        self._record_screen_timeline(active_now, "")
                    self._last_open_windows = session_ctx.get("open_windows") or []
                    tmp_path = Path(tempfile.gettempdir()) / "mirel_live_frame.jpg"
                    cap = capture_screen_detailed(
                        tmp_path,
                        monitor=monitor,
                        scale=scale,
                        jpeg_quality=jpeg_q,
                        focused_output=session_ctx.get("focused_output", ""),
                    )
                    if cap.get("ok"):
                        fhash = cap.get("hash", "")
                        hash_changed = bool(fhash and fhash != self._last_frame_hash)
                        if dedup_hash and not active_changed and not hash_changed:
                            _log_screen(
                                f"skip reason=static_screen source={cap['source']} size={cap['size_bytes']}B "
                                f"hash={fhash} active={active_now!r}"
                            )
                        else:
                            self._last_frame_hash = fhash
                            self._last_frame_path = tmp_path
                            _log_screen(
                                f"capture source={cap['source']} size={cap['size_bytes']}B "
                                f"hash={fhash} active_changed={active_changed} hash_changed={hash_changed} "
                                f"active={self._last_active_window!r} open_windows={self._last_open_windows[:6]}"
                            )
                            running_game = self._cached_game or detect_running_game(self.config)
                            if not analyze_bg:
                                _log_screen("skip reason=analyze_in_background_false")
                            elif self.busy:
                                _log_screen("skip reason=worker_busy")
                            elif running_game:
                                _log_screen(f"skip source=ollama reason=game_running game={running_game!r}")
                            else:
                                t_bg = time.perf_counter()
                                try:
                                    note, src = ask_api_vision(
                                        "Опиши кратко (1–2 предложения) весь рабочий стол и конкретные открытые программы/вкладки, которые видишь на экране.",
                                        tmp_path,
                                        self.config,
                                        memory=self.memory,
                                        session_ctx=session_ctx,
                                        capture_info=cap,
                                        allow_local=True,
                                    )
                                    bg_ms = int((time.perf_counter() - t_bg) * 1000)
                                    _log_screen(f"bg_vision source={src!r} elapsed_ms={bg_ms} active={self._last_active_window!r}")
                                    if src != "none" and note:
                                        self._last_screen_note = note
                                        self._record_screen_timeline(self._last_active_window, note)
                                        self._maybe_proactive_hint(note, self._last_active_window)
                                except Exception as exc:
                                    bg_ms = int((time.perf_counter() - t_bg) * 1000)
                                    _log_screen(f"error source=bg_vision elapsed_ms={bg_ms} reason={exc}")
                    else:
                        _log_screen(
                            f"skip reason=capture_failed source={cap.get('source')} error={cap.get('error')!r} "
                            f"fallback_active={self._last_active_window!r}"
                        )
            threading.Event().wait(interval)

    def _on_desktop_notification(self, app_name, summary, body):
        """Мягко озвучивает входящее уведомление (Telegram/Discord/система), если не идёт фокус или игра-хоррор."""
        import time as _t
        if not self.notify_voice_enabled or self.dnd_mode or self.busy or is_speaking() or self._is_call_active():
            return
        if self.fear_level >= 0.25 or _t.time() < getattr(self, "focus_until", 0.0):
            return
        name = self.memory.get("assistant_name", "Мирель")
        short_app = app_name.split(".")[-1] if "." in app_name else app_name
        detail = f"{summary}: {body}" if (summary and body and body != summary) else (summary or body)
        detail = detail.replace("\n", " ").strip()[:110]
        msg = f"Уведомление ({short_app}): {detail}"
        emit({"event": "msg", "sender": name, "text": msg, "meta": "уведомление"})
        if self.voice_enabled:
            self._say(f"Пришло сообщение из {short_app}: {detail[:80]}", interrupt=False)

    def game_commentator_loop(self):
        """Режим игрового комментатора: в запущенной игре раз в ~90с коротко поддерживает по экрану (без просадок FPS)."""
        import time as _t
        last_comment_ts = 0.0
        while True:
            threading.Event().wait(30.0)
            try:
                if not self.thoughts_enabled or not self._cached_game or not self.screen_vision_enabled or self.vision_paused:
                    continue
                if self.busy or is_speaking() or self.fear_level >= 0.25:
                    continue
                now_ts = _t.time()
                if (now_ts - last_comment_ts) < 90.0:
                    continue
                if not self._last_screen_note:
                    continue
                last_comment_ts = now_ts
                name = self.memory.get("assistant_name", "Мирель")
                prompt = (
                    f"Мы сейчас играем в {self._cached_game}. На экране: {self._last_screen_note}. "
                    "Скажи одну короткую (5–12 слов), живую поддерживающую реплику подруги-комментатора без эмодзи."
                )
                reply, src = ask_hybrid([{"role": "user", "content": prompt}], self.config)
                if src != "none" and reply:
                    clean = extract_and_run_action(reply, self.memory)
                    emit({"event": "msg", "sender": name, "text": clean, "meta": f"игра · {self._cached_game}"})
                    if self.voice_enabled:
                        self._say(clean, interrupt=False)
            except Exception:
                pass

    def pc_health_loop(self):
        """Мягкий фоновый мониторинг температуры/ОЗУ/диска + одноразовая проверка обновлений пакетов за сессию."""
        import time as _t
        last_alert_ts = 0.0
        updates_checked = False
        while True:
            threading.Event().wait(35.0 if not updates_checked else 60.0)
            try:
                if not updates_checked and not self.busy and not is_speaking():
                    updates_checked = True
                    from system_control import check_system_updates
                    upd = check_system_updates()
                    if upd.get("ok") and upd.get("count", 0) >= 8:
                        name = self.memory.get("assistant_name", "Мирель")
                        emit({"event": "msg", "sender": name, "text": upd["text"], "meta": "обновления"})
                        if self.voice_enabled:
                            self._say(upd["text"], interrupt=False)
                if (_t.time() - last_alert_ts) < 1800.0 or self.busy:
                    continue
                from system_control import get_pc_health_alert
                alert = get_pc_health_alert()
                if alert:
                    last_alert_ts = _t.time()
                    name = self.memory.get("assistant_name", "Мирель")
                    emit({"event": "msg", "sender": name, "text": alert, "meta": "система"})
                    if self.voice_enabled:
                        self._say(alert, interrupt=False)
            except Exception:
                pass

    def watch_loop(self):
        """Режим совместного просмотра: смотрит видео/демку, слушает звук и выдаёт живые 3D-эмоции."""
        while True:
            threading.Event().wait(14.0)
            if not self.watch_enabled or self.busy or self.rec_proc is not None:
                continue
            self.look_at_screen(
                "Мы вместе смотрим видео/экран. Поставь В САМОМ НАЧАЛЕ ОДИН тег эмоции под происходящее: "
                "[horror] (если страшно/скример/хоррор), [surprised] (ого/вау/неожиданно), [smug] (смешно/прикол/рофл), "
                "[shock] (шок/жесть), [sad] (грустно), [love] (милота/круто), [angry] (бесит/жесть). "
                "И скажи ОДНУ короткую (4–12 слов) живую реакцию подруги на то, что на экране и в звуке!",
                with_audio=True,
                audio_seconds=4,
                from_watch=True,
            )

    def send_mode(self):
        mode = self.config.get("mode", "auto")
        game = self._cached_game
        label = "API · игра" if (mode == "api" or (mode == "auto" and game)) else "Local"
        if label != self._last_mode_label:
            self._last_mode_label = label
            emit({"event": "mode", "label": label})

    def _ensure_geo_location(self):
        """Определяет город пользователя по IP при первом запуске (или если city='auto'), не перезатирая ручной выбор."""
        try:
            u = self.memory.setdefault("user", {})
            cur_city = str(u.get("city") or "").strip()
            if u.get("geo_detected") and cur_city and cur_city.lower() != "auto":
                return
            if cur_city and cur_city.lower() not in ("auto", "kyiv", ""):
                # Пользователь уже сам задал город (например, Slobozhanske) — сохраняем его выбор
                u["geo_detected"] = True
                save_memory(self.memory)
                return
            from adapters.web_tools import detect_geo_location
            geo = detect_geo_location()
            if geo.get("ok"):
                u["city"] = geo["city"]
                u["city_label"] = geo["city_label"]
                u["country"] = geo.get("country", "")
                u["lat"] = geo.get("lat")
                u["lon"] = geo.get("lon")
                u["timezone"] = geo.get("timezone", "")
                u["geo_detected"] = True
                save_memory(self.memory)
        except Exception:
            pass

    def _record_habit_tick(self, game=None, count_session=False):
        """Запоминает, в какие часы пользователь сидит за ПК и когда играет (Linux и Windows)."""
        habits = self.memory.setdefault("habits", {})
        active = habits.setdefault("active_hours", {})
        game_h = habits.setdefault("game_hours", {})
        hour_key = str(datetime.now().hour)

        if count_session:
            habits["sessions"] = int(habits.get("sessions", 0)) + 1

        active[hour_key] = int(active.get(hour_key, 0)) + 1
        if game:
            game_h[hour_key] = int(game_h.get(hour_key, 0)) + 1
            known_games = self.memory.setdefault("user", {}).setdefault("games", [])
            if game not in known_games:
                known_games.append(str(game))
        save_memory(self.memory)

    def _build_greeting(self):
        """Подбирает приветствие под время суток и привычки пользователя."""
        hour = datetime.now().hour
        habits = self.memory.get("habits", {})
        game_hours = habits.get("game_hours", {})
        usually_games_now = int(game_hours.get(str(hour), 0)) >= 2
        games = self.memory.get("user", {}).get("games", [])

        if 5 <= hour < 12:
            greet = "Доброе утро! Хорошо выспался?"
        elif 12 <= hour < 18:
            greet = "Привет! Как проходит день?"
        elif 18 <= hour < 23:
            greet = "Добрый вечер! Рада тебя видеть."
        else:
            greet = "Привет, полуночник! Поздновато сегодня, но я рядом."

        if usually_games_now and games:
            return f"{greet} Обычно в это время ты заходишь в игры — планируешь катку?"
        try:
            today_str = datetime.now().strftime("%Y-%m-%d")
            if habits.get("last_briefing_date") != today_str:
                habits["last_briefing_date"] = today_str
                save_memory(self.memory)
                from adapters.web_tools import get_weather_info
                u = self.memory.get("user", {})
                city = u.get("city") or "auto"
                w = get_weather_info(city, lat=u.get("lat"), lon=u.get("lon"))
                if w.get("ok"):
                    return f"{greet} {w['text']}"
        except Exception:
            pass
        return greet
        if usually_games_now:
            return f"{greet} Обычно в это время ты играешь — запускаем?"
        return f"{greet} Пиши текстом или жми микрофон."

    def _detect_track_mood(self, track_text):
        """Определяет настроение песни (грустная / злая / романтичная / дерзкая / весёлая) для Мирель и Kira."""
        t = (track_text or "").lower()
        if any(w in t for w in (
            "груст", "печал", "плач", "слез", "слёз", "боль", "тоск", "одино", "дожд", "умер", "потер",
            "sad", "cry", "tear", "alone", "lonely", "pain", "hurt", "broken", "rain", "miss", "dead", "depress", "slowed",
        )):
            return "sad"
        if any(w in t for w in (
            "злой", "злост", "гнев", "ненави", "кровь", "ярост", "войн", "метал", "фонк", "убей",
            "angry", "hate", "rage", "blood", "kill", "phonk", "metal", "hard", "war", "demon", "beast",
        )):
            return "angry"
        if any(w in t for w in (
            "любов", "люблю", "сердц", "нежно", "целуй", "обним", "милая", "мечт", "свидан",
            "love", "heart", "kiss", "baby", "sweet", "romantic", "forever", "darling", "dream",
        )):
            return "love"
        if any(w in t for w in (
            "хитр", "дерзк", "крут", "босс", "деньг", "королев", "флекс",
            "boss", "flex", "money", "bad", "savage", "king", "queen", "cool", "gang",
        )):
            return "smug"
        # Не будим локальную Ollama в фоне только ради названия трека (это нагружает CPU/GPU)
        return "idle"

    def mode_loop(self):
        import time
        from adapters.audio import _log_music
        last_music = None
        last_music_seen_ts = time.time()
        last_artist = None
        last_track = None
        last_game = None
        last_habit_ts = 0.0
        MUSIC_WORKER_TTL_SEC = 6.0
        while True:
            game = detect_running_game(self.config)
            self._cached_game = game
            self.send_mode()

            # Автозапоминание игр и авто-выгрузка VRAM Ollama при старте игры (Linux и Windows)
            if game and game != last_game:
                last_game = game
                try:
                    from brain import unload_ollama_models
                    threading.Thread(target=unload_ollama_models, args=(f"game:{game}",), daemon=True).start()
                except Exception:
                    pass
                known_games = self.memory.setdefault("user", {}).setdefault("games", [])
                if game not in known_games:
                    known_games.append(str(game))
                    save_memory(self.memory)

            # Обновляем привычки раз в 5 минут
            if time.time() - last_habit_ts >= 300.0:
                last_habit_ts = time.time()
                self._record_habit_tick(game=game)

            try:
                is_playing, beat_energy = self._get_music_beat_state()
            except Exception as exc:
                _log_music(f"worker mode_loop poll error -> reset idle: {exc}")
                is_playing, beat_energy = False, 0.0

            now_ts = time.time()
            if is_playing:
                last_music_seen_ts = now_ts
            elif last_music and (now_ts - last_music_seen_ts) > MUSIC_WORKER_TTL_SEC:
                beat_energy = 0.0

            if is_playing != last_music:
                prev_state = last_music
                last_music = is_playing
                if prev_state and not is_playing:
                    _log_music("worker transition playing -> paused/idle (music_active=False)")
                    last_track = None
                    emit({"event": "music", "playing": False, "music_active": False, "beat_energy": 0.0, "gaming_safe": bool(game)})
                    if not self.busy and not is_speaking():
                        emit({"event": "status", "text": "Готова", "kind": "idle"})
                elif is_playing:
                    _log_music(f"worker transition idle/paused -> playing (music_active=True beat={beat_energy})")
                    emit({"event": "music", "playing": True, "music_active": True, "beat_energy": beat_energy, "gaming_safe": bool(game)})
                else:
                    emit({"event": "music", "playing": False, "music_active": False, "beat_energy": 0.0, "gaming_safe": bool(game)})
            elif is_playing:
                emit({"event": "music", "playing": True, "music_active": True, "beat_energy": beat_energy, "gaming_safe": bool(game)})
            if is_playing:
                artist = current_artist()
                if artist and artist != last_artist:
                    last_artist = artist
                    known = self.memory.setdefault("user", {}).setdefault("music", [])
                    if artist not in known:
                        known.append(artist)
                        save_memory(self.memory)
                track_now = now_playing() or artist
                if track_now and track_now != last_track and "не играет" not in track_now.lower() and "не установлен" not in track_now.lower():
                    last_track = track_now
                    vibe = self._detect_track_mood(track_now)
                    if vibe in ("sad", "angry", "love", "smug"):
                        emit({"event": "mood", "mood": vibe})
                    else:
                        emit({"event": "music", "playing": True, "music_active": True, "beat_energy": beat_energy, "gaming_safe": bool(game)})
            threading.Event().wait(1.6 if is_playing else 3.2)

    def _on_timer_fired(self, label):
        msg = f"Напоминаю: {label}"
        emit({"event": "msg", "sender": self.memory.get("assistant_name", "Мирель"), "text": msg, "meta": "таймер"})
        if self.voice_enabled:
            self._say(msg, interrupt=False)
        else:
            play_sfx("timer")

    def _sync_music_groove_after_command(self, intent):
        """Сразу после музыкальной команды синхронизирует music_groove и пишет переход в mirel.log."""
        import time as _time
        from adapters.audio import _log_music, get_music_beat_state, reset_music_state
        if intent == "pause_music":
            _time.sleep(0.35)
            reset_music_state(reason="pause_command")
            emit({"event": "music", "playing": False, "music_active": False, "beat_energy": 0.0, "gaming_safe": bool(self._cached_game)})
            if not self.busy and not is_speaking():
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            _log_music(f"music_groove sync intent={intent} active=False beat_energy=0.0")
            return
        # Даём плееру 0.8 с (или 2.4 с при старте с нуля), чтобы MPRIS обновил статус Playing
        _time.sleep(0.8)
        playing, beat = get_music_beat_state(gaming_safe=bool(self._cached_game))
        if not playing and intent in ("play_music", "resume_music"):
            _time.sleep(1.8)
            playing, beat = get_music_beat_state(gaming_safe=bool(self._cached_game))
        emit({"event": "music", "playing": playing, "music_active": playing, "beat_energy": beat, "gaming_safe": bool(self._cached_game)})
        _log_music(f"music_groove sync intent={intent} active={playing} beat_energy={beat}")

    def _get_music_beat_state(self):
        gaming_safe = bool(self._cached_game)
        try:
            from adapters.audio import get_music_beat_state
            if sys.platform != "win32":
                return get_music_beat_state(gaming_safe=gaming_safe)
        except Exception:
            pass
        return (self._is_music_playing(), 0.35 if self._is_music_playing() else 0.0)

    def _is_music_playing(self):
        if sys.platform == "win32":
            try:
                ps = (
                    "Get-Process | Where-Object { $_.ProcessName -match 'Spotify|vlc|foobar2000' "
                    "-and $_.MainWindowTitle -match '-' } | Select-Object -First 1 -ExpandProperty MainWindowTitle"
                )
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                    check=False,
                )
                return res.returncode == 0 and bool(res.stdout.strip())
            except (OSError, subprocess.SubprocessError):
                return False
        try:
            res = subprocess.run(
                ["playerctl", "status"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            return res.returncode == 0 and "Playing" in res.stdout
        except (OSError, subprocess.SubprocessError):
            return False

    def handle_text(self, user_text, input_source="text"):
        import time
        from assistant import _log_cmd, _normalize_intent_clause, route_command_intent, play_music_query, media_action
        self._last_active_ts = time.time()
        stop_speaking()
        emit({"event": "status", "text": "Думаю…", "kind": "thinking"})
        cmd_lower = user_text.lower()
        norm_preview = _normalize_intent_clause(user_text)
        name = self.memory.get("assistant_name", "Мирель")
        _log_cmd("worker_entry", user_text, f"input={input_source} norm={norm_preview!r} voice={self.voice_enabled}")

        # Голосовая/текстовая команда завершения работы самой Мирель («мирель выйди», «отключись», «закройся»)
        if self._is_strict_quit_command(user_text):
            _log_cmd("worker_quit", user_text, f"input={input_source} -> quit")
            bye = "Хорошо, выключаюсь. Пока-пока!"
            emit({"event": "msg", "sender": name, "text": bye, "meta": "выход"})
            if self.voice_enabled and not self.dnd_mode:
                self._say(bye, blocking=True, interrupt=True)
            self.mic_stop()
            emit({"event": "quit"})
            return

        # Единый роутер интентов для голоса (Whisper) и текста ДО обращения в LLM
        routed_intent, routed_arg = route_command_intent(user_text)
        if routed_intent and routed_intent != "open_target":
            _log_cmd("intent_router", user_text, f"input={input_source} norm={norm_preview!r} matched={routed_intent} query={routed_arg!r}")
            reply = play_music_query(routed_arg, raw_text=user_text) if (routed_intent == "play_music" and routed_arg) else media_action(routed_intent, intent_label=routed_intent)
            threading.Thread(target=self._sync_music_groove_after_command, args=(routed_intent,), daemon=True).start()
            emit({"event": "msg", "sender": name, "text": reply, "meta": "музыка"})
            if self.voice_enabled:
                self._say(reply, interrupt=True)
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if cmd_lower in ("голос мирель", "голос миры", "профиль мирель", "переключись на мирель", "верни мирель", "смени модель на мирель"):
            set_active_voice_profile("mirel")
            self.memory["assistant_name"] = "Мирель"
            save_memory(self.memory)
            emit({"event": "ready", "name": "Мирель"})
            emit({"event": "set_model", "url": "../assets/mirel.vrm"})
            emit({"event": "msg", "sender": "Мирель", "text": "Вернулась в образ Мирель!"})
            if self.voice_enabled:
                self._say("Вернулась в образ Мирель!")
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if cmd_lower in ("голос кира", "голос kira", "профиль кира", "профиль kira", "переключись на киру", "включи киру", "смени модель на киру"):
            set_active_voice_profile("kira")
            self.memory["assistant_name"] = "Kira"
            save_memory(self.memory)
            emit({"event": "ready", "name": "Kira"})
            emit({"event": "set_model", "url": "../assets/models/Kira.vrm"})
            emit({"event": "msg", "sender": "Kira", "text": "Переключилась на образ и голос Kira!"})
            if self.voice_enabled:
                self._say("Переключилась на образ и голос Киры!")
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(p in cmd_lower for p in ("спрячься", "скройся", "скрой оверлей", "уйди с экрана")):
            self.notify_voice_enabled = False
            emit({"event": "overlay_visibility", "visible": False})
            msg = "Спряталась с экрана и приглушила уведомления. Скажи «покажись», чтобы вернуть меня!"
            emit({"event": "msg", "sender": name, "text": msg})
            if self.voice_enabled:
                self._say("Спряталась! Скажи покажись, когда буду нужна.")
            return

        if any(p in cmd_lower for p in ("покажись", "вернись на экран", "появись", "покажи оверлей")):
            self.notify_voice_enabled = True
            emit({"event": "overlay_visibility", "visible": True})
            msg = "Я снова здесь!"
            emit({"event": "msg", "sender": name, "text": msg})
            if self.voice_enabled:
                self._say(msg)
            return

        if cmd_lower.startswith("движок "):
            eng = cmd_lower.replace("движок ", "").strip()
            if eng in ("piper", "silero", "edge", "sapi"):
                from brain import save_config
                self.config.setdefault("audio", {})["primary_engine"] = eng
                save_config(self.config)
                msg = f"Основной движок голоса переключён на {eng}."
                emit({"event": "msg", "sender": name, "text": msg})
                if self.voice_enabled:
                    self._say(msg)
                else:
                    emit({"event": "status", "text": "Готова", "kind": "idle"})
                return

        if any(p in cmd_lower for p in ("мысли выкл", "выключи мысли", "не говори сама", "молчи сама")):
            self.thoughts_enabled = False
            emit({"event": "msg", "sender": name, "text": "Окей, отключила мысли вслух — буду ждать твоих сообщений."})
            if self.voice_enabled:
                self._say("Окей, отключила мысли вслух.")
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(p in cmd_lower for p in ("мысли вкл", "включи мысли", "говори сама")):
            self.thoughts_enabled = True
            emit({"event": "msg", "sender": name, "text": "Включила мысли вслух! Иногда буду болтать сама, как стримерша."})
            if self.voice_enabled:
                self._say("Включила мысли вслух! Иногда буду болтать сама.")
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(p in cmd_lower for p in ("выключи отклик", "без имени", "отвечай всегда")):
            self.wake_only = False
            emit({"event": "wake", "enabled": False})
            emit({"event": "msg", "sender": name, "text": "Окей, теперь отвечаю на все фразы без имени."})
            if self.voice_enabled:
                self._say("Окей, теперь отвечаю на все фразы без имени.")
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(p in cmd_lower for p in ("включи отклик", "режим отклика", "только по имени", "слушай имя")):
            self.wake_only = True
            emit({"event": "wake", "enabled": True})
            if not self.mic_active:
                self.mic_start()
            emit({"event": "msg", "sender": name, "text": "Включила отклик по имени и микрофон! Теперь зови «Мирель»."})
            if self.voice_enabled:
                self._say("Включила отклик по имени! Зови меня Мирель.")
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(p in cmd_lower for p in ("стоп управление", "стоп агент", "хватит кликать", "останови мышку")):
            self._cu_stop_event.set()
            msg = "Остановила управление мышкой и экраном."
            emit({"event": "msg", "sender": name, "text": msg})
            if self.voice_enabled:
                self._say(msg)
            return

        m_vclick = __import__("re").match(
            r"^(?:(дважды|двойным\s+кликом)\s+)?(?:(правой\s+кнопкой|пкм)\s+)?(?:кликни|нажми|ткни)\s+(?:(правой\s+кнопкой|пкм)\s+)?(?:на\s+кнопку|на\s+иконку|по\s+кнопке|на|по|в)\s+(.+)$",
            cmd_lower.strip(" .!?"),
        )
        if m_vclick:
            is_double = bool(m_vclick.group(1))
            is_right = bool(m_vclick.group(2) or m_vclick.group(3))
            target_raw = (m_vclick.group(4) or "").strip()
            _kb_keys = (
                "enter", "энтер", "пробел", "space", "esc", "escape", "tab", "таб",
                "shift", "ctrl", "alt", "win", "super", "backspace", "delete",
                "клавишу", "комбинацию",
            )
            if target_raw and not any(target_raw == k or target_raw.startswith(k + " ") for k in _kb_keys):
                emit({"event": "msg", "sender": name, "text": f"Ищу на экране «{target_raw}»…", "meta": "умный клик"})
                if self.voice_enabled and not self.dnd_mode:
                    self._say("Сейчас посмотрю и нажму!", interrupt=True)

                def _run_vclick():
                    from adapters.computer_use import vision_click_element
                    ok, res_msg = vision_click_element(
                        target_raw,
                        self.config,
                        memory=self.memory,
                        button="right" if is_right else "left",
                        double=is_double,
                    )
                    emit({"event": "msg", "sender": name, "text": res_msg, "meta": "умный клик"})
                    if self.voice_enabled and not self.dnd_mode:
                        self._say(res_msg, interrupt=False)

                threading.Thread(target=_run_vclick, daemon=True).start()
                return

        m_cu = __import__("re").match(r"^(?:сделай\s+на\s+экране|управляй\s+мышкой|покликай|выполни\s+на\s+экране)\s+(.+)$", cmd_lower.strip(" .!?"))
        if m_cu:
            goal = user_text.strip()
            self._cu_stop_event.clear()
            emit({"event": "msg", "sender": name, "text": f"Запускаю управление экраном: {goal}", "meta": "GUI-агент"})
            if self.voice_enabled:
                self._say("Смотрю на экран и пробую выполнить!", interrupt=True)

            def _run_cu():
                from adapters.computer_use import run_computer_use_task
                res_msg = run_computer_use_task(goal, self.config, self.memory, stop_event=self._cu_stop_event, max_steps=6)
                emit({"event": "msg", "sender": name, "text": res_msg, "meta": "GUI-агент"})
                if self.voice_enabled:
                    self._say(res_msg, interrupt=False)

            threading.Thread(target=_run_cu, daemon=True).start()
            return

        if any(p in cmd_lower for p in ("стоп диктовка", "выключи диктовку", "хватит диктовать")):
            self.dictation_mode = False
            msg = "Выключила режим диктовки."
            emit({"event": "msg", "sender": name, "text": msg})
            if self.voice_enabled:
                self._say(msg)
            return

        if any(p in cmd_lower for p in ("режим диктовки", "включи диктовку", "диктуй текст")):
            self.dictation_mode = True
            msg = "Включила режим диктовки! Всё, что ты скажешь, я буду печатать в активное окно. Скажи «стоп диктовка», чтобы выйти."
            emit({"event": "msg", "sender": name, "text": msg})
            if self.voice_enabled:
                self._say("Режим диктовки включён, говори!")
            return

        if self.dictation_mode:
            from system_control import type_text_input
            res = type_text_input(user_text + " ")
            emit({"event": "msg", "sender": name, "text": f"⌨ {user_text}", "meta": "диктовка"})
            emit({"event": "status", "text": "Диктую…", "kind": "listening"})
            return

        if any(p in cmd_lower for p in ("оцени экран", "поставь оценку", "на сколько из 10", "оцени это")):
            self.look_at_screen(
                "Посмотри на экран и в стиле забавной харизматичной стримерши (как Neuro-sama) "
                "поставь оценку от 1 до 10 тому, что видишь на экране, и скажи 1 короткую смешную/живую шутку!",
                with_audio=False,
            )
            return

        if any(p in cmd_lower for p in ("выключи микрофон", "отключи микрофон", "мут микрофона", "замуть микрофон", "не слушай меня")):
            self.set_mic_muted(True, reason="voice_or_text_cmd")
            msg = "Микрофон на паузе — не буду перебивать. Чтобы включить обратно, нажми Ctrl+Shift+M."
            emit({"event": "msg", "sender": name, "text": msg, "meta": "микрофон"})
            if self.voice_enabled and not self.dnd_mode:
                self._say(msg, interrupt=False)
            return

        if any(p in cmd_lower for p in ("включи микрофон", "размуть микрофон", "слушай меня")):
            self.set_mic_muted(False, reason="voice_or_text_cmd")
            msg = "Микрофон снова включён, я тебя слушаю!"
            emit({"event": "msg", "sender": name, "text": msg, "meta": "микрофон"})
            if self.voice_enabled and not self.dnd_mode:
                self._say(msg, interrupt=False)
            return

        if any(p in cmd_lower for p in ("хватит танцевать", "стоп танец", "останови танец", "перестань танцевать")):
            emit({"event": "body_pose", "pose": "stand"})
            msg = "Окей, закончила танцевать!"
            emit({"event": "msg", "sender": name, "text": msg, "meta": "поза"})
            if self.voice_enabled and not self.dnd_mode:
                self._say("Окей, отдыхаю!", interrupt=False)
            return

        if any(p in cmd_lower for p in ("станцуй", "потанцуй", "включи танец")) or cmd_lower.strip(" .!?") == "танец":
            emit({"event": "body_pose", "pose": "dance"})
            msg = "Погнали танцевать! Скажи «стоп танец», когда хватит."
            emit({"event": "msg", "sender": name, "text": msg, "meta": "поза"})
            if self.voice_enabled and not self.dnd_mode:
                self._say("Погнали!", interrupt=False, mood="happy")
            return

        if any(p in cmd_lower for p in ("сядь на окно", "сядь на край", "присядь", "посиди")) or cmd_lower.strip(" .!?") == "сядь":
            emit({"event": "body_pose", "pose": "sit"})
            msg = "Присела поудобнее! Если нужно, скажи «встань»."
            emit({"event": "msg", "sender": name, "text": msg, "meta": "поза"})
            if self.voice_enabled and not self.dnd_mode:
                self._say("Окей, присела!", interrupt=False)
            return

        if any(p in cmd_lower for p in ("встань обратно", "вставай")) or cmd_lower.strip(" .!?") == "встань":
            emit({"event": "body_pose", "pose": "stand"})
            msg = "Встала обратно!"
            emit({"event": "msg", "sender": name, "text": msg, "meta": "поза"})
            if self.voice_enabled and not self.dnd_mode:
                self._say("Встала!", interrupt=False)
            return

        if any(p in cmd_lower for p in ("нарисуй что-нибудь", "нарисуй картинку", "сделай рисунок")):
            from drawing_engine import generate_doodle
            art = generate_doodle(mood="happy", max_items=int(self.config.get("doodle", {}).get("max_gallery_items", 12) or 12))
            emit({"event": "show_art", "item": art})
            msg = f"Готово! Нарисовала «{art['title']}»."
            emit({"event": "msg", "sender": name, "text": msg, "meta": "рисунок"})
            if self.voice_enabled and not self.dnd_mode:
                self._say(msg, interrupt=False, mood="happy")
            return

        if any(p in cmd_lower for p in ("выключи уведомления", "тише уведомления", "не читай уведомления")):
            self.notify_voice_enabled = False
            msg = "Окей, больше не буду озвучивать входящие уведомления."
            emit({"event": "msg", "sender": name, "text": msg})
            if self.voice_enabled:
                self._say(msg)
            return

        if any(p in cmd_lower for p in ("включи уведомления", "читай уведомления", "озвучивай уведомления")):
            self.notify_voice_enabled = True
            msg = "Включила озвучку уведомлений из Telegram, Discord и системы!"
            emit({"event": "msg", "sender": name, "text": msg})
            if self.voice_enabled:
                self._say(msg)
            return

        if any(p in cmd_lower for p in (
            "хватит смотреть", "выключи стрим", "стоп стрим", "не смотри демку",
            "стоп просмотр", "хватит комментировать", "выключи совместный просмотр",
        )):
            self.watch_enabled = False
            emit({"event": "watch", "enabled": False})
            emit({"event": "msg", "sender": name, "text": "Окей, больше не комментирую просмотр."})
            if self.voice_enabled:
                self._say("Окей, больше не комментирую.")
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(p in cmd_lower for p in (
            "смотри всегда", "включи стрим", "режим стрима", "следи за демкой",
            "смотри со мной", "смотрим вместе", "давай посмотрим вместе",
            "комментируй видео", "смотрим видео",
        )):
            self.watch_enabled = True
            emit({"event": "watch", "enabled": True})
            emit({"event": "msg", "sender": name, "text": "Ура, смотрим вместе! Буду реагировать и комментировать."})
            if self.voice_enabled:
                self._say("Ура, смотрим вместе! Включай видео, я буду реагировать!")
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(p in cmd_lower for p in (
            "переведи буфер", "переведи что я скопировал", "переведи, что я скопировал", "переведи скопированное",
            "объясни ошибку из буфера", "объясни буфер", "что в буфере", "прочитай буфер", "прочитай что я скопировал",
        )):
            from system_control import read_clipboard_raw
            clip_txt = read_clipboard_raw()
            if not clip_txt:
                msg = "Буфер обмена сейчас пуст."
                emit({"event": "msg", "sender": name, "text": msg, "meta": "буфер"})
                if self.voice_enabled and not self.dnd_mode:
                    self._say(msg, interrupt=True)
                return
            is_translate = "перевед" in cmd_lower
            is_explain = "ошибк" in cmd_lower or "объясн" in cmd_lower
            if is_translate:
                c_prompt = f"Переведи на естественный русский язык этот текст из буфера обмена (кратко и точно):\n{clip_txt[:1500]}"
            elif is_explain:
                c_prompt = f"Коротко (1–3 предложения) объясни суть этого текста/ошибки из буфера обмена и как починить:\n{clip_txt[:1500]}"
            else:
                c_prompt = f"Коротко перескажи или прочитай суть того, что скопировано в буфер обмена:\n{clip_txt[:1500]}"
            rep, src = ask_hybrid([{"role": "system", "content": build_system_prompt(self.memory)}, {"role": "user", "content": c_prompt}], self.config)
            if src == "none" or not rep:
                rep = f"В буфере сейчас: {clip_txt[:180]}"
            emit({"event": "msg", "sender": name, "text": rep, "meta": "буфер"})
            if self.voice_enabled and not self.dnd_mode:
                self._say(rep, interrupt=True)
            return

        if any(p in cmd_lower for p in ("сколько до нового года", "когда новый год", "новогодний режим", "включи снег", "новогодний снег")):
            now_dt = datetime.now()
            target_year = now_dt.year + 1 if (now_dt.month == 12 or (now_dt.month > 1)) else now_dt.year
            ny_dt = datetime(target_year, 1, 1, 0, 0, 0)
            diff = ny_dt - now_dt
            total_sec = max(0, int(diff.total_seconds()))
            days, rem_s = divmod(total_sec, 86400)
            hours, rem_s = divmod(rem_s, 3600)
            mins = rem_s // 60
            ny_cfg = self.config.get("new_year", {})
            emit({"event": "new_year", "snow": True, "fireworks": False, "flakes": int(ny_cfg.get("snow_flakes", 26) or 26)})
            if days == 0 and hours == 0 and mins == 0:
                msg = f"С Новым {target_year} годом! Салют и снег уже включены!"
            else:
                msg = f"До {target_year} года осталось {days} дн. {hours} ч. {mins} мин.! Включила новогодний снег на оверлее."
            emit({"event": "mood", "mood": "happy"})
            emit({"event": "msg", "sender": name, "text": msg, "meta": "новый год"})
            if self.voice_enabled and not self.dnd_mode:
                self._say(msg, interrupt=True, mood="happy")
            return

        if any(p in cmd_lower for p in ("выключи снег", "убери снег", "стоп снег")):
            emit({"event": "new_year", "snow": False, "fireworks": False})
            msg = "Убрала снег с экрана."
            emit({"event": "msg", "sender": name, "text": msg, "meta": "новый год"})
            if self.voice_enabled and not self.dnd_mode:
                self._say(msg, interrupt=True)
            return

        if any(
            p in cmd_lower
            for p in (
                "послушай звук", "послушай демку", "посмотри и послушай",
                "послушай экран", "слушай экран", "слышишь экран", "слышишь звук",
                "послушай видео", "что говорят", "что слышно", "что там говорят",
            )
        ):
            self.look_at_screen(
                f"Пользователь спросил: «{user_text}». Посмотри весь экран и учти услышанный системный звук компьютера, ответь коротко и честно.",
                with_audio=True,
            )
            return

        if any(
            p in cmd_lower
            for p in (
                "переведи экран", "переведи что на экране", "переведи, что на экране",
                "переведи с экрана", "что там написано на английском",
            )
        ):
            self.look_at_screen(
                "Переведи на естественный русский язык весь важный иностранный/английский текст, который видишь сейчас на экране "
                "(меню, субтитры, ошибки, сообщения или интерфейс игры) — кратко и понятно.",
                with_audio=False,
            )
            return

        if any(
            p in cmd_lower
            for p in (
                "что за ошибка на экране", "посмотри ошибку", "проверь ошибку на экране",
                "помоги с ошибкой", "ошибка на экране", "ошибка на линуксе",
                "найди ошибку в вики", "разбери ошибку", "почини ошибку на экране",
            )
        ):
            self.diagnose_screen_error(user_text)
            return

        if any(
            p in cmd_lower
            for p in (
                "посмотри экран", "посмотри весь экран", "глянь экран", "глянь на экран",
                "что на экране", "что на мониторе", "посмотри демку", "что у меня на экране",
                "ты видишь экран", "видишь экран", "видишь мой экран", "видишь все", "видишь всё",
                "что у меня открыто", "какие окна открыты",
                "ты себя видишь", "видишь себя", "что на рабочем столе", "опиши экран",
                "видишь что открыто", "видишь ли ты экран",
            )
        ):
            self.look_at_screen(
                f"Пользователь спросил: «{user_text}». Посмотри на весь рабочий стол на скриншоте "
                "(если видно твоё окно — так и скажи, а также опиши остальные открытые окна/фон) и ответь коротко и честно.",
                with_audio=False,
            )
            return

        # Голосовые/текстовые команды моста Minecraft (без падений при недоступности сервера)
        if any(p in cmd_lower for p in ("зайди в майн", "пошли в майн", "подключись в майн", "запусти майн бота")):
            import re as _re_mc
            from adapters.minecraft_bridge import connect as mc_connect
            m = _re_mc.search(r"([a-zA-Z0-9\.\-]+):(\d{2,5})", user_text)
            reply = mc_connect(host=m.group(1), port=int(m.group(2))) if m else mc_connect()
            emit({"event": "msg", "sender": name, "text": reply, "meta": "Minecraft"})
            if self.voice_enabled:
                self._say(reply)
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if cmd_lower in ("выйди из майна", "выйти из майна", "стоп майн", "отключись от майна"):
            from adapters.minecraft_bridge import disconnect as mc_disconnect
            reply = mc_disconnect()
            emit({"event": "msg", "sender": name, "text": reply, "meta": "Minecraft"})
            if self.voice_enabled:
                self._say(reply)
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        mc_cmd_map = {
            "follow_me": ("иди за мной", "ко мне в майне", "follow_me", "следовать за мной"),
            "guard_area": ("охраняй", "охраняй территорию", "guard_area", "стой на охране"),
            "drop_items": ("скинь вещи", "выброси вещи", "дропни вещи", "drop_items"),
            "build_house": ("построй дом", "строй дом", "помоги построить дом", "строим дом"),
            "gather_wood": ("наруби дерева", "добудь дерево", "надо дерева в майне"),
            "set_home": ("запомни дом в майне", "дом тут", "запомни базу в майне"),
            "go_home": ("иди домой в майне", "домой в майне", "вернись домой в майне"),
            "deposit_chest": ("сложи вещи в сундук", "положи в сундук", "ресурсы в сундук"),
            "status": ("статус майна", "статус майнкрафта", "статус в майне", "mc status"),
        }
        for mc_act, phrases in mc_cmd_map.items():
            if any(p in cmd_lower for p in phrases):
                from adapters.minecraft_bridge import send_command as mc_send
                reply = mc_send(mc_act)
                emit({"event": "msg", "sender": name, "text": reply, "meta": "Minecraft"})
                if self.voice_enabled:
                    self._say(reply)
                else:
                    emit({"event": "status", "text": "Готова", "kind": "idle"})
                return

        if any(p in cmd_lower for p in ("режим наблюдателя", "майн observer")):
            from adapters.minecraft_bridge import set_mode as mc_mode
            reply = mc_mode("observer")
            emit({"event": "msg", "sender": name, "text": reply, "meta": "Minecraft"})
            if self.voice_enabled:
                self._say(reply)
            return

        if any(p in cmd_lower for p in ("режим компаньона", "майн companion")):
            from adapters.minecraft_bridge import set_mode as mc_mode
            reply = mc_mode("companion_bot")
            emit({"event": "msg", "sender": name, "text": reply, "meta": "Minecraft"})
            if self.voice_enabled:
                self._say(reply)
            return

        # Фокус-режим Pomodoro («засеки фокус на 25 минут» / «помодоро» / «стоп фокус»)
        import re as _re_foc
        if any(p in cmd_lower for p in ("стоп фокус", "выключи фокус", "отмени фокус")):
            self.focus_until = 0.0
            emit({"event": "signboard", "visible": False, "text": ""})
            msg = "Остановила фокус-режим."
            emit({"event": "msg", "sender": name, "text": msg})
            if self.voice_enabled:
                self._say(msg)
            return
        m_foc = _re_foc.match(r"^(?:засеки\s+|включи\s+)?(?:фокус|помодоро|pomodoro)(?:\s+на\s+(\d{1,3})\s*(?:м|мин|минут\w*)?)?$", cmd_lower.strip(" .!?"))
        if m_foc:
            mins = max(1, min(120, int(m_foc.group(1) or 25)))
            self.focus_until = __import__("time").time() + mins * 60
            emit({"event": "signboard", "visible": True, "text": f"🍅 Фокус-режим: {mins} мин. Кодим/учимся вместе!", "auto_hide_sec": mins * 60})
            self._schedule_relative_reminder(mins * 60, f"Время фокуса ({mins} мин) вышло! Пора размяться и попить воды.")
            msg = f"Включила фокус-режим на {mins} минут — буду тихо сидеть рядом и напомню о перерыве!"
            emit({"event": "msg", "sender": name, "text": msg, "meta": "фокус"})
            if self.voice_enabled:
                self._say(msg)
            return

        # Голосовая мини-игра «Слова»
        if any(p in cmd_lower for p in ("поиграем в слова", "сыграем в слова", "игра в слова")):
            self.word_game_active = True
            self.word_game_last_char = "ь"
            start_word = "Космос"
            self.word_game_last_char = "с"
            msg = f"Давай в слова! Я начинаю: {start_word} — тебе на «С». (Чтобы закончить, скажи «стоп слова».)"
            emit({"event": "msg", "sender": name, "text": msg, "meta": "игра"})
            if self.voice_enabled:
                self._say(msg)
            return
        if self.word_game_active:
            if any(p in cmd_lower for p in ("стоп слова", "хватит слов", "выход из игры", "закончим слова")):
                self.word_game_active = False
                msg = "Хорошо поиграли! Если захочешь ещё — зови."
                emit({"event": "msg", "sender": name, "text": msg})
                if self.voice_enabled:
                    self._say(msg)
                return
            w = _re_foc.sub(r"[^а-яё]", "", cmd_lower.strip())
            if w and len(w) >= 2:
                if not w.startswith(self.word_game_last_char):
                    msg = f"Эй, нужно слово на букву «{self.word_game_last_char.upper()}»!"
                else:
                    last = w[-1] if w[-1] not in ("ь", "ъ", "ы", "й") else (w[-2] if len(w) >= 2 else "а")
                    bank = {
                        "а": "Апельсин", "б": "Береза", "в": "Ветер", "г": "Галактика", "д": "Дракон",
                        "е": "Единорог", "ж": "Жасмин", "з": "Звезда", "и": "Изумруд", "к": "Комета",
                        "л": "Лампа", "м": "Магия", "н": "Небо", "о": "Облако", "п": "Пиксель",
                        "р": "Радуга", "с": "Снежинка", "т": "Телескоп", "у": "Улыбка", "ф": "Фонарь",
                        "х": "Холод", "ц": "Цветок", "ч": "Чашка", "ш": "Шоколад", "э": "Эхо", "ю": "Юпитер", "я": "Яблоко",
                    }
                    bot_w = bank.get(last, "Астра")
                    nxt = bot_w.lower()[-1]
                    if nxt in ("ь", "ъ", "ы", "й"):
                        nxt = bot_w.lower()[-2]
                    self.word_game_last_char = nxt
                    msg = f"{bot_w}! Тебе на «{nxt.upper()}»."
                emit({"event": "msg", "sender": name, "text": msg, "meta": "игра"})
                if self.voice_enabled:
                    self._say(msg)
                return

        # Проверяем подтверждение/отмену ожидающего деструктивного действия или установки пакета ДО разбора новых команд
        try:
            from system_control import consume_pending_destructive, reboot_system, run_extended_action, shutdown_system
            from assistant import install_app, power_action
            pending = consume_pending_destructive(user_text)
            if pending is not None:
                if pending.get("cancelled"):
                    msg = "Хорошо, отменила действие."
                elif pending["type"] == "install_app":
                    msg = install_app(pending["value"], confirmed=True)
                elif pending["type"] == "reboot_system":
                    msg = reboot_system()
                elif pending["type"] == "shutdown_system":
                    msg = shutdown_system()
                elif pending["type"] == "power":
                    msg = power_action(pending["value"])
                else:
                    msg = run_extended_action(pending["type"], pending["value"]) or "Выполнила."
                emit({"event": "msg", "sender": name, "text": msg})
                if self.voice_enabled:
                    self._say(msg)
                else:
                    emit({"event": "status", "text": "Готова", "kind": "idle"})
                return
        except Exception as exc:
            print(f"[sys] pending confirm error: {exc}", file=sys.stderr, flush=True)

        local_reply, should_exit = handle_local_command(user_text, self.memory, self.config, input_source=input_source)

        if local_reply is not None:
            from assistant import _log_cmd, parse_music_intent
            _log_cmd("worker_local", user_text, f"input={input_source} reply={local_reply!r}")
            m_int, _ = parse_music_intent(user_text)
            if m_int:
                threading.Thread(target=self._sync_music_groove_after_command, args=(m_int,), daemon=True).start()
            emit({"event": "msg", "sender": self.memory["assistant_name"], "text": local_reply})
            if self.voice_enabled:
                short = "Вот список команд." if cmd_lower in ("помощь", "help") else local_reply
                self._say(short, blocking=should_exit, interrupt=True)
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            if should_exit:
                emit({"event": "quit"})
            return

        from assistant import _log_cmd
        _log_cmd("worker_to_llm", user_text, f"input={input_source} no local/music intent matched")

        from adapters.memory_rag import get_recent_diary_entries, retrieve_relevant_memory
        rel_memories = retrieve_relevant_memory(user_text, self.memory, limit=4)
        diary_entries = get_recent_diary_entries(limit=2)

        sys_prompt = build_system_prompt(
            self.memory,
            active_window=(None if self.vision_paused else self._last_active_window),
            screen_note=(None if self.vision_paused else self._last_screen_note),
            open_windows=(None if self.vision_paused else self._last_open_windows),
            relevant_memories=rel_memories,
            diary_entries=diary_entries,
            screen_timeline=(None if self.vision_paused else self._get_recent_screen_timeline()),
        )
        if self.mc_summary:
            sys_prompt += f"\n[Статус игры: {self.mc_summary}]"
        if self.fear_level >= 0.25:
            sys_prompt += (
                f"\n[ХОРРОР-РЕЖИМ АКТИВЕН: fear_level={self.fear_level:.2f}, trigger={self.fear_trigger}, "
                f"detail={self.fear_detail or 'опасность рядом'}]\n"
                "Мы вдвоём в хоррор-моде Minecraft! Отвечай ОЧЕНЬ коротко (1–6 слов), напряжённо и по-живому: "
                "например «стой, там кто-то есть», «я не смотрю», «бежим!», «тише…». Без длинных монологов."
            )

        # Автоматический живой веб-поиск для актуальных/фактических вопросов (новости, патчи, цены, даты)
        _web_q_low = user_text.lower()
        if any(w in _web_q_low for w in (
            "новости", "последний патч", "свежий патч", "курс ", "сколько стоит",
            "когда вышел", "когда выйдет", "что нового", "кто победил", "актуальн",
            "в 2025", "в 2026", "в 2027", "поищи в сети", "узнай в интернете",
        )):
            try:
                from adapters.web_tools import search_web_facts
                wf = search_web_facts(user_text)
                if wf.get("ok") and wf.get("text"):
                    sys_prompt += f"\n[Актуальные факты из сети (используй в ответе, не выдумывай): {wf['text']}]"
            except Exception:
                pass

        messages = [{
            "role": "system",
            "content": sys_prompt,
        }]
        messages.extend(self.history[-10:])
        messages.append({"role": "user", "content": user_text})

        # Ускоренный «живой» ответ: стримим из Ollama завершёнными фразами в очередь без обрыва речи!
        import re as _re
        raw_reply = ""
        source = "none"
        streamed_sentences = 0
        mode = self.config.get("mode", "auto")
        use_stream = (mode == "local") or (mode == "auto" and not self._cached_game)
        pending_speech = ""
        llm_t0 = __import__("time").perf_counter()

        if use_stream:
            try:
                from brain import ask_ollama_stream
                buf = ""
                for tok in ask_ollama_stream(messages, self.config):
                    buf += tok
                    pending_speech += tok
                    if not self.voice_enabled or "```" in buf:
                        continue
                    # Озвучиваем завершённые предложения (или длинные части по запятой/тире >= 90 симв.) для плавной речи
                    while True:
                        m_sent = _re.match(r"^(.*?[.!?…]+(?:\s+|$))(.*)$", pending_speech, _re.S)
                        if not m_sent and len(pending_speech) >= 95:
                            m_sent = _re.match(r"^(.{45,110}?[,;:\u2014\-]+(?:\s+|$))(.*)$", pending_speech, _re.S)
                        if not m_sent:
                            break
                        cand = m_sent.group(1).strip()
                        rest = m_sent.group(2)
                        # Ждём хотя бы 12 символов и полноценное слово (чтобы не говорить "...п." или "1.")
                        if len(cand) < 12 or _re.search(r"\b(?:т\.д|т\.п|др|пр|см|стр|\d+)\.$", cand, _re.I):
                            break
                        # Если тег эмоции [blush] только в начале и ещё не закрыт ']' — подождём
                        if "[" in cand and "]" not in cand:
                            break
                        sent_clean = extract_and_run_action(cand, self.memory, user_text=user_text, execute_actions=False)
                        if sent_clean:
                            if streamed_sentences == 0:
                                first_mood = detect_mood(user_text, cand)
                                if first_mood != "idle":
                                    emit({"event": "mood", "mood": first_mood})
                            self._say(sent_clean, interrupt=(streamed_sentences == 0))
                            streamed_sentences += 1
                        pending_speech = rest
                raw_reply = buf.strip()
                source = "local"
            except Exception as exc:
                from brain import _log_brain
                _log_brain(f"ollama_stream_fallback err={type(exc).__name__}: {exc}")
                raw_reply = ""
                source = "none"

        if not raw_reply:
            raw_reply, source = ask_hybrid(messages, self.config)
            streamed_sentences = 0
            pending_speech = ""
            if source == "none":
                _log_cmd("worker_llm_fail", user_text, f"input={input_source} reason=llm_unavailable reply={raw_reply[:100]!r}")

        llm_ms = (__import__("time").perf_counter() - llm_t0) * 1000.0
        if llm_ms > 200.0:
            print(f"[perf] llm ({source}) took {llm_ms:.0f}ms", file=sys.stderr, flush=True)

        mood = detect_mood(user_text, raw_reply)
        reply = extract_and_run_action(raw_reply, self.memory, user_text=user_text)

        if source != "none":
            self.history.append({"role": "user", "content": user_text})
            self.history.append({"role": "assistant", "content": reply})
            self._save_history()
            if len(self.history) % 10 == 0:
                from adapters.memory_rag import maybe_summarize_facts, save_daily_diary_entry
                threading.Thread(
                    target=maybe_summarize_facts,
                    args=(list(self.history), self.memory, self.config, save_memory),
                    daemon=True,
                ).start()
                try:
                    last_u = next((m.get("content", "") for m in reversed(self.history) if m.get("role") == "user"), "")
                    g_part = f"Играли/запускали: {self._cached_game}. " if self._cached_game else ""
                    if last_u:
                        save_daily_diary_entry(f"{g_part}Обсуждали: {last_u[:90]}")
                except Exception:
                    pass

        meta = source if source != "none" else None
        emit({"event": "msg", "sender": name, "text": reply, "meta": meta})
        if mood != "idle":
            emit({"event": "mood", "mood": mood})

        if self.voice_enabled:
            if streamed_sentences > 0:
                if reply.startswith(("Не ", "Ошибка", "Отклонено", "Запуск отклонён", "Нашла несколько", "Подтверди", "Это деструктивное")):
                    self._say(reply, interrupt=False, mood=mood)
                else:
                    tail = extract_and_run_action(pending_speech, self.memory, user_text=user_text, execute_actions=False)
                    if tail:
                        self._say(tail, interrupt=False, mood=mood)
            else:
                self._say(reply, interrupt=True, mood=mood)
        else:
            emit({"event": "status", "text": "Готова", "kind": "idle"})

    def diagnose_screen_error(self, user_text=""):
        """Читает ошибку Linux прямо со свежего скриншота всего экрана и ищет решение в Arch Wiki."""
        self.busy = True
        stop_speaking()
        from adapters.arch_wiki import diagnose_error_with_wiki
        from adapters.screen import _log_screen, capture_screen_detailed, get_niri_session_context

        sv_cfg = self.config.get("screen_vision", {})
        blocklist = sv_cfg.get("privacy_blocklist", [])
        session_ctx = get_niri_session_context(privacy_blocklist=blocklist)
        if session_ctx.get("privacy_blocked"):
            msg = "Сейчас открыто приватное окно из блок-листа — не могу прочитать экран."
            emit({"event": "msg", "sender": self.memory["assistant_name"], "text": msg})
            if self.voice_enabled:
                self._say(msg, interrupt=True)
            self.busy = False
            return

        tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        shot_path = Path(tmp.name)
        tmp.close()
        try:
            emit({"event": "status", "text": "Ищу ошибку на экране и в Arch Wiki…", "kind": "thinking"})
            cap = capture_screen_detailed(
                shot_path,
                monitor=sv_cfg.get("monitor", "all"),
                scale=float(sv_cfg.get("scale", 0.75) or 0.75),
                jpeg_quality=int(sv_cfg.get("jpeg_quality", 80) or 80),
                focused_output=session_ctx.get("focused_output", ""),
            )
            screen_diag = ""
            if cap.get("ok"):
                _log_screen(f"diagnose_screen_error capture source={cap['source']} hash={cap['hash']}")
                vis_prompt = (
                    f"Запрос пользователя: «{user_text}». Найди на экране любую ошибку Linux, лог, "
                    "сообщение терминала или сбой программы, дословно назови ключевую строку ошибки "
                    "и в каком приложении она показана. Если ошибок нет — честно скажи, что на экране чисто."
                )
                screen_diag, vis_src = ask_api_vision(
                    vis_prompt,
                    shot_path,
                    self.config,
                    memory=self.memory,
                    session_ctx=session_ctx,
                    capture_info=cap,
                )
                if vis_src != "none" and screen_diag:
                    self._last_screen_note = screen_diag

            wiki_seed = f"{screen_diag} {user_text}".strip()
            wiki = diagnose_error_with_wiki(wiki_seed)
            parts = []
            if screen_diag:
                parts.append(screen_diag)
            if wiki.get("ok"):
                parts.append(wiki["summary"])
            reply = " ".join(parts).strip() or wiki.get("summary", "Не удалось разобрать ошибку.")
            emit({"event": "msg", "sender": self.memory["assistant_name"], "text": reply, "meta": "Arch Wiki"})
            if self.voice_enabled:
                if not (from_watch and (is_speaking() or self.rec_proc is not None)):
                    self._say(reply, interrupt=not from_watch, mood=watch_mood)
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
        finally:
            self.busy = False
            shot_path.unlink(missing_ok=True)

    def look_at_screen(self, prompt="Опиши коротко, что сейчас происходит на моём экране, и прокомментируй по-дружески.", with_audio=False, audio_seconds=6, from_watch=False):
        if from_watch and (self.busy or is_speaking()):
            return
        self.busy = True
        if not from_watch:
            stop_speaking()
        from adapters.screen import _log_screen, capture_screen_detailed, get_niri_session_context
        sv_cfg = self.config.get("screen_vision", {})
        blocklist = sv_cfg.get("privacy_blocklist", [])
        session_ctx = get_niri_session_context(privacy_blocklist=blocklist)
        if session_ctx.get("privacy_blocked"):
            msg = "Сейчас открыто приватное окно из блок-листа, я не подсматриваю."
            _log_screen("look_at_screen blocked by privacy_blocklist")
            emit({"event": "msg", "sender": self.memory["assistant_name"], "text": msg})
            if self.voice_enabled:
                self._say(msg, interrupt=True)
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            self.busy = False
            return

        tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        shot_path = Path(tmp.name)
        tmp.close()
        try:
            heard = ""
            if with_audio:
                emit({"event": "status", "text": "Слушаю и смотрю…", "kind": "listening"})
                cap = capture_screen_detailed(
                    shot_path,
                    monitor=sv_cfg.get("monitor", "all"),
                    scale=float(sv_cfg.get("scale", 0.75) or 0.75),
                    jpeg_quality=int(sv_cfg.get("jpeg_quality", 75) or 75),
                    focused_output=session_ctx.get("focused_output", ""),
                )
                if not cap.get("ok"):
                    _log_screen(f"look_at_screen capture failed: {cap.get('error')}")
                    if not from_watch:
                        emit({"event": "msg", "sender": self.memory["assistant_name"], "text": "Не получилось сделать скриншот экрана."})
                    emit({"event": "status", "text": "Готова", "kind": "idle"})
                    return
                _log_screen(f"look_at_screen capture source={cap['source']} size={cap['size_bytes']}B hash={cap['hash']}")
                heard = listen_system_audio(seconds=audio_seconds)
                if from_watch and cap["hash"] == getattr(self, "_last_watch_hash", "") and not heard:
                    emit({"event": "status", "text": "Готова", "kind": "idle"})
                    return
                if from_watch:
                    self._last_watch_hash = cap["hash"]
                if heard:
                    prompt = (
                        f"{prompt}\n"
                        f"Также из звука на моём компьютере я услышала: «{heard}». "
                        "Учти это в ответе."
                    )
            else:
                emit({"event": "status", "text": "Смотрю экран…", "kind": "thinking"})
                cap = capture_screen_detailed(
                    shot_path,
                    monitor=sv_cfg.get("monitor", "all"),
                    scale=float(sv_cfg.get("scale", 0.75) or 0.75),
                    jpeg_quality=int(sv_cfg.get("jpeg_quality", 75) or 75),
                    focused_output=session_ctx.get("focused_output", ""),
                )
                if not cap.get("ok"):
                    _log_screen(f"look_at_screen capture failed: {cap.get('error')}")
                    emit({"event": "msg", "sender": self.memory["assistant_name"], "text": "Не получилось сделать скриншот экрана."})
                    emit({"event": "status", "text": "Готова", "kind": "idle"})
                    return
                _log_screen(f"look_at_screen capture source={cap['source']} size={cap['size_bytes']}B hash={cap['hash']} active={session_ctx.get('active_window')!r}")

            emit({"event": "status", "text": "Думаю…", "kind": "thinking"})
            raw_reply, source = ask_api_vision(
                prompt,
                shot_path,
                self.config,
                memory=self.memory,
                session_ctx=session_ctx,
                capture_info=cap,
            )
            # Если в режиме просмотра облачное зрение на лимите — реагируем по заголовку окна/видео + звуку
            if from_watch and source in ("none", "local · окна"):
                act_w = session_ctx.get("active_window") or ""
                if act_w or heard:
                    fb_prompt = (
                        f"Мы вместе смотрим видео/экран. Окно: «{act_w}». Звук из видео: «{heard or 'тихо'}». "
                        "Поставь в начале ОДИН тег ([horror], [surprised], [smug], [shock], [sad], [love]) "
                        "и дай одну короткую (5–10 слов) живую реакцию подруги без эмодзи."
                    )
                    fb_rep, fb_src = ask_hybrid([{"role": "user", "content": fb_prompt}], self.config)
                    if fb_src != "none" and fb_rep:
                        raw_reply = fb_rep
                        source = "стрим · звук/окно"

            low_raw = (raw_reply or "").lower()
            is_horror_react = any(t in low_raw for t in ("[horror]", "[scream]", "скример", "хоррор", "страшно", "ааа", "жутк"))
            watch_mood = "idle"
            if is_horror_react:
                fear_pose = "panic_shake" if any(w in low_raw for w in ("скример", "ааа", "бежим")) else "cover_eyes"
                watch_mood = "horror"
                emit({"event": "fear", "level": 0.88, "state": fear_pose, "trigger": "watch_horror"})
                emit({"event": "mood", "mood": fear_pose})
                threading.Timer(3.5, lambda: emit({"event": "fear", "level": 0.0, "state": "calm", "trigger": "calm"})).start()
            else:
                vis_mood = detect_mood("", raw_reply or "")
                if vis_mood != "idle":
                    watch_mood = vis_mood
                    emit({"event": "mood", "mood": vis_mood})

            reply = extract_and_run_action(raw_reply, self.memory)
            if source != "none" and reply:
                self._last_screen_note = reply
                self._last_active_window = session_ctx.get("active_window") or self._last_active_window
                self._last_open_windows = session_ctx.get("open_windows") or self._last_open_windows
                self._record_screen_timeline(self._last_active_window, reply)
            if heard and not from_watch:
                reply = f"(услышала: «{heard}»)\n{reply}"
                source = "api · экран + звук" if source != "none" else source
            elif from_watch and source != "none":
                source = "смотрим вместе"
            meta = source if source != "none" else None
            emit({"event": "msg", "sender": self.memory["assistant_name"], "text": reply, "meta": meta})
            if self.voice_enabled:
                if not (from_watch and (is_speaking() or self.rec_proc is not None)):
                    self._say(reply, interrupt=not from_watch, mood=watch_mood)
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
        finally:
            self.busy = False
            shot_path.unlink(missing_ok=True)

    _WAKE_PREFIX_RE = re.compile(
        r"^(?:(?:эй|слушай|ну|а|привет|о|пожалуйста)[,\s]+)*"
        r"(?:мирел+[ьиюяе]?|мирельк[аиуе]?|мирэл+[ьиюяе]?|мирен[ьи]?|мерил+[ьи]?|мерел+[ьи]?|морел+[ьи]?|мэрел+[ьи]?|мирей|mirel+|merel+|morel+)"
        r"(?:[,:;\-\s!?.]+|$)(.*)$",
        re.IGNORECASE,
    )
    _STRICT_QUIT_RE = re.compile(
        r"^(?:выйди|выйти|отключись|отключиться|закройся|закрыться|выключись|выруби\s+себя|выключи\s+себя)(?:\s+из\s+программы)?[!?.]*$",
        re.IGNORECASE,
    )

    @staticmethod
    def _normalize_wake_text(text):
        s = re.sub(r"\s+", " ", str(text or "").strip().lower().replace("ё", "е"))
        return s.strip(" ,.!?;:\"'«»-")

    def _is_strict_quit_command(self, text):
        norm = self._normalize_wake_text(text)
        m = self._WAKE_PREFIX_RE.match(norm)
        if m:
            norm = self._normalize_wake_text(m.group(1))
        norm = re.sub(r"^(?:кира|эй|пожалуйста|плиз)[,\s]+", "", norm).strip()
        return bool(self._STRICT_QUIT_RE.match(norm))

    def _is_call_active(self):
        """Кешированная (8с) проверка активного звонка/войса (Discord, Vesktop, Zoom, Teams)."""
        import time as _t
        now = _t.monotonic()
        if (now - getattr(self, "_call_check_ts", 0.0)) < 8.0:
            return bool(getattr(self, "_call_active_cached", False))
        self._call_check_ts = now
        try:
            from adapters.audio import is_voice_call_active
            active, app_tok = is_voice_call_active()
            prev = getattr(self, "_call_active_cached", False)
            self._call_active_cached = bool(active)
            self._call_app_cached = app_tok or ""
            if active != prev:
                self._log_mic_state(reason=f"call_active={active} app={self._call_app_cached or '-'}")
            return bool(active)
        except Exception:
            return False

    def _route_wake_utterance(self, raw_text, now_ts=None):
        """
        Разбирает входящую голосовую реплику относительно wake word «Мирель» и окна awake_until.
        Возвращает (branch, clean_text, awake_remaining), где branch in ('wake_ack', 'quit', 'chat', 'ignore').
        """
        import time as _t
        now = float(now_ts if now_ts is not None else _t.time())
        wake_win = float(self.config.get("vad", {}).get("wake_window_sec", 20.0) or 20.0)
        norm = self._normalize_wake_text(raw_text)
        m = self._WAKE_PREFIX_RE.match(norm)

        if m:
            self.awake_until = now + wake_win
            rem = max(0.0, self.awake_until - now)
            tail = m.group(1).strip(" ,.!?;:-")
            if not tail:
                return "wake_ack", "", rem
            # Срезаем префикс wake-слова из оригинального текста с сохранением регистра остатка
            raw_m = self._WAKE_PREFIX_RE.match(str(raw_text or "").strip().replace("ё", "е").replace("Ё", "Е"))
            clean_tail = raw_m.group(1).strip(" ,.!?;:-") if raw_m else tail
            if self._STRICT_QUIT_RE.match(self._normalize_wake_text(tail)):
                return "quit", clean_tail or tail, rem
            return "chat", clean_tail or tail, rem

        rem = max(0.0, self.awake_until - now)
        if self._STRICT_QUIT_RE.match(norm):
            return "quit", str(raw_text or "").strip(), rem
        call_guard = bool(self.config.get("audio", {}).get("auto_wake_in_call", True)) and self._is_call_active()
        need_wake = bool(self.wake_only or call_guard)
        if need_wake and rem <= 0.0:
            return "ignore", "", 0.0
        if need_wake and rem > 0.0:
            self.awake_until = now + wake_win
            rem = wake_win
        return "chat", str(raw_text or "").strip(), rem

    def mic_start(self, interrupt_speech=True):
        """Включает непрерывный режим диалога: слышит фразу до паузы -> отвечает -> снова слушает."""
        if self.mic_muted:
            self._log_mic_state(reason="mic_start_blocked_by_mute")
            self._emit_mic_state(reason="blocked_by_mute")
            return
        if self.mic_active:
            return
        if interrupt_speech:
            stop_speaking()
        self.mic_active = True
        self._mic_stop_event.clear()
        emit({"event": "mic", "active": True})
        if not is_speaking():
            emit({"event": "status", "text": "Слушаю…", "kind": "listening"})
        self._mic_thread = threading.Thread(target=self._mic_loop, daemon=True)
        self._mic_thread.start()

    def mic_stop(self):
        """Выключает непрерывный микрофон."""
        if not self.mic_active:
            return
        self.mic_active = False
        self._mic_stop_event.set()
        emit({"event": "mic", "active": False})
        if not self.busy and not is_speaking():
            emit({"event": "status", "text": "Готова", "kind": "idle"})

    def _mic_loop(self):
        # Прогреваем Whisper заранее в момент включения микрофона
        try:
            _get_whisper()
        except Exception as exc:
            emit({"event": "msg", "sender": self.memory["assistant_name"], "text": f"Ошибка слуха: {exc}"})
            self.mic_stop()
            return

        from voice import _log_voice
        import re as _re

        NOISE_INTERJECTIONS = {
            "а", "э", "м", "мм", "эм", "хм", "ах", "ох", "ой", "эй", "ну",
            "угу", "ага", "ладно", "ок", "да", "нет", "тишина",
        }
        vad_cfg = self.config.get("vad", {})
        silence_sec = float(vad_cfg.get("speech_end_silence_sec", 1.4))
        min_speech_sec = float(vad_cfg.get("min_speech_sec", 0.5))
        echo_guard_sec = float(vad_cfg.get("echo_guard_sec", 0.5))
        base_thresh = float(vad_cfg.get("base_threshold", 0.013))
        barge_thresh = float(vad_cfg.get("barge_in_threshold", 0.042))
        barge_chunks = int(vad_cfg.get("barge_in_consecutive_chunks", 4))
        barge_cooldown = float(vad_cfg.get("barge_in_cooldown_sec", 0.8))
        pre_roll = int(vad_cfg.get("pre_roll_chunks", 6))
        input_dev = self.config.get("audio", {}).get("input_device", "auto")
        first_open = True

        while self.mic_active and not self._mic_stop_event.is_set():
            # Во время генерации ответа/скриншота (busy) слегка ждём, но во время речи НЕ блокируемся — работает barge-in!
            while self.mic_active and self.busy and not is_speaking():
                threading.Event().wait(0.1)
            if not self.mic_active:
                break

            if not is_speaking():
                emit({"event": "status", "text": "Слушаю…", "kind": "listening"})
            try:
                audio = stream_utterance(
                    self._mic_stop_event,
                    silence_sec=silence_sec,
                    min_speech_sec=min_speech_sec,
                    echo_guard_sec=echo_guard_sec,
                    base_threshold=base_thresh,
                    barge_in_threshold=barge_thresh,
                    barge_in_consecutive_chunks=barge_chunks,
                    barge_in_cooldown_sec=barge_cooldown,
                    pre_roll_chunks=pre_roll,
                    barge_in=True,
                    on_barge_in=lambda: emit({"event": "status", "text": "Перебил, слушаю…", "kind": "listening"}),
                    input_device=input_dev,
                    log_open=first_open,
                )
                first_open = False
            except Exception as exc:
                _log_voice(f"mic stream error: {exc}")
                emit({"event": "msg", "sender": self.memory["assistant_name"], "text": f"Ошибка микрофона: {exc}"})
                threading.Event().wait(1.0)
                continue

            if not self.mic_active or self._mic_stop_event.is_set():
                break
            if audio.size == 0:
                _log_voice("mic reason=empty_pcm_retry")
                threading.Event().wait(0.25)
                continue

            dur_sec = audio.size / 16000.0
            if dur_sec < min_speech_sec:
                _log_voice(f"mic reason=too_short dur={dur_sec:.2f}s text=''")
                continue

            emit({"event": "status", "text": "Распознаю…", "kind": "thinking"})
            try:
                text = transcribe_audio(audio)
            except Exception as exc:
                _log_voice(f"mic reason=whisper_error err={exc}")
                emit({"event": "msg", "sender": self.memory["assistant_name"], "text": f"Ошибка распознавания: {exc}"})
                continue

            clean_low = _re.sub(r"[^\wа-яё]+", " ", (text or "").lower()).strip()
            if not text or not clean_low:
                _log_voice(f"mic reason=silence_hallucination dur={dur_sec:.2f}s text={text!r}")
                if not is_speaking():
                    emit({"event": "status", "text": "Готова", "kind": "idle"})
                continue
            if len(clean_low.split()) == 1 and (clean_low in NOISE_INTERJECTIONS or len(clean_low) <= 2):
                _log_voice(f"mic reason=silence_hallucination dur={dur_sec:.2f}s text={text!r}")
                if not is_speaking():
                    emit({"event": "status", "text": "Готова", "kind": "idle"})
                continue

            _log_voice(f"mic reason=sent dur={dur_sec:.2f}s text={text!r}")

            branch, routed_text, awake_rem = self._route_wake_utterance(text)
            _log_voice(f"wake_router raw_text={text!r} branch={branch} awake_remaining={awake_rem:.1f}s")

            if branch == "ignore":
                continue

            if branch == "wake_ack":
                import random as _rnd
                ack = _rnd.choice(("Да?", "Слушаю!"))
                emit({"event": "msg", "sender": "Ты", "text": text, "meta": "голос"})
                emit({"event": "mood", "mood": "wave"})
                emit({"event": "msg", "sender": self.memory["assistant_name"], "text": ack, "meta": "отклик"})
                if self.voice_enabled and not self.dnd_mode:
                    self._say(ack, interrupt=True)
                continue

            emit({"event": "msg", "sender": "Ты", "text": text, "meta": "голос"})
            # Запускаем обработку в текущем потоке, но сразу возвращаемся к слушанию (barge-in во время речи!)
            self.handle_text(routed_text, input_source="voice")
            if any(p in routed_text.lower() for p in ("я спать", "иду спать", "пора спать", "спокойной ночи")):
                if self.config.get("macros", {}).get("sleep", {}).get("mute_mic", True):
                    self.set_mic_muted(True, reason="macro_sleep")

        self.mic_active = False
        emit({"event": "mic", "active": False})
        if not self.busy and not is_speaking():
            emit({"event": "status", "text": "Готова", "kind": "idle"})


def main():
    # Форсируем UTF-8 для stdin/stdout (критично для кириллицы на Windows)
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    worker = MirelWorker()
    tts_status = check_tts_models(verbose=True)
    if tts_status.get("primary_engine") == "silero" and tts_status.get("silero"):
        try:
            from voice import _get_silero
            _get_silero()
        except Exception:
            pass
    preload_common_phrases(worker._voice_profile())
    set_timer_callback(worker._on_timer_fired)
    set_relative_reminder_handler(worker._schedule_relative_reminder)
    worker.reminders.start_scheduler(interval_sec=0.5)
    name = worker.memory.get("assistant_name", "Мирель")
    emit({"event": "ready", "name": name})

    worker._ensure_geo_location()
    worker._record_habit_tick(game=detect_running_game(worker.config), count_session=True)
    first_run = not worker.memory.get("introduced", False)
    if first_run:
        intro_text = (
            f"Привет! Я {name} — твоя личная 3D ИИ-ассистентка и подруга на этом компьютере. "
            "Я умею болтать текстом и голосом, слушать твой микрофон, управлять громкостью, музыкой, "
            "программами и всей системой, смотреть твой экран, ставить таймеры, говорить погоду, "
            "писать код и запоминать всё, что тебе нравится. Просто напиши мне или нажми на микрофон!"
        )
        worker.memory["introduced"] = True
        save_memory(worker.memory)
        emit({"event": "msg", "sender": name, "text": intro_text})
        emit({"event": "mood", "mood": "wave"})
        if worker.voice_enabled:
            worker._say(intro_text, interrupt=True)
    else:
        greeting = worker._build_greeting()
        emit({
            "event": "msg",
            "sender": name,
            "text": greeting,
        })
        emit({"event": "mood", "mood": "wave"})
        if worker.voice_enabled:
            worker._say(greeting, interrupt=True)

    threading.Thread(target=worker.mode_loop, daemon=True).start()
    threading.Thread(target=worker.watch_loop, daemon=True).start()
    threading.Thread(target=worker.idle_life_loop, daemon=True).start()
    emit({"event": "reminders_state", "state": worker.reminders.get_state()})
    # Если задан default_text плаката (например «Выпрями спину») — синхронизируем конфиг на фронт
    emit({"event": "spawn_emerge", "duration_ms": int(worker.config.get("overlay", {}).get("spawn_emerge_ms", 1400) or 1400)})
    # Всегда активное зрение (privacy_blocklist тихо работает внутри config.json)
    worker.screen_vision_enabled = True
    worker.vision_paused = False
    print("[vision] Always-on screen_vision started automatically", file=sys.stderr, flush=True)
    threading.Thread(target=worker.screen_vision_loop, daemon=True).start()
    threading.Thread(target=worker.pc_health_loop, daemon=True).start()
    threading.Thread(target=worker.game_commentator_loop, daemon=True).start()
    try:
        from adapters.notifications import start_notification_listener
        sv_bl = worker.config.get("screen_vision", {}).get("privacy_blocklist", [])
        start_notification_listener(worker._on_desktop_notification, privacy_blocklist=sv_bl)
    except Exception:
        pass
    # Всегда активный микрофон с barge-in (если не включён mic_muted в config.json)
    worker._emit_mic_state(reason="startup")
    if worker.mic_muted or worker.dnd_mode:
        print(f"[mic] Started with mic_muted={worker.mic_muted} dnd_mode={worker.dnd_mode} (STT/VAD paused)", file=sys.stderr, flush=True)
    else:
        print("[mic] Always-on talk-back mic started automatically (barge-in enabled)", file=sys.stderr, flush=True)
        worker.mic_start(interrupt_speech=False)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue

        cmd = req.get("cmd")
        if cmd == "text":
            text = str(req.get("text", "")).strip()
            src = str(req.get("source") or "text").strip() or "text"
            if text:
                threading.Thread(target=worker.handle_text, args=(text, src), daemon=True).start()
        elif cmd == "screen":
            prompt = str(req.get("prompt", "")).strip() or "Опиши коротко, что сейчас на моём экране, и прокомментируй по-дружески."
            with_audio = bool(req.get("with_audio", False))
            threading.Thread(target=worker.look_at_screen, args=(prompt, with_audio), daemon=True).start()
        elif cmd == "mic_start":
            worker.set_mic_muted(False, reason="http_mic_start")
        elif cmd == "mic_stop":
            worker.set_mic_muted(True, reason="http_mic_stop")
        elif cmd == "mic_mute_toggle":
            worker.set_mic_muted(not worker.mic_muted, reason="hotkey_or_http")
        elif cmd == "mic_mute_set":
            worker.set_mic_muted(bool(req.get("muted", False)), reason=str(req.get("reason", "http")))
        elif cmd == "dnd_toggle":
            worker.set_dnd_mode(not worker.dnd_mode, reason="http_dnd_toggle")
        elif cmd == "draw_now":
            from drawing_engine import generate_doodle
            art = generate_doodle(mood=str(req.get("mood", "happy")), topic=str(req.get("topic", "")))
            emit({"event": "show_art", "item": art})
        elif cmd == "wake_toggle":
            worker.wake_only = bool(req.get("enabled", False))
            emit({"event": "wake", "enabled": worker.wake_only})
            if worker.wake_only and not worker.mic_active:
                worker.mic_start()
        elif cmd == "watch_toggle":
            worker.watch_enabled = bool(req.get("enabled", False))
            emit({"event": "watch", "enabled": worker.watch_enabled})
        elif cmd == "vision_pause":
            # Всегда активное зрение: не даём отключить через старые запросы
            worker.vision_paused = False
            emit({"event": "vision_pause", "paused": False})
        elif cmd == "fear_event":
            worker.handle_fear_event(
                level=req.get("fear_level", 0.0),
                trigger=req.get("trigger", "unknown"),
                detail=req.get("detail", ""),
                source=req.get("source", "minecraft"),
            )
        elif cmd == "mc_event":
            worker.handle_mc_event(
                event_type=req.get("event_type", "status"),
                detail=req.get("detail", ""),
                hp=req.get("hp"),
                time_of_day=req.get("time_of_day"),
            )
        elif cmd == "voice_toggle":
            worker.voice_enabled = bool(req.get("enabled", True))
            if not worker.voice_enabled:
                stop_speaking()
                emit({"event": "status", "text": "Готова", "kind": "idle"})
        elif cmd == "memory_reload":
            try:
                worker.memory = load_memory()
            except Exception:
                pass
        elif cmd == "character":
            char_id = str(req.get("character", "mirel")).lower()
            profiles = {
                "mirel": (
                    "Мирель",
                    "нежная, спокойная, заботливая, женственная аниме-девушка с тёплым юмором",
                    "Привет, я снова Мирель. Скучал?",
                    "blushing",
                ),
                "kira": (
                    "Kira",
                    "игривая, энергичная, слегка дерзкая и весёлая аниме-девушка с хвостиками, любит шутить и подкалывать по-доброму",
                    "Хе-хе, привет! Теперь я Kira — скучать точно не дам!",
                    "smug",
                ),
            }
            if char_id in profiles:
                new_name, new_pers, line_txt, mood = profiles[char_id]
            else:
                new_name = char_id.capitalize()
                new_pers = "милая, живая, дружелюбная аниме-девушка с лёгким юмором"
                line_txt = f"Привет! Теперь я {new_name}!"
                mood = "love"
            worker.memory["assistant_name"] = new_name
            worker.memory["base_personality"] = new_pers
            save_memory(worker.memory)
            set_active_voice_profile(char_id)
            emit({"event": "ready", "name": new_name})
            emit({"event": "mood", "mood": mood})
            emit({"event": "msg", "sender": new_name, "text": line_txt})
            if worker.voice_enabled:
                worker._say(line_txt, interrupt=True)
        elif cmd == "reminders":
            act = str(req.get("action", "dismiss")).lower()
            if act in ("dismiss", "next"):
                st = worker.reminders.dismiss_or_next()
                if not st.get("active"):
                    emit({"event": "signboard", "visible": False})
            elif act == "add":
                worker.reminders.add_reminder(
                    req.get("time", datetime.now().strftime("%H:%M")),
                    req.get("text", "Напоминание"),
                    repeat_daily=bool(req.get("repeat_daily", True)),
                    enabled=bool(req.get("enabled", True)),
                )
                emit({"event": "reminders_state", "state": worker.reminders.get_state()})
            elif act == "toggle":
                worker.reminders.toggle_reminder(req.get("id"), req.get("enabled"))
                emit({"event": "reminders_state", "state": worker.reminders.get_state()})
            elif act == "trigger":
                worker.reminders.enqueue({
                    "id": str(req.get("id") or "manual_rem"),
                    "time": "",
                    "text": str(req.get("text") or worker.reminders.signboard_cfg.get("default_text", "Выпрями спину!")),
                    "repeat_daily": False,
                    "enabled": True,
                }, announce=True)
        elif cmd == "signboard":
            visible = bool(req.get("visible", True))
            txt = str(req.get("text") or worker.reminders.signboard_cfg.get("default_text", "Выпрями спину!"))
            auto_hide = int(req.get("auto_hide_sec", worker.reminders.signboard_cfg.get("auto_hide_sec", 18)) or 18)
            print(f"[signboard] visible={visible} text={txt!r}", file=sys.stderr, flush=True)
            emit({"event": "signboard", "visible": visible, "text": txt, "auto_hide_sec": auto_hide})
        elif cmd == "react":
            import random
            import time as _time
            kind = str(req.get("kind", "pat")).lower()
            name = worker.memory.get("assistant_name", "Мирель")
            pat_cfg = worker.config.get("overlay", {}).get("pat_zone", {})
            pat_cd = float(pat_cfg.get("voice_cooldown_sec", 6.0))
            if kind in ("pat", "head_pat"):
                now = _time.time()
                if worker.fear_level >= 0.25 or is_speaking() or worker.busy:
                    print(f"[pat] skipped speech/text (fear={worker.fear_level:.2f}, speaking={is_speaking()})", file=sys.stderr, flush=True)
                    continue
                if now - worker._last_pat_voice_ts < pat_cd:
                    print(f"[pat] cooldown active ({now - worker._last_pat_voice_ts:.1f}s < {pat_cd:.1f}s)", file=sys.stderr, flush=True)
                    continue
                worker._last_pat_voice_ts = now
                print(f"[pat] triggered kind={kind}", file=sys.stderr, flush=True)
            lines = {
                "pat": ("love", [
                    "Ой, ну перестань… мне приятно!",
                    "Хм-м, ещё немного погладь~",
                    "Ты такой милый, когда так делаешь!",
                ]),
                "head_pat": ("blushing", [
                    "М-м… так тепло гладишь!",
                    "Хе-хе, можно ещё чуть-чуть~",
                    "Ой… у меня аж ушки горят!",
                ]),
                "poke1": ("surprised", [
                    "Ой! Чего это ты?",
                    "Эй, неожиданно же!",
                ]),
                "poke2": ("pout", [
                    "Хватит тыкать, я сейчас обижусь!",
                    "Ну зачем ты так…",
                ]),
                "poke3": ("angry", [
                    "Всё, я злюсь! Ещё раз — и укушу!",
                    "Прекрати сейчас же!",
                ]),
            }
            mood, opts = lines.get(kind, lines["pat"])
            txt = random.choice(opts)
            emit({"event": "mood", "mood": mood})
            emit({"event": "msg", "sender": name, "text": txt, "meta": "реакция"})
            if worker.voice_enabled:
                worker._say(txt, interrupt=(kind not in ("pat", "head_pat")))
            else:
                play_sfx("pat" if kind in ("pat", "head_pat") else "poke")


if __name__ == "__main__":
    main()
