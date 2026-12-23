"""
Фоновый движок (worker) для GTK4-лаунчера Мирель.

Запускается через .venv/bin/python (где стоят Whisper, Piper, torch),
общается с красивым нативным GTK4-окном простыми JSON-строками через stdin/stdout.
"""

import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from assistant import (
    capture_screen,
    current_artist,
    detect_mood,
    extract_and_run_action,
    handle_local_command,
    load_memory,
    save_memory,
    set_timer_callback,
)
from brain import (
    ask_api_vision,
    ask_hybrid,
    build_system_prompt,
    detect_running_game,
    load_config,
)
from voice import (
    WHISPER_PROMPT,
    _get_whisper,
    _load_wav_float32,
    is_speaking,
    listen_system_audio,
    speak,
    stop_speaking,
    stream_utterance,
    transcribe_audio,
)

out_lock = threading.Lock()
STATE_3D_FILE = Path("/tmp/mirel_3d_state.json")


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
        if mood in ("blushing", "angry", "pose", "wink", "wave", "happy", "yawn", "reach"):
            _push_3d_state(mood)
    elif etype == "music":
        if payload.get("playing"):
            _push_3d_state("music")
    with out_lock:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()


class MirelWorker:
    def __init__(self):
        self.memory = load_memory()
        self.config = load_config()
        self.history_file = Path(__file__).parent / "history.json"
        self.history = self._load_history()
        self.voice_enabled = True
        self.watch_enabled = False
        self.wake_only = False
        self.busy = False
        self.mic_active = False
        self._mic_stop_event = threading.Event()
        self._mic_thread = None
        self.rec_proc = None
        self.rec_path = None
        self.last_interaction = threading.Event()
        self._last_active_ts = __import__("time").time()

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

    def idle_life_loop(self):
        """Если давно не общались (3+ мин) — Мирель мило зевает."""
        import time
        while True:
            threading.Event().wait(30.0)
            if self.busy or is_speaking() or self.mic_active:
                self._last_active_ts = time.time()
                continue
            if time.time() - self._last_active_ts >= 180.0:
                self._last_active_ts = time.time()
                emit({"event": "mood", "mood": "yawn"})

    def watch_loop(self):
        """Режим стрима: периодически смотрит экран и слушает звук, пока включён."""
        while True:
            threading.Event().wait(20.0)
            if not self.watch_enabled or self.busy or self.rec_proc is not None:
                continue
            self.look_at_screen(
                "Ты смотришь мою демку в реальном времени. Коротко (1 живое предложение) прокомментируй, "
                "что сейчас происходит на экране, будто сидишь рядом на стриме. Без лишних вступлений.",
                with_audio=True,
                audio_seconds=5,
                from_watch=True,
            )

    def send_mode(self):
        mode = self.config.get("mode", "auto")
        game = detect_running_game(self.config)
        label = "API · игра" if (mode == "api" or (mode == "auto" and game)) else "Local"
        emit({"event": "mode", "label": label})

    def _record_habit_tick(self, game=None, count_session=False):
        """Запоминает, в какие часы пользователь сидит за ПК и когда играет (Linux и Windows)."""
        from datetime import datetime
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
        from datetime import datetime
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
        if usually_games_now:
            return f"{greet} Обычно в это время ты играешь — запускаем?"
        return f"{greet} Пиши текстом или жми микрофон."

    def mode_loop(self):
        import time
        last_music = None
        last_artist = None
        last_game = None
        last_habit_ts = 0.0
        while True:
            game = detect_running_game(self.config)
            self.send_mode()

            # Автозапоминание игр (Linux и Windows)
            if game and game != last_game:
                last_game = game
                known_games = self.memory.setdefault("user", {}).setdefault("games", [])
                if game not in known_games:
                    known_games.append(str(game))
                    save_memory(self.memory)

            # Обновляем привычки раз в 5 минут
            if time.time() - last_habit_ts >= 300.0:
                last_habit_ts = time.time()
                self._record_habit_tick(game=game)

            is_playing = self._is_music_playing()
            if is_playing != last_music:
                last_music = is_playing
                emit({"event": "music", "playing": is_playing})
            if is_playing:
                artist = current_artist()
                if artist and artist != last_artist:
                    last_artist = artist
                    known = self.memory.setdefault("user", {}).setdefault("music", [])
                    if artist not in known:
                        known.append(artist)
                        save_memory(self.memory)
            threading.Event().wait(2.0)

    def _on_timer_fired(self, label):
        msg = f"Напоминаю: {label}"
        emit({"event": "msg", "sender": self.memory.get("assistant_name", "Мирель"), "text": msg, "meta": "таймер"})
        if self.voice_enabled:
            emit({"event": "status", "text": "Говорю…", "kind": "speaking"})
            speak(
                msg,
                on_done=lambda: emit({"event": "status", "text": "Готова", "kind": "idle"}),
            )

    def _is_music_playing(self):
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

    def handle_text(self, user_text):
        import time
        self._last_active_ts = time.time()
        stop_speaking()
        emit({"event": "status", "text": "Думаю…", "kind": "thinking"})
        cmd_lower = user_text.lower()
        name = self.memory.get("assistant_name", "Мирель")

        if any(p in cmd_lower for p in ("выключи отклик", "без имени", "отвечай всегда")):
            self.wake_only = False
            emit({"event": "wake", "enabled": False})
            emit({"event": "msg", "sender": name, "text": "Окей, теперь отвечаю на все фразы без имени."})
            if self.voice_enabled:
                speak("Окей, теперь отвечаю на все фразы без имени.")
            emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(p in cmd_lower for p in ("включи отклик", "режим отклика", "только по имени", "слушай имя")):
            self.wake_only = True
            emit({"event": "wake", "enabled": True})
            if not self.mic_active:
                self.mic_start()
            emit({"event": "msg", "sender": name, "text": "Включила отклик по имени и микрофон! Теперь зови «Мирель»."})
            if self.voice_enabled:
                speak("Включила отклик по имени! Зови меня Мирель.")
            emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(p in cmd_lower for p in ("хватит смотреть", "выключи стрим", "стоп стрим", "не смотри демку")):
            self.watch_enabled = False
            emit({"event": "watch", "enabled": False})
            emit({"event": "msg", "sender": name, "text": "Окей, больше не слежу за демкой."})
            if self.voice_enabled:
                speak("Окей, больше не слежу за демкой.")
            emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(p in cmd_lower for p in ("смотри всегда", "включи стрим", "режим стрима", "следи за демкой")):
            self.watch_enabled = True
            emit({"event": "watch", "enabled": True})
            emit({"event": "msg", "sender": name, "text": "Включила режим стрима! Буду посматривать и комментировать твою демку."})
            if self.voice_enabled:
                speak("Включила режим стрима! Буду посматривать твою демку.")
            emit({"event": "status", "text": "Готова", "kind": "idle"})
            return

        if any(
            p in cmd_lower
            for p in (
                "послушай звук", "послушай демку", "посмотри и послушай",
                "что говорят", "что слышно",
            )
        ):
            self.look_at_screen(user_text, with_audio=True)
            return

        if any(p in cmd_lower for p in ("посмотри экран", "что на экране", "посмотри демку", "что у меня на экране")):
            self.look_at_screen(user_text, with_audio=False)
            return

        local_reply, should_exit = handle_local_command(user_text, self.memory, self.config)
        if local_reply is not None:
            emit({"event": "msg", "sender": self.memory["assistant_name"], "text": local_reply})
            if self.voice_enabled:
                short = "Вот список команд." if cmd_lower in ("помощь", "help") else local_reply
                emit({"event": "status", "text": "Говорю…", "kind": "speaking"})
                speak(
                    short,
                    blocking=should_exit,
                    on_done=lambda: emit({"event": "status", "text": "Готова", "kind": "idle"}),
                )
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
            if should_exit:
                emit({"event": "quit"})
            return

        messages = [{"role": "system", "content": build_system_prompt(self.memory)}]
        messages.extend(self.history[-10:])
        messages.append({"role": "user", "content": user_text})

        raw_reply, source = ask_hybrid(messages, self.config)
        mood = detect_mood(user_text, raw_reply)
        reply = extract_and_run_action(raw_reply, self.memory, user_text=user_text)

        if source != "none":
            self.history.append({"role": "user", "content": user_text})
            self.history.append({"role": "assistant", "content": reply})
            self._save_history()

        meta = source if source != "none" else None
        emit({"event": "msg", "sender": name, "text": reply, "meta": meta})
        if mood != "idle":
            emit({"event": "mood", "mood": mood})
        if self.voice_enabled:
            emit({"event": "status", "text": "Говорю…", "kind": "speaking"})
            speak(
                reply,
                on_done=lambda: emit({"event": "status", "text": "Готова", "kind": "idle"}),
            )
        else:
            emit({"event": "status", "text": "Готова", "kind": "idle"})

    def look_at_screen(self, prompt="Опиши коротко, что сейчас происходит на моём экране, и прокомментируй по-дружески.", with_audio=False, audio_seconds=6, from_watch=False):
        if from_watch and self.busy:
            return
        self.busy = True
        stop_speaking()
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        shot_path = Path(tmp.name)
        tmp.close()
        try:
            heard = ""
            if with_audio:
                emit({"event": "status", "text": "Слушаю и смотрю…", "kind": "listening"})
                if not capture_screen(shot_path) or shot_path.stat().st_size < 1000:
                    if not from_watch:
                        emit({"event": "msg", "sender": self.memory["assistant_name"], "text": "Не получилось сделать скриншот экрана."})
                    emit({"event": "status", "text": "Готова", "kind": "idle"})
                    return
                heard = listen_system_audio(seconds=audio_seconds)
                if heard:
                    prompt = (
                        f"{prompt}\n"
                        f"Также из звука на моём компьютере я услышала: «{heard}». "
                        "Учти это в ответе."
                    )
            else:
                emit({"event": "status", "text": "Смотрю экран…", "kind": "thinking"})
                if not capture_screen(shot_path) or shot_path.stat().st_size < 1000:
                    emit({"event": "msg", "sender": self.memory["assistant_name"], "text": "Не получилось сделать скриншот экрана."})
                    emit({"event": "status", "text": "Готова", "kind": "idle"})
                    return

            emit({"event": "status", "text": "Думаю…", "kind": "thinking"})
            reply, source = ask_api_vision(prompt, shot_path, self.config, memory=self.memory)
            reply = extract_and_run_action(reply, self.memory)
            if heard:
                reply = f"(услышала: «{heard}»)\n{reply}"
                source = "api · экран + звук" if source != "none" else source
            elif from_watch and source != "none":
                source = "стрим"
            meta = source if source != "none" else None
            emit({"event": "msg", "sender": self.memory["assistant_name"], "text": reply, "meta": meta})
            if self.voice_enabled:
                emit({"event": "status", "text": "Говорю…", "kind": "speaking"})
                speak(
                    reply,
                    on_done=lambda: emit({"event": "status", "text": "Готова", "kind": "idle"}),
                )
            else:
                emit({"event": "status", "text": "Готова", "kind": "idle"})
        finally:
            self.busy = False
            shot_path.unlink(missing_ok=True)

    def mic_start(self):
        """Включает непрерывный режим диалога: слышит фразу до паузы -> отвечает -> снова слушает."""
        if self.mic_active:
            return
        stop_speaking()
        self.mic_active = True
        self._mic_stop_event.clear()
        emit({"event": "mic", "active": True})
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

        while self.mic_active and not self._mic_stop_event.is_set():
            # Не слушаем микрофон, пока Мирель сама говорит или смотрит экран
            while self.mic_active and (self.busy or is_speaking()):
                threading.Event().wait(0.15)
            if not self.mic_active:
                break

            emit({"event": "status", "text": "Слушаю…", "kind": "listening"})
            try:
                audio = stream_utterance(self._mic_stop_event, silence_sec=1.1)
            except Exception as exc:
                emit({"event": "msg", "sender": self.memory["assistant_name"], "text": f"Ошибка микрофона: {exc}"})
                break

            if not self.mic_active or self._mic_stop_event.is_set():
                break
            if audio.size == 0:
                continue

            emit({"event": "status", "text": "Распознаю…", "kind": "thinking"})
            try:
                text = transcribe_audio(audio)
            except Exception as exc:
                emit({"event": "msg", "sender": self.memory["assistant_name"], "text": f"Ошибка распознавания: {exc}"})
                continue

            if not text:
                continue

            low = text.lower()
            if self.wake_only:
                import re as _re
                wake_re = _re.compile(
                    r"\b(мирел+[ьиюяе]?|мирэл+[ьиюяе]?|мирен[ьи]?|мерил+[ьи]?|мерел+[ьи]?|морел+[ьи]?|мэрел+[ьи]?|мирей|мирельчик|mirel+|merel+|morel+)\b[,:\s\-]*",
                    _re.IGNORECASE,
                )
                m = wake_re.search(text)
                if not m:
                    # Не позвали по имени — тихо игнорируем фоновую речь
                    continue
                after_wake = text[m.end():].strip()
                if not after_wake:
                    emit({"event": "msg", "sender": "Ты", "text": text, "meta": "голос"})
                    emit({"event": "mood", "mood": "wave"})
                    emit({"event": "msg", "sender": self.memory["assistant_name"], "text": "Да, я слушаю!"})
                    if self.voice_enabled:
                        emit({"event": "status", "text": "Говорю…", "kind": "speaking"})
                        speak("Да, я слушаю!", on_done=lambda: emit({"event": "status", "text": "Готова", "kind": "idle"}))
                    while is_speaking() and self.mic_active:
                        threading.Event().wait(0.15)
                    continue
                text = after_wake

            emit({"event": "msg", "sender": "Ты", "text": text, "meta": "голос"})
            if any(p in low for p in ("хватит слушать", "выключи микрофон", "отключи микрофон", "перестань слушать")):
                self.mic_active = False
                self._mic_stop_event.set()
                emit({"event": "mic", "active": False})
                emit({"event": "msg", "sender": self.memory["assistant_name"], "text": "Хорошо, выключаю микрофон."})
                if self.voice_enabled:
                    speak("Хорошо, выключаю микрофон.", blocking=True)
                emit({"event": "status", "text": "Готова", "kind": "idle"})
                break

            self.handle_text(text)
            # Ждём конца ответа, чтобы она не услышала свой голос из колонок/наушников
            while is_speaking() and self.mic_active:
                threading.Event().wait(0.15)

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
    set_timer_callback(worker._on_timer_fired)
    name = worker.memory.get("assistant_name", "Мирель")
    emit({"event": "ready", "name": name})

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
            emit({"event": "status", "text": "Говорю…", "kind": "speaking"})
            speak(
                intro_text,
                on_done=lambda: emit({"event": "status", "text": "Готова", "kind": "idle"}),
            )
    else:
        greeting = worker._build_greeting()
        emit({
            "event": "msg",
            "sender": name,
            "text": greeting,
        })
        emit({"event": "mood", "mood": "wave"})

    threading.Thread(target=worker.mode_loop, daemon=True).start()
    threading.Thread(target=worker.watch_loop, daemon=True).start()
    threading.Thread(target=worker.idle_life_loop, daemon=True).start()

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
            if text:
                threading.Thread(target=worker.handle_text, args=(text,), daemon=True).start()
        elif cmd == "screen":
            prompt = str(req.get("prompt", "")).strip() or "Опиши коротко, что сейчас на моём экране, и прокомментируй по-дружески."
            with_audio = bool(req.get("with_audio", False))
            threading.Thread(target=worker.look_at_screen, args=(prompt, with_audio), daemon=True).start()
        elif cmd == "mic_start":
            worker.mic_start()
        elif cmd == "mic_stop":
            worker.mic_stop()
        elif cmd == "wake_toggle":
            worker.wake_only = bool(req.get("enabled", False))
            emit({"event": "wake", "enabled": worker.wake_only})
            if worker.wake_only and not worker.mic_active:
                worker.mic_start()
        elif cmd == "watch_toggle":
            worker.watch_enabled = bool(req.get("enabled", False))
            emit({"event": "watch", "enabled": worker.watch_enabled})
        elif cmd == "voice_toggle":
            worker.voice_enabled = bool(req.get("enabled", True))
            if not worker.voice_enabled:
                stop_speaking()
                emit({"event": "status", "text": "Готова", "kind": "idle"})


if __name__ == "__main__":
    main()
