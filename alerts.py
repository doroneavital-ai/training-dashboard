"""Decides which phone alerts to send after each sync.

Settings live in config.json under "alerts" (or the bell button in the dashboard).
What was already sent is remembered in data/alert_state.json, so nothing repeats.

Garmin's Personal API does not offer its Training Readiness score, so "low recovery"
counts warning signs instead: HRV, sleep score, sleep length, resting HR, Body Battery.
"""
import json
from datetime import datetime, timedelta

import build
import push
from auth import DATA, read_json, write_json

CONFIG = build.ROOT / "config.json"
STATE = DATA / "alert_state.json"

# name: (default, lowest, highest); True/False settings have no range
SETTINGS = {
    "sync_minutes": (30, 10, 1440),
    "new_activity": (True,),
    "low_recovery": (True,),
    "weekly_summary": (True,),
    "sync_failure": (True,),
    "signs_needed": (2, 1, 5),
    "hrv_not_balanced": (True,),
    "sleep_score_below": (60, 0, 100),
    "sleep_hours_below": (6, 0, 12),
    "resting_hr_above_normal": (5, 1, 40),
    "body_battery_peak_below": (50, 0, 100),
    "weekly_summary_hour": (9, 0, 23),
    "failures_before_alert": (3, 1, 50),
    "quiet_from_hour": (22, 0, 23),
    "quiet_until_hour": (7, 0, 23),
}


def check_setting(name, value):
    """Return a clean value, or raise ValueError."""
    spec = SETTINGS.get(name)
    if spec is None:
        raise ValueError(f"Unknown setting: {name}")
    if isinstance(spec[0], bool):
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be on or off.")
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not spec[1] <= value <= spec[2]:
        raise ValueError(f"{name.replace('_', ' ').capitalize()} must be between {spec[1]} and {spec[2]}.")
    if name != "sleep_hours_below" and value != int(value):
        raise ValueError(f"{name.replace('_', ' ').capitalize()} must be a whole number.")
    return value


def settings():
    out = {k: v[0] for k, v in SETTINGS.items()}
    saved = read_json(CONFIG, {}).get("alerts")
    for k, v in (saved if isinstance(saved, dict) else {}).items():
        try:
            out[k] = check_setting(k, v)
        except ValueError:
            pass  # a typo in config.json falls back to the default
    return out


def save_settings(changes):
    if not isinstance(changes, dict):
        raise ValueError("Settings were not understood.")
    clean = {k: check_setting(k, v) for k, v in changes.items()}
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    cfg["alerts"] = {**settings(), **clean}
    tmp = CONFIG.with_name("config.json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(CONFIG)


def is_quiet(s, hour):
    a, b = s["quiet_from_hour"], s["quiet_until_hour"]
    return a <= hour < b if a <= b else hour >= a or hour < b


# ---------- messages ----------
def describe(a):
    sport = build.sport_of(build.g(a, "activityType", "typeKey"))
    km, sec = (a.get("distance") or 0) / 1000, a.get("duration") or 0
    bits = []
    if sport in ("Run", "Bike", "Swim") and km > 0.05:
        bits.append(f"{km:.1f} km")
    bits.append(build.hm(sec))
    if sport == "Run" and km > 0.05:
        bits.append(f"{build.clock(sec / km)} /km")
    if a.get("averageHR"):
        bits.append(f"{a['averageHR']:.0f} bpm")
    if a.get("activityTrainingLoad"):
        bits.append(f"load {a['activityTrainingLoad']:.0f}")
    return a.get("activityName") or sport, " · ".join(bits)


def recovery_signs(s, day, daily, sleep, hrv):
    """Warning signs for one day, as short phrases."""
    k = day.isoformat()
    signs = []
    status = (hrv.get(k, {}).get("status") or "").upper()
    if s["hrv_not_balanced"] and status in ("LOW", "UNBALANCED", "POOR"):
        signs.append(f"HRV {status.lower()}")
    sl = sleep.get(k, {})
    secs = sl.get("sleepTimeSeconds") or 0
    score = build.g(sl, "sleepScores", "overall", "value")
    if secs and score is not None and score < s["sleep_score_below"]:
        signs.append(f"sleep score {score}")
    if secs and secs < s["sleep_hours_below"] * 3600:
        signs.append(f"slept {build.hm(secs)}")
    rhr = build.g(daily.get(k, {}), "heartRate", "restingValue")
    past = [build.g(daily.get((day - timedelta(days=i)).isoformat(), {}), "heartRate", "restingValue")
            for i in range(1, 31)]
    past = [x for x in past if x]
    if rhr and len(past) >= 7:
        diff = rhr - sum(past) / len(past)
        if diff >= s["resting_hr_above_normal"]:
            signs.append(f"resting HR {rhr} (+{diff:.0f})")
    peak = build.g(daily.get(k, {}), "bodyBattery", "maxValue")
    if peak is not None and peak < s["body_battery_peak_below"]:
        signs.append(f"Body Battery peak {peak}")
    return signs


def weekly_text(start, acts, daily, sleep):
    days = [(start + timedelta(days=i)).isoformat() for i in range(7)]

    def totals(keys):
        rows = [a for a in acts.values() if (a.get("startTimeLocal") or "")[:10] in keys]
        runs = [a for a in rows if build.sport_of(build.g(a, "activityType", "typeKey")) == "Run"]
        return rows, sum((a.get("distance") or 0) for a in runs) / 1000
    rows, km = totals(days)
    _, before = totals([(start - timedelta(days=7 - i)).isoformat() for i in range(7)])
    secs = sum(a.get("duration") or 0 for a in rows)
    n = len(rows)
    lines = [f"Run {km:.1f} km ({km - before:+.1f} vs the week before)",
             f"{n} session{'' if n == 1 else 's'} · {build.hm(secs)}"]
    nights = [x for x in (sleep.get(k, {}).get("sleepTimeSeconds") or 0 for k in days) if x]
    rhr = [x for x in (build.g(daily.get(k, {}), "heartRate", "restingValue") for k in days) if x]
    health = ([f"Sleep {build.hm(sum(nights) / len(nights))} a night"] if nights else []) + \
             ([f"resting HR {sum(rhr) / len(rhr):.0f}"] if rhr else [])
    if health:
        lines.append(" · ".join(health))
    return "\n".join(lines)


# ---------- the check ----------
def check(ok, message="", now=None, send=push.send):
    """Run after a sync. Sends what is due and returns the titles that were sent."""
    now = now or datetime.now()
    s, st, sent = settings(), read_json(STATE, {}), []
    acts = build.load("activities.json", {})
    if "seen" not in st:  # first run: your existing history is not news
        st["seen"] = list(acts)
    quiet = is_quiet(s, now.hour)

    def deliver(title, body):
        """True when handled. With no phone subscribed there is nobody to tell, so it is dropped."""
        if not push.subscriptions():
            return True
        delivered, _ = send(title, body)
        if delivered:
            sent.append(title)
        return delivered > 0  # otherwise try again after the next sync

    if not ok:
        st["fails"] = st.get("fails", 0) + 1
        due = st["fails"] >= s["failures_before_alert"] and not st.get("fail_told")
        if s["sync_failure"] and due and not quiet:
            st["fail_told"] = deliver("Garmin sync is failing", f"{st['fails']} tries in a row. {message}"[:300])
        write_json(STATE, st)
        return sent

    st["fails"], st["fail_told"] = 0, False

    if not quiet:
        seen = set(st["seen"])
        fresh = sorted((a for i, a in acts.items() if i not in seen), key=lambda a: a.get("startTimeLocal") or "")
        if fresh:
            told = True
            if s["new_activity"]:
                if len(fresh) == 1:
                    told = deliver(*describe(fresh[0]))
                else:
                    told = deliver(f"{len(fresh)} new activities",
                                   "\n".join(": ".join(describe(a)) for a in fresh[-4:]))
            if told:
                st["seen"] = list(acts)

        today = now.date()
        daily, sleep, hrv = (build.load(f, {}) for f in ("daily.json", "sleep.json", "hrv.json"))
        # wait for last night's sleep, so the verdict is about this morning
        if st.get("recovery") != today.isoformat() and sleep.get(today.isoformat(), {}).get("sleepTimeSeconds"):
            signs = recovery_signs(s, today, daily, sleep, hrv)
            if s["low_recovery"] and len(signs) >= s["signs_needed"]:
                if deliver("Low recovery today", "Consider an easy day: " + ", ".join(signs) + "."):
                    st["recovery"] = today.isoformat()

        this_week = build.week_start(today)
        due = today > this_week or now.hour >= s["weekly_summary_hour"]
        if due and st.get("weekly") != this_week.isoformat():
            told = True
            # if the computer was off on Sunday, still send it until Tuesday
            if s["weekly_summary"] and (today - this_week).days <= 2:
                told = deliver("Your week in training", weekly_text(this_week - timedelta(days=7), acts, daily, sleep))
            if told:
                st["weekly"] = this_week.isoformat()

    write_json(STATE, st)
    return sent
