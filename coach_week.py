"""Deep detail for the last 7 days, used by export_coach.py.

Fetches each recent activity's full summary and its second-by-second samples
(to compute per-km splits) and caches them in data/details/. Read-only.
Heart-rate zones and aerobic training effect appear only in this 7-day section.
"""
import json
from datetime import date, datetime, timedelta, timezone

from build import DATA, g, load, sport_of, week_start
from garmin_api import GarminError, get

DETAILS = DATA / "details"
KEEP = ["sumDistance", "sumDuration", "directHeartRate", "directSpeed", "directGradeAdjustedSpeed",
        "directElevation", "directRunCadence", "directDoubleCadence", "directPower",
        "directRespirationRate", "directAirTemperature"]
FEEL = {0: "very weak", 25: "weak", 50: "normal", 75: "strong", 100: "very strong"}


# ---------- formatting ----------
def dur(s):
    s = int(round(s or 0))
    h, m, x = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{x:02d}" if h else f"{m}:{x:02d}"


def hm(s):
    m = int(round((s or 0) / 60))
    return f"{m // 60}h{m % 60:02d}" if m >= 60 else f"{m}m"


def pace_mps(v):
    return f"{dur(1000 / v)}/km" if v and v > 0.3 else None


def num(v, fmt="{:.0f}"):
    return None if v is None else fmt.format(v)


def join(parts):
    return " · ".join(p for p in parts if p)


def label(s):
    s = (s or "").replace("_", " ").lower().strip()
    return "" if s in ("none", "unknown", "null") else s


SUBSCORE = {"totalDuration": "duration", "awakeCount": "awakenings", "remPercentage": "REM",
            "lightPercentage": "light", "deepPercentage": "deep", "restlessness": "restlessness", "stress": "stress"}


def mean(a):
    a = [x for x in a if x is not None]
    return sum(a) / len(a) if a else None


# ---------- fetching (cached) ----------
def activity_detail(aid, duration):
    """Returns {"summary": {...}, "cols": [...], "rows": [[...]]} or None."""
    DETAILS.mkdir(exist_ok=True)
    f = DETAILS / f"{aid}.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            pass
    try:
        full = get(f"/activity-service/activity/{aid}") or {}
    except GarminError:
        return None
    out = {"summary": full.get("summaryDTO") or {}, "cols": [], "rows": []}
    size = int(min(1000, max(200, (duration or 0) / 5)))
    while size >= 50:
        try:
            det = get(f"/activity-service/activity/{aid}/details?maxChartSize={size}&maxPolylineSize=0") or {}
            idx = {m["key"]: m["metricsIndex"] for m in det.get("metricDescriptors") or []}
            cols = [k for k in KEEP if k in idx]
            out["cols"] = cols
            out["rows"] = [[(r.get("metrics") or [None] * 99)[idx[k]] for k in cols]
                           for r in det.get("activityDetailMetrics") or []]
            break
        except GarminError as e:
            if e.status != 500:
                break
            size //= 2
    f.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    return out


def vo2_range(a, b):
    try:
        r = get(f"/metrics-service/metrics/maxmet/daily/{a}/{b}") or []
    except GarminError:
        return []
    return [(x["generic"]["calendarDate"], x["generic"].get("vo2MaxPreciseValue") or x["generic"].get("vo2MaxValue"))
            for x in r if x.get("generic") and x["generic"].get("vo2MaxValue")]


# ---------- per-km splits ----------
def splits(det, run_cadence_avg):
    cols, rows = det.get("cols") or [], det.get("rows") or []
    if "sumDistance" not in cols or "sumDuration" not in cols or len(rows) < 5:
        return []
    c = {k: i for i, k in enumerate(cols)}
    rows = [r for r in rows if r[c["sumDistance"]] is not None and r[c["sumDuration"]] is not None]
    rows.sort(key=lambda r: r[c["sumDistance"]])

    # cadence: pick the column whose mean matches the activity's average cadence
    cad_key = None
    if run_cadence_avg:
        best = None
        for k in ("directDoubleCadence", "directRunCadence"):
            if k in c:
                m = mean([r[c[k]] for r in rows])
                if m and (best is None or abs(m - run_cadence_avg) < best):
                    best, cad_key = abs(m - run_cadence_avg), k

    def col(rs, k):
        return mean([r[c[k]] for r in rs]) if k in c else None

    out, start_i, km = [], 0, 1
    total = rows[-1][c["sumDistance"]]

    def interp(i, target, key):
        a, b = rows[i - 1], rows[i]
        da, db = a[c["sumDistance"]], b[c["sumDistance"]]
        fa, fb = a[c[key]], b[c[key]]
        if fa is None or fb is None or db == da:
            return fb
        return fa + (fb - fa) * (target - da) / (db - da)

    t0, e0, d0 = 0.0, (rows[0][c["directElevation"]] if "directElevation" in c else None), 0.0
    for i in range(1, len(rows)):
        while rows[i][c["sumDistance"]] >= km * 1000:
            t1 = interp(i, km * 1000, "sumDuration")
            e1 = interp(i, km * 1000, "directElevation") if "directElevation" in c else None
            seg = rows[start_i:i + 1]
            out.append(_split(str(km), 1000, t1 - t0, seg, col, cad_key, e0, e1))
            t0, e0, d0, start_i, km = t1, e1, km * 1000, i, km + 1
    rest = total - d0
    if rest >= 100:
        seg = rows[start_i:]
        e1 = rows[-1][c["directElevation"]] if "directElevation" in c else None
        out.append(_split(f"{km - 1}+{rest / 1000:.2f}", rest, rows[-1][c["sumDuration"]] - t0, seg, col, cad_key, e0, e1))
    return out


def _split(name, dist_m, secs, seg, col, cad_key, e0, e1):
    gap = col(seg, "directGradeAdjustedSpeed")
    return {
        "km": name,
        "pace": dur(secs / (dist_m / 1000)) if secs > 0 else "",
        "gap": dur(1000 / gap) if gap and gap > 0.3 else "",
        "hr": num(col(seg, "directHeartRate")) or "",
        "cad": num(col(seg, cad_key)) if cad_key else "",
        "pw": num(col(seg, "directPower")) or "",
        "elev": f"{e1 - e0:+.0f}" if e0 is not None and e1 is not None else "",
    }


# ---------- heart-rate zones ----------
def zone_ranges():
    zs = load("hr_zones.json", [])
    z = next((x for x in zs if x.get("sport") == "DEFAULT"), zs[0] if zs else {})
    f = [z.get(f"zone{i}Floor") for i in range(1, 6)]
    top = z.get("maxHeartRateUsed")
    if not all(f):
        return [None] * 5
    return [f"{f[i]}–{(f[i + 1] - 1) if i < 4 else (top or '')}" for i in range(5)]


def zones_line(secs, ranges, with_ranges=False):
    tot = sum(secs)
    if tot <= 0:
        return None
    parts = []
    for i, s in enumerate(secs):
        if s < 30:  # under half a minute rounds to "0m" - leave it out
            continue
        rng = f" ({ranges[i]})" if with_ranges and ranges[i] else ""
        parts.append(f"Z{i + 1}{rng} {hm(s)} {s / tot * 100:.0f}%")
    easy = (secs[0] + secs[1]) / tot * 100
    return " · ".join(parts) + f" · easy Z1–2 {easy:.0f}%"


def zsecs(a):
    return [a.get(f"hrTimeInZone_{i}") or 0 for i in range(1, 6)]


# ---------- the section ----------
def section(today, acts_raw, daily, sleep, hrv, weeks_back_days=42):
    start = today - timedelta(days=6)
    s_iso, t_iso = start.isoformat(), today.isoformat()
    acts = sorted((a for a in acts_raw.values() if s_iso <= (a.get("startTimeLocal") or "")[:10] <= t_iso),
                  key=lambda a: a["startTimeLocal"])
    out = ["", f"## Last 7 days in detail · {start:%a %d %b} – {today:%a %d %b}"]

    # ----- week summary -----
    by = {}
    for a in acts:
        sp = sport_of(g(a, "activityType", "typeKey"))
        x = by.setdefault(sp, {"km": 0.0, "sec": 0, "n": 0, "load": 0.0})
        x["km"] += (a.get("distance") or 0) / 1000
        x["sec"] += a.get("duration") or 0
        x["n"] += 1
        x["load"] += a.get("activityTrainingLoad") or 0
    run_km = by.get("Run", {}).get("km", 0)
    # previous 4 x 7-day blocks of running for comparison
    prev = []
    for k in range(1, 5):
        a_, b_ = (start - timedelta(days=7 * k)).isoformat(), (start - timedelta(days=7 * k - 6)).isoformat()
        prev.append(sum((a.get("distance") or 0) / 1000 for a in acts_raw.values()
                        if sport_of(g(a, "activityType", "typeKey")) == "Run"
                        and a_ <= (a.get("startTimeLocal") or "")[:10] <= b_))
    prev_avg = sum(prev) / 4
    load7 = sum(x["load"] for x in by.values())
    load28 = sum(a.get("activityTrainingLoad") or 0 for a in acts_raw.values()
                 if (today - timedelta(days=27)).isoformat() <= (a.get("startTimeLocal") or "")[:10] <= t_iso) / 4
    days7 = [(start + timedelta(days=i)).isoformat() for i in range(7)]
    days42 = [(today - timedelta(days=i)).isoformat() for i in range(weeks_back_days)]
    im = [(g(daily.get(d, {}), "intensityMinutes", "moderate") or 0) + 2 * (g(daily.get(d, {}), "intensityMinutes", "vigorous") or 0) for d in days7]

    def avg_of(days, fn):
        return mean([fn(d) for d in days])

    rhr = lambda d: g(daily.get(d, {}), "heartRate", "restingValue")
    hv = lambda d: (hrv.get(d) or {}).get("lastNightAvg")
    slh = lambda d: ((sleep.get(d) or {}).get("sleepTimeSeconds") or 0) / 3600 or None
    scs = lambda d: g(sleep.get(d) or {}, "sleepScores", "overall", "value")

    out.append("### Week summary")
    for sp in ("Run", "Swim", "Bike", "Gym", "Other"):
        if sp in by:
            x = by[sp]
            dist = f"{x['km']:.1f} km · " if sp in ("Run", "Swim", "Bike") and x["km"] > 0.05 else ""
            out.append(f"- {sp}: {dist}{hm(x['sec'])} · {x['n']} sessions · load {x['load']:.0f}")
    if not by:
        out.append("- No sessions.")
    out.append(f"- Run km vs previous four 7-day blocks: {run_km:.1f} vs avg {prev_avg:.1f} "
               f"({', '.join(f'{p:.1f}' for p in reversed(prev))})")
    if load28:
        out.append(f"- Training load 7 days {load7:.0f} vs 28-day weekly avg {load28:.0f} (ratio {load7 / load28:.2f})")
    out.append(f"- Intensity minutes (moderate + 2×vigorous): {sum(im)}")
    ranges = zone_ranges()
    wz = [sum(zsecs(a)[i] for a in acts) for i in range(5)]
    zl = zones_line(wz, ranges, with_ranges=True)
    if zl:
        out.append(f"- HR zones, all sessions (bpm): {zl}")
    te = [(a.get("aerobicTrainingEffect"), a) for a in acts if a.get("aerobicTrainingEffect")]
    if te:
        out.append("- Aerobic training effect: " + ", ".join(
            f"{a['startTimeLocal'][5:10]} {label(g(a, 'activityType', 'typeKey'))} {v:.1f}" for v, a in te))
    cmp = []
    for name, fn, unit, f_ in (("RHR", rhr, " bpm", "{:.0f}"), ("HRV", hv, " ms", "{:.0f}"),
                               ("Sleep", slh, "h", "{:.1f}"), ("Sleep score", scs, "", "{:.0f}")):
        a7, a42 = avg_of(days7, fn), avg_of(days42, fn)
        if a7 is not None:
            cmp.append(f"{name} {f_.format(a7)}{unit}" + (f" (6-wk {f_.format(a42)})" if a42 is not None else ""))
    if cmp:
        out.append("- 7-day averages: " + " · ".join(cmp))
    v = vo2_range((start - timedelta(days=21)).isoformat(), t_iso)
    if v:
        first = next((x for x in v if x[0] >= s_iso), v[0])
        changed = first[0] != v[-1][0] and round(first[1], 1) != round(v[-1][1], 1)
        out.append(f"- VO2max: {v[-1][1]:.1f} ({v[-1][0]})" + (f", was {first[1]:.1f} on {first[0]}" if changed else ""))

    # flags a coach would want to see
    flags = []
    for d in days7:
        dd = date.fromisoformat(d)
        s = slh(d)
        if s and s < 6:
            flags.append(f"{dd:%a}: short sleep {s:.1f}h")
        h = hrv.get(d) or {}
        lo = g(h, "baseline", "balancedLow")
        if h.get("lastNightAvg") and lo and h["lastNightAvg"] < lo:
            flags.append(f"{dd:%a}: HRV {h['lastNightAvg']} below baseline ({lo})")
        r, base = rhr(d), avg_of(days42, rhr)
        if r and base and r >= base + 5:
            flags.append(f"{dd:%a}: RHR {r} (+{r - base:.0f} vs 6-wk avg)")
        bb = g(daily.get(d, {}), "bodyBattery", "maxValue")
        if bb is not None and bb < 50:
            flags.append(f"{dd:%a}: Body Battery peaked at only {bb}")
    if load28 and load7 / load28 > 1.3:
        flags.append(f"Load ratio {load7 / load28:.2f} (above 1.3)")
    if flags:
        out.append("- Flags: " + "; ".join(flags))

    # ----- daily detail -----
    out.append("")
    out.append("### Day by day")
    for d in days7:
        dd = date.fromisoformat(d)
        ds, sl, h = daily.get(d, {}), sleep.get(d) or {}, hrv.get(d) or {}
        lines = []
        sls = sl.get("sleepTimeSeconds") or 0
        if sls > 0:
            sc = g(sl, "sleepScores") or {}
            st, en = sl.get("sleepStartTimestampLocal"), sl.get("sleepEndTimestampLocal")
            clk = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%H:%M")  # already local time
            times = f"{clk(st)}–{clk(en)}" if st and en else None
            stages = join([
                f"deep {hm(sl.get('deepSleepSeconds'))}" + (f" ({g(sc, 'deepPercentage', 'value')}%)" if g(sc, 'deepPercentage', 'value') else "") if sl.get("deepSleepSeconds") else None,
                f"light {hm(sl.get('lightSleepSeconds'))}" + (f" ({g(sc, 'lightPercentage', 'value')}%)" if g(sc, 'lightPercentage', 'value') else "") if sl.get("lightSleepSeconds") else None,
                f"REM {hm(sl.get('remSleepSeconds'))}" + (f" ({g(sc, 'remPercentage', 'value')}%)" if g(sc, 'remPercentage', 'value') else "") if sl.get("remSleepSeconds") else None,
                f"awake {hm(sl.get('awakeSleepSeconds'))}" if sl.get("awakeSleepSeconds") else None,
            ])
            quals = join([f"{SUBSCORE.get(k, k)} {label(v.get('qualifierKey'))}"
                          for k, v in sc.items() if k != "overall" and isinstance(v, dict) and label(v.get("qualifierKey"))])
            need = g(sl, "sleepNeed", "actual")
            lines.append("Sleep: " + join([
                f"{sls / 3600:.1f}h" + (f" ({times})" if times else ""),
                f"score {g(sc, 'overall', 'value')} {label(g(sc, 'overall', 'qualifierKey'))}".strip() if g(sc, "overall", "value") else None,
                stages,
                f"woke {sl['awakeCount']}×" if sl.get("awakeCount") is not None else None,
                f"avg HR {sl['avgHeartRate']:.0f}" if sl.get("avgHeartRate") else None,
                f"resp {sl['averageRespirationValue']:.0f}" if sl.get("averageRespirationValue") else None,
                f"sleep stress {sl['avgSleepStress']:.0f}" if sl.get("avgSleepStress") is not None else None,
                f"need {hm(need * 60)}" if need else None,
                f"nap {hm(sl['napTimeSeconds'])}" if sl.get("napTimeSeconds") else None,
            ]))
            if quals:
                lines.append(f"Sleep sub-scores: {quals}")
            fb = join([label(sl.get("sleepScoreFeedback")), label(sl.get("sleepScoreInsight"))])
            if fb:
                lines.append(f"Garmin sleep notes: {fb}")
        if h.get("lastNightAvg"):
            lines.append("HRV: " + join([
                f"{h['lastNightAvg']} ms", f"5-min high {h['lastNight5MinHigh']}" if h.get("lastNight5MinHigh") else None,
                f"7-day {h['weeklyAvg']}" if h.get("weeklyAvg") else None,
                f"baseline {g(h, 'baseline', 'balancedLow')}–{g(h, 'baseline', 'balancedUpper')}" if g(h, "baseline", "balancedLow") else None,
                label(h.get("status"))]))
        hr = g(ds, "heartRate") or {}
        if hr.get("restingValue"):
            lines.append("Heart: " + join([f"RHR {hr['restingValue']}", num(hr.get("minValue"), "min {:.0f}"), num(hr.get("maxValue"), "max {:.0f}")]))
        bb = g(ds, "bodyBattery") or {}
        if bb.get("maxValue") is not None:
            lines.append("Body Battery: " + join([
                f"max {bb['maxValue']}" + (f" / min {bb['minValue']}" if bb.get("minValue") is not None else ""),
                f"+{bb['chargedValue']} charged" if bb.get("chargedValue") is not None else None,
                f"−{bb['drainedValue']} drained" if bb.get("drainedValue") is not None else None,
                f"end {bb['latestValue']}" if bb.get("latestValue") is not None else None]))
        st = g(ds, "stress") or {}
        if st.get("avgLevel") is not None and st.get("avgLevel") >= 0:
            ms = lambda k: hm(st[k] / 1000) if st.get(k) else None
            lines.append("Stress: " + join([
                f"avg {st['avgLevel']}", num(st.get("maxLevel"), "max {:.0f}"),
                ("rest " + ms("restDurationInMillis")) if ms("restDurationInMillis") else None,
                ("low " + ms("lowStressDurationInMillis")) if ms("lowStressDurationInMillis") else None,
                ("medium " + ms("mediumStressDurationInMillis")) if ms("mediumStressDurationInMillis") else None,
                ("high " + ms("highStressDurationInMillis")) if ms("highStressDurationInMillis") else None]))
        mv, cal, ims = g(ds, "movement") or {}, g(ds, "calories") or {}, g(ds, "intensityMinutes") or {}
        steps = g(mv, "steps", "value")
        floors = g(mv, "floorsAscended", "value")
        act = join([
            f"{steps:,} steps" if steps else None,
            f"{floors:.0f} floors" if floors else None,
            f"intensity {ims.get('moderate') or 0} mod / {ims.get('vigorous') or 0} vig min" if (ims.get("moderate") or ims.get("vigorous")) else None,
            f"{cal['burnedTotal']:,} kcal ({cal.get('burnedActive') or 0:,} active)" if cal.get("burnedTotal") else None])
        if act:
            lines.append("Activity: " + act)
        rs = g(ds, "respiration") or {}
        if rs.get("avgValue"):
            lines.append("Respiration: " + join([f"avg {rs['avgValue']}", num(rs.get("minValue"), "min {:.0f}"), num(rs.get("maxValue"), "max {:.0f}")]) + " br/min")
        names = [f"{a['startTimeLocal'][11:16]} {label(g(a, 'activityType', 'typeKey'))}" for a in acts if a["startTimeLocal"][:10] == d]
        if names:
            lines.append("Sessions: " + ", ".join(names))
        tag = " (today, partial)" if d == t_iso else ""
        out.append(f"**{dd:%a %d %b}**{tag}")
        out += [f"- {ln}" for ln in lines] if lines else ["- no watch data"]

    # ----- sessions in detail -----
    out.append("")
    out.append("### Sessions in detail")
    if not acts:
        out.append("No sessions.")
    for a in acts:
        k = g(a, "activityType", "typeKey") or "other"
        sp = sport_of(k)
        det = activity_detail(a["activityId"], a.get("duration")) or {"summary": {}}
        s = {**{kk: a.get(kk) for kk in a}, **(det.get("summary") or {})}
        dist = (s.get("distance") or 0)
        title = f"**{a['startTimeLocal'][:16].replace('T', ' ')} · {label(k)}**" + (
            f" · {a['activityName']}" if a.get("activityName") and a["activityName"].lower() != label(k) else "")
        out.append("")
        out.append(title)
        L = []
        is_dist = dist >= 50 and sp != "Gym" and not (sp == "Other" and dist < 1000)
        moving, elapsed = s.get("movingDuration"), s.get("elapsedDuration")
        L.append(join([
            (f"{dist:,.0f} m" if sp == "Swim" else f"{dist / 1000:.2f} km") if is_dist else None,
            dur(s.get("duration")),
            f"moving {dur(moving)}" if moving and abs(moving - (s.get("duration") or 0)) > 30 else None,
            f"elapsed {dur(elapsed)}" if elapsed and abs(elapsed - (s.get("duration") or 0)) > 30 else None,
            (f"{dur((s.get('duration') or 0) / (dist / 100))}/100m" if sp == "Swim" else pace_mps(s.get("averageSpeed"))) if is_dist else None,
            f"GAP {pace_mps(s.get('avgGradeAdjustedSpeed'))}" if sp == "Run" and s.get("avgGradeAdjustedSpeed") else None,
            f"max speed {pace_mps(s.get('maxSpeed'))}" if sp == "Run" and s.get("maxSpeed") else None,
        ]))
        L.append(join([
            f"HR avg {s['averageHR']:.0f}" if s.get("averageHR") else None,
            num(s.get("maxHR"), "max {:.0f}"), num(s.get("minHR"), "min {:.0f}"),
            f"load {s['activityTrainingLoad']:.0f}" if s.get("activityTrainingLoad") else None,
            f"aerobic TE {(s.get('trainingEffect') or a.get('aerobicTrainingEffect')):.1f}" if (s.get("trainingEffect") or a.get("aerobicTrainingEffect")) else None,
            f"anaerobic TE {s['anaerobicTrainingEffect']:.1f}" if s.get("anaerobicTrainingEffect") is not None else None,
            f"benefit {label(s.get('trainingEffectLabel'))}" if s.get("trainingEffectLabel") else None,
        ]))
        zl = zones_line(zsecs(a), ranges)
        if zl:
            L.append("HR zones: " + zl)
        if a.get("aerobicTrainingEffectMessage"):
            L.append(f"Garmin effect note: {label(a['aerobicTrainingEffectMessage']).rstrip(' 0123456789')}")
        cad = s.get("averageRunCadence") or s.get("averageRunningCadenceInStepsPerMinute")
        cadmax = s.get("maxRunCadence") or s.get("maxRunningCadenceInStepsPerMinute")
        stride = s.get("strideLength") or s.get("avgStrideLength")
        gct = s.get("groundContactTime") or s.get("avgGroundContactTime")
        vo = s.get("verticalOscillation") or s.get("avgVerticalOscillation")
        vr = s.get("verticalRatio") or s.get("avgVerticalRatio")
        L.append(join([
            f"cadence {cad:.0f}" + (f" (max {cadmax:.0f})" if cadmax else "") if cad else None,
            f"stride {stride / 100:.2f} m" if stride else None,
            f"GCT {gct:.0f} ms" if gct else None,
            f"vert. osc. {vo:.1f} cm" if vo else None,
            f"vert. ratio {vr:.1f}%" if vr else None]))
        pw = s.get("averagePower") or s.get("avgPower")
        L.append(join([
            f"power avg {pw:.0f} W" if pw else None,
            num(s.get("maxPower"), "max {:.0f} W"),
            num(s.get("normalizedPower") or s.get("normPower"), "NP {:.0f} W")]))
        L.append(join([
            f"elev +{s['elevationGain']:.0f}/−{s.get('elevationLoss') or 0:.0f} m" if s.get("elevationGain") else None,
            f"range {s['minElevation']:.0f}–{s['maxElevation']:.0f} m" if s.get("minElevation") is not None and s.get("maxElevation") is not None and s.get("elevationGain") else None,
            f"temp {s['averageTemperature']:.0f}°C" if s.get("averageTemperature") is not None else None,
            f"resp {s['avgRespirationRate']:.0f}" + (f"/{s['maxRespirationRate']:.0f}" if s.get("maxRespirationRate") else "") + " br/min" if s.get("avgRespirationRate") else None]))
        rpe, feel = s.get("directWorkoutRpe"), s.get("directWorkoutFeel")
        L.append(join([
            f"{s['calories']:.0f} kcal" if s.get("calories") else None,
            f"Body Battery {s['differenceBodyBattery']:+.0f}" if s.get("differenceBodyBattery") is not None else None,
            f"intensity {s.get('moderateIntensityMinutes') or 0} mod / {s.get('vigorousIntensityMinutes') or 0} vig min" if (s.get("moderateIntensityMinutes") or s.get("vigorousIntensityMinutes")) else None,
            f"{s['steps']:,} steps" if s.get("steps") else None,
            f"RPE {rpe / 10:.0f}/10" if rpe else None,
            f"feel {FEEL.get(feel, feel)}" if feel is not None else None,
            f"fastest 1 km {dur(a['fastestSplit_1000'])}" if a.get("fastestSplit_1000") else None]))
        out += [f"- {x}" for x in L if x]
        if is_dist and sp != "Swim" and det.get("rows"):
            sp_rows = splits(det, cad)
            if len(sp_rows) >= 2:
                cols = [("km", "km"), ("pace", "pace"), ("gap", "GAP"), ("hr", "HR"), ("cad", "cad"), ("pw", "W"), ("elev", "elev")]
                cols = [c for c in cols if any(r[c[0]] for r in sp_rows)]
                out.append("")
                out.append("| " + " | ".join(h for _, h in cols) + " |")
                out.append("|" + "---|" * len(cols))
                for r in sp_rows:
                    out.append("| " + " | ".join(r[k] for k, _ in cols) + " |")
    return out
