"""
The /qr page: two QR codes for party guests (Tony, 2026-11-29, homelab jukebox/README "Guest access").
QR 1 joins the "Studio 841 Jukebox" Wi-Fi, with its password inside so nobody types it. QR 2
opens the request page. A Wi-Fi QR can't open a page, so it takes two.

The page holds the Wi-Fi password (in QR 1), so the request page serves it only to the house
LAN (the kiosk, the TV, Tony), never to phones on the jukebox Wi-Fi.
"""
import html

WIFI_SPECIAL = '\\;,:"'


def _escape(value):
    """The Wi-Fi QR format escapes \\ ; , : and " with a backslash."""
    return "".join("\\" + c if c in WIFI_SPECIAL else c for c in value)


def wifi_payload(ssid, password):
    """WIFI:T:WPA;S:<ssid>;P:<password>;; - what phone cameras read as "Join network"."""
    if password:
        return f"WIFI:T:WPA;S:{_escape(ssid)};P:{_escape(password)};;"
    return f"WIFI:T:nopass;S:{_escape(ssid)};;"


def svg(text):
    """An inline SVG QR code, or None without segno (the tests run without it)."""
    try:
        import segno
    except ImportError:
        return None
    return segno.make(text, error="m").svg_inline(scale=8, dark="#1c1222", light="#ffffff", border=2)


def page(ssid, password, url):
    """The /qr page: QR 1 (join the Wi-Fi) beside QR 2 (open the request page)."""
    cards = []
    if ssid:
        cards.append(("1", "Join the Wi-Fi", svg(wifi_payload(ssid, password)), ssid))
    cards.append(("2" if ssid else "1", "Open the jukebox", svg(url), url))
    missing = '<p class="qr-missing">QR codes need segno, which isn\'t installed.</p>'
    body = "".join(
        '<figure class="qr-card"><p class="qr-step">' + n + "</p>" + (code or missing)
        + '<figcaption><span class="qr-title">' + html.escape(title) + "</span>"
        + '<span class="qr-sub">' + html.escape(sub) + "</span></figcaption></figure>"
        for n, title, code, sub in cards)
    note = "" if ssid else '<p class="quiet">No jukebox Wi-Fi is set (the jukebox_wifi_ssid option).</p>'
    return ('<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Studio 841 Jukebox</title><link rel="stylesheet" href="app.css">'
            '<body class="qr-body"><h1 class="mark">Studio 841 Jukebox</h1>'
            '<p class="hint">Scan with your phone\'s camera to pick the music.</p>'
            f'<div class="qr-cards">{body}</div>{note}</body></html>')
