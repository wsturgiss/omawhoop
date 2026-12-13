// Tests for the bar widget's Model.js. Run: node contrib/omarchy/test_model.mjs
// Model.js is a QML `.pragma library` script; the pragma line is dropped and
// the rest evaluated as plain JavaScript.
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { dirname, join } from "node:path"
import vm from "node:vm"
import assert from "node:assert/strict"

const here = dirname(fileURLToPath(import.meta.url))
const src = readFileSync(join(here, "wsturgiss.whoop", "Model.js"), "utf8").replace(/^\.pragma library\s*$/m, "")
const M = {}
vm.runInNewContext(src, M)

const status = (over = {}) => ({
  schema: "whoop-poc/status@1", now_unix: 1000, demo: false,
  data: { newest_unix: 900, age_min: 3 },
  battery: { pct: 68, unix: 900 },
  sync: { running: false, progress: null, last: { outcome: "complete", finished_unix: 800, age_min: 12 } },
  live: null,
  ...over,
})

const summary = {
  schema: "whoop-poc/snapshot@3", cursor_unix: 900,
  latest_hr: { unix: 900, bpm: 63 },
  zones: { max_hr: 190, Z1: 125, Z2: 138, Z3: 151, Z4: 164, Z5: 177, max_hr_source: "default", observed_peak: { peak_hr_5s: 186 } },
  days: [
    { date: "a", sleep: { asleep_min: 400, local: "23:00-06:00", eff_pct: 95, resting_hr: 60, stage_min: { deep: 10, rem: 20, light: 360, wake: 10 } } },
    { date: "b", no_data: true },
  ],
  workouts: { cols: ["start_unix", "local", "duration_min", "avg_hr", "max_hr", "zone_min"], rows: [[1, "11-11 10:30-10:52", 20, 157, 172, { Z1: 2, Z3: 14 }]] },
}

// whoop-poc/hr-since-wake@1: woke at 6000, now 6000 + 3600, 5-minute points.
const WAKE = 6000
const sinceWake = (over = {}) => ({
  schema: "whoop-poc/hr-since-wake@1", now_unix: WAKE + 3600, tz: "America/New_York",
  wake: { unix: WAKE, source: "sleep", sleep: { start_unix: 0, end_unix: WAKE, night: true } },
  window: { since_unix: WAKE, until_unix: WAKE + 3600 }, newest_unix: WAKE + 3000,
  hr: { latest: { unix: WAKE + 3000, bpm: 71 }, stats: { min: 58.4, avg: 80, max: 181.2, worn_min: 50 }, step_s: 300,
        points: [[WAKE - 300 + 60, 60], [WAKE + 300, 130], [WAKE + 900, 180], [WAKE + 3300, 70]] },
  zones: summary.zones,
  ...over,
})

const tests = {
  fmtMinutes() {
    assert.equal(M.fmtMinutes(432), "7h12m")
    assert.equal(M.fmtMinutes(61), "1h01m")
    assert.equal(M.fmtMinutes(45), "45m")
    assert.equal(M.fmtMinutes(null), "")
  },
  fmtAge() {
    assert.equal(M.fmtAge(0), "now")
    assert.equal(M.fmtAge(112), "1h52m")
    assert.equal(M.fmtAge(3 * 1440 + 5), "3d")
  },
  barOffline() {
    const b = M.barState(false, status(), summary, 60, true)
    assert.equal(b.state, "offline")
    assert.equal(b.text, "--")
  },
  barOk() {
    const b = M.barState(true, status(), summary, 60, true)
    assert.equal(b.state, "ok")
    assert.equal(b.text, "63 · 6h40m")
    assert.equal(M.barState(true, status(), summary, 60, false).text, "63")
  },
  barStale() {
    assert.equal(M.barState(true, status({ data: { newest_unix: 900, age_min: 120 } }), summary, 60, true).state, "stale")
    assert.equal(M.barState(true, status({ data: { newest_unix: null, age_min: null } }), summary, 60, true).state, "stale")
  },
  barSyncing() {
    const s = status({ sync: { running: true, progress: { phase: "draining", pct: 40, eta: "2m" }, last: null } })
    const b = M.barState(true, s, summary, 60, true)
    assert.equal(b.state, "syncing")
    assert.equal(b.text, "63 · 6h40m 40%")
    assert.equal(M.syncLine(s), "Syncing draining 40% eta 2m")
  },
  barLive() {
    const s = status({ live: { state: "live", bpm: 88.4, until_unix: 2000 } })
    const b = M.barState(true, s, summary, 60, true)
    assert.equal(b.state, "live")
    assert.equal(b.text, "88")
    assert.equal(M.barState(true, status({ live: { state: "connecting" } }), summary, 60, true).text, "connecting")
    assert.match(M.liveLine(s), /^Live live · 88 bpm · until \d\d:\d\d$/)
  },
  barNoSummary() {
    assert.equal(M.barState(true, status(), null, 60, true).text, "--")
  },
  detailRows() {
    const rows = M.detailRows(status(), summary)
    const by = Object.fromEntries(rows.filter(r => r.label).map(r => [r.label, r.value]))
    assert.equal(by["Last sleep"], "6h40m  23:00-06:00  95%")
    assert.equal(by["Last workout"], "11-11 10:30-10:52  20m")
    assert.equal(by["Max HR"], "max 190 (default) · peak 186")
    assert.equal(by["Zones Z1–Z5"], "125/138/151/164/177")
    assert.equal(by["Strap battery"], "68%")
    assert.equal(by["Data age"], "3m")
    assert.ok(rows.some(r => r.value === "avg 157 · max 172"))
    assert.ok(rows.some(r => r.value === "RHR 60"))
    const bars = rows.filter(r => r.bar)
    assert.equal(bars.length, 2)
    assert.deepEqual([...bars[0].bar.map(b => b.key)], ["deep", "rem", "light", "wake"])
    assert.deepEqual([...bars[1].bar.map(b => b.text)], ["Z1 125–137 · 2m", "Z3 151–163 · 14m"])
  },
  zoneBar() {
    const zb = M.zoneBar({ Z0: 0, Z1: 2, Z2: 2, Z3: 14, Z4: 4, Z5: 2 }, summary.zones)
    assert.deepEqual([...zb.map(b => b.key)], ["Z1", "Z2", "Z3", "Z4", "Z5"])
    assert.equal(zb[3].text, "Z4 164–176 · 4m")
    assert.equal(zb[4].text, "Z5 177+ · 2m")
    assert.equal(zb[4].urgent, true)
    assert.ok(Math.abs(zb.reduce((a, b) => a + b.frac, 0) - 1) < 1e-9)
    assert.equal(zb[2].frac, 14 / 24)
    assert.equal(M.zoneBar({ Z0: 5 }, null)[0].text, "Z0 · 5m")
    assert.equal(M.zoneRange(summary.zones, 0), "Z0 <125")
    assert.equal(M.zoneBar({}, summary.zones), null)
    assert.equal(M.zoneBar(null, summary.zones), null)
    assert.equal(M.zoneBar({ Z3: "x" }, summary.zones), null)
  },
  sleepBar() {
    const sb = M.sleepBar({ wake: 0, rem: 49, light: 378, deep: 0 })
    assert.deepEqual([...sb.map(b => b.text)], ["Deep 0m", "REM 49m", "Light 6h18m", "Awake 0m"])
    assert.equal(sb[0].frac, 0)
    assert.equal(sb[2].frac, 378 / 427)
    assert.equal(M.sleepBar({ deep: 0, rem: 0, light: 0, wake: 0 }), null)
    assert.equal(M.sleepBar(undefined), null)
  },
  detailRowsEmpty() {
    const rows = M.detailRows(null, null)
    assert.ok(rows.every(r => typeof r.value === "string"))
  },
  untrustedStringsAreBounded() {
    const long = "<img src=x>".repeat(50)
    const s = status({ sync: { running: false, last: { outcome: long, age_min: 1 } } })
    assert.ok(M.syncLine(s).length < 120)
  },
  pollInterval() {
    assert.equal(M.pollInterval(true, status(), 15), 15000)
    assert.equal(M.pollInterval(true, status({ live: { state: "live" } }), 15), 2000)
    assert.equal(M.pollInterval(true, status({ sync: { running: true } }), 15), 5000)
    assert.equal(M.pollInterval(false, status({ live: { state: "live" } }), 15), 15000)
    assert.equal(M.pollInterval(true, status(), 1), 5000)
  },
  summaryDue() {
    assert.equal(M.summaryDue(status(), null, 0, 0, 900), true)
    assert.equal(M.summaryDue(status(), summary, 0, 1000, 900), false)
    assert.equal(M.summaryDue(status({ data: { newest_unix: 950, age_min: 1 } }), summary, 0, 1000, 900), true)
    assert.equal(M.summaryDue(status(), summary, 0, 901000, 900), true)
  },
  zoneOf() {
    assert.equal(M.zoneOf(124, summary.zones), 0)
    assert.equal(M.zoneOf(125, summary.zones), 1)
    assert.equal(M.zoneOf(163.9, summary.zones), 3)
    assert.equal(M.zoneOf(177, summary.zones), 5)
    assert.equal(M.zoneOf(150, null), null)
    assert.equal(M.zoneOf(150, {}), null)
    assert.equal(M.zoneOf("x", summary.zones), null)
  },
  hrGraph() {
    const g = M.hrGraph(sinceWake())
    assert.equal(g.pts.length, 4)
    assert.equal(g.hi, 200)
    assert.equal(g.lo, 40)
    // each point sits at its bin's centre, clipped to the window
    assert.equal(g.pts[0].x, 30 / 3600)              // bin starts before wake: [WAKE, WAKE + 60]
    assert.equal(g.pts[1].x, 450 / 3600)
    assert.equal(g.pts[3].x, 3450 / 3600)            // bin runs past now: [WAKE + 3300, WAKE + 3600]
    assert.deepEqual([...g.pts.map(p => p.zone)], [0, 1, 5, 0])
    assert.equal(g.pts[2].y, (180 - 40) / 160)
    // no two bins are adjacent here: four one-point runs
    assert.equal(g.runs.length, 4)
    assert.ok(g.runs.every(r => r.segs.length === 0))
    assert.equal(g.startText, M.fmtClock(WAKE))
    assert.equal(g.endText, "now")
    const flat = M.hrGraph(sinceWake({ hr: { step_s: 300, points: [[WAKE, 60]] } }))
    assert.ok(flat.hi > flat.lo && flat.pts[0].y > 0)
    assert.equal(M.hrGraph(sinceWake({ hr: { step_s: 300, points: [] } })), null)
    assert.equal(M.hrGraph(sinceWake({ hr: { step_s: 300, points: [["x", 1], [WAKE + 7200, 60]] } })), null)
    assert.equal(M.hrGraph(sinceWake({ zones: null })).pts[2].zone, null)
    assert.equal(M.hrGraph(null), null)
  },
  hrGraphCurve() {
    // 6 adjacent bins, a 15-minute gap (strap off), then 3 more
    const bpm = [62, 64, 150, 152, 90, 61, 70, 70, 120]
    const ts = [0, 1, 2, 3, 4, 5, 9, 10, 11].map(i => WAKE + 300 * i)
    const g = M.hrGraph(sinceWake({ hr: { step_s: 300, points: ts.map((t, i) => [t, bpm[i]]) } }))
    assert.equal(g.runs.length, 2)
    assert.deepEqual([g.runs[0].segs.length, g.runs[1].segs.length], [5, 2])
    assert.equal(g.runs[0].x, g.pts[0].x)
    assert.equal(g.runs[1].x, g.pts[6].x)
    // the curve passes through every point ...
    const ends = g.runs.flatMap(r => [[r.x, r.y], ...r.segs.map(s => [s.x, s.y])])
    assert.deepEqual(ends, g.pts.map(p => [p.x, p.y]))
    // ... and each piece stays between its two end values (no overshoot), x increasing
    for (const r of g.runs) {
      let px = r.x, py = r.y
      for (const s of r.segs) {
        const lo = Math.min(py, s.y) - 1e-12, hi = Math.max(py, s.y) + 1e-12
        for (let k = 0; k <= 50; k++) {
          const t = k / 50, u = 1 - t
          const bx = u * u * u * px + 3 * u * u * t * s.c1x + 3 * u * t * t * s.c2x + t * t * t * s.x
          const by = u * u * u * py + 3 * u * u * t * s.c1y + 3 * u * t * t * s.c2y + t * t * t * s.y
          assert.ok(by >= lo && by <= hi, `overshoot at ${bx}: ${by} outside [${lo}, ${hi}]`)
          assert.ok(bx >= px - 1e-12 && bx <= s.x + 1e-12)
        }
        px = s.x; py = s.y
      }
    }
    // a flat stretch stays flat
    const flat = g.runs[1].segs[0]
    assert.equal(flat.c1y, g.pts[6].y)
    assert.equal(flat.c2y, g.pts[7].y)
  },
  timeTicks() {
    const at = (h, m = 0) => new Date(2026, 10, 19, h, m).getTime() / 1000    // local clock times
    const texts = (a, b) => [...M.timeTicks(a, b).map(t => t.text)]
    assert.deepEqual(texts(at(5, 59), at(14, 40)), ["08:00", "10:00", "12:00", "14:00"])   // ~8.5 h: every 2 h
    assert.deepEqual(texts(at(5, 59), at(14, 10)), ["08:00", "10:00", "12:00"])            // 14:00 too near now
    assert.deepEqual(texts(at(5, 59), at(21, 0)), ["09:00", "12:00", "15:00", "18:00"])    // 15 h: every 3 h
    assert.deepEqual(texts(at(5, 59), at(25, 0)), ["08:00", "12:00", "16:00", "20:00", "00:00"])   // 19 h: every 4 h
    assert.deepEqual(texts(at(6, 30), at(9, 40)), ["07:00", "08:00", "09:00"])             // ~3 h: hourly
    assert.deepEqual(texts(at(6, 40), at(8, 10)), ["07:00", "07:30", "08:00"])             // 1.5 h: half-hourly
    assert.deepEqual(texts(at(8, 0), at(10, 0)), ["08:30", "09:00", "09:30"])              // ends excluded
    for (const [a, b] of [[at(0, 5), at(23, 50)], [at(5, 0), at(5, 20)], [at(3, 17), at(17, 3)]]) {
      const ts = M.timeTicks(a, b)
      assert.ok(ts.length <= 5, ts.length)
      assert.ok(ts.every(t => t.x > 0 && t.x < 1 && t.unix > a && t.unix < b))
      if (ts.length > 1) {
        const step = ts[1].unix - ts[0].unix
        assert.ok(ts[0].unix - a >= step / 4 && b - ts[ts.length - 1].unix >= step / 4)
      }
      assert.ok(ts.every((t, i) => i === 0 || t.unix > ts[i - 1].unix))
    }
    const t = M.timeTicks(at(6), at(10))[0]
    assert.equal(t.x, (at(7) - at(6)) / (at(10) - at(6)))
    assert.equal(M.timeTicks(at(6), at(6)).length, 0)
    assert.equal(M.hrGraph(sinceWake()).timeTicks.length, M.timeTicks(WAKE, WAKE + 3600).length)
  },
  timeLabelFits() {
    // a 30 px label on a 300 px axis, with 34 px "05:59" at the left and 24 px "now" at the right, 6 px gap
    assert.equal(M.timeLabelFits(150, 30, 34, 24, 300, 6), true)
    assert.equal(M.timeLabelFits(55, 30, 34, 24, 300, 6), true)      // left edge at 40 = 34 + 6
    assert.equal(M.timeLabelFits(54, 30, 34, 24, 300, 6), false)
    assert.equal(M.timeLabelFits(255, 30, 34, 24, 300, 6), true)     // right edge at 270 = 300 - 24 - 6
    assert.equal(M.timeLabelFits(256, 30, 34, 24, 300, 6), false)
  },
  zoneBands() {
    const g = M.hrGraph(sinceWake())                 // axis 40–200, bounds 125/138/151/164/177
    const b = g.bands
    assert.deepEqual([...b.map(x => x.zone)], [0, 1, 2, 3, 4, 5])
    assert.equal(b[0].from, 0)
    assert.equal(b[0].to, (125 - 40) / 160)
    assert.equal(b[5].from, (177 - 40) / 160)
    assert.equal(b[5].to, 1)
    assert.equal(b[5].urgent, true)
    for (let i = 1; i < b.length; i++) assert.equal(b[i].from, b[i - 1].to)
    assert.ok(b.every((x, i) => i === 0 || x.shade >= b[i - 1].shade))
    // a quiet day's axis (40–120) holds Z0 only
    const quiet = M.zoneBands(summary.zones, 40, 120)
    assert.equal(quiet.length, 1)
    assert.deepEqual([quiet[0].zone, quiet[0].from, quiet[0].to], [0, 0, 1])
    // an axis that starts inside Z2
    assert.deepEqual([...M.zoneBands(summary.zones, 140, 160).map(x => x.zone)], [2, 3])
    const none = M.zoneBands(null, 40, 120)
    assert.deepEqual([none.length, none[0].zone], [1, null])
  },
  bpmAxis() {
    const ax = (a, b) => { const r = M.bpmAxis(a, b); return [r.lo, r.hi, r.step] }
    assert.deepEqual(ax(60, 75), [50, 80, 10])       // narrow range: every 10
    assert.deepEqual(ax(57.5, 116), [40, 140, 20])   // a resting day: every 20
    assert.deepEqual(ax(58, 181), [40, 200, 40])     // a workout day: every 40
    assert.deepEqual(ax(60, 60), [50, 70, 10])
    assert.deepEqual(ax(2, 3), [0, 10, 10])          // never below 0
    for (const [a, b] of [[40, 210], [55, 90], [30, 300], [61, 62]]) {
      const r = M.bpmAxis(a, b)
      assert.ok(r.lo <= a - 5 || r.lo === 0, [a, b])
      assert.ok(r.hi >= b + 5, [a, b])
      assert.ok((r.hi - r.lo) / r.step <= 5 && r.lo % r.step === 0 && r.hi % r.step === 0, [a, b])
    }
  },
  hrGraphTicks() {
    const g = M.hrGraph(sinceWake())                 // points 60..180
    assert.equal(g.step, 40)
    assert.deepEqual([...g.ticks.map(t => t.text)], ["40", "80", "120", "160", "200"])
    assert.equal(g.ticks[0].y, 0)
    assert.equal(g.ticks[g.ticks.length - 1].y, 1)
    assert.equal(g.ticks[1].y, 0.25)
    assert.equal(g.pts[2].y, (180 - 40) / 160)        // the curve uses the same scale
  },
  sinceWakeRows() {
    const rows = M.sinceWakeRows(sinceWake())
    assert.equal(rows.length, 3)
    assert.deepEqual([rows[0].label, rows[0].value], ["Since wake", "woke " + M.fmtClock(WAKE)])
    assert.ok(rows[1].graph && rows[1].graph.pts.length === 4)
    assert.equal(rows[2].value, "now 71 · min 58 · max 181")
    const six = M.sinceWakeRows(sinceWake({ wake: { unix: WAKE, source: "fallback_6am", sleep: null } }))
    assert.deepEqual([six[0].label, six[0].value], ["Since " + M.fmtClock(WAKE), "no sleep found today"])
    const twelve = M.sinceWakeRows(sinceWake({ wake: { unix: WAKE, source: "fallback_12h", sleep: null } }))
    assert.equal(twelve[0].label, "Last 12 h")
    const empty = M.sinceWakeRows(sinceWake({ hr: { latest: null, stats: null, step_s: 300, points: [] } }))
    assert.deepEqual([...empty.map(r => r.value)], ["woke " + M.fmtClock(WAKE), "no HR recorded yet"])
    assert.equal(M.sinceWakeRows(null).length, 0)
    assert.ok(M.sinceWakeRows(sinceWake({ wake: { unix: WAKE, source: "<b>".repeat(99) } }))[0].label.length < 100)
  },
  detailRowsSinceWakeFirst() {
    const rows = M.detailRows(status(), summary, sinceWake())
    assert.equal(rows[0].label, "Since wake")
    assert.ok(rows[1].graph)
    assert.equal(rows.filter(r => r.graph).length, 1)
    assert.equal(M.detailRows(status(), summary, null)[0].label, "Last sleep")
  },
  sinceWakeDue() {
    const d = sinceWake()
    assert.equal(M.sinceWakeDue(status(), null, 0, 0, 300), true)
    const s = status({ data: { newest_unix: WAKE + 3000, age_min: 1 } })
    assert.equal(M.sinceWakeDue(s, d, 0, 1000, 300), false)
    assert.equal(M.sinceWakeDue(s, d, 0, 301000, 300), true)
    assert.equal(M.sinceWakeDue(status({ data: { newest_unix: WAKE + 3060, age_min: 0 } }), d, 0, 1000, 300), true)
  },
  actionMessage() {
    assert.equal(M.actionMessage(202, { started: true, message: "sync started" }), "sync started")
    assert.equal(M.actionMessage(415, { error: "POST needs Content-Type: application/json" }), "Error 415: POST needs Content-Type: application/json")
    assert.equal(M.actionMessage(200, { stopped: false }), "No live session was running")
    assert.equal(M.actionMessage(0, null), "API not reachable")
  },
}

let failed = 0
for (const [name, fn] of Object.entries(tests)) {
  try { fn(); console.log("ok   " + name) } catch (e) { failed++; console.log("FAIL " + name + "\n  " + e.message) }
}
if (failed) { console.log(failed + " failed"); process.exit(1) }
console.log("all " + Object.keys(tests).length + " passed")
