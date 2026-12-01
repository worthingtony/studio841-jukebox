"""
The guest Wi-Fi's two pages (Tony, 2026-11-30, homelab jukebox/README "Guest access"):

- /qr, the card: 1. scan to join the guest Wi-Fi (an open network, so the QR holds only its
  name), 2. type the portal password, printed as text, 3. already on the Wi-Fi? scan to open
  the request page. A Wi-Fi QR can't open a page or fill in a portal password, so it takes three.
  It prints the portal password, so the request page serves it only to the house LAN.
- /welcome, where UniFi's captive portal sends a guest after the password. Every guest lands
  here, party or not, so it says "you're online" first and offers the jukebox only while it's
  taking requests. Server-rendered with no script: it opens inside the phone's sign-in pop-up.
"""
import html

WIFI_SPECIAL = '\\;,:"'


def _escape(value):
    """The Wi-Fi QR format escapes \\ ; , : and " with a backslash."""
    return "".join("\\" + c if c in WIFI_SPECIAL else c for c in value)


def wifi_payload(ssid, password=""):
    """WIFI:T:WPA;S:<ssid>;P:<password>;; - what phone cameras read as "Join network".
    No password: an open network (WIFI:T:nopass)."""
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


def _doc(body_class, body):
    return ('<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Studio 841 Jukebox</title><link rel="stylesheet" href="app.css">'
            f'<body class="{body_class}">{body}</body></html>')


def _step(n, title, middle, sub):
    return ('<figure class="qr-card"><p class="qr-step">' + n + "</p>" + middle
            + '<figcaption><span class="qr-title">' + html.escape(title) + "</span>"
            + '<span class="qr-sub">' + html.escape(sub) + "</span></figcaption></figure>")


MISSING = '<p class="qr-missing">QR codes need segno, which isn\'t installed.</p>'


LOGO = '<img class="logo logo-big" src="logo" alt="Studio 841">'


def card(ssid, portal_password, url, logo=False):
    """The /qr card. No ssid: only the request page's code. logo: show the uploaded logo."""
    if not ssid:
        steps = [_step("1", "Scan to request songs", svg(url) or MISSING, url)]
        note = '<p class="quiet">No guest Wi-Fi is set (the guest_wifi_ssid option).</p>'
    else:
        word = (f'<p class="qr-password">{html.escape(portal_password)}</p>' if portal_password
                else '<p class="qr-password qr-blank" aria-label="write the password here"></p>')
        steps = [_step("1", "Scan to join our Wi\u2011Fi", svg(wifi_payload(ssid)) or MISSING, ssid),
                 _step("2", "Type this password when asked", word,
                       "Then tap Request a song on the welcome page."),
                 _step("3", "Already on our Wi\u2011Fi?", svg(url) or MISSING, f"Scan to request songs, or open {url}")]
        note = ""
    return _doc("qr-body", (LOGO if logo else "") + '<h1 class="mark">Studio 841 Jukebox</h1>'
                f'<div class="qr-cards">{"".join(steps)}</div>{note}')


def welcome(state, reasons, logo=False):
    """The portal's welcome page. state: RequestBook.state(); reasons: its MESSAGES."""
    now = state.get("now")
    if state.get("open"):
        playing = (f'<p class="welcome-now">Playing now: {html.escape(now["title"])}'
                   + (f' by {html.escape(now["artist"])}' if now.get("artist") else "") + "</p>") if now else ""
        jukebox = (f'{playing}<p><a class="btn go welcome-go" href="/">Request a song</a></p>'
                   '<p class="quiet">Closed this page? Scan the jukebox code on the card to come back.</p>')
    else:
        jukebox = f'<p class="quiet">{html.escape(reasons.get(state.get("reason"), ""))}</p>'
    return _doc("welcome-body", (LOGO if logo else "") + '<h1 class="mark">Welcome to Studio 841</h1>'
                f'<p class="welcome-line">You\'re online.</p>{jukebox}')
