"""Makes a bulk import's playlist in Plex as well, next to its M3U, which Plex doesn't pick up by itself.

With PLEX_PLAYLISTS=true, and Plex connected in Settings. The playlist belongs to the Plex account the token is from.
Songs are matched by file, so Plex may have the music folder mounted anywhere, as long as it's the same folders inside.

It only ever adds. A song you took out of the playlist in Plex stays out, a playlist you deleted there isn't made again by
the same import, and one that was there already under that name gets the missing songs at the end.
"""

import json
import os
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

import httpx

from core.constants import MUSIC_DIR
from core.db import db_conn
from core.settings import get_setting
from downloads.media_servers import trigger_plex_scan

WAIT_STEP = 20                       # seconds between looks for the new songs
WAIT_QUIET = 900                     # give up on the rest when Plex has found nothing new for this long
WAIT_MAX = 3600
PAGE, BATCH = 1000, 100              # songs read, and songs added, per request
RECENT = 500
_WRITING = threading.Lock()


def enabled() -> bool:
    return os.getenv("PLEX_PLAYLISTS", "").strip().lower() in ("1", "true", "yes", "on")


class _Plex:
    def __init__(self, url: str, token: str):
        self.http = httpx.Client(base_url=url.rstrip("/"), timeout=60, headers={"X-Plex-Token": token, "Accept": "application/json"})

    def ask(self, method: str, path: str, **params) -> dict:
        r = self.http.request(method, path, params=params)
        r.raise_for_status()
        return (r.json() if r.content else {}).get("MediaContainer") or {}

    def pages(self, path: str, limit: int | None = None, **params):
        start = 0
        while limit is None or start < limit:
            size = PAGE if limit is None else min(PAGE, limit - start)
            box = self.ask("GET", path, **params, **{"X-Plex-Container-Start": start, "X-Plex-Container-Size": size})
            rows = box.get("Metadata") or []
            yield from rows
            start += len(rows)
            if len(rows) < size or start >= int(box.get("totalSize") or start + 1):
                return

    def sections(self) -> list[str]:
        return [str(s["key"]) for s in self.ask("GET", "/library/sections").get("Directory") or [] if s.get("type") == "artist"]


def _parts(path) -> tuple[str, ...]:
    text = unicodedata.normalize("NFC", str(path)).replace("\\", "/").casefold()
    return tuple(p for p in text.split("/") if p)


class _Library:
    """Plex's songs, found by the end of their path."""

    def __init__(self, plex: _Plex):
        self.plex, self.by_name, self.seen = plex, {}, set()
        self.sections = plex.sections()
        for section in self.sections:
            self._read(section)

    def _read(self, section: str, **how) -> None:
        for song in self.plex.pages(f"/library/sections/{section}/all", type=10, **how):
            key = str(song["ratingKey"])
            for media in song.get("Media") or []:
                for part in media.get("Part") or []:
                    parts = _parts(part.get("file") or "")
                    if parts and (key, parts) not in self.seen:
                        self.seen.add((key, parts))
                        self.by_name.setdefault(parts[-1], []).append((parts, key))

    def look_again(self, wanted: int) -> None:
        for section in self.sections:
            self._read(section, limit=RECENT + wanted, sort="addedAt:desc")

    def find(self, path: Path) -> str | None:
        """The song whose path ends the most like this one: its file name and folder at least."""
        try:
            want = _parts(path.relative_to(MUSIC_DIR))
        except ValueError:
            want = _parts(path)
        best, key = 0, None
        for have, k in self.by_name.get(want[-1], []) if want else []:
            same = 0
            while same < min(len(want), len(have)) and want[-1 - same] == have[-1 - same]:
                same += 1
            if same > best:
                best, key = same, k
        return key if best >= min(2, len(want)) else None


def _remembered(name: str, user_id: str | None) -> dict | None:
    with db_conn() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("""CREATE TABLE IF NOT EXISTS plex_playlists (owner TEXT NOT NULL, name TEXT NOT NULL, plex_id TEXT NOT NULL, import_id TEXT NOT NULL,
                        added TEXT NOT NULL, PRIMARY KEY (owner, name))""")
        row = conn.execute("SELECT * FROM plex_playlists WHERE owner = ? AND name = ?", (user_id or "", name)).fetchone()
        conn.commit()
    return {**dict(row), "added": set(json.loads(row["added"]))} if row else None


def _remember(name: str, user_id: str | None, plex_id: str, import_id: str, added: set[str]) -> None:
    with db_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO plex_playlists (owner, name, plex_id, import_id, added) VALUES (?, ?, ?, ?, ?)",
                     (user_id or "", name, plex_id, import_id, json.dumps(sorted(added))))
        conn.commit()


def _playlist(plex: _Plex, plex_id: str) -> bool:
    try:
        return bool(plex.ask("GET", f"/playlists/{plex_id}").get("Metadata"))
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return False
        raise


def _items(plex: _Plex, plex_id: str) -> list[tuple[str, str]]:
    return [(str(x["ratingKey"]), str(x["playlistItemID"])) for x in plex.pages(f"/playlists/{plex_id}/items")]


def _write(plex: _Plex, name: str, keys: list[str], import_id: str, user_id: str | None) -> str:
    """Make the playlist or add what it's missing, and say what happened."""
    machine = plex.ask("GET", "/identity")["machineIdentifier"]

    def uri(some: list[str]) -> str:
        return f"server://{machine}/com.plexapp.plugins.library/library/metadata/{','.join(some)}"

    known = _remembered(name, user_id)
    plex_id = None
    if known and _playlist(plex, known["plex_id"]):
        plex_id = known["plex_id"]
    elif known and known["import_id"] == import_id:
        return "you deleted it in Plex, so it stays deleted"
    else:
        known = None
        same = [p for p in plex.pages("/playlists", playlistType="audio") if (p.get("title") or "").casefold() == name.casefold()]
        plain = [p for p in same if str(p.get("smart") or 0) not in ("1", "True", "true")]
        if same and not plain:
            return "Plex has a smart playlist with that name, so it was left alone"
        if plain:
            plex_id = str(plain[0]["ratingKey"])

    before = _items(plex, plex_id) if plex_id else []
    had = {k for k, _ in before}
    taken_out = known["added"] - had if known else set()
    new = [k for k in keys if k not in had and k not in taken_out]
    left = list(new)
    if not plex_id:
        if not new:
            return "none of its songs are in Plex yet"
        made = plex.ask("POST", "/playlists", type="audio", title=name, smart=0, uri=uri(left[:BATCH]))
        plex_id, left = str(made["Metadata"][0]["ratingKey"]), left[BATCH:]
    for n in range(0, len(left), BATCH):
        plex.ask("PUT", f"/playlists/{plex_id}/items", uri=uri(left[n:n + BATCH]))
    _remember(name, user_id, plex_id, import_id, (known["added"] if known else set()) | set(new))

    # A late song goes where the original has it, behind the nearest one before it. The first time in a playlist of yours, they stay at the end.
    if known and new:
        ids = dict(_items(plex, plex_id))
        for k in new:
            ahead = next((x for x in reversed(keys[:keys.index(k)]) if x in ids), None)
            if k in ids:
                plex.ask("PUT", f"/playlists/{plex_id}/items/{ids[k]}/move", **({"after": ids[ahead]} if ahead else {}))
    if not before:
        return f"made, with {len(new)} songs"
    return f"{len(new)} added" if new else "already up to date"


def sync(name: str, files: list[Path], import_id: str, user_id: str | None = None) -> str | None:
    """Put these files in the Plex playlist with this name, in this order. Never raises: the songs and the M3U are fine either way."""
    if not enabled() or not files:
        return None
    try:
        url, token = get_setting("plex_url", user_id=user_id), get_setting("plex_token", user_id=user_id)
        if not (url and token):
            print(f"Plex playlist {name!r}: skipped, connect Plex in Settings first")
            return None
        files = list(dict.fromkeys(files))
        plex = _Plex(url, token)
        try:
            trigger_plex_scan(user_id=user_id)
            library = _Library(plex)
            if not library.sections:
                print(f"Plex playlist {name!r}: skipped, Plex has no music library")
                return None
            began = quiet = time.monotonic()
            found = {f: k for f in files if (k := library.find(f))}
            while len(found) < len(files) and time.monotonic() - quiet < WAIT_QUIET and time.monotonic() - began < WAIT_MAX:
                time.sleep(WAIT_STEP)
                library.look_again(len(files))
                more = {f: k for f in files if f not in found and (k := library.find(f))}
                if more:
                    found.update(more)
                    quiet = time.monotonic()
            keys = list(dict.fromkeys(found[f] for f in files if f in found))
            with _WRITING:
                said = _write(plex, name, keys, import_id, user_id)
        finally:
            plex.http.close()
        lost = len(files) - len(found)
        if lost:
            said += f" ({lost} of {len(files)} not in Plex, like {next(f for f in files if f not in found).name}. Does Plex use the same music folder?)"
        print(f"Plex playlist {name!r}: {said}")
        return said
    except Exception as e:
        # Never the address: httpx puts it in its messages
        why = f"Plex answered {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
        print(f"Plex playlist {name!r}: skipped, {why}")
        return None
