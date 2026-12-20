"""Build dashboard.html from the JSON in data/.

    python build.py

One self-contained file: data is embedded, charts are plain SVG, no server needed.
Race name/date and other settings live in config.json.
"""
import json
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = ROOT / "dashboard.html"
TEMPLATE = ROOT / "dashboard_template.html"

# (key, label, css colour token) - fixed order, colour follows the sport everywhere
SPORTS = [
    ("Gym", "Gym", "--s-gym"),
    ("Run", "Run", "--s-run"),
    ("Swim", "Swim", "--s-swim"),
    ("Bike", "Bike", "--s-bike"),
    ("Other", "Surf & other", "--s-other"),
]
GYM_TYPES = {"strength_training", "indoor_cardio", "fitness_equipment", "hiit", "yoga",
             "pilates", "elliptical", "stair_climbing", "indoor_rowing", "breathwork"}


def sport_of(k):
    k = (k or "").lower()
    if "run" in k:
        return "Run"
    if "swim" in k:
        return "Swim"
    if "cycl" in k or "bik" in k or "ride" in k or "spin" in k:
        return "Bike"
    if k in GYM_TYPES:
        return "Gym"
    return "Other"


def load(name, default):
    p = DATA / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return default


def g(d, *path):
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def week_start(d):
    return d - timedelta(days=(d.weekday() + 1) % 7)  # Sunday


def clock(s):
    s = int(round(s))
    h, m, sec = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def hm(s):
    m = int(round(s / 60))
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


def nice_date(iso):
    d = date.fromisoformat(iso)
    return f"{d.day} {d.strftime('%b %Y')}"


def main():
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    raw = load("activities.json", {})
    if not raw:
        print("No data yet - run pull.py first.")
        return 1
    meta = load("meta.json", {})
    today = date.today()

    # ---------- activities (only the fields the dashboard needs; no GPS, no names of people) ----------
    acts = []
    for a in raw.values():
        st = a.get("startTimeLocal")
        if not st:
            continue
        k = g(a, "activityType", "typeKey") or "other"
        acts.append({
            "id": a.get("activityId"),
            "d": st[:10], "t": st[11:16],
            "type": k, "sport": sport_of(k),
            "name": a.get("activityName") or k.replace("_", " ").title(),
            "km": round((a.get("distance") or 0) / 1000, 3),
            "sec": round(a.get("duration") or 0),
            "elev": round(a.get("elevationGain") or 0),
            "hr": round(a["averageHR"]) if a.get("averageHR") else None,
            "load": round(a.get("activityTrainingLoad") or 0, 1),
            "te": a.get("aerobicTrainingEffect"),
            "z": [round(a.get(f"hrTimeInZone_{i}") or 0) for i in range(1, 6)],
            "fs": {n: a[f"fastestSplit_{n}"] for n in ("1000", "5000", "10000", "21098", "42195")
                   if a.get(f"fastestSplit_{n}")},
        })
    acts.sort(key=lambda x: (x["d"], x["t"]))
    runs = [a for a in acts if a["sport"] == "Run"]

    # ---------- days ----------
    daily, sleep, hrv = load("daily.json", {}), load("sleep.json", {}), load("hrv.json", {})
    starts = [acts[0]["d"]] + [k for k, v in daily.items() if g(v, "movement", "steps", "value")]
    d0 = date.fromisoformat(min(starts))
    load_day, run_day, sports_day = defaultdict(float), defaultdict(float), defaultdict(list)
    acts_day = defaultdict(list)
    for a in acts:
        load_day[a["d"]] += a["load"]
        if a["sport"] == "Run":
            run_day[a["d"]] += a["km"]
        sports_day[a["d"]].append(a["sport"])
        acts_day[a["d"]].append({"s": a["sport"], "ty": a["type"], "km": round(a["km"], 2), "sec": a["sec"],
                                 "hr": a["hr"], "load": round(a["load"]), "t": a["t"], "id": a["id"]})

    def clock_ms(ms):  # Garmin "local" epoch millis -> HH:MM
        return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%H:%M") if ms else None

    days = []
    cur = d0
    while cur <= today:
        k = cur.isoformat()
        ds, sl, hv = daily.get(k, {}), sleep.get(k, {}), hrv.get(k, {})
        sls = sl.get("sleepTimeSeconds") or 0
        hours = lambda key: round((sl.get(key) or 0) / 3600, 2)
        days.append({
            "d": k,
            "rhr": g(ds, "heartRate", "restingValue"),
            "steps": g(ds, "movement", "steps", "value"),
            "stress": g(ds, "stress", "avgLevel"),
            "bbMax": g(ds, "bodyBattery", "maxValue"),
            "hrv": hv.get("lastNightAvg"), "hrvW": hv.get("weeklyAvg"),
            "hrvLo": g(hv, "baseline", "balancedLow"), "hrvHi": g(hv, "baseline", "balancedUpper"),
            "hrvS": hv.get("status"),
            "sl": round(sls / 3600, 2) if sls > 0 else None,
            "slS": g(sl, "sleepScores", "overall", "value") if sls > 0 else None,
            "deep": hours("deepSleepSeconds") if sls else None,
            "rem": hours("remSleepSeconds") if sls else None,
            "light": hours("lightSleepSeconds") if sls else None,
            "awake": hours("awakeSleepSeconds") if sls else None,
            "load": round(load_day.get(k, 0), 1),
            "run": round(run_day.get(k, 0), 2),
            "ss": sports_day.get(k, []),
            "acts": acts_day.get(k, []),
            "bbMin": g(ds, "bodyBattery", "minValue"),
            "stMax": g(ds, "stress", "maxLevel"),
            "im": ((g(ds, "intensityMinutes", "moderate") or 0) + 2 * (g(ds, "intensityMinutes", "vigorous") or 0))
                  if g(ds, "intensityMinutes") else None,
            "bed": clock_ms(sl.get("sleepStartTimestampLocal")) if sls else None,
            "wake": clock_ms(sl.get("sleepEndTimestampLocal")) if sls else None,
            "slHr": round(sl["avgHeartRate"]) if sls and sl.get("avgHeartRate") else None,
            "slStress": round(sl["avgSleepStress"]) if sls and sl.get("avgSleepStress") is not None else None,
        })
        cur += timedelta(days=1)

    def rolling(key, out, win=7, minn=3):
        for i, x in enumerate(days):
            vals = [y[key] for y in days[max(0, i - win + 1): i + 1] if y[key] is not None]
            x[out] = round(sum(vals) / len(vals), 1) if len(vals) >= minn else None

    rolling("rhr", "rhr7")
    rolling("sl", "sl7")
    L = [x["load"] for x in days]
    for i, x in enumerate(days):
        x["acute"] = round(sum(L[max(0, i - 6): i + 1]))
        x["chronic"] = round(sum(L[max(0, i - 27): i + 1]) / 4) if i >= 27 else None

    # ---------- weeks (Sunday-Saturday) ----------
    ws0, wsN = week_start(d0), week_start(today)
    weeks, widx = [], {}
    w = ws0
    while w <= wsN:
        widx[w.isoformat()] = len(weeks)
        weeks.append({"s": w.isoformat(), "sp": {s[0]: {"km": 0.0, "sec": 0, "n": 0} for s in SPORTS},
                      "long": 0.0, "load": 0.0, "z": [0, 0, 0, 0, 0]})
        w += timedelta(days=7)
    for a in acts:
        wk = weeks[widx[week_start(date.fromisoformat(a["d"])).isoformat()]]
        sp = wk["sp"][a["sport"]]
        sp["km"] += a["km"]
        sp["sec"] += a["sec"]
        sp["n"] += 1
        wk["load"] += a["load"]
        for i in range(5):
            wk["z"][i] += a["z"][i]
        if a["sport"] == "Run":
            wk["long"] = max(wk["long"], a["km"])
    for wk in weeks:
        wk["long"] = round(wk["long"], 2)
        wk["load"] = round(wk["load"])
        for sp in wk["sp"].values():
            sp["km"] = round(sp["km"], 2)

    # ---------- build comparison vs the last marathon ----------
    race_date = date.fromisoformat(cfg["race"]["date"])
    marathons = [a for a in runs if a["km"] >= 42.0 and a["d"] < today.isoformat()]
    prev = marathons[-1] if marathons else None
    K = 20

    def build_series(rd):
        rws = week_start(rd)
        out = []
        for k in range(K, -1, -1):
            i = widx.get((rws - timedelta(days=7 * k)).isoformat())
            out.append(None if i is None else round(weeks[i]["sp"]["Run"]["km"], 1))
        return out

    cur_i = len(weeks) - 1
    k_now = (week_start(race_date) - wsN).days // 7
    progress = None
    build = {"K": K, "cur": build_series(race_date), "kNow": k_now}
    done4 = [weeks[i] for i in range(max(0, cur_i - 4), cur_i)]
    if prev:
        pd_ = date.fromisoformat(prev["d"])
        build["prev"] = build_series(pd_)
        build["prevLabel"] = pd_.strftime("%b %Y")
        prws = week_start(pd_)
        then4 = [weeks[widx[x]] for x in
                 ((prws - timedelta(days=7 * k)).isoformat() for k in range(k_now + 1, k_now + 5)) if x in widx]
        if then4 and done4:
            progress = {
                "k": k_now,
                "nowAvg": round(sum(x["sp"]["Run"]["km"] for x in done4) / len(done4), 1),
                "thenAvg": round(sum(x["sp"]["Run"]["km"] for x in then4) / len(then4), 1),
                "nowLong": max(x["long"] for x in done4),
                "thenLong": max(x["long"] for x in then4),
                "thenWeeks": len(then4),
            }

    # ---------- heart-rate zones, last 28 days ----------
    cut28 = (today - timedelta(days=27)).isoformat()
    z28 = [0] * 5
    for a in acts:
        if a["d"] >= cut28:
            for i in range(5):
                z28[i] += a["z"][i]
    zones_cfg = load("hr_zones.json", [])
    zc = next((z for z in zones_cfg if z.get("sport") == "DEFAULT"), zones_cfg[0] if zones_cfg else {})
    floors = [zc.get(f"zone{i}Floor") for i in range(1, 6)] + [zc.get("maxHeartRateUsed")]

    # ---------- records ----------
    rec = []

    def add(label, value, a=None, sub="", d=None):
        rec.append({"label": label, "v": value, "sub": sub,
                    "d": nice_date(d or a["d"]) if (a or d) else "", "id": a["id"] if a else None})

    for n, lab, km in [("1000", "Fastest 1 km", 1), ("5000", "Fastest 5 km", 5),
                       ("10000", "Fastest 10 km", 10), ("21098", "Fastest half", 21.0975),
                       ("42195", "Fastest marathon", 42.195)]:
        c = [(a["fs"][n], a) for a in runs if n in a["fs"]]
        if c:
            s, a = min(c, key=lambda x: x[0])
            add(lab, clock(s), a, f"{clock(s / km)} /km")
    if runs:
        a = max(runs, key=lambda x: x["km"])
        add("Longest run", f"{a['km']:.1f} km", a, clock(a["sec"]))
    if acts:
        a = max(acts, key=lambda x: x["sec"])
        add("Longest session", hm(a["sec"]), a, a["name"])
    bw = max(weeks, key=lambda x: x["sp"]["Run"]["km"])
    if bw["sp"]["Run"]["km"]:
        add("Biggest run week", f"{bw['sp']['Run']['km']:.1f} km", None,
            f"{bw['sp']['Run']['n']} runs", bw["s"])
    a = max(acts, key=lambda x: x["elev"])
    if a["elev"]:
        add("Most climbing", f"{a['elev']} m", a, a["name"])
    a = max(acts, key=lambda x: x["load"])
    if a["load"]:
        add("Hardest session (load)", f"{a['load']:.0f}", a, a["name"])
    swims = [x for x in acts if x["sport"] == "Swim"]
    if swims:
        a = max(swims, key=lambda x: x["km"])
        add("Longest swim", f"{a['km'] * 1000:,.0f} m", a, clock(a["sec"]))
    sd = [x for x in days if x["steps"]]
    if sd:
        x = max(sd, key=lambda y: y["steps"])
        add("Most steps", f"{x['steps']:,}", None, "in a day", x["d"])
    rd_ = [x for x in days if x["rhr"]]
    if rd_:
        x = min(rd_, key=lambda y: y["rhr"])
        add("Lowest resting HR", f"{x['rhr']} bpm", None, "", x["d"])
    hd = [x for x in days if x["hrv"]]
    if hd:
        x = max(hd, key=lambda y: y["hrv"])
        add("Highest HRV", f"{x['hrv']} ms", None, "overnight average", x["d"])

    fa = load("fitness_age.json", {})
    fit = None
    if fa:
        last = fa[max(fa)]
        if last.get("fitnessAge"):
            fit = {"age": round(last["fitnessAge"], 1), "real": last.get("chronologicalAge")}

    latest = [{k: a[k] for k in ("id", "d", "t", "sport", "type", "name", "km", "sec", "hr", "load", "te")}
              for a in reversed(acts[-6:])]

    week_end = date.fromisoformat(weeks[-1]["s"]) + timedelta(days=6)
    payload = {
        "title": cfg.get("title", "Training"),
        "race": cfg["race"], "goal": cfg.get("long_term_goal"),
        "asOf": today.isoformat(),
        "builtTs": int(time.time()), "builtAt": datetime.now().strftime("%d %b %Y, %H:%M"),
        "lastPull": meta.get("last_pull"),
        "weekPartial": today < week_end,
        "sports": SPORTS,
        "weeks": weeks, "days": days,
        "build": build, "progress": progress,
        "prevRace": {"d": nice_date(prev["d"]), "time": clock(prev["sec"]), "km": prev["km"], "id": prev["id"]} if prev else None,
        "zones": {"sec": z28, "floors": floors},
        "records": rec, "latest": latest, "fitness": fit,
        "totals": {s[0]: sum(1 for a in acts if a["sport"] == s[0]) for s in SPORTS},
        "since": nice_date(acts[0]["d"]),
    }
    blob = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    html = TEMPLATE.read_text(encoding="utf-8")
    html = html.replace("__TITLE__", payload["title"]).replace("__DATA__", blob)
    tmp = OUT.with_name("dashboard.html.tmp")
    tmp.write_text(html, encoding="utf-8")
    for attempt in range(10):  # swap in one go, so a phone never loads half a page
        try:
            tmp.replace(OUT)
            break
        except PermissionError:  # Windows: someone is reading it this instant
            if attempt == 9:
                raise
            time.sleep(0.2)
    print(f"Built {OUT.name}: {len(acts)} activities, {len(days)} days, {len(weeks)} weeks.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
