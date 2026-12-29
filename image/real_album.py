"""Finds the album a single song is really on, that album's cover, and where it goes in the library."""
import difflib
import json
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request

MIXED = re.compile(r"\b(hits|best of|greatest|now that'?s|karaoke|essentials?|definitive|anthology|top \d+|throwback|workout)\b", re.I)
MAYBE = re.compile(r"\b(playlist|collection|ultimate|vol\.?|volume|summer|party|vibes?|classics|gold|chronicles|legends?|platinum|the best)\b", re.I)     # hits collections, but real albums too
EDITION = re.compile(r"\s*[\(\[](?![^)\]]*['\u2019]s version)[^)\]]*\b(?:deluxe|expanded|re-?master(?:ed)?|anniversary|edition|bonus|reissue|re-?release|release|explicit)\b[^)\]]*[\)\]]", re.I)
SONG = (".flac", ".m4a", ".mp3", ".opus", ".ogg")
SCORE = re.compile(r"soundtrack|motion picture|music from|\bost\b|inspired by|\bcast\b|musical", re.I)
ALTERED = re.compile(r"sped.?up|slowed|nightcore|reverb|8d audio|instrumental|a.?cappella", re.I)
LIVE = re.compile(r"\blive\b|unplugged|in concert", re.I)
NONE = ("", "singles", "single", "unknownalbum")
SEEN, KINDS, WHO, NAMES = {}, {}, {}, {}
SAME = {"ye": "Kanye West", "youngjeezy": "Jeezy"}          # album artist only
VARIOUS = ("variousartists", "various")
ONE_ACT = re.compile(r",\s*(?:jr|sr|the creator|wind|lake|stills|paul)\b", re.I)       # a comma inside one act's name


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").casefold()
    return re.sub(r"[\W_]+", "", "".join(c for c in s if not unicodedata.combining(c))) or (s or "").strip()


def words(s):
    s = unicodedata.normalize("NFKD", s or "").casefold()
    s = re.sub(r"['\u2019.]", "", "".join(c for c in s if not unicodedata.combining(c)))
    return {w for w in re.split(r"[\W_]+", s) if w and w not in ("the", "and")} or {s.strip()}


def same_artist(a, b):
    a, b = words(a), words(b)
    return a <= b or b <= a


def near_artist(a, b):
    """The Jimi Hendrix Experience and Jimi Hendrix, but not Prince and Prince Royce, and never a tribute act."""
    if re.search(r"tribute|karaoke|performed|cover|experience$", a, re.I) and not words(a) <= words(b):
        return False
    return same_artist(a, b) and min(len(words(a)), len(words(b))) > 1


def main_artist(s):
    return re.split(r"\s*(?:,|;|/| & |\(?\bfeat\b\.?|\(?\bft\b\.?|\bfeaturing\b)", s or "", flags=re.I)[0].strip()


def plain(s):
    s = re.sub(r"\s*[\(\[][^)\]]*\b(?:feat|ft|featuring|with|official|audio|video|lyrics?|explicit|remaster(?:ed)?|bonus)\b[^)\]]*[\)\]]", "", s or "", flags=re.I)
    s = re.sub(r"\s+-\s+[^-]*\bremaster(?:ed)?\b.*$", "", s, flags=re.I)
    return re.sub(r"\s+(?:feat|ft)\.? .*$", "", s, flags=re.I).strip()


def bare(t):
    """An album's name without (Deluxe Edition), [Remastered], - EP and the like."""
    return norm(re.sub(r"\s-\s(single|ep)$", "", re.sub(r"[\(\[][^)\]]*[\)\]]", "", t or "").strip(), flags=re.I))


def web(url):
    q = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(q, timeout=8) as r:
        return r.read()


def deezer(path):
    if path in SEEN:
        return SEEN[path]
    for again in (True, False):
        d = json.loads(web("https://api.deezer.com/" + path))
        if (d.get("error") or {}).get("code") != 4:          # 4: asked too often, wait a moment
            break
        if again:
            time.sleep(5)
    if d.get("error"):
        raise OSError("Deezer said no")
    if len(SEEN) > 300:
        SEEN.clear()
    SEEN[path] = d
    return d


def first(s):
    """White Wedding (Pt. 1) and White Wedding are the same song."""
    return re.sub(r"[\s,:-]*[\(\[]?\s*\b(?:pt|part)\.?\s*(?:1|one|i)\s*[\)\]]?$", "", plain(s), flags=re.I) or plain(s)


def ask(s):
    return urllib.parse.quote(re.sub("[\u2010-\u2015]", "-", s.replace("\u2019", "'")))


def tidy(t):
    """An album's name without (Deluxe Edition), [2014 Remaster] or - Single. (Taylor's Version) and (Live) stay."""
    return EDITION.sub("", re.sub(r"\s-\s(Single|EP)$", "", t or "", flags=re.I)).strip() or (t or "").strip()


def musicbrainz(query):
    """Ask through MusicGrabber's own queue, which takes turns with its other questions and tries again when one fails."""
    from metadata.mbclient import MB_HEADERS
    from metadata.musicbrainz import _mb_get_with_retry
    r = _mb_get_with_retry("https://musicbrainz.org/ws/2/release-group", params={"query": query, "fmt": "json", "limit": 25}, headers=dict(MB_HEADERS), timeout=15, attempts=4)
    r.raise_for_status()
    return r.json().get("release-groups") or []


def collection(owner, album):
    """Does MusicBrainz list this as a hits collection? True, False, or None if it doesn't know it."""
    key = norm(owner), norm(tidy(album))
    if key not in KINDS:
        q = lambda v: '"' + re.sub(r'[\\"]', " ", v) + '"'
        try:
            rows = musicbrainz(f"releasegroup:{q(tidy(album))} AND artist:{q(owner)}")
        except Exception as e:
            print(f"Real album: MusicBrainz didn't answer ({type(e).__name__}: {e})"[:200], flush=True)
            return None
        rows = [set(x.get("secondary-types") or []) for x in rows if norm(tidy(x.get("title"))) == key[1]
                and any(same_artist((c.get("artist") or c).get("name") or "", owner) for c in x.get("artist-credit") or [] if isinstance(c, dict))]
        KINDS[key] = all("Compilation" in x and "Soundtrack" not in x for x in rows) if rows else None
    return KINDS[key]


def hits(owner, album):
    """Is this a hits collection? A name that could be either is looked up."""
    return bool(MIXED.search(album)) or bool(MAYBE.search(album)) and collection(owner, album) is not False


def fits(title, h):
    """How well this album suits the song (smaller is better) and whose it is, or None if the song shouldn't be filed there."""
    name = h["album"]["title"]
    if MIXED.search(name) or ALTERED.search(name + " " + h["title"]) and not ALTERED.search(title):
        return None
    a = deezer(f"album/{h['album']['id']}")
    kind, by = a.get("record_type"), (a.get("artist") or {}).get("name") or ""
    if kind in ("compile", "compilation"):
        return None
    if not SCORE.search(name) and (norm(by) == "variousartists" or not same_artist(by, h["artist"]["name"])):
        return None
    return (bool(LIVE.search(name)) and not LIVE.search(title), {"album": 0, "ep": 1}.get(kind, 2), tidy(name) != name), by


def lookup(artist, title, secs, worst=2):
    """The best release with this song, or None. worst: 2 takes a single too, 1 only albums and EPs, 0 only albums."""
    who, name, until = main_artist(artist), plain(title), time.time() + 40
    if not who or not name:
        return None
    good, seen = [], set()
    rows = [(n, h) for n, h in enumerate(deezer(f"search?limit=40&q={ask(who + ' ' + name)}").get("data") or [])
            if norm(first(h["title"])) == norm(first(name)) and not (secs and abs(h["duration"] - secs) > 4)]
    exact = [x for x in rows if norm(x[1]["artist"]["name"]) in (norm(who), norm(artist))]
    for n, h in exact or [x for x in rows if near_artist(x[1]["artist"]["name"], who)]:
        if h["album"]["id"] in seen or len(seen) >= 10 or time.time() > until:
            continue
        seen.add(h["album"]["id"])
        f = fits(title, h)
        if f is not None and f[0][1] <= worst:
            good.append((f[0], n, h, f[1]))
    good.sort(key=lambda x: x[:2])
    for f, _, h, by in good:
        owner = by if by and norm(by) != "variousartists" else h["artist"]["name"] if exact else who
        if f[1] < 2 and (collection(owner, h["album"]["title"]) or MAYBE.search(h["album"]["title"]) and hits(owner, h["album"]["title"])):
            continue
        t = deezer(f"track/{h['id']}")
        return dict(album=tidy(h["album"]["title"]), artist=owner, track=t.get("track_position") or 1, disc=t.get("disk_number") or 1,
                    total=None, year=(t.get("release_date") or "")[:4] or None, kind=f[1], cover=h["album"].get("cover_xl") or "")
    return None


def carries(a, title, secs):
    """Is this song on this album? A slightly different spelling or length still counts."""
    want = bare(first(title))
    for t in deezer(f"album/{a['id']}/tracks?limit=300").get("data") or []:
        got = bare(first(t["title"]))
        if (got == want or min(len(got), len(want)) > 5 and difflib.SequenceMatcher(None, got, want).ratio() > 0.8) and not (secs and abs(t["duration"] - secs) > 45):
            return True
    return False


def named(album, owner):
    """(this artist's albums with that name, best first; whether it's a compilation under somebody else's name)"""
    rows = [a for a in deezer(f"search/album?limit=25&q={ask(main_artist(owner) + ' ' + album)}").get("data") or [] if bare(a["title"]) == bare(album)]
    ours = [a for a in rows if same_artist(a["artist"]["name"], owner) or same_artist(a["artist"]["name"], main_artist(owner))]
    ours.sort(key=lambda a: (norm(a["artist"]["name"]) not in (norm(owner), norm(main_artist(owner))), norm(a["title"]) != norm(album), a.get("record_type") == "single"))
    if ours:
        return ours, False
    rows += [a for a in deezer(f"search/album?limit=25&q={ask(album)}").get("data") or [] if bare(a["title"]) == bare(album)]
    return [], any(a.get("record_type") in ("compile", "compilation") or norm(a["artist"]["name"]) == "variousartists" for a in rows)


def doubt(album, owner, title, secs):
    """(why this album may be wrong or '', what's good enough to replace it, see lookup)"""
    ours, odd = named(album, owner)
    if odd or ours and all(a.get("record_type") in ("compile", "compilation") for a in ours) or collection(owner, album):
        return "a hits collection", 2
    if not ours:
        return "not known by that name", 0
    if not any(carries(a, title, secs) for a in ours[:3]):
        return "the song isn't on it", 2
    if all(a.get("record_type") == "single" for a in ours):
        return "only a single", 1
    return "", 2


def albums_dir():
    return os.path.join(os.environ.get("MUSIC_DIR") or "/music", "Albums")


def who_key(s):
    return norm((s or "").replace("&", " and "))


def artists():
    """{name without capitals, accents and symbols: that artist's folder in Albums}, read again every minute."""
    if time.time() - WHO.get("at", 0) > 60:
        try:
            WHO["dirs"] = {who_key(d): d for d in sorted(os.listdir(albums_dir())) if not d.startswith(".")}
        except OSError:
            WHO["dirs"] = {}
        WHO["at"] = time.time()
        NAMES.clear()
    return WHO["dirs"]


def tags(path):
    """(album, album artist, artist, disc number or 0) of a song."""
    import mutagen
    m = mutagen.File(path, easy=True)

    def has(k):
        try:
            return str(((m.tags or {}).get(k) or [""])[0]).strip()
        except (KeyError, ValueError):
            return ""
    n = re.match(r"\d+", has("discnumber"))
    return has("album"), has("albumartist"), has("artist"), int(n[0]) if n else 0


def songs(folder):
    try:
        return [os.path.join(folder, x) for x in sorted(os.listdir(folder)) if x.lower().endswith(SONG) and not x.startswith(".")]
    except OSError:
        return []


def spelled(name):
    """An artist's name the way the library already spells it: Twenty One Pilots, not twenty one pilots."""
    key = who_key(name)
    folder = artists().get(key)
    if not folder:
        return name
    if key not in NAMES:
        NAMES[key] = name
        votes, base = {}, os.path.join(albums_dir(), folder)
        try:
            for d in sorted(os.listdir(base))[:8]:
                for x in songs(os.path.join(base, d))[:1]:
                    for y in tags(x)[1:3]:
                        if who_key(y) == key:
                            votes[y] = votes.get(y, 0) + 1
            if votes:
                NAMES[key] = max(votes, key=votes.get)
        except Exception:
            pass
    return NAMES[key]


def owner_of(given, artist, lead=None):
    """The one artist an album belongs to. An album's own artist is only tidied; without one, it's the song's main artist."""
    name = re.sub(r"\s+[\(\[]?(?:feat|ft)\.?\s.*$", "", given or lead or artist or "", flags=re.I).strip()
    first = re.split(r"\s*(?:,\s|;\s?)\s*", name)[0].strip()
    if first != name and not ONE_ACT.search(name) and norm(name) != norm(lead) and who_key(name) not in artists() and who_key(first) in artists():
        name = first
    if not given and not lead and who_key(name) not in artists():         # Simon & Garfunkel stay together if you have them
        first = re.split(r"\s+(?:&|x)\s+", name)[0].strip()
        name = first if who_key(first) in artists() else name
    return spelled(SAME.get(norm(name), name))


def home(album, owner):
    """The folder this album already has: (artist folder, album folder, album's name, its artist), or None."""
    try:
        who = artists().get(who_key(owner))
        if not who or norm(album) in NONE:
            return None
        found = []
        for d in os.listdir(os.path.join(albums_dir(), who)):
            if norm(tidy(re.sub(r" \(\d{4}\)$", "", d))) == norm(tidy(album)):
                inside = songs(os.path.join(albums_dir(), who, d))
                for x in inside[:1]:
                    has = tags(x)
                    if norm(tidy(has[0])) == norm(tidy(album)):
                        found.append((len(inside), d, has))
        if found:
            _, d, has = max(found)
            return who, d, has[0], has[1] or owner
    except Exception:
        pass
    return None


def choose(album, album_artist, artist, title, secs, lead=None):
    """(album, album artist, what was found or None). Keeps an album the song is really on; never raises."""
    try:
        various = norm(album_artist) in VARIOUS
        owner = main_artist(artist) if various or not album_artist else album_artist
        must = norm(album) in NONE or various or bool(MIXED.search(album))
        why, worst = "", 2
        if not must:
            try:
                why, worst = doubt(album, owner, title, secs)
            except Exception as e:
                print(f"Real album: couldn't check {album}, keeping it ({type(e).__name__})", flush=True)
        hit = None
        if must or why:
            try:
                hit = lookup(artist, title, secs, worst)
            except Exception as e:
                print(f"Real album lookup failed for {artist} - {title}: {type(e).__name__}", flush=True)
        if hit and why and (norm(tidy(hit["album"])) in norm(album) or norm(tidy(album)) in norm(hit["album"])) and worst == 0:
            hit = None                                       # the same album under a longer or shorter name
        if hit:
            print(f"Real album: {artist} - {title} is on {hit['album']}" + (f", not {album} ({why})" if why else ""), flush=True)
            album, album_artist = hit["album"], hit["artist"]
        elif must:
            print(f"Real album: none found for {artist} - {title}, using its own name", flush=True)
            return plain(title) or title, owner_of(None if various else album_artist, artist, lead), None
        album_artist = owner_of(album_artist, artist, lead)
        have = home(album, album_artist)
        if have and (have[2], have[3]) != (album, album_artist):
            print(f"Real album: joining the {have[2]} you already have", flush=True)
            album, album_artist = have[2:]
        return album, album_artist, hit
    except Exception as e:
        print(f"Real album: skipped, {type(e).__name__}", flush=True)
        return album, album_artist, None


def for_path(mb, album, owner, year, real, artist="", title="", lead=None):
    """What the folder is made from: the album the song is tagged with. None puts it with the singles."""
    try:
        owner = owner_of(owner, artist, lead)
        if norm(album) in NONE or norm(owner) in VARIOUS + ("",):
            return None
        have = home(album, owner)
        if not have and bare(album) == bare(first(title)) and (real or {}).get("kind", 2) > 1:
            return None                                      # it only came out as a single
        same = mb and not real and norm(tidy(mb.get("album"))) == norm(tidy(album))
        return {**(mb or {}), "album": have[1] if have else album, "album_artist": have[0] if have else artists().get(who_key(owner), owner), "year": year,
                "release_group_mbid": mb.get("release_group_mbid") if same and not have else None}      # else that was another album's
    except Exception as e:
        print(f"Real album: no folder, {type(e).__name__}", flush=True)
        return None


def disc(staged, final_path, album, real=None):
    """The disc number to write, or None to leave it. Follows the songs already in the folder, so an album isn't half with and half without."""
    try:
        if (real or {}).get("disc", 1) > 1:
            return real["disc"]
        if not real and tags(str(staged))[3]:
            return None                                      # the file says so itself
        there = [t[3] for t in map(tags, songs(os.path.dirname(str(final_path)))[:60]) if norm(t[0]) == norm(album)]
        return None if there and not any(there) else 1
    except Exception:
        return None


def cover(album, album_artist, artist, real=None):
    """(picture, its type) of the album the song is filed under, or None to let MusicGrabber look for one. Never raises."""
    try:
        url = (real or {}).get("cover")
        if not url and norm(album) not in NONE:
            owner = album_artist if album_artist and norm(album_artist) not in VARIOUS else artist
            url = next((a["cover_xl"] for a in named(album, owner)[0] if a.get("cover_xl")), None)
        data = web(url) if url else b""
        if data[:2] == b"\xff\xd8" or data[:4] == b"\x89PNG":
            print(f"Album cover: using the one from {album}", flush=True)
            return data, "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
        print(f"Album cover: no sure match for {album}", flush=True)
    except Exception as e:
        print(f"Album cover: skipped, {type(e).__name__}", flush=True)
    return None
