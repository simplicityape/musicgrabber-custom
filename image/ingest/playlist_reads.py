"""Reads playlists in the background, and keeps the finished song lists.

A big Spotify playlist takes minutes to read. Answering in one request means anything in between with a time limit
(Cloudflare: about two minutes) cuts the page off. Here the page starts a read, then asks how it's going.
Finished lists are kept next to the database, as text to look at and as JSON to load again with everything known about them.
"""

import hashlib
import json
import re
import threading
import time
import uuid
from pathlib import Path

from fastapi import HTTPException

from core.constants import DB_PATH
from core.utils import spawn_daemon_thread

KEEP = 20                    # saved lists per account
AT_ONCE = 3                  # reads per account
FORGET = 3600                # seconds a finished read can still be asked for
_READS: dict[str, dict] = {}
_LOCK = threading.Lock()


def start(url: str, user_id: str | None, read) -> str:
    """Run read() in the background and return an id to ask about it. The same link twice shares one read."""
    with _LOCK:
        now = time.monotonic()
        for k in [k for k, r in _READS.items() if r["ended"] and now - r["ended"] > FORGET]:
            del _READS[k]
        going = {k: r for k, r in _READS.items() if r["user"] == user_id and not r["ended"]}
        for k, r in going.items():
            if r["url"] == url:
                return k
        if len(going) >= AT_ONCE:
            raise HTTPException(status_code=429, detail=f"Already reading {AT_ONCE} playlists. Wait for one to finish.")
        read_id = uuid.uuid4().hex
        _READS[read_id] = {"user": user_id, "url": url, "began": now, "ended": None, "result": None, "error": None}
    spawn_daemon_thread(_run, read_id, url, user_id, read)
    return read_id


def _run(read_id: str, url: str, user_id: str | None, read) -> None:
    result = error = None
    try:
        result = read()
    except HTTPException as e:
        error = str(e.detail)
    except Exception as e:
        print(f"Playlist read failed: {type(e).__name__}: {e}")
        error = "Failed to fetch playlist"
    if result and result["tracks"] and not result.get("warning") and not result.get("partial"):
        save(url, user_id, result)                           # a list that may be short isn't worth keeping
    with _LOCK:
        _READS[read_id].update(result=result, error=error, ended=time.monotonic())


def progress(read_id: str, user_id: str | None) -> dict:
    with _LOCK:
        r = _READS.get(read_id)
        if not r or r["user"] != user_id:
            raise HTTPException(status_code=404, detail="That playlist read is gone, most likely because MusicGrabber restarted. Fetch it again.")
        state = "failed" if r["error"] else "done" if r["ended"] else "reading"
        return {"status": state, "seconds": int((r["ended"] or time.monotonic()) - r["began"]), "detail": r["error"], "result": r["result"]}


def reading(user_id: str | None) -> int:
    with _LOCK:
        return sum(r["user"] == user_id and not r["ended"] for r in _READS.values())


def _folder(user_id: str | None) -> Path:
    return DB_PATH.parent / "playlists" / (re.sub(r"[^\w-]", "_", user_id) if user_id else "everyone")


def _remove(folder: Path, list_id: str) -> None:
    for f in list(folder.iterdir()):
        if f.name == f"{list_id}.json" or f.name.endswith(f" {list_id}.txt"):
            f.unlink(missing_ok=True)


def save(url: str, user_id: str | None, result: dict) -> None:
    """Keep a finished list, in place of an older one from the same link. Never raises: the page has the list either way."""
    try:
        folder = _folder(user_id)
        folder.mkdir(parents=True, exist_ok=True)
        list_id = hashlib.sha256(url.encode()).hexdigest()[:12]
        _remove(folder, list_id)
        name = re.sub(r'[^\w .&()-]', "_", result["playlist_name"] or "Playlist").strip(" .")[:60] or "Playlist"
        (folder / f"{name} {list_id}.txt").write_text("\n".join(result["tracks"]) + "\n", encoding="utf-8")
        part = folder / f".{list_id}.part"
        part.write_text(json.dumps({"url": url, "saved": int(time.time()), "result": result}), encoding="utf-8")
        part.replace(folder / f"{list_id}.json")
        for old in saved(user_id)[KEEP:]:
            _remove(folder, old["id"])
    except Exception as e:
        print(f"Playlist list not saved: {type(e).__name__}: {e}")


def saved(user_id: str | None) -> list[dict]:
    """This account's saved lists, newest first."""
    found = []
    for f in _folder(user_id).glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            found.append({"id": f.stem, "name": d["result"]["playlist_name"], "count": len(d["result"]["tracks"]), "url": d["url"], "saved": d["saved"]})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(found, key=lambda x: x["saved"], reverse=True)


def load(list_id: str, user_id: str | None) -> dict:
    try:
        if re.fullmatch(r"[0-9a-f]{12}", list_id):
            return json.loads((_folder(user_id) / f"{list_id}.json").read_text(encoding="utf-8"))["result"]
    except (OSError, ValueError, KeyError):
        pass
    raise HTTPException(status_code=404, detail="That saved list is gone.")
