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


if __name__ == "__main__":
    unittest.main()
