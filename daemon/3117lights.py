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

REPO = "3117Lights"
MEDIADIR = os.environ.get("MEDIADIR") or "/home/fpp/media"
LOGDIR = os.environ.get("LOGDIR") or os.path.join(MEDIADIR, "logs")
CONFIG = os.path.join(MEDIADIR, "config", "plugin." + REPO)
DATADIR = os.path.join(MEDIADIR, "plugindata", REPO)
KEYFILE = os.path.join(DATADIR, "apikey")
PIDFILE = os.path.join(DATADIR, "daemon.pid")
FPP = "http://127.0.0.1"
ALLOWED_INSERT = ("Insert Playlist After Current", "Insert Playlist Immediate")
POLL_SECONDS = 0.5
ERROR_POLL_SECONDS = 3
RETRY_PAUSE_SECONDS = 15
MIN_START_GAP_SECONDS = 10
last_start = 0.0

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
    cfg = {"Enabled": "0", "SiteUrl": "https://3117lights.com"}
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


def fpp(method, path, body=None):
    """Call this player's own API; FPP lets requests from 127.0.0.1 skip the UI password."""
    try:
        return http(method, FPP + path, body)
    except Exception as e:
        raise RuntimeError("local FPP API %s failed: %s" % (path, e)) from e


def http(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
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
    }


def run_command(name, args):
    return fpp("POST", "/api/command/" + urllib.parse.quote(name), args)


def start_request(req, playing):
    playlist = req["playlist"]
    if not playing:
        run_command("Start Playlist", [playlist])
        return
    # The website decides: "now" pauses the current song, "after" waits for it to end.
    command = ALLOWED_INSERT[1] if req.get("when") == "now" else ALLOWED_INSERT[0]
    run_command(command, [playlist])


def check_request(req):
    # Never act on a malformed or too-frequent instruction, whatever the website sends.
    global last_start
    if not re.match(r"^[^\x00-\x1f\x7f]{1,200}$", str(req.get("playlist", ""))) or req.get("when") not in ("now", "after"):
        raise ValueError("rejected malformed start instruction")
    if time.time() - last_start < MIN_START_GAP_SECONDS:
        raise ValueError("rejected: starting songs too quickly")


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


def main():
    global last_start
    setup_logging()
    os.makedirs(DATADIR, mode=0o700, exist_ok=True)
    if already_running():
        return
    with open(PIDFILE, "w") as f:
        f.write(str(os.getpid()))
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("started (version %s)", plugin_version())

    failed = None
    last_error = None
    last_state = None
    last_playback = None
    while not stop.is_set():
        cycle_started = time.monotonic()
        interval = POLL_SECONDS
        cfg = load_settings()
        key = read_key()
        site = cfg["SiteUrl"].rstrip("/")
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
                    check_request(req)
                    start_request(req, status["playing"])
                    last_start = time.time()
                    log.info("started requested song (%s): %s", req.get("when"), req["playlist"])
                except Exception as e:
                    log.error("could not start %s: %s", req.get("playlist"), e)
                    failed = req.get("requestId")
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
    log.info("stopped")


if __name__ == "__main__":
    main()
