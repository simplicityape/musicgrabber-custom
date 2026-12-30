"""Upgrades Singles and playlist songs by itself, a few a day.

MusicGrabber does this for album tracks. For everything else it lists a better copy and waits for somebody to press
Upgrade. This presses it, with the same checks as the button and three more: the copy has to reach your full target
quality, a FLAC has to pass the Lossless Check, and the sound has to match. Album tracks and these share one daily limit.

Off until "Upgrade singles automatically" is on, along with Track Upgrades and Lossless Check. Nothing is swapped during
UPGRADE_QUIET_HOURS (23-6 unless set, or "off"), so a nightly job can move files in peace.
"""

import os
import random
import re
import time
from pathlib import Path

from core.constants import ALBUM_UPGRADE_RETRY_SECONDS, ALBUM_UPGRADES_PER_DAY, ALBUM_UPGRADES_PER_DAY_MAX
from core.settings import get_setting_bool, get_setting_int
from library import lossless_check, plex_playlists, upgrades

SOON = 6 * 3600             # a song that was interrupted gets another go this much later


def enabled(user_id: str | None) -> bool:
    return upgrades._upgrades_still_on(user_id) and lossless_check.enabled() and get_setting_bool(
        "auto_upgrade_singles", False, user_id=user_id)


def quiet_hours() -> tuple[int, int] | None:
    """23 to 6 by the container's clock. One left on UTC gets 4 to 12, which is the night in the US Central zone."""
    text = os.getenv("UPGRADE_QUIET_HOURS", "").strip().lower()
    if text in ("off", "none", "no", "false"):
        return None
    m = re.fullmatch(r"(\d{1,2})\s*-\s*(\d{1,2})", text)
    if m and int(m[1]) < 24 and int(m[2]) < 24:
        return (int(m[1]), int(m[2])) if m[1] != m[2] else None
    return (23, 6) if time.localtime().tm_gmtoff else (4, 12)


def quiet_now() -> bool:
    hours = quiet_hours()
    return bool(hours) and (time.localtime().tm_hour - hours[0]) % 24 < (hours[1] - hours[0]) % 24


def _table(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS single_upgrade_tries (
        user_id TEXT NOT NULL, candidate_id INTEGER NOT NULL, tried_at REAL NOT NULL, next_at REAL NOT NULL,
        PRIMARY KEY (user_id, candidate_id))""")
    conn.execute("CREATE TABLE IF NOT EXISTS single_upgrade_keep (sha256 TEXT PRIMARY KEY)")


def keep(path: Path) -> None:
    """Somebody put this original back, so it stays."""
    try:
        sha = upgrades.content_sha256(path)
        with upgrades.db_conn() as conn:
            _table(conn)
            conn.execute("INSERT OR IGNORE INTO single_upgrade_keep VALUES (?)", (sha,))
            conn.commit()
    except Exception as e:
        print(f"Single upgrades: could not note that {path.name} stays: {e}")


def tried_today(conn) -> int:
    _table(conn)
    return conn.execute("SELECT COUNT(*) FROM single_upgrade_tries WHERE tried_at > ?", (time.time() - 86400,)).fetchone()[0]


def _note(uid: str, candidate_id: int, wait: float) -> None:
    now = time.time()
    with upgrades.db_conn() as conn:
        _table(conn)
        conn.execute("INSERT OR REPLACE INTO single_upgrade_tries VALUES (?, ?, ?, ?)", (uid, candidate_id, now, now + wait))
        conn.commit()


def _next(user_id: str | None) -> int | None:
    """The next song: never tried ones first, the worst sounding of those first."""
    with upgrades.db_conn() as conn:
        _table(conn)
        rows = conn.execute(
            """SELECT c.id, c.path FROM upgrade_candidates c
               LEFT JOIN single_upgrade_tries t ON t.user_id = c.user_id AND t.candidate_id = c.id
               WHERE c.user_id = ? AND c.album_candidate = 0 AND c.below_target = 1 AND c.dismissed = 0
                 AND (t.next_at IS NULL OR t.next_at < ?)
                 AND NOT EXISTS (SELECT 1 FROM single_upgrade_keep k WHERE k.sha256 = c.content_sha256)
               ORDER BY t.next_at IS NOT NULL, t.next_at, c.file_tier, c.id""",
            (upgrades._norm_user(user_id), time.time())).fetchall()
    return next((r[0] for r in rows if Path(r[1]).exists()), None)      # moved ones come back after the next scan


def upgrade_next() -> bool:
    """Look for a better copy of one song, and swap it in if it is sound. Returns whether a song was tried."""
    from library.health import _eligible_user_ids

    with upgrades.db_conn() as conn:
        today = upgrades.album_tries_today(conn) + tried_today(conn)
    if today >= min(get_setting_int("album_upgrades_per_day", ALBUM_UPGRADES_PER_DAY), ALBUM_UPGRADES_PER_DAY_MAX):
        return False
    users = _eligible_user_ids()
    random.shuffle(users)
    for user_id in users:
        if not enabled(user_id) or upgrades._rate_limited_sources(user_id):
            continue
        candidate_id = _next(user_id)
        if candidate_id is None or not plex_playlists.reachable(user_id):
            continue
        uid = upgrades._norm_user(user_id)
        _note(uid, candidate_id, ALBUM_UPGRADE_RETRY_SECONDS)            # first, so a crash can't make it try all day
        found = upgrades.search_candidate(user_id, candidate_id)
        if not found or not found.get("found_source") or found.get("upgrade_state") == "rejected":
            return True
        if (found.get("found_tier") or 0) < upgrades.target_tier(user_id):
            return True                                                 # better, but it would only be swapped again later
        result = upgrades.perform_upgrade(user_id, candidate_id, rescan=False, automatic=True)
        if result.get("status") == "later" or result.get("needs_rescan"):
            _note(uid, candidate_id, SOON)
        print(f"Single upgrades: {found.get('artist')} - {found.get('title')}: {result.get('status')} {result.get('reason') or ''}".rstrip())
        return True
    return False


def tick() -> None:
    """One song every few minutes, whichever kind. A coin decides which goes first, so neither waits for the other."""
    plex_playlists.repair_pending()
    if quiet_now():
        return
    kinds = [upgrades.upgrade_next_album_track, upgrade_next]
    random.shuffle(kinds)
    any(kind() for kind in kinds)
