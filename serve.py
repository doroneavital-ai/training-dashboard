"""Dashboard server: pages, login, automatic Garmin sync and phone alerts.

    python serve.py      (or the "Garmin Dashboard" shortcut on your Desktop)

It listens only on this computer (127.0.0.1:8765). Your phone reaches it through your
private Tailscale address (*.ts.net) and must also log in with the dashboard password.
It never serves .env.local or data/.
"""
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import alerts
import auth
import push

ROOT = Path(__file__).resolve().parent
PORT = int(os.environ.get("GARMIN_DASHBOARD_PORT", "8765"))
URL = f"http://localhost:{PORT}/"
HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
COOKIE = "gd_session"
MAX_BODY = 10_000

# Nothing personal in these, so they load before login (phones need that to install the app)
PUBLIC = {
    "/login": ("static/login.html", "text/html; charset=utf-8"),
    "/sw.js": ("static/sw.js", "text/javascript; charset=utf-8"),
    "/manifest.webmanifest": ("static/manifest.webmanifest", "application/manifest+json"),
    "/icon-180.png": ("static/icon-180.png", "image/png"),
    "/icon-192.png": ("static/icon-192.png", "image/png"),
    "/icon-512.png": ("static/icon-512.png", "image/png"),
    "/icon-maskable.png": ("static/icon-maskable.png", "image/png"),
}
PRIVATE = {
    "/": ("dashboard.html", "text/html; charset=utf-8"),
    "/dashboard.html": ("dashboard.html", "text/html; charset=utf-8"),
    "/coach_export.md": ("coach_export.md", "text/markdown; charset=utf-8"),
}
JOBS = {"refresh": ["pull.py", "build.py"], "export": ["pull.py", "build.py", "export_coach.py"]}

PY = Path(sys.executable)
if PY.name.lower() == "pythonw.exe":
    PY = PY.with_name("python.exe")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
busy = threading.Lock()
last_sync = {"at": 0.0, "ok": None, "message": ""}


def run_job(name):
    """Run the job's scripts in order. Returns (ok, message)."""
    news = []
    for script in JOBS[name]:
        p = subprocess.run([str(PY), "-u", str(ROOT / script)], cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
                           timeout=1200)
        lines = [ln.strip() for ln in p.stdout.replace("\r", "\n").splitlines() if ln.strip()]
        if p.returncode != 0:
            err = [ln for ln in lines if ln.startswith(("Stopped", "FAILED", "No data"))] or lines[-2:] \
                or p.stderr.strip().splitlines()[-1:]
            return False, f"{script} failed: " + " ".join(err)[:300]
        if script == "pull.py":
            for ln in lines:
                m = re.match(r"(Activities|Daily summaries|Sleep|HRV)\s+.*\(\+(\d+) new\)", ln)
                if m and int(m.group(2)):
                    n = int(m.group(2))
                    label = {"Activities": "activit" + ("y" if n == 1 else "ies"),
                             "Daily summaries": "day" + ("" if n == 1 else "s"),
                             "Sleep": "night" + ("" if n == 1 else "s"),
                             "HRV": "HRV reading" + ("" if n == 1 else "s")}[m.group(1)]
                    news.append(f"{n} new {label}")
    msg = ("Updated: " + ", ".join(news) + ".") if news else "Up to date - nothing new from Garmin."
    if name == "export":
        msg += " Coach export ready."
    return True, msg


def sync(name):
    """Run a job, then check alerts. The caller must hold the busy lock."""
    try:
        ok, msg = run_job(name)
    except Exception as e:  # never crash the server
        ok, msg = False, f"Unexpected error: {e}"
    last_sync.update(at=time.time(), ok=ok, message=msg)
    try:
        alerts.check(ok, "" if ok else msg)
    except Exception as e:  # an alert problem must not hide the sync result
        last_sync["message"] = f"{msg} (Alerts could not run: {e})"
    return ok, msg


def scheduler():
    """Sync every sync_minutes; after a failure, try again within 10. Catches up after sleep."""
    while True:
        wait = alerts.settings()["sync_minutes"] * 60
        if last_sync["ok"] is False:
            wait = min(wait, 600)
        if time.time() - last_sync["at"] >= wait and busy.acquire(blocking=False):
            try:
                sync("refresh")
            finally:
                busy.release()
        time.sleep(20)


class Handler(BaseHTTPRequestHandler):
    server_version = "dashboard"
    sys_version = ""
    timeout = 60

    # ---------- helpers ----------
    def _send(self, code, body, ctype="application/json", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _error(self, code, text):
        self._send(code, {"ok": False, "error": text})

    def _file(self, entry, extra=None):
        f = ROOT / entry[0]
        if not f.exists():
            return self._error(404, f"{f.name} not created yet")
        self._send(200, f.read_bytes(), entry[1], extra)

    def _host(self):
        return self.headers.get("Host", "").lower()

    def _local(self):
        """True only for a browser on this computer, not for anything passed on by a proxy."""
        if self._host() not in HOSTS:
            return False
        return not any(h.lower().startswith(("x-forwarded", "forwarded", "tailscale-", "cf-"))
                       for h in self.headers.keys())

    def _trusted(self):
        # Blocks other websites (and DNS-rebinding tricks) from using this server.
        host, origin = self._host(), self.headers.get("Origin")
        if self._local():
            return origin is None or origin in {f"http://{h}" for h in HOSTS}
        return host.endswith(".ts.net") and (origin is None or origin == f"https://{host}")

    def _token(self):
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        except CookieError:
            return None
        return c.value if c else None

    def _allowed(self):
        return self._local() or auth.valid(self._token())

    def _cookie(self, value, age):
        return {"Set-Cookie": f"{COOKIE}={value}; Path=/; Max-Age={age}; HttpOnly; Secure; SameSite=Lax"}

    # ---------- GET ----------
    def do_GET(self):
        if not self._trusted():
            return self._error(403, "forbidden")
        path, _, query = self.path.partition("?")
        if path in PUBLIC:
            return self._file(PUBLIC[path])
        if path == "/api/login":
            return self._send(200, {"ok": True, "hasPassword": auth.has_password(), "local": self._local()})
        if not self._allowed():
            if path in ("/", "/dashboard.html"):
                return self._send(303, b"", "text/plain", {"Location": "/login"})
            return self._error(401, "Please log in.")
        if path == "/api/status":
            f = ROOT / "dashboard.html"
            return self._send(200, {"ok": True, "busy": busy.locked(), "sync": last_sync,
                                    "built": int(f.stat().st_mtime) if f.exists() else 0})
        if path == "/api/settings":
            return self._send(200, {"ok": True, "settings": alerts.settings(), "key": push.public_key(),
                                    "devices": len(push.subscriptions()), "sync": last_sync,
                                    "local": self._local(), "hasPassword": auth.has_password()})
        if path not in PRIVATE:
            return self._error(404, "not found")
        name = PRIVATE[path][0]
        self._file(PRIVATE[path],
                   {"Content-Disposition": f'attachment; filename="{name}"'} if "download" in query else None)

    # ---------- POST ----------
    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 <= n <= MAX_BODY:
            self.close_connection = True
            return self._error(413, "Too much data.")
        raw = self.rfile.read(n)
        # The custom header forces a CORS preflight, which this server never approves.
        if not self._trusted() or self.headers.get("X-Dashboard") != "1":
            return self._error(403, "forbidden")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return self._error(400, "That request was not understood.")
        path = self.path.split("?")[0]

        if path == "/api/login":
            return self._login(data)
        if path == "/api/password":
            if not self._local():
                return self._error(403, "The password can only be set on your computer.")
            try:
                auth.set_password(str(data.get("password") or ""))
            except ValueError as e:
                return self._error(400, str(e))
            return self._send(200, {"ok": True})
        if not self._allowed():
            return self._error(401, "Please log in.")
        if path == "/api/logout":
            auth.logout(self._token())
            return self._send(200, {"ok": True}, extra=self._cookie("", 0))
        try:
            if path == "/api/settings":
                alerts.save_settings(data)
                return self._send(200, {"ok": True, "settings": alerts.settings()})
            if path == "/api/push/subscribe":
                push.subscribe(data)
                return self._send(200, {"ok": True})
            if path == "/api/push/unsubscribe":
                push.unsubscribe(str(data.get("endpoint") or ""))
                return self._send(200, {"ok": True})
            if path == "/api/push/test":
                n, errors = push.send("Test alert", "Alerts from your dashboard work on this device.",
                                      only=str(data.get("endpoint") or "-"))
                if n:
                    return self._send(200, {"ok": True})
                return self._error(502, "Not sent: " + ("; ".join(errors) or "this device is not registered"))
        except ValueError as e:
            return self._error(400, str(e))

        job = path.removeprefix("/api/")
        if job not in JOBS:
            return self._error(404, "unknown action")
        if not busy.acquire(blocking=False):
            return self._error(409, "Already running - give it a few seconds.")
        try:
            ok, msg = sync(job)
        finally:
            busy.release()
        self._send(200 if ok else 500, {"ok": ok, "message": msg, "error": None if ok else msg})

    def _login(self, data):
        if not auth.has_password():
            return self._error(409, "No password yet. Set one on your computer first.")
        if auth.wait_seconds():
            return self._error(429, f"Too many wrong tries. Wait {auth.wait_seconds()} seconds.")
        token = auth.login(str(data.get("password") or ""))
        if not token:
            return self._error(401, "Wrong password.")
        self._send(200, {"ok": True}, extra=self._cookie(token, auth.SESSION_DAYS * 86400))

    def log_message(self, *args):
        pass


def open_browser():
    """Open the dashboard in Google Chrome; fall back to the default browser."""
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
        chrome = Path(base or "") / "Google" / "Chrome" / "Application" / "chrome.exe"
        if base and chrome.exists():
            subprocess.Popen([str(chrome), URL])
            return
    webbrowser.open(URL)


def already_running():
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
            return True
    except OSError:
        return False


def main():
    background = "--background" in sys.argv  # started at Windows sign-in: no browser pop-up
    if already_running():
        if not background:
            open_browser()
        return
    subprocess.run([str(PY), str(ROOT / "build.py")], cwd=ROOT, creationflags=NO_WINDOW,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    if "--no-sync" not in sys.argv:
        threading.Thread(target=scheduler, daemon=True).start()
    if not background:
        threading.Timer(0.5, open_browser).start()
    print(f"Garmin dashboard is running at {URL}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
