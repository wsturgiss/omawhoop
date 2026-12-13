"""contrib/whoop-sync push / ingest: a spoke's store merged into a hub's store. Two synthetic stores in
temp dirs; WHOOP_PUSH_CMD runs the hub's `ingest` locally, so nothing leaves the host."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WRAPPER = Path(__file__).resolve().parent / "contrib" / "whoop-sync"

# NOOP's store schema (tools/linux-capture/whoop_sync.py SCHEMA)
SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY, address TEXT NOT NULL UNIQUE, name TEXT, subject TEXT,
    model TEXT, created_ms INTEGER);
CREATE TABLE IF NOT EXISTS frames (
    id INTEGER PRIMARY KEY, device_id INTEGER NOT NULL, recv_ms INTEGER NOT NULL, char TEXT,
    inner_type INTEGER, unix INTEGER, hr INTEGER, hex TEXT NOT NULL, UNIQUE(device_id, hex));
CREATE INDEX IF NOT EXISTS idx_frames_dev_unix ON frames(device_id, unix);
CREATE INDEX IF NOT EXISTS idx_frames_dev_type ON frames(device_id, inner_type);
CREATE TABLE IF NOT EXISTS sync_state (device_id INTEGER NOT NULL, k TEXT, v TEXT, PRIMARY KEY(device_id,k));
CREATE TABLE IF NOT EXISTS labels (
    id INTEGER PRIMARY KEY, device_id INTEGER NOT NULL, start_unix INTEGER NOT NULL,
    end_unix INTEGER NOT NULL, activity TEXT NOT NULL, note TEXT, created_ms INTEGER NOT NULL);
"""

# Stands in for NOOP's whoop_sync.py: records each `decode` call instead of decoding.
STUB = """import sys
with open("decode.log", "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
"""

STRAP = "AA:BB:CC:DD:EE:01"
T0 = 1_763_800_000


class Machine:
    """One host: its own capture dir (store + stub whoop_sync.py), config, state and runtime dirs."""

    def __init__(self, root, name):
        self.root = Path(root) / name
        self.capture = self.root / "capture"
        (self.capture / ".venv" / "bin").mkdir(parents=True)
        (self.capture / ".venv" / "bin" / "python").symlink_to(sys.executable)
        (self.capture / "whoop_sync.py").write_text(STUB)
        for d in ("config", "state", "runtime", "tmp"):
            (self.root / d).mkdir()
        self.db = self.capture / "whoop.db"
        con = sqlite3.connect(self.db)
        con.executescript(SCHEMA)
        con.execute("PRAGMA journal_mode=WAL")
        con.close()

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("WHOOP_")}
        env.update(XDG_CONFIG_HOME=str(self.root / "config"), XDG_STATE_HOME=str(self.root / "state"),
                   XDG_RUNTIME_DIR=str(self.root / "runtime"), TMPDIR=str(self.root / "tmp"),
                   WHOOP_CAPTURE_DIR=str(self.capture), WHOOP_DB="whoop.db")
        env.update(extra)
        return env

    def sql(self, q, args=()):
        con = sqlite3.connect(self.db)
        try:
            rows = con.execute(q, args).fetchall()
            con.commit()
            return rows
        finally:
            con.close()

    def add_device(self, address, did=None):
        self.sql("INSERT INTO devices (id, address, name, subject, model, created_ms) VALUES (?, ?, 'WHOOP', 'me', 'whoop4', 0)",
                 (did, address))
        return self.sql("SELECT id FROM devices WHERE address = ?", (address,))[0][0]

    def add_frames(self, did, hexes):
        for h in hexes:
            self.sql("INSERT INTO frames (device_id, recv_ms, char, inner_type, unix, hr, hex) VALUES (?, 0, 'data', 47, ?, 60, ?)",
                     (did, T0 + int(h, 16), h))

    def frames(self):
        return self.sql("SELECT d.address, f.hex FROM frames f JOIN devices d ON d.id = f.device_id ORDER BY f.hex")

    def decode_calls(self):
        log = self.capture / "decode.log"
        return log.read_text().splitlines() if log.exists() else []

    def watermark(self):
        p = self.root / "state" / "whoop-poc" / "push.json"
        return json.loads(p.read_text()) if p.exists() else None


class PushTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.spoke = Machine(self.tmp.name, "spoke")
        self.hub = Machine(self.tmp.name, "hub")
        # Plays ssh: drops the remote program name and runs the wrapper as the hub.
        self.remote = Path(self.tmp.name) / "to-hub"
        hub_env = " ".join(f"{k}={v}" for k, v in self.hub.env().items()
                           if k.startswith(("XDG_", "TMPDIR", "WHOOP_")))
        self.remote.write_text(f'#!/bin/sh\nshift\nexec env -u WHOOP_PUSH_HOST {hub_env} {WRAPPER} "$@"\n')
        self.remote.chmod(0o755)
        # The hub already has this strap (as device 7) and one frame the spoke also drained.
        self.hub_did = self.hub.add_device(STRAP, did=7)
        self.hub.add_frames(self.hub_did, ["0001"])
        self.spoke_did = self.spoke.add_device(STRAP, did=1)
        self.spoke.add_frames(self.spoke_did, ["0001", "0002", "0003"])

    def tearDown(self):
        self.tmp.cleanup()

    def push(self, cmd=None, **extra):
        env = self.spoke.env(WHOOP_PUSH_HOST="hub.invalid", WHOOP_PUSH_CMD=cmd or str(self.remote), **extra)
        return subprocess.run([str(WRAPPER), "push"], env=env, capture_output=True, text=True, timeout=60)

    def test_new_rows_land_once_mapped_by_address(self):
        r = self.push()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ingested 3 frames (2 new), 0 labels", r.stdout)
        self.assertEqual(self.hub.frames(), [(STRAP, "0001"), (STRAP, "0002"), (STRAP, "0003")])
        # Spoke device id 1 became the hub's device 7; no new device row.
        self.assertEqual(self.hub.sql("SELECT id, address FROM devices"), [(7, STRAP)])
        self.assertEqual(self.hub.decode_calls(), [f"decode --db whoop.db --address {STRAP}"])
        wm = self.spoke.watermark()
        self.assertEqual((wm["frame_id"], wm["label_id"]), (3, 0))

    def test_second_push_sends_nothing(self):
        self.assertEqual(self.push().returncode, 0)
        before = (self.hub.frames(), self.spoke.watermark()["frame_id"], len(self.hub.decode_calls()))
        r = self.push()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("ingested", r.stdout)
        self.assertIn("sent 0 frames", r.stdout)
        self.assertEqual((self.hub.frames(), self.spoke.watermark()["frame_id"], len(self.hub.decode_calls())), before)

    def test_only_rows_after_watermark_are_sent(self):
        self.push()
        self.spoke.add_frames(self.spoke_did, ["0004"])
        r = self.push()
        self.assertIn("ingested 1 frames (1 new), 0 labels", r.stdout)
        self.assertEqual(len(self.hub.frames()), 4)
        self.assertEqual(self.spoke.watermark()["frame_id"], 4)

    def test_duplicate_hex_ignored(self):
        self.hub.add_frames(self.hub_did, ["0002", "0003"])   # e.g. a hand back-fill already copied them
        r = self.push()
        self.assertIn("ingested 3 frames (0 new)", r.stdout)
        self.assertEqual(len(self.hub.frames()), 3)

    def test_failing_push_keeps_watermark_and_exits_0(self):
        r = self.push(cmd="false")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("stay queued", r.stdout)
        self.assertIsNone(self.spoke.watermark())
        self.assertEqual(len(self.hub.frames()), 1)
        self.push()   # the next run flushes the backlog
        self.assertEqual(len(self.hub.frames()), 3)
        self.assertEqual(len(self.spoke.frames()), 3)   # local data is never deleted

    def test_failing_push_after_success_keeps_old_watermark(self):
        self.push()
        self.spoke.add_frames(self.spoke_did, ["0005"])
        self.push(cmd="false")
        self.assertEqual(self.spoke.watermark()["frame_id"], 3)

    def test_new_device_is_added_on_hub(self):
        other = self.spoke.add_device("AA:BB:CC:DD:EE:02", did=2)
        self.hub.add_device("AA:BB:CC:DD:EE:03", did=2)   # same id, different strap
        self.spoke.add_frames(other, ["0001"])           # same hex as STRAP's: dedup is per device
        self.assertEqual(self.push().returncode, 0)
        addr2 = self.hub.sql("SELECT id FROM devices WHERE address = 'AA:BB:CC:DD:EE:02'")
        self.assertEqual(len(addr2), 1)
        self.assertNotIn(addr2[0][0], (2, 7))
        self.assertIn(("AA:BB:CC:DD:EE:02", "0001"), self.hub.frames())
        self.assertEqual(self.hub.sql("SELECT count(*) FROM frames WHERE device_id = 2"), [(0,)])
        self.assertEqual(len(self.hub.decode_calls()), 2)

    def test_labels_inserted_once(self):
        self.spoke.sql("INSERT INTO labels (device_id, start_unix, end_unix, activity, note, created_ms) "
                       "VALUES (1, 10, 20, 'run', NULL, 0), (1, 30, 40, 'awake', NULL, 0)")
        self.hub.sql("INSERT INTO labels (device_id, start_unix, end_unix, activity, note, created_ms) "
                     "VALUES (7, 10, 20, 'run', 'by hand', 0)")
        r = self.push()
        self.assertIn("1 labels", r.stdout)
        self.assertEqual(self.hub.sql("SELECT device_id, start_unix, activity FROM labels ORDER BY start_unix"),
                         [(7, 10, "run"), (7, 30, "awake")])
        self.assertEqual(self.spoke.watermark()["label_id"], 2)

    def test_batches_loop_until_caught_up(self):
        self.spoke.add_frames(self.spoke_did, ["0004", "0005"])
        r = self.push(WHOOP_PUSH_BATCH="2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.count("ingested"), 3)
        self.assertEqual(len(self.hub.frames()), 5)
        self.assertEqual(self.spoke.watermark()["frame_id"], 5)

    def test_push_without_host_is_noop(self):
        env = self.spoke.env(WHOOP_PUSH_CMD=str(self.remote))
        r = subprocess.run([str(WRAPPER), "push"], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertIsNone(self.spoke.watermark())
        self.assertEqual(len(self.hub.frames()), 1)

    def test_ingest_from_file(self):
        batch = Path(self.tmp.name) / "batch.db"
        subprocess.run([sys.executable, str(WRAPPER.parent / "whoop_push.py"), "export", "--db", str(self.spoke.db),
                        "--out", str(batch)], check=True, capture_output=True)
        r = subprocess.run([str(WRAPPER), "ingest", "batch.db"], env=self.hub.env(), cwd=self.tmp.name,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ingested 3 frames (2 new), 0 labels", r.stdout)
        self.assertTrue(batch.exists())


if __name__ == "__main__":
    unittest.main()
