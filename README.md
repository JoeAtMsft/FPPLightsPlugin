# FPPLightsPlugin

FPP plugin that reports playback to the 3117 Lights website and inserts individual visitor-requested songs from a configurable playlist. It can also apply a player volume set by the site admin. Requires FPP 10+ and Python 3; no Python packages are needed.

## Setup

1. Install or update the plugin in FPP's Plugin Manager. Installation starts the helper immediately; FPPD startup also starts it.
2. Open **3117 Lights**, enter the HTTPS website address and the same FPP key configured on the website, enable the connection, and save.
3. Choose the **background (interruptible) playlist** and the **visitor request playlist** from the dropdowns, populated from FPP's existing playlists. Defaults are `Post-Show` and `Jukebox` for installs upgrading from an earlier release.
4. Use **Refresh status and log** after a few seconds. Expect `website accepted playback` with the current playlist, sequence, and title. Reporting targets every 0.5 seconds while enabled and connected; slow requests can increase the interval.

The installed folder can be named `3117Lights`, `FPPLightsPlugin`, or another name. Startup resolves the helper relative to the script, not a hard-coded folder. Settings and private data still use the stable `3117Lights` namespace so updates retain configuration.

## Playback names

The status payload reports both sequence and audio/media names:

- `title`: the sequence filename without its directory or `.fseq` extension (for example, `Jingle Bells`). Falls back to the audio/media filename when no sequence is playing.
- `sequence`: the original FPP `current_sequence` filename, unchanged.
- `media`: the original FPP `current_song` audio/media filename, unchanged (for example, `Jingle Bells FM.mp3`).

The website should display `title` for **Now Twinkling** and can use `sequence` or `media` for matching and diagnostics. The title is derived from the sequence filename, not a separately configured website display-name mapping.

See [APP-INTEGRATION.md](APP-INTEGRATION.md) for the version 2 status contract, millisecond timing, clock synchronization, and advisory next-track preloading.

## Background loop and song requests

- Start/schedule the configured background playlist with repeat enabled in FPP. Every enabled single sequence/media entry currently in it is treated as interruptible; there is no filename naming convention to follow.
- Put selectable songs in the main section of the configured request playlist; separate single-song playlists are not needed. Keep this catalog unshuffled, with no nested playlists/dynamic entries.
- A request selects one exact sequence/media entry. Only that song is inserted, never the whole request playlist.
- A song currently playing from the background playlist is interrupted immediately. Any other song finishes before a request plays. Further visitor selections wait in FIFO order and do not interrupt the active request.
- FPP resumes the background after an inserted song finishes; a waiting request can then interrupt that background. With no requests, the loop continues.
- The website can reply with `"wantCatalog": true` to receive the exact `sequence`/`media`/`title` of every selectable song in a later report, instead of guessing spellings independently.

The website must use the `singleSongQueueV1` capability and request contract in [APP-INTEGRATION.md](APP-INTEGRATION.md). Playlist-only requests are rejected. The helper's queue/deduplication is in memory, not restart-persistent; the app must retain a durable request record and reconcile restarts/errors. Song tagging/grouping and friendly display names are website features; the plugin only supplies the canonical sequence/media/title identity.

The additional `requestDeliveryV1` capability exposes `requestQueue.sessionId`, the last 100 accepted IDs in `received`, and pending lookup `retry` metadata (`id`, scheduled `attempt`, `maxRetries: 3`, advisory UTC `retryAtMs`). Transient local API/JSON failures **before insertion** hold the FIFO head and retry after 10/20/40 seconds without sleeping. A fourth lookup failure drops/reports that ID; permanent mapping errors fail immediately. Success clears retry state. An ambiguous insertion-command failure retains the active request and **never retries**. Helper restart or the scheduler queue-reset sentinel rotates the session and clears receipt/retry/dedup state; reconcile backend delivery rather than blindly replaying requests. See [APP-INTEGRATION.md](APP-INTEGRATION.md) for the full contract.

## Volume control

- The website can reply to a status POST with an optional `"volume"` field (an integer 0-100) to set the player's output volume, the same way `"play"` selects a song. There is no volume control on the plugin's own settings page; the site admin is the only source of a desired volume.
- The plugin only runs FPP's `Volume Set` command when the requested volume differs from the last one it successfully applied, so an admin UI that resends the same value every report does not spam the command.
- Every status report includes a `volume` field with FPP's actual current output volume (read from `/api/fppd/status`, no extra API call needed), so the website can confirm a change took effect or notice one made outside the website. See [APP-INTEGRATION.md](APP-INTEGRATION.md) for the full contract and failure behavior.

## Troubleshooting

- **Not running:** click **Start helper** (saving settings also attempts to start it). If startup fails, the page displays the failure and the recent log, including Python startup errors. Re-run the plugin update/install if it reports permission errors.
- **Running but not reporting:** check for a disabled connection, missing/unreadable FPP key, or invalid HTTPS address in the log.
- **Local FPP API failure:** the helper could not read playback from this player's `/api/fppd/status`. Check that FPPD and the local web server are running.
- **Website failure:** the log identifies `/api/fpp/status` errors. HTTP 401/403 usually means the website rejected the key; 404 means the configured website does not expose that endpoint. DNS, TLS, and timeout errors indicate connectivity problems.
- **Website accepted playback but the website is blank:** the plugin successfully delivered status. Check the website's status handling and display logic next.

The recent-log panel is a snapshot; click **Refresh status and log** to update it. Logs are stored in the FPP media logs directory as `plugin-3117Lights.log`. The private key remains under `plugindata/3117Lights` and is never written to logs.

## Release tracking

The plugin version is stored once in [pluginInfo.json](pluginInfo.json), displayed on the settings page, and included in the helper's startup log. FPP still detects updates through Git on `main`; the `versions` array defines FPP compatibility, not plugin release numbers.

For each release, update the top-level `version`, commit the release changes, and tag that commit with the corresponding `v`-prefixed version (for example, `v0.1.1`). Push both the commit and tag. Do not tag an older commit while release changes are still uncommitted.

### 0.1.10

- Report FPP's actual current output volume (`volume`) in every status payload, read for free from the same `/api/fppd/status` call already made each poll, so the website can confirm a `volume` it set has taken effect (or notice a change made outside the website).

### 0.1.9

- Add a selectable show playlist, reported to the website as an opt-in `showCatalog` (`wantShowCatalog` in the website's reply) for listing only; it is never played, requested, or interrupted by the plugin.

### 0.1.8

- Let the website set the player's output volume by replying with an optional `volume` field (0-100), applied via FPP's `Volume Set` command and debounced against repeats.

### 0.1.7

- Self-heal a stale `daemon.pid` left by a different user (for example a manual root-run) instead of crashing with an unhandled `PermissionError`.

### 0.1.6

- Fix a bug where every FPP command (`Insert Playlist Immediate`/`After Current`, etc.) was treated as a failure: FPP replies with plain text, not JSON, and the helper unconditionally tried to JSON-decode every local API response.

### 0.1.5

- Make the background and visitor request playlists selectable on the settings page instead of fixed names.
- Determine interruptible songs by reading the background playlist's actual current entries; drop the `-POST` filename suffix convention.
- Add an opt-in `catalog` of exact selectable song names/filenames (`wantCatalog` in the website's reply), so the app no longer has to guess spellings.

### 0.1.4

- Insert exactly one selected song from `Jukebox`, resolving its sequence/media filenames before dispatch.
- Interrupt only `Post-Show` POST background sequences; let other songs finish.
- Queue/deduplicate visitor selections and serialize insertions so pending requests are not overwritten.
- Advertise `singleSongQueueV1` and report queued/active request IDs for app integration.
- Replace the old playlist-only request protocol; see the integration contract and restart/recovery limitations.

### 0.1.3

- Target playback reports every 0.5 seconds, accounting for reporting work time.
- Include timestamped millisecond positions, precision indicators, and pause state.
- Include advisory next-track preload hints from the live FPP playlist when identifiable.
- Document the app-side synchronization and preload contract.

### 0.1.2

- Use the sequence name without its directory or `.fseq` extension as the playback title.
- Report the original sequence and audio/media filenames separately.

### 0.1.1

- Resolve the helper from its actual plugin installation directory.
- Start the helper on install/update and preserve startup errors in the log.
- Add start/refresh controls and clearer connection/playback diagnostics.
- Show the release version in the settings page and startup log.

## Development checks

Tests use Python's standard-library unittest runner and fake FPP/website responses; they never contact a live player or start a real playlist. Run unittest discovery in the tests directory. Shell integration tests additionally require Bash and Linux `/proc` and skip on Windows.
