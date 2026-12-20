"""Checks for the encrypted cloud version. Uses a temporary folder and made-up data.

    python test_cloud.py
"""
import base64
import contextlib
import gzip
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import alerts
import build
import cloud
import push
import serve
from test_app import activity

PASSWORD = "Abcd-efgh-jkmn-pqrs-2345"


class Cloud(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        data = self.root / "data"
        (data / "details").mkdir(parents=True)
        shutil.copytree(cloud.SHELL.parent, self.root / "static")
        cloud.ROOT, cloud.DATA, cloud.SITE, cloud.STATE = self.root, data, self.root / "site", self.root / "state.enc"
        build.DATA = push.DATA = alerts.DATA = data
        push.KEY_FILE, push.SUBS_FILE = data / "vapid.json", data / "push_subs.json"
        alerts.STATE, alerts.CONFIG = data / "alert_state.json", self.root / "config.json"
        self.put("config.json", {"title": "SECRET-TITLE"})
        self.put("data/activities.json", {"1": activity(1, "2026-12-08")})
        self.put("data/token.json", {"token": "SECRET-TOKEN"})
        self.put("data/auth.json", {"hash": "x"})
        (self.root / "dashboard.html").write_text("SECRET-PAGE", encoding="utf-8")
        os.environ.update(DASH_PASSWORD=PASSWORD, GITHUB_REPOSITORY="me/repo")
        os.environ.pop("DASH_COMMAND", None)
        self.key = cloud.make_key(PASSWORD)
        cloud.save_state(self.key)
        self.jobs = []
        self.result = (True, "Updated: 3 new nights. Coach export ready.")
        serve.run_job = lambda name: (self.jobs.append(name), self.result if name == "export" else (True, ""))[1]

    def put(self, name, obj):
        (self.root / name).write_text(json.dumps(obj), encoding="utf-8")

    def run_cloud(self):
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            cloud.run()
        return log.getvalue()

    def page(self):
        return json.loads(gzip.decompress(cloud.unseal(self.key, (self.root / "site/dashboard.enc").read_bytes(), b"page")))

    def command(self, **cmd):
        os.environ["DASH_COMMAND"] = base64.b64encode(
            cloud.seal(self.key, json.dumps(cmd).encode(), b"command")).decode()

    def test_password_typing_is_forgiving_but_not_wrong(self):
        self.assertEqual(self.key, cloud.make_key("abcdEFGHjkmn pqrs2345"))
        with self.assertRaises(cloud.CloudError):
            cloud.unseal(cloud.make_key("abcdefghjkmnpqrs2346"), cloud.STATE.read_bytes(), b"state")
        with self.assertRaises(cloud.CloudError):
            cloud.make_key("")

    def test_state_roundtrip_without_logins_or_tokens(self):
        shutil.rmtree(self.root / "data")
        (self.root / "config.json").unlink()
        cloud.load_state(self.key)
        self.assertTrue((self.root / "data/activities.json").exists())
        self.assertTrue((self.root / "config.json").exists())
        self.assertFalse((self.root / "data/token.json").exists())
        self.assertFalse((self.root / "data/auth.json").exists())

    def test_nothing_readable_is_published(self):
        log = self.run_cloud()
        self.assertEqual(log, "Garmin sync: ok\n")
        for f in list((self.root / "site").iterdir()) + [cloud.STATE]:
            self.assertNotIn(b"SECRET", f.read_bytes(), f.name)
        self.assertEqual(self.page()["html"], "SECRET-PAGE")
        self.assertEqual({f.name for f in (self.root / "site").iterdir()},
                         {"index.html", "dashboard.enc", "sw.js", "manifest.webmanifest", "icon-180.png",
                          "icon-192.png", "icon-512.png", "icon-maskable.png"})

    def test_failed_sync_still_publishes_old_data(self):
        self.result = (False, "pull.py failed: Stopped: HTTP 503 for /secret-path")
        self.assertEqual(self.run_cloud(), "Garmin sync: failed (HTTP 503)\n")
        self.assertEqual(self.jobs, ["export", "rebuild"])
        self.assertFalse(self.page()["sync"]["ok"])

    def test_phone_settings(self):
        self.command(id="a1", type="settings", settings={"signs_needed": 3})
        self.run_cloud()
        self.assertEqual((self.page()["settings"]["signs_needed"], self.page()["applied"]), (3, ["a1"]))
        os.environ.pop("DASH_COMMAND")
        (self.root / "config.json").unlink()
        self.run_cloud()  # the change is remembered by the next run
        self.assertEqual((self.page()["settings"]["signs_needed"], self.page()["applied"]), (3, ["a1"]))

    def test_phone_subscribe(self):
        sub = {"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": push.public_key(), "auth": push.b64(b"a" * 16)}}
        self.command(id="b1", type="subscribe", sub=sub)
        self.run_cloud()
        self.assertEqual(self.page()["endpoints"], [sub["endpoint"]])

    def test_bad_requests_are_ignored(self):
        for bad in ("not base64!", base64.b64encode(b"x" * 60).decode()):
            os.environ["DASH_COMMAND"] = bad
            self.assertIn("could not be read", self.run_cloud())
        self.command(id="c1", type="settings", settings={"signs_needed": 99})
        self.assertIn("not valid", self.run_cloud())
        self.assertEqual(self.page()["applied"], [])


if __name__ == "__main__":
    unittest.main()
