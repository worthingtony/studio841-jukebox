"""The service loop against a fake VirtualDJ connection: what a failed tick does."""
import json, time, unittest
from unittest import mock
from jukebox import main


class FakeVdj:
    """Fails the first `fail` Automix reads; VirtualDJ 'disconnects' after the first good one."""

    def __init__(self, fail):
        self.fail, self.accepts, self.reads, self.dropped = fail, 0, 0, 0
        self.connected, self.values = False, {}

    def accept(self):
        self.accepts += 1
        if self.accepts > 1:
            raise SystemExit  # the loop came back to waiting: end the test here
        self.connected = True

    def watch(self, script):
        return 0

    def folder(self, path, **kw):
        return [{"path": "c1"}]

    def automix(self):
        self.reads += 1
        if self.fail:
            self.fail -= 1
            raise TimeoutError("no listing for 'playlist'")
        self.connected = False
        return [{"path": "now"}]

    def drop(self):
        self.dropped += 1
        self.connected = False


def run(vdj, **opts):
    jb = main.Jukebox(dict(main.DEFAULTS, **opts), None, vdj=vdj)
    with mock.patch.object(main.time, "sleep"), mock.patch.object(main.log, "warning"):
        with unittest.TestCase().assertRaises(SystemExit):
            jb.run()
    return jb


class Loop(unittest.TestCase):
    def test_a_few_failed_ticks_keep_the_connection(self):
        vdj = FakeVdj(fail=main.MAX_FAILURES - 1)
        jb = run(vdj)
        self.assertEqual((vdj.reads, vdj.dropped), (main.MAX_FAILURES, 0))
        self.assertIn("no listing", jb.status["last_error"])

    def test_repeated_failures_drop_the_connection(self):
        vdj = FakeVdj(fail=99)
        run(vdj)
        self.assertEqual((vdj.reads, vdj.dropped), (main.MAX_FAILURES, 1))

    def test_an_empty_catalogue_warns_once(self):
        jb = main.Jukebox(dict(main.DEFAULTS, autopilot=True), None, vdj=FakeVdj(fail=0))
        with mock.patch.object(main.log, "warning") as warn:
            for _ in range(3):
                jb.top_up([{"path": "now"}], time.time())
        self.assertEqual(warn.call_count, 1)
        self.assertEqual(jb.status["ran_out"], "empty")


class ListVdj:
    """An Automix list that takes drops, for top-up and guest-pick tests. `found` is what
    VirtualDJ's own search answers (an exception to raise one)."""

    def __init__(self, automix, fail_add=False, lands=True, found=()):
        self.list, self.fail_add, self.lands, self.adds = list(automix), fail_add, lands, []
        self.found, self.searches, self.added = found, [], []

    def folder(self, path, **kw):
        self.searches.append(path)
        if isinstance(self.found, Exception):
            raise self.found
        return list(self.found)

    def remove_from_automix(self, song, position):
        assert self.list[position]["path"] == song["path"], (position, song["path"])
        self.list.pop(position)
        self.removed = getattr(self, "removed", []) + [song["path"]]
        return list(self.list)

    def drop(self, folder, song, position=0):
        self.drops = getattr(self, "drops", []) + [(folder, song["path"])]

    def add_to_automix(self, song, position):
        self.adds.append((song["path"], position))
        self.added.append(dict(song))
        if self.lands:
            self.list.insert(position, song)
        if self.fail_add:
            raise RuntimeError("not at position after the drop")
        return list(self.list)

    def automix(self):
        return list(self.list)


def s(path, artist=None, **kw):
    return dict({"path": path, "artist": artist or path, "title": path}, **kw)


def jukebox(vdj, catalogue, **opts):
    jb = main.Jukebox(dict(main.DEFAULTS, **opts), None, vdj=vdj)
    jb.catalogue = catalogue
    jb.book.set_catalogue(catalogue)
    return jb


class RanOut(unittest.TestCase):
    """2026-11-28: `party` held 8 songs, all played within history_hours by 12:27, and the music
    stopped at 12:53. Now the song played longest ago comes round again, and HA hears about it."""

    def test_repeats_the_oldest_rather_than_stop(self):
        now = time.time()
        cat = [s("a", lastplay=str(now - 600)), s("b", lastplay=str(now - 3000)), s("c", lastplay=str(now - 60))]
        vdj = ListVdj([s("c")])
        jb = jukebox(vdj, cat, autopilot=True, runway=1)
        with mock.patch.object(main.log, "warning") as warn:
            jb.top_up(vdj.automix(), now)
            jb.top_up(vdj.automix()[:1], now)
        self.assertEqual(vdj.adds[0], ("b", 1))
        self.assertEqual(jb.status["ran_out"], "repeating")
        self.assertEqual(warn.call_count, 1)

    def test_the_empty_warning_mentions_the_runway_only_when_short(self):
        jb = jukebox(ListVdj([]), [], autopilot=True)
        with mock.patch.object(main.log, "warning") as warn:
            jb.set_ran_out("empty", 0)
        self.assertNotIn("short by", warn.call_args[0][0] % warn.call_args[0][1:])
        jb.status["ran_out"] = None
        with mock.patch.object(main.log, "warning") as warn:
            jb.set_ran_out("empty", 2)
        self.assertIn("(runway short by 2)", warn.call_args[0][0] % warn.call_args[0][1:])

    def test_a_fresh_song_clears_it(self):
        now = time.time()
        vdj = ListVdj([s("now")])
        jb = jukebox(vdj, [s("fresh")], autopilot=True, runway=1)
        jb.status["ran_out"] = "repeating"
        jb.top_up(vdj.automix(), now)
        self.assertIsNone(jb.status["ran_out"])

    def test_autopilot_off_clears_it(self):
        jb = jukebox(ListVdj([]), [], autopilot=True)
        jb.status["ran_out"] = "empty"
        jb.set_autopilot(False)
        self.assertIsNone(jb.status["ran_out"])


class GuestPicks(unittest.TestCase):
    CAT = [s("p1", "Cameo"), s("p2", "Madonna"), s("p3", "Prince")]

    def submit(self, jb, path, name):
        pick, err = jb.book.submit(main.guests.song_id(path), name)
        self.assertIsNone(err)
        return pick

    def setUp(self):
        self.vdj = ListVdj([s("now"), s("fb1"), s("fb2"), s("fb3")])
        self.jb = jukebox(self.vdj, self.CAT, requests=True)
        self.jb.book.update(self.vdj.automix(), {}, connected=True, automix_on=True)

    def test_a_pick_goes_in_ahead_of_the_fallbacks(self):
        pick = self.submit(self.jb, "p1", "Ann")
        automix = self.jb.place_picks(self.vdj.automix(), {}, time.time())
        self.assertEqual(self.vdj.adds, [("p1", 1)])  # no flow data: the first free slot
        self.assertEqual(pick.result["position"], 1)
        self.assertEqual(automix[1]["path"], "p1")
        self.assertIn("p1", self.jb.played)

    def test_round_robin_by_name(self):
        self.submit(self.jb, "p1", "Ann")
        self.submit(self.jb, "p2", "Ann")
        self.submit(self.jb, "p3", "Bob")
        self.jb.place_picks(self.vdj.automix(), {}, time.time())
        order = [x["path"] for x in self.vdj.list if x["path"].startswith("p")]
        self.assertEqual(order, ["p1", "p3", "p2"])  # Bob's first before Ann's second

    def test_never_ahead_of_a_song_already_loaded(self):
        self.submit(self.jb, "p1", "Ann")
        decks = {"2": {"loaded": True, "path": "fb1"}}
        self.jb.place_picks(self.vdj.automix(), decks, time.time())
        self.assertEqual(self.vdj.adds, [("p1", 2)])

    def test_a_failed_drop_that_landed_counts(self):
        self.vdj.fail_add = True
        pick = self.submit(self.jb, "p1", "Ann")
        with mock.patch.object(main.log, "warning"):
            self.jb.place_picks(self.vdj.automix(), {}, time.time())
        self.assertTrue(pick.result["ok"])

    def test_a_failed_drop_that_did_not_land_tells_the_guest(self):
        self.vdj.fail_add, self.vdj.lands = True, False
        pick = self.submit(self.jb, "p1", "Ann")
        with mock.patch.object(main.log, "warning"):
            self.jb.place_picks(self.vdj.automix(), {}, time.time())
        self.assertEqual(pick.result, {"ok": False, "error": "failed"})

    def test_autopilot_leaves_a_pending_pick_alone(self):
        self.submit(self.jb, "p1", "Ann")
        jb = self.jb
        jb.opts.update(autopilot=True, runway=10, history_hours=0)
        jb.catalogue = [s("p1")]
        with mock.patch.object(main.log, "warning"):
            jb.top_up(self.vdj.automix(), time.time())
        self.assertEqual(self.vdj.adds, [])  # p1 is the guest's; nothing else left

    def test_requests_switch_from_ha(self):
        self.jb.set_requests(False)
        self.assertEqual(self.jb.book.submit(main.guests.song_id("p1"), "Ann")[1], "closed")
        self.assertFalse(self.jb.status["requests"])
        self.jb.set_requests(True)
        self.assertTrue(self.jb.status["requests"])

    def test_picker_names_reach_the_status(self):
        self.submit(self.jb, "p1", "Ann")
        self.jb.place_picks(self.vdj.automix(), {}, time.time())
        self.assertEqual(self.jb.book.names(), {"p1": "Ann"})


class ApplePicks(unittest.TestCase):
    """A guest's pick from Apple's search: VirtualDJ's own entry if its search finds the same
    id (it carries tempo and key), else the Apple id alone."""
    WHITNEY = {"id": "ap:840431935", "path": "netsearch://ap840431935", "artist": "Whitney Houston",
               "title": "I Wanna Dance with Somebody (Who Loves Me)", "length": "4:53", "explicit": False}

    def place(self, found):
        class Source:
            def search(s, q):
                return [self.WHITNEY]

            def get(s, sid):
                return self.WHITNEY if sid == self.WHITNEY["id"] else None
        self.vdj = ListVdj([s("now"), s("fb1")], found=found)
        jb = jukebox(self.vdj, [], requests=True)
        jb.book.source = Source()
        jb.book.update(self.vdj.automix(), {}, connected=True, automix_on=True)
        jb.book.search("whitney")
        pick, err = jb.book.submit("ap:840431935", "Ann")
        self.assertIsNone(err)
        with mock.patch.object(main.log, "info"):
            jb.place_picks(self.vdj.automix(), {}, time.time())
        return pick

    def test_matched_in_virtualdjs_search(self):
        entry = {"path": "netsearch://ap840431935", "artist": "Whitney Houston", "title": "I Wanna Dance with Somebody",
                 "bpm": "0.5", "key": "13", "length": "04:53"}
        pick = self.place([{"path": "netsearch://ap1"}, entry])
        self.assertEqual(self.vdj.searches, ["search://Whitney Houston I Wanna Dance with Somebody"])
        self.assertEqual(self.vdj.added[0]["bpm"], "0.5")  # VirtualDJ's entry, tempo and key included
        self.assertTrue(pick.result["ok"])

    def test_not_found_goes_in_by_apple_id(self):
        pick = self.place([{"path": "netsearch://ap1"}])
        self.assertEqual(self.vdj.adds, [("netsearch://ap840431935", 1)])
        self.assertNotIn("bpm", self.vdj.added[0])
        self.assertTrue(pick.result["ok"])

    def test_a_failed_search_still_adds_it(self):
        self.place(TimeoutError("no listing"))
        self.assertEqual(self.vdj.adds, [("netsearch://ap840431935", 1)])

    def test_catalogue_picks_need_no_search(self):
        vdj = ListVdj([s("now")])
        jb = jukebox(vdj, [s("p1")], requests=True)
        jb.book.update(vdj.automix(), {}, connected=True, automix_on=True)
        jb.book.submit(main.guests.song_id("p1"), "Ann")
        with mock.patch.object(main.log, "info"):
            jb.place_picks(vdj.automix(), {}, time.time())
        self.assertEqual(vdj.searches, [])


class AutomixCursor(unittest.TestCase):
    """2026-11-29: from 13:52 to 14:25 Automix played song 5 of 7. The app took the top song for
    the one playing, so autopilot fed a two-song loop at the bottom and a guest pick near the
    top never played. Now everything counts from the song on the audible deck."""
    LIST = [s("lisa"), s("kim"), s("stacey"), s("paul"), s("pointer"), s("donna"), s("psb")]
    DECKS = {"1": {"loaded": True, "audible": True, "path": "donna"}, "2": {"loaded": False}}

    def test_ahead_starts_at_the_song_playing(self):
        jb = jukebox(ListVdj(self.LIST), [])
        jb.decks = self.DECKS
        with mock.patch.object(main.log, "warning") as warn:
            ahead = jb.ahead(self.LIST)
            jb.ahead(self.LIST)
        self.assertEqual([x["path"] for x in ahead], ["donna", "psb"])
        self.assertEqual(jb.status["skipped"], 5)
        self.assertEqual(warn.call_count, 1)  # once, not every tick
        jb.decks = {"1": {"loaded": True, "audible": True, "path": "lisa"}}
        with mock.patch.object(main.log, "info"):
            self.assertEqual(len(jb.ahead(self.LIST)), 7)
        self.assertEqual(jb.status["skipped"], 0)

    def test_a_guest_pick_goes_right_after_the_song_playing(self):
        vdj = ListVdj(self.LIST)
        jb = jukebox(vdj, [s("p1")], requests=True)
        jb.decks = self.DECKS
        with mock.patch.object(main.log, "info"), mock.patch.object(main.log, "warning"):
            jb.book.update(jb.ahead(vdj.automix()), self.DECKS, connected=True, automix_on=True)
            jb.book.submit(main.guests.song_id("p1"), "Ann")
            jb.place_picks(vdj.automix(), self.DECKS, time.time())
        self.assertEqual(vdj.adds, [("p1", 6)])  # after Donna, not at 1 among the skipped songs

    def test_autopilot_counts_the_runway_from_the_song_playing(self):
        vdj = ListVdj(self.LIST)
        jb = jukebox(vdj, [s("fresh")], autopilot=True, runway=2, history_hours=0)
        jb.decks = self.DECKS
        with mock.patch.object(main.log, "info"), mock.patch.object(main.log, "warning"):
            jb.top_up(vdj.automix(), time.time())
        self.assertEqual(vdj.adds, [("fresh", 7)])  # 1 queued after Donna, so 1 short; at the end


class PlayingSongLeftTheList(unittest.TestCase):
    """2026-11-29 15:25: after a double-click on the top song, Lisa Stansfield played on deck 1
    but was no longer in the Automix list; Kim Wilde, at the top, was next."""
    LIST = [s("kim"), s("stacey"), s("paul")]
    DECKS = {"1": {"loaded": True, "audible": True, "path": "lisa", "artist": "Lisa Stansfield",
                   "title": "All Around the World", "pos": 0.5}}

    def test_now_playing_is_the_deck_and_the_top_is_up_next(self):
        jb = jukebox(ListVdj(self.LIST), [])
        jb.decks = self.DECKS
        ahead = jb.ahead(self.LIST)
        self.assertEqual([x["path"] for x in ahead], ["lisa", "kim", "stacey", "paul"])
        self.assertEqual(jb.status["skipped"], 0)

    def test_a_guest_pick_can_go_first(self):
        vdj = ListVdj(self.LIST)
        jb = jukebox(vdj, [s("p1")], requests=True)
        jb.decks = self.DECKS
        jb.book.update(jb.ahead(vdj.automix()), self.DECKS, connected=True, automix_on=True)
        jb.book.submit(main.guests.song_id("p1"), "Ann")
        with mock.patch.object(main.log, "info"):
            jb.place_picks(vdj.automix(), self.DECKS, time.time())
        self.assertEqual(vdj.adds, [("p1", 0)])  # Kim isn't loaded yet, so the pick plays next

    def test_autopilot_never_repeats_the_song_playing(self):
        vdj = ListVdj([])
        jb = jukebox(vdj, [s("lisa")], autopilot=True, runway=1, history_hours=0)
        jb.decks = self.DECKS
        with mock.patch.object(main.log, "warning"):
            jb.top_up(vdj.automix(), time.time())
        self.assertEqual(vdj.adds, [])
        self.assertEqual(jb.status["ran_out"], "empty")


class WiderAutopilot(unittest.TestCase):
    """Tony, 2026-11-29: "let autopilot pick" - beyond the catalogue, other songs by its artists
    and by guests' artists, from VirtualDJ's own search (which carries tempo and key)."""
    WEST_END = {"path": "netsearch://ap10", "artist": "Pet Shop Boys", "title": "West End Girls", "bpm": "0.5", "key": "13"}
    KARAOKE = {"path": "netsearch://ap11", "artist": "Karaoke Band", "title": "West End Girls (Karaoke Version)"}

    def jb(self, catalogue, found, **opts):
        vdj = ListVdj([s("now")], found=found)
        jb = jukebox(vdj, catalogue, autopilot=True, **opts)
        return jb, vdj

    def test_searches_one_artist_at_a_time_and_keeps_the_good_ones(self):
        jb, vdj = self.jb([s("psb1", "Pet Shop Boys"), s("ds1", "Donna Summer")], [self.WEST_END, self.KARAOKE])
        with mock.patch.object(main.log, "info"):
            jb.refresh_wider(1000)
            jb.refresh_wider(1001)                       # too soon for the next search
            self.assertEqual(len(vdj.searches), 1)
            jb.refresh_wider(1000 + main.WIDER_EVERY)
        self.assertEqual(sorted(vdj.searches), ["search://Donna Summer", "search://Pet Shop Boys"])
        self.assertIn("netsearch://ap10", {x["path"] for x in jb.pool()})
        self.assertNotIn("netsearch://ap11", {x["path"] for x in jb.pool()})

    def test_guest_artists_are_searched_too(self):
        jb, vdj = self.jb([], [])
        jb.guest_artists["michaeljackson"] = "Michael Jackson"
        with mock.patch.object(main.log, "info"):
            jb.refresh_wider(1000)
        self.assertEqual(vdj.searches, ["search://Michael Jackson"])

    def test_picks_a_wider_song_instead_of_repeating(self):
        now = time.time()
        cat = [s("psb1", "Pet Shop Boys", lastplay=str(now - 60))]      # the catalogue is used up
        jb, vdj = self.jb(cat, [], runway=1)
        jb.wider["petshopboys"] = (now, [self.WEST_END])
        with mock.patch.object(main.log, "info"), mock.patch.object(main.log, "warning"):
            jb.top_up(vdj.automix(), now)
        self.assertEqual(vdj.adds, [("netsearch://ap10", 1)])
        self.assertIsNone(jb.status["ran_out"])

    def test_off_means_the_catalogue_only(self):
        jb, vdj = self.jb([s("psb1", "Pet Shop Boys")], [self.WEST_END], autopilot_artists=False)
        jb.refresh_wider(1000)
        self.assertEqual(vdj.searches, [])

    def test_a_failed_search_is_tried_again_later_not_every_tick(self):
        jb, vdj = self.jb([s("psb1", "Pet Shop Boys")], TimeoutError("no listing"))
        with mock.patch.object(main.log, "info"):
            jb.refresh_wider(1000)
            jb.refresh_wider(1000 + main.WIDER_EVERY)
        self.assertEqual(len(vdj.searches), 1)


class NoLiveVersions(unittest.TestCase):
    """Tony, 2026-11-29: "filter out live versions of stuff" - autopilot, suggestions, the party
    list on the page and search results all leave them out."""
    LIVE = {"path": "gx", "artist": "Generation X", "title": "Dancing with Myself",
            "remix": "Bbc in Concert: Live at Paris Theatre, 1 January 1981"}

    def test_autopilot_skips_a_live_version_even_in_the_catalogue(self):
        vdj = ListVdj([s("now")])
        jb = jukebox(vdj, [self.LIVE], autopilot=True, runway=1, history_hours=0)
        with mock.patch.object(main.log, "warning"), mock.patch.object(main.log, "info"):
            jb.top_up(vdj.automix(), time.time())
        self.assertEqual(vdj.adds, [])

    def test_the_page_leaves_it_out(self):
        jb = jukebox(ListVdj([]), [self.LIVE, s("p1")])
        self.assertEqual([x["title"] for x in jb.book.songs_view()], ["p1"])


class QuickMixOption(unittest.TestCase):
    AXIS = {"path": "axis", "artist": "Pet Shop Boys", "title": "Axis", "remix": "Clean [Quick Mix]"}

    def test_off_by_default_on_by_option(self):
        for allowed, want in ((False, []), (True, ["axis"])):
            vdj = ListVdj([s("now")])
            jb = jukebox(vdj, [self.AXIS], autopilot=True, runway=1, history_hours=0, quick_mixes=allowed)
            with mock.patch.object(main.log, "warning"), mock.patch.object(main.log, "info"):
                jb.top_up(vdj.automix(), time.time())
            self.assertEqual([p for p, _ in vdj.adds], want)
            self.assertEqual(len(jb.book.songs_view()), len(want))


class ArtistVariety(unittest.TestCase):
    """Tony, 2026-11-29: "way too many songs from the same artist in automix". Autopilot keeps an
    artist out for `artist_gap` songs (10), counting songs that already played and left the list
    (remove-played), and LiveFeedback/GeniusDJ bring in other artists."""

    def test_the_gap_counts_songs_that_already_played(self):
        vdj = ListVdj([s("now", "Cameo"), s("q1", "Madonna")])
        jb = jukebox(vdj, [s("psb2", "Pet Shop Boys"), s("abba", "ABBA")], autopilot=True, runway=2, history_hours=0)
        for artist in ("Pet Shop Boys", "Kim Wilde"):  # played earlier, gone from the list
            jb.history.append({"artist": artist})
        with mock.patch.object(main.log, "info"), mock.patch.object(main.log, "warning"):
            jb.top_up(vdj.automix(), time.time())
        self.assertEqual([p for p, _ in vdj.adds], ["abba"])

    def test_history_records_each_song_once(self):
        jb = jukebox(ListVdj([]), [])
        jb.note_playing([s("a", "A")])
        jb.note_playing([s("a", "A")])
        jb.note_playing([s("b", "B")])
        self.assertEqual([h["artist"] for h in jb.history], ["A", "B"])

    def test_geniusdj_songs_join_the_pool_and_their_artists_get_searched(self):
        jb = jukebox(ListVdj([]), [s("c1", "Cameo")])
        jb.genius_songs = [{"path": "netsearch://ap30", "artist": "Erasure", "title": "A Little Respect"}]
        jb.note_genius_artists()
        self.assertIn("netsearch://ap30", {x["path"] for x in jb.pool()})
        self.assertEqual(list(jb.artists().values()), ["Cameo", "Erasure"])
        for i in range(main.MAX_ARTISTS + 5):
            jb.genius_artists[f"a{i}"] = f"A{i}"
        self.assertEqual(len(jb.artists()), main.MAX_ARTISTS)


class ClearSkipped(unittest.TestCase):
    """Tony, 2026-11-29: "clear them" - the 30 unplayed songs stuck above the one playing (25 from a
    source VirtualDJ can't stream). HA's "Clear skipped songs" button takes them out of Automix."""

    def test_takes_out_only_unplayed_songs_above_the_one_playing(self):
        now = time.time()
        automix = [s("va1"), s("played", lastplay=str(now - 300)), s("va2"), s("now"), s("next")]
        vdj = ListVdj(automix)
        jb = jukebox(vdj, [])
        jb.decks = {"1": {"loaded": True, "audible": True, "path": "now"}}
        jb.request_clear()
        with mock.patch.object(main.log, "info"), mock.patch.object(main.log, "warning"):
            left = jb.clear_skipped(vdj.automix())
        self.assertEqual(vdj.removed, ["va2", "va1"])  # bottom up, so positions above don't shift
        self.assertEqual([x["path"] for x in left], ["played", "now", "next"])

    def test_only_when_asked_and_never_without_a_song_playing(self):
        vdj = ListVdj([s("a"), s("now")])
        jb = jukebox(vdj, [])
        jb.decks = {"1": {"loaded": True, "audible": True, "path": "now"}}
        self.assertEqual(len(jb.clear_skipped(vdj.automix())), 2)  # not asked
        jb.decks = {}
        jb.request_clear()
        with mock.patch.object(main.log, "info"):
            self.assertEqual(len(jb.clear_skipped(vdj.automix())), 2)  # nothing audible: no idea where Automix is
        self.assertFalse(getattr(vdj, "removed", []))


class StrictArtistGap(unittest.TestCase):
    """2026-11-29 19:18: right after a restart only Lisa Stansfield's search had come back, and
    autopilot added her three times in a row. While 2+ songs are queued it now waits instead."""
    LISA = [s(f"lisa{i}", "Lisa Stansfield") for i in range(3)]

    def run_with(self, queued):
        vdj = ListVdj([s("now", "Stacey Q")] + [s(f"q{i}", f"Q{i}") for i in range(queued)])
        jb = jukebox(vdj, [], autopilot=True, runway=6, history_hours=0)
        jb.wider["lisa"] = (time.time(), self.LISA)
        jb.history.append({"artist": "Lisa Stansfield"})
        with mock.patch.object(main.log, "info"), mock.patch.object(main.log, "warning"):
            jb.top_up(vdj.automix(), time.time())
        return [p for p, _ in vdj.adds]

    def test_waits_while_songs_are_queued(self):
        self.assertEqual(self.run_with(3), [])

    def test_gives_way_when_the_queue_is_nearly_empty(self):
        self.assertEqual(len(self.run_with(1)), 1)


class OnlyPlayable(unittest.TestCase):
    def test_autopilot_adds_only_songs_virtualdj_can_play(self):
        vdj = ListVdj([s("now")])
        jb = jukebox(vdj, [], autopilot=True, runway=1, history_hours=0)
        jb.wider["x"] = (time.time(), [{"path": "netsearch://va1", "artist": "A", "title": "One"},
                                       {"path": "netsearch://ap2", "artist": "B", "title": "Two"}])
        with mock.patch.object(main.log, "info"), mock.patch.object(main.log, "warning"):
            jb.top_up(vdj.automix(), time.time())
        self.assertEqual([p for p, _ in vdj.adds], ["netsearch://ap2"])


class StartupGrace(unittest.TestCase):
    """After a restart the artist searches take a few minutes; 0.6.1 added a repeat at once
    (Paul Lekakis, 16:43:18) while 2+ songs were still queued. Now it waits for them."""

    def test_waits_while_songs_are_queued(self):
        now = time.time()
        vdj = ListVdj([s("now"), s("a"), s("b")])
        jb = jukebox(vdj, [s("a"), s("b"), s("old", lastplay=str(now - 60))], autopilot=True, runway=6)
        jb.started = now
        with mock.patch.object(main.log, "warning"), mock.patch.object(main.log, "info"):
            jb.top_up(vdj.automix(), now + 30)
        self.assertEqual(vdj.adds, [])

    def test_repeats_when_the_queue_is_nearly_empty_or_the_grace_is_over(self):
        now = time.time()
        for automix, at in (([s("now"), s("a")], now + 30), ([s("now"), s("a"), s("b")], now + main.WIDER_GRACE + 1)):
            vdj = ListVdj(automix)
            cat = [s("a"), s("b", lastplay=str(now - 60)), s("old", lastplay=str(now - 3000))]  # all used up
            jb = jukebox(vdj, cat, autopilot=True, runway=6)
            jb.started = now
            with mock.patch.object(main.log, "warning"), mock.patch.object(main.log, "info"):
                jb.top_up(vdj.automix(), at)
            self.assertEqual([p for p, _ in vdj.adds], ["old"])


class Suggested(unittest.TestCase):
    """The request page's "Goes well with what's playing": wider songs, not the catalogue, best
    flow from the song playing first, at most 2 per artist."""

    def test_ranked_by_flow_from_the_song_playing(self):
        now = time.time()
        playing = s("now", "Cameo", bpm=str(60 / 128), key="4")
        cat = [s("c1", "Cameo")]
        wider = [s("w_far", "A", bpm=str(60 / 95), key="13"), s("w_near", "B", bpm=str(60 / 127), key="11"),
                 s("w_b2", "B", bpm=str(60 / 128), key="4"), s("w_b3", "B", bpm=str(60 / 100), key="13"),
                 s("c1", "Cameo"), s("w_queued", "C")]
        vdj = ListVdj([playing, s("w_queued", "C")])
        jb = jukebox(vdj, cat)
        jb.wider["x"] = (now, wider)
        jb.suggest(vdj.automix(), now)
        got = [x["path"] for x in jb.book.suggested.values()]
        self.assertEqual(got[:2], ["w_b2", "w_near"])      # best fit first; B at most twice
        self.assertNotIn("w_b3", got)
        self.assertNotIn("c1", got)                       # the catalogue is listed on its own
        self.assertNotIn("w_queued", got)
        self.assertIn("w_far", got)

    def test_one_card_per_song_not_per_version(self):
        # 2026-11-29 16:39: "West End Girls" and "Never Ever" each appeared twice (two albums)
        now = time.time()
        jb = jukebox(ListVdj([]), [])
        jb.wider["x"] = (now, [dict(s("w1", "Pet Shop Boys"), title="West End Girls"),
                               dict(s("w2", "Pet Shop Boys"), title="West End Girls (2018 Remaster)"),
                               dict(s("w3", "Pet Shop Boys"), title="It's a Sin")])
        jb.suggest([s("now")], now)
        self.assertEqual(len(jb.book.suggested), 2)

    def test_refreshes_when_the_song_changes_not_every_tick(self):
        now = time.time()
        jb = jukebox(ListVdj([]), [])
        jb.wider["x"] = (now, [s("w1", "A")])
        jb.suggest([s("now")], now)
        jb.wider["x"] = (now, [s("w2", "B")])               # same size pool, same song: no change
        jb.suggest([s("now")], now + 10)
        self.assertEqual(list(x["path"] for x in jb.book.suggested.values()), ["w1"])
        jb.wider["y"] = (now, [s("w3", "C")])               # the pool grew: again
        jb.suggest([s("now")], now + 15)
        self.assertEqual(sorted(x["path"] for x in jb.book.suggested.values()), ["w2", "w3"])
        jb.wider.pop("y")
        jb.suggest([s("next")], now + 20)
        self.assertEqual(list(x["path"] for x in jb.book.suggested.values()), ["w2"])


class AboveThePlayingSong(unittest.TestCase):
    """2026-11-29 18:14: Automix played entry 21 of 27. Songs above the one playing are either
    stranded (they'll never play) or already played (VirtualDJ kept them). Only stranded ones
    are a problem, and the warning says which."""

    def test_played_songs_above_are_not_called_stranded(self):
        now = time.time()
        automix = [s("a", lastplay=str(now - 300)), s("b", lastplay=str(now - 120)), s("c"), s("now"), s("next")]
        jb = jukebox(ListVdj(automix), [])
        jb.decks = {"1": {"loaded": True, "audible": True, "path": "now"}}
        with mock.patch.object(main.log, "warning") as warn, mock.patch.object(main.log, "info"):
            jb.ahead(automix)
        self.assertEqual((jb.status["skipped"], jb.status["played_above"]), (1, 2))  # only c is stranded
        self.assertIn("1 above it", warn.call_args[0][0] % warn.call_args[0][1:])

    def test_all_played_above_is_no_warning(self):
        now = time.time()
        automix = [s("a", lastplay=str(now - 300)), s("now")]
        jb = jukebox(ListVdj(automix), [])
        jb.decks = {"1": {"loaded": True, "audible": True, "path": "now"}}
        with mock.patch.object(main.log, "warning") as warn, mock.patch.object(main.log, "info"):
            jb.ahead(automix)
        warn.assert_not_called()
        self.assertEqual((jb.status["skipped"], jb.status["played_above"]), (0, 1))


class Charts(unittest.TestCase):
    """The request page's Charts tab (0.9.0): Apple's chart feeds, one fetch at a time: Apple Music's
    Top 50, and the genre's own chart when it has one. VirtualDJ's chart folders never answered."""
    TOP = [{"path": "netsearch://ap1", "artist": "A", "title": "One", "id": "ap:1"},
           {"path": "netsearch://ap4", "artist": "D", "title": "Four (Live at Wembley)", "id": "ap:4"}]
    DANCE = [{"path": "netsearch://ap7", "artist": "E", "title": "Seven", "id": "ap:7"}]
    GENRES = [{"name": "80s", "catalogue": "mylists:/party.subfolders"},
              {"name": "Tech house", "catalogue": "mylists:/tech-house.subfolders", "chart": "dance"}]

    def jb(self, fail=None, **opts):
        jb = jukebox(ListVdj([]), [], requests=True, **opts)
        jb.asked = []

        def fetch(country, genre=None):
            jb.asked.append((country, genre))
            if fail:
                raise fail
            return {None: self.TOP, "dance": self.DANCE}[genre]
        jb.fetch_chart = fetch
        return jb

    def view(self, jb):
        return [(c["name"], [x["title"] for x in c["songs"]]) for c in jb.book.charts_view()]

    def test_top_50_one_fetch_at_a_time_no_live_versions(self):
        jb = self.jb()
        with mock.patch.object(main.log, "info"):
            jb.refresh_charts(1000)
            jb.refresh_charts(1001)                     # not again within CHARTS_EVERY
            jb.refresh_charts(1000 + main.CHARTS_EVERY)  # nothing else is due
        self.assertEqual(jb.asked, [("US", None)])
        self.assertEqual(self.view(jb), [("Top 50", ["One"])])
        self.assertNotIn("netsearch", str(jb.book.charts_view()))

    def test_the_genres_chart_comes_second(self):
        jb = self.jb(genres=self.GENRES, genre="tech house")
        with mock.patch.object(main.log, "info"):
            jb.refresh_charts(1000)
            jb.refresh_charts(1000 + main.CHARTS_EVERY)
        self.assertEqual(jb.asked, [("US", None), ("US", "dance")])
        self.assertEqual(self.view(jb), [("Top 50", ["One"]), ("Top Dance", ["Seven"])])

    def test_switching_genre_drops_the_old_genres_chart(self):
        jb = self.jb(genres=self.GENRES, genre="Tech house")
        with mock.patch.object(main.log, "info"):
            jb.refresh_charts(1000)
            jb.refresh_charts(1000 + main.CHARTS_EVERY)
            jb.set_genre("80s")
            jb.refresh_charts(1001 + main.CHARTS_EVERY)
        self.assertEqual(self.view(jb), [("Top 50", ["One"])])

    def test_apple_not_answering_is_tried_again_later(self):
        jb = self.jb(fail=OSError("timed out"))
        with mock.patch.object(main.log, "info") as info:
            jb.refresh_charts(1000)
            jb.refresh_charts(1000 + main.CHARTS_EVERY)              # backed off
            jb.refresh_charts(1000 + main.WIDER_RETRY + main.CHARTS_EVERY)
        self.assertEqual(len(jb.asked), 2)
        self.assertIn("didn't answer", info.call_args_list[0][0][0])
        self.assertEqual(jb.book.charts_view(), [])

    def test_any_failure_backs_off_without_breaking_the_tick(self):
        from http.client import IncompleteRead
        for err in (IncompleteRead(b""), AttributeError("feed shape"), TypeError("x")):
            jb = self.jb(fail=err)
            with mock.patch.object(main.log, "info"):
                jb.refresh_charts(1000)                                  # doesn't raise
                jb.refresh_charts(1000 + main.CHARTS_EVERY)              # backed off
            self.assertEqual(len(jb.asked), 1, err)

    def test_a_chart_song_can_be_picked(self):
        jb = self.jb()
        jb.book.update([s("now")], {}, connected=True, automix_on=True)
        with mock.patch.object(main.log, "info"):
            jb.refresh_charts(1000)
        pick, err = jb.book.submit(jb.book.charts_view()[0]["songs"][0]["id"], "Ann")
        self.assertIsNone(err)
        self.assertEqual(pick.song["path"], "netsearch://ap1")


class Genres(unittest.TestCase):
    """Tony, 2026-11-30: "set in the backend status page a genre. 80s or tech-house" (#26). A genre
    names a catalogue playlist; switching it steers what's added next, not what's queued."""
    GENRES = [{"name": "80s", "catalogue": "mylists:/party.subfolders"},
              {"name": "Tech house", "catalogue": "mylists:/tech-house.subfolders", "chart": "dance"}]

    def test_the_option_picks_the_start_genre_and_its_catalogue(self):
        jb = jukebox(ListVdj([]), [], genres=self.GENRES, genre="tech HOUSE ")
        self.assertEqual((jb.genre, jb.opts["catalogue"]), ("Tech house", "mylists:/tech-house.subfolders"))
        self.assertEqual(jb.status["genres"], ["80s", "Tech house"])

    def test_no_genre_option_means_the_first(self):
        jb = jukebox(ListVdj([]), [], genres=self.GENRES)
        self.assertEqual(jb.genre, "80s")

    def test_without_genres_the_catalogue_option_stands(self):
        jb = main.Jukebox(dict(main.DEFAULTS, catalogue="mylists:/party.subfolders"), None, vdj=ListVdj([]))
        self.assertEqual((jb.genre, jb.genres, jb.opts["catalogue"]), (None, [], "mylists:/party.subfolders"))

    def test_bad_entries_are_skipped(self):
        with mock.patch.object(main.log, "warning"):
            got = main.parse_genres({"genres": [{"name": "80s", "catalogue": "a"}, {"name": "80S", "catalogue": "b"},
                                                {"name": "", "catalogue": "c"}, {"name": "x"},
                                                {"name": "Tech", "catalogue": "d", "chart": "polka"}]})
        self.assertEqual(got, [{"name": "80s", "catalogue": "a", "chart": None},
                               {"name": "Tech", "catalogue": "d", "chart": None}])

    def test_switching_reads_the_new_playlist_and_forgets_the_old_guests_artists(self):
        vdj = ListVdj([], found=[s("t1", "Fisher")])
        jb = jukebox(vdj, [s("p1", "Madonna")], genres=self.GENRES)
        jb.catalogue_at = time.time()
        jb.guest_artists = {"kimwilde": "Kim Wilde"}
        with mock.patch.object(main.log, "info"):
            self.assertTrue(jb.set_genre("tech house"))
            self.assertFalse(jb.set_genre("polka"))
        self.assertEqual((jb.genre, jb.status["genre"], jb.catalogue_at, jb.guest_artists), ("Tech house", "Tech house", 0, {}))
        self.assertTrue(jb.wake.is_set())
        ids = {(d, k): (d, k) for d in (1, 2) for k in main.DECK_QUERIES}
        ids["automix_on"] = "automix_on"
        vdj.values = {}
        with mock.patch.object(main.log, "info"):
            jb.tick(ids)
        self.assertIn("mylists:/tech-house.subfolders", vdj.searches)
        self.assertEqual([x["path"] for x in jb.catalogue], ["t1"])

    def test_a_switch_during_the_playlist_read_reads_again(self):
        jb = None

        class Vdj(ListVdj):
            def folder(self, path, **kw):
                self.searches.append(path)
                if path == "mylists:/party.subfolders":
                    jb.set_genre("Tech house")   # Tony switches while VirtualDJ answers
                    return [s("p1", "Madonna")]
                return [s("t1", "Fisher")]
        vdj = Vdj([])
        jb = jukebox(vdj, [], genres=self.GENRES)
        jb.genius_songs = [s("g1", "Erasure")]
        ids = {(d, k): (d, k) for d in (1, 2) for k in main.DECK_QUERIES}
        ids["automix_on"] = "automix_on"
        vdj.values = {}
        with mock.patch.object(main.log, "info"):
            jb.tick(ids)
            self.assertEqual((jb.catalogue_at, jb.genius_songs), (0, []))  # not the 80s list, and read again
            jb.tick(ids)
        self.assertEqual([x["path"] for x in jb.catalogue], ["t1"])

    def test_an_empty_playlist_is_retried_each_minute_not_each_tick(self):
        vdj = ListVdj([], found=[])
        jb = jukebox(vdj, [], genres=self.GENRES)
        ids = {(d, k): (d, k) for d in (1, 2) for k in main.DECK_QUERIES}
        ids["automix_on"] = "automix_on"
        vdj.values = {}
        with mock.patch.object(main.log, "warning") as warn, mock.patch.object(main.log, "info"):
            jb.tick(ids)
            jb.tick(ids)
        self.assertEqual(vdj.searches.count("mylists:/party.subfolders"), 1)
        self.assertIn("empty or missing", warn.call_args[0][0])

    def test_the_pool_uses_only_this_genres_artists(self):
        jb = jukebox(ListVdj([]), [s("t1", "Fisher")], genres=self.GENRES)
        jb.wider["fisher"] = (time.time(), [s("w1", "Fisher")])
        jb.wider["kimwilde"] = (time.time(), [s("w2", "Kim Wilde")])
        self.assertEqual([x["path"] for x in jb.pool()], ["t1", "w1"])


class GeniusSuggestions(unittest.TestCase):
    """For you's first source, at each song change:
    - LiveFeedback (inside GeniusDJ): VirtualDJ fills it by itself a few seconds after a song starts
      playing, from what other DJs played next (manual; Tony pointed at it, 2026-11-29). Read-only.
    - If it gives nothing playable: GeniusDJ as it is. Never seeded (0.8.2): a drop through the
      Remote didn't seed it (2026-11-29).
    - After GENIUS_GIVE_UP song changes in a row with nothing playable: not read again."""
    LF = [{"path": "netsearch://ap30", "artist": "Erasure", "title": "A Little Respect"},
          {"path": "search://Yazoo Only You", "artist": "Yazoo", "title": "Only You"}]
    GENIUS = [{"path": "netsearch://ap20", "artist": "George Michael", "title": "Monkey"},
              {"path": "netsearch://ap21", "artist": "Madonna", "title": "Vogue"}]

    def jb(self, lf, genius=None, **opts):
        answers = {"geniusdj:/livefeedback": lf, "geniusdj:": genius if genius is not None else self.GENIUS}

        class Vdj(ListVdj):
            def folder(self, path, **kw):
                self.searches.append(path)
                if isinstance(answers[path], Exception):
                    raise answers[path]
                return answers[path]
        vdj = Vdj([s("now", "Pet Shop Boys")])
        jb = jukebox(vdj, [], requests=True, **opts)
        jb.status["folders"] = {"genius": {"path": "geniusdj:"}, "livefeedback": {"path": "geniusdj:/livefeedback"}}
        return jb, vdj

    def run_song(self, jb, vdj, at=1000):
        with mock.patch.object(main.log, "info"):
            jb.genius(vdj.automix(), at)                                # the song starts: wait
            jb.genius(vdj.automix(), at + main.LIVEFEEDBACK_DELAY)      # then read once
            jb.genius(vdj.automix(), at + main.LIVEFEEDBACK_DELAY + 30)  # not again for this song

    def test_livefeedback_first_read_only(self):
        jb, vdj = self.jb(self.LF)
        self.run_song(jb, vdj)
        self.assertEqual(vdj.searches, ["geniusdj:/livefeedback"])
        self.assertFalse(getattr(vdj, "drops", []))
        self.assertEqual([x["path"] for x in jb.genius_songs], ["netsearch://ap30"])  # playable only
        self.assertEqual(jb.status["genius"]["source"], "LiveFeedback")

    def test_reads_geniusdj_as_it_is_when_livefeedback_has_nothing(self):
        jb, vdj = self.jb([])
        self.run_song(jb, vdj)
        self.assertFalse(getattr(vdj, "drops", []))  # never seeded
        self.assertEqual(vdj.searches, ["geniusdj:/livefeedback", "geniusdj:"])
        self.assertEqual([x["path"] for x in jb.genius_songs], ["netsearch://ap20", "netsearch://ap21"])

    def test_gives_up_after_three_song_changes_with_nothing_playable(self):
        unplayable = [{"path": "search://Pet Shop Boys The Pop Kids", "artist": "Pet Shop Boys", "title": "The Pop Kids"}]
        jb, vdj = self.jb([], genius=unplayable)
        for n in range(main.GENIUS_GIVE_UP + 1):
            jb.genius_for = f"song {n}"  # a new song each time
            self.run_song(jb, vdj, at=1000 + 100 * n)
        reads = 2 * main.GENIUS_GIVE_UP  # LiveFeedback then GeniusDJ, at each of the first three
        self.assertEqual(len(vdj.searches), reads)
        g = jb.status["genius"]
        self.assertEqual((g["source"], g["playable"], g["same"], g["misses"], g["stopped"]),
                         ("GeniusDJ", 0, main.GENIUS_GIVE_UP, main.GENIUS_GIVE_UP, True))

    def test_something_playable_resets_the_count(self):
        jb, vdj = self.jb([], genius=[])
        for n in range(main.GENIUS_GIVE_UP - 1):
            jb.genius_for = f"song {n}"
            self.run_song(jb, vdj, at=1000 + 100 * n)
        self.assertEqual(jb.genius_misses, main.GENIUS_GIVE_UP - 1)
        jb.genius_for = "song x"
        with mock.patch.object(vdj, "folder", side_effect=lambda path, **kw: self.LF if "livefeedback" in path else []):
            self.run_song(jb, vdj, at=5000)
        self.assertEqual((jb.genius_misses, jb.status["genius"]["stopped"]), (0, False))

    def test_an_error_is_logged_not_raised(self):
        jb, vdj = self.jb(TimeoutError("no listing"), genius=TimeoutError("no listing"))
        self.run_song(jb, vdj)
        self.assertEqual(jb.genius_songs, [])

    def test_for_you_lists_them_first_then_the_wider_pool(self):
        jb, vdj = self.jb(self.LF)
        jb.wider["x"] = (time.time(), [s("w1", "Kim Wilde")])
        self.run_song(jb, vdj)
        jb.suggest(vdj.automix(), time.time())
        self.assertEqual([x["path"] for x in jb.book.suggested.values()], ["netsearch://ap30", "w1"])


class Stranded(unittest.TestCase):
    def test_says_what_kind_of_songs_are_stranded(self):
        automix = [{"path": "netsearch://idj5", "artist": "A", "title": "One"}, {"path": "netsearch://ap6", "artist": "B", "title": "Two"},
                   s("now")]
        jb = jukebox(ListVdj(automix), [])
        jb.decks = {"1": {"loaded": True, "audible": True, "path": "now"}}
        with mock.patch.object(main.log, "warning") as warn:
            jb.ahead(automix)
        self.assertEqual(jb.status["stranded"], {"kinds": {"netsearch://idj": 1, "netsearch://ap": 1}, "first": ["A - One", "B - Two"]})
        self.assertIn("netsearch://idj 1", warn.call_args[0][0] % warn.call_args[0][1:])


class FolderProbe(unittest.TestCase):
    """Read-only: where is GeniusDJ in VirtualDJ's folders? Logged once per run."""

    def test_lists_the_root_and_any_genius_folder(self):
        class Vdj(ListVdj):
            def children(self, path, flag=0, timeout=3):
                self.searches.append(f"children:{path}:{flag}")
                if path == "" and flag == 0:
                    return [], '<foldercontent path="" total="0">'  # the wrong flag: no subfolders
                return {"": [{"name": "Local Music", "path": "localmusic:"}, {"name": "GeniusDJ", "path": "geniusdj:"}],
                        "geniusdj:": []}[path], '<folderchildren path="" total="2">'

            def folder(self, path, **kw):
                self.searches.append(path)
                return [{"path": "x", "artist": "A", "title": "T"}]
        vdj = Vdj([])
        jb = jukebox(vdj, [])
        with mock.patch.object(main.log, "info") as info:
            jb.probe_folders()
            jb.probe_folders()  # once per run
        self.assertEqual(vdj.searches[:4], ["children::0", "children::2", "children:geniusdj::2", "geniusdj:"])
        self.assertEqual(jb.status["folders"]["flag"], 2)
        self.assertEqual(jb.status["folders"]["root"], [["Local Music", "localmusic:"], ["GeniusDJ", "geniusdj:"]])
        self.assertEqual(jb.status["folders"]["genius"], {"path": "geniusdj:", "songs": 1, "subfolders": 0})
        self.assertTrue(info.called)

    def test_a_failed_probe_does_not_stop_the_tick(self):
        class Vdj(ListVdj):
            def children(self, path, flag=0, timeout=3):
                raise RuntimeError("connection lost")
        jb = jukebox(Vdj([]), [])
        with mock.patch.object(main.log, "info"):
            jb.probe_folders()
        self.assertIn("error", jb.status["folders"])


class RanOutWhileFull(unittest.TestCase):
    def test_says_so_before_the_runway_needs_a_song(self):
        # 0.3.x set it only when adding, so after a restart it read off until the next top-up
        now = time.time()
        cat = [s("a", lastplay=str(now - 60)), s("b", lastplay=str(now - 120))]
        vdj = ListVdj([s("now"), s("a")])
        jb = jukebox(vdj, cat, autopilot=True, runway=1)
        with mock.patch.object(main.log, "warning"):
            jb.top_up(vdj.automix(), now)
        self.assertEqual(vdj.adds, [])
        self.assertEqual(jb.status["ran_out"], "repeating")
        jb.catalogue.append(s("fresh"))
        jb.top_up(vdj.automix(), now)
        self.assertIsNone(jb.status["ran_out"])


class RequestPageStart(unittest.TestCase):
    def test_serves_the_book_on_its_port(self):
        import json, urllib.request
        jb = main.Jukebox(dict(main.DEFAULTS), None, vdj=FakeVdj(fail=0))
        with mock.patch.object(main.log, "info"):
            srv = main.start_request_page(jb, dict(main.DEFAULTS, request_port=0, request_networks="127.0.0.0/8"))
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/state", timeout=5) as r:
            self.assertEqual(json.load(r)["reason"], "closed")  # requests start closed

    def test_a_taken_port_means_no_page_not_no_jukebox(self):
        # review 2026-11-29: an OSError here used to end main() before jb.run(), music and all
        import socket
        taken = socket.socket()
        taken.bind(("0.0.0.0", 0))
        taken.listen()
        self.addCleanup(taken.close)
        jb = main.Jukebox(dict(main.DEFAULTS), None, vdj=FakeVdj(fail=0))
        with mock.patch.object(main.log, "error") as err:
            opts = dict(main.DEFAULTS, request_port=taken.getsockname()[1], request_networks="127.0.0.0/8")
            self.assertIsNone(main.start_request_page(jb, opts))
        err.assert_called_once()

    def test_a_bad_network_option_means_no_page(self):
        jb = main.Jukebox(dict(main.DEFAULTS), None, vdj=FakeVdj(fail=0))
        with mock.patch.object(main.log, "error") as err:
            self.assertIsNone(main.start_request_page(jb, dict(main.DEFAULTS, request_networks="house")))
        err.assert_called_once()


class StatusPage(unittest.TestCase):
    def test_it_knows_where_the_guest_pages_are(self):
        jb = main.Jukebox(dict(main.DEFAULTS, request_url="http://172.16.0.138:8842/"), None, vdj=FakeVdj(fail=0))
        snap = jb.snapshot()
        self.assertEqual((snap["request_port"], snap["request_url"]), (8842, "http://172.16.0.138:8842/"))
        for link in ("'welcome'", "'qr'", "request page"):
            self.assertIn(link, main.PAGE)
        self.assertNotIn("genius_watch", main.PAGE)  # one line now, not the 0.7 table


class Options(unittest.TestCase):
    def test_text_options_lose_stray_spaces_but_passwords_dont(self):
        import os, tempfile, json as j
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            self.addCleanup(os.unlink, f.name)
            j.dump({"request_url": " http://172.16.0.138:8842/ ", "guest_wifi_ssid": "Guest\n",
                    "portal_password": " pass word ", "catalogue": "   "}, f)
        opts = main.load_options(["--options", f.name])
        self.assertEqual(opts["request_url"], "http://172.16.0.138:8842/")
        self.assertEqual(opts["guest_wifi_ssid"], "Guest")
        self.assertEqual(opts["portal_password"], " pass word ")
        self.assertEqual(opts["catalogue"], main.DEFAULTS["catalogue"])  # blank keeps the default


class StatusPageGenre(unittest.TestCase):
    """The status page's genre picker: POST api/genre, from HA's ingress proxy only, JSON only."""

    def setUp(self):
        import threading
        self.jb = jukebox(ListVdj([]), [], genres=Genres.GENRES)
        self.srv = main.StatusServer(("127.0.0.1", 0), main.make_handler(self.jb))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def post(self, body, ctype="application/json", path="/api/genre"):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.request("POST", path, body=body.encode(), headers={"Content-Type": ctype})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def test_switches_the_genre(self):
        with mock.patch.object(main.log, "info"):
            status, data = self.post('{"genre": "Tech house"}')
        self.assertEqual((status, json.loads(data)), (200, {"ok": True, "genre": "Tech house"}))
        self.assertEqual(self.jb.opts["catalogue"], "mylists:/tech-house.subfolders")

    def test_refuses_an_unknown_genre_a_form_or_another_path(self):
        with mock.patch.object(main.log, "info"):
            self.assertEqual(self.post('{"genre": "polka"}')[0], 400)
            self.assertEqual(self.post("genre=Tech+house", "application/x-www-form-urlencoded")[0], 415)
            self.assertEqual(self.post('{"genre": "Tech house"}', path="/api/status")[0], 404)
            self.assertEqual(self.post("[" * 2000)[0], 400)
        self.assertEqual(self.jb.genre, "80s")

    def test_logo_upload_ingress_only_images_only(self):
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        from jukebox import logostore
        self.jb.logo = logostore.Logo(folder.name)
        jpeg = "\xff\xd8\xff\xe0" + "\x00" * 20
        with mock.patch.object(main.log, "info"):
            self.assertEqual(self.post("<svg/>", "image/svg+xml", path="/api/logo")[0], 415)
            self.assertEqual(self.post("<html>", "image/png", path="/api/logo")[0], 400)  # says PNG, isn't
            self.assertFalse(self.jb.status["logo"])
            status, data = self.post_bytes(jpeg.encode("latin-1"), "image/jpeg", "/api/logo")
            self.assertEqual((status, json.loads(data)["ok"], self.jb.status["logo"]), (200, True, True))
            self.assertEqual(self.post("", "image/png", path="/api/logo")[0], 200)  # empty: removed
            self.assertEqual(self.post_bytes(b"", "image/png", "/api/logo")[0], 200)   # Content-Length: 0 sent
        self.assertIsNone(self.jb.logo.get())

    def post_bytes(self, body, ctype, path):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.request("POST", path, body=body, headers={"Content-Type": ctype})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def test_the_page_has_the_picker(self):
        self.assertIn("api/genre", main.PAGE)
        self.assertIn('id="g"', main.PAGE)


if __name__ == "__main__":
    unittest.main()
