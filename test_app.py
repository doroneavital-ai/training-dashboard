"""Checks for login, alerts and push encryption. Uses a temporary folder and made-up data.

    python test_app.py
"""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec

import alerts
import auth
import build
import push
import serve

TMP = Path(tempfile.mkdtemp())
auth.DATA = push.DATA = build.DATA = TMP
auth.AUTH_FILE, auth.SESSION_FILE = TMP / "auth.json", TMP / "sessions.json"
push.KEY_FILE, push.SUBS_FILE = TMP / "vapid.json", TMP / "subs.json"
alerts.STATE, alerts.CONFIG = TMP / "state.json", TMP / "config.json"


def put(name, obj):
    (TMP / name).write_text(json.dumps(obj), encoding="utf-8")


def activity(i, day, km=8.0):
    return {"activityId": i, "startTimeLocal": f"{day} 07:00:00", "activityName": "Morning run",
            "activityType": {"typeKey": "running"}, "distance": km * 1000, "duration": km * 330,
            "averageHR": 145, "activityTrainingLoad": 120}


class Push(unittest.TestCase):
    def test_rfc8291_example(self):
        """The official example from RFC 8291, section 5."""
        d = int.from_bytes(push.unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big")
        out = push.encrypt(b"When I grow up, I want to be a watermelon",
                           "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                           "BTBZMqHH6r4Tts7J_aSIgg", salt=push.unb64("DGv6ra1nlYgDCS1FRnbzlw"),
                           sender=ec.derive_private_key(d, ec.SECP256R1()))
        self.assertEqual(push.b64(out), "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
                         "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXP"
                         "XLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")

    def test_rejects_other_hosts(self):
        key = push.public_key()
        for url in ("https://evil.example/x", "http://web.push.apple.com/x", "https://localhost/x"):
            with self.assertRaises(ValueError):
                push.subscribe({"endpoint": url, "keys": {"p256dh": key, "auth": push.b64(b"a" * 16)}})


class Alerts(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.now = datetime(2026, 12, 16, 9, 30)  # a Wednesday
        day = self.now.date().isoformat()
        put("config.json", {"title": "T"})
        for f in ("state.json", "daily.json", "sleep.json", "hrv.json"):
            (TMP / f).unlink(missing_ok=True)
        put("activities.json", {"1": activity(1, "2026-12-08")})
        put("subs.json", [{"endpoint": "x", "keys": {}}])
        put("sleep.json", {day: {"sleepTimeSeconds": 28800, "sleepScores": {"overall": {"value": 85}}}})
        self.run_check()  # first run only learns the history
        self.sent.clear()

    def run_check(self, ok=True, now=None, works=True):
        def send(title, body):
            if works:
                self.sent.append((title, body))
            return (1, []) if works else (0, ["no connection"])
        return alerts.check(ok, "HTTP 503", now=now or self.now, send=send)

    def test_first_run_sends_nothing_old(self):
        (TMP / "state.json").unlink()
        self.run_check()
        self.assertFalse([t for t, _ in self.sent if "run" in t])

    def test_new_activity_once(self):
        put("activities.json", {"1": activity(1, "2026-12-08"), "2": activity(2, "2026-12-16")})
        self.run_check(works=False)
        self.run_check()
        self.run_check()
        self.assertEqual([t for t, _ in self.sent], ["Morning run"])
        self.assertIn("8.0 km · 44m · 5:30 /km", self.sent[0][1])

    def test_quiet_hours_delay(self):
        put("activities.json", {"1": activity(1, "2026-12-08"), "2": activity(2, "2026-12-16")})
        self.run_check(now=self.now.replace(hour=23))
        self.assertEqual(self.sent, [])
        self.run_check(now=self.now + timedelta(days=1))
        self.assertEqual(self.sent[0][0], "Morning run")

    def test_low_recovery_needs_enough_signs(self):
        day = self.now.date().isoformat()
        put("sleep.json", {day: {"sleepTimeSeconds": 18000, "sleepScores": {"overall": {"value": 80}}}})
        self.run_check()
        self.assertEqual(self.sent, [])
        put("hrv.json", {day: {"status": "LOW"}})
        self.run_check()
        self.run_check()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("HRV low, slept 5h 00m", self.sent[0][1])

    def test_threshold_change(self):
        alerts.save_settings({"signs_needed": 1, "sleep_score_below": 90})
        self.run_check()
        self.assertEqual(self.sent[0][0], "Low recovery today")
        self.assertEqual(json.loads((TMP / "config.json").read_text())["title"], "T")
        for bad in ({"signs_needed": 9}, {"nope": 1}, {"new_activity": 1}, {"sync_minutes": "5"}):
            with self.assertRaises(ValueError):
                alerts.save_settings(bad)

    def test_weekly(self):
        sunday = datetime(2026, 12, 20, 8, 0)
        self.run_check(now=sunday)
        self.assertEqual(self.sent, [])
        for h in (9, 10):
            self.run_check(now=sunday.replace(hour=h))
        self.assertEqual([t for t, _ in self.sent], ["Your week in training"])
        self.assertIn("Run 0.0 km (-8.0 vs the week before)", self.sent[0][1])

    def test_failure_once_per_outage(self):
        for _ in range(5):
            self.run_check(ok=False)
        self.assertEqual([t for t, _ in self.sent], ["Garmin sync is failing"])
        self.run_check()
        for _ in range(3):
            self.run_check(ok=False)
        self.assertEqual(len(self.sent), 2)


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        cls.port = cls.srv.server_address[1]
        serve.HOSTS = {f"localhost:{cls.port}"}
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        for f in ("auth.json", "sessions.json"):
            (TMP / f).unlink(missing_ok=True)
        auth._fails.update(n=0, until=0.0)

    def req(self, path, body=None, host="pc.tail1.ts.net", **headers):
        class Stay(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a):
                return None
        h = {"Host": host, **{k.replace("_", "-"): v for k, v in headers.items()}}
        if body is not None:
            h.setdefault("X-Dashboard", "1")
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=h,
                                   data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.build_opener(Stay).open(r) as x:
                return x.status, x.headers
        except urllib.error.HTTPError as e:
            return e.code, e.headers

    def test_remote_needs_login(self):
        self.assertEqual(self.req("/")[0], 303)
        for p in ("/coach_export.md", "/api/status", "/api/settings", "/.env.local", "/data/auth.json"):
            self.assertEqual(self.req(p)[0], 401, p)
        for p in ("/api/refresh", "/api/export", "/api/settings", "/api/push/subscribe", "/api/push/test"):
            self.assertEqual(self.req(p, {})[0], 401, p)
        for p in serve.PUBLIC:
            self.assertEqual(self.req(p)[0], 200, p)

    def test_local_cannot_be_faked(self):
        local = f"localhost:{self.port}"
        self.assertEqual(self.req("/api/status", host=local)[0], 200)
        self.assertEqual(self.req("/api/status", host=local, X_Forwarded_For="100.1.1.1")[0], 403)
        self.assertEqual(self.req("/api/status", host="evil.example")[0], 403)
        self.assertEqual(self.req("/api/password", {"password": "x" * 12})[0], 403)
        self.assertEqual(self.req("/api/password", {"password": "x" * 12}, host=local, Origin="https://evil.example")[0], 403)

    def test_login_logout(self):
        self.assertEqual(self.req("/api/login", {"password": ""})[0], 409)
        auth.set_password("correct horse")
        self.assertNotIn("correct", (TMP / "auth.json").read_text())
        self.assertEqual(self.req("/api/login", {"password": "wrong"})[0], 401)
        code, h = self.req("/api/login", {"password": "correct horse"})
        self.assertEqual(code, 200)
        for flag in ("HttpOnly", "Secure", "SameSite=Lax"):
            self.assertIn(flag, h["Set-Cookie"])
        cookie = h["Set-Cookie"].split(";")[0]
        self.assertEqual(self.req("/api/status", Cookie=cookie)[0], 200)
        self.assertEqual(self.req("/.env.local", Cookie=cookie)[0], 404)
        self.assertEqual(self.req("/data/auth.json", Cookie=cookie)[0], 404)
        self.assertEqual(self.req("/api/settings", {"signs_needed": 2}, Cookie=cookie, X_Dashboard="0")[0], 403)
        self.assertEqual(self.req("/api/logout", {}, Cookie=cookie)[0], 200)
        self.assertEqual(self.req("/api/status", Cookie=cookie)[0], 401)

    def test_guessing_is_slowed(self):
        auth.set_password("correct horse")
        codes = [self.req("/api/login", {"password": "no"})[0] for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])
        self.assertEqual(self.req("/api/login", {"password": "correct horse"})[0], 429)


if __name__ == "__main__":
    unittest.main()
