"""
Studio 841 Jukebox - the service.

Holds the connection to VirtualDJ (posing as a VirtualDJ Remote), keeps now playing, the
Automix list and the curated catalogue current, and serves a status page through HA ingress.
With `autopilot` on, it keeps a runway of fallback songs queued, each chosen to flow from the
one before. With an MQTT login, it shows up in HA as a device (jukebox/mqtt.py). With
`requests` on, guests pick songs on the request page (jukebox/requestpage.py, its own port),
and this loop places their picks (jukebox/guests.py holds the rules).

Options come from /data/options.json (the HA app) or --options FILE.
"""
import collections, json, logging, os, re, signal, sys, threading, time
import socketserver
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from . import __version__, flow, guests, logostore, planner, sources
from .vdjremote import VdjRemote, ZeroconfAdvertiser, DnsSdAdvertiser

log = logging.getLogger("jukebox")

DEFAULTS = {"remote_name": "Studio 841 Jukebox", "remote_port": 4250, "status_port": 8841,  # = ingress_port; 8099 is taken on the Pi
            "catalogue": "mylists:/party.subfolders", "autopilot": False, "runway": 6,
            # Genres (vibes): each names a catalogue playlist and, optionally, an Apple chart (#26).
            # None set: the catalogue option alone, as before 0.9.0
            "genres": [], "genre": "",
            "history_hours": 3, "log_level": "info",
            # The request page: its own port on the host, open to these networks only
            "requests": False, "request_port": 8842, "request_networks": "172.16.0.0/24",
            "max_per_name": 2, "max_guest_picks": 10,
            # Party guests' phones (the guest Wi-Fi, VLAN 1922; homelab jukebox/APPLY.md 2): a cap per
            # phone, and the /qr card (only for the house LAN: it prints the portal password)
            "phone_networks": "192.168.22.0/24", "max_per_phone": 2,
            "guest_wifi_ssid": "", "portal_password": "", "request_url": "",
            # Guests may search any song (Apple's catalogue), not only the catalogue playlist
            "open_search": True, "search_country": "US",
            "autopilot_artists": True, "quick_mixes": False, "artist_gap": 10,
            # Mosquitto publishes 1883 on the host, and the app shares the host's network
            "mqtt_host": "127.0.0.1", "mqtt_port": 1883}

# Through the Remote, get_title answers a yes/no and get_time answers nothing (2026-10-25).
DECK_QUERIES = {"loaded": "loaded", "artist": "get_artist", "title": "get_title_before_remix",
                "path": "get_filepath", "audible": "is_audible", "pos": "song_pos", "bpm": "get_bpm"}
# Not per deck. The real Remote registers "automix" to light its Automix button.
GLOBAL_QUERIES = {"automix_on": "automix"}

INGRESS_PEERS = {"172.30.32.2", "127.0.0.1"}  # HA's ingress proxy; localhost for development

# Wider autopilot (Tony, 2026-11-29: "let autopilot pick"): besides the catalogue, other songs
# by its artists and by guests' artists, from VirtualDJ's own search. One artist per search, at
# most every WIDER_EVERY seconds (a search holds the loop for up to 6 s), each artist again after
# WIDER_STALE; a search that fails is tried again after WIDER_RETRY.
WIDER_EVERY, WIDER_STALE, WIDER_RETRY, WIDER_PER_ARTIST = 30, 6 * 3600, 600, 40
# The request page's suggestions: this many, at most SUGGEST_PER_ARTIST by one artist, worked
# out again when the song playing changes (or after SUGGEST_STALE seconds)
SUGGEST_COUNT, SUGGEST_PER_ARTIST, SUGGEST_STALE = 12, 2, 300
# The request page's Charts tab: Apple's chart feeds (0.9.0; VirtualDJ's own chart folders never
# answered through the Remote). One fetch per CHARTS_EVERY seconds, each chart again after
# CHARTS_STALE, at most CHARTS_MAX songs per chart
CHARTS_EVERY, CHARTS_STALE, CHARTS_MAX = 30, 2 * 3600, 40
# The catalogue playlist is read again this often; sooner when it came back empty (a genre's
# playlist that doesn't exist yet), but not every tick
CATALOGUE_EVERY, CATALOGUE_RETRY = 300, 60

# After a start, autopilot waits this long for the artist searches before it repeats a song,
# as long as 2 or more songs are still queued (0.6.1 repeated one at once, 2026-11-29)
WIDER_GRACE = 180
# Artists searched for the wider pool: the catalogue's, guests', then LiveFeedback/GeniusDJ's, at most
MAX_ARTISTS = 30

# LiveFeedback fills a few seconds after a song starts playing (VirtualDJ manual): read it then
LIVEFEEDBACK_DELAY = 15
# Song changes in a row where LiveFeedback and GeniusDJ give nothing playable before For you stops
# reading them until the app restarts. Each read holds the loop up to ~15 s, and on 2026-11-30 they
# gave the same 50 unplayable songs at every song change, all evening.
GENIUS_GIVE_UP = 3
# Folder-request flags the probe tries for the root's subfolders (folder() sends 1: songs)
PROBE_FLAGS = (0, 2, 3)

# Ticks in a row that may fail before the connection is dropped so VirtualDJ dials again.
# 0.1.0 went back to waiting after one failure while VirtualDJ still held the old connection,
# and sat there an hour (2026-10-26). At 5, a stall took ~40 s to clear; VirtualDJ dials back in
# about 3 s, so 3 (~25 s) costs nothing.
MAX_FAILURES = 3


def parse_genres(opts):
    """The genres option -> [{name, catalogue, chart}], skipping incomplete or repeated entries."""
    out, seen = [], set()
    for g in opts.get("genres") or []:
        g = g if isinstance(g, dict) else {}
        name, cat = str(g.get("name") or "").strip(), str(g.get("catalogue") or "").strip()
        chart = str(g.get("chart") or "").strip().lower() or None
        if not name or not cat or name.casefold() in seen:
            log.warning("genres: skipping %r (it needs a name of its own and a catalogue)", g.get("name"))
            continue
        if chart and chart not in sources.APPLE_GENRES:
            log.warning("genres: %s's chart %r isn't one of %s", name, chart, ", ".join(sources.APPLE_GENRES))
            chart = None
        seen.add(name.casefold())
        out.append({"name": name, "catalogue": cat, "chart": chart})
    return out


class Jukebox:
    def __init__(self, opts, advertiser, vdj=None):
        self.opts = opts
        self.genres = parse_genres(opts)
        wanted = str(opts.get("genre") or "").strip().casefold()
        start = next((g for g in self.genres if g["name"].casefold() == wanted), self.genres[0] if self.genres else None)
        self.genre = start["name"] if start else None
        if start:
            opts["catalogue"] = start["catalogue"]
        self.vdj = vdj or VdjRemote(opts["remote_name"], opts["remote_port"], advertiser)
        self.lock = threading.Lock()
        self.status = {"connected": False, "decks": {}, "automix": [], "automix_count": 0,
                       "automix_on": None, "catalogue": 0, "autopilot": opts["autopilot"],
                       "requests": opts["requests"], "picked_by": {},
                       "ran_out": None,  # autopilot had nothing new: "repeating" or "empty"
                       "skipped": 0,     # unplayed Automix entries above the song playing: stranded (see ahead())
                       "played_above": 0,  # played entries above it (VirtualDJ kept them in the list)
                       "stranded": None,  # what kind of songs are stranded: {kinds, first}
                       "pool": 0,        # songs autopilot can choose from: catalogue + wider
                       "folders": None,  # VirtualDJ's root folders and GeniusDJ, from probe_folders()
                       "genius": None,  # For you's last LiveFeedback/GeniusDJ read, summed up (genius())
                       "last_error": None, "updated": None, "mqtt_acl": None,
                       # the guest pages, linked from this page (Tony, 2026-11-30)
                       "request_port": opts["request_port"], "request_url": opts["request_url"],
                       "genre": self.genre, "genres": [g["name"] for g in self.genres]}
        self.catalogue, self.catalogue_at = [], 0
        self.played = {}  # path -> time last seen on a deck
        self.decks = {}   # the latest deck readings
        self.wider, self.wider_at = {}, 0  # artist key -> (time searched, [songs]); last search time
        self.guest_artists = {}            # artist key -> name, from guest picks
        self.suggest_for, self.suggest_at = None, 0  # the song playing when suggestions were last worked out
        self.probed = False                # the read-only folder probe runs once per run
        self.started = time.time()
        self.charts, self.charts_at = {}, 0  # chart name -> (time read, [songs]); last read time
        self.fetch_chart = sources.fetch_chart  # Apple's chart feeds (a stand-in in the tests)
        self.genius_for, self.genius_last, self.genius_due = None, None, None
        self.genius_misses, self.genius_same, self.genius_since = 0, 0, None  # see genius()
        self.genius_songs = []  # LiveFeedback's or GeniusDJ's playable suggestions for the song playing
        self.genius_artists = {}  # artist key -> name, from those suggestions: searched for the wider pool too
        self.history = collections.deque(maxlen=60)  # songs that played, in order (they leave the list)
        self.last_playing = None  # the song playing at the last GeniusDJ read, and what it held
        self.logo = logostore.Logo(opts.get("data_dir") or "/data")  # for the guest pages; uploaded on this page
        self.status["logo"] = bool(self.logo.get())
        self.mqtt = None      # MqttBridge, when there is an MQTT login
        self.wake = threading.Event()  # a guest picked: tick now, not in 3 s
        self.clear_asked = False        # HA's "Clear skipped songs" button was pressed
        source = sources.AppleSearch(opts["search_country"]) if opts["open_search"] else None
        self.book = guests.RequestBook(opts["max_per_name"], opts["max_guest_picks"], on_submit=self.wake.set,
                                       source=source, hide=self.hidden, max_per_phone=opts["max_per_phone"])
        self.book.set_open(opts["requests"])

    def changed(self):
        if self.mqtt:
            self.mqtt.publish(self.snapshot())

    def set_autopilot(self, on):
        """From HA's Autopilot switch. Lasts until the app restarts; the option sets the start value."""
        log.info("autopilot %s (from HA)", "on" if on else "off")
        with self.lock:
            self.opts["autopilot"] = self.status["autopilot"] = on
        if not on:
            self.set_ran_out(None)
        self.changed()

    def current_genre(self):
        return next((g for g in self.genres if g["name"] == self.genre), None)

    def set_genre(self, name):
        """From HA's Genre select or the status page (Tony, 2026-11-30: "80s or tech-house"). Lasts
        until the app restarts; the genre option sets the start value. Songs already queued stay:
        what autopilot adds next, the artist searches, For you and Charts follow the new genre.
        Guests can still search for any song. False if `name` isn't one of the genres."""
        g = next((g for g in self.genres if g["name"].casefold() == str(name or "").strip().casefold()), None)
        if g is None:
            log.info("genre %r isn't one of the genres option's names", name)
            return False
        with self.lock:
            if g["name"] == self.genre:
                return True
            self.genre = self.status["genre"] = g["name"]
            self.opts["catalogue"] = g["catalogue"]
            self.catalogue_at = 0               # the loop reads the new playlist on its next tick
            self.charts_at = 0                  # and the genre's chart soon after
            self.guest_artists, self.genius_artists = {}, {}  # the last genre's guests' artists
            self.genius_songs = []              # and LiveFeedback's songs for it
            self.suggest_for = None
        log.info("genre: %s (catalogue %s, chart %s)", g["name"], g["catalogue"], g["chart"] or "none")
        self.changed()
        self.wake.set()
        return True

    def hidden(self, song):
        """Live versions never; DJ-pool quick mixes only with the quick_mixes option on."""
        return planner.hidden(song, self.opts["quick_mixes"])

    def set_requests(self, on):
        """From HA's Requests switch. Lasts until the app restarts; the option sets the start value."""
        log.info("requests %s (from HA)", "open" if on else "closed")
        self.book.set_open(on)
        with self.lock:
            self.opts["requests"] = self.status["requests"] = on
        self.changed()

    def request_clear(self):
        """From HA's "Clear skipped songs" button; the loop does it (VirtualDJ I/O stays there)."""
        log.info("clear skipped songs (from HA)")
        self.clear_asked = True
        self.wake.set()

    def clear_skipped(self, automix):
        """Take the unplayed songs above the one playing out of the Automix list, bottom up so the
        positions above don't shift. Only when asked, and only with a song audibly playing."""
        if not self.clear_asked:
            return automix
        self.clear_asked = False
        ahead, offset, cur = planner.where(automix, self.decks)
        if not any(d.get("audible") for d in self.decks.values()) or cur <= 0:
            log.info("clear skipped songs: nothing to clear (no song playing part-way down the list)")
            return automix
        since = time.time() - self.opts["history_hours"] * 3600
        targets = [(i, s) for i, s in enumerate(automix[:cur]) if float(s.get("lastplay") or 0) < since]
        removed = 0
        for i, s in reversed(targets):
            try:
                automix = self.vdj.remove_from_automix(s, i)
                removed += 1
            except Exception as e:
                self.error(f"clearing {s.get('artist')} - {s.get('title')}", e)
                break
        log.info("clear skipped songs: took %d of %d out of the Automix list", removed, len(targets))
        return automix

    def set_ran_out(self, value, short=0):
        with self.lock:
            before, self.status["ran_out"] = self.status["ran_out"], value
        if value == before:
            return
        if value == "repeating":
            log.warning("autopilot: every song in the catalogue played within %d h; repeating the "
                        "ones played longest ago", self.opts["history_hours"])
        elif value == "empty":
            # The runway is often full when this is first seen (worked out every tick since 0.4.0):
            # "(runway short by 0)" read like a fault (2026-11-29)
            log.warning("autopilot: every catalogue song is queued already; nothing left to add%s",
                        f" (runway short by {short})" if short else "")
        else:
            log.info("autopilot: new songs to add again")
        self.changed()

    def set_acl(self, result):
        with self.lock:
            self.status["mqtt_acl"] = result

    # --- VirtualDJ side ---
    def run(self):
        while True:
            try:
                log.info("waiting for VirtualDJ to connect as %r", self.opts["remote_name"])
                self.vdj.accept()
                ids = {(d, k): self.vdj.watch(f"deck {d} {q}") for d in (1, 2) for k, q in DECK_QUERIES.items()}
                ids.update({k: self.vdj.watch(q) for k, q in GLOBAL_QUERIES.items()})
            except Exception as e:
                self.error("connecting", e)
                time.sleep(5)
                continue
            failures = 0
            while self.vdj.connected:
                try:
                    self.tick(ids)
                    failures = 0
                except Exception as e:  # one slow answer is not a lost connection
                    failures += 1
                    self.error(f"tick ({failures} in a row)", e)
                    if failures >= MAX_FAILURES:
                        self.vdj.drop()
                self.pause(3)
            self.book.update([], {}, connected=False, automix_on=None)
            with self.lock:
                self.status["connected"] = False
            self.changed()

    def pause(self, seconds):
        """Wait between ticks, but tick at once when a guest picks."""
        for _ in range(int(seconds * 10)):
            if self.wake.is_set():
                break
            time.sleep(0.1)
        self.wake.clear()

    def error(self, where, e):
        log.warning("%s: %s", where, e, exc_info=not isinstance(e, (TimeoutError, ConnectionError)))
        with self.lock:
            self.status["last_error"] = f"{time.strftime('%H:%M:%S')} {where}: {e}"

    def tick(self, ids):
        decks = {d: {k: self.vdj.values.get(ids[(d, k)]) for k in DECK_QUERIES} for d in (1, 2)}
        now = time.time()
        for d in decks.values():
            if d["loaded"] and d["path"]:
                self.played[d["path"]] = now
        if now - self.catalogue_at > (CATALOGUE_EVERY if self.catalogue else CATALOGUE_RETRY):
            path = self.opts["catalogue"]
            songs = self.vdj.folder(path)
            if self.opts["catalogue"] != path:  # the genre changed while VirtualDJ answered: read again
                self.catalogue_at = 0
            else:
                self.catalogue, self.catalogue_at = songs, now
                if not songs:
                    log.warning("the catalogue playlist %s is empty or missing; trying again in a minute", path)
                self.book.set_catalogue(songs)
        self.decks = decks
        automix = self.clear_skipped(self.vdj.automix())
        automix_on = self.vdj.values.get(ids.get("automix_on"))
        log.debug("tick: catalogue %d, automix %d", len(self.catalogue), len(automix))
        self.note_playing(self.ahead(automix))
        self.book.update(self.ahead(automix), decks, connected=True, automix_on=automix_on)
        automix = self.place_picks(automix, decks, now)
        ahead = self.ahead(automix)
        with self.lock:
            self.status.update(connected=True, decks=decks, automix=ahead[:12], automix_count=len(ahead),
                               automix_on=automix_on, picked_by=self.book.names(),
                               catalogue=len(self.catalogue), updated=time.strftime("%H:%M:%S"))
        self.changed()
        if self.opts["autopilot"]:
            self.top_up(automix, now)
        searched = False
        if self.opts["autopilot"] or self.opts["requests"]:
            searched = self.refresh_wider(now)
        if self.opts["requests"] and not searched:  # one slow read per tick at most
            self.refresh_charts(now)
        self.probe_folders()
        self.genius(automix, now)
        if self.opts["requests"]:
            self.suggest(automix, now)

    def genius(self, automix, now):
        """For you's first source, read LIVEFEEDBACK_DELAY s after each song starts. Read-only:
        - LiveFeedback (inside GeniusDJ): VirtualDJ fills it by itself for the song playing on the
          master deck, from what other DJs played next. (Tony pointed at it, 2026-11-29.)
        - If it gives nothing playable: GeniusDJ as it is. 0.6.3 found GeniusDJ doesn't follow the
          song by itself, and 0.7 found that dropping the song onto it through the Remote doesn't
          seed it either, so 0.8.2 stopped trying (the genius_seed option is retired).
        After GENIUS_GIVE_UP song changes in a row with nothing playable, it stops until restart."""
        if self.genius_misses >= GENIUS_GIVE_UP:
            return
        folders = self.status.get("folders") or {}
        genius = (folders.get("genius") or {}).get("path")
        lf = (folders.get("livefeedback") or {}).get("path")
        ahead = planner.where(automix, self.decks)[0]
        playing = ahead[0] if ahead else None
        path = (playing or {}).get("path")
        if not (genius or lf) or not path:
            return
        if path != self.genius_for:  # a new song: give LiveFeedback time to fill
            self.genius_for, self.genius_due = path, now + LIVEFEEDBACK_DELAY
            return
        if self.genius_due is None or now < self.genius_due:
            return
        self.genius_due = None  # once per song
        held, source = [], None
        usable = lambda ss: [s for s in ss if self.playable(s) and not self.hidden(s) and s.get("path") != path]
        try:
            if lf:
                held, source = self.vdj.folder(lf, timeout=6, settle=1.0), "LiveFeedback"
            if not usable(held) and genius:
                # GeniusDJ asks online sources, so its answer can come in waves: wait for it to settle
                held, source = self.vdj.folder(genius, timeout=8, settle=1.5), "GeniusDJ"
        except Exception as e:
            log.info("%s at a song change didn't finish: %s", source or "LiveFeedback", e)
            held = []
        self.genius_songs = usable(held)
        self.note_genius_artists()
        paths = tuple(s.get("path") for s in held)
        if paths != self.genius_last or not self.genius_same:
            self.genius_same, self.genius_since = 0, time.strftime("%H:%M")
        self.genius_last, self.genius_same = paths, self.genius_same + 1
        self.genius_misses = 0 if self.genius_songs else self.genius_misses + 1
        stopped = self.genius_misses >= GENIUS_GIVE_UP
        with self.lock:
            self.status["genius"] = {"source": source or "LiveFeedback", "songs": len(held),
                                     "playable": len(self.genius_songs), "same": self.genius_same,
                                     "since": self.genius_since, "misses": self.genius_misses, "stopped": stopped}
        kinds = collections.Counter(self.kind(s.get("path")) for s in held)
        log.info("%s for %s - %s: %d songs (%s), %d playable%s", source or "LiveFeedback", playing.get("artist"),
                 playing.get("title"), len(held), ", ".join(f"{k} {v}" for k, v in kinds.most_common()) or "-",
                 len(self.genius_songs), f", the same list {self.genius_same} times" if self.genius_same > 1 else "")
        if stopped:
            log.info("For you: LiveFeedback and GeniusDJ had nothing playable at %d song changes in a row; "
                     "not reading them again until the app restarts", self.genius_misses)

    def probe_folders(self):
        """Read-only, once per run: VirtualDJ's root folders, and how many songs a GeniusDJ folder
        holds. Step one toward GeniusDJ suggestions: find its folder through the Remote."""
        if self.probed:
            return
        self.probed, info = True, {"tries": []}
        try:
            root = []
            for flag in PROBE_FLAGS:  # which flag asks for subfolders isn't known yet
                try:
                    root, tag = self.vdj.children("", flag=flag)
                except TimeoutError as e:
                    tag = f"no answer ({e})"
                info["tries"].append([flag, len(root), tag])
                log.info("VirtualDJ root, flag %d: %d children; reply %s", flag, len(root), tag)
                if root:
                    info["flag"] = flag
                    break
            info["root"] = [[c.get("name"), c.get("path")] for c in root]
            genius = next((c for c in root if "genius" in f"{c.get('name')}{c.get('path')}".lower()), None)
            note = "no GeniusDJ folder at the root"
            if genius:
                subs, _ = self.vdj.children(genius["path"], flag=info["flag"])
                self.note_livefeedback(info, subs)
                held = self.vdj.folder(genius["path"], timeout=3, settle=0.5)
                info["genius"] = {"path": genius["path"], "songs": len(held), "subfolders": len(subs)}
                note = f"GeniusDJ at {genius['path']!r} holds {len(held)} songs and {len(subs)} subfolders"
            log.info("VirtualDJ folders: %s; %s", ", ".join(f"{n} ({p})" for n, p in info["root"]) or "none listed", note)
            # one level into the folders GeniusDJ may live in now ("Ideas", 2026-11-29)
            for c in root:
                if not any(w in (c.get("name") or "").lower() for w in ("idea", "online", "genius")) or c is genius:
                    continue
                try:
                    subs, _ = self.vdj.children(c["path"], flag=info.get("flag", 0))
                except Exception as e:
                    info.setdefault("inside", {})[c["path"]] = f"error: {e}"
                    continue
                info.setdefault("inside", {})[c["path"]] = [[x.get("name"), x.get("path")] for x in subs]
                log.info("VirtualDJ folders in %s: %s", c.get("name"),
                         ", ".join(f"{x.get('name')} ({x.get('path')})" for x in subs) or "none listed")
                ch = next((x for x in subs if "chart" in (x.get("name") or "").lower()), None)
                if ch and "charts" not in info:  # for a Charts tab on the request page (Tony, 2026-11-29)
                    try:
                        csubs, _ = self.vdj.children(ch["path"], flag=info.get("flag", 0))
                        info["charts"] = {"path": ch["path"], "lists": [[x.get("name"), x.get("path")] for x in csubs]}
                        log.info("VirtualDJ charts: %s", ", ".join(f"{x.get('name')} ({x.get('path')})" for x in csubs) or "none listed")
                    except Exception as e:
                        info["charts"] = {"path": ch["path"], "error": str(e)}
                g = next((x for x in subs if "genius" in f"{x.get('name')}{x.get('path')}".lower()), None)
                if g and "genius" not in info:
                    held = self.vdj.folder(g["path"], timeout=3, settle=0.5)
                    gsubs, _ = self.vdj.children(g["path"], flag=info.get("flag", 0))
                    info["genius"] = {"path": g["path"], "songs": len(held), "subfolders": len(gsubs)}
                    log.info("GeniusDJ is %r in %s, holding %d songs; inside: %s", g["path"], c.get("name"), len(held),
                             ", ".join(f"{x.get('name')} ({x.get('path')})" for x in gsubs) or "nothing")
                    self.note_livefeedback(info, gsubs)
        except Exception as e:
            info["error"] = str(e)
            log.info("VirtualDJ folder probe didn't finish: %s", e)
        with self.lock:
            self.status["folders"] = info

    @staticmethod
    def note_livefeedback(info, subs):
        lf = next((x for x in subs if "live" in f"{x.get('name')}{x.get('path')}".lower()), None)
        if lf:
            info["livefeedback"] = {"path": lf["path"]}

    def suggest(self, automix, now):
        """The request page's "Goes well with what's playing": wider songs (the catalogue has its
        own list) that flow best from the song playing, at most SUGGEST_PER_ARTIST per artist."""
        ahead = planner.where(automix, self.decks)[0]
        playing = ahead[0] if ahead else None
        # again when the song changes or the pool grows (after a restart the artist searches arrive
        # one every 30 s; 0.6.0 kept its first 2 suggestions for 5 minutes)
        key = ((playing or {}).get("path"), len(self.pool()), tuple(s["path"] for s in self.genius_songs))
        if key == self.suggest_for and now - self.suggest_at < SUGGEST_STALE and self.book.suggested:
            return
        self.suggest_for, self.suggest_at = key, now
        _, fresh, _, exclude, keys = self.candidates(automix, now)
        cat = {s["path"] for s in self.catalogue}
        # GeniusDJ's suggestions first (what DJs play with this song), in its order; then the
        # wider pool by flow
        genius = [s for s in self.genius_songs if s["path"] not in exclude and planner.song_key(s) not in keys]
        ranked = genius + sorted((s for s in fresh if s["path"] not in cat),
                                 key=lambda s: flow.score(playing, s) if playing else 0.5, reverse=True)
        out, per, seen = [], {}, set()
        for s in ranked:
            a, k = planner.main_artist(s.get("artist")).casefold(), planner.song_key(s)
            if per.get(a, 0) < SUGGEST_PER_ARTIST and k not in seen:  # one card per song, not per version
                per[a] = per.get(a, 0) + 1
                seen.add(k)
                out.append(s)
            if len(out) == SUGGEST_COUNT:
                break
        self.book.set_suggestions(out)

    def candidates(self, automix, now):
        """(pool, fresh, queued, exclude, keys): what autopilot and the suggestions may choose from.
        fresh = pool minus what's queued, on a deck, pending, played lately, or another version of those."""
        # only songs VirtualDJ can play (no live versions; quick mixes by option). At 19:14 on
        # 2026-11-29, 23 of the 28 songs Automix had skipped were netsearch://va entries from the
        # artist searches: Automix passes over what it can't stream, and they pile up above.
        pool = [s for s in self.pool() if self.playable(s) and not self.hidden(s)]
        pending = [p.song for p in self.book.take()]
        queued = ({s.get("path") for s in automix} | {s["path"] for s in pending}
                  | {d.get("path") for d in self.decks.values() if d.get("loaded")})
        recent = planner.recently_played(pool, self.played, now, self.opts["history_hours"])
        exclude = recent | queued
        by_path = {s["path"]: s for s in pool}
        keys = ({planner.song_key(s) for s in automix + pending}
                | {planner.song_key(by_path[p]) for p in recent if p in by_path})
        fresh = [s for s in pool if s["path"] not in exclude and planner.song_key(s) not in keys]
        return pool, fresh, queued, exclude, keys

    # --- wider autopilot ---
    def artists(self):
        """artist key -> name to search: the catalogue's lead artists, then guests', then the artists
        LiveFeedback/GeniusDJ suggested (more artists means less of each), MAX_ARTISTS in all."""
        out = {}
        names = ([planner.main_artist(s.get("artist")) for s in self.catalogue] + list(self.guest_artists.values())
                 + list(self.genius_artists.values()))
        for name in names:
            if name and len(out) < MAX_ARTISTS:
                out.setdefault("".join(c for c in name.casefold() if c.isalnum()), name)
        return out

    def note_genius_artists(self):
        for s in self.genius_songs:
            lead = planner.main_artist(s.get("artist"))
            if lead:
                self.genius_artists.setdefault("".join(c for c in lead.casefold() if c.isalnum()), lead)

    def note_playing(self, ahead):
        """Remember each song that plays: with remove-played on it leaves the list, and artist
        spacing still has to count it."""
        playing = ahead[0] if ahead else None
        path = (playing or {}).get("path")
        if path and path != self.last_playing:
            self.last_playing = path
            self.history.append({"artist": playing.get("artist"), "title": playing.get("title")})

    def refresh_wider(self, now):
        """One artist search when one is due. True if it asked VirtualDJ."""
        if not self.opts["autopilot_artists"] or now - self.wider_at < WIDER_EVERY:
            return False
        due = [(k, a) for k, a in self.artists().items() if now - self.wider.get(k, (-WIDER_STALE, []))[0] >= WIDER_STALE]
        if not due:
            return False
        key, artist = due[0]
        self.wider_at = now
        try:
            found = self.vdj.folder("search://" + artist, timeout=6, settle=1.0)
        except Exception as e:
            log.info("autopilot: VirtualDJ's search for %r didn't answer (%s); trying again later", artist, e)
            self.wider[key] = (now - WIDER_STALE + WIDER_RETRY, self.wider.get(key, (0, []))[1])
            return True
        songs = [s for s in found if planner.wider_ok(s, artist)][:WIDER_PER_ARTIST]
        self.wider[key] = (now, songs)
        log.info("autopilot: %d songs by %s from VirtualDJ's search", len(songs), artist)
        return True

    # --- charts (read-only) ---
    @staticmethod
    def kind(path):
        """What sort of path, without the path itself: netsearch://ap, search://, local..."""
        m = re.match(r"^(netsearch://[a-z]+|[a-z]+://)", path or "")
        return m.group(1) if m else ("local" if (path or "").startswith("/") else (path or "").split(":")[0] + ":")

    @staticmethod
    def playable(song):
        """Songs the jukebox knows VirtualDJ can play: Apple Music ids and local files. Other
        streaming ids (Spotify, ...) and unresolved search:// entries are left out for now."""
        path = song.get("path") or ""
        # a path with no scheme is a file on the MacBook (VirtualDJ's local paths start with /)
        return bool(path) and (path.startswith("netsearch://ap") or "://" not in path)

    def chart_list(self):
        """The Charts tab's charts: Apple Music's Top 50, then the genre's own chart if it has one."""
        g = self.current_genre()
        return [None] + ([g["chart"]] if g and g["chart"] else [])

    def refresh_charts(self, now):
        """One chart fetch from Apple when one is due (Tony, 2026-11-30: "top charts in the web
        interface"). Not VirtualDJ I/O: Apple's public feeds, with an 8 s timeout."""
        if now - self.charts_at < CHARTS_EVERY:
            return
        wanted = [(c, sources.chart_name(c)) for c in self.chart_list()]
        if set(self.charts) - {n for _, n in wanted}:  # a genre change dropped a chart
            self.charts = {n: v for n, v in self.charts.items() if n in {m for _, m in wanted}}
            self.publish_charts(wanted)
        due = [(c, n) for c, n in wanted if now - self.charts.get(n, (-CHARTS_STALE, []))[0] >= CHARTS_STALE]
        if not due:
            return
        chart, name = due[0]
        self.charts_at = now
        try:
            found = self.fetch_chart(self.opts["search_country"], chart)
        except Exception as e:  # network, a short read, or a feed in a shape we don't know
            log.info("chart %s: Apple didn't answer (%s); trying again later", name, e)
            self.charts[name] = (now - CHARTS_STALE + WIDER_RETRY, self.charts.get(name, (0, []))[1])
            return
        keep = [s for s in found if not self.hidden(s)][:CHARTS_MAX]
        self.charts[name] = (now, keep)
        log.info("chart %s: %d songs from Apple, %d offered", name, len(found), len(keep))
        self.publish_charts(wanted)

    def publish_charts(self, wanted):
        self.book.set_charts({n: self.charts[n][1] for _, n in wanted if n in self.charts})

    def pool(self):
        """The catalogue, then the wider songs: what autopilot may choose from. With genres, only
        the wider songs by today's artists (the genre's catalogue's and its guests'): searches for a
        genre switched away from stay cached, unused, until it comes back."""
        keys = set(self.artists()) if self.genres else None
        seen, out = set(), []
        wider = [w for k, (_, ws) in self.wider.items() if keys is None or k in keys for w in ws]
        for s in self.catalogue + wider + self.genius_songs:
            if s.get("path") and s["path"] not in seen:
                seen.add(s["path"])
                out.append(s)
        return out

    def ahead(self, automix):
        """The Automix list from the song playing on: what will actually play. Logs when Automix
        is part-way down its list, because the songs above it then never play."""
        ahead, _, cur = planner.where(automix, self.decks)
        # Played songs above it are VirtualDJ keeping its history; unplayed ones are stranded
        # (2026-11-29 18:14: entry 21 of 27). Played = VirtualDJ's own lastplay, not the app's record.
        since = time.time() - self.opts["history_hours"] * 3600
        played = sum(1 for s in automix[:cur] if float(s.get("lastplay") or 0) >= since)
        stranded_songs = [s for s in automix[:cur] if float(s.get("lastplay") or 0) < since]
        stranded = len(stranded_songs)
        # what kind they are: 2026-11-29 18:54 had 26 stranded with remove-played on, so Automix
        # seems to skip some entries (unplayable sources?) and leave them above
        kinds = collections.Counter(self.kind(s.get("path")) for s in stranded_songs)
        info = {"kinds": dict(kinds), "first": [f"{s.get('artist')} - {s.get('title')}" for s in stranded_songs[:5]]} \
            if stranded else None
        with self.lock:
            before = self.status["skipped"]
            self.status.update(skipped=stranded, played_above=played, stranded=info)
        if stranded and stranded != before:
            log.warning("Automix is playing song %d of %d in its list; %d above it haven't played and won't (%s). "
                        "Double-click the top unplayed song in VirtualDJ to start from there.",
                        cur + 1, len(automix), stranded, ", ".join(f"{k} {v}" for k, v in kinds.most_common()))
        elif before and not stranded:
            log.info("No unplayed songs above the one playing")
        return ahead

    def place_picks(self, automix, decks, now):
        """Drop each pending guest pick where its turn and the flow put it, counting from the song
        playing (not the top of the list, which may have been skipped). Returns the new list."""
        for pick in self.book.take():
            path = pick.song["path"]
            if any(s.get("path") == path for s in automix):  # autopilot queued it meanwhile
                self.book.failed(pick, "queued")
                continue
            song = self.resolve(pick.song)
            view, offset, _ = planner.where(automix, decks)
            start = planner.first_free(view, decks)
            pos = offset + planner.insert_position(view, song, pick.key, self.book.guest_of(), start=start)
            try:
                automix = self.vdj.add_to_automix(song, pos)
            except Exception as e:
                self.error("adding a guest pick", e)
                try:  # the drop may have landed somewhere else
                    automix = self.vdj.automix()
                except Exception as e2:
                    self.error("reading Automix after a failed drop", e2)
                if not any(s.get("path") == path for s in automix[max(offset + 1, 0):]):
                    self.book.failed(pick, "failed")
                    continue
            log.info("guest pick: %s - %s for %s at %d", pick.song.get("artist"), pick.song.get("title"),
                     pick.name, pos)
            lead = planner.main_artist(song.get("artist"))
            if lead:  # autopilot may then pick more by this artist (Apple's or VirtualDJ's name, not typed)
                self.guest_artists.setdefault("".join(c for c in lead.casefold() if c.isalnum()), lead)
            self.book.placed(pick, planner.where(automix, decks)[0], decks)
            self.played[path] = now
        return automix

    def resolve(self, song):
        """A pick from Apple's search: VirtualDJ's own entry for it, if VirtualDJ's search finds the
        same id (that entry carries tempo and key, so the planner can place it by flow), else the
        Apple id alone. The search words are Apple's artist and title, not what the guest typed."""
        if not song["path"].startswith(sources.APPLE_PREFIX):
            return song
        terms = sources.search_terms(song)
        try:
            found = self.vdj.folder("search://" + terms, timeout=6, settle=1.0)
        except Exception as e:  # slow or no answer: the id alone will do
            log.info("VirtualDJ's search for %r didn't answer (%s); adding by Apple id", terms, e)
            return song
        match = next((s for s in found if s.get("path") == song["path"]), None)
        log.info("%s - %s: %s", song.get("artist"), song.get("title"),
                 "found in VirtualDJ's search" if match else "not in VirtualDJ's search; adding by Apple id")
        return dict(song, **match) if match else song

    def top_up(self, automix, now):
        ahead = planner.where(automix, self.decks)[0]  # the runway counts from the song playing
        # another version of a song queued or just played counts as that song (keys)
        pool, fresh, queued, exclude, keys = self.candidates(automix, now)
        with self.lock:
            self.status["pool"] = len(pool)
        short = planner.runway_short(ahead, 1, self.opts["runway"])
        if not short:  # say so before the runway needs a song, and after a restart
            if fresh:
                self.set_ran_out(None)
            else:
                self.set_ran_out("repeating" if any(s.get("path") not in queued for s in pool) else "empty")
            return
        last = automix[-1] if automix else None
        # no artist again within artist_gap songs: what played (it left the list) and what's queued
        avoid = planner.recent_artists(list(self.history) + ahead, self.opts["artist_gap"])
        favour = {s["path"] for s in self.catalogue}
        # While 2+ songs are queued, keep the artist gap strictly: 0.7.2 added Lisa Stansfield three
        # times in a row (19:18) right after a restart, when only her search had come back. Wait
        # for the queue to move or another search to land; with fewer queued, the gap gives way.
        strict = len(ahead) - 1 >= 2
        song = planner.next_fallback(last, pool, exclude, avoid_artists=avoid, favour=favour, exclude_keys=keys,
                                     strict=strict)
        if song is None and fresh and strict:
            return
        ran_out = None
        if song is None:  # everything played lately: repeat rather than let the music stop
            if (self.opts["autopilot_artists"] and now - self.started < WIDER_GRACE
                    and len(ahead) - 1 >= 2):
                return  # the artist searches are still arriving: wait for them rather than repeat
            song = planner.least_recent(pool, self.played, queued, last, avoid_artists=avoid)
            ran_out = "repeating" if song else "empty"
        self.set_ran_out(ran_out, short)
        if song is None:
            return
        log.info("autopilot: adding %s - %s at %d (fit %s%s%s)", song.get("artist"), song.get("title"),
                 len(automix), flow.fit(last, song) if last else "-", ", a repeat" if ran_out else "",
                 "" if song["path"] in favour else ", beyond the catalogue")
        self.vdj.add_to_automix(song, len(automix))
        self.played[song["path"]] = now  # counts as played from the moment it's queued

    # --- status page ---
    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self.status))


PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Studio 841 Jukebox</title>
<style>body{font:15px system-ui;margin:16px;background:#111;color:#eee}td{padding:2px 8px}
.ok{color:#6c6}.bad{color:#e66}h2{font-size:16px;margin-top:20px}</style>
<h1>Studio 841 Jukebox</h1><p id="g"></p>
<p>Logo for the guest pages (a white-on-black version looks best): <input type="file" id="lf" accept="image/png,image/jpeg,image/webp"> <button type="button" id="lr" hidden>Remove</button> <span id="lm"></span></p>
<div id="s">loading…</div>
<script>
function genre(s){const g=document.getElementById('g'),names=s.genres||[];if(!names.length){g.textContent='';return;}
let sel=g.querySelector('select');const k=names.join('|');
if(!sel||g.dataset.k!==k){g.textContent='Genre: ';sel=document.createElement('select');
for(const n of names){const o=document.createElement('option');o.value=n;o.textContent=n;sel.appendChild(o);}
sel.onchange=async()=>{sel.disabled=true;try{await fetch('api/genre',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({genre:sel.value})});}finally{sel.disabled=false;load();}};
g.appendChild(sel);g.dataset.k=k;}
if(document.activeElement!==sel)sel.value=s.genre||names[0];}
async function sendLogo(body,type){const m=document.getElementById('lm');m.textContent='saving…';
try{const r=await fetch('api/logo',{method:'POST',headers:{'Content-Type':type},body:body});const j=await r.json().catch(()=>({}));m.textContent=r.ok?'saved':'not saved: '+(j.error||r.status);}
catch(err){m.textContent='not saved';}load();}
document.getElementById('lf').onchange=e=>{const f=e.target.files[0];if(f)sendLogo(f,f.type);};
document.getElementById('lr').onclick=()=>sendLogo('','image/png');
async function load(){const s=await (await fetch('api/status')).json();genre(s);document.getElementById('lr').hidden=!s.logo;const e=x=>String(x??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let h=`<p class="${s.connected?'ok':'bad'}">${s.connected?'VirtualDJ connected':'VirtualDJ not connected'} · updated ${e(s.updated)} · autopilot ${s.autopilot?'on':'off'} · requests ${s.requests?'open':'closed'} · catalogue ${s.catalogue} songs · autopilot can choose from ${s.pool}</p>`;
let g=s.request_url||`http://${location.hostname}:${s.request_port}/`;if(!g.endsWith('/'))g+='/';const a=(p,t)=>`<a href="${e(g+p)}" target="_blank" rel="noopener">${t}</a>`;
h+=`<p>Guest pages: ${a('','request page')} · ${a('welcome','welcome page')} · ${a('qr','printable card')}</p>`;
if(s.ran_out)h+=`<p class="bad">${s.ran_out=='repeating'?'Ran out of new songs: every catalogue song played in the last few hours, so autopilot is repeating the ones played longest ago.':'Ran out of songs: every catalogue song is queued already, so autopilot can add nothing.'} Add songs to the catalogue playlist.</p>`;
if(s.mqtt_acl)h+=`<p class="${s.mqtt_acl.reads=='ok'?'ok':'bad'}">MQTT access list: ${s.mqtt_acl.reads=='ok'?'limited to its own topics':'OPEN, saw '+s.mqtt_acl.outside+' topics outside its own'} (checked ${e(s.mqtt_acl.at)}; retained probe ${e(s.mqtt_acl.probe)})</p>`;
if(s.skipped)h+=`<p class="bad">Automix is part-way down its list: ${s.skipped} unplayed songs above the one playing won't play. Double-click the top unplayed song in VirtualDJ to start from there. The list below starts at the song playing.</p>`;
if(s.played_above)h+=`<p>${s.played_above} played songs are still above the one playing in VirtualDJ's Automix list.</p>`;
if(s.folders)h+=`<p>VirtualDJ folders: ${s.folders.error?e(s.folders.error):(s.folders.root||[]).map(f=>e(f[0])+' ('+e(f[1])+')').join(', ')}${s.folders.genius?' · GeniusDJ holds '+s.folders.genius.songs+' songs':''}</p>`;
if(s.genius){const v=s.genius;h+=`<p>For you, from ${e(v.source)}: ${v.playable} playable of ${v.songs} songs${v.same>1?`, the same list at ${v.same} song changes since ${e(v.since)}`:''}.${v.stopped?` Nothing playable at ${v.misses} song changes in a row, so it is not read again until the app restarts. For you uses the app's own picks.`:''}</p>`;}
if(s.stranded)h+=`<p>Stranded: ${Object.entries(s.stranded.kinds).map(([k,v])=>e(k)+' '+v).join(', ')}; e.g. ${e(s.stranded.first.join('; '))}</p>`;
if(s.last_error)h+=`<p class="bad">${e(s.last_error)}</p>`;
h+='<h2>Decks</h2><table>';for(const[d,v]of Object.entries(s.decks||{}))h+=`<tr><td>${d}${v.audible?' ▶':''}</td><td>${v.loaded?e(v.artist)+' - '+e(v.title):'empty'}</td><td>${v.loaded&&v.pos!=null?Math.round(v.pos*100)+'%':''}</td><td>${v.bpm?Math.round(v.bpm)+' BPM':''}</td></tr>`;
h+=`</table><h2>Automix ${s.automix_on==null?'':s.automix_on?'(on)':'(off)'} · ${s.automix_count} songs</h2><table>`;(s.automix||[]).forEach((x,i)=>h+=`<tr><td>${i}</td><td>${e(x.artist)} - ${e(x.title)}</td><td>${(s.picked_by||{})[x.path]?'for '+e(s.picked_by[x.path]):''}</td></tr>`);
document.getElementById('s').innerHTML=h+'</table>';}
load();setInterval(load,3000);
</script>"""


def make_handler(jukebox):
    class Handler(BaseHTTPRequestHandler):
        def send(self, status, body, ctype="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.client_address[0] not in INGRESS_PEERS:
                self.send_error(403)
                return
            if self.path.rstrip("/").endswith("/api/status") or self.path == "/api/status":
                self.send(200, json.dumps(jukebox.snapshot()).encode())
            elif self.path.rstrip("/").endswith("/api/logo"):
                logo = jukebox.logo.get()
                if logo:
                    self.send(200, *logo)
                else:
                    self.send_error(404)
            else:
                self.send(200, PAGE.encode(), "text/html; charset=utf-8")

        def do_POST(self):
            """The genre picker (0.9.0), the page's only write. Ingress only, like everything here,
            and JSON only: a form on another site can't send JSON, so it can't post this."""
            if self.client_address[0] not in INGRESS_PEERS:
                return self.send_error(403)
            if self.path.rstrip("/").endswith("/api/logo"):
                return self.post_logo()
            if not self.path.rstrip("/").endswith("/api/genre"):
                return self.send_error(404)
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                return self.send_error(415)
            try:
                length = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(length)) if 0 < length <= 1024 else None
            except (ValueError, RecursionError):
                data = None
            ok = isinstance(data, dict) and jukebox.set_genre(data.get("genre"))
            self.send(200 if ok else 400, json.dumps({"ok": bool(ok), "genre": jukebox.genre}).encode())

        def post_logo(self):
            """The logo for the guest pages: the image's own bytes, typed as an image (a form can't
            send that cross-site without asking first). An empty body removes it."""
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() not in logostore.TYPES:
                return self.send_error(415)
            try:
                length = int(self.headers["Content-Length"])  # required: 0 removes the logo
            except (TypeError, ValueError):
                return self.send_error(411)
            if length < 0:
                return self.send_error(400)
            if length > logostore.MAX_BYTES:
                return self.send(413, json.dumps({"ok": False, "error": "too big"}).encode())
            try:
                if length == 0:
                    jukebox.logo.remove()
                    err = None
                else:
                    err = jukebox.logo.save(self.rfile.read(length))
            except OSError as e:
                log.warning("logo: %s", e)
                err = "couldn't be saved"
            with jukebox.lock:
                jukebox.status["logo"] = bool(jukebox.logo.get())
            if not err:
                log.info("logo %s (from the Jukebox panel)", "removed" if length == 0 else f"saved, {length} bytes")
            self.send(400 if err else 200, json.dumps({"ok": not err, "error": err}).encode())

        def log_message(self, *a):
            pass
    return Handler


class StatusServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        # HTTPServer.server_bind does a reverse-DNS lookup of its own address, which took
        # 35 s on the house network (2026-10-25). The name is never used, so skip it.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "jukebox", self.server_address[1]


def start_request_page(jb, opts):
    from . import requestpage
    try:
        networks = requestpage.parse_networks(opts["request_networks"])
        phones = requestpage.parse_networks(opts["phone_networks"])
    except ValueError as e:
        log.error("request_networks / phone_networks: %s - no request page", e)
        return None
    qr = (opts["guest_wifi_ssid"], opts["portal_password"], opts["request_url"])
    try:
        srv = requestpage.RequestServer(("0.0.0.0", opts["request_port"]),
                                        requestpage.make_handler(jb.book, networks, phones=phones, qr=qr, logo=jb.logo))
    except OSError as e:  # port taken: the jukebox carries on without guest picks
        log.error("request page on :%d: %s - no request page", opts["request_port"], e)
        return None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("request page on :%d for %s; requests %s", opts["request_port"],
             ", ".join(map(str, networks)) or "no one", "open" if opts["requests"] else "closed")
    return srv


# Option values kept exactly as typed: a password may have spaces of its own
UNTRIMMED = {"portal_password", "mqtt_password"}


def load_options(argv):
    """/data/options.json over DEFAULTS. Text options lose stray spaces at either end: on 2026-11-30
    a pasted request_url began with a space, and the card's QR 3 would have carried it."""
    path = argv[argv.index("--options") + 1] if "--options" in argv else "/data/options.json"
    opts = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path) as f:
            for k, v in json.load(f).items():
                if isinstance(v, str) and k not in UNTRIMMED:
                    v = v.strip()
                if v not in (None, ""):
                    opts[k] = v
    return opts


def main(argv=sys.argv[1:]):
    # HA stops apps with SIGTERM; exit through `finally` so the Bonjour advert is withdrawn
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    opts = load_options(argv)
    logging.basicConfig(level=opts["log_level"].upper(), format="%(asctime)s %(levelname)s %(message)s")
    advertiser = DnsSdAdvertiser if sys.platform == "darwin" else ZeroconfAdvertiser
    jb = Jukebox(opts, advertiser)
    srv = StatusServer(("0.0.0.0", opts["status_port"]), make_handler(jb))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("status page on :%d (HA ingress)", opts["status_port"])
    start_request_page(jb, opts)
    if opts.get("mqtt_username"):
        from .mqtt import MqttBridge
        jb.mqtt = MqttBridge(opts, __version__, jb.set_autopilot, jb.set_acl, jb.set_requests, jb.request_clear,
                             on_genre=jb.set_genre, genres=[g["name"] for g in jb.genres])
    else:
        log.info("no mqtt_username: no HA entities")
    try:
        jb.run()
    finally:
        if jb.mqtt:
            jb.mqtt.close()
        jb.vdj.close()


if __name__ == "__main__":
    main()
