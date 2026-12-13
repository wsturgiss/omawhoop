"""Zone inputs derived from the wearer's own data: resting HR from nights' sleep, max HR from workout peaks.

  whoop-poc zones                          the zones in use, each value's source, and the cached profile
  whoop-poc zones --refresh                recompute the profile (slow: a 30-day report) and cache it
  whoop-poc zones --refresh --stale-hours N   only if the cached profile is older than N hours

The profile is cached in w.STATE_DIR / w.PROFILE_FILE (whoop-poc/hr-profile@1) and only read elsewhere:
w.zone_inputs() resolves each value as override > derived > default. Only the hub refreshes it (a spoke
skips, see w.spoke_mode()); whoop-sync.service runs the refresh after each sync.

Resting HR: for each night (coach.is_night) in the last REST_DAYS days, the lowest 5-minute HR while
asleep (NOOP SleepStager's restingHR; with the heuristic sleep detector, the lowest mean of 5 consecutive
asleep minutes). The derived value is the REST_PERCENTILE-th percentile of those nights, needing at least
REST_MIN_NIGHTS of them.

Max HR: for each workout (coach.detect_workouts, with the zones in use) in the last MAX_DAYS days, its
clean 5-s peak (workout_detail.clean_peak). The derived value is the highest peak within
MAX_CORROBORATE_BPM of the next-highest one, so one outlier workout is not taken as max. It needs at least
MAX_MIN_WORKOUTS peaks, and a result below MAX_MIN_PLAUSIBLE (no near-maximal effort recorded) is not used.
"""
from __future__ import annotations

import bisect
import statistics as st
import time
from datetime import datetime
from pathlib import Path

import coach
import whoop_poc as w
import workout_detail as wd

REST_DAYS = 30
REST_MIN_NIGHTS = 5
REST_PERCENTILE = 10
REST_PLAUSIBLE = (30, 100)       # nightly values outside this are dropped
REST_WINDOW_MIN = 5              # heuristic sleep: minutes in the rolling mean
MAX_DAYS = 90
MAX_MIN_WORKOUTS = 3
LOAD_DAYS = 7                    # stored_peaks: days of per-second HR in memory at once
LOAD_OVERLAP_S = 6 * 3600        # ... plus this much either side, longer than any workout
MAX_CORROBORATE_BPM = 8
MAX_MIN_PLAUSIBLE = 160          # a derived max below this is not used
MAX_PLAUSIBLE_PEAK = 220         # workout peaks above this are dropped as artefacts


def night_rest(s: w.SleepWindow) -> int | None:
    """The lowest 5-minute HR of one sleep session while asleep, or None without enough asleep minutes."""
    if s.resting_hr:
        return round(s.resting_hr)
    hrs = s.hrs
    if len(hrs) < REST_WINDOW_MIN:
        return None
    return round(min(st.mean(hrs[i:i + REST_WINDOW_MIN]) for i in range(len(hrs) - REST_WINDOW_MIN + 1)))


def rest_inputs(sleep: list[w.SleepWindow], since: int) -> list[dict]:
    """[{date, rest_hr}] for the nights ending after `since`, oldest first."""
    out = []
    for s in sorted(sleep, key=lambda s: s.end):
        v = night_rest(s) if s.end > since and coach.is_night(s) else None
        if v is not None and REST_PLAUSIBLE[0] <= v <= REST_PLAUSIBLE[1]:
            out.append({"date": coach.local_date(s.end - 1).isoformat(), "rest_hr": v})
    return out


def derive_rest(nights: list[dict]) -> dict:
    """{"value": bpm or None, "method", "nights": the inputs, "why" when value is None}."""
    doc = {"value": None, "nights": nights,
           "method": f"p{REST_PERCENTILE} of nightly lowest 5-min sleeping HR, last {REST_DAYS} days"}
    vals = [n["rest_hr"] for n in nights]
    if len(vals) < REST_MIN_NIGHTS:
        doc["why"] = f"needs {REST_MIN_NIGHTS} nights, has {len(vals)}"
        return doc
    doc["value"] = round(st.quantiles(vals, n=100, method="inclusive")[REST_PERCENTILE - 1])
    return doc


def max_inputs(samples: list[w.Sample], mins: list[w.Minute]) -> list[dict]:
    """[{peak_hr_5s, peak_unix, local, workout_id, start_unix}] per detected workout with a clean peak, oldest first."""
    worn = [s for s in samples if s.hr > 0]     # oldest first, as load_samples returns them
    ts = [s.unix for s in worn]
    out = []
    for x in coach.detect_workouts([m for m in mins if m.hr]):
        i, j = bisect.bisect_left(ts, x["start_unix"]), bisect.bisect_left(ts, x["end_unix"])
        p = wd.clean_peak({s.unix: s.hr for s in worn[i:j]})
        if p and p[0] <= MAX_PLAUSIBLE_PEAK:
            out.append({"peak_hr_5s": p[0], "peak_unix": p[1],
                        "local": datetime.fromtimestamp(p[1], coach.TZ).strftime("%m-%d %H:%M:%S"),
                        "workout_id": x["id"], "start_unix": x["start_unix"]})
    return out


def derive_max(peaks: list[dict]) -> dict:
    """{"value": bpm or None, "method", "peaks": the inputs, "why" when value is None}."""
    doc = {"value": None, "peaks": peaks,
           "method": f"highest workout clean 5-s peak within {MAX_CORROBORATE_BPM} bpm of the next, last {MAX_DAYS} days"}
    vals = sorted((p["peak_hr_5s"] for p in peaks), reverse=True)
    if len(vals) < MAX_MIN_WORKOUTS:
        doc["why"] = f"needs {MAX_MIN_WORKOUTS} workout peaks, has {len(vals)}"
        return doc
    top = next((a for a, b in zip(vals, vals[1:]) if a - b <= MAX_CORROBORATE_BPM), None)
    if top is None:
        doc["why"] = f"no peak within {MAX_CORROBORATE_BPM} bpm of another"
    elif top < MAX_MIN_PLAUSIBLE:
        doc["why"] = f"top corroborated peak {top} is below {MAX_MIN_PLAUSIBLE}: no near-maximal effort recorded"
    else:
        doc["value"] = top
    return doc


def stored_peaks(db: Path, since: int, until: int, address: str | None = None) -> list[dict]:
    """max_inputs over [since, until], loaded LOAD_DAYS at a time to bound memory. Each load runs
    LOAD_OVERLAP_S past its span on both sides, and a workout belongs to the span its start is in, so a
    workout that crosses a boundary is counted once, whole."""
    out = []
    for a in range(since, until, LOAD_DAYS * 86400):
        b = min(a + LOAD_DAYS * 86400, until)
        lead = 0 if a == since else LOAD_OVERLAP_S
        samples, _ = w.load_samples(db, a - lead, b + LOAD_OVERLAP_S, address)
        for p in max_inputs(samples, w.per_minute(samples)):
            if a <= p.pop("start_unix") < b:
                out.append(p)
    return out


def compute(db: Path, address: str | None = None, now: int | None = None, heuristic: bool = False) -> dict:
    """The whoop-poc/hr-profile@1 document from whoop.db (read-only)."""
    now = now or int(time.time())
    r = w.build_report_slim(db, REST_DAYS * 24, address, now=now, heuristic=heuristic)
    peaks = stored_peaks(db, now - MAX_DAYS * 86400, now, address)
    return {"schema": w.PROFILE_SCHEMA, "computed_unix": now, "sleep_source": r.meta["sleep_source"],
            "rest_hr": derive_rest(rest_inputs(r.sleep, r.since)),
            "max_hr": derive_max(peaks)}


def refresh(db: Path, address: str | None = None, stale_hours: float | None = None, heuristic: bool = False,
            now: int | None = None, log=print) -> bool:
    """Recompute and write the profile, then re-resolve w.REST_HR / w.MAX_HR. With stale_hours, skip
    while the cached profile is younger than that. True if it was recomputed."""
    now = now or int(time.time())
    old = w.hr_profile()
    if stale_hours is not None and old and now - old.get("computed_unix", 0) < stale_hours * 3600:
        log(f"zones: profile is {(now - old['computed_unix']) / 3600:.1f} h old (< {stale_hours:g} h); not refreshed")
        return False
    doc = compute(db, address, now, heuristic)
    w.write_json(w.STATE_DIR / w.PROFILE_FILE, doc)
    w.refresh_zones()
    rest, mx = doc["rest_hr"], doc["max_hr"]
    log(f"zones: refreshed: rest {rest['value'] or 'not derived'} from {len(rest['nights'])} nights, "
        f"max {mx['value'] or 'not derived'} from {len(mx['peaks'])} workout peaks")
    return True


def zone_lines() -> list[str]:
    """`whoop-poc zones`: the values in use with their sources, the bpm ranges, and the cached profile."""
    z = w.refresh_zones()
    out = [f"resting HR {z['rest_hr']} ({z['rest_hr_source']}) · max HR {z['max_hr']} ({z['max_hr_source']})",
           " · ".join(f"{x[0]} {w.zone_range(x)}" for x in w.ZONES[::-1])]
    prof = z["profile"]
    if prof is None:
        return out + ["no derived profile yet: run `whoop-poc zones --refresh`"]
    out.append(f"derived profile computed {w.stamp(prof['computed_unix'])}:")
    for name, key, items in (("resting HR", "rest_hr", "nights"), ("max HR", "max_hr", "peaks")):
        d = prof[key]
        out.append(f"  {name}: {d['value'] or 'none (' + d['why'] + ')'} from {len(d[items])} {items} ({d['method']})")
    return out
