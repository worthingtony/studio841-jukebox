"""
Where a guest's pick goes in the Automix list, and what fills the gaps.

Fairness comes first, flow second:
- Turns are round-robin by guest, in layers: every guest's 1st pending pick plays before
  anyone's 2nd, and so on. A pick never jumps ahead of a pick from an earlier-or-equal layer.
- Within what fairness allows, a pick may move up to MAX_SHIFT slots later to sit where it
  flows best (flow.score with both neighbours). One slot, since Tony asked for requests to
  play soon (2026-11-29); it was two.
- Fallback songs from the curated catalogue keep a runway of songs queued, each chosen to
  flow from the one before, with no artist twice within ARTIST_GAP songs where the list allows.
  Nothing repeats within the history window, until the catalogue runs out: then the song
  played longest ago comes round again, rather than silence.

All pure functions over song dicts (from VdjRemote.folder) so they test without VirtualDJ.
`guest_of` maps a pending pick's path to its guest's name; anything else is a fallback.
"""
import random, re
from . import flow

MAX_SHIFT = 1
ARTIST_GAP = 10  # Tony, 2026-11-29: "way too many songs from the same artist"; it was 3


def _layers(automix, start, guest_of):
    """index -> (guest, layer) for each pending guest pick at or after start."""
    seen, out = {}, {}
    for i in range(start, len(automix)):
        g = guest_of.get(automix[i].get("path"))
        if g is not None:
            out[i] = (g, seen.get(g, 0))
            seen[g] = seen.get(g, 0) + 1
    return out


def insert_position(automix, pick, guest, guest_of, start=1, max_shift=MAX_SHIFT):
    """Index to drop `pick` at. `start` is the first index that may change (1 = right after the
    song now playing; 2 if Automix has already loaded index 1 on the other deck)."""
    layers = _layers(automix, start, guest_of)
    layer = sum(1 for g, _ in layers.values() if g == guest)
    earliest = max([i + 1 for i, (_, l) in layers.items() if l <= layer], default=start)
    latest = min([i for i, (_, l) in layers.items() if l > layer], default=len(automix))
    earliest = max(earliest, start)
    best, best_gain = earliest, None
    for p in range(earliest, min(latest, earliest + max_shift) + 1):
        prev = automix[p - 1] if p > 0 else None
        nxt = automix[p] if p < len(automix) else None
        gain = ((flow.score(prev, pick) if prev else 0.5) + (flow.score(pick, nxt) if nxt else 0.5)
                - (flow.score(prev, nxt) if prev and nxt else 0.5))
        if best_gain is None or gain > best_gain + 1e-9:
            best, best_gain = p, gain
    return best


def recently_played(catalogue, played, now, hours):
    """Paths not to repeat: songs VirtualDJ says it played within `hours` (its `lastplay`, unix
    seconds, which survives this app's restarts), plus the app's own record of what it saw on
    a deck or queued. Before 2026-10-26 only the app's record counted, and two restarts wiped it:
    six songs came round again within the hour."""
    since = now - hours * 3600
    out = {p for p, t in played.items() if t >= since}
    out |= {s.get("path") for s in catalogue if float(s.get("lastplay") or 0) >= since}
    return out


def runway_short(automix, start, runway):
    """How many songs to add so `runway` songs are queued after the one playing."""
    return max(0, runway - (len(automix) - start))


# Not the original recording, for wider autopilot picks (karaoke, tribute and live versions)
NOT_ORIGINAL = re.compile(r"karaoke|instrumental|made famous|originally performed|in the style of|tribute|"
                          r"\bcover\b|a ?cappella|lullaby|8[- ]bit|piano version|workout|re-?recorded|"
                          r"[(\[-]\s*live\b|\blive (?:at|from|in)\b", re.I)


# Live recordings (Tony, 2026-11-29: "filter out live versions of stuff"). The title must say it
# in brackets or as "live at/in/from..." ("Live to Tell" is a studio song); a remix or album field
# that says live, in concert or unplugged is enough. party's Generation X song was "Dancing with
# Myself (Bbc in Concert: Live at Paris Theatre, 1 January 1981)".
LIVE_TITLE = re.compile(r"[(\[\-]\s*(?:recorded )?live\b|\blive (?:at|from|in|on|version|recording)\b|"
                        r"\bin concert\b|\bunplugged\b", re.I)
LIVE_TAG = re.compile(r"\blive\b|\bconcert\b|\bunplugged\b", re.I)


def is_live(song):
    return bool(LIVE_TITLE.search(song.get("title") or "")
                or LIVE_TAG.search(f"{song.get('remix') or ''} {song.get('album') or ''}"))


# DJ-pool short edits, e.g. Pet Shop Boys - Axis, remix "Clean [Quick Mix]", 2:06 (2026-11-29)
QUICK_MIX = re.compile(r"quick ?mix|quick ?hit|short edit|short mix", re.I)


def is_quick_mix(song):
    return bool(QUICK_MIX.search(f"{song.get('title') or ''} {song.get('remix') or ''}"))


def hidden(song, quick_mixes=False):
    """Versions the jukebox never offers or adds: live ones always, quick mixes unless allowed."""
    return is_live(song) or (not quick_mixes and is_quick_mix(song))


def song_key(song):
    """Artist and title, letters only, without bracketed extras: the same song under two paths
    (the catalogue's and a search's, or two versions) is one song."""
    title = re.sub(r"[(\[].*?[)\]]", "", song.get("title") or "")
    return "".join(c for c in f"{song.get('artist') or ''}|{title}" if c.isalnum() or c == "|").casefold()


def main_artist(artist):
    """The lead artist: "Whitney Houston & David Solomon" -> "Whitney Houston". A band name with
    a comma or '&' in it stays whole when there's no featuring word ("Earth, Wind & Fire")."""
    a = " ".join((artist or "").split())
    m = re.split(r"\s+(?:feat\.?|ft\.?|featuring|with|x)\s+", a, maxsplit=1, flags=re.I)[0]
    if m != a:
        return m
    parts = re.split(r"\s+&\s+", a)
    return parts[0] if len(parts) == 2 and "," not in a else a


def _words(text):
    return re.findall(r"\w+", (text or "").casefold())


def wider_ok(song, artist):
    """A search result autopilot may use for `artist`: a song with a path, led by that artist
    (whole words, so "Prince" isn't "Prince Royce"; "Pet Shop Boys & Dusty Springfield" counts),
    and not a karaoke, tribute or live version."""
    if not song.get("path") or is_live(song) or NOT_ORIGINAL.search(
            " ".join(song.get(k) or "" for k in ("artist", "title", "remix", "album"))):
        return False
    want, name = _words(artist), song.get("artist") or ""
    lead = re.split(r"\s*(?:,|&|\band\b|\bfeat\.?|\bft\.?|\bfeaturing\b|\bwith\b|\bx\b)\s*", name, flags=re.I)[0]
    return bool(want) and want in (_words(name), _words(lead))


def _artist(song):
    """The lead artist, for spacing: "Pet Shop Boys feat. Years & Years" is Pet Shop Boys."""
    return " ".join(main_artist(song.get("artist")).split()).casefold()


def recent_artists(automix, n=ARTIST_GAP):
    """The artists of the last `n` songs in the list, for spacing fallbacks."""
    return {a for a in (_artist(s) for s in automix[-n:]) if a}


def where(automix, decks):
    """Where Automix is in its list, from the audible deck: (ahead, offset, skipped).
    `ahead` runs from the song playing on (ahead[0] is playing, as the rest of the app expects);
    ahead[r] is automix[offset + r]; `skipped` counts list entries above the song playing.
    - The song playing is in the list at i: ahead = automix[i:]. Usually i is 0. Not always:
      on 2026-11-29 from 13:52 to 15:22 Automix played entries 6 and 7 of 7 in a loop, and the
      songs above them never played. In a crossfade, the outgoing song.
    - It isn't in the list: VirtualDJ had taken it out as it started (seen 2026-11-29 15:25,
      after a double-click on the top song). ahead = [it] + automix, offset -1.
    - Nothing audible: the top counts as playing, as before 0.4.1."""
    audible = [d for d in (decks or {}).values() if d.get("loaded") and d.get("audible") and d.get("path")]
    paths = {d["path"] for d in audible}
    i = next((i for i, s in enumerate(automix) if s.get("path") in paths), None)
    if i is not None:
        return list(automix[i:]), i, i
    if audible:
        d = max(audible, key=lambda d: d.get("pos") or 0)
        return [{"path": d["path"], "artist": d.get("artist"), "title": d.get("title")}] + list(automix), -1, 0
    return list(automix), 0, 0


def first_free(automix, decks):
    """The first Automix index a new song may go at: 1, right after the song playing, or 2 if
    Automix has already loaded index 1 on the other deck."""
    if len(automix) > 1 and any(d.get("loaded") and d.get("path") == automix[1].get("path")
                                for d in (decks or {}).values()):
        return 2
    return 1


def next_fallback(last, catalogue, exclude, rng=random, top=3, avoid_artists=(), favour=(), exclude_keys=(), strict=False):
    """A song that flows well from `last`, not in `exclude` (paths queued or played recently) nor
    another version of one (`exclude_keys`). Picks among the best `top` so the night doesn't run
    on rails; songs in `favour` (the curated catalogue) get a small edge over wider picks. Skips
    artists in `avoid_artists` while anyone else is left; a small list would rather repeat an
    artist than leave a gap."""
    pool = [s for s in catalogue if s.get("path") not in exclude and song_key(s) not in exclude_keys]
    spaced = [s for s in pool if _artist(s) not in avoid_artists]
    pool = spaced if strict else (spaced or pool)  # strict: no song rather than an artist again
    if not pool:
        return None
    if last is None:
        return rng.choice(pool)
    ranked = sorted(pool, key=lambda s: flow.score(last, s) + (FAVOUR if s.get("path") in favour else 0),
                    reverse=True)
    return rng.choice(ranked[:top])


FAVOUR = 0.1  # the curated catalogue's edge over wider picks, in flow-score points


def least_recent(catalogue, played, queued, last=None, top=3, avoid_artists=()):
    """When everything has played within the history window: a song played longest ago, so the
    music repeats rather than stops. The best flow among the `top` oldest. None only when every
    song is already queued."""
    def when(s):
        return max(float(s.get("lastplay") or 0), played.get(s.get("path"), 0))
    pool = sorted((s for s in catalogue if s.get("path") not in queued), key=when)[:top]
    pool = [s for s in pool if _artist(s) not in avoid_artists] or pool
    if not pool:
        return None
    if last is None:
        return pool[0]
    return max(pool, key=lambda s: flow.score(last, s))
