"""The request page over real HTTP on localhost, against a RequestBook with no VirtualDJ."""
import http.client, json, threading, unittest
from unittest import mock
from jukebox import guests, requestpage

CAT = [{"path": "netsearch://p1", "artist": "Cameo", "title": "Candy", "length": "05:00"},
       {"path": "netsearch://p2", "artist": "Madonna", "title": "Holiday"}]


class Page(unittest.TestCase):
    def serve(self, networks="127.0.0.0/8", wait=2, phones="", qr=None, logo=None):
        self.book = guests.RequestBook()
        self.book.set_catalogue(CAT)
        self.book.set_open(True)
        self.book.update([{"path": "now", "artist": "A", "title": "B"}], {}, connected=True, automix_on=True)
        handler = requestpage.make_handler(self.book, requestpage.parse_networks(networks), wait=wait,
                                           phones=requestpage.parse_networks(phones), qr=qr, logo=logo)
        self.srv = requestpage.RequestServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def pick(self, song, name, **headers):
        body = json.dumps({"song": song, "name": name}).encode()
        return self.request("POST", "/api/pick", body, dict({"Content-Type": "application/json"}, **headers))

    def test_only_the_allowed_networks(self):
        self.serve(networks="172.16.0.0/24")
        r, _ = self.request("GET", "/")
        self.assertEqual(r.status, 403)

    def test_page_headers(self):
        self.serve()
        r, body = self.request("GET", "/")
        self.assertEqual(r.status, 200)
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        self.assertNotIn("Python", r.getheader("Server") or "")
        self.assertNotIn(b"<script>", body)  # the CSP allows no inline script
        for path in ("/app.js", "/app.css"):
            self.assertEqual(self.request("GET", path)[0].status, 200)
        self.assertEqual(self.request("GET", "/nope")[0].status, 404)
        self.assertEqual(self.request("GET", "/api/status")[0].status, 404)  # the admin status isn't here

    def test_songs_and_state_carry_no_paths(self):
        self.serve()
        r, body = self.request("GET", "/api/songs")
        songs = json.loads(body)
        self.assertEqual([s["title"] for s in songs], ["Candy", "Holiday"])
        self.assertNotIn(b"netsearch", body)
        r, body = self.request("GET", "/api/state?t=1")
        self.assertEqual(json.loads(body)["open"], True)

    def test_a_pick_that_is_placed(self):
        self.serve()
        sid = guests.song_id("netsearch://p1")

        def loop():  # the service loop's part
            for _ in range(50):
                picks = self.book.take()
                if picks:
                    automix = [{"path": "now", "length": "04:00"}, CAT[0]]
                    self.book.placed(picks[0], automix, {})
                    return
                threading.Event().wait(0.02)
        threading.Thread(target=loop, daemon=True).start()
        r, body = self.pick(sid, "Ann")
        self.assertEqual(r.status, 200, body)
        self.assertEqual(json.loads(body), {"ok": True, "position": 1, "wait": 120})

    def test_a_pick_not_placed_in_time_is_still_on_its_way(self):
        self.serve(wait=0.1)
        r, body = self.pick(guests.song_id("netsearch://p2"), "Ann")
        self.assertEqual((r.status, json.loads(body)), (202, {"ok": True, "pending": True}))

    def test_refused_picks_say_why(self):
        self.serve()
        r, body = self.pick("unknown", "Ann")
        self.assertEqual(r.status, 400)
        self.assertEqual(json.loads(body)["error"], "song")
        self.assertEqual(json.loads(body)["message"], guests.MESSAGES["song"])
        self.book.set_open(False)
        r, body = self.pick(guests.song_id("netsearch://p1"), "Ann")
        self.assertEqual((r.status, json.loads(body)["error"]), (409, "closed"))

    def test_malformed_posts(self):
        self.serve()
        r, _ = self.request("POST", "/api/pick", b"song=x", {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(r.status, 415)
        r, _ = self.request("POST", "/api/pick", b"{" * 5000, {"Content-Type": "application/json"})
        self.assertEqual(r.status, 413)
        r, _ = self.request("POST", "/api/pick", b"{not json", {"Content-Type": "application/json"})
        self.assertEqual(r.status, 400)
        r, _ = self.request("POST", "/api/pick", b"[1]", {"Content-Type": "application/json"})
        self.assertEqual(r.status, 400)
        r, _ = self.request("POST", "/api/pick", b"[" * 1000, {"Content-Type": "application/json"})
        self.assertEqual(r.status, 400)  # too deep for json: RecursionError, not a dead thread
        r, _ = self.request("POST", "/api/songs", b"{}", {"Content-Type": "application/json"})
        self.assertEqual(r.status, 404)

    def test_another_origin_cannot_post(self):
        self.serve()
        r, _ = self.pick(guests.song_id("netsearch://p1"), "Ann", Origin="http://evil.example")
        self.assertEqual(r.status, 403)
        self.assertEqual(self.book.take(), [])

    def test_search_answers_without_paths(self):
        self.serve()
        r, body = self.request("GET", "/api/search?q=whitney")
        self.assertEqual(json.loads(body), {"results": [], "off": True})  # no source in this book

        class Source:
            def search(s, q):
                return [{"id": "ap:1", "path": "netsearch://ap1", "artist": "Whitney Houston", "title": q, "explicit": True}]

            def get(s, sid):
                return None
        self.book.source = Source()
        r, body = self.request("GET", "/api/search?q=" + "w%20" * 100)
        res = json.loads(body)["results"]
        self.assertEqual((r.status, res[0]["id"], res[0]["explicit"]), (200, "ap:1", True))
        self.assertLessEqual(len(res[0]["title"]), 200)
        self.assertNotIn(b"netsearch", body)
        self.assertTrue(json.loads(self.request("GET", "/api/state")[1])["search"])

    def test_suggested(self):
        self.serve()
        self.book.set_suggestions([{"path": "netsearch://ap10", "artist": "Pet Shop Boys", "title": "West End Girls"}])
        r, body = self.request("GET", "/api/suggested")
        self.assertEqual((r.status, [s["title"] for s in json.loads(body)]), (200, ["West End Girls"]))
        self.assertNotIn(b"netsearch", body)

    def test_charts(self):
        self.serve()
        self.book.set_charts({"iTunes Charts": [{"path": "netsearch://ap1", "artist": "A", "title": "One"}], "Empty": []})
        r, body = self.request("GET", "/api/charts")
        self.assertEqual([c["name"] for c in json.loads(body)], ["iTunes Charts"])
        self.assertNotIn(b"netsearch", body)

    def test_a_rebound_name_is_refused(self):
        self.serve()
        r, _ = self.request("GET", "/api/state", headers={"Host": "attacker.example.com"})
        self.assertEqual(r.status, 403)
        for host in ("172.16.0.138:8842", "homeassistant.internal:8842", "jukebox", "[::1]:8842"):
            self.assertTrue(requestpage.local_host(host), host)
        for host in ("", None, "evil.com", "jukebox.example.org:8842"):
            self.assertFalse(requestpage.local_host(host), host)

    def test_connections_are_capped(self):
        import socket
        self.serve()
        self.srv.slots = threading.BoundedSemaphore(1)
        port = self.srv.server_address[1]
        held = socket.create_connection(("127.0.0.1", port))  # opens, sends nothing
        self.addCleanup(held.close)
        threading.Event().wait(0.2)
        extra = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.addCleanup(extra.close)
        extra.sendall(b"GET /api/state HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        try:
            answer = extra.recv(100)
        except ConnectionResetError:  # closed while the request was unread
            answer = b""
        self.assertEqual(answer, b"")  # closed without an answer
        held.close()
        threading.Event().wait(0.3)
        self.assertEqual(self.request("GET", "/api/state")[0].status, 200)  # the slot came back

    def test_qr_card_for_the_house_lan_only(self):
        self.serve(qr=("Studio Guest", "secret-pass", ""))
        r, body = self.request("GET", "/qr")
        self.assertEqual(r.status, 200)
        self.assertIn(b"Studio Guest", body)
        self.assertIn(b"http://127.0.0.1:", body)  # the page address, from the Host it was opened with
        self.assertIn(b"secret-pass", body)  # the portal password, printed for the card
        self.assertFalse(json.loads(self.request("GET", "/api/state")[1])["phone"])

    def test_welcome_for_phones_and_kiosks(self):
        for phones in ("", "127.0.0.0/8"):
            self.serve(phones=phones)
            r, body = self.request("GET", "/welcome")
            self.assertEqual(r.status, 200)
            self.assertIn(b"Request a song", body)
            self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
        self.book.set_open(False)
        self.assertNotIn(b"Request a song", self.request("GET", "/welcome")[1])

    def test_welcome_only_for_the_allowed_networks(self):
        self.serve(networks="172.16.0.0/24")
        self.assertEqual(self.request("GET", "/welcome")[0].status, 403)

    def test_phones_get_no_qr_card_and_their_own_cap(self):
        self.serve(phones="127.0.0.0/8", qr=("Studio Guest", "secret-pass", ""))
        self.assertEqual(self.request("GET", "/qr")[0].status, 404)
        self.assertTrue(json.loads(self.request("GET", "/api/state")[1])["phone"])
        self.book.max_per_phone = 1
        r, body = self.pick(guests.song_id("netsearch://p1"), "Ann")  # placed by no loop: pending after wait
        r, body = self.pick(guests.song_id("netsearch://p2"), "Bob")
        self.assertEqual((r.status, json.loads(body)["error"]), (409, "device"))

    def test_the_logo_only_when_there_is_one(self):
        import tempfile
        from jukebox import logostore
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        logo = logostore.Logo(folder.name)
        self.serve(logo=logo)
        self.assertEqual(self.request("GET", "/logo")[0].status, 404)
        for path in ("/", "/welcome", "/qr"):
            self.assertNotIn(b'src="logo"', self.request("GET", path)[1], path)
        logo.save(b"\xff\xd8\xff\xe0" + b"\x00" * 20)
        r, body = self.request("GET", "/logo")
        self.assertEqual((r.status, r.getheader("Content-Type"), body[:3]), (200, "image/jpeg", b"\xff\xd8\xff"))
        for path in ("/", "/welcome", "/qr"):
            self.assertIn(b'src="logo"', self.request("GET", path)[1], path)

    def test_a_client_going_away_is_not_an_error(self):
        import io, sys
        self.serve()
        for exc, printed in ((ConnectionResetError(104, "reset"), False), (BrokenPipeError(), False),
                             (ValueError("a real bug"), True)):
            err = io.StringIO()
            try:
                raise exc
            except Exception:
                with mock.patch.object(sys, "stderr", err):
                    self.srv.handle_error(None, ("192.168.22.141", 53983))
            self.assertEqual(bool(err.getvalue()), printed, exc)

    def test_parse_networks(self):
        nets = requestpage.parse_networks("172.16.0.0/24, 192.168.22.0/24")
        self.assertTrue(requestpage.allowed("172.16.0.50", nets))
        self.assertTrue(requestpage.allowed("192.168.22.9", nets))
        self.assertFalse(requestpage.allowed("172.30.32.2", nets))
        self.assertFalse(requestpage.allowed("not an ip", nets))
        with self.assertRaises(ValueError):
            requestpage.parse_networks("172.16.0.0/33")


if __name__ == "__main__":
    unittest.main()
