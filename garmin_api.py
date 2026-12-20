"""Tiny read-only client for Garmin's Personal API (standard library only).

The API key is read from .env.local and is never printed or logged.
"""
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
ENV_FILE = ROOT / ".env.local"
TOKEN_FILE = DATA / "token.json"

BASE = "https://personal.connectapi.garmin.com"
TOKEN_URL = BASE + "/personalapitoken-service/personal-api/personal-api-key/token"
TOKEN_MAX_AGE = 20 * 3600  # tokens last 24h; renew after 20h
UA = "garmin-dashboard/1.0 (personal use)"


class GarminError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


def read_secret(name):
    """From the environment (on GitHub) or .env.local (on this computer). None if not set."""
    if os.environ.get(name):
        return os.environ[name].strip()
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            key, _, val = line.partition("=")
            if key.strip() == name and val.strip().strip("\"'"):
                return val.strip().strip("\"'")
    return None


def _read_key():
    key = read_secret("GARMIN_PERSONAL_API_KEY")
    if not key:
        raise GarminError("The Garmin API key is not set.")
    return key


def _new_token():
    key = _read_key()
    req = urllib.request.Request(
        TOKEN_URL, data=b"", method="POST",
        headers={"Authorization": "ApiKey " + key, "User-Agent": UA, "Accept": "*/*"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8").strip()
    except urllib.error.HTTPError as e:
        raise GarminError(
            f"Garmin refused the API key (HTTP {e.code}). It may be missing, mistyped or expired.",
            e.code) from None
    except urllib.error.URLError as e:
        raise GarminError(f"Could not reach Garmin: {e.reason}") from None
    token = body
    # Be tolerant if the body is JSON or a quoted string.
    if body.startswith("{"):
        try:
            j = json.loads(body)
            token = j.get("access_token") or j.get("accessToken") or j.get("token") or ""
        except ValueError:
            pass
    token = token.strip().strip('"')
    if not token:
        raise GarminError("Garmin returned an empty token.")
    DATA.mkdir(exist_ok=True)
    TOKEN_FILE.write_text(json.dumps({"token": token, "created": time.time()}), encoding="utf-8")
    return token


def get_token(force=False):
    if not force and TOKEN_FILE.exists():
        try:
            t = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
            if time.time() - t["created"] < TOKEN_MAX_AGE and t.get("token"):
                return t["token"]
        except (ValueError, KeyError):
            pass
    return _new_token()


def get(path, retries=4):
    """GET a JSON endpoint. Retries on 429/502/503; renews token once on 401."""
    token = get_token()
    renewed = False
    attempt = 0
    while True:
        req = urllib.request.Request(
            BASE + path,
            headers={"Authorization": "Bearer " + token, "User-Agent": UA,
                     "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                if not raw.strip():
                    return None
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401 and not renewed:
                token = get_token(force=True)
                renewed = True
                continue
            if e.code in (429, 502, 503) and attempt < retries:
                attempt += 1
                time.sleep(3 * attempt)
                continue
            raise GarminError(f"HTTP {e.code} for {path.split('?')[0]}", e.code) from None
        except urllib.error.URLError as e:
            if attempt < retries:
                attempt += 1
                time.sleep(3 * attempt)
                continue
            raise GarminError(f"Network problem: {e.reason}") from None
