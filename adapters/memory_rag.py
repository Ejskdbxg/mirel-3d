"""
Умная память Мирель (SQLite + локальный BM25/лексический поиск + авто-выжимка фактов через Ollama).

Хранит базу знаний в memory_rag.db, синхронизирует memory.json, индексирует факты/эпизоды
и подбирает 3–4 самых релевантных воспоминания для текущего запроса без тяжёлых моделей.
"""

import json
import math
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path

import requests

IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "memory_rag.db"
LOG_FILE = BASE_DIR / "mirel.log"

_DB_LOCK = threading.Lock()
_SUMMARIZE_LOCK = threading.Lock()

_RU_STOP = {
    "это", "как", "так", "что", "для", "или", "если", "при", "она", "он", "они", "мы",
    "ты", "вы", "я", "меня", "мне", "тебя", "тебе", "вот", "уже", "еще", "ещё", "тоже",
    "просто", "очень", "давай", "можешь", "надо", "нужно", "тут", "там", "где", "когда",
    "про", "под", "над", "без", "чтобы", "какой", "какая", "какие", "все", "всё", "быть",
}


def _log_mem(msg):
    line = f"[memory] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def _tokenize(text):
    toks = re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9]{2,}", str(text or "").lower().replace("ё", "е"))
    res = []
    for t in toks:
        if t in _RU_STOP:
            continue
        # Лёгкий стемминг (обрезаем длинные русские окончания до 5–6 символов для лучшего матчинга падежей)
        res.append(t[:6] if len(t) > 6 else t)
    return res


def _ensure_db(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            text TEXT NOT NULL UNIQUE,
            tokens TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )
    conn.commit()


def sync_memory_json(memory):
    """Синхронизирует структурированные факты из memory.json в SQLite-индекс."""
    if not isinstance(memory, dict):
        return 0
    user = memory.get("user", {})
    items = []
    for g in user.get("games", []):
        items.append(("game", f"Пользователь играет в: {g}"))
    for m in user.get("music", []):
        items.append(("music", f"Пользователю нравится музыка: {m}"))
    for h in user.get("hobbies", []):
        items.append(("hobby", f"Увлечение пользователя: {h}"))
    for l in user.get("programming_languages", []):
        items.append(("lang", f"Пользователь программирует на: {l}"))
    for n in user.get("notes", []):
        items.append(("note", str(n)))

    added = 0
    now = time.time()
    with _DB_LOCK:
        conn = sqlite3.connect(str(DB_PATH))
        try:
            _ensure_db(conn)
            for kind, txt in items:
                clean = str(txt or "").strip()
                if not clean:
                    continue
                toks = " ".join(dict.fromkeys(_tokenize(clean)))
                cur = conn.execute(
                    "INSERT OR IGNORE INTO memories(kind, text, tokens, created_at) VALUES (?, ?, ?, ?)",
                    (kind, clean, toks, now),
                )
                if cur.rowcount > 0:
                    added += 1
            conn.commit()
        finally:
            conn.close()
    return added


def add_memory_fact(text, kind="fact"):
    """Добавляет новый факт/эпизод в SQLite-индекс."""
    clean = str(text or "").strip()
    if len(clean) < 4:
        return False
    toks = " ".join(dict.fromkeys(_tokenize(clean)))
    if not toks:
        return False
    with _DB_LOCK:
        conn = sqlite3.connect(str(DB_PATH))
        try:
            _ensure_db(conn)
            cur = conn.execute(
                "INSERT OR IGNORE INTO memories(kind, text, tokens, created_at) VALUES (?, ?, ?, ?)",
                (kind, clean, toks, time.time()),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def retrieve_relevant_memory(query, memory=None, limit=4):
    """Возвращает топ-N релевантных воспоминаний для запроса (упрощённый BM25/пересечение токенов)."""
    if memory is not None:
        sync_memory_json(memory)
    q_toks = _tokenize(query)
    if not q_toks or not DB_PATH.exists():
        return []

    with _DB_LOCK:
        conn = sqlite3.connect(str(DB_PATH))
        try:
            _ensure_db(conn)
            rows = conn.execute("SELECT kind, text, tokens, created_at FROM memories").fetchall()
        finally:
            conn.close()

    if not rows:
        return []

    n_docs = len(rows)
    df = {}
    doc_toks_list = []
    for _kind, _txt, toks_str, _ts in rows:
        dt = set(toks_str.split())
        doc_toks_list.append(dt)
        for t in dt:
            df[t] = df.get(t, 0) + 1

    scored = []
    for idx, (kind, txt, _toks_str, ts) in enumerate(rows):
        dt = doc_toks_list[idx]
        if not dt:
            continue
        score = 0.0
        for qt in q_toks:
            if qt in dt:
                idf = math.log(1.0 + (n_docs - df.get(qt, 0) + 0.5) / (df.get(qt, 0) + 0.5))
                score += max(0.2, idf)
        if score > 0.0:
            scored.append((score, ts, f"[{kind}] {txt}"))

    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [item[2] for item in scored[:limit]]


def save_daily_diary_entry(summary_text, date_str=None):
    """Сохраняет или обновляет эпизод дня в дневнике (memory_rag.db, kind='diary')."""
    from datetime import datetime
    d = str(date_str or datetime.now().strftime("%Y-%m-%d")).strip()
    clean = str(summary_text or "").strip()
    if len(clean) < 5:
        return False
    entry = f"[{d}] {clean}"
    toks = " ".join(dict.fromkeys(_tokenize(entry)))
    with _DB_LOCK:
        conn = sqlite3.connect(str(DB_PATH))
        try:
            _ensure_db(conn)
            conn.execute("DELETE FROM memories WHERE kind='diary' AND text LIKE ?", (f"[{d}]%",))
            conn.execute(
                "INSERT INTO memories(kind, text, tokens, created_at) VALUES (?, ?, ?, ?)",
                ("diary", entry, toks or d, time.time()),
            )
            conn.commit()
            _log_mem(f"diary saved date={d} text={clean[:80]!r}")
            return True
        finally:
            conn.close()


def get_recent_diary_entries(limit=3):
    """Возвращает последние записи дневника по дням."""
    if not DB_PATH.exists():
        return []
    with _DB_LOCK:
        conn = sqlite3.connect(str(DB_PATH))
        try:
            _ensure_db(conn)
            rows = conn.execute(
                "SELECT text FROM memories WHERE kind='diary' ORDER BY created_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [r[0] for r in rows]
        finally:
            conn.close()


def maybe_summarize_facts(history, memory, config, save_memory_fn=None):
    """Раз в ~10 сообщений в фоне вытаскивает новые короткие факты через локальную Ollama."""
    if not isinstance(history, list) or len(history) < 6:
        return []
    if not _SUMMARIZE_LOCK.acquire(blocking=False):
        return []
    try:
        recent = history[-8:]
        convo_lines = []
        for m in recent:
            role = "Пользователь" if m.get("role") == "user" else "Мирель"
            txt = str(m.get("content", "")).strip()
            if txt:
                convo_lines.append(f"{role}: {txt[:220]}")
        if len(convo_lines) < 4:
            return []

        url = config.get("local", {}).get("url", "http://localhost:11434/api/chat")
        model = config.get("local", {}).get("model", "qwen2.5:7b")
        prompt = (
            "Выпиши ТОЛЬКО новые устойчивые факты о пользователе (игры, софт, железо, привычки, предпочтения) "
            "из диалога ниже — максимум 2 короткие строки на русском без лишних слов и без нумерации. "
            "Если новых важных фактов нет — ответь ровно: НЕТ.\n\n" + "\n".join(convo_lines)
        )
        resp = requests.post(
            url,
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "options": {"temperature": 0.2, "num_predict": 90},
            },
            timeout=15.0,
        )
        if not resp.ok:
            return []
        ans = resp.json().get("message", {}).get("content", "").strip()
        if not ans or ans.upper().startswith("НЕТ"):
            return []

        added = []
        notes = memory.setdefault("user", {}).setdefault("notes", [])
        existing_low = {str(x).lower() for x in notes}
        for line in ans.splitlines():
            fact = re.sub(r"^[\-\*\d.\s]+", "", line).strip()
            if len(fact) < 6 or len(fact) > 140 or "нет" == fact.lower():
                continue
            if fact.lower() not in existing_low:
                notes.append(fact)
                existing_low.add(fact.lower())
                add_memory_fact(fact, kind="auto_fact")
                added.append(fact)
        if added:
            if len(notes) > 40:
                memory["user"]["notes"] = notes[-40:]
            if save_memory_fn:
                save_memory_fn(memory)
            _log_mem(f"auto_extracted facts={added!r}")
        return added
    except Exception as exc:
        _log_mem(f"summarize skipped: {exc}")
        return []
    finally:
        _SUMMARIZE_LOCK.release()
