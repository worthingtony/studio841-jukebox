"""The /qr page's Wi-Fi payload and page, without segno (the tests run stdlib-only)."""
import unittest
from jukebox import qrcards


class Wifi(unittest.TestCase):
    def test_payload_escapes_the_special_characters(self):
        self.assertEqual(qrcards.wifi_payload("Studio 841 Jukebox", 'a;b,c:d"e\\f'),
                         'WIFI:T:WPA;S:Studio 841 Jukebox;P:a\\;b\\,c\\:d\\"e\\\\f;;')
        self.assertEqual(qrcards.wifi_payload("Open", ""), "WIFI:T:nopass;S:Open;;")

    def test_page_names_the_network_but_never_prints_the_password(self):
        html = qrcards.page("Studio 841 Jukebox", "hunter2-secret", "http://172.16.0.138:8842/")
        self.assertIn("Studio 841 Jukebox", html)
        self.assertIn("http://172.16.0.138:8842/", html)
        self.assertNotIn("hunter2-secret", html)  # only inside QR 1 (with segno)

    def test_without_a_wifi_only_the_page_code(self):
        html = qrcards.page("", "", "http://x/")
        self.assertIn("Open the jukebox", html)
        self.assertNotIn("Join the Wi-Fi", html)


if __name__ == "__main__":
    unittest.main()
