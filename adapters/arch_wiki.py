"""
Модуль интеграции с Arch Wiki, официальными репозиториями Arch и AUR (Linux-first).

Функции:
  - search_arch_wiki(query, limit=3): поиск статей и решений на wiki.archlinux.org.
  - check_package_safety(pkg_name): проверка пакета в Arch Repos / AUR / Arch Wiki перед установкой.
  - diagnose_error_with_wiki(error_text): поиск решения ошибки Linux в Arch Wiki.
"""

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests

IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).resolve().parent.parent
LOG_FILE = BASE_DIR / "mirel.log"

ARCH_WIKI_API = "https://wiki.archlinux.org/api.php"
ARCH_PKG_API = "https://archlinux.org/packages/search/json/"
AUR_RPC_API = "https://aur.archlinux.org/rpc/v5/info"

_WIKI_HEADERS = {"User-Agent": "Mirel3D-Assistant/1.0 (+https://wiki.archlinux.org)"}

_WARNING_KEYWORDS = (
    "deprecated", "unmaintained", "discontinued", "abandoned",
    "security", "vulnerability", "malware", "unsafe", "broken", "do not use",
)

_RU_TO_LINUX_HINT = {
    "вайфай": "wifi",
    "блютуз": "bluetooth",
    "звук": "pipewire audio",
    "микрофон": "pipewire microphone",
    "экран": "wayland display",
    "видеокарта": "amdgpu nvidia",
    "драйвер": "driver",
    "разрешение": "xrandr monitor resolution",
    "пакет": "pacman",
    "права": "permission polkit sudo",
    "загрузка": "systemd boot",
    "сеть": "networkmanager",
    "шрифт": "fonts",
    "раскладка": "keyboard layout",
}


def _log_wiki(msg):
    line = f"[wiki] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def _strip_html(text):
    clean = re.sub(r"<[^>]+>", "", str(text or ""))
    clean = clean.replace("&quot;", '"').replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return re.sub(r"\s+", " ", clean).strip()


def _normalize_wiki_query(query):
    raw = str(query or "").strip()
    if not raw:
        return ""
    # Если уже есть английские/технические слова, оставляем их с приоритетом
    tech_tokens = re.findall(r"[a-zA-Z0-9_.:\-/]{2,}", raw)
    if tech_tokens and len(" ".join(tech_tokens)) >= 4:
        return " ".join(tech_tokens[:10])
    low = raw.lower().replace("ё", "е")
    mapped = []
    for k, v in _RU_TO_LINUX_HINT.items():
        if k in low:
            mapped.append(v)
    if mapped:
        return " ".join(mapped[:4])
    return raw


def _wiki_search_raw(srquery, limit=3):
    resp = requests.get(
        ARCH_WIKI_API,
        params={
            "action": "query",
            "list": "search",
            "srsearch": srquery,
            "srlimit": max(1, min(5, int(limit))),
            "format": "json",
        },
        headers=_WIKI_HEADERS,
        timeout=5.0,
    )
    resp.raise_for_status()
    return resp.json().get("query", {}).get("search", [])


def search_arch_wiki(query, limit=3):
    """Ищет статьи на wiki.archlinux.org (с пошаговым упрощением длинных ошибок) и возвращает выжимки + ссылки."""
    q = _normalize_wiki_query(query)
    if not q:
        return {"ok": False, "query": "", "items": [], "error": "пустой запрос"}

    try:
        hits = _wiki_search_raw(q, limit=limit)
        if not hits and q != str(query).strip():
            hits = _wiki_search_raw(str(query).strip(), limit=limit)
        # Если длинный запрос об ошибке с AND-логикой не дал результатов — сужаем до 3 и затем 2/1 ключевых слов
        if not hits:
            toks = [t for t in re.split(r"\s+", q) if t and t.lower() not in ("failed", "error", "fatal", "cannot", "unable")]
            for n in (3, 2, 1):
                if len(toks) >= n:
                    sub_q = " ".join(toks[:n])
                    if sub_q and sub_q != q:
                        hits = _wiki_search_raw(sub_q, limit=limit)
                        if hits:
                            q = sub_q
                            break

        titles = [h.get("title", "") for h in hits if h.get("title")]
        extracts = {}
        if titles:
            ex_resp = requests.get(
                ARCH_WIKI_API,
                params={
                    "action": "query",
                    "prop": "extracts",
                    "exintro": 1,
                    "explaintext": 1,
                    "exchars": 700,
                    "titles": "|".join(titles[:3]),
                    "format": "json",
                },
                headers=_WIKI_HEADERS,
                timeout=5.0,
            )
            if ex_resp.ok:
                pages = ex_resp.json().get("query", {}).get("pages", {})
                for p in pages.values():
                    t = p.get("title", "")
                    if t:
                        ext = re.sub(r"\[\[[a-zA-Z\-]+:[^\]]+\]\]", "", str(p.get("extract", "")))
                        extracts[t] = re.sub(r"\s+", " ", ext).strip()

        items = []
        for h in hits[:limit]:
            title = str(h.get("title", "")).strip()
            if not title:
                continue
            url = f"https://wiki.archlinux.org/title/{quote(title.replace(' ', '_'))}"
            items.append({
                "title": title,
                "url": url,
                "snippet": _strip_html(h.get("snippet", "")),
                "extract": extracts.get(title, ""),
            })
        _log_wiki(f"search query={q!r} results={len(items)} top={[i['title'] for i in items]}")
        return {"ok": bool(items), "query": q, "items": items, "error": "" if items else "ничего не найдено"}
    except Exception as exc:
        _log_wiki(f"search_error query={q!r} err={exc}")
        return {"ok": False, "query": q, "items": [], "error": str(exc)}


def _check_local_pacman_repo(pkg_name):
    """Быстрая локальная проверка пакета через pacman -Si (без root)."""
    if not shutil.which("pacman"):
        return None
    try:
        res = subprocess.run(["pacman", "-Si", pkg_name], capture_output=True, text=True, timeout=3.0, check=False)
        if res.returncode == 0 and res.stdout.strip():
            repo = ""
            desc = ""
            url = ""
            for line in res.stdout.splitlines():
                if line.startswith("Repository") or line.startswith("Репозиторий"):
                    repo = line.split(":", 1)[1].strip()
                elif line.startswith("Description") or line.startswith("Описание"):
                    desc = line.split(":", 1)[1].strip()
                elif line.startswith("URL"):
                    url = line.split(":", 1)[1].strip()
            return {"repo": repo or "official", "desc": desc, "url": url}
    except Exception:
        pass
    return None


def check_package_safety(pkg_name):
    """
    Проверяет пакет перед установкой через:
      1) официальные репозитории Arch (pacman -Si + archlinux.org JSON API),
      2) AUR RPC v5 (голоса, мейнтейнер, out-of-date),
      3) Arch Wiki (описание и наличие предупреждений об опасности/устаревании).
    """
    pkg = str(pkg_name or "").strip().lower()
    if not pkg or not re.match(r"^[a-z0-9@._+\-]{2,64}$", pkg):
        return {"safe": False, "level": "blocked", "pkg": pkg, "reason": "недопустимое имя пакета"}

    # Защита от установки/перезаписи критических низкоуровневых пакетов или инъекций
    try:
        from system_control import DENY_SYSTEM_COMMANDS
        if pkg in DENY_SYSTEM_COMMANDS:
            return {"safe": False, "level": "blocked", "pkg": pkg, "reason": f"пакет {pkg!r} в denylist"}
    except Exception:
        pass

    wiki_res = search_arch_wiki(pkg, limit=2)
    wiki_items = wiki_res.get("items") or []
    wiki_top = wiki_items[0] if wiki_items else {}
    wiki_title = wiki_top.get("title", "")
    wiki_url = wiki_top.get("url", "")
    wiki_summary = (wiki_top.get("extract") or wiki_top.get("snippet") or "")[:280]
    wiki_blob = f"{wiki_title} {wiki_summary}".lower()
    wiki_warn = next((kw for kw in _WARNING_KEYWORDS if kw in wiki_blob), None)

    # 1. Официальный репозиторий Arch
    local_info = _check_local_pacman_repo(pkg)
    official_info = None
    if local_info:
        official_info = local_info
    else:
        try:
            r = requests.get(ARCH_PKG_API, params={"name": pkg}, headers=_WIKI_HEADERS, timeout=4.5)
            if r.ok:
                results = r.json().get("results") or []
                if results:
                    top = results[0]
                    official_info = {
                        "repo": top.get("repo", "official"),
                        "desc": top.get("pkgdesc", ""),
                        "url": top.get("url", ""),
                    }
        except Exception as exc:
            _log_wiki(f"arch_pkg_api warn pkg={pkg}: {exc}")

    if official_info:
        safe_flag = wiki_warn not in ("malware", "unsafe", "security")
        level = "official" if safe_flag else "caution"
        reason = (
            f"официальный репозиторий Arch ({official_info['repo']}): {official_info.get('desc', '')}".strip()
            if safe_flag
            else f"в Arch Wiki найдено предупреждение ({wiki_warn})"
        )
        _log_wiki(f"pkg_check pkg={pkg} source=official repo={official_info['repo']} safe={safe_flag} wiki={wiki_url or '-'}")
        return {
            "safe": safe_flag,
            "level": level,
            "source": "pacman",
            "pkg": pkg,
            "repo": official_info["repo"],
            "desc": official_info.get("desc", ""),
            "aur_votes": None,
            "wiki_title": wiki_title,
            "wiki_url": wiki_url,
            "wiki_summary": wiki_summary,
            "wiki_warn": wiki_warn,
            "reason": reason,
        }

    # 2. AUR RPC
    try:
        r_aur = requests.get(AUR_RPC_API, params={"arg[]": pkg}, headers=_WIKI_HEADERS, timeout=4.5)
        if r_aur.ok:
            aur_results = r_aur.json().get("results") or []
            if aur_results:
                a = aur_results[0]
                votes = int(a.get("NumVotes") or 0)
                maintainer = a.get("Maintainer")
                out_of_date = a.get("OutOfDate")
                desc = str(a.get("Description") or "")
                cautions = []
                if not maintainer:
                    cautions.append("нет мейнтейнера (orphan)")
                if votes < 10:
                    cautions.append(f"мало голосов в AUR ({votes})")
                if out_of_date:
                    cautions.append("помечен OutOfDate")
                if wiki_warn:
                    cautions.append(f"предупреждение в Arch Wiki ({wiki_warn})")
                safe_flag = len(cautions) == 0
                level = "aur_trusted" if safe_flag else "aur_caution"
                reason = (
                    f"проверенный AUR-пакет (голосов: {votes}, мейнтейнер: {maintainer})"
                    if safe_flag
                    else "AUR требует подтверждения: " + ", ".join(cautions)
                )
                _log_wiki(f"pkg_check pkg={pkg} source=aur votes={votes} maintainer={maintainer} safe={safe_flag} wiki={wiki_url or '-'}")
                return {
                    "safe": safe_flag,
                    "level": level,
                    "source": "aur",
                    "pkg": pkg,
                    "repo": "AUR",
                    "desc": desc,
                    "aur_votes": votes,
                    "wiki_title": wiki_title,
                    "wiki_url": wiki_url,
                    "wiki_summary": wiki_summary,
                    "wiki_warn": wiki_warn,
                    "reason": reason,
                }
    except Exception as exc:
        _log_wiki(f"aur_api warn pkg={pkg}: {exc}")

    _log_wiki(f"pkg_check pkg={pkg} source=none safe=False wiki={wiki_url or '-'}")
    return {
        "safe": False,
        "level": "unknown",
        "source": "none",
        "pkg": pkg,
        "repo": "",
        "desc": "",
        "aur_votes": None,
        "wiki_title": wiki_title,
        "wiki_url": wiki_url,
        "wiki_summary": wiki_summary,
        "wiki_warn": wiki_warn,
        "reason": f"пакет '{pkg}' не найден ни в официальных репозиториях Arch, ни в AUR",
    }


def extract_error_keywords(raw_text):
    """Вытаскивает суть ошибки Linux из текста экрана или вопроса пользователя для поиска в Arch Wiki."""
    txt = str(raw_text or "").strip()
    if not txt:
        return ""
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    err_lines = [
        l for l in lines
        if re.search(r"(?:error|failed|fatal|denied|panic|segfault|cannot|unable|timeout|broken|conflict|ошибка|не удалось)", l, re.I)
    ]
    focus = " ".join(err_lines[:2]) if err_lines else txt
    # Берём английские технические слова/коды ошибок в приоритете
    tech = re.findall(r"[a-zA-Z0-9_.\-/]{3,}", focus)
    stop = {"the", "and", "for", "with", "from", "that", "this", "line", "file", "http", "https"}
    filtered = [t for t in tech if t.lower() not in stop]
    if filtered:
        return " ".join(filtered[:7])
    return _normalize_wiki_query(focus[:140])


def diagnose_error_with_wiki(error_text):
    """Ищет решение ошибки Linux в Arch Wiki и возвращает структурированный результат."""
    q = extract_error_keywords(error_text) or str(error_text or "").strip()
    res = search_arch_wiki(q, limit=2)
    items = res.get("items") or []
    if not items:
        return {
            "ok": False,
            "query": q,
            "summary": f"Поисковый запрос «{q}» на Arch Wiki пока ничего точного не дал.",
            "url": "",
        }
    top = items[0]
    snippet = (top.get("extract") or top.get("snippet") or "")[:360]
    summary = f"По Arch Wiki («{top['title']}»): {snippet} ({top['url']})"
    _log_wiki(f"diagnose query={q!r} matched={top['title']!r}")
    return {
        "ok": True,
        "query": q,
        "title": top["title"],
        "url": top["url"],
        "extract": snippet,
        "summary": summary,
    }


def check_arch_news_warnings(limit=3):
    """Проверяет свежие новости Arch Linux (archlinux.org/feeds/news/) на наличие предупреждений manual intervention."""
    try:
        r = requests.get("https://archlinux.org/feeds/news/", headers=_WIKI_HEADERS, timeout=4.5)
        if not r.ok:
            return []
        import xml.etree.ElementTree as ET
        root = ET.fromstring(r.text)
        items = root.findall(".//item")[:limit]
        warnings = []
        for it in items:
            title = (it.findtext("title") or "").strip()
            desc = _strip_html(it.findtext("description") or "")
            blob = f"{title} {desc}".lower()
            if any(w in blob for w in ("manual intervention", "intervention required", "breaking", "action required")):
                warnings.append(title)
        if warnings:
            _log_wiki(f"arch_news_warnings={warnings!r}")
        return warnings
    except Exception:
        return []
