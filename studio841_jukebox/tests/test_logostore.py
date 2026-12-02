"""The guest pages' logo: kept in the app's /data, PNG/JPEG/WebP only, 2 MB at most."""
import os, tempfile, unittest
from jukebox import logostore

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 20


class Logo(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def test_none_at_first(self):
        self.assertIsNone(logostore.Logo(self.dir.name).get())

    def test_saves_and_survives_a_restart(self):
        self.assertIsNone(logostore.Logo(self.dir.name).save(JPEG))
        self.assertEqual(logostore.Logo(self.dir.name).get(), (JPEG, "image/jpeg"))

    def test_refuses_what_isnt_an_image_and_what_is_too_big(self):
        logo = logostore.Logo(self.dir.name)
        self.assertEqual(logo.save(b"<svg onload=alert(1)>"), "not a PNG, JPEG or WebP image")
        self.assertEqual(logo.save(PNG + b"\x00" * logostore.MAX_BYTES), "too big")
        self.assertIsNone(logo.get())
        self.assertEqual(logostore.kind(b"RIFF\x00\x00\x00\x00WAVE"), None)  # RIFF, but not WebP
        self.assertEqual(logostore.kind(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp")

    def test_remove(self):
        logo = logostore.Logo(self.dir.name)
        logo.save(PNG)
        logo.remove()
        logo.remove()  # twice is fine
        self.assertIsNone(logostore.Logo(self.dir.name).get())
        self.assertFalse(os.path.exists(os.path.join(self.dir.name, "logo")))


if __name__ == "__main__":
    unittest.main()
