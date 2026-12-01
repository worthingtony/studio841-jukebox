"""Apple's catalogue search without the network: parsing, the query guard, the rate limit, the cache."""
import json, unittest
from jukebox import sources

# The fields Apple's search answers with (trimmed), as seen 2026-11-29
HIT = {"wrapperType": "track", "kind": "song", "trackId": 840431935, "artistName": "Whitney Houston",
       "trackName": "I Wanna Dance with Somebody (Who Loves Me)", "collectionName": "Whitney",
       "trackTimeMillis": 293000, "trackExplicitness": "notExplicit", "isStreamable": True}


class FakeHttp:
    def __init__(self, results):
        self.results, self.urls = results, []

    def __call__(self, url, timeout):
        self.urls.append(url)
        return json.dumps({"resultCount": len(self.results), "results": self.results}).encode()


class Apple(unittest.TestCase):
    def test_a_hit_becomes_a_song_virtualdj_can_play(self):
        s = sources.apple_song(HIT)
        self.assertEqual(s, {"id": "ap:840431935", "path": "netsearch://ap840431935", "artist": "Whitney Houston",
                             "title": "I Wanna Dance with Somebody (Who Loves Me)", "length": "4:53",
                             "album": "Whitney", "explicit": False, "source": "Apple Music"})
        self.assertTrue(sources.apple_song(dict(HIT, trackExplicitness="explicit"))["explicit"])

    def test_keeps_the_album_for_the_live_filter(self):
        self.assertEqual(sources.apple_song(dict(HIT, collectionName="Live at Wembley"))["album"], "Live at Wembley")

    def test_skips_what_is_not_a_streamable_song(self):
        for bad in (dict(HIT, kind="music-video"), dict(HIT, isStreamable=False), dict(HIT, trackId="12x"),
                    {k: v for k, v in HIT.items() if k != "trackId"}):
            self.assertIsNone(sources.apple_song(bad))

    def test_search_cleans_the_query_and_caches(self):
        http = FakeHttp([HIT, dict(HIT, kind="music-video")])
        apple = sources.AppleSearch(http=http)
        got = apple.search("  whitney\n  DANCE  ")
        self.assertEqual([s["id"] for s in got], ["ap:840431935"])
        self.assertIn("term=whitney+dance", http.urls[0])
        self.assertIn("country=US", http.urls[0])
        apple.search("Whitney dance")  # same query after cleaning: from the cache
        self.assertEqual(len(http.urls), 1)
        self.assertEqual(apple.get("ap:840431935")["artist"], "Whitney Houston")

    def test_short_or_empty_queries_ask_nothing(self):
        http = FakeHttp([HIT])
        apple = sources.AppleSearch(http=http)
        self.assertEqual(apple.search("a"), [])
        self.assertEqual(apple.search(None), [])
        self.assertEqual(http.urls, [])
        self.assertLessEqual(len(sources.clean_query("x" * 500)), sources.MAX_QUERY)

    def test_rate_limit_protects_apples_limit(self):
        apple = sources.AppleSearch(http=FakeHttp([HIT]), per_minute=2)
        apple.search("one", now=1000)
        apple.search("two", now=1001)
        with self.assertRaises(sources.Busy):
            apple.search("three", now=1002)
        apple.search("one", now=1003)  # cached: costs nothing
        apple.search("three", now=1061)

    def test_a_failed_search_is_busy_not_a_crash(self):
        def broken(url, timeout):
            raise OSError("network down")
        with self.assertRaises(sources.Busy):
            sources.AppleSearch(http=broken).search("whitney")

    def test_search_terms_for_virtualdj(self):
        song = {"artist": "Whitney Houston", "title": "I Wanna Dance with Somebody (Who Loves Me) [Remastered]"}
        self.assertEqual(sources.search_terms(song), "Whitney Houston I Wanna Dance with Somebody")


class Charts(unittest.TestCase):
    """Apple's chart feeds (0.9.0), in the two shapes Apple serves them (read 2026-11-30)."""
    MUSIC = {"feed": {"title": "Top Songs", "results": [
        {"id": "585972803", "kind": "songs", "artistName": "Mariah Carey", "name": "All I Want for Christmas Is You",
         "releaseDate": "1994-10-28"},
        {"id": "not-a-number", "kind": "songs", "artistName": "X", "name": "Y"},
        {"id": "123", "kind": "albums", "artistName": "X", "name": "An album"}]}}
    ITUNES = {"feed": {"title": {"label": "iTunes Store: Top Songs in Dance"}, "entry": [
        {"id": {"attributes": {"im:id": "6824538714"}}, "im:name": {"label": "BAD TIMES"},
         "im:artist": {"label": "Imael Angel & Cali Bee"}, "im:releaseDate": {"label": "2026-03-30T00:00:00-07:00"},
         "im:collection": {"im:name": {"label": "BAD TIMES - Single"}}}]}}

    def test_the_apple_music_feed(self):
        self.assertEqual(sources.parse_chart(self.MUSIC), [
            {"id": "ap:585972803", "path": "netsearch://ap585972803", "artist": "Mariah Carey",
             "title": "All I Want for Christmas Is You", "source": "Apple Music", "year": 1994}])

    def test_the_itunes_genre_feed(self):
        self.assertEqual(sources.parse_chart(self.ITUNES), [
            {"id": "ap:6824538714", "path": "netsearch://ap6824538714", "artist": "Imael Angel & Cali Bee",
             "title": "BAD TIMES", "source": "Apple Music", "album": "BAD TIMES - Single", "year": 2026}])

    def test_one_entry_is_not_a_list(self):
        one = {"feed": {"entry": self.ITUNES["feed"]["entry"][0]}}
        self.assertEqual(len(sources.parse_chart(one)), 1)

    def test_shapes_we_dont_know_give_no_songs(self):
        for data in (None, [], "x", {"feed": []}, {"feed": "x"}, {"feed": {"results": "x"}},
                     {"feed": {"results": ["x", 3, None, {"id": 5, "name": ["not", "a", "title"]}]}},
                     {"feed": {"entry": ["x", {"id": "x", "im:name": "x"}]}}):
            self.assertEqual(sources.parse_chart(data), [], data)

    def test_urls_and_names(self):
        self.assertEqual(sources.chart_url("US"), "https://rss.marketingtools.apple.com/api/v2/us/music/most-played/50/songs.json")
        self.assertEqual(sources.chart_url("GB", "dance"), "https://itunes.apple.com/gb/rss/topsongs/limit=50/genre=17/json")
        self.assertEqual((sources.chart_name(), sources.chart_name("r-and-b")), ("Top 50", "Top R&B"))

    def test_fetch_uses_the_given_http(self):
        asked = []

        def http(url, timeout):
            asked.append((url, timeout))
            return json.dumps(self.MUSIC).encode()
        self.assertEqual(len(sources.fetch_chart("US", http=http)), 1)
        self.assertEqual(asked[0][1], 8)


if __name__ == "__main__":
    unittest.main()
