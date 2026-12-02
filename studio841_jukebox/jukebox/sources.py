"""
Where guests can search beyond the curated catalogue: Apple's catalogue (the iTunes Search
API: public, no key). And the Charts tab's lists: Apple's public chart feeds.

Why Apple: VirtualDJ streams Apple Music here, and its song paths are `netsearch://ap<id>`
with Apple's own track id. On 2026-11-29 Apple's lookup matched all 3 paths recorded on
2026-10-25. So a guest's pick from Apple's search names exactly one song VirtualDJ can play,
and the guest's typed words go to Apple, never to VirtualDJ.

Another service would be another class with the same search()/get(), and its own path prefix
(not known yet for any but Apple).
"""
import collections, json, re, threading, time, urllib.parse, urllib.request

APPLE_URL = "https://itunes.apple.com/search"
APPLE_PREFIX = "netsearch://ap"
MAX_QUERY = 60
MIN_QUERY = 2
RESULTS = 25
PER_MINUTE = 15          # Apple asks for about 20 calls a minute; leave room
CACHE_SECONDS = 3600
CACHE_SIZE = 300


class Busy(Exception):
    """The search can't be asked right now (rate limit or network). The page says try again."""


def clean_query(raw):
    if not isinstance(raw, str):
        return ""
    q = " ".join("".join(c if c.isprintable() else " " for c in raw).split())
    return q[:MAX_QUERY]


def _length(ms):
    secs = round(ms / 1000)
    return f"{secs // 60}:{secs % 60:02d}"


def apple_song(hit):
    """A search hit -> a song dict, or None for anything that isn't a streamable song."""
    tid = hit.get("trackId")
    if hit.get("kind") != "song" or hit.get("isStreamable") is False or not str(tid).isdigit():
        return None
    song = {"id": f"ap:{tid}", "path": f"{APPLE_PREFIX}{tid}", "artist": hit.get("artistName") or "",
            "title": hit.get("trackName") or ""}
    if hit.get("trackTimeMillis"):
        song["length"] = _length(hit["trackTimeMillis"])
    if hit.get("collectionName"):
        song["album"] = hit["collectionName"]  # for the live-version filter; not shown
    song.update(explicit=hit.get("trackExplicitness") == "explicit", source="Apple Music")
    return song


def search_terms(song):
    """What to type into VirtualDJ's own search to find this song: artist and title, without
    the bracketed extras that streaming titles carry."""
    title = re.sub(r"\s*[(\[].*?[)\]]", "", song.get("title") or "")
    return " ".join(f"{song.get('artist') or ''} {title}".split())


# --- charts (Tony, 2026-11-30: "top charts in the web interface") ---
# VirtualDJ's own chart folders never answered a song listing through the Remote (2026-11-29/30),
# so the Charts tab reads Apple's public chart feeds instead. Their ids are Apple track ids, the
# same as VirtualDJ's netsearch://ap paths (checked 2026-11-30 with Apple's lookup).
TOP_SONGS_URL = "https://rss.marketingtools.apple.com/api/v2/{cc}/music/most-played/50/songs.json"
GENRE_SONGS_URL = "https://itunes.apple.com/{cc}/rss/topsongs/limit=50/genre={gid}/json"
# option value -> (Apple's genre id, the tab's name). Ids checked against the feeds' own titles,
# 2026-11-30 ("iTunes Store: Top Songs in Dance" for 17, and so on).
APPLE_GENRES = {"dance": (17, "Dance"), "electronic": (7, "Electronic"), "pop": (14, "Pop"),
                "hip-hop": (18, "Hip-Hop"), "alternative": (20, "Alternative"), "rock": (21, "Rock"),
                "r-and-b": (15, "R&B"), "country": (6, "Country"), "latin": (12, "Latin")}
TOP_NAME = "Top 50"


def chart_song(tid, artist, title, year=None, album=None):
    tid = str(tid or "")
    if not tid.isdigit() or not isinstance(title, str) or not title:
        return None
    song = {"id": f"ap:{tid}", "path": f"{APPLE_PREFIX}{tid}", "artist": artist if isinstance(artist, str) else "",
            "title": title, "source": "Apple Music"}
    if isinstance(album, str) and album:
        song["album"] = album  # for the live-version filter; not shown
    if year and str(year)[:4].isdigit():
        song["year"] = int(str(year)[:4])
    return song


def parse_chart(data):
    """Apple's chart JSON -> songs. Two formats: the Apple Music feed (feed.results) and the
    older iTunes Store feed (feed.entry, which also does genres)."""
    d = lambda x: x if isinstance(x, dict) else {}  # a feed in a shape we don't know gives no songs
    feed = d(d(data).get("feed"))
    songs = []
    if "results" in feed:
        results = feed["results"]
        for r in (results if isinstance(results, list) else []):
            r = d(r)
            if r.get("kind") in (None, "songs"):
                songs.append(chart_song(r.get("id"), r.get("artistName"), r.get("name"), r.get("releaseDate")))
    else:
        entries = feed.get("entry") or []
        for e in (entries if isinstance(entries, list) else [entries]):
            e = d(e)
            label = lambda k: d(e.get(k)).get("label")
            tid = d(d(e.get("id")).get("attributes")).get("im:id")
            album = d(d(e.get("im:collection")).get("im:name")).get("label")
            songs.append(chart_song(tid, label("im:artist"), label("im:name"), label("im:releaseDate"), album))
    return [s for s in songs if s]


def chart_url(country, genre=None):
    cc = (country or "US").lower()
    if genre:
        return GENRE_SONGS_URL.format(cc=cc, gid=APPLE_GENRES[genre][0])
    return TOP_SONGS_URL.format(cc=cc)


def chart_name(genre=None):
    return f"Top {APPLE_GENRES[genre][1]}" if genre else TOP_NAME


def fetch_chart(country, genre=None, http=None, timeout=8):
    """One chart's songs, in chart order. Raises OSError or ValueError when Apple doesn't answer."""
    return parse_chart(json.loads((http or _fetch)(chart_url(country, genre), timeout=timeout)))


def _fetch(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": "studio841-jukebox"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(2_000_000)


class AppleSearch:
    name = "Apple Music"

    def __init__(self, country="US", http=_fetch, per_minute=PER_MINUTE):
        self.country, self.http, self.per_minute = country, http, per_minute
        self.lock = threading.Lock()
        self.cache = collections.OrderedDict()   # query -> (time, [songs])
        self.songs = {}                           # id -> song, for picks from recent results
        self.calls = collections.deque()

    def search(self, raw, now=None):
        q = clean_query(raw)
        if len(q) < MIN_QUERY:
            return []
        now = time.time() if now is None else now
        key = q.casefold()
        with self.lock:
            hit = self.cache.get(key)
            if hit and now - hit[0] < CACHE_SECONDS:
                return list(hit[1])
            while self.calls and self.calls[0] <= now - 60:
                self.calls.popleft()
            if len(self.calls) >= self.per_minute:
                raise Busy("rate limit")
            self.calls.append(now)
        url = APPLE_URL + "?" + urllib.parse.urlencode(
            {"term": key, "entity": "song", "media": "music", "country": self.country, "limit": RESULTS})
        try:
            data = json.loads(self.http(url, timeout=5))
        except (OSError, ValueError) as e:
            raise Busy(str(e)) from e
        songs = [s for s in (apple_song(h) for h in data.get("results") or []) if s]
        with self.lock:
            self.cache[key] = (now, songs)
            self.cache.move_to_end(key)
            while len(self.cache) > CACHE_SIZE:
                self.cache.popitem(last=False)
            self.songs.update({s["id"]: s for s in songs})
            if len(self.songs) > CACHE_SIZE * RESULTS:
                live = {s["id"] for _, ss in self.cache.values() for s in ss}
                self.songs = {i: s for i, s in self.songs.items() if i in live}
        return list(songs)

    def get(self, sid):
        """A song from a recent search, by id. Picks are only accepted for songs shown to someone."""
        with self.lock:
            return self.songs.get(sid)
