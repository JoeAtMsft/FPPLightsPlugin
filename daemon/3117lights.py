#!/usr/bin/env python3
"""Reports FPP playback to 3117lights.com and starts requested songs (outbound HTTPS only)."""
import json
import logging
import logging.handlers
import os
import re
import signal
import threading
import urllib.parse
import urllib.request

REPO = "fpp-plugin-3117lights"
MEDIADIR = os.environ.get("MEDIADIR", "/home/fpp/media")
LOGDIR = os.environ.get("LOGDIR", os.path.join(MEDIADIR, "logs"))
CONFIG = os.path.join(MEDIADIR, "config", "plugin." + REPO)
DATADIR = os.path.join(MEDIADIR, "plugindata", REPO)
KEYFILE = os.path.join(DATADIR, "apikey")
PIDFILE = os.path.join(DATADIR, "daemon.pid")
FPP = "http://127.0.0.1"
ALLOWED_INSERT = ("Insert Playlist After Current", "Insert Playlist Immediate")
POLL_SECONDS = 3

stop = threading.Event()
log = logging.getLogger(REPO)


def setup_logging():
    handler = logging.handlers.WatchedFileHandler(os.path.join(LOGDIR, "plugin-%s.log" % REPO))
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def load_settings():
    cfg = {"Enabled": "0", "SiteUrl": "https://3117lights.com", "InsertCommand": ALLOWED_INSERT[0]}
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
    try:
        with open(KEYFILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def http(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def fpp_status():
    st = http("GET", FPP + "/api/fppd/status")

    def num(key):
        try:
            return int(st.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    return {
        "playing": st.get("status_name") == "playing",
        "playlist": (st.get("current_playlist") or {}).get("playlist", ""),
        "sequence": st.get("current_sequence", ""),
        "title": st.get("current_song", ""),
        "secondsRemaining": num("seconds_remaining"),
        "secondsPlayed": num("seconds_played"),
    }


def start_request(playlist, playing, insert_command):
    if playing:
        http("POST", FPP + "/api/command", {"command": insert_command, "args": [playlist, 1, 1]})
    else:
        http("GET", FPP + "/api/playlist/" + urllib.parse.quote(playlist) + "/start")


def already_running():
    try:
        with open(PIDFILE) as f:
            pid = int(f.read().strip())
        if pid == os.getpid():
            return False
        os.kill(pid, 0)
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            return b"3117lights.py" in f.read()
    except (OSError, ValueError):
        return False


def main():
    setup_logging()
    os.makedirs(DATADIR, mode=0o700, exist_ok=True)
    if already_running():
        return
    with open(PIDFILE, "w") as f:
        f.write(str(os.getpid()))
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("started")

    failed = None
    last_error = None
    while not stop.is_set():
        cfg = load_settings()
        key = read_key()
        site = cfg["SiteUrl"].rstrip("/")
        if cfg["Enabled"] != "1" or not key or not site.startswith("https://"):
            stop.wait(5)
            continue
        try:
            status = fpp_status()
            payload = dict(status)
            if failed:
                payload["failed"] = failed
                failed = None
            reply = http("POST", site + "/api/fpp/status", payload, {"X-Api-Key": key})
            last_error = None
            req = reply.get("play")
            if req:
                try:
                    command = cfg["InsertCommand"] if cfg["InsertCommand"] in ALLOWED_INSERT else ALLOWED_INSERT[0]
                    start_request(req["playlist"], status["playing"], command)
                    log.info("started requested song: %s", req["playlist"])
                except Exception as e:
                    log.error("could not start %s: %s", req.get("playlist"), e)
                    failed = req["requestId"]
        except Exception as e:
            if str(e) != last_error:
                log.error("%s", e)
                last_error = str(e)
        stop.wait(POLL_SECONDS)

    try:
        os.remove(PIDFILE)
    except OSError:
        pass
    log.info("stopped")


if __name__ == "__main__":
    main()
