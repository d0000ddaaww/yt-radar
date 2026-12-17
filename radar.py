#!/usr/bin/env python3
"""Бесплатный YouTube-радар ажиотажа для каналов нарезчиков (Python stdlib only)."""

from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# Конфигурация из переменных окружения / GitHub Secrets
YT_API_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()

DB_PATH = os.environ.get("DB_PATH", "data/radar.db")
CHANNELS_FILE = os.environ.get("CHANNELS_FILE", "channels.txt")

MIN_VIEWS = int(os.environ.get("MIN_VIEWS", "5000"))
OUTLIER_MULT = float(os.environ.get("OUTLIER_MULT", "2.5"))
MIN_DELTA = int(os.environ.get("MIN_DELTA", "3000"))
CHECK_INTERVAL_MIN = int(os.environ.get("CHECK_INTERVAL_MIN", "30"))

# После 27.08.2026 YouTube считает просмотры с момента старта воспроизведения.
POST_VIEW_CHANGE_TS = int(datetime(2026, 8, 27, tzinfo=timezone.utc).timestamp())

YT_API_BASE = "https://www.googleapis.com/youtube/v3"

STOPWORDS = {
    "этот", "этого", "этой", "этом", "если", "когда", "после", "перед", "очень",
    "просто", "только", "даже", "теперь", "здесь", "меня", "тебя", "него", "себя",
    "него", "него", "чтобы", "было", "будет", "были", "есть", "может", "надо",
    "нужно", "какой", "какая", "какие", "такой", "такая", "один", "одна", "свой",
    "свою", "свои", "весь", "всех", "всей", "всем", "тоже", "почти", "более",
    "через", "между", "около", "один", "куда", "откуда", "зачем", "почему", "правда",
    "сегодня", "вчера", "завтра", "снова", "опять", "видео", "ролик", "канал",
    "стрим", "стрима", "стриме", "стримы", "твич", "твича", "нарезка", "нарезки",
    "клип", "клипы", "момент", "моменты", "часть", "полное", "лучшее", "самое",
    "смотрит", "реакция", "сказал", "реально", "просто", "прикол", "угар", "жесть",
    "смех", "подпишись", "лайк", "shorts", "short", "twitch", "clip", "clips",
    "stream", "live", "part", "best", "full", "video", "from", "with", "that", "this",
    "what", "when", "your", "have", "about",
}


def http_json(url: str, data: dict | None = None, safe_label: str = "API") -> dict:
    """Выполняет HTTP-запрос и не печатает секреты в логах при ошибке."""
    headers = {"User-Agent": "yt-hype-radar/1.0"}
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
    chunks = split_message(text, 3900)
    for chunk in chunks:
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
    """Распознаёт ссылку youtube.com/@handle, /channel/UC..., @handle или UC-ID."""
    s = urllib.parse.unquote(raw.strip())
    if not s or s.startswith("#"):
        return None

    m = re.search(r"/channel/(UC[a-zA-Z0-9_-]{22})", s)
    if m:
        return ("id", m.group(1))
    if re.fullmatch(r"UC[a-zA-Z0-9_-]{22}", s):
        return ("id", s)

    m = re.search(r"/@([^/?&#\s]+)", s)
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
    base = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
    if sec <= 60:
        return f"{base} [Shorts/клип]"
    if sec <= 180:
        return f"{base} [короткое]"
    return base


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
        vdata = yt_get(
            "videos",
            {"part": "statistics,contentDetails", "id": ",".join(chunk)},
        )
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


def get_prev_snapshot(conn: sqlite3.Connection, video_id: str, now: int) -> sqlite3.Row | None:
    """Берёт снимок 20 мин – 4 ч назад (ближайший к 1 часу), при задержке cron — до 8 ч."""
    row = conn.execute(
        """
        SELECT ts, views FROM snapshots
        WHERE video_id = ? AND ts <= ? AND ts >= ?
        ORDER BY ABS((? - ts) - 3600) ASC
        LIMIT 1
        """,
        (video_id, now - 1200, now - 14400, now),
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
        (video_id, now - 1200, now - 28800),
    ).fetchone()


def extract_terms(title: str) -> dict[str, str]:
    words = re.findall(r"[а-яa-z0-9]{4,}", title.lower().replace("ё", "е"))
    terms: dict[str, str] = {}
    for w in words:
        if w in STOPWORDS or w.isdigit():
            continue
        stem = w[:6] if len(w) > 6 else (w[:5] if len(w) >= 5 else w)
        if stem not in terms or len(w) < len(terms[stem]):
            terms[stem] = w
    return terms


def add_channel_to_db(conn: sqlite3.Connection, target_kind: str, target_val: str, now: int) -> tuple[bool, str]:
    info = resolve_channel(target_kind, target_val)
    if not info:
        return False, f"Не нашёл канал: {html.escape(target_val)}"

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

    videos = fetch_channel_videos(info["uploads_playlist"])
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
        removed = conn.execute(
            "SELECT 1 FROM removed_targets WHERE target = ?", (val.lower(),)
        ).fetchone()
        if removed:
            continue
        already = conn.execute(
            "SELECT 1 FROM channels WHERE LOWER(handle) = ? OR channel_id = ?",
            (val.lower(), val),
        ).fetchone()
        if already:
            continue
        try:
            ok, msg = add_channel_to_db(conn, kind, val, now)
            if ok:
                added += 1
            print(msg)
        except Exception as exc:
            print(f"[WARN] Ошибка добавления {val}: {exc}")
    return added


def build_top_message(conn: sqlite3.Connection, now: int) -> str:
    rows = conn.execute(
        """
        SELECT v.video_id, v.title, v.published_ts, v.duration_sec, c.title AS ch_title,
               s.views AS curr_views, s.ts AS curr_ts
        FROM videos v
        JOIN channels c ON c.channel_id = v.channel_id
        JOIN snapshots s ON s.video_id = v.video_id
          AND s.ts = (SELECT MAX(ts) FROM snapshots s2 WHERE s2.video_id = v.video_id)
        WHERE v.published_ts >= ?
        """,
        (now - 72 * 3600,),
    ).fetchall()

    ranked = []
    for r in rows:
        prev = get_prev_snapshot(conn, r["video_id"], r["curr_ts"])
        if prev and r["curr_ts"] > prev["ts"]:
            dt_h = (r["curr_ts"] - prev["ts"]) / 3600.0
            delta = r["curr_views"] - prev["views"]
            vph = delta / dt_h
        else:
            age_h = max((r["curr_ts"] - r["published_ts"]) / 3600.0, 0.5)
            delta = 0
            vph = r["curr_views"] / age_h
        ranked.append((vph, delta, r))

    ranked.sort(key=lambda x: x[0], reverse=True)
    if not ranked:
        return "Пока недостаточно данных для топа — подожди следующий замер."

    lines = ["🔥 <b>Топ-5 по скорости набора (свежие за 72 ч):</b>\n"]
    for idx, (vph, delta, r) in enumerate(ranked[:5], 1):
        delta_str = f" (+{fmt_num(delta)} за замер)" if delta > 0 else ""
        lines.append(
            f"{idx}. <a href=\"https://youtu.be/{r['video_id']}\">{html.escape(r['title'])}</a>\n"
            f"   {html.escape(r['ch_title'])} · {fmt_num(r['curr_views'])} просм. · ~{fmt_num(vph)}/ч{delta_str}"
        )
    return "\n".join(lines)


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
            tg_send(
                "📡 <b>YouTube-радар ажиотажа</b>\n\n"
                "Команды (выполняются при ближайшем цикле проверки):\n"
                "• <code>/add @handle</code> или ссылки (можно несколько сразу)\n"
                "• <code>/del @handle</code> — убрать канал\n"
                "• <code>/list</code> — список каналов и медианы\n"
                "• <code>/top</code> — топ-5 по скорости прямо сейчас"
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
            tg_send(build_top_message(conn, now))

    kv_set(conn, "tg_offset", str(max_id + 1))
    conn.commit()


def should_alert(conn: sqlite3.Connection, video_id: str, alert_type: str, views: int, factor: float = 1.8) -> bool:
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


def detect_clusters(conn: sqlite3.Connection, candidates: list[dict], now: int) -> list[str]:
    alerts: list[str] = []
    if len(candidates) < 2:
        return alerts

    for c in candidates:
        c["terms"] = extract_terms(c["title"])

    groups: dict[tuple[str, ...], set[int]] = {}
    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            if candidates[i]["channel_id"] == candidates[j]["channel_id"]:
                continue
            common = set(candidates[i]["terms"].keys()) & set(candidates[j]["terms"].keys())
            if len(common) >= 2:
                key = tuple(sorted(common)[:4])
                groups.setdefault(key, set()).update((i, j))

    # Сортируем по числу уникальных каналов
    ranked = []
    for key, idxs in groups.items():
        ch_ids = {candidates[k]["channel_id"] for k in idxs}
        if len(ch_ids) >= 2:
            ranked.append((len(ch_ids), key, idxs))
    ranked.sort(key=lambda x: x[0], reverse=True)

    seen_video_sets: set[frozenset[str]] = set()
    for n_ch, key, idxs in ranked:
        if len(alerts) >= 3:
            break
        vset = frozenset(candidates[k]["video_id"] for k in idxs)
        if vset in seen_video_sets:
            continue
        cluster_key = "|".join(key)
        prev = conn.execute("SELECT ts FROM cluster_alerts WHERE cluster_key = ?", (cluster_key,)).fetchone()
        if prev and (now - prev["ts"]) < 24 * 3600:
            continue

        # Показываем по 1 самому просматриваемому ролику от каждого канала
        by_ch: dict[str, dict] = {}
        for k in idxs:
            c = candidates[k]
            cid = c["channel_id"]
            if cid not in by_ch or c["views"] > by_ch[cid]["views"]:
                by_ch[cid] = c

        pretty_words = []
        for stem in key:
            word = next((candidates[k]["terms"][stem] for k in idxs if stem in candidates[k]["terms"]), stem)
            pretty_words.append(html.escape(word))

        lines = [
            f"🧩 <b>ОБЩИЙ ИНФОПОВОД ({n_ch} канала)</b>\n"
            f"Ключи: <b>{', '.join(pretty_words)}</b>\n"
        ]
        for c in sorted(by_ch.values(), key=lambda x: x["views"], reverse=True)[:5]:
            lines.append(
                f"• <b>{html.escape(c['channel_title'])}</b>: "
                f"<a href=\"https://youtu.be/{c['video_id']}\">{html.escape(c['title'])}</a> "
                f"({fmt_num(c['views'])})"
            )
        alerts.append("\n".join(lines))
        seen_video_sets.add(vset)
        conn.execute(
            "INSERT OR REPLACE INTO cluster_alerts (cluster_key, ts) VALUES (?, ?)",
            (cluster_key, now),
        )
    return alerts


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
                    "Каналов пока нет. Отправь <code>/add ссылка_на_канал</code> или <code>/add @handle</code>."
                )
            print("[INFO] Каналов пока нет.")
            return

        video_alerts: list[str] = []
        cluster_candidates: list[dict] = []
        total_videos = 0

        for ch in channels:
            try:
                videos = fetch_channel_videos(ch["uploads_playlist"])
            except Exception as exc:
                print(f"[WARN] Ошибка загрузки {ch['title']}: {exc}")
                continue

            save_video_batch(conn, ch["channel_id"], videos, now)
            total_videos += len(videos)

            if not initialized:
                continue

            med, _ = compute_baseline(conn, ch["channel_id"], now)
            for v in videos:
                vid = v["video_id"]
                views = v["views"]
                age_h = (now - v["published_ts"]) / 3600.0
                prev = get_prev_snapshot(conn, vid, now)

                delta = 0
                dt_h = 0.0
                vph = 0.0
                if prev and now > prev["ts"]:
                    dt_h = (now - prev["ts"]) / 3600.0
                    delta = views - prev["views"]
                    vph = delta / dt_h

                if views >= 3000 and (age_h <= 12 or delta >= 2000):
                    cluster_candidates.append(
                        {
                            "video_id": vid,
                            "channel_id": ch["channel_id"],
                            "channel_title": ch["title"],
                            "title": v["title"],
                            "views": views,
                        }
                    )

                # 1. Outlier (аномалия относительно медианы канала)
                if med is not None and age_h <= 72 and views >= MIN_VIEWS:
                    ratio = views / max(med, 1.0)
                    if ratio >= OUTLIER_MULT and should_alert(conn, vid, "outlier", views, factor=2.0):
                        delta_line = f"\nПрирост: +{fmt_num(delta)} за {dt_h * 60:.0f} мин (~{fmt_num(vph)}/ч)" if delta > 0 else ""
                        video_alerts.append(
                            f"🚀 <b>АНОМАЛИЯ {ratio:.1f}x</b>\n"
                            f"<a href=\"https://youtu.be/{vid}\">{html.escape(v['title'])}</a>\n"
                            f"Канал: <b>{html.escape(ch['title'])}</b> ({html.escape(ch['handle'])})\n"
                            f"Просмотры: <b>{fmt_num(views)}</b> (медиана {fmt_num(med)}) · Возраст: {fmt_age(age_h)}\n"
                            f"Длительность: {fmt_duration(v['duration_sec'])}{delta_line}"
                        )
                        mark_alert(conn, vid, "outlier", views, now)
                        continue

                # 2. Velocity (резкое ускорение / вторая волна)
                if prev and delta >= MIN_DELTA and views >= MIN_VIEWS:
                    pct = delta / max(prev["views"], 1)
                    fast_start = age_h <= 24 and vph >= max((med or 25000) / 10.0, 2500)
                    second_wave = age_h > 24 and pct >= 0.20
                    if (fast_start or second_wave) and should_alert(conn, vid, "velocity", views, factor=1.8):
                        tag = "⚡️ <b>РЕЗКИЙ СТАРТ</b>" if fast_start else "🌊 <b>ВТОРАЯ ВОЛНА</b>"
                        video_alerts.append(
                            f"{tag}\n"
                            f"<a href=\"https://youtu.be/{vid}\">{html.escape(v['title'])}</a>\n"
                            f"Канал: <b>{html.escape(ch['title'])}</b> ({html.escape(ch['handle'])})\n"
                            f"Прирост: <b>+{fmt_num(delta)}</b> (+{pct * 100:.0f}%) за {dt_h * 60:.0f} мин · ~{fmt_num(vph)}/ч\n"
                            f"Всего: {fmt_num(views)} · Возраст: {fmt_age(age_h)} · {fmt_duration(v['duration_sec'])}"
                        )
                        mark_alert(conn, vid, "velocity", views, now)

        if not initialized:
            kv_set(conn, "initialized", "1")
            kv_set(conn, "last_run_ts", str(now))
            conn.commit()
            tg_send(
                f"📡 <b>Радар запущен!</b>\n"
                f"Каналов: <b>{len(channels)}</b> · Видео в базе: <b>{total_videos}</b>\n"
                f"Базовый слепок снят тихо — со следующего замера начну ловить взлёты.\n"
                f"Команды: /add, /del, /list, /top"
            )
            print(f"[INFO] Инициализация завершена: {len(channels)} каналов, {total_videos} видео.")
            return

        cluster_alerts = detect_clusters(conn, cluster_candidates, now)
        prune_old_snapshots(conn, now)
        kv_set(conn, "last_run_ts", str(now))
        conn.commit()

        for msg in cluster_alerts + video_alerts[:10]:
            tg_send(msg, disable_preview=True)

        print(
            f"[INFO] Готово: {len(channels)} каналов, {total_videos} видео, "
            f"алертов={len(video_alerts[:10])}, кластеров={len(cluster_alerts)}"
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
