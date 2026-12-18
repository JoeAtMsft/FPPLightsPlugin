# Playback and streaming integration: plugin 0.1.4

## Playlist roles: Post-Show and Jukebox

The intended show has two separate FPP playlists:

| Playlist | Role | Request policy |
| --- | --- | --- |
| `Post-Show` | Background playlist containing three songs in its main section, started/scheduled in FPP with repeat enabled. | All three entries are interruptible. Resume the background playlist after a requested song finishes. |
| `Jukebox` | Catalog of songs visitors may request. These songs do not have to appear in `Post-Show`. | Play only the selected entry once, not the entire catalog. Do not interrupt an active visitor request with another visitor request. |

The example `Post-Show` sequence filenames are `Here Comes Santa Clause - POST.fseq`, `The Christmas Song - POST.fseq`, and `Jingle Bells - POST.fseq`. The `-POST`/`- POST` suffix identifies the background sequence variants in this installation; media filenames need not have that suffix. Use exact configured playlist names and sequence/media filenames for matching. Do not strip the suffix when identifying playback or assume a background variant is the same sequence as its requestable version. A friendly display label may omit the suffix without changing the underlying identity.

FPP owns the repeating background playback. The plugin does not start `Post-Show` automatically, enable repeat, upload files, or discover/publish the `Jukebox` catalog. Configure the FPP schedule/start options and maintain the app's catalog mapping separately. All required sequences and media must already exist on the player.

### Intended app-side request flow

1. Offer only enabled, supported song entries from `Jukebox`. Keep a stable app song ID mapped to the exact FPP sequence/media filenames. Do not expose the three `Post-Show` variants merely because they are currently playing. Apply visitor duplicate, cooldown, and availability rules on the backend.
2. Send each accepted selection to the player using the response format below. The plugin queues selections in arrival order, deduplicating by `requestId` for the lifetime of the running helper. A request is always for one song, never a whole playlist.
3. If the player is playing a sequence in `Post-Show` whose filename ends in `-POST.fseq` or `- POST.fseq` (case-insensitive), the plugin immediately inserts the selected song. For example, `Jingle Bells - POST.fseq` is interrupted by a request for `Candy Cane Lane.fseq`.
4. If any other song is playing, the plugin uses after-current insertion: finish the current song, then play the requested song. Further requests wait in the plugin's FIFO queue. For example, a request for `Fancy Like Christmas.fseq` never interrupts `Candy Cane Lane.fseq`. The app cannot override this protection with `when: "now"`.
5. The plugin keeps only one FPP insertion pending/playing at a time; it waits for reports confirming that request started and then left playback before dispatching another. This matters because FPP has a single pending-insert slot, not a multi-request FIFO. While paused or stopping, new queued requests are held. If the same song is already playing when requested again, an elapsed-position reset or intervening track change is required before recognizing the requested replay.
6. After an inserted song finishes, FPP resumes the original playlist. Immediate insertion resumes the paused position where supported; after-current insertion resumes at the next item. Do not assume an interrupted background song is skipped or `Post-Show` restarts from item one. The next queued request is inserted when the previous one is confirmed finished (normally immediately interrupting the resumed background); if there are no requests, the background loop continues. A brief background resumption can occur between requests while reports catch up.
7. If FPP is idle, the same bounded insertion plays only the selected song once; there is no suspended background playlist to return to. Start/schedule `Post-Show` in FPP first if return to that loop is required. A non-POST song or another playlist is never deliberately interrupted immediately: the first pending request waits for its current item to finish. Manual/scheduled playback changes can affect subsequent ordering and should be coordinated with request operation.

Example: `Post-Show: Here Comes Santa Clause - POST` → visitor requests a song from `Jukebox` → background playback is interrupted → the selected song plays once → `Post-Show` resumes. With no requests, the three background songs continue repeating.

### Single-song response contract

Plugin 0.1.4 advertises `capabilities: ["singleSongQueueV1"]` in status reports. **Require this capability before enabling this workflow.** Older versions ignore entry selectors and would play the whole named playlist. The status schema remains version 2; the capability identifies the new request protocol separately.

Respond to a status POST with an optional `play` object:

| Field | Behavior |
| --- | --- |
| `playlist` | Required, exactly `"Jukebox"`. This is the source catalog, NOT a command to play the whole playlist. |
| `sequence` | Required exact sequence filename, including `.fseq`, uniquely identifying an entry in the main section of `Jukebox`. |
| `media` | Optional exact media filename. Send it when available to check the sequence/media mapping and disambiguate entries. |
| `requestId` | Required nonempty string, unique per visitor selection. Repeated delivery of the same ID does not enqueue it again during the current helper run. |
| `playlistIndex` | Optional positive integer assertion of the current 1-based entry position across lead-in/main/lead-out (including disabled rows). A mismatch is rejected, not silently redirected. Prefer filename matching instead of maintaining indexes. |
| `when` | No longer controls playback. Ignored if present; the plugin decides immediate versus after-current from current playback and protects active requests. |

For Candy Cane Lane, respond with `{ "play": { "playlist": "Jukebox", "sequence": "Candy Cane Lane.fseq", "media": "Candy Cane Lane.mp3", "requestId": "visitor-request-123" } }`. Substitute the actual uploaded filenames. For Fancy Like Christmas, send its filenames and a new ID, even if Candy Cane Lane is still playing. Return `{}` or `{ "play": null }` when there is no new selection.

The plugin reads `/api/playlist/Jukebox` before dispatch, resolves the song afresh, and passes the same index as both FPP insertion start and end arguments. For example, item 5 uses `Insert Playlist Immediate` or `Insert Playlist After Current` with arguments `["Jukebox", "5", "5"]`. **Only item 5 plays. There is no whole-playlist fallback and no need for separate single-song playlists.** The plugin never changes the `Jukebox` file to make this happen.

Keep `Jukebox` unshuffled and free of nested playlists/dynamic entries, which can change item positions. Requested entries must be enabled simple sequence or sequence+media entries in its main section, with no prefixes, random file modes, or `playOnce` flag. Missing, ambiguous, disabled, unsupported, or changed mappings are rejected. Avoid editing `Jukebox` between dispatch and playback; FPP can load a deferred insertion later, so concurrent edits cannot be made atomic by the plugin's validation.

### Queue status, delivery, and recovery

Every status POST includes `requestQueue` with `queued` (waiting request IDs in FIFO order), `active` (the single submitted request ID, or null), and `started` (whether matching playback has been observed). For example: `{ "queued": ["visitor-request-124"], "active": "visitor-request-123", "started": true }`. This snapshot is taken before that exchange's response is processed; an accepted selection normally appears in a subsequent report. `active` with `started: false` can mean waiting for the current song to finish, waiting for FPP to start, or an uncertain insertion outcome. Do not show it as confirmed now-playing.

Fast visitor selections are queued, not rejected for arriving less than 10 seconds apart. Actual insertion commands remain at least 10 seconds apart; very short songs may leave background playback/a gap before the next request. Up to 100 requests may wait in addition to the active one. The optional `failed` field reports a rejected selection or submission error by request ID. Command errors still cause a 15-second pause; there is no automatic command retry.

The backend should keep a durable record of visitor requests and acknowledge delivery from `requestQueue`, retaining the same ID if an exchange needs redelivery. Queue contents and ID deduplication are **in memory only** and reset when the helper restarts (including plugin updates); do not blindly replay a previously accepted backlog after a restart. Already-submitted FPP playback can outlive the helper. Exactly-once delivery across restarts is not provided. This protocol does not provide queue cancellation, manual skip, or an operator reset endpoint.

A validation failure before submission drops that request and reports `failed`; later requests can proceed. A command/network failure after reserving an insertion keeps that request active to avoid overwriting FPP's pending slot or duplicating a song. Matching playback can reconcile an insertion that actually succeeded. If matching playback is never observed, the queue intentionally stays held: inspect FPP and the helper log, resolve/clear any pending playback, then restart the helper and reconcile the backend backlog before sending more requests. Resending a failed ID during the same helper run does not retry it; use a new ID only after explicitly deciding a fresh attempt is safe.

Use actual `playlist`, `sequence`, and `media` reports to display playback. An accepted HTTP exchange or predicted `next` track is not proof a request started/completed. Missed very short songs, manual seeks/replays, and manual/scheduled changes can make completion ambiguous; the queue deliberately avoids guessing when it has never observed the submitted song start. The plugin does not attach a request-instance ID to FPP playback. Queue advancement also requires successful status exchanges with the website, so connectivity loss holds undispatched requests rather than submitting them offline.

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