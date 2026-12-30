"""Keeps a song in its Plex playlists when an upgrade changes the file's name.

Plex sees Song.mp3 becoming Song.flac as one song leaving and another arriving, and drops the first from every playlist.
So the playlists holding the old file are written down before the swap, and once Plex has found the new file it gets the
same spot in each. That covers the owner's playlists and those of everyone the server is shared with. A swap that keeps
the file name needs none of this: Plex keeps the song.

Read-only check of the connection:  python3 library/plex_playlists.py
"""

import json
import os
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx

from core.constants import MUSIC_DIR
from core.db import db_conn
from core.settings import get_setting

PLEX_TV = "https://plex.tv"
OWNER = ""                  # the account the server belongs to
BEFORE = 30                 # how many songs ahead of it are remembered, to find its spot again
RESCAN_EVERY = 3600         # seconds
GIVE_UP = 3 * 86400


class PlexUnavailable(Exception):
    pass


class _NotAllowed(PlexUnavailable):
    pass


def _parts(path) -> list[str]:
    return [p for p in unicodedata.normalize("NFC", str(path)).replace("\\", "/").split("/") if p]


def _inside(user_id, path) -> list[str]:
    """The path below the music folder: Plex has its own name for the folder itself."""
    try:
        return _parts(Path(path).relative_to(get_setting("music_dir", str(MUSIC_DIR), user_id=user_id)))
    except ValueError:
        return _parts(path)


def _same(ours: list[str], plex_file: str) -> int:
    """How many names match, counted from the file name back. 0 unless the folder matches too."""
    theirs, n = _parts(plex_file), 0
    while n < min(len(ours), len(theirs)) and ours[-1 - n] == theirs[-1 - n]:
        n += 1
    return n if n >= min(2, len(ours)) else 0


def _files(item: dict) -> list[str]:
    return [p["file"] for m in item.get("Media") or [] for p in m.get("Part") or [] if p.get("file")]


def _score(ours: list[str], item: dict) -> int:
    return max((_same(ours, f) for f in _files(item)), default=0)


class Plex:
    def __init__(self, user_id: str | None = None):
        self.url = (get_setting("plex_url", user_id=user_id) or "").rstrip("/")
        self.token = get_setting("plex_token", user_id=user_id) or ""
        self.http = httpx.Client(timeout=60)
        self._machine = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token)

    def ask(self, method: str, path: str, token: str | None = None, missing_ok: bool = False, **params) -> dict:
        try:
            r = self.http.request(method, self.url + path, params=params,
                                  headers={"X-Plex-Token": token or self.token, "Accept": "application/json"})
        except httpx.HTTPError as e:
            raise PlexUnavailable(f"Plex didn't answer ({type(e).__name__})") from None
        if r.status_code == 404 and missing_ok:
            return {}
        if r.status_code in (401, 403):
            raise _NotAllowed(f"Plex refused ({r.status_code})")
        if r.status_code >= 400:
            raise PlexUnavailable(f"Plex answered {r.status_code}")
        try:
            return (r.json() or {}).get("MediaContainer") or {}
        except ValueError:
            return {}

    @property
    def machine(self) -> str:
        if not self._machine:
            self._machine = self.ask("GET", "/identity").get("machineIdentifier")
            if not self._machine:
                raise PlexUnavailable("Plex didn't say which server it is")
        return self._machine

    def people(self) -> dict[str, str]:
        """{account id: token} for the owner and everyone the server is shared with."""
        found = {OWNER: self.token}
        try:
            r = self.http.get(f"{PLEX_TV}/api/servers/{self.machine}/shared_servers", headers={"X-Plex-Token": self.token})
        except httpx.HTTPError as e:
            raise PlexUnavailable(f"plex.tv didn't answer ({type(e).__name__})") from None
        if r.status_code in (401, 403, 404):
            return found                    # not the owner's token, so nobody else's playlists can be reached
        if r.status_code >= 400:
            raise PlexUnavailable(f"plex.tv answered {r.status_code}")
        try:
            for s in ET.fromstring(r.content).iter("SharedServer"):
                if s.get("accessToken") and (s.get("userID") or s.get("username")):
                    found[s.get("userID") or s.get("username")] = s.get("accessToken")
        except ET.ParseError:
            raise PlexUnavailable("plex.tv sent something unreadable") from None
        return found

    def playlists(self, token: str) -> list[dict]:
        rows = self.ask("GET", "/playlists", token, playlistType="audio").get("Metadata") or []
        return [p for p in rows if str(p.get("smart", "")).lower() not in ("1", "true")]

    def items(self, playlist: str, token: str) -> list[dict]:
        return self.ask("GET", f"/playlists/{playlist}/items", token).get("Metadata") or []

    def sections(self) -> list[str]:
        return [s["key"] for s in self.ask("GET", "/library/sections").get("Directory") or [] if s.get("type") == "artist"]

    def rescan(self) -> None:
        for s in self.sections():
            self.ask("GET", f"/library/sections/{s}/refresh")


def configured(user_id: str | None = None) -> bool:
    return bool(get_setting("plex_url", user_id=user_id) and get_setting("plex_token", user_id=user_id))


def reachable(user_id: str | None = None) -> bool:
    """False only when Plex is set up and can't be asked."""
    if not configured(user_id):
        return True
    try:
        with Plex(user_id) as plex:
            plex.people()
        return True
    except PlexUnavailable as e:
        print(f"Plex playlists: {e}")
        return False


def remember(user_id: str | None, path: Path) -> list[dict]:
    """Every spot this file has in a playlist. Raises PlexUnavailable when that can't be told for sure."""
    if not configured(user_id):
        return []
    ours, spots = _inside(user_id, path), []
    with Plex(user_id) as plex:
        for who, token in plex.people().items():
            try:
                playlists = plex.playlists(token)
            except _NotAllowed:
                if who == OWNER:
                    raise
                continue                    # no access to the server any more
            for p in playlists:
                items = plex.items(p["ratingKey"], token)
                for n, item in enumerate(items):
                    score = _score(ours, item)
                    if score:
                        spots.append({"who": who, "playlist": str(p["ratingKey"]), "name": p.get("title") or "", "score": score,
                                      "song": str(item["ratingKey"]), "album": str(item.get("parentRatingKey") or ""),
                                      "spot": item["playlistItemID"], "first": n == 0,
                                      "before": [i["playlistItemID"] for i in reversed(items[max(0, n - BEFORE):n])]})
    # Another copy with the same artist folder and file name can match less closely. The closest is ours.
    best = max((s["score"] for s in spots), default=0)
    return [s for s in spots if s["score"] == best]


def _table(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS plex_playlist_repairs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, new_path TEXT NOT NULL, spots TEXT NOT NULL,
        created_at REAL NOT NULL, scanned_at REAL NOT NULL)""")


def repair_later(user_id: str | None, new_path: Path, spots: list[dict]) -> None:
    if not spots:
        return
    now = time.time()
    with db_conn() as conn:
        _table(conn)
        conn.execute("INSERT INTO plex_playlist_repairs (user_id, new_path, spots, created_at, scanned_at) VALUES (?, ?, ?, ?, ?)",
                     (user_id, str(new_path), json.dumps(spots), now, now))
        conn.commit()


def _find_new(plex: Plex, ours: list[str], spots: list[dict]) -> str | None:
    """The song Plex made of the new file, or None while it hasn't found it yet."""
    need = spots[0]["score"]

    def places():
        for key in {s["song"] for s in spots}:
            yield plex.ask("GET", f"/library/metadata/{key}", missing_ok=True)
        for key in {s["album"] for s in spots if s["album"]}:
            yield plex.ask("GET", f"/library/metadata/{key}/children", missing_ok=True)
        for s in plex.sections():
            yield plex.ask("GET", f"/library/sections/{s}/all", type=10, sort="addedAt:desc",
                           **{"X-Plex-Container-Start": 0, "X-Plex-Container-Size": 500})

    for found in places():
        for item in found.get("Metadata") or []:
            if _score(ours, item) >= need:
                return str(item["ratingKey"])
    return None


def _put_back(plex: Plex, playlist: str, token: str, spots: list[dict], new: str) -> None:
    """Give the new song the old one's spots in one playlist. Safe to run again after stopping half way."""
    def now():
        return plex.items(playlist, token)

    items = now()
    already = sum(str(i["ratingKey"]) == new for i in items)
    for spot in spots[already:]:
        plex.ask("PUT", f"/playlists/{playlist}/items", token,
                 uri=f"server://{plex.machine}/com.plexapp.plugins.library/library/metadata/{new}")
        had, items = {i["playlistItemID"] for i in items}, now()
        added = [i["playlistItemID"] for i in items if i["playlistItemID"] not in had and str(i["ratingKey"]) == new]
        if not added:
            raise PlexUnavailable(f"Plex didn't add the song to {spot['name']}")
        here = {i["playlistItemID"] for i in items}
        after = next((b for b in [spot["spot"], *spot["before"]] if b in here), None)
        if after is not None or spot["first"]:
            plex.ask("PUT", f"/playlists/{playlist}/items/{added[-1]}/move", token, **({} if after is None else {"after": after}))
            items = now()
    # The new one is in. Only now does the old one go, if Plex still lists it.
    items = now()
    if sum(str(i["ratingKey"]) == new for i in items) < len(spots):
        raise PlexUnavailable(f"the song isn't in {spots[0]['name']} yet")
    for old in {s["spot"] for s in spots} & {i["playlistItemID"] for i in items if str(i["ratingKey"]) != new}:
        plex.ask("DELETE", f"/playlists/{playlist}/items/{old}", token, missing_ok=True)


def _repair(row) -> list[dict]:
    """Do what can be done for one song. Returns the spots still to do."""
    user_id, path, spots = row["user_id"], Path(row["new_path"]), json.loads(row["spots"])
    with Plex(user_id) as plex:
        if not plex.configured:
            return spots
        new = _find_new(plex, _inside(user_id, path), spots)
        if new is None:
            if time.time() - row["scanned_at"] > RESCAN_EVERY:
                plex.rescan()
                with db_conn() as conn:
                    conn.execute("UPDATE plex_playlist_repairs SET scanned_at = ? WHERE id = ?", (time.time(), row["id"]))
                    conn.commit()
            return spots
        if new in {s["song"] for s in spots}:
            return []                       # Plex kept the song, so it never left
        people, left = plex.people(), []
        groups: dict[tuple, list[dict]] = {}
        for s in spots:
            groups.setdefault((s["who"], s["playlist"]), []).append(s)
        for (who, playlist), group in groups.items():
            try:
                if who in people:           # otherwise they no longer have the server
                    if not any(str(p["ratingKey"]) == playlist for p in plex.playlists(people[who])):
                        continue            # they deleted the playlist
                    _put_back(plex, playlist, people[who], group, new)
                    print(f"Plex playlists: {path.name} is back in {group[0]['name']}")
            except PlexUnavailable as e:
                print(f"Plex playlists: {group[0]['name']} not fixed yet, {e}")
                left += group
        return left


def repair_pending() -> None:
    """Fix the playlists of songs that Plex has found since the last look."""
    with db_conn() as conn:
        _table(conn)
        rows = conn.execute("SELECT id, user_id, new_path, spots, created_at, scanned_at FROM plex_playlist_repairs ORDER BY id").fetchall()
    for r in rows:
        row = dict(zip(("id", "user_id", "new_path", "spots", "created_at", "scanned_at"), r))
        try:
            left = _repair(row)
        except PlexUnavailable as e:
            print(f"Plex playlists: later, {e}")
            left = json.loads(row["spots"])
        if left and time.time() - row["created_at"] > GIVE_UP:
            print(f"Plex playlists: GAVE UP on {row['new_path']}. Add it by hand to: {', '.join(sorted({s['name'] for s in left}))}")
            left = []
        with db_conn() as conn:
            if left:
                conn.execute("UPDATE plex_playlist_repairs SET spots = ? WHERE id = ?", (json.dumps(left), row["id"]))
            else:
                conn.execute("DELETE FROM plex_playlist_repairs WHERE id = ?", (row["id"],))
            conn.commit()


def check() -> int:
    """Say whether Plex can be asked, whose playlists can be read, and whether its songs are recognised. Changes nothing."""
    with db_conn() as conn:
        try:
            users = [r[0] for r in conn.execute("SELECT id FROM users")]
        except Exception:
            users = []
    user = next((u for u in [None, *users] if configured(u)), None)
    if not configured(user):
        print("Plex isn't connected in MusicGrabber. Add its address and token in Settings first.")
        return 1
    try:
        with Plex(user) as plex:
            root, seen, known = Path(get_setting("music_dir", str(MUSIC_DIR), user_id=user)), 0, 0
            people = plex.people()
            for who, token in people.items():
                try:
                    lists = plex.playlists(token)
                except _NotAllowed:
                    print(f"  {who}: no access, skipped")
                    continue
                files = [f for p in lists for i in plex.items(p["ratingKey"], token) for f in _files(i)]
                print(f"  {'you' if who == OWNER else 'person ' + who}: {len(lists)} playlists, {len(files)} songs")
                for f in files[:200]:
                    seen += 1
                    tail = _parts(f)
                    known += any((root / Path(*tail[n:])).exists() for n in range(max(0, len(tail) - 5), len(tail) - 1))
    except PlexUnavailable as e:
        print(f"NOT WORKING: {e}")
        return 1
    print(f"PLEX CHECK: {len(people)} accounts, {known} of {seen} playlist songs recognised in the music folder")
    return 0 if known or not seen else 1


if __name__ == "__main__":
    sys.exit(check())
