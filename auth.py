"""Password login for the dashboard (standard library only).

Only a salted scrypt hash of the password is stored, in data/auth.json (git-ignored).
Session tokens are random; only their SHA-256 is stored, in data/sessions.json.
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
AUTH_FILE = DATA / "auth.json"
SESSION_FILE = DATA / "sessions.json"
SESSION_DAYS = 90
MIN_LENGTH = 10
FREE_TRIES = 5        # wrong passwords before waiting starts
MAX_WAIT = 15 * 60    # seconds

_lock = threading.RLock()
_fails = {"n": 0, "until": 0.0}


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    os.replace(tmp, path)


def _hash(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 15, r=8, p=1,
                          maxmem=64 * 1024 * 1024, dklen=32)


def has_password():
    return bool(read_json(AUTH_FILE, {}).get("hash"))


def set_password(password):
    """Save a new password and sign every device out."""
    if len(password) < MIN_LENGTH:
        raise ValueError(f"Use at least {MIN_LENGTH} characters.")
    if len(password) > 200:
        raise ValueError("That password is too long.")
    salt = secrets.token_bytes(16)
    with _lock:
        write_json(AUTH_FILE, {"salt": salt.hex(), "hash": _hash(password, salt).hex()})
        write_json(SESSION_FILE, {})
        _fails.update(n=0, until=0.0)


def wait_seconds():
    return max(0, int(_fails["until"] - time.time() + 0.999))


def login(password):
    """Return a new session token, or None if the password is wrong or tries are paused."""
    with _lock:  # one check at a time, so parallel guesses cannot dodge the limit
        a = read_json(AUTH_FILE, {})
        if not a.get("hash") or wait_seconds() or len(password) > 200:
            return None
        if not hmac.compare_digest(_hash(password, bytes.fromhex(a["salt"])).hex(), a["hash"]):
            _fails["n"] += 1
            over = _fails["n"] - FREE_TRIES
            if over >= 0:
                _fails["until"] = time.time() + min(MAX_WAIT, 30 * 2 ** min(over, 10))
            return None
        _fails.update(n=0, until=0.0)
        token = secrets.token_urlsafe(32)
        now = time.time()
        s = {k: v for k, v in read_json(SESSION_FILE, {}).items() if v > now}
        s[_key(token)] = now + SESSION_DAYS * 86400
        write_json(SESSION_FILE, s)
        return token


def _key(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def valid(token):
    if not token:
        return False
    return read_json(SESSION_FILE, {}).get(_key(token), 0) > time.time()


def logout(token):
    with _lock:
        s = read_json(SESSION_FILE, {})
        if token and s.pop(_key(token), None) is not None:
            write_json(SESSION_FILE, s)
