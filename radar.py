#!/usr/bin/env python3
"""YouTube-радар ажиотажа в режиме дайджеста для нарезчиков (Python stdlib only)."""

from __future__ import annotations

import html
import json
import math
import os
import re
import sqlite3
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# Конфигурация из переменных окружения / GitHub Secrets
YT_API_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()

DB_PATH = os.environ.get("DB_PATH", "data/radar.db")
CHANNELS_FILE = os.environ.get("CHANNELS_FILE", "channels.txt")

# Пороги качества (отсекаем Shorts и мелкий шум)
MIN_VIEWS = int(os.environ.get("MIN_VIEWS", "20000"))
OUTLIER_MULT = float(os.environ.get("OUTLIER_MULT", "2.5"))
MIN_DELTA = int(os.environ.get("MIN_DELTA", "5000"))
MAX_AGE_H = float(os.environ.get("MAX_AGE_H", "36"))
MIN_DURATION_SEC = int(os.environ.get("MIN_DURATION_SEC", "90"))
CHECK_INTERVAL_MIN = int(os.environ.get("CHECK_INTERVAL_MIN", "30"))

# Настройки кластеров ("Общий инфоповод")
CLUSTER_MAX_AGE_H = float(os.environ.get("CLUSTER_MAX_AGE_H", "30"))
CLUSTER_MIN_VIEWS = int(os.environ.get("CLUSTER_MIN_VIEWS", "15000"))
CLUSTER_MIN_CHANNELS = int(os.environ.get("CLUSTER_MIN_CHANNELS", "2"))

# Режим сводки: по умолчанию в 13:00 и 20:00 по времени Казахстана (UTC+5)
TZ_OFFSET_HOURS = int(os.environ.get("TZ_OFFSET_HOURS", "5"))
_raw_hours = [int(h.strip()) for h in os.environ.get("DIGEST_HOURS", "13,20").split(",") if h.strip().isdigit()]
DIGEST_HOURS = sorted({h for h in _raw_hours if 0 <= h <= 23}) or [13, 20]
DIGEST_WINDOW_HOURS = int(os.environ.get("DIGEST_WINDOW_HOURS", "3"))
DIGEST_TOP_N = int(os.environ.get("DIGEST_TOP_N", "3"))

# 0 = строго тихо между сводками. Поставь например "6.0", если нужны мгновенные алерты на мегахиты.
INSTANT_MEGA_MULT = float(os.environ.get("INSTANT_MEGA_MULT", "0"))

# После 27.08.2026 YouTube считает просмотры с момента старта воспроизведения.
POST_VIEW_CHANGE_TS = int(datetime(2026, 8, 27, tzinfo=timezone.utc).timestamp())

YT_API_BASE = "https://www.googleapis.com/youtube/v3"


def stem_word(w: str) -> str:
    return w[:5] if len(w) >= 6 else w


STOPWORDS = {
    "этот", "этого", "этой", "этом", "если", "когда", "после", "перед", "очень",
    "просто", "только", "даже", "теперь", "здесь", "меня", "тебя", "него", "себя",
    "чтобы", "было", "будет", "были", "есть", "может", "надо", "нужно", "какой",
    "какая", "какие", "такой", "такая", "один", "одна", "свой", "свою", "свои",
    "весь", "всех", "всей", "всем", "тоже", "почти", "более", "через", "между",
    "около", "куда", "откуда", "зачем", "почему", "правда", "сегодня", "вчера",
    "завтра", "снова", "опять", "видео", "ролик", "канал", "стрим", "стрима",
    "стриме", "стримы", "твич", "твича", "нарезка", "нарезки", "клип", "клипы",
    "момент", "моменты", "часть", "полное", "лучшее", "лучшие", "лучший", "худший",
    "самое", "самый", "самые", "смотрит", "смотреть", "смотрим", "реакция", "реакцию",
    "реакт", "сказал", "сказали", "реально", "прикол", "угар", "жесть", "смех",
    "подпишись", "лайк", "угадай", "угадать", "угадывают", "сможет", "попробует",
    "поднять", "тяжелый", "инсайд", "инсайды", "рассказал", "показал", "высказался",
    "отреагировал", "обсуждает", "ответил", "попал", "увидел", "сделал", "нашел",
    "купил", "подарил", "провел", "встретил", "играет", "прохождение", "обзор",
    "выпуск", "серия", "челлендж", "новый", "новая", "новое", "новые", "первый",
    "второй", "больше", "меньше", "против", "вместе", "всего", "сразу", "происходит",
    "shorts", "short", "twitch", "clip", "clips", "stream", "live", "part", "best",
    "full", "video", "from", "with", "that", "this", "what", "when", "your", "have",
    "about", "prod", "feat", "edit", "watch", "react", "reacts", "highlights",
}

# Имена/ники стримеров сами по себе не образуют «инфоповод» — нужно хотя бы 1 слово о самой теме.
STREAMER_NAMES = {
    "кореш", "кореша", "парадеевич", "равшан", "бустер", "эвелон", "литвин",
    "братишкин", "шадоукек", "строго", "сасавот", "зубарев", "ренатко", "эксайл",
    "стинт", "мокривский", "пятерка", "сатир", "куертов", "айдар", "ростик",
    "кокошка", "сквозьбаб", "дипинс", "данжер", "горилла", "данила", "леша",
    "даня", "миша", "слава", "дима", "саша", "вова", "егор", "илья", "коля",
    "ваня", "аня", "катя", "даша", "оля", "юля", "максим", "никита", "артем",
    "кирилл", "макс", "стас", "денис", "андрей", "антон", "рома", "игорь",
    "олег", "тимур", "вадим", "koresh", "paradeevich", "ravshan", "buster",
    "evelone", "litvin", "bratishkin", "shadowkek", "strogo", "sasavot",
    "zubarev", "renatko", "exile", "stint", "mokrivsky", "satyr", "deepins",
    "t2x2", "5opka", "gazan",
}

STOP_STEMS = {stem_word(w.lower().replace("ё", "е")) for w in STOPWORDS}
NAME_STEMS = {stem_word(w.lower().replace("ё", "е")) for w in STREAMER_NAMES}


def http_json(url: str, data: dict | None = None, safe_label: str = "API") -> dict:
    """Выполняет HTTP-запрос и не печатает секреты в логах при ошибке."""
    headers = {"User-Agent": "yt-hype-radar/2.0"}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="ignore")
        detail = f"HTTP {e.code}"
        try:
            err_json = json.loads(raw)
            if "error" in err_json:
                msg = err_json["error"].get("message") if isinstance(err_json["error"], dict) else err_json["error"]
                if msg:
                    detail = f"HTTP {e.code}: {msg}"
        except Exception:
            if raw:
                detail = f"HTTP {e.code}: {raw[:180]}"
        raise RuntimeError(f"{safe_label} error -> {detail}") from None


def yt_get(endpoint: str, params: dict) -> dict:
    p = dict(params)
    p["key"] = YT_API_KEY
    url = f"{YT_API_BASE}/{endpoint}?{urllib.parse.urlencode(p)}"
    return http_json(url, safe_label=f"YouTube/{endpoint}")


def tg_send(text: str, disable_preview: bool = True) -> None:
    if not text.strip():
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    for chunk in split_message(text, 3900):
        payload = {
            "chat_id": TG_CHAT_ID,
            "text": chunk,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": disable_preview},
        }
        try:
            http_json(url, data=payload, safe_label="Telegram/sendMessage")
        except Exception as exc:
            print(f"[WARN] Не удалось отправить сообщение в Telegram: {exc}")


def split_message(text: str, limit: int = 3900) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks, buf = [], ""
    for line in text.splitlines(keepends=True):
        if len(buf) + len(line) > limit and buf:
            chunks.append(buf.strip())
            buf = ""
        buf += line
    if buf.strip():
        chunks.append(buf.strip())
    return chunks


def init_db() -> sqlite3.Connection:
    parent = os.path.dirname(DB_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS kv (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS channels (
            channel_id TEXT PRIMARY KEY,
            handle TEXT,
            title TEXT,
            uploads_playlist TEXT,
            added_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS removed_targets (
            target TEXT PRIMARY KEY,
            removed_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS videos (
            video_id TEXT PRIMARY KEY,
            channel_id TEXT,
            title TEXT,
            published_ts INTEGER,
            duration_sec INTEGER,
            first_seen_ts INTEGER
        );
        CREATE TABLE IF NOT EXISTS snapshots (
            video_id TEXT,
            ts INTEGER,
            views INTEGER,
            likes INTEGER,
            comments INTEGER,
            PRIMARY KEY (video_id, ts)
        );
        CREATE INDEX IF NOT EXISTS idx_snapshots_vid_ts ON snapshots (video_id, ts);
        CREATE TABLE IF NOT EXISTS video_alerts (
            video_id TEXT,
            alert_type TEXT,
            last_views INTEGER,
            ts INTEGER,
            PRIMARY KEY (video_id, alert_type)
        );
        CREATE TABLE IF NOT EXISTS cluster_alerts (
            cluster_key TEXT PRIMARY KEY,
            ts INTEGER
        );
        """
    )
    conn.commit()
    return conn


def kv_get(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def parse_target(raw: str) -> tuple[str, str] | None:
    """Распознаёт youtube.com/@handle, /channel/UC..., @handle, UC-ID и markdown-ссылки."""
    s = urllib.parse.unquote(raw.strip())
    if not s or s.startswith("#"):
        return None

    md = re.search(r"\]\((https?://[^)\s]+)\)", s)
    if md:
        s = md.group(1)
    s = s.strip("[]()<>\"',;")

    m = re.search(r"/channel/(UC[a-zA-Z0-9_-]{22})", s)
    if m:
        return ("id", m.group(1))
    if re.fullmatch(r"UC[a-zA-Z0-9_-]{22}", s):
        return ("id", s)

    m = re.search(r"/@([^/?&#\s\)\]]+)", s)
    if m:
        return ("handle", "@" + m.group(1))
    if s.startswith("@"):
        cleaned = s.split("/")[0].split("?")[0].strip()
        return ("handle", cleaned) if len(cleaned) > 1 else None

    if " " not in s and "/" not in s and "." not in s:
        return ("handle", "@" + s)
    return None


def resolve_channel(target_kind: str, target_val: str) -> dict | None:
    params = {"part": "snippet,contentDetails"}
    if target_kind == "id":
        params["id"] = target_val
    else:
        params["forHandle"] = target_val
    data = yt_get("channels", params)
    items = data.get("items", [])
    if not items:
        return None
    item = items[0]
    uploads = item.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
    if not uploads:
        return None
    handle = item.get("snippet", {}).get("customUrl") or target_val
    if handle and not handle.startswith("@") and target_kind == "handle":
        handle = target_val
    return {
        "channel_id": item["id"],
        "handle": handle,
        "title": item["snippet"].get("title", handle),
        "uploads_playlist": uploads,
    }


def parse_iso_duration(iso: str) -> int:
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not m:
        return 0
    days, hours, mins, secs = (int(x) if x else 0 for x in m.groups())
    return days * 86400 + hours * 3600 + mins * 60 + secs


def parse_ts(iso: str) -> int:
    if not iso:
        return int(time.time())
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def fmt_num(n: float | int) -> str:
    n = float(n)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(int(n))
