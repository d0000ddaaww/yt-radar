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
QUEUE_PATH = os.environ.get("QUEUE_PATH", "data/clip_queue.json")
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

# Режим сводки: по умолчанию в 13:00 и 21:00 по времени Казахстана (UTC+5)
TZ_OFFSET_HOURS = int(os.environ.get("TZ_OFFSET_HOURS", "5"))
_raw_hours = [int(h.strip()) for h in os.environ.get("DIGEST_HOURS", "13,21").split(",") if h.strip().isdigit()]
DIGEST_HOURS = sorted({h for h in _raw_hours if 0 <= h <= 23}) or [13, 21]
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


def enqueue_top_clip(picked: list[dict], slot_key: str) -> dict | None:
    """Кладёт в data/clip_queue.json самое вирусное видео из сводки (без дублей)."""
    if not picked:
        return None

    parent = os.path.dirname(QUEUE_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)

    queue: list[dict] = []
    if os.path.exists(QUEUE_PATH):
        try:
            with open(QUEUE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                queue = data
        except Exception:
            queue = []

    queued_ids = {str(item.get("video_id") or "").strip() for item in queue}
    chosen = next(
        (it for it in picked if str(it.get("video_id") or "").strip() not in queued_ids),
        None,
    )
    if chosen is None:
        return None

    vid = str(chosen["video_id"]).strip()
    parts = slot_key.rsplit("-", 1)
    slot_label = f"{parts[0]} {parts[1]}:00" if len(parts) == 2 else slot_key

    entry = {
        "video_id": vid,
        "url": f"https://www.youtube.com/watch?v={vid}",
        "title": str(chosen.get("title") or "").strip(),
        "channel": str(chosen.get("ch_title") or "").strip(),
        "slot": slot_label,
        "score": round(float(chosen.get("score") or 0.0), 2),
        "views": int(chosen.get("views") or 0),
        "ratio": round(float(chosen["ratio"]), 2) if chosen.get("ratio") is not None else None,
    }
    queue.append(entry)
    with open(QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(queue[-30:], f, ensure_ascii=False, indent=2)
    return entry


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


def fmt_duration(sec: int) -> str:
    if sec <= 0:
        return "—"
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_age(age_h: float) -> str:
    if age_h < 1:
        return f"{max(1, int(age_h * 60))} мин"
    if age_h < 48:
        return f"{age_h:.1f} ч"
    return f"{age_h / 24:.1f} дн"


def fetch_channel_videos(uploads_playlist: str) -> list[dict]:
    data = yt_get(
        "playlistItems",
        {"part": "snippet,contentDetails", "playlistId": uploads_playlist, "maxResults": 50},
    )
    meta: dict[str, dict] = {}
    for item in data.get("items", []):
        cd = item.get("contentDetails", {})
        sn = item.get("snippet", {})
        vid = cd.get("videoId")
        title = sn.get("title", "")
        if not vid or title in ("Deleted video", "Private video"):
            continue
        pub_raw = cd.get("videoPublishedAt") or sn.get("publishedAt")
        if not pub_raw:
            continue
        meta[vid] = {"video_id": vid, "title": title, "published_ts": parse_ts(pub_raw)}

    if not meta:
        return []

    vids = list(meta.keys())
    results: list[dict] = []
    for i in range(0, len(vids), 50):
        chunk = vids[i : i + 50]
        vdata = yt_get("videos", {"part": "statistics,contentDetails", "id": ",".join(chunk)})
        for item in vdata.get("items", []):
            vid = item["id"]
            if vid not in meta:
                continue
            stats = item.get("statistics", {})
            dur = parse_iso_duration(item.get("contentDetails", {}).get("duration", ""))
            entry = dict(meta[vid])
            entry["views"] = int(stats.get("viewCount", 0))
            entry["likes"] = int(stats.get("likeCount", 0))
            entry["comments"] = int(stats.get("commentCount", 0))
            entry["duration_sec"] = dur
            results.append(entry)
    return results


def save_video_batch(conn: sqlite3.Connection, channel_id: str, videos: list[dict], now: int) -> None:
    for v in videos:
        conn.execute(
            """
            INSERT INTO videos (video_id, channel_id, title, published_ts, duration_sec, first_seen_ts)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(video_id) DO UPDATE SET
                title = excluded.title,
                duration_sec = excluded.duration_sec
            """,
            (v["video_id"], channel_id, v["title"], v["published_ts"], v["duration_sec"], now),
        )
        conn.execute(
            """
            INSERT INTO snapshots (video_id, ts, views, likes, comments)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(video_id, ts) DO UPDATE SET
                views = excluded.views,
                likes = excluded.likes,
                comments = excluded.comments
            """,
            (v["video_id"], now, v["views"], v["likes"], v["comments"]),
        )


def compute_baseline(conn: sqlite3.Connection, channel_id: str, now: int) -> tuple[float | None, int]:
    """Медиана просмотров последних 30 видео канала старше 24 часов."""
    rows = conn.execute(
        """
        SELECT v.published_ts, s.views
        FROM videos v
        JOIN snapshots s ON s.video_id = v.video_id
          AND s.ts = (SELECT MAX(ts) FROM snapshots s2 WHERE s2.video_id = v.video_id)
        WHERE v.channel_id = ?
          AND v.published_ts <= ?
          AND s.views > 0
        ORDER BY v.published_ts DESC
        LIMIT 30
        """,
        (channel_id, now - 24 * 3600),
    ).fetchall()
    post_aug = [r["views"] for r in rows if r["published_ts"] >= POST_VIEW_CHANGE_TS]
    sample = post_aug if len(post_aug) >= 5 else [r["views"] for r in rows]
    if len(sample) < 5:
        return None, len(sample)
    return float(statistics.median(sample)), len(sample)


def get_prev_snapshot(conn: sqlite3.Connection, video_id: str, ref_ts: int) -> sqlite3.Row | None:
    """Берёт снимок 20 мин – 4 ч назад (ближайший к 1 часу), при задержке cron — до 8 ч."""
    row = conn.execute(
        """
        SELECT ts, views FROM snapshots
        WHERE video_id = ? AND ts <= ? AND ts >= ?
        ORDER BY ABS((? - ts) - 3600) ASC
        LIMIT 1
        """,
        (video_id, ref_ts - 1200, ref_ts - 14400, ref_ts),
    ).fetchone()
    if row:
        return row
    return conn.execute(
        """
        SELECT ts, views FROM snapshots
        WHERE video_id = ? AND ts <= ? AND ts >= ?
        ORDER BY ts DESC
        LIMIT 1
        """,
        (video_id, ref_ts - 1200, ref_ts - 28800),
    ).fetchone()


def extract_terms(title: str) -> dict[str, str]:
    words = re.findall(r"[а-яa-z0-9]{4,}", title.lower().replace("ё", "е"))
    terms: dict[str, str] = {}
    for w in words:
        if w.isdigit():
            continue
        stem = stem_word(w)
        if w in STOPWORDS or stem in STOP_STEMS:
            continue
        if stem not in terms or len(w) < len(terms[stem]):
            terms[stem] = w
    return terms


def add_channel_to_db(conn: sqlite3.Connection, target_kind: str, target_val: str, now: int) -> tuple[bool, str]:
    info = resolve_channel(target_kind, target_val)
    if not info:
        return False, f"Не нашёл канал: {html.escape(target_val)}"

    # Сначала забираем видео: если плейлист пустой или даёт 404, канал НЕ попадёт в базу.
    videos = fetch_channel_videos(info["uploads_playlist"])
    if not videos:
        return False, f"⚠️ Пропущен пустой канал: <b>{html.escape(info['title'])}</b> ({html.escape(info['handle'])})"

    cid = info["channel_id"]
    conn.execute("DELETE FROM removed_targets WHERE target IN (?, ?)", (cid.lower(), info["handle"].lower()))
    if target_val.lower() != info["handle"].lower():
        conn.execute("DELETE FROM removed_targets WHERE target = ?", (target_val.lower(),))

    exists = conn.execute("SELECT channel_id FROM channels WHERE channel_id = ?", (cid,)).fetchone()
    conn.execute(
        """
        INSERT INTO channels (channel_id, handle, title, uploads_playlist, added_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(channel_id) DO UPDATE SET
            handle = excluded.handle,
            title = excluded.title,
            uploads_playlist = excluded.uploads_playlist
        """,
        (cid, info["handle"], info["title"], info["uploads_playlist"], now),
    )

    save_video_batch(conn, cid, videos, now)
    conn.commit()
    med, _ = compute_baseline(conn, cid, now)
    med_txt = fmt_num(med) if med is not None else "мало данных"
    verb = "Обновлён" if exists else "Добавлен"
    return True, f"✅ {verb}: <b>{html.escape(info['title'])}</b> ({html.escape(info['handle'])}) — {len(videos)} видео, медиана {med_txt}"


def sync_channels_file(conn: sqlite3.Connection, now: int) -> int:
    if not os.path.exists(CHANNELS_FILE):
        return 0
    added = 0
    with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
        lines = f.readlines()
    for line in lines:
        parsed = parse_target(line)
        if not parsed:
            continue
        kind, val = parsed
        if conn.execute("SELECT 1 FROM removed_targets WHERE target = ?", (val.lower(),)).fetchone():
            continue
        if conn.execute(
            "SELECT 1 FROM channels WHERE LOWER(handle) = ? OR channel_id = ?",
            (val.lower(), val),
        ).fetchone():
            continue
        try:
            ok, msg = add_channel_to_db(conn, kind, val, now)
            if ok:
                added += 1
            print(msg)
        except Exception as exc:
            print(f"[WARN] Ошибка добавления {val}: {exc}")
    return added


def should_alert(conn: sqlite3.Connection, video_id: str, alert_type: str, views: int, factor: float = 2.0) -> bool:
    row = conn.execute(
        "SELECT last_views FROM video_alerts WHERE video_id = ? AND alert_type = ?",
        (video_id, alert_type),
    ).fetchone()
    if not row:
        return True
    return views >= int(row["last_views"] * factor)


def mark_alert(conn: sqlite3.Connection, video_id: str, alert_type: str, views: int, now: int) -> None:
    conn.execute(
        """
        INSERT INTO video_alerts (video_id, alert_type, last_views, ts)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(video_id, alert_type) DO UPDATE SET
            last_views = excluded.last_views,
            ts = excluded.ts
        """,
        (video_id, alert_type, views, now),
    )


def detect_clusters(
    conn: sqlite3.Connection,
    candidates: list[dict],
    now: int,
    mark_sent: bool = True,
) -> tuple[list[str], set[str]]:
    """Ищет реальные свежие темы на 2+ разных каналах (обязательно >= 1 слово не-имя)."""
    if len(candidates) < CLUSTER_MIN_CHANNELS:
        return [], set()

    for c in candidates:
        c["terms"] = extract_terms(c["title"])

    groups: dict[tuple[str, ...], set[int]] = {}
    for i in range(len(candidates)):
        t_i = set(candidates[i]["terms"].keys())
        for j in range(i + 1, len(candidates)):
            if candidates[i]["channel_id"] == candidates[j]["channel_id"]:
                continue
            common = t_i & set(candidates[j]["terms"].keys())
            topic_common = common - NAME_STEMS
            if len(common) >= 2 and len(topic_common) >= 1:
                key = tuple(sorted(common)[:4])
                groups.setdefault(key, set()).update((i, j))

    ranked = []
    for key, idxs in groups.items():
        ch_ids = {candidates[k]["channel_id"] for k in idxs}
        if len(ch_ids) >= CLUSTER_MIN_CHANNELS:
            total_views = sum(candidates[k]["views"] for k in idxs)
            ranked.append((len(ch_ids), total_views, key, idxs))
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)

    blocks: list[str] = []
    used_vids: set[str] = set()
    for n_ch, _, key, idxs in ranked:
        if len(blocks) >= 2:
            break

        # Оставляем по 1 самому просматриваемому ролику от каждого канала
        by_ch: dict[str, dict] = {}
        for k in idxs:
            c = candidates[k]
            cid = c["channel_id"]
            if cid not in by_ch or c["views"] > by_ch[cid]["views"]:
                by_ch[cid] = c

        cluster_vids = {c["video_id"] for c in by_ch.values()}
        if cluster_vids & used_vids:
            continue

        cluster_key = "|".join(key)
        if mark_sent:
            prev = conn.execute("SELECT ts FROM cluster_alerts WHERE cluster_key = ?", (cluster_key,)).fetchone()
            if prev and (now - prev["ts"]) < 24 * 3600:
                continue

        # Тематические слова показываем впереди имён
        ordered_stems = [s for s in key if s not in NAME_STEMS] + [s for s in key if s in NAME_STEMS]
        pretty_words = []
        for stem in ordered_stems:
            word = next((candidates[k]["terms"][stem] for k in idxs if stem in candidates[k]["terms"]), stem)
            pretty_words.append(html.escape(word))

        lines = [
            f"🧩 <b>Общая тема ({n_ch} кан.): {', '.join(pretty_words)}</b>"
        ]
        for c in sorted(by_ch.values(), key=lambda x: x["views"], reverse=True)[:4]:
            lines.append(
                f"• <b>{html.escape(c['channel_title'])}</b>: "
                f"<a href=\"https://youtu.be/{c['video_id']}\">{html.escape(c['title'])}</a> "
                f"({fmt_num(c['views'])})"
            )
        blocks.append("\n".join(lines))
        used_vids.update(cluster_vids)
        if mark_sent:
            conn.execute(
                "INSERT OR REPLACE INTO cluster_alerts (cluster_key, ts) VALUES (?, ?)",
                (cluster_key, now),
            )

    return blocks, used_vids


def build_digest(
    conn: sqlite3.Connection,
    now: int,
    header: str,
    mark_sent: bool = True,
    limit: int = DIGEST_TOP_N,
) -> tuple[str, list[dict]]:
    rows = conn.execute(
        """
        SELECT v.video_id, v.channel_id, v.title, v.published_ts, v.duration_sec,
               c.title AS ch_title,
               s.views AS curr_views, s.likes AS likes, s.comments AS comments, s.ts AS curr_ts
        FROM videos v
        JOIN channels c ON c.channel_id = v.channel_id
        JOIN snapshots s ON s.video_id = v.video_id
          AND s.ts = (SELECT MAX(ts) FROM snapshots s2 WHERE s2.video_id = v.video_id)
        WHERE v.published_ts >= ?
          AND v.duration_sec >= ?
          AND s.views >= ?
        """,
        (now - int(MAX_AGE_H * 3600), MIN_DURATION_SEC, min(MIN_VIEWS, CLUSTER_MIN_VIEWS)),
    ).fetchall()

    cluster_candidates = [
        {
            "video_id": r["video_id"],
            "channel_id": r["channel_id"],
            "channel_title": r["ch_title"],
            "title": r["title"],
            "views": r["curr_views"],
        }
        for r in rows
        if (now - r["published_ts"]) <= CLUSTER_MAX_AGE_H * 3600 and r["curr_views"] >= CLUSTER_MIN_VIEWS
    ]
    cluster_blocks, cluster_vids = detect_clusters(conn, cluster_candidates, now, mark_sent=mark_sent)

    med_cache: dict[str, float | None] = {}
    scored: list[dict] = []

    for r in rows:
        vid = r["video_id"]
        cid = r["channel_id"]
        views = r["curr_views"]
        if views < MIN_VIEWS:
            continue
        if mark_sent and not should_alert(conn, vid, "digest", views, factor=2.0):
            continue

        if cid not in med_cache:
            med_cache[cid], _ = compute_baseline(conn, cid, now)
        med = med_cache[cid]

        age_h = max((now - r["published_ts"]) / 3600.0, 0.25)
        prev = get_prev_snapshot(conn, vid, r["curr_ts"])

        delta = 0
        dt_h = 0.0
        avg_vph = views / max(age_h, 1.0)
        if prev and r["curr_ts"] > prev["ts"]:
            dt_h = (r["curr_ts"] - prev["ts"]) / 3600.0
            delta = max(0, views - prev["views"])
            if dt_h >= 1.5:
                vph = delta / dt_h
            elif delta > 0:
                vph = max(delta / dt_h, avg_vph * 0.5)
            else:
                vph = avg_vph * 0.7
        else:
            vph = avg_vph

        ratio = (views / max(med, 1000.0)) if med is not None else None
        if med is not None:
            if med >= 1_000_000:
                is_hot = ratio >= 1.2
            else:
                is_hot = (
                    ratio >= 1.4
                    or vph >= max(med / 8.0, 5000.0)
                    or (delta >= MIN_DELTA and age_h <= 12)
                )
        else:
            is_hot = views >= MIN_VIEWS * 2 and vph >= 5000.0

        if not is_hot and vid not in cluster_vids:
            continue

        ratio_score = min(ratio, 6.0) if ratio is not None else 1.5
        speed_score = math.log10(max(vph, 100.0))
        views_score = math.log10(max(views, 1000.0))
        fresh_mult = 1.0 if age_h <= 12 else max(0.45, 1.0 - (age_h - 12.0) / 48.0)
        eng = (r["likes"] + r["comments"] * 5) / max(views, 1)
        eng_mult = 1.0 + min(eng * 4.0, 0.35)
        cluster_mult = 1.4 if vid in cluster_vids else 1.0

        score = (ratio_score * 1.6 + speed_score * 1.2 + views_score * 0.4) * fresh_mult * eng_mult * cluster_mult
        scored.append(
            {
                "score": score,
                "video_id": vid,
                "channel_id": cid,
                "ch_title": r["ch_title"],
                "title": r["title"],
                "views": views,
                "likes": r["likes"],
                "comments": r["comments"],
                "duration_sec": r["duration_sec"],
                "age_h": age_h,
                "med": med,
                "ratio": ratio,
                "vph": vph,
                "delta": delta,
                "dt_h": dt_h,
                "in_cluster": vid in cluster_vids,
            }
        )

    scored.sort(key=lambda x: x["score"], reverse=True)

    # Максимум 1 ролик с каждого канала в одной сводке
    picked: list[dict] = []
    used_channels: set[str] = set()
    for item in scored:
        if item["channel_id"] in used_channels:
            continue
        picked.append(item)
        used_channels.add(item["channel_id"])
        if len(picked) >= limit:
            break

    if not picked and not cluster_blocks:
        return "", []

    lines = [header, ""]
    for idx, it in enumerate(picked, 1):
        med_part = f" (<b>{it['ratio']:.1f}x</b> от мед. {fmt_num(it['med'])})" if it["ratio"] is not None else ""
        delta_part = f" · +{fmt_num(it['delta'])} за {it['dt_h'] * 60:.0f} мин" if it["delta"] > 0 else ""
        trend_tag = " · 🔥 общая тема" if it["in_cluster"] else ""
        lines.append(
            f"{idx}. <a href=\"https://youtu.be/{it['video_id']}\">{html.escape(it['title'])}</a>\n"
            f"   <b>{html.escape(it['ch_title'])}</b> · {fmt_num(it['views'])}{med_part} · {fmt_age(it['age_h'])} · {fmt_duration(it['duration_sec'])}\n"
            f"   ~{fmt_num(it['vph'])}/ч{delta_part} · 👍 {fmt_num(it['likes'])} · 💬 {fmt_num(it['comments'])}{trend_tag}"
        )
        if mark_sent:
            mark_alert(conn, it["video_id"], "digest", it["views"], now)

    if cluster_blocks:
        if picked:
            lines.append("")
        lines.append("\n\n".join(cluster_blocks))

    return "\n".join(lines).strip(), picked


def build_digest_message(
    conn: sqlite3.Connection,
    now: int,
    header: str,
    mark_sent: bool = True,
    limit: int = DIGEST_TOP_N,
) -> str:
    msg, _ = build_digest(conn, now, header, mark_sent=mark_sent, limit=limit)
    return msg


def get_due_digest_slot(now: int) -> tuple[str, str] | None:
    local_dt = datetime.fromtimestamp(now, tz=timezone(timedelta(hours=TZ_OFFSET_HOURS)))
    for h in DIGEST_HOURS:
        if h <= local_dt.hour < h + DIGEST_WINDOW_HOURS:
            slot_key = f"{local_dt.strftime('%Y-%m-%d')}-{h:02d}"
            label = f"{h:02d}:00 ({local_dt.strftime('%d.%m')})"
            return slot_key, label
    return None


def handle_tg_commands(conn: sqlite3.Connection, now: int) -> None:
    offset_raw = kv_get(conn, "tg_offset", "0")
    offset = int(offset_raw) if offset_raw.isdigit() else 0
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/getUpdates?offset={offset}&timeout=0"
    try:
        data = http_json(url, safe_label="Telegram/getUpdates")
    except Exception as exc:
        print(f"[WARN] Ошибка getUpdates: {exc}")
        return

    updates = data.get("result", [])
    if not updates:
        return

    max_id = offset - 1
    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid > max_id:
            max_id = uid

        msg = upd.get("message") or upd.get("channel_post") or {}
        chat_id = str(msg.get("chat", {}).get("id", ""))
        if chat_id != TG_CHAT_ID:
            continue

        text = (msg.get("text") or "").strip()
        if not text:
            continue

        if text.startswith("/start") or text.startswith("/help"):
            hours_txt = " и ".join(f"{h:02d}:00" for h in DIGEST_HOURS)
            tg_send(
                f"📡 <b>YouTube-радар (режим сводки)</b>\n"
                f"Пишу автоматически в <b>{hours_txt}</b> — только лучшие свежие ролики (до {DIGEST_TOP_N} шт.), без Shorts.\n\n"
                "Команды:\n"
                "• <code>/add @handle</code> — добавить канал (можно списком)\n"
                "• <code>/del @handle</code> — убрать канал\n"
                "• <code>/list</code> — список каналов и медианы\n"
                "• <code>/top</code> — топ прямо сейчас (не помечает просмотренным)\n"
                "• <code>/digest</code> — собрать и прислать сводку прямо сейчас"
            )
        elif text.startswith("/add"):
            raw_args = re.split(r"[\s,;]+", text[4:].strip())
            replies = []
            for raw in raw_args:
                parsed = parse_target(raw)
                if not parsed:
                    continue
                try:
                    _, reply = add_channel_to_db(conn, parsed[0], parsed[1], now)
                    replies.append(reply)
                except Exception as exc:
                    replies.append(f"❌ {html.escape(raw)}: {html.escape(str(exc))}")
            tg_send("\n".join(replies) if replies else "Укажи ссылку или @handle после /add.")
        elif text.startswith("/del"):
            q = text[4:].strip().lower()
            if not q:
                tg_send("Укажи @handle, ID или часть названия после /del.")
                continue
            rows = conn.execute(
                """
                SELECT channel_id, handle, title FROM channels
                WHERE LOWER(channel_id) = ? OR LOWER(handle) = ? OR LOWER(title) LIKE ?
                """,
                (q, q if q.startswith("@") else "@" + q, f"%{q}%"),
            ).fetchall()
            if not rows:
                tg_send(f"Канал «{html.escape(q)}» не найден.")
            else:
                for r in rows:
                    conn.execute("DELETE FROM channels WHERE channel_id = ?", (r["channel_id"],))
                    conn.execute("DELETE FROM videos WHERE channel_id = ?", (r["channel_id"],))
                    conn.execute(
                        "INSERT OR REPLACE INTO removed_targets (target, removed_at) VALUES (?, ?)",
                        (r["handle"].lower(), now),
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO removed_targets (target, removed_at) VALUES (?, ?)",
                        (r["channel_id"].lower(), now),
                    )
                conn.commit()
                names = ", ".join(html.escape(r["title"]) for r in rows)
                tg_send(f"🗑 Удалено: <b>{names}</b>")
        elif text.startswith("/list"):
            channels = conn.execute("SELECT channel_id, handle, title FROM channels ORDER BY title").fetchall()
            if not channels:
                tg_send("Список пуст. Отправь <code>/add @handle</code> или ссылку на канал.")
            else:
                lines = [f"📺 <b>Отслеживаемые каналы ({len(channels)}):</b>\n"]
                for ch in channels:
                    med, n = compute_baseline(conn, ch["channel_id"], now)
                    med_txt = f"{fmt_num(med)} (по {n} видео)" if med is not None else "собираю базу"
                    lines.append(f"• <b>{html.escape(ch['title'])}</b> ({html.escape(ch['handle'])}) — медиана {med_txt}")
                tg_send("\n".join(lines))
        elif text.startswith("/top"):
            msg_txt = build_digest_message(
                conn,
                now,
                header=f"🔥 <b>Сейчас в топе (свежие до {MAX_AGE_H:.0f} ч):</b>",
                mark_sent=False,
            )
            tg_send(msg_txt or "Пока нет свежих роликов выше порогов.")
        elif text.startswith("/digest"):
            msg_txt = build_digest_message(
                conn,
                now,
                header="🔥 <b>Сводка по запросу:</b>",
                mark_sent=True,
            )
            conn.commit()
            tg_send(msg_txt or "Пока ничего нового выше порогов — загляни позже.")

    kv_set(conn, "tg_offset", str(max_id + 1))
    conn.commit()


def prune_old_snapshots(conn: sqlite3.Connection, now: int) -> None:
    cutoff = now - 14 * 86400
    conn.execute(
        """
        DELETE FROM snapshots
        WHERE ts < ?
          AND ts != (SELECT MAX(ts) FROM snapshots s2 WHERE s2.video_id = snapshots.video_id)
        """,
        (cutoff,),
    )
    conn.execute("DELETE FROM cluster_alerts WHERE ts < ?", (now - 7 * 86400,))
    conn.execute("DELETE FROM video_alerts WHERE ts < ?", (now - 14 * 86400,))


def run_once() -> None:
    if not YT_API_KEY or not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("[ERROR] Задай YOUTUBE_API_KEY, TG_BOT_TOKEN и TG_CHAT_ID.")
        sys.exit(1)

    now = int(time.time())
    conn = init_db()
    try:
        handle_tg_commands(conn, now)
        sync_channels_file(conn, now)

        initialized = kv_get(conn, "initialized", "0") == "1"
        channels = conn.execute(
            "SELECT channel_id, handle, title, uploads_playlist FROM channels"
        ).fetchall()

        if not channels:
            if not initialized:
                kv_set(conn, "initialized", "1")
                conn.commit()
                tg_send(
                    "📡 <b>Радар запущен!</b>\n"
                    "Каналов пока нет. Отправь <code>/add @handle</code>."
                )
            print("[INFO] Каналов пока нет.")
            return

        mega_alerts: list[str] = []
        total_videos = 0

        for ch in channels:
            try:
                videos = fetch_channel_videos(ch["uploads_playlist"])
            except Exception as exc:
                print(f"[WARN] Ошибка загрузки {ch['title']}: {exc}")
                continue

            save_video_batch(conn, ch["channel_id"], videos, now)
            total_videos += len(videos)

            # Мгновенные алерты включены только если явно задан INSTANT_MEGA_MULT > 0
            if initialized and INSTANT_MEGA_MULT > 0:
                med, _ = compute_baseline(conn, ch["channel_id"], now)
                if med is None:
                    continue
                for v in videos:
                    age_h = (now - v["published_ts"]) / 3600.0
                    views = v["views"]
                    if age_h > 24 or v["duration_sec"] < MIN_DURATION_SEC or views < MIN_VIEWS * 2:
                        continue
                    ratio = views / max(med, 1.0)
                    if ratio >= INSTANT_MEGA_MULT and should_alert(conn, v["video_id"], "mega", views, factor=2.0):
                        mega_alerts.append(
                            f"🚨 <b>МЕГАХИТ {ratio:.1f}x</b>\n"
                            f"<a href=\"https://youtu.be/{v['video_id']}\">{html.escape(v['title'])}</a>\n"
                            f"<b>{html.escape(ch['title'])}</b> · {fmt_num(views)} (мед. {fmt_num(med)}) · {fmt_age(age_h)}"
                        )
                        mark_alert(conn, v["video_id"], "mega", views, now)

        if not initialized:
            kv_set(conn, "initialized", "1")
            kv_set(conn, "last_run_ts", str(now))
            conn.commit()
            hours_txt = " и ".join(f"{h:02d}:00" for h in DIGEST_HOURS)
            tg_send(
                f"📡 <b>Радар запущен!</b>\n"
                f"Каналов: <b>{len(channels)}</b> · Видео в базе: <b>{total_videos}</b>\n"
                f"Буду присылать сводку лучших свежих роликов в <b>{hours_txt}</b>."
            )
            print(f"[INFO] Инициализация завершена: {len(channels)} каналов, {total_videos} видео.")
            return

        sent_digest = False
        due = get_due_digest_slot(now)
        if due:
            slot_key, label = due
            if kv_get(conn, "last_digest_slot", "") != slot_key:
                digest_msg, picked = build_digest(
                    conn,
                    now,
                    header=f"🔥 <b>Сводка за {label}</b>",
                    mark_sent=True,
                )
                queued_item = enqueue_top_clip(picked, slot_key) if picked else None
                kv_set(conn, "last_digest_slot", slot_key)
                if digest_msg:
                    if queued_item:
                        digest_msg += (
                            f"\n\n🎬 <b>В очередь на монтаж:</b> "
                            f"<a href=\"https://youtu.be/{queued_item['video_id']}\">"
                            f"{html.escape(queued_item['title'])}</a>"
                        )
                    tg_send(digest_msg, disable_preview=True)
                    sent_digest = True
                    extra = f" (в очереди: {queued_item['video_id']})" if queued_item else ""
                    print(f"[INFO] Отправлена сводка {slot_key}{extra}")
                else:
                    print(f"[INFO] Сводка {slot_key} пуста — ничего не отправлено.")

        for msg in mega_alerts[:2]:
            tg_send(msg, disable_preview=True)

        prune_old_snapshots(conn, now)
        kv_set(conn, "last_run_ts", str(now))
        conn.commit()

        print(
            f"[INFO] Готово: {len(channels)} каналов, {total_videos} видео, "
            f"сводка={'да' if sent_digest else 'нет'}, мега={len(mega_alerts[:2])}"
        )
    finally:
        conn.close()


if __name__ == "__main__":
    if "--loop" in sys.argv:
        print(f"[INFO] Локальный режим: проверка каждые {CHECK_INTERVAL_MIN} мин.")
        while True:
            try:
                run_once()
            except Exception as err:
                print(f"[ERROR] Сбой цикла: {err}")
            time.sleep(CHECK_INTERVAL_MIN * 60)
    else:
        run_once()
