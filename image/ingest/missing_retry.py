"""Looks again, at night, for songs a bulk import couldn't get.

An import gives a song a few goes and then writes it off for good, though the source is often just having a bad day or
gets the song later. With RETRY_MISSING=true, songs still missing go back in the line of their own import, so they keep
its playlist, folder, sources and length checks. Five more goes, about 1, 2, 4, 7 and 14 nights after the import.

Left alone: watched playlists and artists (they retry by themselves), albums (they have Missing tracks), cancelled imports.
Off unless asked for. RETRY_MISSING_HOUR picks the hour, by the container's own clock.
"""

import os
import sqlite3
import threading
import time
from datetime import datetime

from core.db import db_conn
from core.settings import get_playlists_dir, get_singles_dir
from core.utils import sanitize_playlist_name
from ingest import bulk_import
from library.library_mount import library_problem

GAPS = (2, 18, 42, 66, 162)          # hours since the import, then since the last go; a bit short of whole nights
SINCE = 21                           # days: older imports are left alone
PER_NIGHT = 100                      # songs
WINDOW = 3                           # hours in which a new import may still be started on
CHECK_EVERY = 600                    # seconds


def enabled() -> bool:
    return os.getenv("RETRY_MISSING", "").strip().lower() in ("1", "true", "yes", "on")


def hour() -> int:
    """2 in the morning; a container left on UTC gets 8, which is the night in America."""
    try:
        return int(os.environ["RETRY_MISSING_HOUR"]) % 24
    except (KeyError, ValueError):
        return 2 if time.localtime().tm_gmtoff else 8


def _table(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS missing_retries (track_id INTEGER PRIMARY KEY, tries INTEGER NOT NULL, last_try TIMESTAMP NOT NULL)")


def due() -> dict[str, list[dict]]:
    """{import: its songs to look for tonight}, oldest import first. A song missing from two imports is only looked for once."""
    waited = " ".join(f"WHEN {n} THEN '-{h} hours'" for n, h in enumerate(GAPS))
    with db_conn() as conn:
        conn.row_factory = sqlite3.Row
        _table(conn)
        rows = conn.execute(
            f"""SELECT t.id, t.import_id, t.artist, t.song, t.job_id, b.user_id, COALESCE(r.tries, 0) AS tries
                FROM bulk_import_tracks t
                JOIN bulk_imports b ON b.id = t.import_id
                LEFT JOIN jobs j ON j.id = t.job_id
                LEFT JOIN missing_retries r ON r.track_id = t.id
                WHERE t.status = 'failed' AND COALESCE(j.status, 'failed') = 'failed'
                  AND b.status IN ('completed', 'failed') AND b.completed_at IS NOT NULL AND NOT COALESCE(b.cancel_requested, 0)
                  AND b.watch_playlist_id IS NULL AND b.watch_artist_id IS NULL AND b.override_dir IS NULL
                  AND b.created_at > datetime('now', '-{SINCE} days')
                  AND COALESCE(r.tries, 0) < {len(GAPS)}
                  AND COALESCE(r.last_try, b.completed_at) < datetime('now', CASE COALESCE(r.tries, 0) {waited} END)
                  AND NOT EXISTS (SELECT 1 FROM jobs o WHERE t.acquisition_target_id IS NOT NULL AND o.acquisition_target_id = t.acquisition_target_id
                                  AND o.status IN ('completed', 'completed_with_errors', 'queued', 'downloading', 'unsure'))
                ORDER BY b.created_at, t.import_id, t.line_num""").fetchall()
        conn.commit()
    found, seen = {}, set()
    for r in map(dict, rows):
        key = r["user_id"], (r["artist"] or "").casefold(), (r["song"] or "").casefold()
        if key not in seen and len(seen) < PER_NIGHT:
            seen.add(key)
            found.setdefault(r["import_id"], []).append(r)
    return found


def _playlist_is_gone(b) -> bool:
    """The import made a playlist file and somebody has deleted it since. It shouldn't come back over one song."""
    folder = (get_playlists_dir(user_id=b["user_id"]) if b["use_playlists_dir"] else None) or get_singles_dir(user_id=b["user_id"])
    return not (folder / f"{sanitize_playlist_name(b['playlist_name'] or '', b['id'])}.m3u").exists()


def put_back(import_id: str, tracks: list[dict]) -> bool:
    """Make the songs pending again, and count this as a go."""
    with db_conn() as conn:
        conn.row_factory = sqlite3.Row
        b = conn.execute("SELECT * FROM bulk_imports WHERE id = ?", (import_id,)).fetchone()
        if not b or b["cancel_requested"] or b["status"] not in ("completed", "failed"):
            return False
        had_some = conn.execute("SELECT 1 FROM bulk_import_tracks WHERE import_id = ? AND status IN ('completed', 'skipped') LIMIT 1", (import_id,)).fetchone()
        gone = b["create_playlist"] and had_some and _playlist_is_gone(b)
        for t in tracks:
            # The old job keeps its card in the Queue; this go gets one of its own.
            conn.execute("UPDATE bulk_import_tracks SET status = 'pending', error = NULL, job_id = NULL WHERE id = ?", (t["id"],))
            conn.execute("""INSERT INTO missing_retries (track_id, tries, last_try) VALUES (?, 1, datetime('now'))
                            ON CONFLICT(track_id) DO UPDATE SET tries = tries + 1, last_try = excluded.last_try""", (t["id"],))
        queued = sum(bool(t["job_id"]) for t in tracks)          # with a job it was counted as queued, without one as failed
        conn.execute("""UPDATE bulk_imports SET status = 'pending', completed_at = NULL, progress_at = datetime('now'), error = NULL, resume_count = 0,
                        searched = MAX(COALESCE(searched, 0) - ?, 0), queued = MAX(COALESCE(queued, 0) - ?, 0), failed = MAX(COALESCE(failed, 0) - ?, 0),
                        create_playlist = CASE WHEN ? THEN 0 ELSE create_playlist END WHERE id = ?""",
                     (len(tracks), queued, len(tracks) - queued, int(bool(gone)), import_id))
        conn.commit()
    return True


def _busy() -> bool:
    with db_conn() as conn:
        return conn.execute("SELECT 1 FROM bulk_imports WHERE status IN ('pending', 'processing', 'cancelling') LIMIT 1").fetchone() is not None


def run_once(stop: threading.Event | None = None) -> tuple[int, int]:
    """One night's work, one import at a time: (songs looked for, songs found)."""
    if library_problem() or _busy():
        return 0, 0
    began, tried, found = time.monotonic(), 0, 0
    for import_id, tracks in due().items():
        if stop is not None and stop.is_set() or time.monotonic() - began > WINDOW * 3600 or _busy():
            break
        if not put_back(import_id, tracks):
            continue
        print(f"Missing songs: looking again for {len(tracks)} from import {import_id}")
        bulk_import.process_bulk_import_worker(import_id)
        ids = [t["id"] for t in tracks]
        with db_conn() as conn:
            found += conn.execute(f"SELECT COUNT(*) FROM bulk_import_tracks WHERE status IN ('completed', 'skipped') AND id IN ({','.join('?' * len(ids))})", ids).fetchone()[0]
        tried += len(tracks)
    if tried:
        print(f"Missing songs: {found} of {tried} found")
    return tried, found


def run(stop: threading.Event) -> None:
    if not enabled():
        return
    print(f"Missing songs: looked for again at night, from {hour()}:00 by this container's clock (it's {datetime.now():%H:%M} now)")
    while not stop.wait(CHECK_EVERY):
        try:
            if (datetime.now().hour - hour()) % 24 < WINDOW:
                run_once(stop)
        except Exception as e:
            print(f"Missing songs: skipped, {type(e).__name__}: {e}")
