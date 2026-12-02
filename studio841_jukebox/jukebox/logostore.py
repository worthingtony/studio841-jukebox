"""
The venue's logo for the guest pages (Tony sent the Studio 841 logo, 2026-11-30).

Tony uploads it from the Jukebox panel (HA ingress, so behind HA's login), and it's kept in the
app's own /data, not in this public repo. The request page serves it at /logo, and the welcome
page, the card and the request page show it when there is one.

Only PNG, JPEG or WebP, checked by their first bytes, and at most MAX_BYTES. The pages draw it
with mix-blend-mode: screen, so a white-on-black logo (a "reverse" version) sits on the dark
pages with no box around it, and the printed card inverts it to black on white.
"""
import os, threading

MAX_BYTES = 2 * 1024 * 1024
TYPES = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff", "image/webp": b"RIFF"}


def kind(data):
    """The image type its first bytes say, or None."""
    for ctype, magic in TYPES.items():
        if data.startswith(magic) and (ctype != "image/webp" or data[8:12] == b"WEBP"):
            return ctype
    return None


class Logo:
    def __init__(self, folder="/data"):
        self.path = os.path.join(folder, "logo")
        self.lock = threading.Lock()
        self.data, self.ctype = None, None
        try:
            with open(self.path, "rb") as f:
                data = f.read(MAX_BYTES + 1)
            if len(data) <= MAX_BYTES and kind(data):
                self.data, self.ctype = data, kind(data)
        except OSError:
            pass

    def get(self):
        """(bytes, content type), or None without a logo."""
        with self.lock:
            return (self.data, self.ctype) if self.data else None

    def save(self, data):
        """Keep a new logo. Returns an error word, or None when it's saved."""
        if len(data) > MAX_BYTES:
            return "too big"
        ctype = kind(data)
        if not ctype:
            return "not a PNG, JPEG or WebP image"
        tmp = self.path + ".new"
        with self.lock:
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, self.path)
            self.data, self.ctype = data, ctype
        return None

    def remove(self):
        with self.lock:
            self.data, self.ctype = None, None
            try:
                os.remove(self.path)
            except FileNotFoundError:
                pass
