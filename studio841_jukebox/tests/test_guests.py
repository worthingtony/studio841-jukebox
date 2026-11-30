"""Guest picks without VirtualDJ or HTTP: the rules the request page enforces."""
import unittest
from jukebox import guests


def song(path, artist="Artist", title=None, length=None):
    s = {"path": path, "artist": artist, "title": title or path}
    if length is not None:
        s["length"] = length
    return s


CAT = [song("p1", "Cameo", "Candy"), song("p2", "Madonna", "Holiday"), song("p3", "Prince", "Kiss"),
       song("p4", "Chic", "Le Freak"), song("p5", "Abba", "Dancing Queen")]


def book(**kw):
    b = guests.RequestBook(**dict({"max_per_name": 2, "max_guest_picks": 10}, **kw))
    b.set_catalogue(CAT)
    b.set_open(True)
    b.update([song("now")], {}, connected=True, automix_on=True)
    return b


def sid(path):
    return guests.song_id(path)


class Names(unittest.TestCase):
    def test_clean_name(self):
        self.assertEqual(guests.clean_name("  Ann  "), "Ann")
        self.assertEqual(guests.clean_name("Mary  Jo"), "Mary Jo")
        self.assertEqual(guests.clean_name("O'Neil-Smith"), "O'Neil-Smith")
        self.assertEqual(guests.clean_name("Zoë"), "Zoë")
        for bad in ("", "   ", "x" * 21, "<b>", "a\nb", "a\x00", 42, None, "Ann;drop", "Ann2", "..."):
            self.assertIsNone(guests.clean_name(bad), repr(bad))

    def test_name_key_ignores_case_spacing_and_punctuation(self):
        self.assertEqual(guests.name_key("Mary  JO"), guests.name_key("mary jo"))
        # review 2026-11-29: "Al", "Al." and "A-l" were three guests, each with 2 slots
        self.assertEqual({guests.name_key(n) for n in ("Al", "Al.", "A-l", "a l", "AL'")}, {"al"})


class Lengths(unittest.TestCase):
    def test_length_forms(self):
        self.assertEqual(guests.length_seconds({"length": "03:21"}), 201)
        self.assertEqual(guests.length_seconds({"length": "1:02:03"}), 3723)
        self.assertEqual(guests.length_seconds({"length": "201.4"}), 201)
        for unknown in ({}, {"length": ""}, {"length": "abc"}, {"length": "0"}, {"length": "-5"}):
            self.assertEqual(guests.length_seconds(unknown), guests.DEFAULT_LENGTH, unknown)

    def test_wait_counts_what_is_left_of_now_playing_and_the_songs_ahead(self):
        automix = [song("now", length="4:00"), song("a", length="3:00"), song("b", length="2:00"), song("c")]
        self.assertEqual(guests.wait_seconds(automix, 1, 0.75), 60)
        self.assertEqual(guests.wait_seconds(automix, 3, 0.75), 60 + 180 + 120)
        self.assertEqual(guests.wait_seconds(automix, 1, None), 120)  # position unknown: half

    def test_now_position_comes_from_the_deck_playing_the_top_song(self):
        automix = [song("now"), song("next")]
        decks = {"1": {"loaded": True, "path": "next", "pos": 0.0}, "2": {"loaded": True, "path": "now", "pos": 0.4}}
        self.assertEqual(guests.now_position(automix, decks), 0.4)
        self.assertIsNone(guests.now_position(automix, {}))


class Submit(unittest.TestCase):
    def test_a_good_pick_is_pending_until_placed(self):
        b = book()
        pick, err = b.submit(sid("p1"), "Ann")
        self.assertIsNone(err)
        self.assertEqual((pick.name, pick.song["path"]), ("Ann", "p1"))
        self.assertEqual(b.take(), [pick])
        self.assertTrue(next(s for s in b.songs_view() if s["id"] == sid("p1"))["queued"])

    def test_refusals(self):
        b = book()
        self.assertEqual(b.submit("nope", "Ann")[1], "song")
        self.assertEqual(b.submit(sid("p1"), "<script>")[1], "name")
        b.submit(sid("p1"), "Ann")
        self.assertEqual(b.submit(sid("p1"), "Bob")[1], "queued")       # pending already
        b.update([song("now"), song("p2")], {}, connected=True, automix_on=True)
        self.assertEqual(b.submit(sid("p2"), "Bob")[1], "queued")       # in Automix already
        self.assertEqual(b.submit(sid("now"), "Bob")[1], "song")        # not in the catalogue

    def test_closed_or_off(self):
        b = book()
        b.set_open(False)
        self.assertEqual(b.submit(sid("p1"), "Ann")[1], "closed")
        self.assertEqual(b.state()["reason"], "closed")
        b.set_open(True)
        b.update([], {}, connected=False, automix_on=None)
        self.assertEqual(b.submit(sid("p1"), "Ann")[1], "off")
        self.assertEqual(b.state()["reason"], "off")
        b.update([song("now")], {}, connected=True, automix_on=False)  # Tony is DJing by hand
        self.assertEqual(b.submit(sid("p1"), "Ann")[1], "off")
        self.assertIsNone(b.state()["now"])  # the top of a stopped list isn't playing (2026-11-29)

    def test_per_name_limit_counts_pending_and_queued_not_playing(self):
        b = book()
        p1, _ = b.submit(sid("p1"), "Ann")
        b.take()
        b.placed(p1, [song("now"), song("p1")], {})
        b.submit(sid("p2"), "ann")                                         # same name, other case
        self.assertEqual(b.submit(sid("p3"), "ANN")[1], "limit")
        self.assertIsNone(b.submit(sid("p3"), "Bob")[1])
        # Ann's first pick starts playing: it no longer counts against her
        b.update([song("p1"), song("x")], {}, connected=True, automix_on=True)
        self.assertIsNone(b.submit(sid("p4"), "Ann")[1])

    def test_a_phone_has_its_own_cap(self):
        # 0.3.0 left this out ("every LAN device is a kiosk"); phones on the jukebox Wi-Fi need it
        b = book(max_per_name=5, max_per_phone=2)
        self.assertIsNone(b.submit(sid("p1"), "Ann", device="192.168.23.10")[1])
        self.assertIsNone(b.submit(sid("p2"), "Bob", device="192.168.23.10")[1])  # another name, same phone
        self.assertEqual(b.submit(sid("p3"), "Cat", device="192.168.23.10")[1], "device")
        self.assertIsNone(b.submit(sid("p3"), "Cat", device="192.168.23.11")[1])
        self.assertIsNone(b.submit(sid("p4"), "Dee")[1])                           # the kiosk: no per-device cap

    def test_kiosk_wide_cap(self):
        b = book(max_guest_picks=2)
        b.submit(sid("p1"), "Ann")
        b.submit(sid("p2"), "Bob")
        self.assertEqual(b.submit(sid("p3"), "Cat")[1], "full")

    def test_rate_limit(self):
        b = book(max_per_name=10, rate=(2, 60))
        self.assertIsNone(b.submit(sid("p1"), "Ann", now=1000)[1])
        self.assertIsNone(b.submit(sid("p2"), "Bob", now=1001)[1])
        self.assertEqual(b.submit(sid("p3"), "Cat", now=1002)[1], "busy")
        self.assertIsNone(b.submit(sid("p3"), "Cat", now=1061)[1])

    def test_submit_wakes_the_loop(self):
        woken = []
        b = book(on_submit=lambda: woken.append(1))
        b.submit(sid("p1"), "Ann")
        self.assertEqual(woken, [1])


class Placed(unittest.TestCase):
    def test_placed_reports_position_and_wait_and_names_the_guest(self):
        b = book()
        pick, _ = b.submit(sid("p3"), "Ann")
        b.take()
        automix = [song("now", length="4:00"), song("fb1", length="3:00"), song("p3", "Prince", "Kiss")]
        decks = {"1": {"loaded": True, "path": "now", "pos": 0.5}}
        b.placed(pick, automix, decks)
        self.assertTrue(pick.done.is_set())
        self.assertEqual(pick.result, {"ok": True, "position": 2, "wait": 120 + 180})
        self.assertEqual(b.guest_of(), {"p3": guests.name_key("Ann")})
        self.assertEqual(b.take(), [])
        st = b.state()
        self.assertEqual([q.get("name") for q in st["queue"]], [None, "Ann"])
        self.assertEqual(st["queue"][1]["wait"], 300)
        self.assertNotIn("path", str(st))  # library paths never reach the page

    def test_failed_pick_tells_the_guest_and_frees_the_slot(self):
        b = book()
        pick, _ = b.submit(sid("p1"), "Ann")
        b.failed(pick, "failed")
        self.assertEqual(pick.result, {"ok": False, "error": "failed"})
        self.assertEqual(b.take(), [])
        self.assertIsNone(b.submit(sid("p1"), "Ann")[1])

    def test_a_played_pick_is_forgotten(self):
        b = book()
        pick, _ = b.submit(sid("p1"), "Ann")
        b.take()
        b.placed(pick, [song("now"), song("p1")], {})
        b.update([song("p1")], {}, connected=True, automix_on=True)
        self.assertEqual(b.state()["now"]["name"], "Ann")
        b.update([song("later")], {}, connected=True, automix_on=True)
        self.assertEqual(b.guest_of(), {})

    def test_turning_off_fails_what_is_still_pending(self):
        b = book()
        pick, _ = b.submit(sid("p1"), "Ann")
        b.update([], {}, connected=False, automix_on=None)
        self.assertEqual(pick.result, {"ok": False, "error": "off"})
        self.assertEqual(b.take(), [])


class FakeSource:
    name = "Apple Music"

    def __init__(self, songs, busy=False):
        self.found, self.busy, self.queries = {s["id"]: s for s in songs}, busy, []

    def search(self, q):
        self.queries.append(q)
        if self.busy:
            raise guests.sources.Busy("rate limit")
        return list(self.found.values())

    def get(self, sid):
        return self.found.get(sid)


APPLE = [{"id": "ap:1", "path": "netsearch://ap1", "artist": "Whitney Houston", "title": "I Wanna Dance", "explicit": False},
         {"id": "ap:2", "path": "netsearch://ap2", "artist": "Cardi B", "title": "Up", "explicit": True},
         {"id": "ap:3", "path": "p2", "artist": "Madonna", "title": "Holiday", "explicit": False},
         {"id": "ap:4", "path": "netsearch://ap4", "artist": "Prince", "title": "Kiss (Remastered)", "explicit": False}]


class OpenSearch(unittest.TestCase):
    def test_results_carry_ids_not_paths_and_prefer_the_catalogue_entry(self):
        b = book(source=FakeSource(APPLE))
        res = b.search("whitney")
        # Holiday by path and Kiss by artist and title are the catalogue's own songs
        self.assertEqual([r["id"] for r in res["results"]], ["ap:1", "ap:2", sid("p2"), sid("p3")])
        self.assertTrue(res["results"][1]["explicit"])  # shown, and allowed (Tony, 2026-11-29)
        self.assertNotIn("netsearch", str(res))

    def test_any_song_found_can_be_picked(self):
        b = book(source=FakeSource(APPLE))
        b.search("whitney")
        pick, err = b.submit("ap:1", "Ann")
        self.assertIsNone(err)
        self.assertEqual(pick.song["path"], "netsearch://ap1")
        self.assertEqual(b.submit("ap:1", "Bob")[1], "queued")
        self.assertIsNone(b.submit("ap:2", "Bob")[1])  # explicit is fine, no approval
        self.assertEqual(b.submit("ap:999", "Cat")[1], "song")  # never shown to anyone

    def test_the_same_song_from_another_path_counts_as_queued(self):
        b = book(source=FakeSource([{"id": "ap:7", "path": "netsearch://ap7", "artist": "Cameo", "title": "Candy"}]))
        b.update([song("now"), song("p1", "Cameo", "Candy")], {}, connected=True, automix_on=True)
        b.search("candy")
        self.assertEqual(b.submit("ap:7", "Ann")[1], "queued")

    def test_live_versions_are_left_out(self):
        live = {"id": "ap:9", "path": "netsearch://ap9", "artist": "Whitney Houston", "title": "I Will Always Love You",
                "album": "Live at the Concert for a New South Africa"}
        b = book(source=FakeSource([live] + APPLE[:1]))
        self.assertEqual([r["id"] for r in b.search("whitney")["results"]], ["ap:1"])

    def test_busy_or_off(self):
        self.assertEqual(book(source=FakeSource(APPLE, busy=True)).search("x y"), {"results": [], "busy": True})
        self.assertEqual(book().search("whitney"), {"results": [], "off": True})


class Suggestions(unittest.TestCase):
    WIDER = [song("netsearch://ap10", "Pet Shop Boys", "West End Girls"), song("netsearch://ap11", "Stacey Q", "We Connect")]

    def test_view_in_order_with_ids_not_paths(self):
        b = book()
        b.set_suggestions(self.WIDER)
        view = b.suggestions_view()
        self.assertEqual([v["title"] for v in view], ["West End Girls", "We Connect"])
        self.assertEqual(set(view[0]), {"id", "artist", "title", "queued"})
        self.assertNotIn("netsearch", str(view))

    def test_a_suggestion_can_be_picked_even_after_the_list_moved_on(self):
        b = book()
        b.set_suggestions(self.WIDER)
        b.set_suggestions([])  # the song playing changed
        pick, err = b.submit(sid("netsearch://ap10"), "Ann")
        self.assertIsNone(err)
        self.assertEqual(pick.song["title"], "West End Girls")


class Views(unittest.TestCase):
    def test_songs_view_sorted_with_ids_not_paths(self):
        view = book().songs_view()
        self.assertEqual([s["artist"] for s in view], ["Abba", "Cameo", "Chic", "Madonna", "Prince"])
        self.assertEqual(set(view[0]), {"id", "artist", "title", "queued"})
        self.assertEqual(view[0]["id"], sid("p5"))

    def test_song_id_is_stable_and_opaque(self):
        self.assertEqual(guests.song_id("p1"), guests.song_id("p1"))
        self.assertNotIn("p1", guests.song_id("p1"))
        self.assertRegex(guests.song_id("netsearch://ap123"), r"^[0-9a-f]{16}$")


if __name__ == "__main__":
    unittest.main()
