# Streaming integration: plugin 0.1.3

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