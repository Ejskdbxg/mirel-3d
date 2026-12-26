"""
Веб-поиск и актуальная погода без выдумок (Linux-first).

Функции:
  - get_weather_info(city=None): получает реальную погоду через Open-Meteo (geocoding + forecast) с фолбэком на wttr.in.
  - search_web_facts(query): ищет свежие факты в сети (DuckDuckGo Instant Answer + Wikipedia API).
"""

import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests

IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).resolve().parent.parent
LOG_FILE = BASE_DIR / "mirel.log"

_WMO_RU = {
    0: "ясно",
    1: "преимущественно ясно",
    2: "переменная облачность",
    3: "пасмурно",
    45: "туман",
    48: "изморозь",
    51: "лёгкая морось",
    53: "морось",
    55: "сильная морось",
    61: "небольшой дождь",
    63: "дождь",
    65: "сильный дождь",
    71: "небольшой снег",
    73: "снег",
    75: "сильный снег",
    77: "снежная крупа",
    80: "ливень",
    81: "сильный ливень",
    85: "снегопад",
    95: "гроза",
}


def _log_web(msg):
    line = f"[web] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def detect_geo_location():
    """Автоматически определяет город, регион и координаты пользователя по IP при первом запуске."""
    # 1. ipwho.is (поддерживает HTTPS и русский язык)
    try:
        r = requests.get("https://ipwho.is/?lang=ru", headers={"User-Agent": "Mirel3D/1.0"}, timeout=4.5)
        if r.ok:
            d = r.json()
            if d.get("success") and d.get("city"):
                city = str(d.get("city") or "").strip()
                res = {
                    "ok": True,
                    "city": city,
                    "city_label": city,
                    "region": str(d.get("region") or "").strip(),
                    "country": str(d.get("country") or "").strip(),
                    "lat": d.get("latitude"),
                    "lon": d.get("longitude"),
                    "timezone": str((d.get("timezone") or {}).get("id") or "").strip(),
                }
                _log_web(f"geo_detected source=ipwho.is city={city!r} country={res['country']!r}")
                return res
    except Exception as exc:
        _log_web(f"geo ipwho.is warn: {exc}")

    # 2. Фолбэк: ip-api.com
    try:
        r = requests.get("http://ip-api.com/json/?lang=ru", headers={"User-Agent": "Mirel3D/1.0"}, timeout=4.5)
        if r.ok:
            d = r.json()
            if d.get("status") == "success" and d.get("city"):
                city = str(d.get("city") or "").strip()
                res = {
                    "ok": True,
                    "city": city,
                    "city_label": city,
                    "region": str(d.get("regionName") or "").strip(),
                    "country": str(d.get("country") or "").strip(),
                    "lat": d.get("lat"),
                    "lon": d.get("lon"),
                    "timezone": str(d.get("timezone") or "").strip(),
                }
                _log_web(f"geo_detected source=ip-api city={city!r} country={res['country']!r}")
                return res
    except Exception as exc:
        _log_web(f"geo ip-api warn: {exc}")

    return {"ok": False, "city": "", "city_label": "", "country": ""}


def get_weather_info(city=None, lat=None, lon=None):
    """Возвращает реальную погоду для города/координат (Open-Meteo -> wttr.in)."""
    city_q = str(city or "").strip()
    if city_q.lower() in ("", "auto"):
        geo_auto = detect_geo_location()
        if geo_auto.get("ok"):
            city_q = geo_auto["city"]
            if lat is None and lon is None:
                lat, lon = geo_auto.get("lat"), geo_auto.get("lon")
        else:
            city_q = "Kyiv"

    try:
        label = city_q
        if lat is None or lon is None:
            geo = requests.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": city_q, "count": 1, "language": "ru", "format": "json"},
                timeout=5.0,
            )
            if geo.ok:
                results = geo.json().get("results") or []
                if results:
                    loc = results[0]
                    lat, lon = loc["latitude"], loc["longitude"]
                    label = loc.get("name") or city_q
        if lat is not None and lon is not None:
            fc = requests.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
                    "timezone": "auto",
                },
                timeout=5.0,
            )
            if fc.ok:
                cur = fc.json().get("current") or {}
                temp = cur.get("temperature_2m")
                feels = cur.get("apparent_temperature")
                wcode = int(cur.get("weather_code", 0) or 0)
                wind = cur.get("wind_speed_10m")
                cond = _WMO_RU.get(wcode, "переменная погода")
                msg = f"Сейчас в городе {label}: {temp:+.0f}°C (ощущается как {feels:+.0f}°C), {cond}, ветер {wind:.0f} км/ч."
                _log_web(f"weather open-meteo city={label!r} temp={temp}")
                return {"ok": True, "text": msg}
    except Exception as exc:
        _log_web(f"weather open-meteo error: {exc}")

    try:
        r = requests.get(
            f"https://wttr.in/{quote(city_q)}?format=j1&lang=ru",
            headers={"User-Agent": "Mirel3D/1.0"},
            timeout=5.0,
        )
        if r.ok:
            cur = (r.json().get("current_condition") or [{}])[0]
            temp = cur.get("temp_C")
            feels = cur.get("FeelsLikeC")
            wind = cur.get("windspeedKmph")
            desc = ((cur.get("lang_ru") or cur.get("weatherDesc") or [{}])[0]).get("value", "")
            msg = f"Сейчас в {city_q}: {temp}°C (ощущается как {feels}°C), {desc}, ветер {wind} км/ч."
            _log_web(f"weather wttr city={city_q!r} temp={temp}")
            return {"ok": True, "text": msg}
    except Exception as exc:
        _log_web(f"weather wttr error: {exc}")

    return {"ok": False, "text": f"Не удалось получить актуальную погоду для «{city_q}» — проверь интернет."}


def _gnews_search(q):
    try:
        import xml.etree.ElementTree as ET
        rss_url = f"https://news.google.com/rss/search?q={quote(q)}&hl=ru&gl=RU&ceid=RU:ru"
        rr = requests.get(rss_url, headers={"User-Agent": "Mirel3D/1.0"}, timeout=5.0)
        if rr.ok and rr.text:
            root = ET.fromstring(rr.text)
            items = []
            first_link = ""
            for item in root.findall("./channel/item")[:3]:
                t = re.sub(r"\s+", " ", str(item.findtext("title") or "")).strip()
                if t:
                    items.append(t)
                if not first_link:
                    first_link = str(item.findtext("link") or "").strip()
            if items:
                summary = " | ".join(items)[:380]
                _log_web(f"gnews ok query={q!r} count={len(items)}")
                return {"ok": True, "text": summary, "url": first_link}
    except Exception as exc:
        _log_web(f"gnews error: {exc}")
    return {"ok": False, "text": "", "url": ""}


def search_web_facts(query):
    """Ищет краткий фактический ответ в сети (Google News RSS для свежих событий + DuckDuckGo Instant Answer + Wikipedia RU/EN)."""
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "text": "Пустой поисковый запрос.", "url": ""}

    low_q = q.lower()
    if any(w in low_q for w in ("новости", "патч", "обновлен", "курс", "сколько стоит", "когда выйдет", "кто победил", "2025", "2026", "2027")):
        gn = _gnews_search(q)
        if gn.get("ok"):
            return gn

    # 1. DuckDuckGo Instant Answer
    try:
        r = requests.get(
            "https://api.duckduckgo.com/",
            params={"q": q, "format": "json", "no_html": 1, "skip_disambig": 1},
            headers={"User-Agent": "Mirel3D/1.0"},
            timeout=5.0,
        )
        if r.ok:
            data = r.json()
            ans = (data.get("AbstractText") or data.get("Answer") or "").strip()
            url = (data.get("AbstractURL") or "").strip()
            if ans:
                short = ans[:360].rstrip()
                _log_web(f"ddg ok query={q!r} len={len(short)}")
                return {"ok": True, "text": short, "url": url}
    except Exception as exc:
        _log_web(f"ddg error: {exc}")

    # 2. Wikipedia RU -> EN summary
    for lang in ("ru", "en"):
        try:
            sr = requests.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": q, "srlimit": 1, "format": "json"},
                headers={"User-Agent": "Mirel3D/1.0"},
                timeout=5.0,
            )
            if sr.ok:
                hits = sr.json().get("query", {}).get("search") or []
                if hits:
                    title = hits[0]["title"]
                    ex = requests.get(
                        f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title.replace(' ', '_'))}",
                        headers={"User-Agent": "Mirel3D/1.0"},
                        timeout=5.0,
                    )
                    if ex.ok:
                        ed = ex.json()
                        extract = re.sub(r"\s+", " ", str(ed.get("extract", ""))).strip()
                        page_url = (ed.get("content_urls", {}).get("desktop", {}) or {}).get("page", "")
                        if extract:
                            short = extract[:360].rstrip()
                            _log_web(f"wiki_{lang} ok query={q!r} title={title!r}")
                            return {"ok": True, "text": f"{title}: {short}", "url": page_url}
        except Exception as exc:
            _log_web(f"wiki_{lang} error: {exc}")

    # 3. Google News RSS (свежие новости, патчи игр, курсы, события)
    try:
        import xml.etree.ElementTree as ET
        rss_url = f"https://news.google.com/rss/search?q={quote(q)}&hl=ru&gl=RU&ceid=RU:ru"
        rr = requests.get(rss_url, headers={"User-Agent": "Mirel3D/1.0"}, timeout=5.0)
        if rr.ok and rr.text:
            root = ET.fromstring(rr.text)
            items = []
            first_link = ""
            for item in root.findall("./channel/item")[:3]:
                t = re.sub(r"\s+", " ", str(item.findtext("title") or "")).strip()
                if t:
                    items.append(t)
                if not first_link:
                    first_link = str(item.findtext("link") or "").strip()
            if items:
                summary = " | ".join(items)[:380]
                _log_web(f"gnews ok query={q!r} count={len(items)}")
                return {"ok": True, "text": summary, "url": first_link}
    except Exception as exc:
        _log_web(f"gnews error: {exc}")

    return {"ok": False, "text": "", "url": ""}


def resolve_social_or_video_url(raw_text):
    """
    Распознаёт запросы открытия каналов, профилей и поиска на YouTube / TikTok / Twitch / Telegram / GitHub.
    Возвращает dict {"url": ..., "label": ..., "platform": ...} или None.
    """
    txt = re.sub(r"\s+", " ", str(raw_text or "").strip()).strip()
    if not txt:
        return None
    low = txt.lower().replace("ё", "е")

    # Убираем вежливые префиксы и глаголы открытия/поиска
    cleaned = low
    for _ in range(5):
        prev = cleaned
        cleaned = re.sub(
            r"^(?:привет|эй|слушай|пожалуйста|плиз|можешь|давай|мирель|кира|"
            r"открой|открывай|открывайте|запусти|найди|поищи|покажи|включи)(?:-?ка)?\b[,:;\-\s]*",
            "",
            cleaned,
        ).strip()
        if cleaned == prev:
            break

    # Сохраняем оригинальный регистр хвоста для точных ников/названий
    tail_orig = txt[len(txt) - len(cleaned):].strip() if len(cleaned) <= len(txt) else cleaned
    tail_orig = re.sub(r"[.!?,:;\"'«»]+$", "", tail_orig).strip()

    # 1. YouTube (канал / видео / поиск)
    if any(w in low for w in ("ютуб", "youtube", "ют ")):
        is_channel = any(w in low for w in ("канал", "профиль", "блогера", "стримера", "ютубера"))
        want_video = any(w in low for w in ("видео", "ролик", "видос", "выпуск", "клип"))
        want_random = any(w in low for w in ("любую", "любое", "любой", "какую хочешь", "которое хочешь", "которую хочешь", "на свой вкус", "рандом"))
        q = re.sub(
            r"\b(?:на\s+ютубе|в\s+ютубе|на\s+youtube|в\s+youtube|ютубе|ютуб|youtube|канал|профиль|блогера|стримера|ютубера|"
            r"видео|ролик|видос|выпуск|клип|любую|любое|любой|какую-нибудь|какое-нибудь|какую\s+хочешь|которое\s+хочешь|которую\s+хочешь|на\s+свой\s+вкус|рандомное)\b",
            " ",
            tail_orig,
            flags=re.IGNORECASE,
        )
        q = re.sub(r"\s+", " ", q).strip(" ,.-")
        if not q:
            return {"url": "https://www.youtube.com", "label": "YouTube", "platform": "youtube"}

        # Если просят открыть видео (например, «открой мармока в ютубе любую видео которую хочешь») — сразу выбираем ролик!
        if want_video:
            try:
                import random as _rnd
                sr = requests.get(
                    f"https://www.youtube.com/results?search_query={quote(q)}",
                    headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "ru-RU,ru;q=0.9"},
                    timeout=5.0,
                )
                if sr.ok:
                    vids = list(dict.fromkeys(re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', sr.text)))
                    if vids:
                        vid = _rnd.choice(vids[:6]) if want_random else vids[0]
                        v_url = f"https://www.youtube.com/watch?v={vid}"
                        _log_web(f"youtube_video resolved={v_url} query={q!r} random={want_random}")
                        return {"url": v_url, "label": f"видео по запросу «{q}» на YouTube", "platform": "youtube"}
            except Exception:
                pass

        # Если это канал или похоже на @handle/ник без лишних слов — пробуем прямой @handle или вытаскиваем из поиска YouTube
        handle = q.lstrip("@").strip()
        if is_channel or (" " not in handle and re.match(r"^[a-zA-Z0-9._\-]{2,40}$", handle)):
            cand_url = f"https://www.youtube.com/@{quote(handle)}"
            try:
                r = requests.get(cand_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=4.0, allow_redirects=True)
                if r.status_code == 200 and f"/@{handle}".lower() in r.url.lower():
                    _log_web(f"youtube_channel direct={r.url}")
                    return {"url": r.url, "label": f"YouTube-канал @{handle}", "platform": "youtube"}
            except Exception:
                pass
            # Пробуем найти первую ссылку /@handle в поиске YouTube
            try:
                sr = requests.get(
                    f"https://www.youtube.com/results?search_query={quote(q)}",
                    headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "ru-RU,ru;q=0.9"},
                    timeout=5.0,
                )
                if sr.ok:
                    m_h = re.search(r'"canonicalBaseUrl":"(/[@a-zA-Z0-9_.\-/]+)"', sr.text)
                    if m_h:
                        found_url = "https://www.youtube.com" + m_h.group(1)
                        _log_web(f"youtube_channel resolved={found_url} query={q!r}")
                        return {"url": found_url, "label": f"YouTube-канал {q}", "platform": "youtube"}
            except Exception:
                pass

        return {"url": f"https://www.youtube.com/results?search_query={quote(q)}", "label": f"поиск на YouTube: {q}", "platform": "youtube"}

    # 2. TikTok (профиль / поиск)
    if any(w in low for w in ("тикток", "тик ток", "тик-ток", "tiktok")):
        q = re.sub(
            r"\b(?:в\s+тиктоке|в\s+тик\s+токе|на\s+тиктоке|тикток|тик\s+ток|тик-ток|tiktok|канал|профиль|аккаунт)\b",
            " ",
            tail_orig,
            flags=re.IGNORECASE,
        )
        q = re.sub(r"\s+", " ", q).strip(" ,.-")
        if not q:
            return {"url": "https://www.tiktok.com", "label": "TikTok", "platform": "tiktok"}
        handle = q.lstrip("@").strip()
        if " " not in handle and re.match(r"^[a-zA-Z0-9._]{2,35}$", handle):
            return {"url": f"https://www.tiktok.com/@{quote(handle)}", "label": f"TikTok @{handle}", "platform": "tiktok"}
        return {"url": f"https://www.tiktok.com/search?q={quote(q)}", "label": f"поиск в TikTok: {q}", "platform": "tiktok"}

    # 3. Twitch (канал / поиск)
    if any(w in low for w in ("твич", "twitch")):
        q = re.sub(
            r"\b(?:на\s+твиче|в\s+твиче|на\s+twitch|твич|twitch|канал|стрим|профиль)\b",
            " ",
            tail_orig,
            flags=re.IGNORECASE,
        )
        q = re.sub(r"\s+", " ", q).strip(" ,.-")
        if not q:
            return {"url": "https://www.twitch.tv", "label": "Twitch", "platform": "twitch"}
        handle = q.lstrip("@").strip()
        if " " not in handle and re.match(r"^[a-zA-Z0-9_]{2,35}$", handle):
            return {"url": f"https://www.twitch.tv/{quote(handle)}", "label": f"Twitch {handle}", "platform": "twitch"}
        return {"url": f"https://www.twitch.tv/search?term={quote(q)}", "label": f"поиск на Twitch: {q}", "platform": "twitch"}

    return None
