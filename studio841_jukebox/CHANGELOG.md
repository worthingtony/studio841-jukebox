# Changelog

## 0.9.0 - 2026-12-01
- **Genres** (#26; Tony, 2026-11-30: "set in the backend status page a genre. 80s or
  tech-house"). The `genres` option lists them. Each has a name, its own catalogue playlist and an
  optional Apple chart. `genre` sets the one to start with. Switch with HA's new **Genre** select
  or the picker on the Jukebox panel; the switch lasts until the app restarts, like the other
  switches. A switch changes:
  - the catalogue autopilot adds from, read on the next tick;
  - which artists it searches. Earlier searches stay cached, unused, until their genre comes back;
  - For you and the Charts tab.
  Songs already queued stay, and guests can still search for any song. A guest's artists from
  the last genre are forgotten. A genre's playlist that's empty or missing is retried each
  minute, not each tick. Without `genres`, the `catalogue` option works as before.
- **Charts from Apple** (Tony: "top charts in the web interface"). VirtualDJ's chart folders
  never answered a song listing through the Remote, so the Charts tab now reads Apple's public
  feeds: **Apple Music's Top 50** and, for a genre with a chart, the iTunes Store's top songs in
  that genre (e.g. **Top Dance**). One fetch every 30 s at most, each chart every 2 hours, with
  an 8 s timeout. Their ids are Apple track ids, so a pick plays like any Apple Music pick.
  Live versions are left out.
- **The venue's logo on the guest pages.** Upload it on the Jukebox panel ("Logo for the guest
  pages"): PNG, JPEG or WebP, up to 2 MB, checked by its first bytes. It's kept in the app's own
  `/data`, not in this repo. The request page, the welcome page and the card show it. On the dark
  pages a white-on-black logo blends in with no box around it (`mix-blend-mode: screen`), and the
  printed card shows it black on white. The panel's upload is ingress-only, like the rest of it,
  and takes only image types: a form on another site can't send those.

## 0.8.2 - 2026-11-30
- **For you stops asking GeniusDJ when it has nothing to give.** On 2026-11-30 LiveFeedback and
  GeniusDJ gave the same 50 unplayable songs (Pet Shop Boys, all unresolved `search://`) at every
  song change, all evening, and each read held the app up to ~15 s. Now it stops after 3 song
  changes in a row with nothing playable, until the app restarts. For you then uses the app's own
  picks, as it already did whenever they had nothing.
- **No more dropping songs onto GeniusDJ.** It never seeded GeniusDJ through the Remote
  (found 2026-11-29). The `genius_seed` option is retired and ignored.
- **The status page sums For you up in one line** instead of a 10-row table that repeated "same".
- **A phone that goes away mid-request is no longer logged as an error** (0.8.0 printed a
  traceback when an iPhone's sign-in pop-up closed).

## 0.8.1 - 2026-11-30
- **Text options lose stray spaces at either end** (not the passwords). A `request_url` pasted
  with a leading space put the space into the card's QR 3, where a phone camera may not see a
  link, and HA's device page dropped its "Visit" link.

## 0.8.0 - 2026-11-30
- **Phones on the guest Wi-Fi** (Tony, 2026-11-30: the existing guest Wi-Fi, after its captive
  portal's password; homelab `jukebox/APPLY.md` step 2). `phone_networks` is the guest network,
  `192.168.22.0/24`, by default.
  - Each phone may have `max_per_phone` (2) songs waiting, so one phone can't take every slot by
    inventing names.
  - Phones remember the guest's name. The kiosk on the house LAN still asks every time and has
    no per-device cap.
- **`/welcome`**, where the portal sends guests after the password. Every guest lands there, party
  or not, so it says "You're online" first, and shows a **Request a song** button only while the
  jukebox takes requests. No script: it opens inside the phone's sign-in pop-up.
- **The `/qr` card**, to print or show on the TV, in three steps:
  1. A QR that joins the guest Wi-Fi (`guest_wifi_ssid`; an open network, so no password inside).
  2. The portal password, printed (`portal_password`; blank leaves a line to write it on).
  3. "Already on our Wi-Fi?": a QR for the request page (`request_url`, or the address `/qr` was
     opened with). The sign-in lasts 30 days, so guests back for the next party come in here.
  - Only the house LAN gets `/qr`, since it prints the portal password. It prints in black on white.
- **Links from HA:** the status page (the Jukebox panel) links the request page, the welcome page
  and the card, and the device page in HA links the request page (`request_url`).
- New dependency: `segno` 1.6.6 (QR codes, pure Python).

## 0.7.4 - 2026-11-29
- **"Clear skipped songs" button in HA** (Tony: "clear them"). It takes the unplayed songs above
  the one playing out of the Automix list, bottom up, reading the list back after each.
  - Songs that already played stay, and the song playing and everything after it are never
    touched.
  - It does nothing unless a song is audibly playing.
  - On 2026-11-29 there were 30, 25 of them from a source VirtualDJ couldn't stream.

## 0.7.3 - 2026-11-29
- **The artist gap holds while songs are queued.** Right after 0.7.2's restart only Lisa
  Stansfield's search had come back, and autopilot added her three times in a row (19:18). While 2
  or more songs are queued it now waits for the queue to move or another artist's search to land.
  With fewer queued the gap gives way, so the music never stops.

## 0.7.2 - 2026-11-29
- **Far fewer songs from the same artist** (Tony: "way too many songs from the same artist in
  automix").
  - Autopilot keeps an artist out for **10 songs** (new option `artist_gap`; it was 3).
  - The count now includes songs that already played. With remove-played on they leave the
    list, so 0.7.1 only saw the 6 or 7 still queued.
  - Featured versions count as the artist: "Pet Shop Boys feat. Years & Years" is Pet Shop Boys.
- **Autopilot adds only songs VirtualDJ can play**: Apple Music ids and local files. At 19:14,
  28 unplayed songs sat above the one playing, and 23 of them were `netsearch://va` entries from
  the artist searches. Automix passes over what it can't stream, so they piled up. (0.7.1's
  report by kind found this.) The LiveFeedback/GeniusDJ log also counts its songs by kind.
- **More artists to choose from.** LiveFeedback's and GeniusDJ's suggestions join autopilot's pool,
  and their artists get searched too (30 artists at most). Until now the pool held only the 8
  party artists, about 40 songs each.

## 0.7.1 - 2026-11-29
- **For you leads with what DJs play next.** 15 s after each song starts, the app reads VirtualDJ's
  **LiveFeedback**, which sits inside GeniusDJ. Per the manual, VirtualDJ fills it by itself for
  the song playing, from what other DJs played right after it. Read-only.
  - If LiveFeedback has nothing playable, the app **drops the song playing onto GeniusDJ** and
    reads its suggestions (Tony: "seed geniusdj"). That's a write to GeniusDJ's folder, not
    Automix. The new `genius_seed` option (on) controls it.
  - 0.6.3's watch found that GeniusDJ alone doesn't follow the song.
  - Only songs VirtualDJ can play are offered (Apple Music ids, local files), and no live
    versions. The wider pool fills the rest of the tab.
- **Stranded songs, by kind.** On 2026-11-29 at 18:54, 26 unplayed songs sat above the one
  playing, with remove-played on. Automix seems to skip some entries. The warning and status page
  now say what kind they are (Apple Music, iDJPool, ...) and name the first few.
- The probe lists what's inside GeniusDJ, to find the LiveFeedback folder.

## 0.7.0 - 2026-11-29
- **Tabs on the request page** (Tony: "genius and charts could move into tabs").
  - **For you**, the default: songs that go well with what's playing.
  - **Charts:** VirtualDJ's chart lists (iTunes, Beatport, Shazam and so on), one chip per chart.
  - **Party list.**
  - Typing a search hides the tabs until the box is cleared. A kiosk left alone for 90 s goes
    back to the default tab.
- **Charts are read through the Remote, read-only:** one chart every 30 s, each again after 2
  hours, up to 40 songs each. The tab offers only songs the jukebox knows VirtualDJ can play:
  Apple Music ids and local files. The log counts what was left out, by kind (other streaming
  ids, unresolved `search://` entries, live versions), so we learn which charts are usable.
- **Songs above the one playing are split into played and stranded.** At 18:14 Automix was
  playing entry 21 of 27. Songs above it with a recent `lastplay` from VirtualDJ have played and
  are fine; only unplayed ones get the warning. The status page shows both.

## 0.6.3 - 2026-11-29
- **Read-only GeniusDJ watch.** 0.6.2's probe found GeniusDJ under Ideas (`geniusdj:`), holding
  6 songs. Now, at each song change, the app reads it and logs how many songs it holds, whether
  they changed since the last song, and the first three. The status page lists the last 10. It
  answers whether GeniusDJ follows the song playing by itself, so the app could use it without
  writing anything.
- The probe also lists the chart lists under Ideas → Charts (read-only), to design a Charts tab.

## 0.6.2 - 2026-11-29
- **No live versions** (Tony: "filter out live versions of stuff"). Autopilot, the suggestions,
  the request page's party list and search results all leave them out.
  - A live version is one whose title says so in brackets or as "live at/in/from" ("Live to
    Tell" is a studio song), or whose remix or album field says live, concert or unplugged.
  - Found by this: `party`'s Generation X song is "Dancing with Myself (Bbc in Concert: Live at
    Paris Theatre, 1 January 1981)".
- **New option `quick_mixes`, off by default.** DJ-pool short edits ("Quick Mix", "Quick Hit",
  "Short Edit") are left out like live versions, unless it's on. Autopilot had added Pet Shop
  Boys' "Axis" (2:06) and "Dreamland" (1:34) as quick mixes (Tony asked for this as an option).
- **After a start, autopilot waits up to 3 minutes for the artist searches before repeating a
  song**, as long as 2 or more songs are still queued. 0.6.1 repeated Paul Lekakis at once.
- **The GeniusDJ probe looks one level into "Ideas" and "Online Music".** The root listing (0.6.1)
  had Local Music, Online Music, Ideas, Stems and My Lists. If it finds a GeniusDJ folder, it logs
  how many songs it holds.

## 0.6.1 - 2026-11-29
- **Suggestions fill in after a restart.** They're worked out again whenever the pool grows. 0.6.0
  kept the first 2 for 5 minutes, because the artist searches arrive one every 30 s.
- **One suggestion per song.** 0.6.0 listed "West End Girls" and "Never Ever" twice each, once per
  album version.
- **The GeniusDJ probe tries other request flags.** In 0.6.0 the root came back with no subfolders:
  the request flag folder() sends (1) seems to ask for songs. The probe now tries flags 0, 2 and 3
  for the root, and logs each reply's opening tag and how many subfolders it held. Which flag the
  real Remote uses wasn't recorded on 2026-10-25.

## 0.6.0 - 2026-11-29
- **Suggestions on the request page:** "Goes well with what's playing", above the party list.
  - Why: with a small catalogue, autopilot queues almost all of it, so only one party song was
    left to tap (2026-11-29).
  - What it lists: 12 songs from autopilot's wider pool (other songs by the party list's artists
    and guests' artists), the best fit with the song playing first, at most 2 per artist.
  - It's worked out again when the song changes, and a tap on a card from a moment ago still
    works.
- **Read-only GeniusDJ probe:** once per run, the app lists VirtualDJ's root folders through the
  Remote, and how many songs a GeniusDJ folder holds, in the log and on the status page. It's the
  first step toward GeniusDJ suggestions.
- Wider searches now also run when requests are on and autopilot is off, so suggestions have
  songs.
- 0.5.0's wider searches found 1 song per artist until VirtualDJ's "only search online when there
  are no local results" option was turned off (2026-11-29). After that: 40 for Pet Shop Boys and
  31 for Stacey Q. DOCS.md says so.

## 0.5.0 - 2026-11-29
- **Autopilot picks beyond the catalogue** (Tony: "let autopilot pick"). It also chooses from
  other songs by the catalogue's artists, and by the artists guests have picked, found with
  VirtualDJ's own search. Those results carry tempo and key, so autopilot chooses by flow from
  hundreds of songs instead of 8, and stops running out.
  - It skips karaoke, instrumental, tribute, cover and live versions, and songs led by another
    artist ("Prince" isn't "Prince Royce").
  - Catalogue songs get a small edge when the flow is equal.
  - Another version of a song that's queued or just played counts as that song.
  - It searches one artist at a time, at most every 30 s, and each artist again after 6 hours.
  - The `autopilot_artists` option (on) turns it off.
- **Requests play sooner** (Tony: "put requests somewhere soon"). Flow can move a guest's pick
  back at most 1 song, not 2. Turns by name still come first.
- The status page shows how many songs autopilot can choose from.

## 0.4.2 - 2026-11-29
- The "nothing left to add" warning no longer ends "(runway short by 0)" when the runway is full.
  Since 0.4.0 that state is noticed on any tick, often with the runway full.

## 0.4.1 - 2026-11-29
- **Follows where Automix really is in its list.** On 2026-11-29 from 13:52 to 14:25, Automix
  played song 6 of 7 while the app took the top song for the one playing. So autopilot fed a
  two-song loop at the bottom (Pet Shop Boys, Donna Summer, Pet Shop Boys...), and a guest pick
  near the top never played. Now "playing" is the list entry on the audible deck. Guest picks,
  wait times, the runway, Now playing, Up next and Queue all count from there.
- If the song playing isn't in the list at all, it is Now playing and the top of the list is Up
  next. VirtualDJ took Lisa Stansfield out of the list as it started, after a double-click on the
  top song (2026-11-29 15:25). Autopilot never re-adds a song that's on a deck.
- When Automix is part-way down its list, the log and the status page say so once: the songs above
  won't play until you double-click the top song in VirtualDJ. HA's Queue has a `skipped`
  attribute with the count.

## 0.4.0 - 2026-11-29
- **Guests can search for any song**, not only the catalogue playlist (Tony, 2026-11-29: explicit
  songs are fine, no approval). The request page searches Apple's catalogue as they type and
  shows "From the party list" above "From Apple Music". A song that's in the party list keeps
  its party-list entry.
- Why Apple: VirtualDJ's streamed songs are `netsearch://ap<id>`, with Apple's own track id
  (Apple's lookup matched all 3 recorded paths). So a pick names exactly one song VirtualDJ can
  play, and what a guest types goes to Apple's search, never to VirtualDJ.
- Placing a searched pick: the app first asks VirtualDJ's own search for that artist and title.
  If VirtualDJ lists the same id, it adds VirtualDJ's entry, which carries tempo and key, so the
  pick is placed by flow. Otherwise it adds the song by its Apple id alone.
- Guards: Apple's search runs at most 15 times a minute for the whole page, with answers kept
  for an hour, so retyping costs nothing. A guest can only pick a song the page has shown. The
  same song under another path counts as already queued.
- **Ran out of songs** stays right across restarts. It's worked out on every tick, not only
  when autopilot adds a song, so it turns on as soon as nothing fresh is left.
- New options: `open_search` (on) and `search_country` (`US`).

## 0.3.1 - 2026-11-29
- The request page no longer says "Playing now" while Automix is off. It showed the top of the
  Automix list, which isn't playing then (first live test, 2026-11-29).

## 0.3.0 - 2026-11-29
- **Guest requests, kiosk first.** A request page on its own port (`request_port`, 8842), not
  through HA: guests search the catalogue, tap a song and type a first name, and see where it
  landed ("#3, in about 14 min"). Built for an iPad in Guided Access: it asks a name on every
  pick and tidies up after 90 s. The page shows now playing and the queue, with who picked what.
- Picks go in by turn: round-robin by name (everyone's first pick before anyone's second), ahead
  of autopilot's songs, never ahead of a song Automix has already loaded, and up to two slots
  later where the mix flows better. At most `max_per_name` (2) waiting per name,
  `max_guest_picks` (10) in all, and 6 picks a minute across the page. Names are letters only,
  and "Al", "al." and "A-l" count as one name.
- Guests pick from the catalogue by an opaque id: nothing they type reaches VirtualDJ, and no
  library path reaches the page. The page answers only `request_networks` (the house LAN), takes
  only small same-origin JSON posts, holds at most 32 connections, and sends a CSP that allows
  only its own script and style. If its port is taken, the jukebox runs on without it.
- **Requests** switch in HA, off by default (the `requests` option sets the start value). Off,
  or with VirtualDJ or its Automix off, the page says so and takes no picks.
- **Repeats rather than silence.** On 2026-11-28 the `party` playlist had 8 songs; by 12:27 all
  had played within `history_hours`, autopilot had nothing to add, and the music stopped at
  12:53. Now autopilot adds the song played longest ago instead.
- **Ran out of songs** in HA (a problem sensor): on while autopilot is repeating, or has nothing
  at all to add; its `reason` attribute says which. Hang a notification on it.
- Autopilot spaces artists: no artist again within 3 songs, while the list has anyone else.
- The status page shows whether requests are open, the ran-out warning, and who picked each song.

## 0.2.2 - 2026-10-26
- The access-list self-check has its own positive control. 0.2.1 listened to `#` for 5 s and
  said "reads OK" with the list **off** (first run, 2026-10-26 18:59), because nothing else on the
  broker is retained, so there was nothing to see. Now it publishes its probe **retained** first,
  then listens. With the list off, the broker hands the probe back and the check says OPEN. With
  it on, the publish is refused, so nothing comes back and the check says limited. The probe is
  cleared afterwards. Log lines: `ACL check: OPEN - …` or `ACL check: limited - …`.

## 0.2.1 - 2026-10-26
- No repeats across restarts: a song VirtualDJ played within `history_hours` (its own
  `lastplay`) isn't added again. Before, only the app's in-memory record counted, and two
  restarts wiped it: six songs came round again within the hour. Queued songs count as played.
- A stall clears sooner: the connection is dropped after 3 failed reads in a row, not 5
  (about 25 s, not 40). VirtualDJ dials back in within seconds.
- MQTT access-list self-check (#5). After connecting, the app listens to everything for 5 s
  and reports whether anything outside its own topics arrived. It then publishes once to
  `zzz-acl-probe/studio841_jukebox`, which a full-access subscriber should never see once the
  access list is on. The result is on the status page and in the log.

## 0.2.0 - 2026-10-26
- Home Assistant entities through MQTT discovery, under a "Studio 841 Jukebox" device:
  VirtualDJ (connected), Automix (running), Now playing (with artist, title, BPM, key and
  position), Up next, Queue (count, with the songs), and an Autopilot switch. The switch lasts
  until the app restarts; the `autopilot` option sets the start value.
- Needs its own Mosquitto login (`mqtt_username`, `mqtt_password`), limited by an ACL: see
  DOCS.md. Without one, the app runs as before with no entities.

## 0.1.2 - 2026-10-26
- Keys decode as VirtualDJ writes them: 1-12 minor and 13-24 major, both from A, and 0 means
  not analysed. 0.1.1 read A-flat minor (12) as A-flat major, and read 0 as A-flat minor
  when the song had a tempo. A song in A-flat major (24) showed the old reading was wrong.
- Status page: whether Automix is on, and how many songs it holds (the list still shows 12).
- The default catalogue is the `party` playlist.

## 0.1.1 - 2026-10-26
- A failed tick no longer drops the connection. 0.1.0 went back to waiting after one
  unanswered request while VirtualDJ still held the old connection, and sat there for an hour.
  Now it keeps going, and only after 5 failures in a row closes the connection so VirtualDJ
  dials again.
- TCP keepalive on the connection, so a dead link shows in under a minute, not ~16.
- Songs can be taken out of the Automix list (`<filedelete>`, checked against VirtualDJ).
- Autopilot warns once, not every 3 s, when the catalogue has nothing left to add.
- Adding a song still counts as done if Automix moved on a song during the read-back.

## 0.1.0 - 2026-10-25
- First build. Poses as a VirtualDJ Remote ("Studio 841 Jukebox"): reconnects on its own,
  shows now playing, the Automix list and the catalogue on a status page (HA ingress).
- Autopilot (off by default): keeps a runway of fallback songs in Automix, each chosen to flow
  from the one before (tempo and key), no repeats within `history_hours`.
- No guest requests yet.
