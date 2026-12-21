# Playback and streaming integration: plugin 0.1.10

## Playlist roles: show and request playlists

The plugin uses two FPP playlists, both chosen on the plugin's settings page (defaults `Show` and `Jukebox`). The former `BackgroundPlaylist` setting was removed; any saved value is ignored.

| Role | Setting | Request policy |
| --- | --- | --- |
| Show | `ShowPlaylist` | The main show's sequence/media entries. Never requested by the plugin; reported to the website (as `showCatalog`, opt-in, below) purely for listing. |
| Request catalog | `RequestPlaylist` | Visitors select from this playlist's entries. Play only the selected entry once, not the entire catalog. Do not interrupt an active visitor request with another visitor request. |

**Interrupt rule:** a song is interruptible when FPP is playing and its exact (sequence, media) pair is **not** an enabled single-file entry in the request playlist. Which FPP playlist is playing it does not matter. The request playlist (`Jukebox`) holds every song except the intermission songs. In practice, intermission and post-show songs (for example the `- POST` variants, or intermission songs inside the main show playlist) are interruptible, while real show songs and previously requested songs, which are in the request playlist, are not. The request playlist is refreshed from FPP at most every 10 seconds while a request is queued or active, so songs added or removed are recognized within that window. If the lookup fails or the request playlist is empty, nothing is treated as interruptible (requests wait for the current song to finish).

FPP owns all playback scheduling. The plugin does not start playlists, enable repeat, or upload files. All required sequences and media must already exist on the player.

### Intended app-side request flow

1. Offer only enabled, supported song entries from the configured request playlist (see **Catalog** below for how to obtain the exact list from the plugin itself, avoiding spelling mismatches). Keep a stable app song ID mapped to the exact FPP sequence/media filenames. Apply visitor duplicate, cooldown, and availability rules on the backend.
2. Send each accepted selection to the player using the response format below. The plugin queues selections in arrival order, deduplicating by `requestId` for the lifetime of the running helper. A request is always for one song, never a whole playlist.
3. If the player is currently playing an interruptible song (one not in the request playlist, see the interrupt rule above), the plugin immediately inserts the selected song.
4. If a request-playlist song (a show song or earlier request) is playing, the plugin uses after-current insertion: finish the current song, then play the requested song. Further requests wait in the plugin's FIFO queue. The app cannot override this protection with `when`; that field is ignored.
5. The plugin keeps only one FPP insertion pending/playing at a time; it waits for reports confirming that request started and then left playback before dispatching another. This matters because FPP has a single pending-insert slot, not a multi-request FIFO. While paused or stopping, new queued requests are held. If the same song is already playing when requested again, an elapsed-position reset or intervening track change is required before recognizing the requested replay.
6. After an inserted song finishes, FPP resumes the original playlist. Immediate insertion resumes the paused position where supported; after-current insertion resumes at the next item. Do not assume an interrupted song is skipped or the playlist restarts from item one. The next queued request is inserted when the previous one is confirmed finished (normally immediately interrupting the resumed intermission/post-show song); if there are no requests, that playlist continues. A brief resumption can occur between requests while reports catch up.
7. If FPP is idle, the same bounded insertion plays only the selected song once; there is no suspended playlist to return to. Start/schedule the intermission/post-show playlist in FPP first if return to it is required. A request-playlist song is never deliberately interrupted: the first pending request waits for its current item to finish. Manual/scheduled playback changes can affect subsequent ordering and should be coordinated with request operation.

Example: the post-show playlist plays a song not in the request playlist → visitor requests a song → that song is interrupted → the selected song plays once → the post-show playlist resumes. With no requests, it continues.

The helper log records each received request, each reason a queued request is being held (awaiting a start confirmation, minimum gap), and whether each submission interrupted or waited for the current song. A warning is logged (once per reason) when a submitted song never starts: FPP went idle for over 15 seconds, a different song started instead, or the expected start passed (current song's remaining time, or immediately for an interrupt, plus 15 seconds). The queue stays held; this is diagnostic only.

### Single-song response contract

Plugin 0.1.5 advertises `capabilities: ["singleSongQueueV1"]` in status reports. **Require this capability before enabling this workflow.** Older versions ignore entry selectors and would play the whole named playlist. The status schema remains version 2; the capability identifies the request protocol separately.

Respond to a status POST with an optional `play` object:

| Field | Behavior |
| --- | --- |
| `playlist` | Required, must exactly match the currently configured request playlist name. This is the source catalog, NOT a command to play the whole playlist. |
| `sequence` | Required exact sequence filename, including `.fseq`, uniquely identifying an entry in the main section of that playlist. |
| `media` | Optional exact media filename. Send it when available to check the sequence/media mapping and disambiguate entries. |
| `requestId` | Required nonempty string, unique per visitor selection. Repeated delivery of the same ID does not enqueue it again during the current helper run. |
| `playlistIndex` | Optional positive integer assertion of the current 1-based entry position across lead-in/main/lead-out (including disabled rows). A mismatch is rejected, not silently redirected. Prefer filename matching instead of maintaining indexes. |
| `when` | No longer controls playback. Ignored if present; the plugin decides immediate versus after-current from current playback and protects active requests. |

For example, respond with `{ "play": { "playlist": "Jukebox", "sequence": "Candy Cane Lane.fseq", "media": "Candy Cane Lane.mp3", "requestId": "visitor-request-123" } }`, using filenames exactly as returned by the **catalog** (below). Return `{}` or `{ "play": null }` when there is no new selection.

The plugin reads the configured request playlist before each dispatch, resolves the song afresh, and passes the same index as both FPP insertion start and end arguments. For example, item 5 uses `Insert Playlist Immediate` or `Insert Playlist After Current` with arguments `["Jukebox", "5", "5"]`. **Only item 5 plays. There is no whole-playlist fallback and no need for separate single-song playlists.** The plugin never changes the playlist file to make this happen.

Keep the request playlist unshuffled and free of nested playlists/dynamic entries, which can change item positions. Requested entries must be enabled simple sequence or sequence+media entries in its main section, with no prefixes, random file modes, or `playOnce` flag. Missing, ambiguous, disabled, unsupported, or changed mappings are rejected. Avoid editing the playlist between dispatch and playback; FPP can load a deferred insertion later, so concurrent edits cannot be made atomic by the plugin's validation.

### Catalog: exact song names for the request UI

The plugin can report every selectable song's `sequence`, `media`, `title` (sequence-derived display name), and current `playlistIndex`, taken directly from the configured request playlist — eliminating spelling/extension mismatches between the app and FPP. The plugin never discovers or publishes this on its own; the website must opt in:

1. Reply to a status POST with `"wantCatalog": true` once (or whenever a refresh is wanted, for example after an operator edits the playlist).
2. The plugin fetches the live playlist (subject to the same 10-second minimum refresh as the request-playlist key lookup) and includes `"catalog"` — a list of `{ "sequence", "media", "title", "playlistIndex" }` objects — starting with its *next* status report. The field is omitted entirely until the first successful fetch; an empty list after that means the playlist has no selectable songs.
3. Use `sequence`/`media` from `catalog` verbatim in `play` requests. `title` is the sequence filename without its directory or `.fseq` extension — a reasonable default label, not a styled display name.

Grouping requestable songs by tag (for example "show songs", "movie moments", "opening and closing") and letting an admin set a friendlier display name than the raw filename are **website features, not part of this plugin or repository**. FPP has no concept of song tags or an alternate display name per playlist entry. The website should key its own tag/display-name records by the exact `sequence`/`media` pair from `catalog` (not `title`, which is derived and not guaranteed unique-looking) and degrade gracefully for catalog entries it has not tagged yet, since the plugin does not supply or track that metadata.

### Show catalog: listing the main show's songs

The configured show playlist (`ShowPlaylist`, default `Show`) is never played or requested by the plugin — it exists purely so the website can list the show's songs. Its songs are also entries in the request playlist (`Jukebox` contains every song except the intermission songs), so under the interrupt rule they are not interruptible. Reporting follows the same opt-in contract as the request catalog, with its own field names so the two stay independent:

1. Reply to a status POST with `"wantShowCatalog": true` once (or whenever a refresh is wanted, for example after an operator edits the show playlist).
2. The plugin fetches the live show playlist (subject to the same 10-second minimum refresh) and includes `"showCatalog"` — a list of `{ "sequence", "media", "title", "playlistIndex" }` objects, same shape as `catalog` — starting with its *next* status report. The field is omitted entirely until the first successful fetch; an empty list after that means the playlist has no selectable songs.
3. The show playlist is subject to the same requirements as the request playlist: unshuffled, no nested/dynamic entries, enabled simple sequence or sequence+media entries only.

### Volume control

An admin on the website can set the player's output volume the same way requests select a song: reply to a status POST with an optional `volume` field, a plain integer 0-100 (percent). For example `{ "volume": 45 }`. There is no admin-facing UI on the plugin's settings page for this; the website is the only source of a desired volume. The website sends it only after an admin sets it, and stops once the plugin reports that value (see **How the website works**).

`volume` may be sent alongside `play` in the same reply. A value that is missing, not a plain integer, a boolean, or outside 0-100 is rejected and logged; the previously applied volume is left alone. The plugin runs FPP's `Volume Set` command with the new value only when it differs from the last volume it successfully applied this run — so sending the same `volume` on every status reply (as a simple admin UI naturally would) does not resend the command every 500 ms. That "last applied" value is in memory only and resets on helper restart, so the first reply after a restart is always applied once, even if it repeats what was already set.

If the `Volume Set` command fails (FPP API error, helper offline, etc.), the plugin logs it and does not update its last-applied value, so the same `volume` is retried on the next status exchange. There is no separate acknowledgement field for volume the way `requestQueue`/`failed` acknowledge song requests; instead, every status POST's own payload includes `volume` (see **JSON fields** below) — FPP's actual current output volume, read back for free from the same `/api/fppd/status` call the plugin already makes. Compare that reported value against what was last sent to detect whether a change has taken effect (including one made outside the website, such as a physical control or the FPP UI).

### Queue status, delivery, and recovery

Every status POST includes `requestQueue` with `queued` (waiting request IDs in FIFO order), `active` (the single submitted request ID, or null), and `started` (whether matching playback has been observed). These existing keys are unchanged. This snapshot is taken before that exchange's response is processed; an accepted selection normally appears in a subsequent report. `active` with `started: false` can mean waiting for the current song to finish, waiting for FPP to start, or an uncertain insertion outcome. Do not show it as confirmed now-playing.

The additional `requestDeliveryV1` capability (alongside `singleSongQueueV1`, still schema version 2) advertises these additional `requestQueue` fields:

| Field | Meaning |
| --- | --- |
| `sessionId` | Random 32-character lowercase hex string, stable for this `SongRequests` instance and rotated on helper restart or scheduler queue reset. Reconcile a changed session before redelivering a backlog. |
| `received` | Up to 100 most recently accepted distinct request IDs, oldest first, including requests already submitted, completed, or failed. Receipt is not playback confirmation. Repeated same-ID delivery does not append again or reset retry state. Eviction from this list does not remove lifetime deduplication; absence alone is not proof of nonreceipt. |
| `retry` | Null when no lookup retry is pending; otherwise `{ "id": "visitor-request-123", "attempt": 1, "maxRetries": 3, "retryAtMs": 1797500010000 }`. `attempt` is the scheduled retry number (1–3 after the initial attempt); `retryAtMs` is advisory player UTC Unix epoch milliseconds. Execution uses a monotonic deadline, unaffected by wall-clock changes. |

Only transient `RuntimeError` failures resolving the requested entry **before any insertion command** are retried, including local API errors (such as HTTP 503) and JSON decoding failures. The request stays at the FIFO front with delays of **10, 20, then 40 seconds**, measured after each lookup failure. No extra sleep or failure acknowledgement is added during backoff; the next successful status exchange exposes the metadata. Retry execution also requires eligible playback and successful status exchanges, so it can occur later than the advertised timestamp. Success clears retry state before reserving the insertion. The fourth lookup failure (initial attempt plus three retries) drops the request, clears retry state, and reports its ID through the existing `failed` path; later requests can proceed. Permanent `ValueError` mapping/validation failures drop immediately, including during a retry. Neither case removes the ID from deduplication.

#### Site delivery retry

The site stores each dispatch's `sessionId` (from the latest valid snapshot) and the immutable selector (`requestId`, `playlist`, `sequence`, optional `media`/`playlistIndex`). Resending the same payload with the same `requestId` is idempotent: the helper ignores a known ID for the life of its session.

- **Schedule:** if a later valid snapshot in the same session has never acknowledged the ID, resend after 5, 10, then 20 seconds (initial attempt plus three retries), each delay measured from the previous attempt (cumulative 5s, 15s, 35s), one resend per status exchange at most. The timer only advances on valid same-session snapshots; a site-to-helper outage does not consume retries.
- **Acknowledgement:** the ID appearing in `queued`, `active`, or `received` stops delivery retries permanently, even if it later disappears from `received`. Receipt is not playback.
- **Never replay when:** `sessionId` changed (helper restart or queue reset), `requestDeliveryV1`/`sessionId`/`received` is missing or malformed, command history is uncertain (a prior attempt may have been delivered but its reply was lost across a session change), or the ID was acknowledged and then vanished. Reconcile by operator or an explicit new decision instead.
- **Definitive rejection:** `failed` naming the ID stops delivery retries. Mark it failed only when a valid queue snapshot excludes the ID from both `queued` and `active` (for example, lookup retries exhausted: the ID is in `received` but no longer queued or active, which is a definitive pre-insertion rejection). If it remains queued/active, or the snapshot is missing/malformed, retain it as uncertain; an insertion may already have succeeded.
- **Exhaustion:** after the final retry with no acknowledgement or rejection, mark delivery *unconfirmed*. Do not cancel or mark it failed solely because a timer expired; the insertion may have been accepted.
- **Availability:** intake stays open during retry, lookup backoff, and held playback, subject to normal limits. A held insertion still gates all later playback commands, and an explicit admin pause remains effective.

Fast visitor selections are queued, not rejected for arriving less than 10 seconds apart. Actual insertion commands remain at least 10 seconds apart; very short songs may leave a gap before the next request. Up to 100 requests may wait in addition to the active one. The optional `failed` field reports a rejected selection or submission error by request ID. Command errors still cause a 15-second pause; there is no automatic command retry.

The backend should keep a durable record of visitor requests and acknowledge delivery from `requestQueue`, retaining the same ID if an exchange needs redelivery. Queue contents and ID deduplication are **in memory only** and reset when the helper restarts (including plugin updates) or consumes the scheduler's `reset_queue` sentinel; reset also clears `received`/`retry` and rotates `sessionId`. Do not blindly replay a previously accepted backlog after a session change. Already-submitted FPP playback can outlive the helper or queue reset. Exactly-once delivery across restarts is not provided. This protocol does not provide queue cancellation, manual skip, or an operator reset endpoint.

A command/network failure after reserving an insertion keeps that request active to avoid overwriting FPP's pending slot or duplicating a song; **it is never retried**, and `retry` remains null. Matching playback can reconcile an insertion that actually succeeded. If matching playback is never observed, the queue intentionally stays held: inspect FPP and the helper log, resolve/clear any pending playback, then restart the helper and reconcile the backend backlog before sending more requests. Resending a failed ID during the same helper run does not retry it; use a new ID only after explicitly deciding a fresh attempt is safe.

Use actual `playlist`, `sequence`, and `media` reports to display playback. An accepted HTTP exchange or predicted `next` track is not proof a request started/completed. Missed very short songs, manual seeks/replays, and manual/scheduled changes can make completion ambiguous; the queue deliberately avoids guessing when it has never observed the submitted song start. The plugin does not attach a request-instance ID to FPP playback. Queue advancement also requires successful status exchanges with the website, so connectivity loss holds undispatched requests rather than submitting them offline.

## How the website works

This section describes the website's behavior so the plugin's behavior can be reasoned about against it. The website is a Node app on Azure App Service; the plugin is its only source of player state.

**Request hours and modes.** Requests are accepted only in `requests` mode, which runs during the saved daily request hours (Admin → Request hours, `America/New_York`, overnight allowed; the built-in default of 9:30–11:00 PM from `config/schedule.json` applies only until hours are saved), and only while the admin pause switch is off. Set the request start to match the FPP scheduler's jukebox/post-show start (currently 9:16 PM). Before the start, the site is in `scheduled` mode (show times) or `closed`. The site does not start FPP playlists; scheduling stays in FPP.

**Song list.** The requestable songs come only from the plugin's `catalog` (the `Jukebox` playlist), keyed by the exact `sequence`/`media` pair. The site sends `wantCatalog: true` at startup, every 10 seconds until a catalog arrives, then about every minute (or sooner after an admin refresh). The `showCatalog` is requested the same way and is used only to list/vote on show songs. Admin groups and display names are website-only metadata.

**Visitor rules (enforced on the site).** The first name must be 1–20 characters, start with a letter, and contain only letters, spaces, periods, apostrophes or hyphens, and pass the name filter (the `obscenity` English dataset, plus `blockedWords` in `config/schedule.json`; `allowedNames` there exempts real names the dataset flags, such as Analise). At most 10 requests wait on the site (not counting one already handed to the plugin). A visitor may have one waiting request per browser (a signed random cookie, so devices on the same Wi-Fi are separate). A song already waiting, or currently playing, cannot be requested. Requests are rate limited per IP. Accepting a request means the **site** accepted it; it does not mean the plugin received it or that it will play.

**Dispatch (one at a time).** On each plugin status report, if the site is in `requests` mode, not paused, has no pending request, and has a waiting request, it removes the oldest one, marks it *pending*, and returns it as `play` (`playlist`, exact `sequence`, `media`, `requestId`; never `when`). The site does not decide interrupt versus after-current; the plugin does. A request stops being pending when the plugin reports it started (`requestQueue.active` equals its ID and `started` is true while playing), so the next waiting request is normally handed over while the previous one is still playing and waits in the plugin queue. The site never has more than one handed-over request that has not started.

**Pending states.** `waiting` (handed over, not started), `retrying` (see **Site delivery retry** and the plugin's lookup-retry metadata), `uncertain` (the plugin reported `failed` but the ID may still be queued/active, or the snapshot was unusable), and `unconfirmed` (the start deadline passed). The deadline is set when the request is handed over: the current entry's remaining time plus 120 seconds. Passing it does not mean failure and cannot cancel anything at FPP. `uncertain` and `unconfirmed` hold further dispatch and show a warning, but visitors can keep submitting requests.

**Outcomes.** `played` is recorded after a request that was seen starting later leaves playback. `failed` is recorded only when `failed` names the ID and a valid snapshot shows it neither queued nor active. `cancelled` is an admin reset. A request that disappears with none of these is shown to the visitor as unconfirmed, never as played.

**Admin controls.** Pause stops intake, dispatch and delivery retries. Remove/Clear affect only requests still waiting on the site, not one already handed to the plugin. *Reset stuck request* (only offered while a request is held) forgets the site's pending request, records `cancelled`, and automatically pauses requests; it cannot cancel an insertion at FPP, so check FPP and the helper log first. The admin Status line shows the current dispatch blocker, the plugin's acknowledgement of the pending ID, and a warning if more than one helper session ID reported within 30 seconds.

**Playback display and volume.** "Now playing" comes from the reported `playlist`/`sequence`/`media`. v2 timing is treated as stale after 3 seconds (older reports after 30 seconds). The plugin's `next` is only a preload hint. The admin volume is saved on the site, but it is sent as `volume` on replies only after an admin sets it during the current site run, and it stops being sent once the plugin reports that value. A site restart never re-sends a saved volume on its own. The reported volume is shown in Admin for comparison.

**State and restarts.** The waiting queue, pending request, outcomes and delivery counters are in site memory and are cleared by a site restart or deploy. A changed plugin `sessionId` (helper restart or queue reset) stops automatic redelivery, because the site cannot tell whether an earlier copy was accepted. FPP Connect uploads or a reboot that restart the helper can therefore leave a request unconfirmed rather than replayed.

**What the site never does.** It never retries an insertion command, never marks an uncertain request as failed or played, never cancels playback at FPP, and never sends a second request until the first has started.

**Logs.** Each event is a JSON line in the App Service console log and the daily event file (and Table Storage if configured), keyed by request `id`: `request` (accepted), `fpp-dispatch` (exact payload, deadline, retry attempts), `fpp-response` (the reply carrying it), `fpp-status` (plugin queue snapshot, including `sessionId`, `queued`, `active`, `received`), `queue-status` (why dispatch is held), `plugin-sessions`, `rejected`, `play` and `request-result`. A `fpp-response` for an ID followed by same-session `fpp-status` entries that never list it is the site-side evidence that the plugin did not acknowledge it. Timestamps are UTC; the daily file is grouped by the show's local date.

## Transport and cadence

The plugin still POSTs JSON to `/api/fpp/status` with the existing `X-Api-Key` header and accepts the existing `{ "play": ... }` response. No audio bytes or audio URLs are transmitted. The app maps sequence/media filenames to its own authorized audio assets.

Reports now target **500 ms start-to-start**, subtracting local API and website request time. Requests are serial; there is no backlog or catch-up burst. Slow requests (10-second per-request timeout) can exceed this target. Reporting errors use a 3-second target; failed playback commands retain their existing 15-second retry pause. Disabled/unconfigured helpers check settings every 5 seconds. This is best-effort synchronization, not a hard real-time guarantee.

With fast requests, a transition is normally detected within approximately 0–500 ms, plus local lookup/upload time. An app polling its backend every 500 ms adds another 0–500 ms plus network time. Push updates via SSE/WebSocket can remove that extra polling delay. Two reports per second is approximately 172,800 reports per continuously enabled player per day; avoid writing every report permanently to a database.

## JSON fields

Existing fields remain: `playing`, `playlist`, `sequence`, `media`, `title`, `secondsPlayed`, `secondsRemaining`, and optional `failed`. `title` is sequence-derived; use raw `sequence` and `media` to identify assets rather than the display title.

| New field | Type | Meaning |
| --- | --- | --- |
| `schemaVersion` | integer | `2` for this contract. Older plugins omit it. |
| `status` | string | Raw FPP status name, such as `playing`, `paused`, `idle`, or `stopping gracefully`. |
| `paused` | boolean | True when FPP reports `paused`. Legacy `playing` remains true while paused; do not use it alone to advance audio. |
| `millisecondsPlayed` | integer | Nonnegative current-entry elapsed position. Uses FPP `milliseconds_elapsed` when available; otherwise whole seconds multiplied by 1000. |
| `millisecondsRemaining` | integer | Nonnegative remaining position. Uses FPP `milliseconds_remaining` if available; otherwise whole seconds multiplied by 1000. This is usually coarse. |
| `positionPrecisionMs` | integer | `1` when FPP provides milliseconds, otherwise `1000`. Indicates source resolution, NOT guaranteed playback/synchronization accuracy. |
| `remainingPrecisionMs` | integer | Same resolution indicator for remaining time. Do not schedule an exact transition from coarse remaining time. |
| `sampledAtMs` | integer | UTC Unix epoch milliseconds at the estimated midpoint of the local FPP status request, before next-track lookup/upload. Requires a correctly synchronized player clock. |
| `sampleDurationMs` | integer | Local status request round-trip duration, measured with a monotonic clock. Midpoint timestamp uncertainty is approximately half this duration plus FPP processing effects. |
| `reportIntervalMs` | integer | Target interval, `500`; not a promise of actual arrival interval. |
| `next` | object or null | Advisory next entry, described below. Always present; null explicitly clears a previous hint. |
| `volume` | integer | FPP's actual current output volume, 0-100, read from `/api/fppd/status`. Reflects reality, including a change made outside the website (physical control, FPP's own UI) and whether a `volume` the website just sent has taken effect yet. |

Idle/missing timing defaults to zero. Missing/invalid native millisecond fields fall back to whole seconds. A millisecond field does not imply sample-accurate timing; FPP itself may update its position in frames or other intervals.

## Next-track preloading

When present, `next` contains `playlist` (string), `playlistIndex` (1-based integer), `sequence`, `media`, `title` (strings), and `estimated: true`.

The plugin reads FPP's live `/api/player` playlist snapshot, checks playlist name, position, and current filenames against the sampled status, and identifies the next enabled simple sequence/media entry. It can cross lead-in/main/lead-out sections and skips explicitly disabled entries. It deliberately returns null for shuffled playlists, unsupported/failed APIs, mismatched snapshots, end-of-playlist, ambiguous repeat boundaries, and intervening commands, pauses, branches, dynamic entries, or other unsupported entry types. It does not predict the next scheduled playlist or a return from an inserted playlist.

**Every hint is advisory.** Pending inserted requests and schedule/manual changes are not fully exposed by the snapshot and can override it. Use the hint to fetch/buffer an asset silently, not to auto-start audio or show it as confirmed now-playing. Replace or clear cached hints on every report; cancel obsolete downloads when practical. Only switch after the current `sequence`/`media` confirms the new track. Repeated playback of the same file can be detected through an elapsed-position reset; filenames alone are not a unique playback-instance ID.

## App implementation checklist

1. Accept the new fields without removing support for old plugins. When milliseconds are absent, fall back to `secondsPlayed * 1000`. Persist/cache the newest report per player and expose the new fields unchanged to clients. Retain the original `sampledAtMs`; never replace it with API response time.
2. Record backend `receivedAtMs` and include fresh backend `serverNowMs` on status responses. Use `Cache-Control: no-store`; do not serve cached HTTP responses as fresh playback samples. Reject invalid or clearly stale/future sample timestamps and handle player restarts/clock corrections rather than blindly trusting device time.
3. Synchronize the FPP/player and backend clocks using NTP. Estimate browser-to-server clock offset using a small request/response midpoint measurement; prefer low-RTT samples. Do not subtract raw browser time from a player timestamp without accounting for clock offsets. Server receive time alone omits plugin-to-server transit delay.
4. With aligned clocks, estimate current position as `millisecondsPlayed + (estimatedServerNowMs - sampledAtMs)` only while playback is advancing. Freeze at `millisecondsPlayed` while paused and stop audio when idle or no playable media is reported. Handle global pauses and non-media entries as silence, not as the last audio track continuing. Bound extrapolation by a freshness limit (for example 3 seconds); if reports stop, show reconnecting and stop extrapolating instead of drifting forever. Remaining time is approximate; never use its expiry as proof that the next track started.
5. On a confirmed track change, select the matching app asset (reuse a preloaded one), seek to the estimated current position once ready, then play. Recompute the target after buffering, not just when the request began. Respect browser autoplay consent. Reset timing on replay/seek/backward jumps and handle pause/resume explicitly.
6. Between reports advance with the browser's monotonic clock. Do not seek on every 500 ms update: ignore tiny drift, gently correct moderate drift with bounded playback-rate adjustments, and seek for large discontinuities. Tune thresholds to asset encoding, browser/device output latency, and source precision. Account for optional user latency adjustment/Bluetooth output delay; plugin position is not a measurement of sound arriving at a listener's ears.
7. Treat `next` strictly as a replaceable preload hint, never a committed queue or an exact start-time announcement.

## Example values

A report might have `schemaVersion = 2`, `sequence = "Jingle Bells.fseq"`, `media = "Jingle Bells FM.mp3"`, `title = "Jingle Bells"`, `millisecondsPlayed = 18234`, `millisecondsRemaining = 42000`, `positionPrecisionMs = 1`, `remainingPrecisionMs = 1000`, `sampledAtMs = 1797500000000`, `sampleDurationMs = 8`, and `reportIntervalMs = 500`.

At aligned server time `1797500000250`, advancing playback is estimated at `18484` ms. A hint might identify `next.sequence = "Silent Night.fseq"` and `next.media = "Silent Night FM.mp3"`; preload it, but wait for an actual current-track report before switching.