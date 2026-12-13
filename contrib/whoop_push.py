#!/usr/bin/env python3
"""Move NOOP store rows from a spoke's whoop.db into the hub's whoop.db (`whoop-sync push` / `ingest`).

A batch is a small SQLite file with three tables copied from the spoke's store: `frames` and `labels`
(rows with id above the spoke's push watermark) and all of `devices`. The wrapper sends it to the hub.

  whoop_push.py export --db STORE --out BATCH --after-frame N --after-label M --limit L
      Read-only on STORE. Prints "<frames> <labels> <max frame id> <max label id>"
      (max ids fall back to N and M when the batch has none).
  whoop_push.py ingest --db STORE --batch BATCH
      One transaction: map devices by address (insert new ones), INSERT OR IGNORE frames on
      UNIQUE(device_id, hex) in batch id order, insert labels not already present (same device,
      start_unix, end_unix, activity). Prints "ingested N frames (M new), L labels".
  whoop_push.py addresses --batch BATCH
      Prints the address of each device that has frames in the batch, one per line.

Stdlib only; runs with NOOP linux-capture's venv python, like whoop_battery.py.
"""
import argparse
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote


def uri(path, mode):
    return "file:" + quote(str(Path(path).resolve())) + "?mode=" + mode


def ro_uri(path):
    return uri(path, "ro")


def export(db, out, after_frame, after_label, limit):
    out = Path(out)
    out.unlink(missing_ok=True)
    con = sqlite3.connect(uri(out, "rwc"), uri=True, isolation_level=None)
    try:
        con.execute("ATTACH ? AS src", (ro_uri(db),))
        con.execute("BEGIN")
        con.execute("CREATE TABLE devices AS SELECT * FROM src.devices")
        con.execute("CREATE TABLE frames AS SELECT * FROM src.frames WHERE id > ? ORDER BY id LIMIT ?",
                    (after_frame, limit))
        con.execute("CREATE TABLE labels AS SELECT * FROM src.labels WHERE id > ? ORDER BY id", (after_label,))
        con.execute("COMMIT")
        nf, mf = con.execute("SELECT count(*), max(id) FROM frames").fetchone()
        nl, ml = con.execute("SELECT count(*), max(id) FROM labels").fetchone()
        con.execute("DETACH src")
    finally:
        con.close()
    print(nf, nl, mf if mf is not None else after_frame, ml if ml is not None else after_label)


def ingest(db, batch):
    con = sqlite3.connect(uri(db, "rw"), uri=True, isolation_level=None, timeout=60)
    try:
        con.execute("ATTACH ? AS b", (ro_uri(batch),))
        con.execute("BEGIN IMMEDIATE")
        con.execute("CREATE TEMP TABLE device_map (src_id INTEGER PRIMARY KEY, dst_id INTEGER NOT NULL)")
        for src_id, address, name, subject, model, created_ms in con.execute(
                "SELECT id, address, name, subject, model, created_ms FROM b.devices").fetchall():
            con.execute("INSERT OR IGNORE INTO devices (address, name, subject, model, created_ms) "
                        "VALUES (?, ?, ?, ?, ?)", (address, name, subject, model, created_ms))
            (dst_id,) = con.execute("SELECT id FROM devices WHERE address = ?", (address,)).fetchone()
            con.execute("INSERT INTO device_map VALUES (?, ?)", (src_id, dst_id))
        (total,) = con.execute("SELECT count(*) FROM b.frames").fetchone()
        unmapped = con.execute("SELECT count(*) FROM b.frames WHERE device_id NOT IN "
                               "(SELECT src_id FROM device_map)").fetchone()[0]
        if unmapped:
            raise SystemExit(f"whoop_push: {unmapped} batch frames reference a device missing from the batch")
        before = con.total_changes
        con.execute("""
            INSERT OR IGNORE INTO frames (device_id, recv_ms, char, inner_type, unix, hr, hex)
            SELECT m.dst_id, f.recv_ms, f.char, f.inner_type, f.unix, f.hr, f.hex
            FROM b.frames f JOIN device_map m ON m.src_id = f.device_id ORDER BY f.id""")
        new = con.total_changes - before
        before = con.total_changes
        con.execute("""
            INSERT INTO labels (device_id, start_unix, end_unix, activity, note, created_ms)
            SELECT m.dst_id, l.start_unix, l.end_unix, l.activity, l.note, l.created_ms
            FROM b.labels l JOIN device_map m ON m.src_id = l.device_id
            WHERE NOT EXISTS (SELECT 1 FROM labels x WHERE x.device_id = m.dst_id
                              AND x.start_unix = l.start_unix AND x.end_unix = l.end_unix
                              AND x.activity = l.activity)
            ORDER BY l.id""")
        labels = con.total_changes - before
        con.execute("COMMIT")
        con.execute("DETACH b")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    print(f"ingested {total} frames ({new} new), {labels} labels")


def addresses(batch):
    con = sqlite3.connect(ro_uri(batch), uri=True)
    try:
        for (address,) in con.execute("SELECT address FROM devices WHERE id IN "
                                      "(SELECT DISTINCT device_id FROM frames) ORDER BY id"):
            print(address)
    finally:
        con.close()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--db", required=True)
    e.add_argument("--out", required=True)
    e.add_argument("--after-frame", type=int, default=0)
    e.add_argument("--after-label", type=int, default=0)
    e.add_argument("--limit", type=int, default=200_000)
    i = sub.add_parser("ingest")
    i.add_argument("--db", required=True)
    i.add_argument("--batch", required=True)
    a = sub.add_parser("addresses")
    a.add_argument("--batch", required=True)
    args = p.parse_args()
    if args.cmd == "export":
        export(args.db, args.out, args.after_frame, args.after_label, args.limit)
    elif args.cmd == "ingest":
        ingest(args.db, args.batch)
    else:
        addresses(args.batch)


if __name__ == "__main__":
    sys.exit(main())
