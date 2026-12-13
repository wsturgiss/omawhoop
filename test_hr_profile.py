"""hr_profile.py (derived resting and max HR), its sources and cache, and spoke mode. Synthetic data only."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import coach
import hr_profile as hp
import webhook
import whoop_poc as w
from test_workout_detail import T0, hr_trace, samples, window

ENV = ("WHOOP_MAX_HR", "WHOOP_RESTING_HR", "WHOOP_PUSH_HOST", "WHOOP_COACH_WEBHOOK_URL", "WHOOP_COACH_WEBHOOK_AUTH")
DAY = 86400


def nights(*vals):
    return [{"date": f"2026-11-{i + 1:02}", "rest_hr": v} for i, v in enumerate(vals)]


def peaks(*vals):
    return [{"peak_hr_5s": v, "peak_unix": T0 + i, "local": "11-11 10:30:00", "workout_id": f"w{i}"}
            for i, v in enumerate(vals)]


def profile(rest=None, mx=None, computed=T0):
    return {"schema": w.PROFILE_SCHEMA, "computed_unix": computed, "sleep_source": "heuristic",
            "rest_hr": {"value": rest, "nights": [], "method": "m", "why": "too few"},
            "max_hr": {"value": mx, "peaks": peaks(mx) if mx else [], "method": "m", "why": "too few"}}


class State(unittest.TestCase):
    def setUp(self):
        self.addCleanup(w.refresh_zones)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for p in (mock.patch.object(w, "STATE_DIR", self.dir), mock.patch.dict(os.environ, {}, clear=False)):
            p.start()
            self.addCleanup(p.stop)
        for k in ENV:
            os.environ.pop(k, None)
        w.refresh_zones()
        self.logs = []

    def cache(self, **kw):
        w.write_json(self.dir / w.PROFILE_FILE, profile(**kw))
        return w.refresh_zones()


class Derive(unittest.TestCase):
    def test_rest_is_a_low_percentile(self):
        self.assertEqual(hp.derive_rest(nights(50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60))["value"], 51)

    def test_rest_one_low_night_moves_it_little(self):
        self.assertGreaterEqual(hp.derive_rest(nights(35, *[52] * 20))["value"], 51)

    def test_rest_needs_enough_nights(self):
        d = hp.derive_rest(nights(50, 51, 52, 53))
        self.assertEqual((d["value"], d["why"]), (None, "needs 5 nights, has 4"))
        self.assertIsNone(hp.derive_rest([])["value"])

    def test_rest_inputs_skip_naps_and_implausible_values(self):
        def night(day, hr, hours=8):
            end = coach.day_bounds(coach.local_date(T0 + day * DAY))[0] + 7 * 3600
            return w.SleepWindow(end - hours * 3600, end, [], resting_hr=hr)
        nap = w.SleepWindow(T0, T0 + 2 * 3600, [], resting_hr=48)
        got = hp.rest_inputs([night(2, 20), night(1, 51.4), night(0, 50), nap], T0 - 30 * DAY)
        self.assertEqual([n["rest_hr"] for n in got], [50, 51])
        self.assertEqual(hp.rest_inputs([night(0, 50)], T0 + DAY), [])

    def test_night_rest_from_asleep_minutes(self):
        mins = [w.Minute(T0 + 60 * i, hr, 0.0, 60, True) for i, hr in enumerate([60] * 5 + [50] * 5 + [40] + [60] * 5)]
        self.assertEqual(hp.night_rest(w.SleepWindow(T0, T0 + 960, mins)), 48)
        self.assertIsNone(hp.night_rest(w.SleepWindow(T0, T0 + 180, mins[:3])))

    def test_max_skips_an_uncorroborated_peak(self):
        self.assertEqual(hp.derive_max(peaks(170, 178, 184, 215))["value"], 184)
        self.assertEqual(hp.derive_max(peaks(170, 178, 184))["value"], 184)

    def test_max_not_derived(self):
        for vals, why in (((), "needs 3"), ((180, 181), "needs 3"), ((165, 180, 200), "no peak within"),
                          ((140, 141, 142), "below 160")):
            d = hp.derive_max(peaks(*vals))
            self.assertIsNone(d["value"], vals)
            self.assertIn(why, d["why"])


class StoredPeaks(State):
    def test_workout_across_a_load_boundary_counts_once(self):
        since = T0 - hp.LOAD_DAYS * DAY + 600        # the first span ends 10 min into the run at T0
        ss = samples(hr_trace((600, 80), (1800, 160), (600, 80), t0=T0 - 600))

        def load(db, a, b, address=None):
            return [s for s in ss if a <= s.unix <= b], {}
        with mock.patch.object(w, "load_samples", load):
            got = hp.stored_peaks(None, since, T0 + DAY)
        self.assertEqual([(p["peak_hr_5s"], p["workout_id"]) for p in got], [(160, "2026-11-11-1030")])
        self.assertNotIn("start_unix", got[0])


class Sources(State):
    def test_default_without_a_cache(self):
        z = coach.zones()
        self.assertEqual((z["rest_hr"], z["rest_hr_source"], z["max_hr"], z["max_hr_source"]),
                         (60, "default", 190, "default"))
        self.assertEqual((z["observed_peak"], z["profile_computed_unix"]), (None, None))

    def test_derived_cutoffs(self):
        self.cache(rest=50, mx=180)
        z = coach.zones()
        self.assertEqual([z[k] for k in ("Z1", "Z2", "Z3", "Z4", "Z5")], [115, 128, 141, 154, 167])
        self.assertEqual((z["rest_hr_source"], z["max_hr_source"]), ("derived", "derived"))
        self.assertEqual((z["observed_peak"]["peak_hr_5s"], z["profile_computed_unix"]), (180, T0))
        self.assertEqual(w.hr_zone(115)[0], "Z1")        # the default arguments follow the cache too
        self.assertIn("max 180 (derived; top workout 5-s peak 180", w.max_hr_text(w.max_hr_info()))

    def test_each_value_resolves_on_its_own(self):
        os.environ["WHOOP_RESTING_HR"] = "55"
        z = self.cache(rest=50, mx=180)
        self.assertEqual((z["rest_hr"], z["rest_hr_source"], z["max_hr"], z["max_hr_source"]),
                         (55, "override", 180, "derived"))
        del os.environ["WHOOP_RESTING_HR"]
        z = self.cache(rest=50)                          # max could not be derived
        self.assertEqual((z["rest_hr_source"], z["max_hr"], z["max_hr_source"]), ("derived", 190, "default"))

    def test_bad_cache_is_ignored(self):
        for text in ("{", "[]", '{"schema": "other"}'):
            (self.dir / w.PROFILE_FILE).write_text(text)
            self.assertEqual(w.refresh_zones()["max_hr_source"], "default")


class Refresh(State):
    def test_writes_the_cache_and_skips_while_fresh(self):
        with mock.patch.object(hp, "compute", lambda db, address, now, heuristic: profile(50, 180, now)):
            self.assertTrue(hp.refresh(None, now=T0, stale_hours=20, log=self.logs.append))
            self.assertEqual((w.REST_HR, w.MAX_HR), (50, 180))
            self.assertFalse(hp.refresh(None, now=T0 + 3600, stale_hours=20, log=self.logs.append))
            self.assertTrue(hp.refresh(None, now=T0 + 21 * 3600, stale_hours=20, log=self.logs.append))
            self.assertTrue(hp.refresh(None, now=T0 + 21 * 3600, log=self.logs.append))
        self.assertEqual(w.hr_profile()["computed_unix"], T0 + 21 * 3600)

    def test_zones_command_reads_the_cache(self):
        self.cache(rest=50)
        out = io.StringIO()
        with redirect_stdout(out):
            w.main(["zones", "--db", "/nonexistent"])
        self.assertIn("resting HR 50 (derived) · max HR 190 (default)", out.getvalue())
        self.assertIn("max HR: none (too few)", out.getvalue())


class SpokeMode(State):
    def test_hub_only_commands_do_nothing(self):
        os.environ["WHOOP_PUSH_HOST"] = "hub"
        out = self.dir / "coach.json"
        for args in (["webhook"], ["json", "--out", str(out)], ["zones", "--refresh", "--stale-hours", "20"]):
            buf = io.StringIO()
            with redirect_stdout(buf), mock.patch.object(webhook, "run", side_effect=AssertionError), \
                    mock.patch.object(hp, "refresh", side_effect=AssertionError), \
                    mock.patch.object(coach, "write_snapshot", side_effect=AssertionError):
                w.main([*args, "--db", "/nonexistent"])
            self.assertEqual(buf.getvalue(), f"{args[0]}: {w.SPOKE_MSG}\n")
        self.assertEqual(list(self.dir.iterdir()), [])


class DryRun(State):
    """webhook --dry-run / --seed, and ids that move with the zone bounds. The sender fails the test if called."""

    def setUp(self):
        super().setUp()
        self.path = self.dir / webhook.STATE_FILE
        self.win = window(hr_trace((1200, 160), (900, 80), t0=T0))

    def state(self, seeded=(), sent=()):
        w.write_json(self.path, {"schema": webhook.STATE_SCHEMA, "seeded_unix": 0, "seeded": list(seeded),
                                 "sent": {i: 1 for i in sent}})

    def run_webhook(self, seed):
        def never(*a):
            self.fail("posted")
        a = SimpleNamespace(test=False, demo=False, dry_run=True, seed=seed)
        with mock.patch.object(webhook, "load_window", lambda a: self.win):
            return webhook.run(a, never, self.logs.append)

    def test_dry_run_lists_and_writes_nothing(self):
        self.state()
        before = self.path.read_text()
        self.assertEqual(self.run_webhook(seed=False), 0)
        self.assertEqual(self.logs, ["webhook: dry run: would post 1: 2026-11-11-1030"])
        self.assertEqual(self.path.read_text(), before)

    def test_seed_records_without_posting(self):
        self.state()
        self.run_webhook(seed=True)
        self.assertEqual(json.loads(self.path.read_text())["seeded"], ["2026-11-11-1030"])
        self.assertEqual(webhook.pending(self.win, webhook.load_state(self.path)), [])

    def test_first_run_dry_writes_only_with_seed(self):
        self.run_webhook(seed=False)
        self.assertFalse(self.path.exists())
        self.run_webhook(seed=True)
        self.assertEqual(webhook.load_state(self.path)["seeded"], ["2026-11-11-1030"])

    def test_moved_start_is_not_posted_again(self):
        for handled, n in (("2026-11-11-1027", 0), ("2026-11-11-1038", 0), ("2026-11-11-1015", 1), ("test-x", 1)):
            self.state(sent=[handled])
            self.assertEqual(len(webhook.pending(self.win, webhook.load_state(self.path))), n, handled)


if __name__ == "__main__":
    unittest.main()
