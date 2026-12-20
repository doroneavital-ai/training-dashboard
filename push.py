"""Encrypted phone notifications (Web Push: RFC 8291 encryption, RFC 8292 VAPID).

The text is encrypted on this computer and only the subscribed phone can read it;
Apple / Google just relay it. Keys and subscriptions live in data/ (git-ignored).
"""
import base64
import json
import os
import ssl
import struct
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import certifi
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from auth import DATA, read_json, write_json

KEY_FILE = DATA / "vapid.json"
SUBS_FILE = DATA / "push_subs.json"
CONTACT = "mailto:garmin-dashboard@example.com"  # generic on purpose: no personal details
HOSTS = ("web.push.apple.com", "fcm.googleapis.com", "updates.push.services.mozilla.com")
HOST_SUFFIXES = (".push.apple.com", ".notify.windows.com")
# Windows does not always have Apple's root certificate, so add the standard bundle
TLS = ssl.create_default_context()
TLS.load_verify_locations(certifi.where())
_lock = threading.RLock()


def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _raw(public_key):
    return public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def _vapid():
    with _lock:
        d = read_json(KEY_FILE, {})
        if not d.get("private"):
            n = ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value
            d = {"private": b64(n.to_bytes(32, "big"))}
            write_json(KEY_FILE, d)
    return ec.derive_private_key(int.from_bytes(unb64(d["private"]), "big"), ec.SECP256R1())


def public_key():
    return b64(_raw(_vapid().public_key()))


def _hkdf(salt, ikm, info, length):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(plain, p256dh, auth, salt=None, sender=None):
    """One aes128gcm record. salt and sender are only passed in by the test."""
    salt = salt or os.urandom(16)
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    ua_raw, as_raw = unb64(p256dh), _raw(sender.public_key())
    shared = sender.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_raw))
    ikm = _hkdf(unb64(auth), shared, b"WebPush: info\0" + ua_raw + as_raw, 32)
    key = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12)
    return salt + struct.pack("!IB", 4096, len(as_raw)) + as_raw + AESGCM(key).encrypt(nonce, plain + b"\x02", None)


def _authorization(endpoint):
    u = urlsplit(endpoint)
    enc = lambda o: b64(json.dumps(o, separators=(",", ":")).encode())
    body = enc({"typ": "JWT", "alg": "ES256"}) + "." + enc(
        {"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": CONTACT})
    r, s = decode_dss_signature(_vapid().sign(body.encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={body}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={public_key()}"


# ---------- subscriptions ----------
def subscriptions():
    return read_json(SUBS_FILE, [])


def subscribe(sub):
    """Validate and store a browser's subscription. Only real push services are accepted."""
    try:
        endpoint, keys = sub["endpoint"], sub["keys"]
        u = urlsplit(endpoint)
        host = u.hostname or ""
        ok = (u.scheme == "https" and u.port in (None, 443) and len(endpoint) < 2000
              and (host in HOSTS or host.endswith(HOST_SUFFIXES))
              and len(unb64(keys["auth"])) == 16)
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(keys["p256dh"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        ok = False
    if not ok:
        raise ValueError("This browser's notification address was not recognised.")
    with _lock:
        subs = [s for s in subscriptions() if s["endpoint"] != endpoint]
        subs.append({"endpoint": endpoint, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}})
        write_json(SUBS_FILE, subs[-10:])


def unsubscribe(endpoint):
    with _lock:
        write_json(SUBS_FILE, [s for s in subscriptions() if s["endpoint"] != endpoint])


# ---------- sending ----------
def _send_one(sub, payload):
    """Return (status, reason). Status 0 means the network was not available."""
    req = urllib.request.Request(
        sub["endpoint"], method="POST",
        data=encrypt(payload, sub["keys"]["p256dh"], sub["keys"]["auth"]),
        headers={"Authorization": _authorization(sub["endpoint"]), "Content-Encoding": "aes128gcm",
                 "Content-Type": "application/octet-stream", "TTL": "86400", "Urgency": "high"})
    try:
        with urllib.request.urlopen(req, timeout=20, context=TLS) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, e.read(300).decode("utf-8", "replace")
    except OSError as e:
        return 0, str(getattr(e, "reason", e))


def send(title, body, only=None):
    """Send to every subscribed device (or one endpoint). Returns (delivered, errors)."""
    payload = json.dumps({"title": title[:120], "body": body[:800]}, ensure_ascii=False).encode("utf-8")
    delivered, errors = 0, []
    for sub in subscriptions():
        if only and sub["endpoint"] != only:
            continue
        status, reason = _send_one(sub, payload)
        if 200 <= status < 300:
            delivered += 1
        elif status in (404, 410):
            unsubscribe(sub["endpoint"])  # the app was removed from that phone
            errors.append("that device is no longer registered")
        else:
            errors.append(f"HTTP {status} {reason}".strip() if status else f"no connection ({reason})")
    return delivered, errors
