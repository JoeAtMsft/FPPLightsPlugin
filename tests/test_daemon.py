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