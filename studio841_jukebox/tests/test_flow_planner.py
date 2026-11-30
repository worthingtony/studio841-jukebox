import random, unittest
from jukebox import flow, planner


def song(path, bpm=None, key=None):
    s = {"path": path}
    if bpm:
        s["bpm"] = str(60 / bpm)
    if key is not None:
        s["key"] = str(key)
    return s


class Flow(unittest.TestCase):
    def test_key_codes_match_what_virtualdj_shows_as_text(self):
        # 2026-10-25: Mr. V = Cm (4), Duice = G (23), Jonathan - Savage = A (13)
        self.assertEqual(flow.key_name(song("a", 128, 4)), "Cm")
        self.assertEqual(flow.key_name(song("b", 128, 23)), "G")
        self.assertEqual(flow.key_name(song("c", 128, 13)), "A")
        self.assertEqual(flow.camelot(song("a", 128, 4)), (5, "A"))
        self.assertEqual(flow.camelot(song("b", 128, 23)), (9, "B"))
        self.assertIsNone(flow.key(song("unanalysed", None, 0)))
        # 2026-10-26: Rick Astley - Never Gonna Give You Up = Ab (24); so 12 is Abm, 0 is unanalysed
        self.assertEqual(flow.key_name(song("d", 113, 24)), "Ab")
        self.assertEqual(flow.camelot(song("d", 113, 24)), (4, "B"))
        self.assertEqual(flow.key_name(song("e", 128, 12)), "Abm")
        self.assertEqual(flow.key_name(song("f", 128, 1)), "Am")
        self.assertIsNone(flow.key(song("g", 128, 0)))

    def test_key_score_on_the_camelot_wheel(self):
        cm, gm, eb, a = song("cm", 128, 4), song("gm", 128, 11), song("eb", 128, 19), song("a", 128, 13)
        self.assertEqual(flow.camelot(gm), (6, "A"))
        self.assertEqual(flow.camelot(eb), (5, "B"))
        self.assertEqual(flow.key_score(cm, cm), 1.0)
        self.assertEqual(flow.key_score(cm, gm), 0.9)    # neighbour
        self.assertEqual(flow.key_score(cm, eb), 0.8)    # relative major
        self.assertEqual(flow.key_score(cm, a), 0.0)

    def test_tempo_score_allows_half_and_double_time(self):
        self.assertEqual(flow.tempo_score(song("x", 128), song("y", 126)), 1.0)
        self.assertEqual(flow.tempo_score(song("x", 128), song("y", 64)), 1.0)
        self.assertEqual(flow.tempo_score(song("x", 128), song("y", 100)), 0.0)
        self.assertIsNone(flow.tempo_score(song("x", 128), song("y")))

    def test_fit(self):
        self.assertEqual(flow.fit(song("x", 128, 4), song("y", 127, 11)), "green")
        self.assertEqual(flow.fit(song("x", 128, 4), song("y", 95, 13)), "red")


class Planner(unittest.TestCase):
    def test_round_robin_layers(self):
        now = song("now", 128, 4)
        automix = [now, song("ann1"), song("fb1"), song("bob1"), song("fb2"), song("ann2"), song("fb3")]
        guest_of = {"ann1": "Ann", "bob1": "Bob", "ann2": "Ann"}
        # Cat's first pick: after every layer-0 pick (ann1, bob1), before Ann's second
        p = planner.insert_position(automix, song("cat1"), "Cat", guest_of, max_shift=0)
        self.assertEqual(p, 4)
        # Bob's second pick: after ann2 (layer 1)
        p = planner.insert_position(automix, song("bob2"), "Bob", guest_of, max_shift=0)
        self.assertEqual(p, 6)

    def test_never_before_start(self):
        automix = [song("now"), song("loaded-next")]
        self.assertEqual(planner.insert_position(automix, song("p"), "Ann", {}, start=2), 2)

    def test_flow_picks_the_better_slot_within_the_shift(self):
        now = song("now", 128, 4)                               # Cm 128
        automix = [now, song("far", 95, 13), song("near", 127, 11), song("end", 128, 4)]
        pick = song("pick", 128, 4)                              # Cm 128 - fits beside now/end
        p = planner.insert_position(automix, pick, "Ann", {}, max_shift=2)
        self.assertIn(p, (1, 3))
        self.assertNotEqual(p, 2)  # not wedged between the 95 BPM song and the 127

    def test_runway_and_fallback(self):
        automix = [song("now"), song("a")]
        self.assertEqual(planner.runway_short(automix, 1, 5), 4)
        cat = [song("c1", 128, 4), song("c2", 100, 13), song("a", 128, 4)]
        fb = planner.next_fallback(song("x", 128, 4), cat, exclude={"a"}, rng=random.Random(1), top=1)
        self.assertEqual(fb["path"], "c1")
        self.assertIsNone(planner.next_fallback(None, cat, exclude={"c1", "c2", "a"}))


    def test_recently_played_uses_virtualdjs_lastplay(self):
        now = 1_793_060_000
        cat = [{"path": "a", "lastplay": str(now - 3600)}, {"path": "b", "lastplay": str(now - 5 * 3600)},
               {"path": "c"}]
        self.assertEqual(planner.recently_played(cat, {"c": now - 60}, now, 3), {"a", "c"})
        self.assertEqual(planner.recently_played(cat, {}, now, 0), set())

    def test_fallbacks_space_artists_when_the_pool_allows(self):
        last = {"path": "now", "artist": "Cameo", "bpm": str(60 / 128), "key": "4"}
        cat = [dict(song("c1", 128, 4), artist="Cameo"), dict(song("m1", 100, 13), artist="Madonna")]
        fb = planner.next_fallback(last, cat, set(), rng=random.Random(1), top=1, avoid_artists={"cameo"})
        self.assertEqual(fb["path"], "m1")  # flows worse, but Cameo just played
        only = [dict(song("c1", 128, 4), artist="Cameo")]
        fb = planner.next_fallback(last, only, set(), top=1, avoid_artists={"cameo"})
        self.assertEqual(fb["path"], "c1")  # spacing gives way rather than leave a gap

    def test_featured_versions_count_as_the_same_artist(self):
        automix = [{"artist": "Pet Shop Boys feat. Years & Years"}]
        self.assertEqual(planner.recent_artists(automix, 3), {"pet shop boys"})

    def test_strict_spacing_returns_nothing_rather_than_an_artist_again(self):
        cat = [dict(song("c1", 128, 4), artist="Cameo")]
        self.assertIsNone(planner.next_fallback(None, cat, set(), avoid_artists={"cameo"}, strict=True))
        self.assertEqual(planner.next_fallback(None, cat, set(), avoid_artists={"cameo"})["path"], "c1")

    def test_recent_artists(self):
        automix = [{"artist": "A"}, {"artist": "b "}, {}, {"artist": "C"}]
        self.assertEqual(planner.recent_artists(automix, 3), {"b", "c"})

    def test_least_recent_repeats_the_song_played_longest_ago(self):
        # 2026-11-28: `party` had 8 songs and the runway ran dry at 12:48, so the music stopped
        now = 1_793_060_000
        cat = [{"path": "a", "lastplay": str(now - 600)}, {"path": "b", "lastplay": str(now - 3000)},
               {"path": "c", "lastplay": str(now - 2000)}, {"path": "q", "lastplay": str(now - 9000)}]
        played = {"c": now - 4000}  # VirtualDJ's lastplay is the later of the two
        self.assertEqual(planner.least_recent(cat, played, queued={"q"}, top=1)["path"], "b")
        self.assertIsNone(planner.least_recent(cat, {}, queued={"a", "b", "c", "q"}))

    def test_where_follows_the_audible_deck(self):
        # 2026-11-29 13:52-15:22: Automix played entry 6 of 7 while the app took the top for it
        automix = [song("lisa"), song("kim"), song("stacey"), song("paul"), song("pointer"), song("donna"), song("psb")]
        decks = {"1": {"loaded": True, "audible": True, "path": "donna"}, "2": {"loaded": False}}
        ahead, offset, skipped = planner.where(automix, decks)
        self.assertEqual(([s["path"] for s in ahead], offset, skipped), (["donna", "psb"], 5, 5))
        self.assertEqual(planner.where(automix, {})[1:], (0, 0))                       # nothing playing
        self.assertEqual(planner.where(automix, {"1": {"loaded": True, "audible": False, "path": "donna"}})[1:],
                         (0, 0))                                                        # loaded, silent
        crossfade = {"1": {"loaded": True, "audible": True, "path": "kim"},
                     "2": {"loaded": True, "audible": True, "path": "stacey"}}
        self.assertEqual(planner.where(automix, crossfade)[1], 1)                      # the outgoing song

    def test_where_when_the_song_playing_has_left_the_list(self):
        # 2026-11-29 15:25: Lisa Stansfield playing on deck 1, already gone from the list
        automix = [song("kim"), song("stacey")]
        decks = {"1": {"loaded": True, "audible": True, "path": "lisa", "artist": "Lisa Stansfield",
                       "title": "All Around the World", "pos": 0.5}}
        ahead, offset, skipped = planner.where(automix, decks)
        self.assertEqual(([s["path"] for s in ahead], offset, skipped), (["lisa", "kim", "stacey"], -1, 0))
        self.assertEqual(ahead[0]["title"], "All Around the World")

    def test_requests_soon_flow_moves_a_pick_one_slot_at_most(self):
        # Tony, 2026-11-29: "put requests somewhere soon"
        self.assertEqual(planner.MAX_SHIFT, 1)

    def test_main_artist(self):
        self.assertEqual(planner.main_artist("Whitney Houston & David Solomon"), "Whitney Houston")
        self.assertEqual(planner.main_artist("Calum Scott feat. Whitney Houston"), "Calum Scott")
        self.assertEqual(planner.main_artist("Earth, Wind & Fire"), "Earth, Wind & Fire")  # a band, not a list
        self.assertEqual(planner.main_artist(None), "")

    def test_wider_songs_are_by_the_artist_and_not_karaoke(self):
        ok = lambda artist, title, who="Pet Shop Boys": planner.wider_ok({"path": "netsearch://ap1", "artist": artist, "title": title}, who)
        self.assertTrue(ok("Pet Shop Boys", "West End Girls"))
        self.assertTrue(ok("Pet Shop Boys & Dusty Springfield", "What Have I Done to Deserve This?"))
        self.assertTrue(ok("Madonna", "Live to Tell", "Madonna"))                 # "Live" in a title is fine
        self.assertFalse(ok("Pet Shop Boys", "West End Girls (Live at Wembley)"))
        self.assertFalse(ok("Karaoke Hits Band", "West End Girls (Karaoke Version)"))
        self.assertFalse(ok("Pet Shop Boys", "West End Girls - Instrumental"))
        self.assertFalse(ok("The Party Band", "West End Girls (Made Famous by Pet Shop Boys)"))
        self.assertFalse(ok("Prince Royce", "Darte un Beso", "Prince"))           # another artist
        self.assertFalse(planner.wider_ok({"artist": "Pet Shop Boys", "title": "x"}, "Pet Shop Boys"))  # no path

    def test_is_live(self):
        # 2026-11-29: party's Generation X song was the BBC concert recording, by its title, remix and album
        gx = {"artist": "Generation X", "title": "Dancing with Myself (Bbc in Concert: Live at Paris Theatre, 1 January 1981)",
              "remix": "Bbc in Concert: Live at Paris Theatre, 1 January 1981", "album": "Bbc in Concert (1 January 1981)"}
        self.assertTrue(planner.is_live(gx))
        self.assertTrue(planner.is_live({"title": "It's a Sin", "album": "Discovery (Live in Rio)"}))
        self.assertTrue(planner.is_live({"title": "Bad Girls", "remix": "Live"}))
        self.assertTrue(planner.is_live({"title": "Heart (Live Version)"}))
        self.assertTrue(planner.is_live({"title": "Layla", "album": "Unplugged"}))
        for not_live in ({"title": "Live to Tell"}, {"title": "Live and Let Die"}, {"title": "Kids in America"},
                         {"title": "Alive", "album": "Alive"}, {"title": "Axis", "remix": "Clean [Quick Mix]"}):
            self.assertFalse(planner.is_live(not_live), not_live)

    def test_quick_mixes(self):
        axis = {"title": "Axis", "remix": "Clean [Quick Mix]"}
        self.assertTrue(planner.is_quick_mix(axis))
        self.assertTrue(planner.hidden(axis))
        self.assertFalse(planner.hidden(axis, quick_mixes=True))
        self.assertTrue(planner.hidden({"title": "Heart (Live Version)"}, quick_mixes=True))  # live: always
        self.assertFalse(planner.is_quick_mix({"title": "Never Ever", "remix": "Brian Power Club Mix [Single]"}))

    def test_song_key_is_one_song_across_versions(self):
        a = {"artist": "Prince", "title": "Kiss"}
        self.assertEqual(planner.song_key(a), planner.song_key({"artist": "prince", "title": "Kiss (Remastered)"}))

    def test_fallback_skips_another_version_and_favours_the_catalogue(self):
        last = song("x", 128, 4)
        cat = [dict(song("c1", 128, 4), artist="A", title="One"), dict(song("w1", 128, 4), artist="B", title="Two")]
        fb = planner.next_fallback(last, cat, set(), top=1, favour={"c1"})
        self.assertEqual(fb["path"], "c1")   # equal flow: the curated song wins
        fb = planner.next_fallback(last, cat, set(), top=1, exclude_keys={planner.song_key(cat[0])})
        self.assertEqual(fb["path"], "w1")   # c1's song is queued under another path

    def test_first_free_slot_skips_a_song_already_loaded(self):
        automix = [song("now"), song("next"), song("after")]
        decks = {"1": {"loaded": True, "path": "now"}, "2": {"loaded": True, "path": "next"}}
        self.assertEqual(planner.first_free(automix, decks), 2)
        decks["2"] = {"loaded": True, "path": "something else"}
        self.assertEqual(planner.first_free(automix, decks), 1)
        self.assertEqual(planner.first_free(automix, {}), 1)


if __name__ == "__main__":
    unittest.main()
