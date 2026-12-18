# FPPLightsPlugin

FPP plugin that reports playback to the 3117 Lights website and inserts individual visitor-requested songs from `Jukebox`. Requires FPP 10+ and Python 3; no Python packages are needed.

## Setup

1. Install or update the plugin in FPP's Plugin Manager. Installation starts the helper immediately; FPPD startup also starts it.
2. Open **3117 Lights**, enter the HTTPS website address and the same FPP key configured on the website, enable the connection, and save.
3. Use **Refresh status and log** after a few seconds. Expect `website accepted playback` with the current playlist, sequence, and title. Reporting targets every 0.5 seconds while enabled and connected; slow requests can increase the interval.

The installed folder can be named `3117Lights`, `FPPLightsPlugin`, or another name. Startup resolves the helper relative to the script, not a hard-coded folder. Settings and private data still use the stable `3117Lights` namespace so updates retain configuration.

## Playback names

The status payload reports both sequence and audio/media names:

- `title`: the sequence filename without its directory or `.fseq` extension (for example, `Jingle Bells`). Falls back to the audio/media filename when no sequence is playing.
- `sequence`: the original FPP `current_sequence` filename, unchanged.
- `media`: the original FPP `current_song` audio/media filename, unchanged (for example, `Jingle Bells FM.mp3`).

The website should display `title` for **Now Twinkling** and can use `sequence` or `media` for matching and diagnostics. The title is derived from the sequence filename, not a separately configured website display-name mapping.

See [APP-INTEGRATION.md](APP-INTEGRATION.md) for the version 2 status contract, millisecond timing, clock synchronization, and advisory next-track preloading.

## Background loop and song requests

- Start/schedule `Post-Show` with repeat enabled in FPP. Its three `-POST` sequence variants form the background loop.
- Put selectable songs in the main section of `Jukebox`; separate single-song playlists are not needed. Keep this catalog unshuffled, with no nested playlists/dynamic entries.
- A request selects one exact sequence/media entry. Only that song is inserted, never the whole `Jukebox` playlist.
- A playing `Post-Show` sequence ending in `-POST.fseq` or `- POST.fseq` is interrupted immediately. Any other song finishes before a request plays. Further visitor selections wait in FIFO order and do not interrupt the active request.
- FPP resumes the background after an inserted song finishes; a waiting request can then interrupt that background. With no requests, the loop continues.

The website must use the `singleSongQueueV1` capability and request contract in [APP-INTEGRATION.md](APP-INTEGRATION.md). Playlist-only requests are rejected. The helper's queue/deduplication is in memory, not restart-persistent; the app must retain a durable request record and reconcile restarts/errors. These playlist names are currently fixed in the helper, not settings-page options.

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
