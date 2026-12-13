.pragma library

// Pure helpers for the whoop-poc bar widget. No QML types here, so
// contrib/omarchy/test_model.mjs can run them under node.
//
// Inputs are documents from the local API (API.md): `status` is
// whoop-poc/status@1, `summary` is whoop-poc/snapshot@3, `sinceWake` is
// whoop-poc/hr-since-wake@1. Any may be null.

var ICON_HEART = "\u{f02d1}"       // nf-md-heart
var ICON_HEART_PULSE = "\u{f05f6}" // nf-md-heart_pulse
var ICON_HEART_OFF = "\u{f1761}"   // nf-md-heart_off
var ICON_SYNC = "\u{f04e6}"        // nf-md-sync
var ICON_ALERT = "\u{f0026}"       // nf-md-alert

var MAX_TEXT = 80

function isObj(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v)
}

function num(v) {
  return typeof v === "number" && isFinite(v) ? v : null
}

// Bounded plain string for display; API values are untrusted.
function str(v) {
  if (v === null || v === undefined) return ""
  var s = String(v)
  return s.length > MAX_TEXT ? s.slice(0, MAX_TEXT) : s
}

// 378 -> "6h18m", 45 -> "45m", null -> "".
function fmtMinutes(min) {
  var m = num(min)
  if (m === null) return ""
  m = Math.max(0, Math.round(m))
  if (m < 60) return m + "m"
  var h = Math.floor(m / 60)
  var r = m % 60
  return h + "h" + (r < 10 ? "0" : "") + r + "m"
}

// Age in minutes as a short "how long ago": "now", "12m", "1h52m", "3d".
function fmtAge(min) {
  var m = num(min)
  if (m === null) return ""
  if (m < 1) return "now"
  if (m < 48 * 60) return fmtMinutes(m)
  return Math.floor(m / 1440) + "d"
}

// Unix seconds -> "HH:MM" in local time.
function fmtClock(unix) {
  var u = num(unix)
  if (u === null) return ""
  var d = new Date(u * 1000)
  var h = d.getHours()
  var m = d.getMinutes()
  return (h < 10 ? "0" : "") + h + ":" + (m < 10 ? "0" : "") + m
}

function liveRunning(status) {
  return isObj(status) && isObj(status.live) ? status.live : null
}

function syncRunning(status) {
  return isObj(status) && isObj(status.sync) && status.sync.running === true
}

function dataAgeMin(status) {
  return isObj(status) && isObj(status.data) ? num(status.data.age_min) : null
}

// The newest day in the summary that has a sleep record.
function lastSleep(summary) {
  if (!isObj(summary) || !Array.isArray(summary.days)) return null
  for (var i = summary.days.length - 1; i >= 0; i--) {
    var d = summary.days[i]
    if (isObj(d) && isObj(d.sleep)) return d.sleep
  }
  return null
}

// The newest workout row, as an object keyed by the summary's column names.
function lastWorkout(summary) {
  if (!isObj(summary) || !isObj(summary.workouts)) return null
  var cols = summary.workouts.cols
  var rows = summary.workouts.rows
  if (!Array.isArray(cols) || !Array.isArray(rows) || rows.length === 0) return null
  var row = rows[rows.length - 1]
  if (!Array.isArray(row)) return null
  var out = {}
  for (var i = 0; i < cols.length && i < row.length; i++) out[String(cols[i])] = row[i]
  return out
}

function latestBpm(summary) {
  return isObj(summary) && isObj(summary.latest_hr) ? num(summary.latest_hr.bpm) : null
}

// "125/138/151/164/177": Z1–Z5 lower bounds from the summary's zones block.
function fmtZoneBounds(zones) {
  if (!isObj(zones)) return ""
  var parts = []
  for (var z = 1; z <= 5; z++) {
    var v = num(zones["Z" + z])
    if (v !== null) parts.push(String(Math.round(v)))
  }
  return parts.join("/")
}

// What the bar shows.
//   apiUp      - the last /v1/status request answered
//   status     - its document (null before the first answer)
//   summary    - the last /v1/summary document, or null
//   staleMin   - data older than this many minutes is "stale"
//   showSleep  - add last sleep's asleep time after the HR
// Returns {state, icon, text, tooltip}; state is one of
// "offline", "live", "syncing", "stale", "ok", "loading".
function barState(apiUp, status, summary, staleMin, showSleep) {
  if (!apiUp) {
    return {
      state: "offline", icon: ICON_HEART_OFF, text: "--",
      tooltip: "whoop-poc API not running (systemctl --user start whoop-api)"
    }
  }
  if (!isObj(status)) {
    return { state: "loading", icon: ICON_HEART, text: "…", tooltip: "whoop-poc: loading" }
  }

  var live = liveRunning(status)
  if (live) {
    var lb = num(live.bpm)
    var ls = str(live.state)
    return {
      state: "live", icon: ICON_HEART_PULSE,
      text: (lb !== null && ls === "live" ? String(Math.round(lb)) : ls || "live"),
      tooltip: "Live HR session: " + (ls || "starting")
    }
  }

  var age = dataAgeMin(status)
  var stale = age === null || age > staleMin
  var bpm = latestBpm(summary)
  var parts = [bpm !== null ? String(Math.round(bpm)) : "--"]
  if (showSleep) {
    var sl = lastSleep(summary)
    if (sl && num(sl.asleep_min) !== null) parts.push(fmtMinutes(sl.asleep_min))
  }
  var text = parts.join(" · ")

  var tip = "Data " + (age === null ? "missing" : fmtAge(age) + " old")
  if (syncRunning(status)) {
    var p = isObj(status.sync.progress) ? status.sync.progress : null
    var pct = p ? num(p.pct) : null
    return {
      state: "syncing", icon: ICON_SYNC,
      text: text + (pct !== null ? " " + Math.round(pct) + "%" : ""),
      tooltip: tip + " · syncing"
    }
  }
  if (stale) {
    return { state: "stale", icon: ICON_ALERT, text: text, tooltip: tip + " (stale)" }
  }
  return { state: "ok", icon: ICON_HEART, text: text, tooltip: tip }
}

// One line describing the sync state for the panel.
function syncLine(status) {
  if (!isObj(status) || !isObj(status.sync)) return ""
  var s = status.sync
  if (s.running === true) {
    var p = isObj(s.progress) ? s.progress : null
    if (!p) return "Sync starting"
    var bits = ["Syncing", str(p.phase)]
    if (num(p.pct) !== null) bits.push(Math.round(p.pct) + "%")
    if (p.eta) bits.push("eta " + str(p.eta))
    return bits.filter(function (b) { return b !== "" }).join(" ")
  }
  if (isObj(s.last)) {
    var out = str(s.last.outcome) || "unknown"
    var a = num(s.last.age_min)
    return "Last sync " + out + (a !== null ? ", " + fmtAge(a) + " ago" : "")
  }
  return "Never synced"
}

// Bar segments for the panel's stacked bars: [{key, text, min, frac, shade, urgent}].
//   frac   - share of the bar's width (0 for a segment that is only in the legend)
//   shade  - opacity of the foreground colour the segment is drawn in, 0–1
//   urgent - draw it in the theme's urgent colour instead
//   text   - its legend entry
// Returns null when there is nothing to draw.
function barSegments(parts) {
  var total = 0
  parts.forEach(function (p) { total += p.min })
  if (total <= 0) return null
  return parts.map(function (p) {
    return { key: p.key, text: p.text, min: p.min, frac: p.min / total, shade: p.shade, urgent: p.urgent === true }
  })
}

// "Z4 164–176" from the summary's zones block (lower bounds Z1–Z5); "Z0 <125",
// "Z5 177+"; just "Z4" when the bounds are missing.
function zoneRange(zones, z) {
  if (!isObj(zones)) return "Z" + z
  var lo = z === 0 ? null : num(zones["Z" + z])
  var next = z === 5 ? null : num(zones["Z" + (z + 1)])
  if (z === 0) return next !== null ? "Z0 <" + Math.round(next) : "Z0"
  if (lo === null) return "Z" + z
  if (next === null) return "Z" + z + " " + Math.round(lo) + "+"
  return "Z" + z + " " + Math.round(lo) + "–" + (Math.round(next) - 1)
}

var ZONE_SHADES = [0.15, 0.3, 0.45, 0.62, 0.8, 1]

// Time in each HR zone for a workout's zone_min ({"Z1": 2, "Z3": 14}), Z0 to Z5.
// Zones with no minutes are left out; Z5 is drawn in the urgent colour.
function zoneBar(zoneMin, zones) {
  if (!isObj(zoneMin)) return null
  var parts = []
  for (var z = 0; z <= 5; z++) {
    var v = num(zoneMin["Z" + z])
    if (v === null || v <= 0) continue
    parts.push({ key: "Z" + z, min: v, shade: ZONE_SHADES[z], urgent: z === 5,
                 text: zoneRange(zones, z) + " · " + fmtMinutes(v) })
  }
  return barSegments(parts)
}

var SLEEP_STAGES = [
  { key: "deep", name: "Deep", shade: 1 },
  { key: "rem", name: "REM", shade: 0.62 },
  { key: "light", name: "Light", shade: 0.3 },
  { key: "wake", name: "Awake", shade: 0.8, urgent: true },
]

// Minutes per sleep stage from a sleep record's stage_min (the NOOP stager's
// deep/rem/light/wake). Every stage present gets a legend entry, 0 included.
function sleepBar(stageMin) {
  if (!isObj(stageMin)) return null
  var parts = []
  SLEEP_STAGES.forEach(function (st) {
    var v = num(stageMin[st.key])
    if (v === null) return
    v = Math.max(0, v)
    parts.push({ key: st.key, min: v, shade: st.shade, urgent: st.urgent === true,
                 text: st.name + " " + fmtMinutes(v) })
  })
  return barSegments(parts)
}

// Stroke opacity per zone for the since-wake curve. Brighter than ZONE_SHADES
// at the low end: a thin line is fainter than a bar, and most of a day is Z0.
var GRAPH_SHADES = [0.55, 0.68, 0.8, 0.9, 1, 1]

// bpm steps the graph's y axis may use, finest first, and the most intervals
// it may have: the finest step that fits wins.
var TICK_STEPS = [10, 20, 40, 50, 100]
var MAX_TICK_INTERVALS = 5

// The y axis for bpm values from mn to mx with 5 bpm of headroom each side:
// {lo, hi, step}, lo and hi multiples of step, lo at least 0.
function bpmAxis(mn, mx) {
  var a = Math.max(0, mn - 5), b = mx + 5
  for (var i = 0; i < TICK_STEPS.length; i++) {
    var st = TICK_STEPS[i]
    var lo = Math.floor(a / st) * st
    var hi = Math.max(lo + st, Math.ceil(b / st) * st)
    if ((hi - lo) / st <= MAX_TICK_INTERVALS || i === TICK_STEPS.length - 1) return { lo: lo, hi: hi, step: st }
  }
}

// HR zone 0–5 of a bpm from the zones block's Z1–Z5 lower bounds (the same
// bounds the API's hr_zone uses), or null without bounds.
function zoneOf(bpm, zones) {
  var b = num(bpm)
  if (b === null || !isObj(zones)) return null
  var seen = false
  for (var z = 5; z >= 1; z--) {
    var lo = num(zones["Z" + z])
    if (lo === null) continue
    seen = true
    if (b >= lo) return z
  }
  return seen ? 0 : null
}

// Minutes between the graph's time ticks, finest first, and the most ticks it
// may have: the finest step that fits wins.
var TIME_TICK_STEPS = [30, 60, 120, 180, 240, 360, 720]
var MAX_TIME_TICKS = 5

// Time ticks inside (since, until): local clock times on a multiple of the
// step ("08:00", "10:00"), at least a quarter step from either end so a tick
// doesn't crowd the wake time or now, as [{unix, x, text}] with x the share of
// the span. [] for an empty span.
function timeTicks(since, until) {
  if (!(until > since)) return []
  for (var i = 0; i < TIME_TICK_STEPS.length; i++) {
    var st = TIME_TICK_STEPS[i]
    var out = []
    // every half hour in the span, kept when its local clock time is on the step
    for (var t = Math.floor(since / 1800) * 1800 + 1800; t < until; t += 1800) {
      var d = new Date(t * 1000)
      if (d.getMinutes() % 30 !== 0) continue
      if (t - since < st * 15 || until - t < st * 15) continue      // st * 60 / 4 seconds
      if ((d.getHours() * 60 + d.getMinutes()) % st === 0) out.push({ unix: t, x: (t - since) / (until - since), text: fmtClock(t) })
      if (out.length > MAX_TIME_TICKS) break
    }
    if (out.length <= MAX_TIME_TICKS) return out
  }
  return []
}

// Whether a time tick's label, centred at x px with width labelW, clears the
// start label (startW wide, at the left edge) and the end label (endW wide, at
// the right edge) of a graph `width` px wide by at least gap px.
function timeLabelFits(x, labelW, startW, endW, width, gap) {
  return x - labelW / 2 >= startW + gap && x + labelW / 2 <= width - endW - gap
}

// Fritsch–Carlson tangents for a monotone cubic through pts [{x, y}] (x
// increasing): each piece stays between its two end values, so the curve
// never goes above or below the data it passes through.
function monotoneTangents(pts) {
  var n = pts.length
  var d = [], m = []
  for (var i = 0; i < n - 1; i++) d.push((pts[i + 1].y - pts[i].y) / (pts[i + 1].x - pts[i].x))
  for (i = 0; i < n; i++) {
    if (i === 0) m.push(d[0])
    else if (i === n - 1) m.push(d[n - 2])
    else m.push(d[i - 1] * d[i] <= 0 ? 0 : (d[i - 1] + d[i]) / 2)
  }
  for (i = 0; i < n - 1; i++) {
    if (d[i] === 0) { m[i] = 0; m[i + 1] = 0; continue }
    var a = m[i] / d[i], b = m[i + 1] / d[i]
    var r = a * a + b * b
    if (r > 9) {
      var t = 3 / Math.sqrt(r)
      m[i] = t * a * d[i]
      m[i + 1] = t * b * d[i]
    }
  }
  return m
}

// One run of the curve as cubic Bézier pieces: {x, y, segs: [{c1x, c1y,
// c2x, c2y, x, y}]}, starting at the run's first point.
function curveRun(pts) {
  var m = monotoneTangents(pts)
  var segs = []
  for (var i = 0; i < pts.length - 1; i++) {
    var p = pts[i], q = pts[i + 1], h = (q.x - p.x) / 3
    segs.push({ c1x: p.x + h, c1y: p.y + m[i] * h, c2x: q.x - h, c2y: q.y - m[i + 1] * h, x: q.x, y: q.y })
  }
  return { x: pts[0].x, y: pts[0].y, segs: segs }
}

// The since-wake HR graph from a whoop-poc/hr-since-wake@1 doc:
// {pts, runs, bands, lo, hi, step, ticks: [{bpm, y, text}], timeTicks:
//  [{unix, x, text}], startText, endText}.
// x is the share of the graph's width (time axis wake → now), y the share of
// its height from the bottom (bpm axis lo → hi).
//   pts    - one per step mean: {x (the bin's centre), y, bpm, zone}
//   runs   - curveRun pieces through pts, split where bins are missing
//            (strap off) so a gap stays a gap
//   bands  - the zones across the bpm axis, bottom up: {from, to, zone,
//            shade, urgent}; the curve is stroked in the band its height is in
//   ticks  - one per `step` bpm from lo to hi
//   timeTicks - timeTicks(since, until): round clock times between wake and now
// Returns null when the doc has no points.
function hrGraph(doc) {
  if (!isObj(doc) || !isObj(doc.window) || !isObj(doc.hr) || !Array.isArray(doc.hr.points)) return null
  var since = num(doc.window.since_unix)
  var until = num(doc.window.until_unix)
  var step = num(doc.hr.step_s)
  if (since === null || until === null || step === null || until <= since) return null
  var zones = isObj(doc.zones) ? doc.zones : null
  var pts = []
  doc.hr.points.forEach(function (p) {
    if (!Array.isArray(p)) return
    var t = num(p[0]), b = num(p[1])
    if (t !== null && b !== null && t + step > since && t < until) pts.push([t, b])
  })
  if (pts.length === 0) return null
  var mn = Infinity, mx = -Infinity
  pts.forEach(function (p) { mn = Math.min(mn, p[1]); mx = Math.max(mx, p[1]) })
  var axis = bpmAxis(mn, mx)
  var lo = axis.lo, hi = axis.hi
  var ticks = []
  for (var v = lo; v <= hi; v += axis.step) ticks.push({ bpm: v, y: (v - lo) / (hi - lo), text: String(v) })
  var span = until - since
  var out = pts.map(function (p) {
    var a = Math.max(since, p[0])
    var b = Math.min(until, p[0] + step)
    return { t: p[0], x: ((a + b) / 2 - since) / span, y: (p[1] - lo) / (hi - lo), bpm: p[1],
             zone: zoneOf(p[1], zones) }
  })
  var runs = [], cur = []
  out.forEach(function (p, i) {
    if (i > 0 && p.t - out[i - 1].t > step) { runs.push(curveRun(cur)); cur = [] }
    cur.push(p)
  })
  runs.push(curveRun(cur))
  return { pts: out.map(function (p) { return { x: p.x, y: p.y, bpm: p.bpm, zone: p.zone } }), runs: runs,
           bands: zoneBands(zones, lo, hi), lo: lo, hi: hi, step: axis.step, ticks: ticks,
           timeTicks: timeTicks(since, until), startText: fmtClock(since), endText: "now" }
}

// The HR zones across a bpm axis lo → hi, bottom up, as shares of its height:
// [{from, to, zone, shade, urgent}], using the same Z1–Z5 bounds as zoneOf.
// One band (zone null) without bounds.
function zoneBands(zones, lo, hi) {
  var cuts = []
  for (var z = 1; z <= 5; z++) {
    var b = isObj(zones) ? num(zones["Z" + z]) : null
    if (b !== null) cuts.push({ zone: z, bpm: b })
  }
  if (cuts.length === 0) return [{ from: 0, to: 1, zone: null, shade: GRAPH_SHADES[0], urgent: false }]
  var bands = []
  var edges = [{ zone: 0, bpm: -Infinity }].concat(cuts)
  for (var i = 0; i < edges.length; i++) {
    var a = Math.max(lo, edges[i].bpm)
    var c = i + 1 < edges.length ? Math.min(hi, edges[i + 1].bpm) : hi
    if (c <= a) continue
    var zz = edges[i].zone
    bands.push({ from: (a - lo) / (hi - lo), to: (c - lo) / (hi - lo), zone: zz, shade: GRAPH_SHADES[zz], urgent: zz === 5 })
  }
  return bands
}

// The since-wake rows for the panel: a heading row, the graph, and a stats
// row. [] when there is no doc.
function sinceWakeRows(doc) {
  if (!isObj(doc) || !isObj(doc.wake)) return []
  var src = str(doc.wake.source)
  var label, value
  if (src === "sleep") {
    label = "Since wake"
    value = "woke " + fmtClock(doc.wake.unix)
  } else {
    label = src === "fallback_12h" ? "Last 12 h" : "Since " + fmtClock(doc.wake.unix)
    value = "no sleep found today"
  }
  var rows = [{ label: label, value: value }]
  var g = hrGraph(doc)
  if (!g) {
    rows.push({ label: "", value: "no HR recorded yet" })
    return rows
  }
  rows.push({ label: "", value: "", graph: g })
  var hr = isObj(doc.hr) ? doc.hr : {}
  var bits = []
  if (isObj(hr.latest) && num(hr.latest.bpm) !== null) bits.push("now " + Math.round(hr.latest.bpm))
  if (isObj(hr.stats)) {
    if (num(hr.stats.min) !== null) bits.push("min " + Math.round(hr.stats.min))
    if (num(hr.stats.max) !== null) bits.push("max " + Math.round(hr.stats.max))
  }
  if (bits.length) rows.push({ label: "", value: bits.join(" · ") })
  return rows
}

// Panel rows: [{label, value, bar, graph}], each value a plain string ("" means
// "—"). A row with `bar` (from zoneBar or sleepBar) is drawn as a stacked bar
// with a legend instead of text; a row with `graph` (from hrGraph) as the
// since-wake HR graph.
function detailRows(status, summary, sinceWake) {
  var rows = sinceWakeRows(sinceWake)
  var sl = lastSleep(summary)
  if (sl) {
    var v = fmtMinutes(sl.asleep_min)
    if (sl.local) v += "  " + str(sl.local)
    if (num(sl.eff_pct) !== null) v += "  " + Math.round(sl.eff_pct) + "%"
    rows.push({ label: "Last sleep", value: v })
    var sb = sleepBar(sl.stage_min)
    if (sb) rows.push({ label: "", value: "", bar: sb })
    if (num(sl.resting_hr) !== null) rows.push({ label: "", value: "RHR " + Math.round(sl.resting_hr) })
  } else {
    rows.push({ label: "Last sleep", value: "" })
  }

  var w = lastWorkout(summary)
  if (w) {
    var wv = str(w.local)
    if (num(w.duration_min) !== null) wv += "  " + fmtMinutes(w.duration_min)
    rows.push({ label: "Last workout", value: wv })
    var we = []
    if (num(w.avg_hr) !== null) we.push("avg " + Math.round(w.avg_hr))
    if (num(w.max_hr) !== null) we.push("max " + Math.round(w.max_hr))
    if (we.length) rows.push({ label: "", value: we.join(" · ") })
    var zb = zoneBar(w.zone_min, isObj(summary.zones) ? summary.zones : null)
    if (zb) rows.push({ label: "", value: "", bar: zb })
  } else {
    rows.push({ label: "Last workout", value: "" })
  }

  var zones = isObj(summary) && isObj(summary.zones) ? summary.zones : null
  if (zones) {
    var mv = "max " + (num(zones.max_hr) !== null ? Math.round(zones.max_hr) : "?")
    if (zones.max_hr_source) mv += " (" + str(zones.max_hr_source) + ")"
    if (isObj(zones.observed_peak) && num(zones.observed_peak.peak_hr_5s) !== null) {
      mv += " · peak " + Math.round(zones.observed_peak.peak_hr_5s)
    }
    rows.push({ label: "Max HR", value: mv })
    rows.push({ label: "Zones Z1–Z5", value: fmtZoneBounds(zones) })
  }

  var bat = isObj(status) && isObj(status.battery) ? num(status.battery.pct) : null
  rows.push({ label: "Strap battery", value: bat !== null ? Math.round(bat) + "%" : "" })

  var age = dataAgeMin(status)
  rows.push({ label: "Data age", value: age !== null ? fmtAge(age) : "" })
  return rows
}

// The live line for the panel, or "" when no session runs.
function liveLine(status) {
  var live = liveRunning(status)
  if (!live) return ""
  var bits = ["Live " + (str(live.state) || "starting")]
  if (num(live.bpm) !== null) bits.push(Math.round(live.bpm) + " bpm")
  if (num(live.until_unix) !== null) bits.push("until " + fmtClock(live.until_unix))
  return bits.join(" · ")
}

// Status poll interval in ms: fast while something is moving.
function pollInterval(apiUp, status, baseSec) {
  if (apiUp && liveRunning(status)) return 2000
  if (apiUp && syncRunning(status)) return 5000
  return Math.max(5, baseSec) * 1000
}

// Whether the summary should be fetched again: the strap's newest frame moved
// past what the summary holds, or it is older than maxAgeSec.
function summaryDue(status, summary, fetchedAtMs, nowMs, maxAgeSec) {
  if (!isObj(summary)) return true
  if (nowMs - fetchedAtMs > maxAgeSec * 1000) return true
  var newest = isObj(status) && isObj(status.data) ? num(status.data.newest_unix) : null
  var cursor = num(summary.cursor_unix)
  return newest !== null && cursor !== null && newest > cursor
}

// Whether the since-wake doc should be fetched again: whoop.db's newest frame
// moved past the doc's, or it is older than maxAgeSec (its window ends at now).
function sinceWakeDue(status, doc, fetchedAtMs, nowMs, maxAgeSec) {
  if (!isObj(doc)) return true
  if (nowMs - fetchedAtMs > maxAgeSec * 1000) return true
  var newest = isObj(status) && isObj(status.data) ? num(status.data.newest_unix) : null
  var have = num(doc.newest_unix)
  return newest !== null && (have === null || newest > have)
}

// A short message from a POST response document.
function actionMessage(code, doc) {
  if (isObj(doc) && doc.error) return "Error " + code + ": " + str(doc.error)
  if (isObj(doc) && doc.message) return str(doc.message)
  if (isObj(doc) && doc.stopped !== undefined) return doc.stopped ? "Live session stopped" : "No live session was running"
  if (code === 0) return "API not reachable"
  return code >= 200 && code < 300 ? "OK" : "HTTP " + code
}
