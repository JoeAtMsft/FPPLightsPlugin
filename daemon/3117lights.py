#!/usr/bin/env python3
"""Reports FPP playback to 3117lights.com and starts requested songs (outbound HTTPS only)."""
import json
import logging
import logging.handlers
import os
import re
import signal
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque

try:
    import fcntl
except ImportError:  # non-POSIX dev machines; FPP always has it
    fcntl = None

REPO = "3117Lights"
MEDIADIR = os.environ.get("MEDIADIR") or "/home/fpp/media"
LOGDIR = os.environ.get("LOGDIR") or os.path.join(MEDIADIR, "logs")
CONFIG = os.path.join(MEDIADIR, "config", "plugin." + REPO)
DATADIR = os.path.join(MEDIADIR, "plugindata", REPO)
KEYFILE = os.path.join(DATADIR, "apikey")
PIDFILE = os.path.join(DATADIR, "daemon.pid")
LOCKFILE = os.path.join(DATADIR, "daemon.lock")
RESET_QUEUE_FLAG = os.path.join(DATADIR, "reset_queue")
FPP = "http://127.0.0.1"
ALLOWED_INSERT = ("Insert Playlist After Current", "Insert Playlist Immediate")
VOLUME_COMMAND = "Volume Set"
POLL_SECONDS = 0.5
ERROR_POLL_SECONDS = 3
RETRY_PAUSE_SECONDS = 15
MIN_START_GAP_SECONDS = 10
STUCK_GRACE_SECONDS = 15
REQUEST_PLAYLIST = "Jukebox"
SHOW_PLAYLIST = "Show"
MAX_QUEUED_REQUESTS = 100
REQUEST_LOOKUP_BACKOFF_SECONDS = (10, 20, 40)
CATALOG_REFRESH_SECONDS = 10

stop = threading.Event()
log = logging.getLogger(REPO)


def plugin_version():
    """Use the same release metadata as the settings page."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pluginInfo.json")
    try:
        with open(path, encoding="utf-8") as f:
            info = json.load(f)
        version = info.get("version") if isinstance(info, dict) else None
        return version if isinstance(version, str) and version else "unknown"
    except (OSError, ValueError):
        return "unknown"


def setup_logging():
    os.makedirs(LOGDIR, exist_ok=True)
    handler = logging.handlers.WatchedFileHandler(os.path.join(LOGDIR, "plugin-%s.log" % REPO))
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def load_settings():
    cfg = {"Enabled": "0", "SiteUrl": "https://3117lights.com",
           "RequestPlaylist": REQUEST_PLAYLIST, "ShowPlaylist": SHOW_PLAYLIST}
    try:
        with open(CONFIG, encoding="utf-8") as f:
            for line in f:
                m = re.match(r'^\s*(\w+)\s*=\s*"?(.*?)"?\s*$', line)
                if m:
                    cfg[m.group(1)] = m.group(2)
    except OSError:
        pass
    return cfg


def read_key():
    return read_secret(KEYFILE)


def read_secret(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def fpp(method, path, body=None, expect_json=True):
    """Call this player's own API; FPP lets requests from 127.0.0.1 skip the UI password."""
    try:
        return http(method, FPP + path, body, expect_json=expect_json)
    except Exception as e:
        raise RuntimeError("local FPP API %s failed: %s" % (path, e)) from e


def http(method, url, body=None, headers=None, expect_json=True):
    data = json.dumps(body).encode() if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
        if not expect_json:
            return raw.decode("utf-8", "replace")
        return json.loads(raw) if raw else {}


def playback_names(sequence, media):
    title = sequence.replace("\\", "/").rsplit("/", 1)[-1]
    if title.lower().endswith(".fseq"):
        title = title[:-5]
    return {"sequence": sequence, "media": media, "title": title or media}


def nonnegative_int(value, default=0):
    try:
        number = int(value)
        return number if number >= 0 else default
    except (TypeError, ValueError, OverflowError):
        return default


def next_track(st):
    """Best-effort preload hint, never a promise about FPP's next action."""
    current = st.get("current_playlist") or {}
    index = nonnegative_int(current.get("index"))
    if st.get("status_name") != "playing" or not current.get("playlist") or not index:
        return None
    try:
        snapshot = fpp("GET", "/api/player")
        playlists = snapshot.get("playlists", [])
        if len(playlists) != 1:
            return None
        pl = playlists[0]
        details = pl.get("details") or {}
        # Do not infer shuffle, branches, dynamic entries, or ambiguous snapshots.
        if (pl.get("name") != current["playlist"] or pl.get("currentState") != "playing"
                or nonnegative_int(pl.get("position")) != index
                or nonnegative_int(details.get("random"))):
            return None
        sections = [details.get(key, []) for key in ("leadIn", "mainPlaylist", "leadOut")]
        if any(not isinstance(section, list) for section in sections):
            return None
        entries = [entry for section in sections for entry in section]
        if not 0 < index <= len(entries):
            return None
        entry = entries[index - 1]
        if (entry.get("type") not in ("both", "sequence", "media")
                or entry.get("sequenceName", "") != (st.get("current_sequence") or "")
                or entry.get("mediaName", "") != (st.get("current_song") or "")):
            return None
        # At a repeating main-section boundary the next item depends on loop state.
        main_end = len(sections[0]) + len(sections[1])
        for offset in range(index, len(entries)):
            if offset == main_end and nonnegative_int(pl.get("repeat")):
                return None
            candidate = entries[offset]
            if not nonnegative_int(candidate.get("enabled", 1)):
                continue
            if (candidate.get("type") not in ("both", "sequence", "media")
                    or candidate.get("fileMode", "single") != "single"
                    or candidate.get("mediaPrefix") or candidate.get("sequencePrefix")
                    or nonnegative_int(candidate.get("playOnce"))):
                return None
            names = playback_names(candidate.get("sequenceName") or "", candidate.get("mediaName") or "")
            if not names["sequence"] and not names["media"]:
                return None
            return dict(names, playlist=pl["name"], playlistIndex=offset + 1, estimated=True)
    except (RuntimeError, AttributeError, TypeError, ValueError, KeyError):
        # Optional metadata must never prevent a current-playback report.
        log.debug("next-track metadata unavailable", exc_info=True)
    return None


def fpp_status():
    started_at = time.time_ns() // 1_000_000
    started = time.monotonic()
    st = fpp("GET", "/api/fppd/status")
    duration_ms = max(0, round((time.monotonic() - started) * 1000))

    def num(key):
        try:
            return int(st.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    sequence = st.get("current_sequence") or ""
    media = st.get("current_song") or ""
    elapsed_ms = nonnegative_int(st.get("milliseconds_elapsed"), -1)
    precise = elapsed_ms >= 0
    if not precise:
        elapsed_ms = max(0, num("seconds_played")) * 1000
    remaining_ms = nonnegative_int(st.get("milliseconds_remaining"), -1)
    remaining_precise = remaining_ms >= 0
    if not remaining_precise:
        remaining_ms = max(0, num("seconds_remaining")) * 1000

    return {
        "schemaVersion": 2,
        "capabilities": ["singleSongQueueV1", "requestDeliveryV1"],
        "playing": st.get("status_name", "idle") != "idle",
        "paused": st.get("status_name") == "paused",
        "status": st.get("status_name", "idle"),
        "playlist": (st.get("current_playlist") or {}).get("playlist", ""),
        **playback_names(sequence, media),
        "secondsRemaining": num("seconds_remaining"),
        "secondsPlayed": num("seconds_played"),
        "millisecondsPlayed": elapsed_ms,
        "millisecondsRemaining": remaining_ms,
        "positionPrecisionMs": 1 if precise else 1000,
        "remainingPrecisionMs": 1 if remaining_precise else 1000,
        "sampledAtMs": started_at + duration_ms // 2,
        "sampleDurationMs": duration_ms,
        "reportIntervalMs": round(POLL_SECONDS * 1000),
        "next": next_track(st),
        "volume": min(100, nonnegative_int(st.get("volume"), 0)),
    }


def run_command(name, args):
    # FPP's command endpoint replies with plain text ("Playlist Inserted", etc.), never JSON.
    return fpp("POST", "/api/command/" + urllib.parse.quote(name), args, expect_json=False)


def fetch_playlist_entries(playlist_name):
    """Live (index, entry) pairs from a playlist's main section; never cached here."""
    playlist = fpp("GET", "/api/playlist/" + urllib.parse.quote(playlist_name, safe=""))
    if not isinstance(playlist, dict) or nonnegative_int(playlist.get("random", 0), -1) != 0:
        raise ValueError("playlist %r must be an unshuffled playlist" % playlist_name)
    sections = [playlist.get(key, []) for key in ("leadIn", "mainPlaylist", "leadOut")]
    if any(not isinstance(section, list) for section in sections):
        raise ValueError("invalid sections in playlist %r" % playlist_name)
    entries = [entry for section in sections for entry in section]
    # FPP expands nested playlists/dynamic entries, changing file-row indexes.
    if any(not isinstance(entry, dict) or entry.get("type") in ("playlist", "dynamic") for entry in entries):
        raise ValueError("playlist %r must not contain nested or dynamic entries" % playlist_name)
    return [(index, entry) for index, entry in enumerate(sections[1], len(sections[0]) + 1)]


def valid_request_entry(entry):
    return (entry.get("type") in ("both", "sequence")
            and nonnegative_int(entry.get("enabled", 1))
            and entry.get("fileMode", "single") == "single"
            and not entry.get("mediaPrefix") and not entry.get("sequencePrefix")
            and not nonnegative_int(entry.get("playOnce")))


def playlist_songs(playlist_name):
    """Selectable songs for the app's request UI, with exact FPP filenames/titles."""
    songs = []
    for index, entry in fetch_playlist_entries(playlist_name):
        if not valid_request_entry(entry):
            continue
        sequence = entry.get("sequenceName") or ""
        media = entry.get("mediaName") or ""
        songs.append(dict(playback_names(sequence, media), playlistIndex=index))
    return songs


def request_song_keys(playlist_name):
    """(sequence, media) pairs for every valid entry in the request playlist."""
    return {(entry.get("sequenceName") or "", entry.get("mediaName") or "")
            for _, entry in fetch_playlist_entries(playlist_name) if valid_request_entry(entry)}


def request_item(req):
    """Resolve exact filenames afresh; never fall back to playing a whole playlist."""
    entries = fetch_playlist_entries(req["playlist"])
    matches = [(index, entry) for index, entry in entries
               if entry.get("sequenceName") == req["sequence"]
               and ("media" not in req or entry.get("mediaName", "") == req["media"])]
    if not matches:
        available = sorted({entry.get("sequenceName") for _, entry in entries if entry.get("sequenceName")})
        raise ValueError("no entry for sequence %r (media %r) found in %s; catalog has: %s" %
                          (req["sequence"], req.get("media"), req["playlist"], available[:20]))
    if len(matches) > 1:
        raise ValueError("%d entries for sequence %r (media %r) found in %s; cannot disambiguate" %
                          (len(matches), req["sequence"], req.get("media"), req["playlist"]))
    index, entry = matches[0]
    if not valid_request_entry(entry):
        raise ValueError("requested song must be an enabled single sequence/media entry")
    if "playlistIndex" in req and req["playlistIndex"] != index:
        raise ValueError("requested playlist index no longer matches the song")
    return index, entry.get("mediaName") or ""


def valid_volume(value):
    """A website-set volume must be a plain 0-100 integer percent, not a bool/float."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= 100 else None


def apply_volume(volume, last_volume):
    """Send the admin-set volume to FPP; skip repeats so every poll doesn't resend it."""
    if volume == last_volume:
        return last_volume
    run_command(VOLUME_COMMAND, [str(volume)])
    log.info("set volume to %d%% (requested by website)", volume)
    return volume


def interruptible(status, request_keys):
    # An empty key set means the lookup failed; never treat everything as interruptible.
    return (bool(request_keys) and status.get("status") == "playing"
            and (status.get("sequence") or "", status.get("media") or "") not in request_keys)


def start_request(req, status, request_keys, item=None):
    index, media = request_item(req) if item is None else item
    # Insertion also works while idle and honors the same single-entry range.
    command = (ALLOWED_INSERT[1] if interruptible(status, request_keys) or not status["playing"]
               else ALLOWED_INSERT[0])
    run_command(command, [req["playlist"], str(index), str(index)])
    return media


def check_request(req, request_playlist):
    if not isinstance(req, dict) or req.get("playlist") != request_playlist:
        raise ValueError("requests must select one song from %r" % request_playlist)
    for key in ("requestId", "sequence"):
        value = req.get(key)
        if not isinstance(value, str) or not re.fullmatch(r"[^\x00-\x1f\x7f]{1,200}", value):
            raise ValueError("request requires a valid " + key)
    if "media" in req and (not isinstance(req["media"], str)
                            or len(req["media"]) > 255 or re.search(r"[\x00-\x1f\x7f]", req["media"])):
        raise ValueError("invalid requested media filename")
    if "playlistIndex" in req and (type(req["playlistIndex"]) is not int or req["playlistIndex"] < 1):
        raise ValueError("playlistIndex must be a positive integer")


class SongRequests:
    """One FPP insertion in flight; later selections wait in FIFO order."""

    def __init__(self, request_playlist=REQUEST_PLAYLIST):
        self.waiting = deque()
        self.seen = set()
        self.session_id = uuid.uuid4().hex
        self.received = deque(maxlen=100)
        self.retry = None
        self.retry_deadline = None
        self.active = None
        self.last_dispatch = None
        self.last_attempt = None
        self.last_hold = None
        self.last_warning = None
        self.request_playlist = request_playlist

    def hold(self, reason):
        if reason != self.last_hold:
            log.info("%s", reason)
            self.last_hold = reason

    def check_stuck(self, status):
        """Warn once per reason when a dispatched insert should have started by now."""
        active = self.active
        song = (status.get("sequence") or "", status.get("media") or "")
        now = time.monotonic()
        if not status["playing"]:
            reason = "FPP is idle" if now - active["at"] > STUCK_GRACE_SECONDS else None
        elif song != active["song"]:
            reason = "FPP moved on to %s" % (song[0] or song[1])
        else:
            reason = "it is still not playing past its expected start" if now > active["deadline"] else None
        if reason and reason != self.last_warning:
            log.warning("requested song %s (%s) never started: %s; queue held, check FPP and reset the queue if needed",
                        active["request"]["sequence"], active["request"]["requestId"], reason)
            self.last_warning = reason

    def enqueue(self, req):
        check_request(req, self.request_playlist)
        if req["requestId"] in self.seen:
            return
        if len(self.waiting) >= MAX_QUEUED_REQUESTS:
            raise ValueError("song request queue is full")
        self.waiting.append(dict(req))
        self.seen.add(req["requestId"])
        self.received.append(req["requestId"])
        log.info("queued song request: %s (%s); %d waiting", req["sequence"], req["requestId"], len(self.waiting))

    def snapshot(self):
        return {"queued": [req["requestId"] for req in self.waiting],
                "active": self.active["request"]["requestId"] if self.active else None,
            "started": bool(self.active and self.active["started"]),
            "sessionId": self.session_id, "received": list(self.received),
            "retry": dict(self.retry) if self.retry else None}

    def advance(self, status, request_keys):
        if self.active:
            req = self.active["request"]
            matches = (status["playing"] and status.get("playlist") == req["playlist"]
                       and status.get("sequence") == req["sequence"]
                       and status.get("media", "") == self.active["media"])
            if matches:
                position = status.get("millisecondsPlayed", 0)
                if self.active["awaitingReplay"] and position >= self.active["position"]:
                    self.active["position"] = position
                    return
                self.active["awaitingReplay"] = False
                self.active["started"] = True
                return
            if not self.active["started"]:
                # Never overwrite FPP's single pending-insert slot or guess after a timeout.
                self.active["awaitingReplay"] = False
                self.check_stuck(status)
                self.hold("holding queue: waiting for requested song %s to start" % req["sequence"])
                return
            self.active = None
        if not self.waiting or status.get("status") not in ("playing", "idle"):
            return
        now = time.monotonic()
        if self.last_dispatch is not None and now - self.last_dispatch < MIN_START_GAP_SECONDS:
            self.hold("holding queue: %ds minimum gap between requests" % MIN_START_GAP_SECONDS)
            return
        if self.retry_deadline is not None and now < self.retry_deadline:
            return
        req = self.waiting.popleft()
        self.last_attempt = req["requestId"]
        try:
            index, media = request_item(req)
        except RuntimeError as e:
            attempt = self.retry["attempt"] if self.retry else 0
            if attempt >= len(REQUEST_LOOKUP_BACKOFF_SECONDS):
                self.retry = None
                self.retry_deadline = None
                raise
            delay = REQUEST_LOOKUP_BACKOFF_SECONDS[attempt]
            self.waiting.appendleft(req)
            self.retry_deadline = time.monotonic() + delay
            self.retry = {"id": req["requestId"], "attempt": attempt + 1,
                          "maxRetries": 3, "retryAtMs": time.time_ns() // 1_000_000 + delay * 1000}
            log.warning("request %s lookup failed; retry %d/3 in %ds: %s",
                        req["requestId"], attempt + 1, delay, e)
            return
        except ValueError:
            self.retry = None
            self.retry_deadline = None
            raise
        self.retry = None
        self.retry_deadline = None
        # Reserve before the network call: an ambiguous failure must not cause another insertion.
        immediate = interruptible(status, request_keys) or not status["playing"]
        remaining = 0 if immediate else nonnegative_int(status.get("millisecondsRemaining")) / 1000
        self.active = {"request": req, "started": False, "media": media,
                   "at": now, "deadline": now + remaining + STUCK_GRACE_SECONDS,
                   "song": (status.get("sequence") or "", status.get("media") or ""),
                   "awaitingReplay": (status.get("playlist") == req["playlist"]
                          and status.get("sequence") == req["sequence"]
                          and status.get("media", "") == media),
                   "position": status.get("millisecondsPlayed", 0)}
        self.last_dispatch = now
        start_request(req, status, request_keys, (index, media))
        self.last_hold = None
        self.last_warning = None
        log.info("submitted requested song: %s (%s) %s; playing now: %s", req["sequence"], req["requestId"],
                 "interrupting" if immediate else "after current song", status.get("sequence") or "nothing")



def check_reset_queue(requests):
    """An FPP scheduler/command-triggered sentinel file clears the song request queue."""
    try:
        os.remove(RESET_QUEUE_FLAG)
    except OSError:
        return False
    requests.waiting.clear()
    requests.seen.clear()
    requests.session_id = uuid.uuid4().hex
    requests.received.clear()
    requests.retry = None
    requests.retry_deadline = None
    requests.active = None
    requests.last_attempt = None
    return True


def write_pidfile():
    """A stale PID file left by a different user (e.g. a manual root run) is
    unwritable directly, but removable if this process owns the directory."""
    try:
        with open(PIDFILE, "w") as f:
            f.write(str(os.getpid()))
        return
    except OSError as e:
        log.warning("could not write %s (%s); removing and retrying", PIDFILE, e)
    try:
        os.remove(PIDFILE)
    except OSError:
        pass
    with open(PIDFILE, "w") as f:
        f.write(str(os.getpid()))


def already_running():
    try:
        with open(PIDFILE) as f:
            pid = int(f.read().strip())
        if pid <= 1:
            return False
        if pid == os.getpid():
            return False
        os.kill(pid, 0)
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            return b"3117lights.py" in f.read()
    except (OSError, ValueError):
        return False


_lock_file = None


def acquire_instance_lock():
    """Hold an exclusive flock for the process lifetime; the kernel drops it on any exit,
    so unlike the PID file it has no stale-file, PID-reuse or check-then-write race."""
    global _lock_file
    if fcntl is None:
        return True
    f = open(LOCKFILE, "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _lock_file = f
    return True


def release_instance_lock():
    global _lock_file
    if _lock_file is not None:
        _lock_file.close()
        _lock_file = None


def main():
    setup_logging()
    os.makedirs(DATADIR, mode=0o700, exist_ok=True)
    if already_running():
        return
    try:
        if not acquire_instance_lock():
            log.info("another helper instance holds %s; exiting", LOCKFILE)
            return
    except OSError as e:
        log.error("could not open %s: %s; check ownership of %s", LOCKFILE, e, DATADIR)
        return
    try:
        write_pidfile()
    except OSError as e:
        log.error("could not create %s: %s; check ownership of %s", PIDFILE, e, DATADIR)
        return
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("started (version %s)", plugin_version())

    failed = None
    last_error = None
    last_state = None
    last_playback = None
    requests = SongRequests()
    request_keys_cache = {"name": None, "at": 0.0, "keys": frozenset()}
    catalog_cache = {"name": None, "at": 0.0, "songs": None}
    show_catalog_cache = {"name": None, "at": 0.0, "songs": None}
    last_volume = None
    while not stop.is_set():
        cycle_started = time.monotonic()
        interval = POLL_SECONDS
        if check_reset_queue(requests):
            log.info("song request queue reset (scheduler command)")
        cfg = load_settings()
        key = read_key()
        site = cfg["SiteUrl"].rstrip("/")
        requests.request_playlist = cfg["RequestPlaylist"] or REQUEST_PLAYLIST
        show_playlist = cfg["ShowPlaylist"] or SHOW_PLAYLIST
        if cfg["Enabled"] != "1":
            state = "disabled; enable the connection on the plugin settings page"
        elif not key:
            state = "waiting for an FPP key; save a key on the plugin settings page (or check key file permissions)"
        elif not site.startswith("https://"):
            state = "waiting for a valid HTTPS site address"
        else:
            state = "reporting playback to %s" % site
        if state != last_state:
            log.info("%s", state)
            last_state = state
            last_error = None
            last_playback = None
        if cfg["Enabled"] != "1" or not key or not site.startswith("https://"):
            stop.wait(5)
            continue
        try:
            status = fpp_status()
            payload = dict(status)
            payload["requestQueue"] = requests.snapshot()
            if catalog_cache["songs"] is not None:
                payload["catalog"] = catalog_cache["songs"]
            if show_catalog_cache["songs"] is not None:
                payload["showCatalog"] = show_catalog_cache["songs"]
            if failed:
                payload["failed"] = failed
            try:
                reply = http("POST", site + "/api/fpp/status", payload, {"X-Api-Key": key})
                if not isinstance(reply, dict):
                    raise ValueError("expected a JSON object in the response")
            except Exception as e:
                raise RuntimeError("website /api/fpp/status failed: %s" % e) from e
            failed = None
            playback = (status["playing"], status["playlist"], status["sequence"], status["title"], status["media"])
            if last_error is not None or playback != last_playback:
                log.info("website accepted playback: playing=%s playlist=%s sequence=%s title=%s media=%s",
                         *playback)
                last_playback = playback
            last_error = None
            req = reply.get("play")
            if req:
                try:
                    requests.enqueue(req)
                except Exception as e:
                    log.error("could not queue request: %s", e)
                    failed = req.get("requestId") if isinstance(req, dict) else None
                    stop.wait(RETRY_PAUSE_SECONDS)
            if "volume" in reply:
                volume = valid_volume(reply["volume"])
                if volume is None:
                    log.error("ignoring invalid volume %r from website", reply["volume"])
                else:
                    try:
                        last_volume = apply_volume(volume, last_volume)
                    except Exception as e:
                        log.error("could not set volume: %s", e)
                        stop.wait(RETRY_PAUSE_SECONDS)
            now = None
            if reply.get("wantCatalog") and (catalog_cache["name"] != requests.request_playlist
                                              or catalog_cache["at"] == 0.0
                                              or time.monotonic() - catalog_cache["at"] >= CATALOG_REFRESH_SECONDS):
                now = time.monotonic()
                try:
                    catalog_cache["songs"] = playlist_songs(requests.request_playlist)
                    catalog_cache["name"] = requests.request_playlist
                    catalog_cache["at"] = now
                except Exception as e:
                    log.error("request playlist %r catalog failed: %s", requests.request_playlist, e)
            if reply.get("wantShowCatalog") and (show_catalog_cache["name"] != show_playlist
                                                  or show_catalog_cache["at"] == 0.0
                                                  or time.monotonic() - show_catalog_cache["at"] >= CATALOG_REFRESH_SECONDS):
                try:
                    show_catalog_cache["songs"] = playlist_songs(show_playlist)
                    show_catalog_cache["name"] = show_playlist
                    show_catalog_cache["at"] = time.monotonic()
                except Exception as e:
                    log.error("show playlist %r catalog failed: %s", show_playlist, e)
            try:
                # The website may have taken seconds to reply; do not interrupt from an old sample.
                if requests.waiting or requests.active:
                    if (request_keys_cache["name"] != requests.request_playlist
                            or request_keys_cache["at"] == 0.0
                            or time.monotonic() - request_keys_cache["at"] >= CATALOG_REFRESH_SECONDS):
                        try:
                            request_keys_cache["keys"] = request_song_keys(requests.request_playlist)
                            request_keys_cache["name"] = requests.request_playlist
                            request_keys_cache["at"] = now if now is not None else time.monotonic()
                        except Exception as e:
                            log.error("request playlist %r lookup failed: %s", requests.request_playlist, e)
                    requests.advance(fpp_status(), request_keys_cache["keys"])
            except Exception as e:
                log.error("could not submit song%s: %s",
                          "; insertion outcome uncertain, queue held until playback confirms" if requests.active else "", e)
                failed = requests.last_attempt
                stop.wait(RETRY_PAUSE_SECONDS)
        except Exception as e:
            interval = ERROR_POLL_SECONDS
            if str(e) != last_error:
                log.error("%s", e)
                last_error = str(e)
        # Subtract work time; never queue catch-up reports after a slow request.
        stop.wait(max(0.05, interval - (time.monotonic() - cycle_started)))

    try:
        os.remove(PIDFILE)
    except OSError:
        pass
    release_instance_lock()
    log.info("stopped")


if __name__ == "__main__":
    main()
