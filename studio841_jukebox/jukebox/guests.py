"""
Guest picks: the rules behind the request page (requestpage.py).

The request page only ever calls RequestBook: it lists the catalogue, shows the queue and
submits a pick. It never touches VirtualDJ. The service loop places pending picks on its own
thread (Jukebox.place_picks), so all VirtualDJ I/O stays in one place.

What a guest can do is deliberately narrow (basement-sound jukebox/README.md, "Limits"):
- pick a song from the curated catalogue, or any song Apple's search finds (sources.py; Tony,
  2026-11-29: any song, explicit fine, no approval), by an opaque id. What a guest types goes to
  Apple's search, never to VirtualDJ, and library paths never reach the page. A pick must be a
  song the page actually showed someone;
- under a first name (1-20 letters), asked on every pick at the kiosk. Round-robin turns and
  the per-name cap go by the name's letters alone, so "Al", "al." and "A-l" are one guest
  (review, 2026-11-29). A guest can still invent new names; the total cap and the rate limit
  bound that;
- at most `max_per_name` songs waiting per name, `max_guest_picks` guest songs waiting in all
  (the kiosk-wide cap), and RATE picks a minute across the whole page.
"""
import collections, hashlib, re, threading, time
from . import planner, sources

DEFAULT_LENGTH = 210          # seconds, for a song whose length VirtualDJ didn't give
RATE = (6, 60)                # at most 6 accepted picks in any 60 s, for the whole page
NAME = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ '\-.])*$")  # letters, with inner spaces ' - .
MAX_NAME = 20
QUEUE_SHOWN = 20

MESSAGES = {  # what the page says; the codes are the API
    "closed": "Requests are closed right now.",
    "off": "The jukebox is off right now.",
    "name": "Type a first name (letters, up to 20).",
    "song": "That song isn't on the list any more.",
    "queued": "That one's already in the queue.",
    "limit": "That name has songs waiting already. Pick again once one plays.",
    "full": "The queue is full. Try again in a few minutes.",
    "busy": "Lots of picks right now. Try again in a minute.",
    "failed": "That one couldn't be added. Try another.",
    "device": "This phone has songs waiting already. Pick again once one plays.",
}


def song_id(path):
    return hashlib.sha256(path.encode()).hexdigest()[:16]


def clean_name(raw):
    """The name as shown, or None if it isn't a plausible first name."""
    if not isinstance(raw, str) or any(c.isspace() and c != " " for c in raw):
        return None
    name = " ".join(raw.split())
    return name if 0 < len(name) <= MAX_NAME and NAME.match(name) else None


def name_key(name):
    """Letters only, case-folded: punctuation and spacing don't make a new guest."""
    return "".join(c for c in name if c.isalnum()).casefold()


song_key = planner.song_key


def length_seconds(song):
    """VirtualDJ's `length`: '03:21' in Network Control (2026-10-25). The folder XML's form isn't
    checked, so this also takes h:mm:ss and plain seconds, and falls back to DEFAULT_LENGTH."""
    raw = (song or {}).get("length") or ""
    try:
        parts = [float(p) for p in raw.split(":")]
    except ValueError:
        return DEFAULT_LENGTH
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return int(secs) if 0 < secs < 4 * 3600 else DEFAULT_LENGTH


def now_position(automix, decks):
    """How far (0-1) the song at the top of Automix has played, from the deck holding it."""
    if not automix:
        return None
    path = automix[0].get("path")
    for d in (decks or {}).values():
        if d.get("loaded") and d.get("path") == path and d.get("pos") is not None:
            return d["pos"]
    return None


def wait_seconds(automix, index, now_pos):
    """Roughly how long until automix[index] starts: what's left of the song playing plus every
    song ahead of it. Automix's crossfades make it a little shorter."""
    left = length_seconds(automix[0]) * (1 - now_pos if now_pos is not None else 0.5)
    return int(left + sum(length_seconds(s) for s in automix[1:index]))


class Pick:
    def __init__(self, song, name, at, device=None):
        self.song, self.name, self.key, self.at, self.device = song, name, name_key(name), at, device
        self.done = threading.Event()
        self.result = None


class RequestBook:
    def __init__(self, max_per_name=2, max_guest_picks=10, rate=RATE, on_submit=lambda: None, source=None,
                 hide=planner.hidden, max_per_phone=2):
        self.max_per_name, self.max_guest_picks, self.rate = max_per_name, max_guest_picks, rate
        self.on_submit, self.source = on_submit, source  # source: sources.AppleSearch, or None
        self.hide = hide  # song -> True for versions never offered (live; quick mixes unless allowed)
        self.max_per_phone = max_per_phone  # songs waiting per phone (the kiosk has no such cap)
        self.lock = threading.Lock()
        self.open = False
        self.songs = {}                  # id -> song
        self.automix, self.decks = [], {}
        self.connected, self.automix_on = False, None
        self.pending = []                # Picks not yet in Automix, oldest first
        self.picked = {}                 # path -> (name key, name shown), for picks in Automix
        self.accepted = collections.deque()
        self.suggested = collections.OrderedDict()  # id -> song: "Goes well with what's playing"
        self.known = collections.OrderedDict()      # id -> song: every recent suggestion, so a tap on an old card still works
        self.charts = collections.OrderedDict()     # chart name -> OrderedDict(id -> song)

    # --- from the service loop and HA ---
    def set_open(self, on):
        with self.lock:
            self.open = bool(on)

    def set_catalogue(self, catalogue):
        with self.lock:
            self.songs = {song_id(s["path"]): s for s in catalogue if s.get("path")}

    def update(self, automix, decks, connected, automix_on):
        """Every tick. Forgets picks that have played; fails pending ones if the jukebox went off."""
        with self.lock:
            self.automix, self.decks = list(automix), dict(decks or {})
            self.connected, self.automix_on = connected, automix_on
            paths = {s.get("path") for s in self.automix}
            self.picked = {p: v for p, v in self.picked.items() if p in paths}
            gone = [] if connected else self.pending
            if gone:
                self.pending = []
        for pick in gone:
            self._finish(pick, {"ok": False, "error": "off"})

    def set_suggestions(self, songs):
        with self.lock:
            self.suggested = collections.OrderedDict((song_id(s["path"]), s) for s in songs if s.get("path"))
            self.known.update(self.suggested)
            while len(self.known) > 300:
                self.known.popitem(last=False)

    def set_charts(self, charts):
        with self.lock:
            self.charts = collections.OrderedDict(
                (name, collections.OrderedDict((song_id(s["path"]), s) for s in songs if s.get("path")))
                for name, songs in charts.items())
            for songs in self.charts.values():
                self.known.update(songs)
            while len(self.known) > 1000:
                self.known.popitem(last=False)

    def charts_view(self):
        with self.lock:
            return [{"name": name, "songs": [{"id": i, "artist": s.get("artist") or "", "title": s.get("title") or "",
                                              "queued": self._queued(s)} for i, s in songs.items()]}
                    for name, songs in self.charts.items() if songs]

    def suggestions_view(self):
        with self.lock:
            return [{"id": i, "artist": s.get("artist") or "", "title": s.get("title") or "",
                     "queued": self._queued(s)} for i, s in self.suggested.items()]

    def take(self):
        """Pending picks, oldest first. They stay pending until placed() or failed()."""
        with self.lock:
            return list(self.pending)

    def placed(self, pick, automix, decks):
        with self.lock:
            self.automix = list(automix)
            if pick in self.pending:
                self.pending.remove(pick)
            path = pick.song["path"]
            self.picked[path] = (pick.key, pick.name, pick.device)
            index = next((i for i, s in enumerate(self.automix) if s.get("path") == path), None)
            pos = now_position(self.automix, decks)
        result = {"ok": True, "position": index, "wait": wait_seconds(self.automix, index, pos) if index else 0}
        self._finish(pick, result)

    def failed(self, pick, code):
        with self.lock:
            if pick in self.pending:
                self.pending.remove(pick)
        self._finish(pick, {"ok": False, "error": code})

    def guest_of(self):
        """path -> name key, for planner.insert_position."""
        with self.lock:
            return {p: v[0] for p, v in self.picked.items()}

    def names(self):
        """path -> the name shown, for the admin status page and HA."""
        with self.lock:
            return {p: v[1] for p, v in self.picked.items()}

    @staticmethod
    def _finish(pick, result):
        pick.result = result
        pick.done.set()

    # --- from the request page ---
    def _closed(self):
        if not self.open:
            return "closed"
        if not (self.connected and self.automix_on):
            return "off"
        return None

    def submit(self, sid, raw_name, now=None, device=None):
        """(Pick, None), or (None, error code)."""
        now = time.time() if now is None else now
        with self.lock:
            err = self._closed()
            if err:
                return None, err
            name = clean_name(raw_name)
            if name is None:
                return None, "name"
            song = self._find(sid)
            if song is None:
                return None, "song"
            if self._queued(song):
                return None, "queued"
            waiting = [p.key for p in self.pending]
            waiting += [self.picked[s["path"]][0] for s in self.automix[1:] if s.get("path") in self.picked]
            if waiting.count(name_key(name)) >= self.max_per_name:
                return None, "limit"
            if len(waiting) >= self.max_guest_picks:
                return None, "full"
            if device is not None:  # a phone: its own cap, so one phone can't take every slot by inventing names
                mine = [p for p in self.pending if p.device == device]
                mine += [s for s in self.automix[1:] if self.picked.get(s.get("path"), (None, None, None))[2] == device]
                if len(mine) >= self.max_per_phone:
                    return None, "device"
            limit, window = self.rate
            while self.accepted and self.accepted[0] <= now - window:
                self.accepted.popleft()
            if len(self.accepted) >= limit:
                return None, "busy"
            self.accepted.append(now)
            pick = Pick(song, name, now, device)
            self.pending.append(pick)
        self.on_submit()
        return pick, None

    def _find(self, sid):
        if not isinstance(sid, str):
            return None
        if sid in self.songs:
            return self.songs[sid]
        if sid in self.known:
            return self.known[sid]
        if self.source and sid.startswith("ap:"):
            return self.source.get(sid)
        return None

    def _queued(self, song):
        """In Automix or pending, by path or as the same artist and title. Call under the lock."""
        queued = self.automix + [p.song for p in self.pending]
        return (song["path"] in {s.get("path") for s in queued}
                or song_key(song) in {song_key(s) for s in queued})

    def search(self, q):
        """Any song, from the open source. A result that is also in the catalogue goes by the
        catalogue's id, so the pick keeps VirtualDJ's own entry (tempo and key)."""
        if not self.source:
            return {"results": [], "off": True}
        try:
            found = self.source.search(q)
        except sources.Busy:
            return {"results": [], "busy": True}
        with self.lock:
            mine = {s["path"]: i for i, s in self.songs.items()}
            mine.update({song_key(s): i for i, s in self.songs.items()})
            return {"results": [{"id": mine.get(s["path"]) or mine.get(song_key(s)) or s["id"], "artist": s["artist"], "title": s["title"],
                                 "explicit": bool(s.get("explicit")), "queued": self._queued(s)}
                                for s in found if not self.hide(s)]}

    def songs_view(self):
        with self.lock:
            view = [{"id": i, "artist": s.get("artist") or "", "title": s.get("title") or "",
                     "queued": self._queued(s)} for i, s in self.songs.items() if not self.hide(s)]
        return sorted(view, key=lambda s: (s["artist"].casefold(), s["title"].casefold()))

    def state(self):
        """Now playing and the queue, with who picked what. No paths."""
        with self.lock:
            reason = self._closed()
            automix, picked = list(self.automix), dict(self.picked)
            pos = now_position(automix, self.decks)
            pending, connected, playing = len(self.pending), self.connected, bool(self.automix_on)

        def entry(s):
            return {"artist": s.get("artist") or "", "title": s.get("title") or "",
                    "name": picked.get(s.get("path"), (None, None, None))[1]}
        # The top of the list is only playing while Automix runs: with it off, the page showed
        # "Playing now: Kim Wilde" in silence (2026-11-29)
        now = entry(automix[0]) if automix and connected and playing else None
        queue = [dict(entry(s), wait=wait_seconds(automix, i, pos))
                 for i, s in enumerate(automix[:QUEUE_SHOWN + 1]) if i > 0] if connected else []
        return {"open": reason is None, "reason": reason, "now": now, "queue": queue, "pending": pending,
                "max_per_name": self.max_per_name, "search": self.source is not None}
