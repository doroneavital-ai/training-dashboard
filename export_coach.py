"""Write coach_export.md: the last 6 weeks in compact Markdown for a coach.

    python export_coach.py

Sections: daily recovery lines, a sessions table, a weekly summary.
Fields with no data are left out (never printed as empty/None).
"""
import json
import sys
from collections import defaultdict
from datetime import date, timedelta

from build import DATA, ROOT, g, load, sport_of, week_start
from coach_week import section

OUT = ROOT / "coach_export.md"
WEEKS = 6


def dur(s):
    s = int(round(s or 0))
    h, m, x = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{x:02d}" if h else f"{m}:{x:02d}"


def hm(s):
    m = int(round((s or 0) / 60))
    return f"{m // 60}h{m % 60:02d}" if m >= 60 else f"{m}m"


def pace(a, sport):
    d, t = a.get("distance") or 0, a.get("duration") or 0
    if d < 50 or t <= 0:
        return None
    if sport == "Run" or sport == "Other" and d >= 1000:
        return f"{dur(t / (d / 1000))}/km"
    if sport == "Swim":
        return f"{dur(t / (d / 100))}/100m"
    if sport == "Bike":
        return f"{d / 1000 / (t / 3600):.1f} km/h"
    return None


def dist(a, sport):
    d = a.get("distance") or 0
    if d < 50 or sport == "Gym" or (sport == "Other" and d < 1000):
        return None
    return f"{d:,.0f} m" if sport == "Swim" else f"{d / 1000:.2f} km"


def main():
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    daily, sleep, hrv = load("daily.json", {}), load("sleep.json", {}), load("hrv.json", {})
    acts_raw = load("activities.json", {})
    if not acts_raw and not daily:
        print("No data yet - run pull.py first.")
        return 1

    today = date.today()
    start = today - timedelta(days=WEEKS * 7 - 1)
    s_iso, t_iso = start.isoformat(), today.isoformat()

    acts = sorted((a for a in acts_raw.values()
                   if s_iso <= (a.get("startTimeLocal") or "")[:10] <= t_iso),
                  key=lambda a: a["startTimeLocal"])

    race = date.fromisoformat(cfg["race"]["date"])
    out = [f"# Training export · {start:%d %b} – {today:%d %b %Y}",
           f"{cfg['race']['name']} {race:%d %b %Y} ({(race - today).days} days). "
           f"Units: km, min/km, bpm, m. Weeks run Sun–Sat. Missing values are omitted."]

    # ---- last 7 days, everything available ----
    out += section(today, acts_raw, daily, sleep, hrv)
    out += ["", "---", "", f"# Last {WEEKS} weeks overview"]

    # ---- (a) daily ----
    out += ["", "## Daily recovery",
            "date · sleep h (score) · RHR · HRV ms · Body Battery max/min · steps"]
    lines, empty = [], []

    def flush():
        if empty:
            a, b = empty[0], empty[-1]
            lines.append(f"- {a:%a %d %b}: no watch data" if a == b else
                         f"- {a:%a %d %b} – {b:%a %d %b}: no watch data ({len(empty)} days)")
            empty.clear()

    d = start
    while d <= today:
        k = d.isoformat()
        ds, sl, hv = daily.get(k, {}), sleep.get(k, {}), hrv.get(k, {})
        parts = []
        sls = sl.get("sleepTimeSeconds") or 0
        if sls > 0:
            sc = g(sl, "sleepScores", "overall", "value")
            parts.append(f"sleep {sls / 3600:.1f}h" + (f" ({sc})" if sc else ""))
        rhr = g(ds, "heartRate", "restingValue")
        if rhr:
            parts.append(f"RHR {rhr}")
        if hv.get("lastNightAvg"):
            parts.append(f"HRV {hv['lastNightAvg']}")
        bmx, bmn = g(ds, "bodyBattery", "maxValue"), g(ds, "bodyBattery", "minValue")
        if bmx is not None and bmn is not None:
            parts.append(f"BB {bmx}/{bmn}")
        elif bmx is not None:
            parts.append(f"BB max {bmx}")
        steps = g(ds, "movement", "steps", "value")
        if steps:
            parts.append(f"{steps:,} steps")
        if parts:
            flush()
            lines.append(f"- {d:%a %d %b}: " + " · ".join(parts))
        else:
            empty.append(d)
        d += timedelta(days=1)
    flush()
    out += lines

    # ---- (b) sessions ----
    out += ["", "## Sessions"]
    if acts:
        out += ["| Date | Type | Dist | Time | Pace | HR avg/max | Elev |",
                "|---|---|---|---|---|---|---|"]
        for a in acts:
            k = (g(a, "activityType", "typeKey") or "other")
            sp = sport_of(k)
            avg, mx = a.get("averageHR"), a.get("maxHR")
            hr = f"{avg:.0f}/{mx:.0f}" if avg and mx else (f"{avg:.0f}" if avg else "")
            el = a.get("elevationGain")
            cells = [a["startTimeLocal"][:10] + " " + a["startTimeLocal"][11:16],
                     k.replace("_", " "),
                     dist(a, sp) or "",
                     dur(a.get("duration")),
                     pace(a, sp) or "",
                     hr,
                     f"{el:.0f} m" if el and el >= 1 else ""]
            out.append("| " + " | ".join(cells) + " |")
    else:
        out.append("No sessions in this period.")

    # ---- (c) weekly ----
    out += ["", "## Weekly summary",
            "| Week (Sun) | km | Run km | Time | Sessions |",
            "|---|---|---|---|---|"]
    weeks = defaultdict(lambda: {"km": 0.0, "run": 0.0, "sec": 0, "n": defaultdict(int)})
    for a in acts:
        ws = week_start(date.fromisoformat(a["startTimeLocal"][:10]))
        k = (g(a, "activityType", "typeKey") or "other")
        sp = sport_of(k)
        w = weeks[ws]
        km = (a.get("distance") or 0) / 1000
        if dist(a, sp):
            w["km"] += km
        if sp == "Run":
            w["run"] += km
        w["sec"] += a.get("duration") or 0
        w["n"][sp] += 1
    ws = week_start(start)
    while ws <= today:
        w = weeks.get(ws)
        label = f"{ws:%d %b}" + (" (so far)" if ws + timedelta(days=6) > today else "") \
            + (" (partial)" if ws < start else "")
        if w:
            sess = sum(w["n"].values())
            mix = ", ".join(f"{n} {s.lower()}" for s, n in sorted(w["n"].items(), key=lambda x: -x[1]))
            out.append(f"| {label} | {w['km']:.1f} | {w['run']:.1f} | {hm(w['sec'])} | {sess} ({mix}) |")
        else:
            out.append(f"| {label} | 0 | 0 | 0m | 0 |")
        ws += timedelta(days=7)

    OUT.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"Wrote {OUT.name}: {WEEKS * 7} days, {len(acts)} sessions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
