"""Runs the dashboard on GitHub, with everything personal encrypted.

    python cloud.py password    make a dashboard password (saved in git-ignored files, never shown)
    python cloud.py seed        encrypt this computer's data into state.enc, to start the cloud copy
    python cloud.py run         one sync: pull, build, alerts, write site/ and state.enc

The project is public, so: the data and the finished page are AES-256-GCM encrypted with a key
made from the password, and the log (also public) never contains data or Garmin's messages.
"""
import base64
import gzip
import io
import json
import os
import re
import secrets
import shutil
import sys
import tarfile
import time
from datetime import date, timedelta
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

import alerts
import push
from garmin_api import read_secret

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
SITE = ROOT / "site"
STATE = ROOT / "state.enc"
SHELL = ROOT / "static" / "cloud.html"
SALT = b"garmin-dashboard/v1"  # fixed, so the phone can remember the key; the password is random
ROUNDS = 600_000
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes such as l/1 or o/0
STATE_FILES = ("activities.json", "daily.json", "sleep.json", "hrv.json", "weight.json", "fitness_age.json",
               "hr_zones.json", "meta.json", "alert_state.json", "vapid.json", "push_subs.json", "applied.json")
KEEP_DETAIL_DAYS = 10


class CloudError(Exception):
    """Message is safe to show in a public log."""


# ---------- encryption ----------
def make_key(password):
    clean = re.sub(r"[\s-]", "", password).lower()
    if len(clean) < 16:
        raise CloudError("The dashboard password is missing or too short.")
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=SALT, iterations=ROUNDS).derive(clean.encode())


def seal(key, plain, purpose):
    iv = os.urandom(12)
    return iv + AESGCM(key).encrypt(iv, plain, purpose)


def unseal(key, blob, purpose):
    try:
        return AESGCM(key).decrypt(blob[:12], blob[12:], purpose)
    except (InvalidTag, ValueError):
        raise CloudError("Could not decrypt: the password does not match this data.") from None


# ---------- state (data + settings) ----------
def recent_details():
    cut = (date.today() - timedelta(days=KEEP_DETAIL_DAYS)).isoformat()
    acts = json.loads((DATA / "activities.json").read_text(encoding="utf-8"))
    ids = {i for i, a in acts.items() if (a.get("startTimeLocal") or "") >= cut}
    return [f for f in (DATA / "details").glob("*.json") if f.stem in ids]


def save_state(key):
    files = [DATA / n for n in STATE_FILES if (DATA / n).exists()] + recent_details() + [ROOT / "config.json"]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for f in files:
            tar.add(f, arcname=f.relative_to(ROOT).as_posix())
    STATE.write_bytes(seal(key, buf.getvalue(), b"state"))


def load_state(key):
    if not STATE.exists():
        raise CloudError("The encrypted data file is missing.")
    with tarfile.open(fileobj=io.BytesIO(unseal(key, STATE.read_bytes(), b"state")), mode="r:gz") as tar:
        tar.extractall(ROOT, filter="data")


# ---------- requests from the phone ----------
def apply_command(key, text):
    """Returns the request's id once it has been carried out."""
    try:
        cmd = json.loads(unseal(key, base64.b64decode(text, validate=True), b"command"))
        cid, kind = str(cmd["id"])[:40], cmd["type"]
    except (ValueError, KeyError, TypeError, CloudError):
        raise CloudError("A request from the phone could not be read.") from None
    try:
        if kind == "subscribe":
            push.subscribe(cmd["sub"])
        elif kind == "unsubscribe":
            push.unsubscribe(str(cmd["endpoint"]))
        elif kind == "settings":
            alerts.save_settings(cmd["settings"])
        elif kind == "test":
            push.send("Test alert", "Alerts from your dashboard work on this device.", only=str(cmd["endpoint"]))
        elif kind != "refresh":
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise CloudError("A request from the phone was not valid.") from None
    return cid


# ---------- the page ----------
def write_site(key, sync, applied):
    payload = {
        "html": (ROOT / "dashboard.html").read_text(encoding="utf-8"),
        "export": (ROOT / "coach_export.md").read_text(encoding="utf-8") if (ROOT / "coach_export.md").exists() else "",
        "sync": sync, "applied": applied, "settings": alerts.settings(), "key": push.public_key(),
        "endpoints": [s["endpoint"] for s in push.subscriptions()],
        "repo": os.environ.get("GITHUB_REPOSITORY", ""), "token": os.environ.get("REFRESH_TOKEN", ""),
    }
    shutil.rmtree(SITE, ignore_errors=True)
    SITE.mkdir()
    packed = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    (SITE / "dashboard.enc").write_bytes(seal(key, packed, b"page"))
    shell = SHELL.read_text(encoding="utf-8").replace("__SALT__", SALT.decode()).replace("__ROUNDS__", str(ROUNDS))
    (SITE / "index.html").write_text(shell, encoding="utf-8")
    for f in (ROOT / "static").iterdir():
        if f.name not in ("login.html", "cloud.html"):
            shutil.copy(f, SITE / f.name)


def run():
    import serve  # its job runner captures all script output, so nothing reaches the public log
    key = make_key(read_secret("DASH_PASSWORD") or "")
    load_state(key)
    applied_file = DATA / "applied.json"
    applied = push.read_json(applied_file, [])
    problem = None
    if os.environ.get("DASH_COMMAND"):
        try:
            applied = (applied + [apply_command(key, os.environ["DASH_COMMAND"])])[-20:]
            push.write_json(applied_file, applied)
        except CloudError as e:
            problem = e  # still do the normal sync

    ok, msg = serve.run_job("export")
    if not ok:  # show the data we already have, with a notice
        serve.JOBS["rebuild"] = ["build.py"]
        rebuilt, _ = serve.run_job("rebuild")
        if not rebuilt:
            raise CloudError("The page could not be built.")
    try:
        alerts.check(ok, "" if ok else msg)
    except Exception as e:  # an alert problem must not stop the page
        problem = problem or CloudError(f"Alerts could not run ({type(e).__name__}).")
    msg = msg.replace(" Coach export ready.", "")
    write_site(key, {"at": time.time(), "ok": ok, "message": msg}, applied)
    save_state(key)
    code = re.search(r"HTTP \d{3}", msg)
    print("Garmin sync: " + ("ok" if ok else "failed" + (f" ({code.group()})" if code else "")))
    if problem:
        print(problem)


# ---------- one-time setup on this computer ----------
def new_password():
    env = ROOT / ".env.local"
    if read_secret("DASH_PASSWORD"):
        print("A dashboard password already exists. Nothing changed.")
        return
    word = "".join(secrets.choice(LETTERS) for _ in range(20))
    shown = "-".join(word[i:i + 4] for i in range(0, 20, 4))
    old = env.read_text(encoding="utf-8")
    with env.open("a", encoding="utf-8") as f:
        f.write(("" if old.endswith("\n") else "\n") + f"DASH_PASSWORD={shown}\n")
    (ROOT / "dashboard-password.txt").write_text(
        f"Your dashboard password:\n\n{shown}\n\nSave it in your iPhone's Passwords app, then delete this file.\n"
        "Capital letters, spaces and dashes do not matter.\n", encoding="utf-8")
    print("Password created and saved in dashboard-password.txt.")


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if action == "run":
            run()
        elif action == "password":
            new_password()
        elif action == "seed":
            save_state(make_key(read_secret("DASH_PASSWORD") or ""))
            print(f"Wrote state.enc ({STATE.stat().st_size // 1024} KB, encrypted).")
        else:
            print(__doc__)
    except CloudError as e:
        print(f"Stopped: {e}")
        return 1
    except Exception as e:  # a full error report could quote data
        print(f"Stopped: unexpected {type(e).__name__}.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
