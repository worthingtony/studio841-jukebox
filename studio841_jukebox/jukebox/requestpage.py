"""
The request page: where guests pick songs. Its own port (request_port), not HA.

Host networking puts this port on every network the Pi is on, so the server answers only
`request_networks` (the house LAN by default; the guest Wi-Fi once homelab jukebox/APPLY.md
step 2 adds its rule).
It holds a RequestBook and nothing else: no VirtualDJ connection, no MQTT, no options.

Guarded on the way in: a Host that names this LAN (so a web page elsewhere can't rebind
its own name to the Pi and read the queue), JSON only, a small body, same-origin POSTs,
and a short socket timeout. On the way out: a CSP that allows only this server's own script and style, no
caching, and no library paths (songs go by opaque id).
"""
import ipaddress, json, logging, socketserver, sys, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from . import guestpages, guests

log = logging.getLogger(__name__)

MAX_BODY = 1024
MAX_CONNECTIONS = 32  # open at once; more are closed straight away (review, 2026-11-29)
PICK_WAIT = 20  # seconds a POST waits for the loop to place the pick (a search pick asks VirtualDJ's search first)
STATUS_FOR = {"name": 400, "song": 400, "busy": 429}  # everything else refused: 409
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
}


def parse_networks(text):
    """'172.16.0.0/24, 192.168.22.0/24' -> networks. Raises ValueError on a bad entry."""
    return [ipaddress.ip_network(n.strip()) for n in text.split(",") if n.strip()]


def local_host(host):
    """A Host header naming this LAN: an IP address, a bare name, or a .internal/.local/.lan one.
    A DNS-rebinding page would arrive with its own public name."""
    name = urllib.parse.urlsplit("//" + (host or "")).hostname or ""
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    return bool(name) and ("." not in name or name.endswith((".internal", ".local", ".lan")))


def allowed(ip, networks):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in n for n in networks)


def make_handler(book, networks, wait=PICK_WAIT, phones=(), qr=None, logo=None):
    """phones: networks whose clients are phones (each gets its own cap, and remembers the
    guest's name); the rest are kiosks. qr: (guest Wi-Fi name, portal password, request page URL)
    for the /qr card, which only non-phone clients get, since it prints the portal password.
    logo: a logostore.Logo, served at /logo and shown on the pages when it holds one."""
    has_logo = lambda: bool(logo and logo.get())
    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "jukebox", ""
        timeout = 10  # a client that stalls mid-request doesn't hold a thread for long

        def send(self, status, body, ctype="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def refuse(self, status):
            self.send(status, {"ok": False, "error": status})

        def phone(self):
            return allowed(self.client_address[0], phones)

        def permitted(self):
            if allowed(self.client_address[0], networks) and local_host(self.headers.get("Host")):
                return True
            self.refuse(403)
            return False

        def do_GET(self):
            if not self.permitted():
                return
            path = urllib.parse.urlsplit(self.path).path
            if path in ("/", "/index.html"):
                page = PAGE.replace(MARK, LOGO_MARK) if has_logo() else PAGE
                self.send(200, page.encode(), "text/html; charset=utf-8")
            elif path == "/logo":
                image = logo.get() if logo else None
                if image:
                    self.send(200, *image)
                else:
                    self.refuse(404)
            elif path == "/app.js":
                self.send(200, SCRIPT.encode(), "text/javascript; charset=utf-8")
            elif path == "/app.css":
                self.send(200, STYLE.encode(), "text/css; charset=utf-8")
            elif path == "/api/state":
                self.send(200, dict(book.state(), phone=self.phone()))
            elif path == "/welcome":
                self.send(200, guestpages.welcome(book.state(), guests.MESSAGES, logo=has_logo()).encode(),
                          "text/html; charset=utf-8")
            elif path == "/qr" and not self.phone():
                ssid, portal_password, url = qr or ("", "", "")
                url = url or f"http://{self.headers.get('Host')}/"
                self.send(200, guestpages.card(ssid, portal_password, url, logo=has_logo()).encode(),
                          "text/html; charset=utf-8")
            elif path == "/api/songs":
                self.send(200, book.songs_view())
            elif path == "/api/charts":
                self.send(200, book.charts_view())
            elif path == "/api/suggested":
                self.send(200, book.suggestions_view())
            elif path == "/api/search":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("q", [""])[0]
                self.send(200, book.search(q[:200]))
            else:
                self.refuse(404)

        def do_POST(self):
            if not self.permitted():
                return
            if urllib.parse.urlsplit(self.path).path != "/api/pick":
                return self.refuse(404)
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
                return self.refuse(403)
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                return self.refuse(415)
            try:
                length = int(self.headers.get("Content-Length") or "")
            except ValueError:
                return self.refuse(411)
            if not 0 < length <= MAX_BODY:
                return self.refuse(413)
            try:
                data = json.loads(self.rfile.read(length))
            except (ValueError, RecursionError):  # '[' * 1000 nests too deep
                return self.refuse(400)
            if not isinstance(data, dict):
                return self.refuse(400)
            pick, err = book.submit(data.get("song"), data.get("name"),
                                    device=self.client_address[0] if self.phone() else None)
            if err:
                return self.send(STATUS_FOR.get(err, 409), {"ok": False, "error": err, "message": guests.MESSAGES[err]})
            if not pick.done.wait(wait):
                return self.send(202, {"ok": True, "pending": True})
            if pick.result["ok"]:
                return self.send(200, pick.result)
            err = pick.result["error"]
            self.send(409, {"ok": False, "error": err, "message": guests.MESSAGES.get(err, guests.MESSAGES["failed"])})

        def log_message(self, *a):
            pass
    return Handler


class RequestServer(ThreadingHTTPServer):
    """A thread per connection, at most MAX_CONNECTIONS at once: a client that opens many and
    drips bytes (each read has a 10 s timeout) can't take every thread."""
    daemon_threads = True
    max_connections = MAX_CONNECTIONS

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.slots = threading.BoundedSemaphore(self.max_connections)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        """A phone that goes away mid-request (a sign-in pop-up closing, Wi-Fi dropping) isn't an
        error: 0.8.0 printed a whole traceback for one (2026-11-30 22:30). Anything else still is."""
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            log.debug("%s went away mid-request", client_address[0])
            return
        super().handle_error(request, client_address)

    def server_bind(self):
        # As StatusServer: skip HTTPServer's reverse-DNS lookup of its own address (35 s here)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "jukebox", self.server_address[1]


MARK = '<h1 class="mark">Studio 841 Jukebox</h1>'
LOGO_MARK = ('<h1 class="mark mark-logo"><img class="logo logo-head" src="logo" alt="Studio 841">'
             '<span>Jukebox</span></h1>')

PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<title>Studio 841 Jukebox</title>
<link rel="stylesheet" href="app.css">
<body>
<div class="wrap">
  <main class="picker">
    <header class="head">
      <h1 class="mark">Studio 841 Jukebox</h1>
      <p id="hint" class="hint">Tap a song to add it to the queue.</p>
      <input id="q" class="search" type="search" placeholder="Search artists and songs"
             autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" aria-label="Search artists and songs">
    </header>
    <nav id="tabs" class="tabs" role="tablist" aria-label="Song lists">
      <button type="button" role="tab" id="tab-foryou" data-tab="foryou">For you</button>
      <button type="button" role="tab" id="tab-charts" data-tab="charts">Charts</button>
      <button type="button" role="tab" id="tab-party" data-tab="party">Party list</button>
    </nav>
    <p id="tab-note" class="quiet tab-note" hidden></p>
    <div id="chart-chips" class="chips" hidden></div>
    <ul id="sugg" class="strips" aria-label="Suggested songs"></ul>
    <ul id="chart" class="strips" aria-label="Chart songs"></ul>
    <h2 id="list-h" class="list-h" hidden>From the party list</h2>
    <p id="none" class="none" hidden>No songs match that. Try an artist's name.</p>
    <ul id="songs" class="strips" aria-label="Songs"></ul>
    <h2 id="more-h" class="list-h" hidden>From Apple Music</h2>
    <p id="more-note" class="quiet" hidden></p>
    <ul id="more" class="strips" aria-label="More songs"></ul>
  </main>
  <aside class="rail" aria-label="What's playing">
    <h2 class="rail-h">Playing now</h2>
    <div id="now" class="now"></div>
    <h2 class="rail-h">Up next</h2>
    <ol id="queue" class="queue"></ol>
    <p id="empty" class="quiet" hidden>Nothing queued yet. Pick something.</p>
  </aside>
</div>

<div id="sheet" class="sheet" hidden>
  <div class="card" role="dialog" aria-modal="true" aria-labelledby="sheet-title">
    <form id="ask">
      <div class="strip big"><span id="sheet-title" class="title"></span><span id="sheet-artist" class="artist"></span></div>
      <label class="label" for="name">Your first name</label>
      <input id="name" class="name" maxlength="20" autocomplete="off" autocorrect="off" autocapitalize="words"
             spellcheck="false" enterkeyhint="go" required>
      <p id="err" class="err" role="alert" hidden></p>
      <div class="actions">
        <button type="button" id="cancel" class="btn ghost">Cancel</button>
        <button type="submit" id="add" class="btn go">Add to the queue</button>
      </div>
    </form>
    <div id="done" class="done" hidden>
      <p id="big" class="big-number"></p>
      <p id="done-line" class="done-line"></p>
      <button type="button" id="ok" class="btn go">Done</button>
    </div>
  </div>
</div>

<div id="closed" class="closed" hidden>
  <p class="mark">Studio 841 Jukebox</p>
  <p id="closed-line" class="closed-line"></p>
  <p id="closed-now" class="quiet"></p>
</div>
<script src="app.js"></script>
</body>
</html>
"""

SCRIPT = r"""'use strict';
const $ = id => document.getElementById(id);
let songs = [], picking = null, closeTimer = null, idleTimer = null;
let found = [], openSearch = false, searching = false, busy = false, lastQ = '', searchTimer = null;
let suggested = [], charts = [], tab = null, chartIdx = 0, isPhone = false;
const NAME_KEY = 'jukebox-name';  // phones remember the guest's name; the kiosk never does
function savedName() { try { return isPhone ? (localStorage.getItem(NAME_KEY) || '') : ''; } catch (e) { return ''; } }
function saveName(n) { try { if (isPhone) localStorage.setItem(NAME_KEY, n); } catch (e) { } }
const CLOSED = {closed: 'Requests are closed right now.', off: 'The jukebox is off right now.'};
const ORD = ['', 'next', 'second', 'third', 'fourth', 'fifth'];

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
const fold = s => (s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
const about = sec => sec < 60 ? 'any minute now' : 'in about ' + Math.round(sec / 60) + ' min';
async function get(url) {
  const r = await fetch(url, {cache: 'no-store'});
  if (!r.ok) throw new Error(r.status);
  return r.json();
}

function strip(s, cls) {
  const li = el('li');
  const b = el('button', 'strip' + (cls ? ' ' + cls : ''));
  b.type = 'button';
  b.append(el('span', 'title', s.title), el('span', 'artist', s.artist));
  if (s.explicit) b.append(el('span', 'tag quiet-tag', 'Explicit'));
  if (s.queued) { b.disabled = true; b.append(el('span', 'tag', 'In the queue')); }
  else b.addEventListener('click', () => open(s));
  li.append(b);
  return li;
}

// Tabs (Tony, 2026-11-29): For you, Charts, Party list. Typing a search hides them until cleared.
function currentTab() {
  const have = {foryou: suggested.length > 0, charts: charts.length > 0, party: true};
  if (tab && have[tab]) return tab;
  return have.foryou ? 'foryou' : 'party';
}
function renderSongs() {
  const raw = $('q').value.trim(), q = fold(raw);
  const shown = songs.filter(s => !q || fold(s.artist + ' ' + s.title).includes(q));
  const wide = openSearch && raw.length >= 2;
  const ids = new Set(shown.map(s => s.id));
  const more = wide ? found.filter(s => !ids.has(s.id)) : [];
  const t = q ? null : currentTab();
  $('tabs').hidden = !!q;
  $('tab-foryou').hidden = suggested.length === 0;
  $('tab-charts').hidden = charts.length === 0;
  for (const b of $('tabs').querySelectorAll('button')) b.setAttribute('aria-selected', String(b.dataset.tab === t));
  const chart = charts[Math.min(chartIdx, charts.length - 1)];
  $('chart-chips').hidden = t !== 'charts';
  if (t === 'charts') $('chart-chips').replaceChildren(...charts.map((c, i) => {
    const b = el('button', 'chip', c.name.replace(/ Charts$/, ''));
    b.type = 'button';
    b.setAttribute('aria-pressed', String(c === chart));
    b.addEventListener('click', () => { chartIdx = i; renderSongs(); });
    return b;
  }));
  $('tab-note').textContent = t === 'foryou' ? 'Songs that go well with what\'s playing.' : '';
  $('tab-note').hidden = t !== 'foryou';
  $('sugg').replaceChildren(...(t === 'foryou' ? suggested : []).map(s => strip(s)));
  $('chart').replaceChildren(...(t === 'charts' && chart ? chart.songs : []).map(s => strip(s)));
  $('songs').replaceChildren(...(q || t === 'party' ? shown : []).map(s => strip(s)));
  $('more').replaceChildren(...more.map(s => strip(s)));
  $('list-h').textContent = 'From the party list';
  $('list-h').hidden = !wide || shown.length === 0;
  $('more-h').hidden = !wide;
  const note = searching ? 'Searching' : busy ? 'Search is busy. Try again in a moment.'
             : wide && more.length === 0 ? 'Nothing else found. Try fewer words.' : '';
  $('more-note').textContent = note;
  $('more-note').hidden = !wide || !note;
  $('none').hidden = !q || wide || shown.length > 0 || songs.length === 0;
}
for (const b of document.querySelectorAll('#tabs button'))
  b.addEventListener('click', () => { tab = b.dataset.tab; renderSongs(); window.scrollTo(0, 0); });
function onInput() {
  clearTimeout(searchTimer);
  const q = $('q').value.trim();
  if (!openSearch || q.length < 2) { found = []; searching = busy = false; renderSongs(); return; }
  searching = true;
  renderSongs();
  searchTimer = setTimeout(() => runSearch(q), 450);
}
async function runSearch(q) {
  lastQ = q;
  let r;
  try { r = await get('api/search?q=' + encodeURIComponent(q)); } catch (e) { r = {results: [], busy: true}; }
  if (q !== lastQ) return;  // a newer search is on its way
  found = r.results || [];
  busy = !!r.busy;
  searching = false;
  renderSongs();
}

function renderState(st) {
  isPhone = !!st.phone;
  if (st.search !== openSearch) {
    openSearch = !!st.search;
    $('hint').textContent = openSearch ? 'Search for any song, or tap one below.' : 'Tap a song to add it to the queue.';
    $('q').placeholder = openSearch ? 'Search any artist or song' : 'Search artists and songs';
    onInput();
  }
  const shut = !st.open;
  $('closed').hidden = !shut;
  if (shut) {
    $('closed-line').textContent = CLOSED[st.reason] || CLOSED.closed;
    $('closed-now').textContent = st.now ? 'Playing now: ' + st.now.artist + ' - ' + st.now.title : '';
    if (!$('sheet').hidden && $('done').hidden) close();
  }
  const now = $('now');
  now.replaceChildren();
  if (st.now) {
    now.append(el('span', 'now-title', st.now.title), el('span', 'now-artist', st.now.artist));
    if (st.now.name) now.append(el('span', 'for', 'for ' + st.now.name));
  } else now.append(el('span', 'quiet', 'Nothing playing.'));
  $('queue').replaceChildren(...st.queue.map(x => {
    const li = el('li', 'q');
    const body = el('span', 'q-body');
    body.append(el('span', 'q-title', x.title), el('span', 'q-artist', x.artist + (x.name ? ', for ' + x.name : '')));
    li.append(body, el('span', 'q-wait', x.wait < 60 ? 'soon' : Math.round(x.wait / 60) + ' min'));
    return li;
  }));
  $('empty').hidden = st.queue.length > 0;
}

async function poll() {
  try { renderState(await get('api/state')); } catch (e) { /* the next poll tries again */ }
}
async function loadSongs() {
  try { songs = await get('api/songs'); } catch (e) { }
  try { suggested = await get('api/suggested'); } catch (e) { }
  try { charts = await get('api/charts'); } catch (e) { }
  renderSongs();
}

function open(s) {
  picking = s;
  $('sheet-title').textContent = s.title;
  $('sheet-artist').textContent = s.artist;
  $('name').value = savedName();
  $('err').hidden = true;
  $('ask').hidden = false;
  $('done').hidden = true;
  $('add').disabled = false;
  $('add').textContent = 'Add to the queue';
  $('sheet').hidden = false;
  $('name').focus();
}
function close() {
  clearTimeout(closeTimer);
  $('sheet').hidden = true;
  $('name').value = '';  // the kiosk asks every guest
  picking = null;
  $('name').blur();
}
function finished(big, line) {
  $('big').textContent = big;
  $('done-line').textContent = line;
  $('ask').hidden = true;
  $('done').hidden = false;
  $('ok').focus();
  clearTimeout(closeTimer);
  closeTimer = setTimeout(close, 8000);
}

$('ask').addEventListener('submit', async e => {
  e.preventDefault();
  if (!picking) return;
  const name = $('name').value.trim();
  $('add').disabled = true;
  $('add').textContent = 'Adding';
  let r, body;
  try {
    r = await fetch('api/pick', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                 body: JSON.stringify({song: picking.id, name})});
    body = await r.json();
  } catch (err) {
    body = {ok: false, message: 'The jukebox didn\'t answer. Try again.'};
  }
  const what = picking.title + ' by ' + picking.artist;
  if (body.ok) saveName(name);
  if (body.ok && body.pending) finished('Added', what + ' will be in the queue in a moment, ' + name + '.');
  else if (body.ok) finished('#' + body.position,
    (body.position === 1 ? 'Up next' : 'It plays ' + (ORD[body.position] || '#' + body.position)) + ', ' + about(body.wait) + '. ' + what + ', for ' + name + '.');
  else {
    $('err').textContent = body.message || 'That one couldn\'t be added. Try another.';
    $('err').hidden = false;
    $('add').disabled = false;
    $('add').textContent = 'Add to the queue';
  }
  loadSongs();
  onInput();  // refresh "In the queue" on search results (the server caches the search)
  poll();
});
$('cancel').addEventListener('click', close);
$('ok').addEventListener('click', close);
$('sheet').addEventListener('click', e => { if (e.target === $('sheet') && $('done').hidden) close(); });
$('q').addEventListener('input', onInput);
$('q').addEventListener('keydown', e => { if (e.key === 'Enter') $('q').blur(); });

// Left alone for 90 s, the kiosk tidies up for the next guest
function idle() {
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => {
    close();
    $('q').value = '';
    tab = null;  // the next guest starts on the default tab
    chartIdx = 0;
    onInput();
    window.scrollTo(0, 0);
  }, 90000);
}
['pointerdown', 'keydown'].forEach(t => document.addEventListener(t, idle, {passive: true}));

loadSongs();
poll();
idle();
setInterval(poll, 4000);
setInterval(loadSongs, 20000);
"""

STYLE = """:root {
  --night: #1c1222;      /* the room: aubergine, not black */
  --panel: #26192e;
  --strip: #312238;
  --line: #4a3654;
  --paper: #f4e8d2;      /* title-strip card stock */
  --muted: #b3a2bd;
  --amber: #ffb340;      /* bubble-tube amber: the one action colour */
  --amber-ink: #2b1600;
  --rose: #ff8aa5;
  --cond: "Avenir Next Condensed", "Arial Narrow", "Roboto Condensed", system-ui, sans-serif;
  --body: "Avenir Next", system-ui, -apple-system, "Segoe UI", sans-serif;
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body { margin: 0; background: var(--night); color: var(--paper); font: 400 17px/1.4 var(--body);
       touch-action: manipulation; -webkit-tap-highlight-color: transparent; }
button, input { font: inherit; color: inherit; }
[hidden] { display: none !important; }
:focus-visible { outline: 3px solid var(--amber); outline-offset: 2px; }

.wrap { display: grid; grid-template-columns: minmax(0, 1fr) 340px; min-height: 100vh; isolation: isolate; }
.picker { padding: 28px 28px 48px; min-width: 0; }
.rail { background: var(--panel); border-left: 1px solid var(--line); padding: 28px 24px;
        position: sticky; top: 0; height: 100vh; overflow-y: auto; }

.mark { font: 700 44px/1 var(--cond); letter-spacing: -0.01em; margin: 0; }
.hint { color: var(--muted); margin: 8px 0 18px; }
.search { width: 100%; min-height: 56px; padding: 0 18px; border-radius: 10px; border: 1px solid var(--line);
          background: var(--strip); font-size: 20px; -webkit-appearance: none; appearance: none; }
.search::placeholder { color: var(--muted); }
.head { position: sticky; top: 0; z-index: 2; background: var(--night); padding-bottom: 16px; margin-bottom: 4px; }

/* The song list as jukebox title strips: song above the rule, artist below */
.strips { list-style: none; margin: 0; padding: 0; display: grid; gap: 12px;
          grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); }
.strips > li { display: flex; }
.strip { flex: 1; width: 100%; min-height: 84px; text-align: left; display: flex; flex-direction: column; justify-content: flex-start;
         padding: 12px 16px; border: 0; border-radius: 4px; background: var(--strip); cursor: pointer;
         box-shadow: inset 0 0 0 1px var(--line); }
.strip:active { background: var(--line); }
.strip .title { font: 700 22px/1.15 var(--cond); display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.strip .artist { color: var(--muted); margin-top: 7px; padding-top: 6px; border-top: 2px solid rgba(255, 179, 64, .45); }
.strip:disabled { cursor: default; opacity: .55; }
.strip .tag { margin-top: 6px; font-size: 14px; color: var(--amber); }
.none { color: var(--muted); font-size: 19px; }
.list-h { font: 600 15px/1.2 var(--body); color: var(--muted); margin: 22px 0 10px; }
#songs + .list-h, .head + .list-h { margin-top: 6px; }
.strip .quiet-tag { color: var(--muted); }
.tabs { display: flex; gap: 4px; margin: 2px 0 14px; border-bottom: 1px solid var(--line); }
.tabs button { background: none; border: 0; border-bottom: 3px solid transparent; margin-bottom: -1px;
               padding: 0 16px; min-height: 52px; font: 600 18px/1 var(--body); color: var(--muted); cursor: pointer; }
.tabs button[aria-selected="true"] { color: var(--paper); border-bottom-color: var(--amber); }
.tab-note { margin: 0 0 12px; }
.chips { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 14px; }
.chip { min-height: 44px; padding: 0 16px; border-radius: 999px; border: 1px solid var(--line);
        background: var(--strip); font-size: 16px; cursor: pointer; }
.chip[aria-pressed="true"] { border-color: var(--amber); color: var(--amber); }

/* The /qr page: the guest card's three steps side by side, for printing or the TV */
.qr-body { padding: 32px 24px; text-align: center; }
.qr-cards { display: flex; flex-wrap: wrap; justify-content: center; gap: 28px; margin-top: 24px; }
.qr-card { width: min-content; margin: 0; background: var(--panel); border: 1px solid var(--line); border-radius: 14px; padding: 18px 18px 14px; }
.qr-card svg { display: block; width: 280px; height: 280px; border-radius: 6px; }
.qr-step { font: 700 28px/1 var(--cond); color: var(--amber); margin: 0 0 12px; }
.qr-title { display: block; font: 700 24px/1.2 var(--cond); margin-top: 12px; }
.qr-sub { display: block; color: var(--muted); font-size: 15px; margin-top: 4px; }
.qr-missing { color: var(--rose); width: 280px; }
.qr-password { display: flex; align-items: center; justify-content: center; width: 280px; height: 280px; margin: 0;
               box-sizing: border-box; padding: 16px; border-radius: 6px; background: var(--paper); color: var(--night);
               font: 700 40px/1.1 var(--cond); overflow-wrap: anywhere; }
.qr-blank::after { content: ""; width: 80%; border-bottom: 2px solid var(--night); }
@media print {  /* black on white, the three steps in one row on a portrait Letter or A4 page */
  body, .qr-card { background: #fff; color: #000; }
  .qr-body { padding: 0; }
  .qr-cards { gap: 10px; flex-wrap: nowrap; }
  .qr-card { border-color: #999; padding: 12px; break-inside: avoid; }
  .qr-card svg, .qr-password, .qr-missing { width: 200px; height: 200px; }
  .qr-title { font-size: 20px; }
  .qr-sub { font-size: 13px; }
  .qr-step { color: #000; }
  .qr-sub, .quiet { color: #333; }
  .qr-password { background: #fff; color: #000; border: 2px solid #000; padding: 8px; font-size: 28px; }
  .qr-blank::after { border-bottom-color: #000; }
}

/* The venue's logo (uploaded on the Jukebox panel): white on black, blended into the dark pages */
.logo { display: block; height: auto; mix-blend-mode: screen; }
.logo-big { width: min(300px, 70vw); margin: 0 auto 20px; }
.mark-logo { display: flex; align-items: center; gap: 14px; }
.logo-head { height: 56px; width: auto; }
@media print { .logo { filter: invert(1); mix-blend-mode: multiply; } }

/* /welcome: where the guest Wi-Fi's sign-in lands, inside the phone's pop-up */
.welcome-body { max-width: 32rem; margin: 0 auto; padding: 48px 24px; text-align: center; }
.welcome-line { font-size: 22px; margin: 12px 0 28px; }
.welcome-now { color: var(--muted); }
.welcome-go { display: inline-flex; align-items: center; min-height: 64px; padding: 0 32px; font-size: 22px; text-decoration: none; }

.rail-h { font: 600 15px/1.2 var(--body); color: var(--muted); margin: 0 0 10px; }
.rail-h + * { margin-bottom: 28px; }
.now { display: flex; flex-direction: column; }
.now-title { font: 700 30px/1.1 var(--cond); }
.now-artist { color: var(--muted); margin-top: 4px; }
.for { color: var(--amber); margin-top: 6px; }
.queue { list-style: none; counter-reset: q; margin: 0; padding: 0; }
.q { counter-increment: q; display: grid; grid-template-columns: 28px 1fr auto; gap: 10px; align-items: baseline;
     padding: 10px 0; border-top: 1px solid var(--line); }
.q::before { content: counter(q); font: 700 20px/1 var(--cond); color: var(--muted); }
.q-body { display: flex; flex-direction: column; min-width: 0; }
.q-title { font: 600 19px/1.2 var(--cond); }
.q-artist { color: var(--muted); font-size: 15px; }
.q-wait { color: var(--muted); font-size: 15px; white-space: nowrap; }
.quiet { color: var(--muted); }

.sheet { position: fixed; inset: 0; z-index: 10; background: rgba(12, 6, 16, .78); display: grid; place-items: center; padding: 16px; }
.card { width: min(520px, 100%); background: var(--panel); border: 1px solid var(--line); border-radius: 14px; padding: 24px; }
.strip.big { cursor: default; box-shadow: none; background: var(--strip); margin-bottom: 22px; min-height: 0; padding: 16px 18px; }
.strip.big .title { font-size: 28px; }
.label { display: block; color: var(--muted); margin-bottom: 8px; }
.name { width: 100%; min-height: 60px; padding: 0 16px; font-size: 24px; border-radius: 10px; border: 1px solid var(--line);
        background: var(--night); -webkit-appearance: none; appearance: none; }
.err { color: var(--rose); margin: 12px 0 0; }
.actions { display: flex; gap: 12px; justify-content: flex-end; margin-top: 22px; }
.btn { min-height: 56px; padding: 0 22px; border-radius: 10px; border: 0; font-weight: 600; font-size: 18px; cursor: pointer; }
.btn.go { background: var(--amber); color: var(--amber-ink); }
.btn.go:disabled { opacity: .6; }
.btn.ghost { background: transparent; box-shadow: inset 0 0 0 1px var(--line); }

/* The one big moment: where your song landed */
.done { text-align: center; padding: 8px 0 4px; }
.big-number { font: 700 132px/0.9 var(--cond); color: var(--amber); margin: 0; animation: land .35s ease-out; }
.done-line { font-size: 20px; margin: 16px auto 24px; max-width: 30ch; }
@keyframes land { from { transform: scale(.85); opacity: 0; } to { transform: none; opacity: 1; } }

.closed { position: fixed; inset: 0; z-index: 20; background: var(--night); display: flex; flex-direction: column;
          align-items: center; justify-content: center; text-align: center; padding: 24px; gap: 14px; }
.closed-line { font-size: 24px; margin: 0; }

@media (max-width: 860px) {
  .wrap { grid-template-columns: minmax(0, 1fr); }
  .rail { min-width: 0; order: -1; position: static; height: auto; border-left: 0; border-bottom: 1px solid var(--line); padding: 20px 16px; }
  .picker { padding: 20px 16px 40px; }
  .mark { font-size: 34px; }
  .queue .q:nth-child(n+4) { display: none; }
}
@media (prefers-reduced-motion: reduce) { .big-number { animation: none; } }
"""
