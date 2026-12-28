"""battery_alert.py: low strap battery notification. Canned battery.json files and a fake sender;
notify-send is never run."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import battery_alert as ba
import whoop_poc as w

NOW = 1_800_000_000
ENV_KEYS = ("WHOOP_BATTERY_LOW_PCT", "WHOOP_BATTERY_CRITICAL_PCT")


class Sender:
    """Records each notification; returns `ok` (True = notify-send exited 0)."""

    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def __call__(self, urgency, summary, body):
        self.calls.append((urgency, summary, body))
        return self.ok


class BatteryAlert(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / ba.STATE_FILE
        for p in (mock.patch.object(w, "STATE_DIR", self.dir), mock.patch.dict(os.environ, {}, clear=False)):
            p.start()
            self.addCleanup(p.stop)
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        self.logs = []

    def battery(self, pct, unix=NOW, **extra):
        doc = {"schema": 1, "pct": round(pct) if isinstance(pct, (int, float)) else pct, "unix": unix,
               "source": "whoop-cmd-26", **extra}
        if isinstance(pct, float):
            doc["pct_exact"] = pct
        (self.dir / "battery.json").write_text(json.dumps(doc))

    def run_at(self, pct, sender, now=NOW, **kw):
        if pct is not None:
            self.battery(pct, unix=now, **kw)
        return ba.check(self.path, now=now, send=sender, log=self.logs.append)

    def level(self):
        return json.loads(self.path.read_text())["level"]

    def urgencies(self, sender):
        return [u for u, _, _ in sender.calls]

    def test_no_notification_above_threshold(self):
        s = Sender()
        self.assertEqual(self.run_at(21, s), 0)
        self.assertEqual((s.calls, self.level()), ([], "ok"))

    def test_notifies_at_threshold_and_once_while_low(self):
        s = Sender()
        self.run_at(20, s)                                   # at the threshold counts
        (urgency, summary, _), = s.calls
        self.assertEqual((urgency, summary), ("normal", "WHOOP strap battery low: 20%"))
        for pct in (19, 18, 22, 25, 15, 11):                 # stays low, wobbles inside the hysteresis band
            self.run_at(pct, s, now=NOW + 900)
        self.assertEqual(len(s.calls), 1)
        self.assertEqual(self.level(), "low")

    def test_rearms_only_above_hysteresis(self):
        s = Sender()
        self.run_at(18, s)
        self.run_at(25, s)                                   # 20 + 5: still inside the band
        self.assertEqual(self.level(), "low")
        self.run_at(19, s)
        self.assertEqual(len(s.calls), 1)
        self.run_at(26, s)                                   # above the band: re-armed
        self.assertEqual(self.level(), "ok")
        self.run_at(20, s)
        self.assertEqual(self.urgencies(s), ["normal", "normal"])

    def test_critical_once_with_critical_urgency(self):
        s = Sender()
        self.run_at(19, s)
        self.run_at(10, s)
        self.run_at(8, s)
        self.run_at(12, s)                                   # inside critical's band: no step down
        self.run_at(9, s)
        self.assertEqual(self.urgencies(s), ["normal", "critical"])
        self.assertEqual(s.calls[1][1], "WHOOP strap battery critical: 10%")
        self.assertEqual(self.level(), "critical")

    def test_straight_to_critical_sends_one(self):
        s = Sender()
        self.run_at(7.4, s)
        self.assertEqual(self.urgencies(s), ["critical"])
        self.assertEqual(s.calls[0][1], "WHOOP strap battery critical: 7%")

    def test_critical_steps_down_to_low_without_notifying(self):
        s = Sender()
        self.run_at(9, s)
        self.run_at(16, s)                                   # > 10 + 5: back to low, already notified
        self.assertEqual((self.level(), len(s.calls)), ("low", 1))
        self.run_at(10, s)                                   # crossing critical again notifies again
        self.assertEqual(self.urgencies(s), ["critical", "critical"])
        self.run_at(80, s)                                   # charged: all the way back to ok
        self.assertEqual(self.level(), "ok")

    def test_missing_invalid_or_stale_readings_never_notify(self):
        s = Sender()
        self.assertEqual(ba.check(self.path, now=NOW, send=s, log=self.logs.append), 0)     # no battery.json
        (self.dir / "battery.json").write_text("{not json")
        ba.check(self.path, now=NOW, send=s, log=self.logs.append)
        self.battery(None)                                                                   # pct null
        ba.check(self.path, now=NOW, send=s, log=self.logs.append)
        self.battery(5, source="bas")                                                        # untrusted source
        ba.check(self.path, now=NOW, send=s, log=self.logs.append)
        self.battery(5, pct_exact=None)                                                      # pct_exact null
        ba.check(self.path, now=NOW, send=s, log=self.logs.append)
        self.battery(5, unix=NOW - ba.MAX_AGE_S - 1)                                         # stale
        ba.check(self.path, now=NOW, send=s, log=self.logs.append)
        self.battery(5, unix=NOW + 3600)                                                     # from the future
        ba.check(self.path, now=NOW, send=s, log=self.logs.append)
        self.assertEqual((s.calls, self.path.exists()), ([], False))

    def test_unknown_reading_keeps_the_latch(self):
        s = Sender()
        self.run_at(15, s)
        self.battery(15, unix=NOW - ba.MAX_AGE_S - 1)
        ba.check(self.path, now=NOW, send=s, log=self.logs.append)
        self.run_at(14, s)
        self.assertEqual((len(s.calls), self.level()), (1, "low"))

    def test_failed_notify_is_retried(self):
        bad = Sender(ok=False)
        self.assertEqual(self.run_at(15, bad), 1)
        self.assertEqual(self.level(), "ok")
        good = Sender()
        self.assertEqual(self.run_at(15, good), 0)
        self.assertEqual((len(good.calls), self.level()), (1, "low"))

    def test_thresholds_from_env(self):
        s = Sender()
        with mock.patch.dict(os.environ, {"WHOOP_BATTERY_LOW_PCT": "30", "WHOOP_BATTERY_CRITICAL_PCT": "off"}):
            self.run_at(28, s)
            self.run_at(3, s)                                # critical disabled: no second notification
        self.assertEqual(self.urgencies(s), ["normal"])

    def test_disabled_sends_nothing(self):
        for off in ("0", "off"):
            s = Sender()
            with mock.patch.dict(os.environ, {"WHOOP_BATTERY_LOW_PCT": off}):
                self.assertEqual(self.run_at(2, s), 0)
            self.assertEqual((s.calls, self.path.exists()), ([], False))

    def test_invalid_env_falls_back_to_defaults(self):
        with mock.patch.dict(os.environ, {"WHOOP_BATTERY_LOW_PCT": "lots", "WHOOP_BATTERY_CRITICAL_PCT": "150"}):
            self.assertEqual(ba.thresholds(self.logs.append), (ba.DEFAULT_LOW_PCT, ba.DEFAULT_CRITICAL_PCT))
        with mock.patch.dict(os.environ, {"WHOOP_BATTERY_LOW_PCT": "10", "WHOOP_BATTERY_CRITICAL_PCT": "15"}):
            self.assertEqual(ba.thresholds(self.logs.append), (10.0, None))     # critical must be below low
        self.assertEqual(len(self.logs), 3)

    def test_dry_run_and_test_flag(self):
        s = Sender()
        self.battery(12, unix=NOW)
        with mock.patch.object(ba.time, "time", return_value=NOW):
            self.assertEqual(ba.run(SimpleNamespace(dry_run=True, test=False), s, self.logs.append), 0)
        self.assertEqual((s.calls, self.path.exists()), ([], False))
        self.assertIn("would notify: low", self.logs[-1])
        self.assertEqual(ba.run(SimpleNamespace(dry_run=False, test=True), s, self.logs.append), 0)
        self.assertEqual((len(s.calls), self.path.exists()), (1, False))

    def test_notify_send_command(self):
        with mock.patch.object(ba.shutil, "which", return_value="/usr/bin/notify-send"), \
                mock.patch.object(ba.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(ba.notify_send("critical", "S", "B"))
        argv = run.call_args.args[0]
        self.assertEqual(argv, ["/usr/bin/notify-send", "--app-name", "WHOOP", "--urgency", "critical",
                                "--icon", "battery-caution", "S", "B"])
        with mock.patch.object(ba.shutil, "which", return_value=None):
            self.assertFalse(ba.notify_send("normal", "S", "B"))

    def test_cli_does_not_need_the_db(self):
        self.battery(50, unix=NOW)
        with self.assertRaises(SystemExit) as e:       # the reading is stale against the real clock: no notify
            w.main(["battery-alert", "--db", str(self.dir / "missing.db")])
        self.assertEqual(e.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
