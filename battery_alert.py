"""Low strap battery desktop notification, after each sync.

  whoop-poc battery-alert            notify once when battery.json drops to the low or critical threshold
                                     (whoop-sync.service runs this after every sync attempt)
  whoop-poc battery-alert --dry-run  print the decision; notify nothing, write nothing
  whoop-poc battery-alert --test     send one sample notification; the state file is not touched

The reading is the battery.json that whoop-sync writes before each drain (w.last_battery); this adds no
BLE traffic. A missing, invalid or stale reading (older than MAX_AGE_S) never notifies and leaves the
state alone.

Config, from ~/.config/whoop-poc/env (or the environment):
  WHOOP_BATTERY_LOW_PCT       low threshold, percent (default 20). 0 or off = no notifications at all.
  WHOOP_BATTERY_CRITICAL_PCT  critical threshold, percent (default 10), sent with critical urgency.
                              0 or off = low only.

The state file (STATE_FILE in w.STATE_DIR) holds the level last notified: ok, low or critical. A
notification goes out only when the reading reaches a level above the stored one. The level steps back
down only once the reading is more than HYSTERESIS_PCT above that level's threshold, so a reading that
hovers around a threshold notifies once. The level is stored only after notify-send exits 0, so a failed
notification is retried on the next run.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import whoop_poc as w

STATE_SCHEMA = "whoop-poc/battery-alert@1"
STATE_FILE = "battery-alert.json"
DEFAULT_LOW_PCT = 20.0
DEFAULT_CRITICAL_PCT = 10.0
HYSTERESIS_PCT = 5.0
MAX_AGE_S = 2 * 3600        # a reading older than this is stale: the timer re-reads every ~15 min
LEVELS = ("ok", "low", "critical")
APP_NAME = "WHOOP"


def threshold(name: str, default: float, log=print) -> float | None:
    """Percent from env var `name`, default when unset, None when 0/off (disabled) or invalid."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    if raw.lower() in ("off", "no", "false", "none"):
        return None
    try:
        v = float(raw)
    except ValueError:
        log(f"battery-alert: ignoring invalid {name}='{raw}'; using {default:g}")
        return default
    if not 0 <= v <= 100:
        log(f"battery-alert: ignoring out-of-range {name}='{raw}'; using {default:g}")
        return default
    return v if v > 0 else None


def thresholds(log=print) -> tuple[float | None, float | None]:
    """(low, critical). low None = alerts off. A critical at or above low is dropped."""
    low = threshold("WHOOP_BATTERY_LOW_PCT", DEFAULT_LOW_PCT, log)
    crit = threshold("WHOOP_BATTERY_CRITICAL_PCT", DEFAULT_CRITICAL_PCT, log)
    if low is None:
        return None, None
    if crit is not None and crit >= low:
        log(f"battery-alert: WHOOP_BATTERY_CRITICAL_PCT {crit:g} is not below the low threshold {low:g}; low only")
        crit = None
    return low, crit


def reading_pct(b: dict | None, now: int) -> float | None:
    """Battery percent from a w.last_battery() document, or None when missing, stale or not a number."""
    if not b or now - b["unix"] > MAX_AGE_S or b["unix"] > now + 300:
        return None
    v = b.get("pct_exact", b.get("pct"))
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 100:
        return None
    return float(v)


def level_for(pct: float, low: float, crit: float | None) -> str:
    if crit is not None and pct <= crit:
        return "critical"
    return "low" if pct <= low else "ok"


def step_down(level: str, pct: float, low: float, crit: float | None) -> str:
    """The stored level after a reading, before escalation: lower it while pct is more than
    HYSTERESIS_PCT above the current level's threshold."""
    if level == "critical" and (crit is None or pct > crit + HYSTERESIS_PCT):
        level = "low"
    if level == "low" and pct > low + HYSTERESIS_PCT:
        level = "ok"
    return level


def decide(stored: str, pct: float, low: float, crit: float | None) -> tuple[str, str | None]:
    """(new stored level, level to notify or None) for one reading."""
    level = step_down(stored if stored in LEVELS else "ok", pct, low, crit)
    target = level_for(pct, low, crit)
    if LEVELS.index(target) > LEVELS.index(level):
        return target, target
    return level, None


def message(level: str, pct: float) -> tuple[str, str, str]:
    """(urgency, summary, body) for notify-send."""
    p = f"{pct:.0f}%"
    if level == "critical":
        return "critical", f"WHOOP strap battery critical: {p}", "Charge the strap now, or it will stop recording."
    return "normal", f"WHOOP strap battery low: {p}", "Charge the strap soon."


def notify_send(urgency: str, summary: str, body: str) -> bool:
    """Send one freedesktop notification with notify-send. True when it exited 0."""
    exe = shutil.which("notify-send")
    if not exe:
        return False
    icon = "battery-caution" if urgency == "critical" else "battery-low"
    try:
        r = subprocess.run([exe, "--app-name", APP_NAME, "--urgency", urgency, "--icon", icon, summary, body],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def state_path() -> Path:
    return w.STATE_DIR / STATE_FILE


def load_level(path: Path) -> str:
    import json
    try:
        d = json.loads(path.read_text())
        return d["level"] if d.get("level") in LEVELS else "ok"
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return "ok"


def check(path: Path, now: int | None = None, send=notify_send, log=print, dry_run: bool = False) -> int:
    """One pass over the latest battery.json. Returns 1 if a notification failed to send, else 0."""
    now = int(time.time()) if now is None else now
    low, crit = thresholds(log)
    if low is None:
        if dry_run:
            log("battery-alert: off (WHOOP_BATTERY_LOW_PCT is 0 or off)")
        return 0
    pct = reading_pct(w.last_battery(), now)
    if pct is None:
        if dry_run:
            log("battery-alert: no fresh battery reading; nothing to do")
        return 0
    stored = load_level(path)
    level, notify = decide(stored, pct, low, crit)
    if dry_run:
        log(f"battery-alert: dry run: battery {pct:g}%, level {stored} -> {level}, "
            f"would notify: {notify or 'no'}")
        return 0
    code = 0
    if notify:
        urgency, summary, body = message(notify, pct)
        if send(urgency, summary, body):
            log(f"battery-alert: notified {notify} at {pct:g}%")
        else:
            log(f"battery-alert: notify-send failed for {notify} at {pct:g}%; retrying next run")
            level, code = step_down(stored, pct, low, crit), 1
    if level != stored or not path.exists():
        w.write_json(path, {"schema": STATE_SCHEMA, "level": level, "pct": pct, "updated_unix": now})
    return code


def run(a, send=notify_send, log=print) -> int:
    """`whoop-poc battery-alert [--test | --dry-run]` → exit code."""
    if getattr(a, "test", False):
        ok = send(*message("low", DEFAULT_LOW_PCT))
        log(f"battery-alert: test notification {'sent' if ok else 'failed (is notify-send installed?)'}")
        return 0 if ok else 1
    return check(state_path(), send=send, log=log, dry_run=getattr(a, "dry_run", False))
