# Studio 841 Jukebox

Drives VirtualDJ's Automix from Home Assistant by posing as a **VirtualDJ Remote**.

## First run
1. Start the app. It announces itself on the network as **Studio 841 Jukebox**.
2. In VirtualDJ: **Settings → Remote**, accept **Studio 841 Jukebox**.
3. Open **Jukebox** in the HA sidebar: it should say *VirtualDJ connected* and show both decks.

## Options
- **catalogue** - the curated playlist, as a VirtualDJ folder path: `mylists:/<name>.subfolders`.
- **genres** and **genre** - optional. Genres (vibes) to switch between during the night, from
  HA's **Genre** select or the Jukebox panel. Each has a **name**, its own **catalogue** playlist,
  and optionally a **chart** (`dance`, `electronic`, `pop`, `hip-hop`, `alternative`, `rock`,
  `r-and-b`, `country` or `latin`) for the Charts tab. With genres set, the genre's catalogue
  replaces the catalogue option. **genre** is the one to start with; blank means the first.
  Switching changes what autopilot adds next, which artists it searches, For you and Charts.
  Songs already queued stay, and guests can still search for any song. For example:

  ```yaml
  genres:
    - name: 80s
      catalogue: mylists:/party.subfolders
    - name: Tech house
      catalogue: mylists:/tech-house.subfolders
      chart: dance
  genre: 80s
  ```
- **autopilot** - off by default. On, it keeps **runway** songs queued, adding catalogue songs
  that flow from the last one. It only ever adds; it never removes or reorders.
- **autopilot_artists** - on by default. Autopilot also picks other songs by the catalogue's
  artists and by guests' artists, found with VirtualDJ's own search: no karaoke, tribute or live
  versions. The same songs fill the request page's "Goes well with what's playing". Off: the
  catalogue only.
  - **In VirtualDJ, turn off "only search online catalogs when there are no local results"**
    (Settings → Options), and limit online search to catalogs you subscribe to. Otherwise a
    search for an artist in your catalogue finds only your own copy.
- **For you** leads with VirtualDJ's LiveFeedback (what DJs play after the song playing), then
  GeniusDJ as it is, when either has songs VirtualDJ can play; otherwise the app's own picks. After
  3 song changes in a row with nothing playable it stops reading them until the app restarts.
  (`genius_seed` is retired in 0.8.2: dropping a song onto GeniusDJ never seeded it.)
- **quick_mixes** - off by default: DJ-pool short edits ("Quick Mix", "Quick Hit", "Short Edit")
  are left out of autopilot, suggestions, the party list and search. Live versions are always
  left out.
- **history_hours** - autopilot doesn't repeat a song within this many hours. If every song
  has played in that time, it repeats the one played longest ago rather than let the music
  stop, and *Ran out of songs* turns on in HA. A small catalogue runs out fast: at about 15
  songs an hour, 3 hours needs 45 or more.

## Guest requests
Guests pick songs on the **request page**, on the app's own port, not through HA:
`http://<the Pi's address>:8842/`. It answers only **request_networks** (the house LAN,
`172.16.0.0/24`); anything else gets 403.

1. Turn **Requests** on in HA (or the **requests** option). Off, the page says requests are
   closed. It also closes while VirtualDJ or its Automix is off.
2. **The kiosk:** an iPad on the house Wi-Fi, Safari on the page, locked with **Guided Access**
   (Settings → Accessibility). It asks a first name on every pick and clears itself after 90 s.

**The logo:** upload the venue's logo on the Jukebox panel ("Logo for the guest pages"). A
white-on-black version looks best: it blends into the dark pages, and the printed card turns it
black on white. PNG, JPEG or WebP, up to 2 MB. It's kept in the app's own storage.

The page has three tabs: **For you** (songs that go well with what's playing), **Charts**
(Apple Music's Top 50, plus the genre's chart if it has one; from Apple's public chart feeds,
read every 2 hours) and **Party list**. Searching hides them.

What guests can do:
- Search for **any song** in Apple's catalogue (with **open_search** on), or pick from the
  **catalogue** playlist, under a first name. Explicit songs are allowed and nothing needs
  approval. Searches go to Apple (`itunes.apple.com`), at most 15 a minute for the whole page.
  A searched pick is added as VirtualDJ's own entry when VirtualDJ's search lists the same song,
  otherwise by its Apple id; either way VirtualDJ streams it from Apple Music, so the night needs
  the internet. Picks go in round-robin by
  name, ahead of autopilot's songs, never ahead of a song Automix has already loaded.
- At most **max_per_name** (2) songs waiting per name and **max_guest_picks** (10) guest songs
  waiting in all; a song already queued can't be picked again until it plays.
- They see where their song landed and roughly when it plays, plus the queue with names.

**Phones** (party guests) use the guest Wi-Fi. They scan a QR to join it, type the captive
portal's password, and the portal sends them to **`/welcome`**, which has a **Request a song**
button while requests are open. The card for the table is **`/qr`**: the Wi-Fi QR, the password
in print, and a QR for the request page for anyone already on the Wi-Fi. Only the house LAN can
open `/qr`, because it prints the password. Set **guest_wifi_ssid**, **portal_password** and
**request_url**, and add the guest Wi-Fi's subnet to **request_networks**. Phones on
**phone_networks** may have **max_per_phone** songs waiting each, and they remember the guest's
name. The Jukebox panel in HA links all three pages.

Nothing a guest types reaches VirtualDJ: their words go to Apple's search, they pick by id, and
the page never shows a library path.

## Home Assistant entities (MQTT)
With an MQTT login the app appears in HA as a **Studio 841 Jukebox** device: *VirtualDJ*
(connected), *Automix* (running), *Now playing*, *Up next*, *Queue* (with who picked each song
in its `picked_by` attribute), *Ran out of songs*, and the *Autopilot* and *Requests* switches.
The switches last until the app restarts; the **autopilot** and **requests** options set their
start values.

*Ran out of songs* is a problem sensor: on while autopilot is repeating songs (`reason:
repeating`) or has nothing at all to add (`reason: empty`, every song is queued already). An
automation on it can notify you to add songs to the catalogue.

Give the app **its own Mosquitto user, limited by an ACL**, not the Supervisor's MQTT login,
which reaches every topic on the broker. This app will serve guests; a bug in it shouldn't be
able to publish to other apps' command topics (locks, alarms).

1. Mosquitto broker → Configuration → **Logins**: add a user, e.g. `jukebox`, with a long
   random password. Under **Customize**, set `active: true`, `folder: mosquitto`.
2. `/share/mosquitto/acl.conf`:
   ```
   acl_file /share/mosquitto/accesscontrollist
   ```
3. `/share/mosquitto/accesscontrollist`. Once ACLs are on, a user that isn't listed gets
   nothing, so list **every** user that already uses the broker with full access:
   ```
   user addons
   topic readwrite #

   user homeassistant
   topic readwrite #

   # ...each of your existing logins, with: topic readwrite #

   user jukebox
   topic readwrite studio841/#
   topic readwrite homeassistant/+/studio841_jukebox/#
   topic read homeassistant/status
   ```
4. Restart Mosquitto, then set **mqtt_username** and **mqtt_password** here and restart the app.

## Good to know
- The Remote protocol is undocumented. After a VirtualDJ update, check the status page still
  shows the Automix list.
- If VirtualDJ is closed or the MacBook asleep, the page says *not connected*; the app waits.
