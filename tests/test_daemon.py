import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
import urllib.error


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("lights", ROOT / "daemon" / "3117lights.py")
lights = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lights)


class LoopStop:
    """Advance a bounded number of polling iterations without sleeping."""

    def __init__(self, iterations):
        self.iterations = iterations

    def is_set(self):
        return self.iterations <= 0

    def wait(self, seconds):
        self.iterations -= 1


class DaemonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        for name, value in {
            "DATADIR": str(self.data / "data"),
            "LOGDIR": str(self.data / "logs"),
            "PIDFILE": str(self.data / "data" / "daemon.pid"),
            "LOCKFILE": str(self.data / "data" / "daemon.lock"),
            "RESET_QUEUE_FLAG": str(self.data / "data" / "reset_queue"),
            "CONFIG": str(self.data / "settings"),
            "KEYFILE": str(self.data / "apikey"),
        }.items():
            patcher = mock.patch.object(lights, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.output = io.StringIO()
        self.logger = logging.Logger("test-lights", logging.INFO)
        handler = logging.StreamHandler(self.output)
        self.logger.addHandler(handler)
        patcher = mock.patch.object(lights, "log", self.logger)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.close_handlers)

    def close_handlers(self):
        for handler in self.logger.handlers:
            handler.close()

    def configured(self):
        Path(lights.CONFIG).write_text('Enabled = "1"\nSiteUrl = "https://example.test/"\n')
        Path(lights.KEYFILE).write_text("private-test-key")

    def run_loop(self, iterations=1):
        with mock.patch.object(lights, "stop", LoopStop(iterations)), mock.patch.object(
            lights.signal, "signal"
        ), mock.patch.object(lights, "already_running", return_value=False):
            lights.main()
        self.assertFalse(Path(lights.PIDFILE).exists())
        return self.output.getvalue()

    def test_version_comes_from_release_metadata(self):
        metadata = json.loads((ROOT / "pluginInfo.json").read_text())
        self.assertRegex(metadata["version"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(lights.plugin_version(), metadata["version"])

    def test_missing_or_invalid_version_metadata_is_nonfatal(self):
        with mock.patch("builtins.open", side_effect=OSError("missing")):
            self.assertEqual(lights.plugin_version(), "unknown")
        for contents in ('invalid json', '[]', '{}', '{"version": 123}'):
            with mock.patch("builtins.open", mock.mock_open(read_data=contents)):
                self.assertEqual(lights.plugin_version(), "unknown")

    def test_startup_logs_release_version(self):
        text = self.run_loop()
        self.assertIn("started (version %s)" % lights.plugin_version(), text)

    def test_stale_unwritable_pidfile_is_replaced(self):
        Path(lights.DATADIR).mkdir(parents=True)
        Path(lights.PIDFILE).write_text("1")
        opened = []
        real_open = open

        def fake_open(path, mode="r", *args, **kwargs):
            if path == lights.PIDFILE and mode == "w" and len(opened) == 0:
                opened.append(path)
                raise PermissionError("denied")
            return real_open(path, mode, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=fake_open):
            lights.write_pidfile()
        self.assertEqual(Path(lights.PIDFILE).read_text(), str(os.getpid()))

    def test_pidfile_failure_is_logged_not_raised(self):
        with mock.patch.object(lights, "write_pidfile", side_effect=OSError("still denied")):
            text = self.run_loop()
        self.assertIn("could not create", text)
        self.assertNotIn("started (version", text)

    @unittest.skipIf(lights.fcntl is None, "flock requires POSIX")
    def test_second_instance_cannot_take_lock(self):
        os.makedirs(lights.DATADIR, exist_ok=True)
        self.assertTrue(lights.acquire_instance_lock())
        self.addCleanup(lights.release_instance_lock)
        with open(lights.LOCKFILE, "a") as other:
            with self.assertRaises(OSError):
                lights.fcntl.flock(other, lights.fcntl.LOCK_EX | lights.fcntl.LOCK_NB)
        lights.release_instance_lock()
        self.assertTrue(lights.acquire_instance_lock())

    def test_logging_creates_missing_directory(self):
        lights.setup_logging()
        lights.log.info("startup visible")
        text = (Path(lights.LOGDIR) / "plugin-3117Lights.log").read_text()
        self.assertIn("startup visible", text)

    def test_load_settings_understands_fpp_quotes(self):
        self.configured()
        self.assertEqual(lights.load_settings()["Enabled"], "1")
        self.assertEqual(lights.load_settings()["SiteUrl"], "https://example.test/")

    def test_disabled_helper_logs_reason_without_network(self):
        with mock.patch.object(lights, "http") as http:
            text = self.run_loop(2)
        http.assert_not_called()
        self.assertEqual(text.count("disabled;"), 1)

    def test_missing_key_logs_reason_without_network(self):
        self.configured()
        Path(lights.KEYFILE).unlink()
        with mock.patch.object(lights, "http") as http:
            text = self.run_loop()
        http.assert_not_called()
        self.assertIn("waiting for an FPP key", text)

    def test_invalid_site_logs_reason_without_network(self):
        self.configured()
        Path(lights.CONFIG).write_text('Enabled = "1"\nSiteUrl = "http://example.test"\n')
        with mock.patch.object(lights, "http") as http:
            text = self.run_loop()
        http.assert_not_called()
        self.assertIn("valid HTTPS", text)

    def test_status_maps_playback_fields(self):
        status = {
            "status_name": "playing", "current_playlist": {"playlist": "Show"},
            "current_sequence": "Carol.fseq", "current_song": "Carol.mp3",
            "seconds_remaining": "42", "seconds_played": "18",
        }
        with mock.patch.object(lights, "fpp", return_value=status):
            mapped = lights.fpp_status()
            expected = {
                "playing": True, "playlist": "Show", "sequence": "Carol.fseq",
                "title": "Carol", "media": "Carol.mp3", "secondsRemaining": 42, "secondsPlayed": 18,
            }
            self.assertEqual({key: mapped[key] for key in expected}, expected)

    def test_status_reports_current_volume_from_fppd(self):
        with mock.patch.object(lights, "fpp", return_value={"status_name": "idle", "volume": 62}):
            mapped = lights.fpp_status()
        self.assertEqual(mapped["volume"], 62)

    def test_status_volume_defaults_and_clamps(self):
        with mock.patch.object(lights, "fpp", return_value={"status_name": "idle"}):
            self.assertEqual(lights.fpp_status()["volume"], 0)
        with mock.patch.object(lights, "fpp", return_value={"status_name": "idle", "volume": 500}):
            self.assertEqual(lights.fpp_status()["volume"], 100)
        with mock.patch.object(lights, "fpp", return_value={"status_name": "idle", "volume": -5}):
            self.assertEqual(lights.fpp_status()["volume"], 0)

    def test_precise_timing_and_sample_timestamp(self):
        with mock.patch.object(lights, "fpp", return_value={
            "milliseconds_elapsed": "18234", "milliseconds_remaining": "41766",
        }), mock.patch.object(lights.time, "time_ns", return_value=1700000000000000000), mock.patch.object(
            lights.time, "monotonic", side_effect=[10, 10.02]
        ):
            status = lights.fpp_status()
        self.assertEqual(status["millisecondsPlayed"], 18234)
        self.assertEqual(status["millisecondsRemaining"], 41766)
        self.assertEqual(status["positionPrecisionMs"], 1)
        self.assertEqual(status["remainingPrecisionMs"], 1)
        self.assertEqual(status["sampledAtMs"], 1700000000010)
        self.assertEqual(status["sampleDurationMs"], 20)
        self.assertEqual(status["reportIntervalMs"], 500)
        self.assertEqual(status["schemaVersion"], 2)
        self.assertEqual(status["capabilities"], ["singleSongQueueV1", "requestDeliveryV1"])

    def test_coarse_timing_fallback_and_pause(self):
        with mock.patch.object(lights, "fpp", return_value={
            "status_name": "paused", "seconds_played": "18", "seconds_remaining": "42",
            "milliseconds_elapsed": "bad", "milliseconds_remaining": -10,
        }):
            status = lights.fpp_status()
        self.assertEqual(status["millisecondsPlayed"], 18000)
        self.assertEqual(status["millisecondsRemaining"], 42000)
        self.assertEqual(status["positionPrecisionMs"], 1000)
        self.assertEqual(status["remainingPrecisionMs"], 1000)
        self.assertTrue(status["paused"])

    def upcoming_fixture(self):
        current = {"type": "both", "sequenceName": "Carol.fseq", "mediaName": "Carol.mp3"}
        following = {"type": "both", "sequenceName": "Silent Night.fseq", "mediaName": "Silent FM.mp3"}
        st = {"status_name": "playing", "current_playlist": {"playlist": "Show", "index": "1"},
              "current_sequence": "Carol.fseq", "current_song": "Carol.mp3"}
        pl = {"name": "Show", "currentState": "playing", "position": 1,
              "details": {"mainPlaylist": [current, following]}}
        return st, pl

    def test_upcoming_track_from_live_player_snapshot(self):
        st, pl = self.upcoming_fixture()
        with mock.patch.object(lights, "fpp", return_value={"playlists": [pl]}) as fpp:
            upcoming = lights.next_track(st)
        fpp.assert_called_once_with("GET", "/api/player")
        self.assertEqual(upcoming, {"title": "Silent Night", "sequence": "Silent Night.fseq",
                                  "media": "Silent FM.mp3", "playlist": "Show",
                                  "playlistIndex": 2, "estimated": True})

    def test_upcoming_unknown_for_unsafe_or_mismatched_snapshot(self):
        for case in ("shuffle", "changed", "position", "branch", "dynamic", "prefix", "playOnce", "end"):
            st, pl = self.upcoming_fixture()
            if case == "shuffle":
                pl["details"]["random"] = 1
            elif case == "changed":
                pl["name"] = "Different show"
            elif case == "position":
                pl["position"] = 2
            elif case in ("branch", "dynamic"):
                pl["details"]["mainPlaylist"][1]["type"] = case
            elif case == "prefix":
                pl["details"]["mainPlaylist"][1]["mediaPrefix"] = "random"
            elif case == "playOnce":
                pl["details"]["mainPlaylist"][1]["playOnce"] = 1
            else:
                pl["details"]["mainPlaylist"].pop()
            with self.subTest(case=case), mock.patch.object(lights, "fpp", return_value={"playlists": [pl]}):
                self.assertIsNone(lights.next_track(st))

    def test_upcoming_crosses_sections_and_skips_disabled(self):
        st, pl = self.upcoming_fixture()
        first, following = pl["details"]["mainPlaylist"]
        pl["details"] = {"leadIn": [first], "mainPlaylist": [{"type": "pause", "enabled": 0}, following]}
        with mock.patch.object(lights, "fpp", return_value={"playlists": [pl]}):
            self.assertEqual(lights.next_track(st)["playlistIndex"], 3)

    def test_upcoming_does_not_guess_at_repeat_boundary(self):
        st, pl = self.upcoming_fixture()
        first, following = pl["details"]["mainPlaylist"]
        pl["repeat"] = 1
        pl["details"] = {"mainPlaylist": [first], "leadOut": [following]}
        with mock.patch.object(lights, "fpp", return_value={"playlists": [pl]}):
            self.assertIsNone(lights.next_track(st))

    def test_optional_upcoming_failure_still_reports_current(self):
        st, _ = self.upcoming_fixture()
        with mock.patch.object(lights, "fpp", side_effect=[st, RuntimeError("unsupported")]):
            status = lights.fpp_status()
        self.assertEqual(status["title"], "Carol")
        self.assertIsNone(status["next"])

    def test_reporting_uses_half_second_target_minus_work_time(self):
        self.configured()
        stopper = LoopStop(1)
        with mock.patch.object(lights, "stop", stopper), mock.patch.object(stopper, "wait", wraps=stopper.wait) as wait, mock.patch.object(
            lights.time, "monotonic", side_effect=[10, 10, 10.02, 10.2]
        ), mock.patch.object(lights, "http", side_effect=[{}, {}]):
            self.run_loop_with_stop(stopper)
        self.assertAlmostEqual(wait.call_args.args[0], 0.3)

    def test_slow_reports_do_not_queue_catchup_bursts(self):
        self.configured()
        stopper = LoopStop(1)
        with mock.patch.object(stopper, "wait", wraps=stopper.wait) as wait, mock.patch.object(
            lights.time, "monotonic", side_effect=[10, 10, 10.02, 11]
        ), mock.patch.object(lights, "http", side_effect=[{}, {}]):
            self.run_loop_with_stop(stopper)
        self.assertEqual(wait.call_args.args[0], 0.05)

    def test_reporting_error_uses_slower_retry_target(self):
        self.configured()
        stopper = LoopStop(1)
        with mock.patch.object(stopper, "wait", wraps=stopper.wait) as wait, mock.patch.object(
            lights.time, "monotonic", side_effect=[10, 10, 10.2]
        ), mock.patch.object(lights, "http", side_effect=urllib.error.URLError("offline")):
            self.run_loop_with_stop(stopper)
        self.assertAlmostEqual(wait.call_args.args[0], 2.8)

    def test_reporting_posts_timing_and_upcoming_track(self):
        self.configured()
        st, pl = self.upcoming_fixture()
        st["milliseconds_elapsed"] = 18234
        with mock.patch.object(lights, "http", side_effect=[st, {"playlists": [pl]}, {}]) as http:
            self.run_loop()
        payload = http.call_args.args[2]
        self.assertEqual(payload["millisecondsPlayed"], 18234)
        self.assertEqual(payload["schemaVersion"], 2)
        self.assertEqual(payload["next"]["media"], "Silent FM.mp3")
        self.assertIsInstance(payload["sampledAtMs"], int)

    def run_loop_with_stop(self, stopper):
        with mock.patch.object(lights, "stop", stopper), mock.patch.object(lights.signal, "signal"), mock.patch.object(
            lights, "already_running", return_value=False
        ):
            lights.main()

    def test_title_prefers_sequence_name_and_preserves_audio(self):
        for sequence in ("Jingle Bells.fseq", "Christmas/Jingle Bells.FSEQ", r"Christmas\Jingle Bells.fseq"):
            with self.subTest(sequence=sequence), mock.patch.object(lights, "fpp", return_value={
                "status_name": "playing", "current_sequence": sequence,
                "current_song": "Jingle Bells FM.mp3",
            }):
                status = lights.fpp_status()
            self.assertEqual(status["title"], "Jingle Bells")
            self.assertEqual(status["sequence"], sequence)
            self.assertEqual(status["media"], "Jingle Bells FM.mp3")

    def test_sequence_only_playback_has_title(self):
        with mock.patch.object(lights, "fpp", return_value={
            "status_name": "playing", "current_sequence": "Silent Night.fseq",
        }):
            status = lights.fpp_status()
        self.assertEqual(status["title"], "Silent Night")
        self.assertEqual(status["media"], "")

    def test_audio_only_playback_keeps_media_title(self):
        with mock.patch.object(lights, "fpp", return_value={
            "status_name": "playing", "current_sequence": None, "current_song": "Carol.mp3",
        }):
            status = lights.fpp_status()
        self.assertEqual(status["title"], "Carol.mp3")
        self.assertEqual(status["media"], "Carol.mp3")
        self.assertEqual(status["sequence"], "")

    def test_idle_defaults_and_invalid_timing(self):
        with mock.patch.object(lights, "fpp", return_value={"status_name": "idle", "seconds_played": "bad"}):
            status = lights.fpp_status()
        self.assertFalse(status["playing"])
        self.assertEqual(status["secondsPlayed"], 0)
        self.assertEqual(status["playlist"], "")
        self.assertEqual(status["title"], "")
        self.assertEqual(status["sequence"], "")
        self.assertEqual(status["media"], "")

    def test_reporting_posts_sequence_title_and_audio_name(self):
        self.configured()
        with mock.patch.object(lights, "http", side_effect=[{
            "status_name": "playing", "current_sequence": "Jingle Bells.fseq",
            "current_song": "Jingle Bells FM.mp3",
        }, {}]) as http:
            text = self.run_loop()
        payload = http.call_args.args[2]
        self.assertEqual(payload["title"], "Jingle Bells")
        self.assertEqual(payload["sequence"], "Jingle Bells.fseq")
        self.assertEqual(payload["media"], "Jingle Bells FM.mp3")
        self.assertIn("title=Jingle Bells media=Jingle Bells FM.mp3", text)

    def test_reporting_posts_and_logs_success_without_key(self):
        self.configured()
        with mock.patch.object(lights, "http", side_effect=[{
            "status_name": "playing", "current_song": "Carol.mp3"
        }, {}]) as http:
            text = self.run_loop()
        method, url, payload, headers = http.call_args.args
        self.assertEqual((method, url), ("POST", "https://example.test/api/fpp/status"))
        self.assertEqual(payload["title"], "Carol.mp3")
        self.assertEqual(headers, {"X-Api-Key": "private-test-key"})
        self.assertIn("website accepted playback", text)
        self.assertNotIn("private-test-key", text)

    def test_local_api_errors_are_attributed(self):
        self.configured()
        with mock.patch.object(lights, "http", side_effect=urllib.error.URLError("refused")):
            text = self.run_loop()
        self.assertIn("local FPP API /api/fppd/status failed", text)
        self.assertNotIn("website accepted", text)

    def test_website_errors_and_recovery_are_logged(self):
        self.configured()
        error = urllib.error.HTTPError("https://example.test/api/fpp/status", 401, "Unauthorized", {}, None)
        with mock.patch.object(lights, "http", side_effect=[{}, error, {}, {}]):
            text = self.run_loop(2)
        self.assertIn("website /api/fpp/status failed: HTTP Error 401", text)
        self.assertIn("website accepted playback", text)

    def test_non_object_website_reply_is_diagnostic(self):
        self.configured()
        with mock.patch.object(lights, "http", side_effect=[{}, []]):
            text = self.run_loop()
        self.assertIn("expected a JSON object", text)

    def test_valid_volume_rejects_bool_float_string_and_out_of_range(self):
        for bad in (True, False, 45.0, "45", -1, 101, None):
            self.assertIsNone(lights.valid_volume(bad))
        self.assertEqual(lights.valid_volume(0), 0)
        self.assertEqual(lights.valid_volume(100), 100)
        self.assertEqual(lights.valid_volume(45), 45)

    def test_apply_volume_skips_unchanged_value(self):
        with mock.patch.object(lights, "run_command") as run_command:
            result = lights.apply_volume(45, 45)
        run_command.assert_not_called()
        self.assertEqual(result, 45)

    def test_apply_volume_runs_command_on_change(self):
        with mock.patch.object(lights, "run_command") as run_command:
            result = lights.apply_volume(45, 30)
        run_command.assert_called_once_with(lights.VOLUME_COMMAND, ["45"])
        self.assertEqual(result, 45)

    def test_website_reply_applies_volume(self):
        self.configured()
        status = {"status_name": "idle"}
        with mock.patch.object(lights, "http", side_effect=[status, {"volume": 45}, "Volume Set"]):
            text = self.run_loop()
        self.assertIn("set volume to 45%", text)

    def test_unchanged_volume_is_not_resent(self):
        self.configured()
        status = {"status_name": "idle"}
        with mock.patch.object(lights, "http", side_effect=[
            status, {"volume": 45}, "Volume Set", status, {"volume": 45},
        ]):
            text = self.run_loop(2)
        self.assertEqual(text.count("set volume to 45%"), 1)

    def test_invalid_volume_is_logged_and_ignored(self):
        self.configured()
        status = {"status_name": "idle"}
        with mock.patch.object(lights, "http", side_effect=[status, {"volume": 150}]):
            text = self.run_loop()
        self.assertIn("ignoring invalid volume", text)

    def test_volume_command_failure_is_retried_next_poll(self):
        self.configured()
        status = {"status_name": "idle"}
        with mock.patch.object(lights, "http", side_effect=[
            status, {"volume": 45}, urllib.error.URLError("offline"), status, {"volume": 45}, "Volume Set",
        ]):
            # The failed command adds a retry wait on top of the normal poll wait.
            text = self.run_loop(3)
        self.assertIn("could not set volume", text)
        self.assertEqual(text.count("set volume to 45%"), 1)

    def test_unchanged_playback_does_not_spam_log(self):
        self.configured()
        with mock.patch.object(lights, "http", return_value={}):
            text = self.run_loop(3)
        self.assertEqual(text.count("website accepted playback"), 1)

    def test_failed_request_ack_survives_website_failure(self):
        self.configured()
        request = {"playlist": "Show", "when": "now", "requestId": "request-1"}
        replies = [{}, {"play": request}, {}, urllib.error.URLError("offline"), {}, {}]
        # A failed request adds a retry wait as well as the normal poll wait.
        with mock.patch.object(lights, "http", side_effect=replies) as http, mock.patch.object(
            lights, "check_request", side_effect=ValueError("rejected")
        ):
            self.run_loop(4)
        posts = [call for call in http.call_args_list if call.args[0] == "POST"]
        self.assertEqual(posts[1].args[2]["failed"], "request-1")
        self.assertEqual(posts[2].args[2]["failed"], "request-1")

    def test_unsafe_pid_never_signals_process_group(self):
        Path(lights.DATADIR).mkdir()
        for pid in ("0", "-1", "1", "not-a-pid"):
            Path(lights.PIDFILE).write_text(pid)
            with mock.patch.object(lights.os, "kill") as kill:
                self.assertFalse(lights.already_running())
                kill.assert_not_called()

    def test_http_serializes_payload_and_api_key_header(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'{"play": null}'
        with mock.patch.object(lights.urllib.request, "urlopen", return_value=response) as urlopen:
            result = lights.http("POST", "https://example.test/api/fpp/status", {"playing": True}, {"X-Api-Key": "secret"})
        request = urlopen.call_args.args[0]
        self.assertEqual(json.loads(request.data), {"playing": True})
        self.assertEqual(request.get_header("X-api-key"), "secret")
        self.assertIsNone(result["play"])

    def test_run_command_tolerates_fpps_plain_text_reply(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"Playlist Inserted"
        with mock.patch.object(lights.urllib.request, "urlopen", return_value=response):
            result = lights.run_command("Insert Playlist After Current", ["Jukebox", "1", "1"])
        self.assertEqual(result, "Playlist Inserted")

    def test_website_requests_are_queued_and_acknowledged_in_fifo_order(self):
        self.configured()
        candy = {"type": "both", "sequenceName": "Candy Cane Lane.fseq", "mediaName": "Candy Cane Lane.mp3"}
        fancy = {"type": "both", "sequenceName": "Fancy Like Christmas.fseq", "mediaName": "Fancy Like Christmas.mp3"}
        req1 = {"playlist": "Jukebox", "sequence": candy["sequenceName"], "requestId": "one"}
        req2 = {"playlist": "Jukebox", "sequence": fancy["sequenceName"], "requestId": "two"}
        background = {"playing": True, "status": "playing", "playlist": "Post-Show",
                      "sequence": "Jingle Bells - POST.fseq", "media": "Jingle Bells.mp3",
                      "title": "Jingle Bells - POST"}
        playing_candy = dict(background, playlist="Jukebox", sequence=candy["sequenceName"], media=candy["mediaName"])
        playing_fancy = dict(background, playlist="Jukebox", sequence=fancy["sequenceName"], media=fancy["mediaName"])
        observations = [background, playing_candy, playing_candy, background, playing_fancy, background]
        # Each iteration samples once for reporting and again after the website reply.
        observations = [status for status in observations for _ in range(2)] + [background]

        def fake_fpp(method, path):
            return {"mainPlaylist": [candy, fancy]}

        with mock.patch.object(lights, "fpp_status", side_effect=observations), mock.patch.object(
            lights, "http", side_effect=[{"play": req1}, {"play": req2}, {"play": req2}, {}, {}, {}, {}]
        ) as http, mock.patch.object(lights, "fpp", side_effect=fake_fpp), mock.patch.object(
            lights, "run_command"
        ) as command, mock.patch.object(lights, "MIN_START_GAP_SECONDS", 0):
            self.run_loop(7)
        self.assertEqual(command.call_args_list, [
            mock.call("Insert Playlist Immediate", ["Jukebox", "1", "1"]),
            mock.call("Insert Playlist Immediate", ["Jukebox", "2", "2"]),
        ])
        reports = [call.args[2]["requestQueue"] for call in http.call_args_list]
        self.assertEqual(reports[2], {"active": "one", "queued": ["two"], "started": True,
                         "sessionId": reports[0]["sessionId"], "received": ["one", "two"],
                         "retry": None})
        self.assertEqual(reports[-1], {"active": None, "queued": [], "started": False,
                          "sessionId": reports[0]["sessionId"], "received": ["one", "two"],
                          "retry": None})

    def test_request_uses_fresh_playback_after_website_response(self):
        self.configured()
        background = {"playing": True, "status": "playing", "playlist": "Post-Show",
                      "sequence": "Jingle Bells - POST.fseq", "media": "Jingle Bells.mp3", "title": "Jingle Bells"}
        current = dict(background, playlist="Jukebox", sequence="Candy Cane Lane.fseq", media="Candy Cane Lane.mp3")
        req = {"playlist": "Jukebox", "sequence": "Fancy Like Christmas.fseq", "requestId": "fresh"}
        entry = {"type": "both", "sequenceName": req["sequence"], "mediaName": "Fancy Like Christmas.mp3"}
        candy = {"type": "both", "sequenceName": "Candy Cane Lane.fseq", "mediaName": "Candy Cane Lane.mp3"}
        with mock.patch.object(lights, "fpp_status", side_effect=[background, current]), mock.patch.object(
            lights, "http", return_value={"play": req}
        ), mock.patch.object(lights, "fpp", return_value={"mainPlaylist": [entry, candy]}), mock.patch.object(
            lights, "run_command"
        ) as command:
            self.run_loop()
        command.assert_called_once_with("Insert Playlist After Current", ["Jukebox", "1", "1"])

    def test_lookup_retries_report_metadata_then_failed_id_and_advance_next(self):
        self.configured()
        queue = lights.SongRequests()
        first = {"playlist": "Jukebox", "sequence": "Candy.fseq", "requestId": "one"}
        second = dict(first, sequence="Fancy.fseq", requestId="two")
        queue.enqueue(first)
        queue.enqueue(second)
        clock = mock.Mock(return_value=100)
        times = iter((100, 110, 130, 170, 180))

        def reply(*args):
            clock.return_value = next(times)
            return {}

        stopper = LoopStop(6)  # Five polls plus the existing terminal-failure pause.
        with mock.patch.object(lights, "SongRequests", return_value=queue), mock.patch.object(
            lights.time, "monotonic", clock
        ), mock.patch.object(lights, "fpp_status", return_value={
            "playing": False, "status": "idle", "playlist": "", "sequence": "", "media": "", "title": ""
        }), mock.patch.object(
            lights, "request_song_keys", return_value=set()
        ), mock.patch.object(lights, "http", side_effect=reply) as http, mock.patch.object(
            lights, "request_item", side_effect=[RuntimeError("503")] * 4 + [(2, "Fancy.mp3")]
        ) as lookup, mock.patch.object(lights, "run_command") as command, mock.patch.object(
            stopper, "wait", wraps=stopper.wait
        ) as wait:
            self.run_loop_with_stop(stopper)
        reports = [call.args[2] for call in http.call_args_list]
        self.assertTrue(all(report["requestQueue"]["retry"] for report in reports[1:4]),
                (reports, self.output.getvalue()))
        self.assertEqual([report["requestQueue"]["retry"]["attempt"] for report in reports[1:4]], [1, 2, 3])
        self.assertTrue(all("failed" not in report for report in reports[:4]))
        self.assertEqual(reports[4]["failed"], "one")
        self.assertIsNone(reports[4]["requestQueue"]["retry"])
        self.assertEqual(reports[4]["requestQueue"]["queued"], ["two"])
        self.assertEqual(lookup.call_count, 5)
        command.assert_called_once_with("Insert Playlist Immediate", ["Jukebox", "2", "2"])
        self.assertEqual(sum(call.args[0] == lights.RETRY_PAUSE_SECONDS for call in wait.call_args_list), 1)

    def test_reporting_errors_hold_request_and_retry_state(self):
        self.configured()
        for source in ("status", "website"):
            with self.subTest(source=source):
                queue = lights.SongRequests()
                queue.enqueue({"playlist": "Jukebox", "sequence": "Candy.fseq", "requestId": "one"})
                with mock.patch.object(lights, "request_item", side_effect=RuntimeError("503")):
                    queue.advance({"playing": False, "status": "idle"}, set())
                before = queue.snapshot()
                with mock.patch.object(lights, "SongRequests", return_value=queue), mock.patch.object(
                    lights, "fpp_status", side_effect=RuntimeError("offline") if source == "status" else None,
                    return_value={"playing": False, "status": "idle"}
                ), mock.patch.object(lights, "http", side_effect=RuntimeError("offline")), mock.patch.object(
                    queue, "advance"
                ) as advance:
                    self.run_loop()
                advance.assert_not_called()
                self.assertEqual(queue.snapshot(), before)


class SongRequestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in {"DATADIR": self.tmp.name,
                            "RESET_QUEUE_FLAG": str(Path(self.tmp.name) / "reset_queue")}.items():
            patcher = mock.patch.object(lights, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.request = {"playlist": "Jukebox", "sequence": "Candy Cane Lane.fseq",
                        "media": "Candy Cane Lane.mp3", "requestId": "request-1"}
        self.candy = {"type": "both", "sequenceName": self.request["sequence"],
                      "mediaName": self.request["media"], "enabled": 1}
        self.fancy = {"type": "both", "sequenceName": "Fancy Like Christmas.fseq",
                      "mediaName": "Fancy Like Christmas.mp3"}
        self.playlist = {"mainPlaylist": [self.candy, self.fancy]}
        self.background = {"playing": True, "status": "playing", "playlist": "Post-Show",
                           "sequence": "Jingle Bells - POST.fseq", "media": "Jingle Bells FM.mp3",
                           "millisecondsPlayed": 20000}
        self.request_keys = frozenset({(self.candy["sequenceName"], self.candy["mediaName"]),
                                       (self.fancy["sequenceName"], self.fancy["mediaName"])})
        self.fpp_patch = mock.patch.object(lights, "fpp", return_value=self.playlist)
        self.fpp = self.fpp_patch.start()
        self.addCleanup(self.fpp_patch.stop)
        self.command_patch = mock.patch.object(lights, "run_command")
        self.command = self.command_patch.start()
        self.addCleanup(self.command_patch.stop)
        self.clock_patch = mock.patch.object(lights.time, "monotonic", return_value=100)
        self.clock = self.clock_patch.start()
        self.addCleanup(self.clock_patch.stop)

    def playing(self, entry):
        return {"playing": True, "status": "playing", "playlist": "Jukebox",
                "sequence": entry["sequenceName"], "media": entry["mediaName"],
                "millisecondsPlayed": 0}

    def second_request(self):
        return dict(self.request, requestId="request-2", sequence=self.fancy["sequenceName"],
                    media=self.fancy["mediaName"])

    def test_background_is_interrupted_with_exact_single_entry_range(self):
        lights.start_request(self.request, self.background, self.request_keys)
        self.fpp.assert_called_once_with("GET", "/api/playlist/Jukebox")
        self.command.assert_called_once_with("Insert Playlist Immediate", ["Jukebox", "1", "1"])

    def test_other_song_waits_even_when_website_says_now(self):
        lights.start_request(dict(self.second_request(), when="now"), self.playing(self.candy),
                              self.request_keys)
        self.command.assert_called_once_with("Insert Playlist After Current", ["Jukebox", "2", "2"])

    def test_idle_uses_bounded_insertion_not_start_whole_playlist(self):
        lights.start_request(self.request, {"playing": False, "status": "idle"},
                              self.request_keys)
        self.command.assert_called_once_with("Insert Playlist Immediate", ["Jukebox", "1", "1"])

    def test_interrupt_when_playing_song_is_not_in_request_playlist(self):
        candy = (self.candy["sequenceName"], self.candy["mediaName"])
        for playlist, song, status, keys, expected in (
            ("Post-Show", ("Jingle Bells - POST.fseq", "Jingle Bells FM.mp3"), "playing", self.request_keys, True),
            ("2026-A", ("Jingle Bells.fseq", "Jingle Bells FM.mp3"), "playing", self.request_keys, True),
            ("2026-A", candy, "playing", self.request_keys, False),
            ("Jukebox", candy, "playing", self.request_keys, False),
            ("Post-Show", ("Jingle Bells - POST.fseq", "Jingle Bells FM.mp3"), "paused", self.request_keys, False),
            ("Post-Show", ("Jingle Bells - POST.fseq", "Jingle Bells FM.mp3"), "playing", frozenset(), False),
        ):
            with self.subTest(playlist=playlist, song=song, status=status, keys=len(keys)):
                current = {"playlist": playlist, "sequence": song[0], "media": song[1], "status": status}
                self.assertEqual(lights.interruptible(current, keys), expected)

    def test_index_includes_lead_in_and_disabled_entries(self):
        self.playlist["leadIn"] = [{"type": "pause"}]
        self.playlist["mainPlaylist"].insert(0, {"type": "pause", "enabled": 0})
        lights.start_request(dict(self.request, playlistIndex=3), self.background,
                              self.request_keys)
        self.command.assert_called_once_with("Insert Playlist Immediate", ["Jukebox", "3", "3"])

    def test_unsafe_or_changed_selection_never_sends_command(self):
        for case in ("missing", "disabled", "duplicate", "shuffle", "invalid_shuffle", "nested", "dynamic",
                     "prefix", "filemode", "playonce", "wrong_index", "wrong_media", "sections", "bad_entry"):
            with self.subTest(case=case):
                playlist = {"mainPlaylist": [dict(self.candy)]}
                req = dict(self.request)
                entry = playlist["mainPlaylist"][0]
                if case == "missing":
                    entry["sequenceName"] = "Different.fseq"
                elif case == "disabled":
                    entry["enabled"] = 0
                elif case == "duplicate":
                    playlist["mainPlaylist"].append(dict(entry))
                elif case in ("shuffle", "invalid_shuffle"):
                    playlist["random"] = 1 if case == "shuffle" else "invalid"
                elif case in ("nested", "dynamic"):
                    playlist["leadIn"] = [{"type": "playlist" if case == "nested" else "dynamic"}]
                elif case == "prefix":
                    entry["sequencePrefix"] = "random"
                elif case == "filemode":
                    entry["fileMode"] = "random"
                elif case == "playonce":
                    entry["playOnce"] = 1
                elif case == "wrong_index":
                    req["playlistIndex"] = 2
                elif case == "wrong_media":
                    req["media"] = "Different.mp3"
                elif case == "sections":
                    playlist["mainPlaylist"] = {}
                elif case == "bad_entry":
                    playlist["mainPlaylist"] = [None]
                self.fpp.return_value = playlist
                with self.assertRaises(ValueError):
                    lights.start_request(req, self.background, self.request_keys)
                self.command.assert_not_called()

    def test_malformed_requests_rejected_before_enqueue(self):
        for req in (None, [], "song", {}, {"playlist": "Jukebox"},
                    dict(self.request, playlist="Post-Show"), dict(self.request, requestId=""),
                    dict(self.request, sequence="bad\nname"), dict(self.request, sequence=1),
                    dict(self.request, media=[]), dict(self.request, playlistIndex=True),
                    dict(self.request, playlistIndex=0), dict(self.request, playlistIndex="1")):
            with self.subTest(req=req), self.assertRaises(ValueError):
                lights.SongRequests().enqueue(req)

    def test_fifo_never_interrupts_active_request_or_overwrites_pending_insert(self):
        queue = lights.SongRequests()
        queue.enqueue(self.request)
        queue.advance(self.background, self.request_keys)
        queue.enqueue(self.second_request())
        queue.enqueue(self.second_request())
        self.assertEqual(queue.snapshot(), {"queued": ["request-2"], "active": "request-1", "started": False,
                            "sessionId": queue.session_id,
                            "received": ["request-1", "request-2"], "retry": None})
        self.clock.return_value = 120
        queue.advance(self.background, self.request_keys)  # Delayed FPP start: do not overwrite its pending slot.
        self.command.assert_called_once()
        queue.advance(self.playing(self.candy), self.request_keys)
        self.assertTrue(queue.snapshot()["started"])
        queue.advance(self.playing(self.candy), self.request_keys)
        self.command.assert_called_once()
        queue.advance(self.background, self.request_keys)
        self.assertEqual(self.command.call_args, mock.call("Insert Playlist Immediate", ["Jukebox", "2", "2"]))
        self.assertEqual(queue.snapshot()["active"], "request-2")
        queue.advance(self.playing(self.fancy), self.request_keys)
        queue.advance(self.background, self.request_keys)
        self.assertIsNone(queue.snapshot()["active"])
        queue.enqueue(self.request)  # Completed IDs remain deduplicated for this helper run.
        self.assertEqual(queue.snapshot()["queued"], [])

    def test_request_during_unrelated_song_uses_after_and_holds_following_requests(self):
        queue = lights.SongRequests()
        queue.enqueue(self.second_request())
        queue.advance(self.playing(self.candy), self.request_keys)
        self.command.assert_called_once_with("Insert Playlist After Current", ["Jukebox", "2", "2"])
        queue.enqueue(self.request)
        self.clock.return_value = 200
        queue.advance(self.playing(self.candy), self.request_keys)
        self.command.assert_called_once()

    def test_replay_does_not_confirm_start_until_position_resets(self):
        queue = lights.SongRequests()
        queue.enqueue(self.request)
        playing = dict(self.playing(self.candy), millisecondsPlayed=20000)
        queue.advance(playing, self.request_keys)
        queue.advance(dict(playing, millisecondsPlayed=25000), self.request_keys)
        self.assertFalse(queue.snapshot()["started"])
        queue.advance(dict(playing, millisecondsPlayed=0), self.request_keys)
        self.assertTrue(queue.snapshot()["started"])

    def test_fast_requests_are_queued_and_dispatch_is_paced(self):
        queue = lights.SongRequests()
        queue.enqueue(self.request)
        queue.enqueue(self.second_request())
        queue.advance(self.background, self.request_keys)
        queue.advance(self.playing(self.candy), self.request_keys)
        self.clock.return_value = 105
        queue.advance(self.background, self.request_keys)
        self.command.assert_called_once()
        self.clock.return_value = 110
        queue.advance(self.background, self.request_keys)
        self.assertEqual(self.command.call_count, 2)

    def test_stuck_insert_warns_once_per_reason_but_normal_wait_does_not(self):
        queue = lights.SongRequests()
        queue.enqueue(self.second_request())
        # After-current behind a 3 minute song: a long wait is normal.
        long_song = dict(self.playing(self.candy), millisecondsRemaining=180000)
        with mock.patch.object(lights.log, "warning") as warning:
            queue.advance(long_song, self.request_keys)
            self.clock.return_value = 250
            queue.advance(long_song, self.request_keys)
            warning.assert_not_called()
            self.clock.return_value = 300  # Past remaining time plus grace.
            queue.advance(long_song, self.request_keys)
            queue.advance(long_song, self.request_keys)
            self.assertEqual(warning.call_count, 1)
            queue.advance({"playing": False, "status": "idle"}, self.request_keys)
            self.assertEqual(warning.call_count, 2)

    def test_insert_lost_when_another_song_starts_warns(self):
        queue = lights.SongRequests()
        queue.enqueue(self.second_request())
        queue.advance(self.playing(self.candy), self.request_keys)
        with mock.patch.object(lights.log, "warning") as warning:
            queue.advance(self.playing(self.candy), self.request_keys)
            warning.assert_not_called()
            queue.advance(dict(self.background), self.request_keys)
            warning.assert_called_once()

    def test_paused_playback_holds_waiting_request(self):
        queue = lights.SongRequests()
        queue.enqueue(self.request)
        queue.advance(dict(self.background, status="paused"), self.request_keys)
        self.command.assert_not_called()

    def test_ambiguous_command_failure_holds_queue_without_retry(self):
        queue = lights.SongRequests()
        queue.enqueue(self.request)
        queue.enqueue(self.second_request())
        self.command.side_effect = RuntimeError("timeout")
        with self.assertRaises(RuntimeError):
            queue.advance(self.background, self.request_keys)
        self.clock.return_value = 200
        queue.advance(self.background, self.request_keys)
        self.command.assert_called_once()
        self.assertEqual(queue.snapshot()["active"], "request-1")
        self.assertEqual(queue.snapshot()["queued"], ["request-2"])
        self.assertIsNone(queue.snapshot()["retry"])
        self.assertIsNone(queue.retry_deadline)

    def test_ambiguous_success_can_be_reconciled_from_playback(self):
        queue = lights.SongRequests()
        queue.enqueue(self.request)
        self.command.side_effect = RuntimeError("timeout")
        with self.assertRaises(RuntimeError):
            queue.advance(self.background, self.request_keys)
        queue.advance(self.playing(self.candy), self.request_keys)
        self.assertTrue(queue.snapshot()["started"])
        queue.advance(self.background, self.request_keys)
        self.assertIsNone(queue.snapshot()["active"])

    def test_invalid_catalog_target_fails_without_blocking_next_selection(self):
        queue = lights.SongRequests()
        queue.enqueue(dict(self.request, sequence="Missing.fseq"))
        queue.enqueue(self.second_request())
        with self.assertRaises(ValueError):
            queue.advance(self.background, self.request_keys)
        self.assertEqual(queue.last_attempt, "request-1")
        self.assertIsNone(queue.active)
        self.assertIsNone(queue.snapshot()["retry"])
        self.command.assert_not_called()
        queue.advance(self.background, self.request_keys)
        self.command.assert_called_once_with("Insert Playlist Immediate", ["Jukebox", "2", "2"])

    def test_queue_limit_does_not_lose_existing_requests(self):
        queue = lights.SongRequests()
        with mock.patch.object(lights, "MAX_QUEUED_REQUESTS", 1):
            queue.enqueue(self.request)
            with self.assertRaises(ValueError):
                queue.enqueue(self.second_request())
        self.assertEqual(queue.snapshot()["queued"], ["request-1"])
        self.assertEqual(queue.snapshot()["received"], ["request-1"])
        self.assertNotIn("request-2", queue.seen)

    def test_lookup_backoff_is_bounded_fifo_and_nonblocking(self):
        queue = lights.SongRequests()
        queue.enqueue(self.request)
        queue.enqueue(self.second_request())
        self.fpp.side_effect = RuntimeError("local FPP API 503")
        with mock.patch.object(lights.time, "time_ns", return_value=1_700_000_000_000_000_000), mock.patch.object(
            lights.log, "warning"
        ) as warning, mock.patch.object(lights.time, "sleep") as sleep:
            for attempt, now, delay in ((1, 100, 10), (2, 110, 20), (3, 130, 40)):
                self.clock.return_value = now
                queue.advance(self.background, self.request_keys)
                self.assertEqual(queue.snapshot()["retry"], {
                    "id": "request-1", "attempt": attempt, "maxRetries": 3,
                    "retryAtMs": 1_700_000_000_000 + delay * 1000,
                })
                self.assertEqual(queue.retry_deadline, now + delay)
                self.assertEqual(queue.snapshot()["queued"], ["request-1", "request-2"])
                self.assertIsNone(queue.active)
                self.assertIsNone(queue.last_dispatch)
                queue.enqueue(self.request)  # Redelivery neither duplicates nor resets backoff.
                self.clock.return_value = now + delay - 0.001
                queue.advance(self.background, self.request_keys)
                self.assertEqual(self.fpp.call_count, attempt)
            self.assertEqual(warning.call_count, 3)
            sleep.assert_not_called()
        self.clock.return_value = 170
        with self.assertRaisesRegex(RuntimeError, "503"):
            queue.advance(self.background, self.request_keys)
        self.assertEqual(self.fpp.call_count, 4)
        self.assertEqual(queue.last_attempt, "request-1")
        self.assertEqual(queue.snapshot()["queued"], ["request-2"])
        self.assertIsNone(queue.snapshot()["retry"])
        self.assertIsNone(queue.retry_deadline)
        self.command.assert_not_called()
        queue.enqueue(self.request)  # Exhausted IDs remain seen.
        self.assertEqual(queue.snapshot()["queued"], ["request-2"])
        self.fpp.side_effect = None
        queue.advance(self.background, self.request_keys)
        self.command.assert_called_once_with("Insert Playlist Immediate", ["Jukebox", "2", "2"])

    def test_success_on_each_retry_clears_state_before_command(self):
        for failures in (1, 2, 3):
            with self.subTest(failures=failures):
                queue = lights.SongRequests()
                queue.enqueue(self.request)
                self.command.reset_mock()
                self.fpp.side_effect = [RuntimeError("offline")] * failures + [self.playlist]
                now = 100
                for delay in (10, 20, 40)[:failures]:
                    self.clock.return_value = now
                    queue.advance(self.background, self.request_keys)
                    now += delay
                self.clock.return_value = now

                def inserted(*args):
                    self.assertIsNone(queue.retry)
                    self.assertIsNone(queue.retry_deadline)
                    self.assertIsNotNone(queue.active)

                self.command.side_effect = inserted
                queue.advance(self.background, self.request_keys)
                self.command.assert_called_once()
                self.assertEqual(queue.snapshot()["queued"], [])
                queue.advance(self.playing(self.candy), self.request_keys)
                self.assertTrue(queue.snapshot()["started"])

    def test_local_http_and_json_lookup_errors_are_transient(self):
        self.fpp_patch.stop()  # Exercise the real local API wrapper, not a mocked RuntimeError.
        for error in (urllib.error.HTTPError(lights.FPP, 503, "Unavailable", {}, None),
                      json.JSONDecodeError("invalid JSON", "?", 0)):
            with self.subTest(error=type(error).__name__), mock.patch.object(lights, "http", side_effect=error):
                queue = lights.SongRequests()
                queue.enqueue(self.request)
                queue.advance(self.background, self.request_keys)
                self.assertEqual(queue.snapshot()["retry"]["attempt"], 1)
                self.assertEqual(queue.snapshot()["queued"], ["request-1"])
                self.command.assert_not_called()

    def test_permanent_mapping_error_after_transient_drops_and_clears_retry(self):
        queue = lights.SongRequests()
        queue.enqueue(self.request)
        queue.enqueue(self.second_request())
        self.fpp.side_effect = [RuntimeError("offline"), {"mainPlaylist": [self.fancy]}, self.playlist]
        queue.advance(self.background, self.request_keys)
        self.clock.return_value = 110
        with self.assertRaises(ValueError):
            queue.advance(self.background, self.request_keys)
        self.assertIsNone(queue.retry)
        self.assertIsNone(queue.retry_deadline)
        self.assertIsNone(queue.active)
        self.command.assert_not_called()
        queue.advance(self.background, self.request_keys)
        self.command.assert_called_once_with("Insert Playlist Immediate", ["Jukebox", "2", "2"])

    def test_snapshot_session_and_bounded_recent_received_preserve_dedup(self):
        queue = lights.SongRequests()
        self.assertRegex(queue.snapshot()["sessionId"], r"^[0-9a-f]{32}$")
        self.assertNotEqual(queue.session_id, lights.SongRequests().session_id)
        self.assertEqual(queue.snapshot()["received"], [])
        self.assertIsNone(queue.snapshot()["retry"])
        for index in range(105):
            queue.enqueue(dict(self.request, requestId=str(index)))
            queue.waiting.popleft()  # Simulate draining without playing 105 tracks.
        snapshot = queue.snapshot()
        self.assertEqual(snapshot["received"], [str(index) for index in range(5, 105)])
        queue.enqueue(dict(self.request, requestId="0"))  # Eviction must not weaken same-ID dedup.
        self.assertEqual(queue.snapshot(), snapshot)
        snapshot["received"].clear()
        self.assertEqual(len(queue.snapshot()["received"]), 100)

    def test_reset_queue_flag_clears_waiting_active_and_dedup_state(self):
        Path(lights.RESET_QUEUE_FLAG).touch()
        queue = lights.SongRequests()
        session_id = queue.session_id
        queue.enqueue(self.request)
        queue.advance(self.background, self.request_keys)
        queue.enqueue(self.second_request())
        self.assertTrue(lights.check_reset_queue(queue))
        self.assertFalse(Path(lights.RESET_QUEUE_FLAG).exists())
        self.assertNotEqual(queue.session_id, session_id)
        self.assertEqual(queue.snapshot(), {"queued": [], "active": None, "started": False,
                                            "sessionId": queue.session_id, "received": [], "retry": None})
        queue.enqueue(self.request)  # requestId is no longer seen as a duplicate.
        self.assertEqual(queue.snapshot()["queued"], ["request-1"])

    def test_reset_clears_pending_retry_and_rotates_session(self):
        queue = lights.SongRequests()
        queue.enqueue(self.request)
        self.fpp.side_effect = RuntimeError("503")
        queue.advance(self.background, self.request_keys)
        session_id = queue.session_id
        with mock.patch.object(lights.os, "remove"):
            self.assertTrue(lights.check_reset_queue(queue))
        self.assertNotEqual(queue.session_id, session_id)
        self.assertIsNone(queue.retry_deadline)
        self.assertIsNone(queue.last_attempt)
        self.assertEqual(queue.seen, set())
        self.assertEqual(queue.snapshot()["received"], [])
        self.assertIsNone(queue.snapshot()["retry"])
        queue.enqueue(self.request)
        self.fpp.side_effect = None
        queue.advance(self.background, self.request_keys)
        self.command.assert_called_once()

    def test_no_reset_queue_flag_is_a_noop(self):
        queue = lights.SongRequests()
        queue.enqueue(self.request)
        before = queue.snapshot()
        self.assertFalse(lights.check_reset_queue(queue))
        self.assertEqual(queue.snapshot(), before)

@unittest.skipUnless(os.name == "posix" and Path("/proc/self/cmdline").exists(), "requires Linux and Bash")
class StartupTests(unittest.TestCase):
    def test_missing_helper_is_logged_instead_of_discarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "fpp" / "scripts").mkdir(parents=True)
            (root / "fpp" / "scripts" / "common").write_text('LOGDIR="${MEDIADIR}/logs"\n')
            plugin = root / "plugins" / "FPPLightsPlugin"
            (plugin / "scripts").mkdir(parents=True)
            # There is deliberately no daemon; Python must report the resolved path.
            script = plugin / "scripts" / "postStart.sh"
            script.write_bytes((ROOT / "scripts" / "postStart.sh").read_bytes())
            result = subprocess.run(["bash", str(script)], env=dict(
                os.environ, FPPDIR=str(root / "fpp"), MEDIADIR=str(root / "media")
            ), capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            text = (root / "media" / "logs" / "plugin-3117Lights.log").read_text()
            self.assertIn(str(plugin / "daemon" / "3117lights.py"), text)
            self.assertIn("can't open file", text)


if __name__ == "__main__":
    unittest.main()