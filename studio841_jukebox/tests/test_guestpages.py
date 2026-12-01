"""The guest Wi-Fi's card (/qr) and welcome page (/welcome), without segno (the tests run stdlib-only)."""
import unittest
from jukebox import guestpages, guests


class Wifi(unittest.TestCase):
    def test_payload_escapes_the_special_characters(self):
        self.assertEqual(guestpages.wifi_payload("Studio 841", 'a;b,c:d"e\\f'),
                         'WIFI:T:WPA;S:Studio 841;P:a\\;b\\,c\\:d\\"e\\\\f;;')

    def test_an_open_network_has_no_password(self):
        self.assertEqual(guestpages.wifi_payload("Guest; Wi-Fi"), "WIFI:T:nopass;S:Guest\\; Wi-Fi;;")


class Card(unittest.TestCase):
    def test_three_steps_with_the_portal_password_in_print(self):
        html = guestpages.card("Studio Guest", "disco<ball>", "http://172.16.0.138:8842/")
        for text in ("Scan to join our Wi\u2011Fi", "Studio Guest", "Type this password when asked",
                     "Already on our Wi\u2011Fi?", "disco&lt;ball&gt;"):
            self.assertIn(text, html)
        self.assertNotIn("disco<ball>", html)  # escaped

    def test_no_password_leaves_a_line_to_write_it_on(self):
        html = guestpages.card("Studio Guest", "", "http://x/")
        self.assertIn("qr-blank", html)

    def test_without_a_wifi_only_the_page_code(self):
        html = guestpages.card("", "secret", "http://x/")
        self.assertIn("Scan to request songs", html)
        self.assertNotIn("Scan to join our Wi\u2011Fi", html)
        self.assertNotIn("secret", html)


class Welcome(unittest.TestCase):
    def test_open_offers_the_jukebox(self):
        state = {"open": True, "reason": None, "now": {"artist": "Cameo", "title": "Candy & <Co>"}}
        html = guestpages.welcome(state, guests.MESSAGES)
        self.assertIn("You're online", html)
        self.assertIn('href="/">Request a song', html)
        self.assertIn("Candy &amp; &lt;Co&gt; by Cameo", html)
        self.assertNotIn("<script", html)

    def test_closed_says_why_and_offers_nothing(self):
        for reason in ("closed", "off"):
            html = guestpages.welcome({"open": False, "reason": reason, "now": None}, guests.MESSAGES)
            self.assertIn("You're online", html)
            self.assertIn(guests.MESSAGES[reason], html)
            self.assertNotIn("Request a song", html)


if __name__ == "__main__":
    unittest.main()
