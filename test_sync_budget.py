"""contrib/whoop-sync battery-aware drain budget.

`budget` is a dry run (no BLE). The watchdog tests run `sync` against a fake NOOP capture dir whose
.venv/bin/python is a stub: the battery probe writes a canned battery.json, and the fake drain sleeps
until SIGTERM, then reports like NOOP does. Nothing touches Bluetooth or the real store.
"""
import json
import os
import signal
import subprocess
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

WRAPPER = Path(__file__).resolve().parent / "contrib" / "whoop-sync"

FAKE_PY = r'''#!/usr/bin/env python3
import json, os, signal, sys, time
args = sys.argv[1:]
if any(a.endswith("whoop_battery.py") for a in args):
    pct = os.environ.get("FAKE_BATTERY")
    if pct is None or pct == "fail":
        print("battery: strap not advertising", flush=True)
        sys.exit(1)
    out = args[args.index("--out") + 1]
    json.dump({"schema": 1, "pct": round(float(pct)), "pct_exact": float(pct), "unix": int(time.time())}, open(out, "w"))
    print(f"battery: {pct}%", flush=True)
    sys.exit(0)
# fake drain
stop = {"v": False}
def on_term(*_):
    stop["v"] = True
signal.signal(signal.SIGTERM, on_term)
signal.signal(signal.SIGINT, on_term)
limit = float(os.environ.get("FAKE_DRAIN_SECONDS", "600"))
t0 = time.time()
while not stop["v"] and time.time() - t0 < limit:
    time.sleep(0.1)
print("  session ended: idle (+1 frames this session)", flush=True)
print("stored this run: 1 frames   db=captures/whoop.db", flush=True)
print("  drained to completion: no (resume to continue)", flush=True)
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.state = root / "state"
        self.conf = root / "config"
        self.cap = root / "capture"
        (self.cap / ".venv" / "bin").mkdir(parents=True)
        fake = self.cap / ".venv" / "bin" / "python"
        fake.write_text(FAKE_PY)
        fake.chmod(0o755)
        (self.conf / "whoop-poc").mkdir(parents=True)
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(root),
            "XDG_STATE_HOME": str(self.state),
            "XDG_CONFIG_HOME": str(self.conf),
            "XDG_RUNTIME_DIR": str(root / "run"),
            "WHOOP_CAPTURE_DIR": str(self.cap),
            "WHOOP_ADDRESS": "AA:BB:CC:DD:EE:FF",
        }
        (root / "run").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_wrapper(self, *args, **extra):
        env = dict(self.env)
        env.update({k: str(v) for k, v in extra.items()})
        return subprocess.run([str(WRAPPER), *args], env=env, capture_output=True, text=True, timeout=60)

    def write_battery(self, pct, unix=None):
        d = self.state / "whoop-poc"
        d.mkdir(parents=True, exist_ok=True)
        (d / "battery.json").write_text(json.dumps({"pct": pct, "pct_exact": pct, "unix": unix or int(time.time())}))


class BudgetChoice(Base):
    def budget(self, **extra):
        r = self.run_wrapper("budget", **extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_high_battery_gets_long_budget(self):
        self.write_battery(95.3)
        self.assertEqual(self.budget(), "budget: battery 95.3% > 75% -> 240 min (14400 s)")

    def test_low_battery_gets_normal_budget(self):
        self.write_battery(60)
        self.assertEqual(self.budget(), "budget: battery 60.0% <= 75% -> 30 min (1800 s)")

    def test_exactly_threshold_is_not_above(self):
        self.write_battery(75.0)
        self.assertIn("battery 75.0% <= 75% -> 30 min (1800 s)", self.budget())

    def test_just_above_threshold(self):
        self.write_battery(75.1)
        self.assertIn("-> 240 min (14400 s)", self.budget())

    def test_missing_battery_falls_back(self):
        self.assertEqual(self.budget(), "budget: battery unreadable -> 30 min (1800 s)")

    def test_stale_battery_falls_back(self):
        self.write_battery(99, unix=int(time.time()) - 3600)
        self.assertEqual(self.budget(), "budget: battery unreadable -> 30 min (1800 s)")

    def test_corrupt_battery_falls_back(self):
        d = self.state / "whoop-poc"
        d.mkdir(parents=True)
        (d / "battery.json").write_text("{not json")
        self.assertEqual(self.budget(), "budget: battery unreadable -> 30 min (1800 s)")

    def test_env_overrides(self):
        self.write_battery(90)
        out = self.budget(WHOOP_SYNC_BUDGET_HIGH_BATT_MIN=120, WHOOP_SYNC_HIGH_BATT_PCT=80)
        self.assertEqual(out, "budget: battery 90.0% > 80% -> 120 min (7200 s)")
        self.write_battery(50)
        out = self.budget(WHOOP_SYNC_BUDGET_MIN=45)
        self.assertEqual(out, "budget: battery 50.0% <= 75% -> 45 min (2700 s)")

    def test_invalid_values_use_defaults(self):
        self.write_battery(90)
        out = self.budget(WHOOP_SYNC_BUDGET_HIGH_BATT_MIN="abc")
        self.assertIn("ignoring invalid WHOOP_SYNC_BUDGET_HIGH_BATT_MIN", out)
        self.assertIn("-> 240 min (14400 s)", out)
        self.write_battery(10)
        out = self.budget(WHOOP_SYNC_BUDGET_MIN="-5", WHOOP_SYNC_HIGH_BATT_PCT="x")
        self.assertIn("ignoring invalid WHOOP_SYNC_BUDGET_MIN", out)
        self.assertIn("ignoring invalid WHOOP_SYNC_HIGH_BATT_PCT", out)
        self.assertIn("-> 30 min (1800 s)", out)

    def test_legacy_sync_max_sets_normal_budget(self):
        self.write_battery(10)
        out = self.budget(WHOOP_SYNC_MAX=1200)
        self.assertEqual(out, "budget: battery 10.0% <= 75% -> 20 min (1200 s)")


class Watchdog(Base):
    def sync(self, **extra):
        t0 = time.time()
        r = self.run_wrapper("sync", **extra)
        return r, time.time() - t0

    def log(self):
        return (self.state / "whoop-poc" / "last-sync.log").read_text()

    def test_low_battery_drain_stopped_at_budget(self):
        # 0.1 min = 6 s budget
        r, elapsed = self.sync(FAKE_BATTERY=40, WHOOP_SYNC_BUDGET_MIN=0.1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log = self.log()
        self.assertIn("budget: battery 40.0% <= 75% -> 0.1 min (6 s)", log)
        self.assertIn("budget: 6 s reached; asking the drain to stop, save and decode", log)
        self.assertIn("stored this run: 1 frames", log)
        self.assertLess(elapsed, 25)
        self.assertGreaterEqual(elapsed, 5)
        sync = json.loads((self.state / "whoop-poc" / "sync.json").read_text())
        self.assertEqual(sync["outcome"], "partial")

    def test_high_battery_uses_long_budget_and_finishes_early(self):
        r, elapsed = self.sync(FAKE_BATTERY=95, FAKE_DRAIN_SECONDS=2, WHOOP_SYNC_BUDGET_HIGH_BATT_MIN=0.5)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log = self.log()
        self.assertIn("budget: battery 95.0% > 75% -> 0.5 min (30 s)", log)
        self.assertNotIn("reached; asking the drain", log)
        self.assertLess(elapsed, 15)

    def test_unreadable_battery_uses_normal_budget(self):
        r, elapsed = self.sync(FAKE_BATTERY="fail", WHOOP_SYNC_BUDGET_MIN=0.1)
        log = self.log()
        self.assertIn("budget: battery unreadable -> 0.1 min (6 s)", log)
        self.assertIn("budget: 6 s reached", log)


if __name__ == "__main__":
    unittest.main()
