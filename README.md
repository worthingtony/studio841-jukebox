# Studio 841 Jukebox

A Home Assistant app that runs a hands-off guest jukebox on **VirtualDJ**: guests pick songs,
VirtualDJ's Automix plays and mixes them, nobody DJs.

It drives VirtualDJ by **posing as a VirtualDJ Remote** - the phone app's protocol, read off the
wire, which (unlike VDJScript) can add a song to Automix by path at an exact position. Design,
decisions and the protocol evidence live in
[basement-sound `jukebox/`](https://github.com/worthingtony/basement-sound/tree/main/jukebox).

| Version | What works |
|---|---|
| 0.1.0 | Connects as a Remote, reconnects on its own; status page (now playing, Automix list, catalogue) in the HA sidebar; **autopilot** (off by default) keeps a runway of fallback songs that flow (tempo + key) |
| 0.1.1 | Rides out slow answers instead of dropping the connection; keepalive spots a dead link in under a minute; can take songs out of Automix |
| 0.1.2 | Keys decode right (1-24); status shows whether Automix is on and its full count |
| 0.2.0 | HA entities over MQTT: connected, Automix, now playing, up next, queue, Autopilot switch |
| 0.2.1 | No repeats across restarts (VirtualDJ's lastplay); quicker stall recovery; MQTT access-list self-check |
| 0.2.2 | The ACL self-check proves itself: a retained probe comes back only if the list is off |
| 0.3.0 | **Guest requests, kiosk first:** a request page on its own port (round-robin by name, flow-aware slots, per-name and total caps), a Requests switch in HA; autopilot repeats the oldest song rather than go silent, and a Ran out of songs sensor says so |
| 0.3.1 | The request page doesn't say "Playing now" while Automix is off |
| 0.4.0 | **Open search:** guests can search any song in Apple's catalogue (VirtualDJ streams Apple Music by Apple's own ids); Ran out of songs stays right across restarts |
| 0.4.1 | Follows where Automix really is in its list (the song on the audible deck), not the top row |
| 0.4.2 | Log wording |
| 0.5.0 | **Autopilot picks beyond the catalogue:** more songs by its artists and guests' artists, by flow; requests play sooner (flow moves a pick 1 slot at most) |
| 0.6.0 | Request page suggests songs that go well with what's playing; read-only probe for VirtualDJ's GeniusDJ folder |
| 0.6.1-0.6.3 | One suggestion per song; no live versions; `quick_mixes` option; read-only GeniusDJ watch |
| 0.7.0 | Request page tabs: For you, Charts (VirtualDJ's chart lists), Party list |
| 0.7.1-0.7.4 | LiveFeedback for For you; artist gap 10; only playable sources; Clear skipped songs button |
| 0.8.0-0.8.2 | **Phones on the guest Wi-Fi:** a welcome page after the portal password, a printable `/qr` card, a cap per phone, names remembered; links from HA; For you stops asking GeniusDJ when it has nothing |
| 0.9.0 | **Genres** (switch from HA or the Jukebox panel); **Charts from Apple** (Top 50, plus the genre's chart); the venue's **logo** on the guest pages |
| next | TV page |

## Install
Settings → Apps → App store → ⋮ → Repositories → add `https://github.com/worthingtony/studio841-jukebox`,
then install **Studio 841 Jukebox**. First run: see the app's Documentation tab.

## Layout
```
repository.json            the HA app repository
studio841_jukebox/
  config.yaml              the app: options, host network, ingress, no HA/Supervisor API
  Dockerfile, requirements.txt
  jukebox/vdjremote.py     the VirtualDJ Remote protocol (standard library)
  jukebox/flow.py          tempo and key (Camelot) scoring
  jukebox/planner.py       round-robin + flow slot choice, fallback runway
  jukebox/guests.py        guest-pick rules: names, caps, waits (no I/O)
  jukebox/sources.py       open search: Apple's catalogue (iTunes Search API)
  jukebox/requestpage.py   the request page server (its own port)
  jukebox/main.py          the service and status page
  tests/                   cd studio841_jukebox && python3 -m unittest discover tests
```

## Safety
- The app has **no Home Assistant or Supervisor API access** - guests reach its request page, so
  a bug there stays out of HA. While the Mosquitto access list has no effect it does reach every
  MQTT topic; that risk is accepted (basement-sound `jukebox/README.md`, Decided 2026-11-28).
- The status page answers only HA's ingress proxy. The request page answers only
  `request_networks`, takes guests' picks by id from the catalogue, and never shows a library path.
- The Remote protocol is undocumented and could change with a VirtualDJ update.

MIT licence. Not affiliated with Atomix Productions / VirtualDJ.
