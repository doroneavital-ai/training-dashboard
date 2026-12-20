"""Download your Garmin history into data/ as JSON.

    python pull.py          -> last 12 months (first run), then only what's new
    python pull.py --full   -> your full history (takes a few more minutes)

Re-running only fetches new data. Read-only: nothing in Garmin is changed.
"""
import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta

from garmin_api import DATA, GarminError, get

PAUSE = 0.35          # seconds between calls
OVERLAP_DAYS = 3      # re-fetch the last few days (today's data fills in later)
META_FILE = DATA / "meta.json"


# ---------- small helpers ----------
def load(name, default):
    p = DATA / name
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return default


def save(name, obj):
    p = DATA / name
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
    tmp.replace(p)


def d2s(d):
    return d.isoformat()


def s2d(s):
    return date.fromisoformat(s[:10])


def bar(label, frac, extra=""):
    frac = max(0.0, min(1.0, frac))
    n = int(frac * 24)
    sys.stdout.write(f"\r  {label:<16} [{'#' * n}{'-' * (24 - n)}] {frac * 100:5.1f}%  {extra:<28}")
    sys.stdout.flush()


def done_line(label, msg):
    sys.stdout.write(f"\r  {label:<16} {msg:<70}\n")
    sys.stdout.flush()


def call(path):
    time.sleep(PAUSE)
    try:
        return get(path)
    except GarminError as e:
        if e.status in (204, 404):
            return None
        raise


# ---------- date-range datasets ----------
def fetch_split(fetch, a, b, out):
    """fetch(a, b) -> list of records. On HTTP 500 (response too big) halve the range."""
    try:
        out.extend(fetch(a, b) or [])
    except GarminError as e:
        if e.status != 500:
            raise
        if a >= b:
            return  # a single day that fails: skip it, never crash
        mid = a + (b - a) // 2
        fetch_split(fetch, a, mid, out)
        fetch_split(fetch, mid + timedelta(days=1), b, out)


def pull_ranges(label, filename, fetch, date_key, chunk, start, today, meta):
    store = load(filename, {})
    m = meta.setdefault(filename, {})
    ranges = []
    if not m.get("from"):
        ranges.append((start, today))
    else:
        f, t = s2d(m["from"]), s2d(m["to"])
        if start < f:
            ranges.append((start, f - timedelta(days=1)))
        ranges.append((max(start, t - timedelta(days=OVERLAP_DAYS)), today))
    total = sum((b - a).days + 1 for a, b in ranges) or 1
    covered = 0
    before = len(store)
    for a, b in ranges:
        cur = a
        while cur <= b:
            end = min(b, cur + timedelta(days=chunk - 1))
            bar(label, covered / total, f"{d2s(cur)} .. {d2s(end)}")
            recs = []
            fetch_split(fetch, cur, end, recs)
            for r in recs:
                k = r.get(date_key) if isinstance(r, dict) else None
                if k:
                    store[k[:10]] = r
            covered += (end - cur).days + 1
            cur = end + timedelta(days=1)
            save(filename, store)
    m["from"] = d2s(min(start, s2d(m["from"])) if m.get("from") else start)
    m["to"] = d2s(today)
    save(filename, store)
    done_line(label, f"{len(store)} days stored ({len(store) - before:+d} new)")
    return store


# ---------- activities ----------
def pull_activities(cutoff, full, meta):
    """Newest first, 20 per page. Stop at known activities unless we're backfilling."""
    store = load("activities.json", {})
    m = meta.setdefault("activities.json", {})
    have_from = m.get("from")  # "all" or a date string
    backfill = (not store) or (full and have_from != "all") or \
               (not full and have_from not in (None, "all") and cutoff < s2d(have_from))
    before = len(store)
    start = 0
    pages = 0
    while True:
        bar("Activities", min(0.95, pages / 60), f"{len(store)} so far")
        page = fetch_page(start, 20)
        pages += 1
        hit_known = False
        reached_cutoff = False
        for a in page:
            aid = str(a.get("activityId"))
            if aid in store:
                hit_known = True
            day = (a.get("startTimeLocal") or "")[:10]
            if cutoff and day and s2d(day) < cutoff:
                reached_cutoff = True
                continue
            store[aid] = a
        save("activities.json", store)
        if len(page) < 20 or reached_cutoff or (hit_known and not backfill):
            break
        start += 20
    if full:
        m["from"] = "all"
    elif have_from != "all":
        m["from"] = d2s(min(cutoff, s2d(have_from)) if have_from else cutoff)
    done_line("Activities", f"{len(store)} stored ({len(store) - before:+d} new)")
    return store


def fetch_page(start, limit):
    path = f"/activitylist-service/activities/search/activities?start={start}&limit={limit}"
    try:
        return call(path) or []
    except GarminError as e:
        if e.status != 500 or limit <= 1:
            if e.status == 500:
                return []  # one unreadable activity: skip it
            raise
        half = limit // 2
        first = fetch_page(start, half)
        if len(first) < half:
            return first
        return first + fetch_page(start + half, limit - half)


# ---------- main ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="download your full history")
    args = ap.parse_args()

    DATA.mkdir(exist_ok=True)
    meta = load("meta.json", {})
    today = date.today()
    full = args.full or meta.get("mode") == "full"
    default_start = today - timedelta(days=365)

    print(f"Pulling Garmin data ({'full history' if full else 'last 12 months'})...\n")
    t0 = time.time()
    try:
        acts = pull_activities(None if full else default_start, full, meta)
        if full:
            days = [s2d(a["startTimeLocal"]) for a in acts.values() if a.get("startTimeLocal")]
            # the watch often records daily data a little before the first activity
            start = (min(days) - timedelta(days=14)) if days else default_start
        else:
            start = s2d(meta["start"]) if meta.get("start") else default_start
        meta["mode"] = "full" if full else meta.get("mode", "12m")
        meta["start"] = d2s(start)
        save("meta.json", meta)

        pull_ranges("Daily summaries", "daily.json",
                    lambda a, b: (call(f"/usersummary-service/v2/dailysummaries?startDate={a}&endDate={b}") or {}).get("data"),
                    "calendarDate", 60, start, today, meta)
        save("meta.json", meta)
        pull_ranges("Sleep", "sleep.json",
                    lambda a, b: call(f"/sleep-service/sleep/dailySleepSummariesByDate?startDate={a}&endDate={b}"),
                    "calendarDate", 31, start, today, meta)
        save("meta.json", meta)
        pull_ranges("HRV", "hrv.json",
                    lambda a, b: (call(f"/hrv-service/hrv/daily/{a}/{b}") or {}).get("hrvSummaries"),
                    "calendarDate", 365, start, today, meta)
        save("meta.json", meta)
        pull_ranges("Weight", "weight.json",
                    lambda a, b: (call(f"/weight-service/weight/range/{a}/{b}") or {}).get("dailyWeightSummaries"),
                    "summaryDate", 365, start, today, meta)
        save("meta.json", meta)

        fa = load("fitness_age.json", {})
        r = call(f"/fitnessage-service/fitnessage/v2/{d2s(today)}")
        if r:
            fa[d2s(today)] = r
            save("fitness_age.json", fa)
        done_line("Fitness age", "updated" if r else "not available")
        z = call("/biometric-service/heartRateZones/v2")
        if z:
            save("hr_zones.json", z)
        done_line("HR zones", "updated" if z else "not available")
    except GarminError as e:
        print(f"\n\nStopped: {e}")
        print("Everything downloaded so far is saved. Run it again to continue.")
        sys.exit(1)

    meta["last_pull"] = datetime.now().isoformat(timespec="seconds")
    save("meta.json", meta)

    # ---- summary ----
    acts = load("activities.json", {})
    daily, sleep = load("daily.json", {}), load("sleep.json", {})
    hrv, weight = load("hrv.json", {}), load("weight.json", {})
    nights = sum(1 for v in sleep.values() if (v.get("sleepTimeSeconds") or 0) > 0)
    real_days = sum(1 for v in daily.values()
                    if ((v.get("movement") or {}).get("steps") or {}).get("value"))
    adays = sorted((a.get("startTimeLocal") or "")[:10] for a in acts.values() if a.get("startTimeLocal"))
    print(f"\nDone in {time.time() - t0:.0f}s.")
    print(f"  Activities: {len(acts)}" + (f"  ({adays[0]} to {adays[-1]})" if adays else ""))
    print(f"  Days with daily data: {real_days}  ({meta['start']} to {d2s(today)})")
    print(f"  Nights of sleep: {nights}")
    print(f"  HRV readings: {sum(1 for v in hrv.values() if v.get('lastNightAvg'))}")
    print(f"  Weigh-ins: {len(weight)}")


if __name__ == "__main__":
    main()
