"""Read-only loopback gateway. All observation belongs to charter status."""
from copy import deepcopy
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if sys.version_info < (3, 11):
    raise SystemExit("Gateway requires Python 3.11+. Run bin/charter-python -Es app/gateway/server.py")

if __package__:
    from . import charter_contracts as contracts
else:
    import charter_contracts as contracts

APP = Path(__file__).resolve().parents[1]
SCOPES = ("ledger", "runtime", "quota")
INTERVALS = {"ledger,runtime": (30, 20), "quota": (120, 25)}
STATIC = {"index.html": "text/html; charset=utf-8", "app.css": "text/css",
          "app.js": "text/javascript", "sw.js": "text/javascript",
          "manifest.webmanifest": "application/manifest+json", "icon.svg": "image/svg+xml"}
TTL = 12 * 3600
HOME = Path.home()


def setting(name, default=None):
    return os.getenv("CHARTER_" + name, default)


def read_secret(root=HOME / ".config"):
    path = root / "agent-charter/app-auth.secret"
    path = Path(setting("APP_AUTH_SECRET", path)).expanduser()
    with contracts.private_file(path) as stream:
        value = stream.read(4097).strip()
    if not value or len(value) >= 4096 or not value.isascii() or not value.isprintable():
        raise ValueError("Expected a printable app password")
    return value


def fetch(group):
    args = [setting("BIN", str(HOME / ".local/bin/charter")), "status", "--json", "--only", group]
    if "ledger" in group:
        args += ["--scan-dir", setting("SCAN_DIR", str(HOME / "orca" / "workspaces"))]
    env = dict(os.environ, TMPDIR=str(HOME / "tmp"))
    env["PATH"] = os.pathsep.join(filter(None, (str(HOME / ".local/bin"), os.defpath, env.get("PATH"),
                                            "/Applications/Orca.app/Contents/Resources/bin",
                                            "/opt/homebrew/bin", "/usr/local/bin")))
    proc = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=True, timeout=INTERVALS[group][1])
    return json.loads(proc.stdout, object_hook=contracts.public_fields)


class Cache:
    def __init__(self):
        self.lock = threading.Lock()
        self.busy = set()
        self.events = {name: threading.Event() for name in INTERVALS}
        self.frames = {}
        self.last_refresh = float("-inf")

    def start(self):
        for group in INTERVALS:
            threading.Thread(target=self.loop, args=(group,), daemon=True).start()

    def loop(self, group):
        event = self.events[group]
        while True:
            event.clear()
            start = time.monotonic()
            self.update(group)
            event.wait(max(0, INTERVALS[group][0] - (time.monotonic() - start)))

    def refresh(self):
        with self.lock:
            now = time.monotonic()
            if now - self.last_refresh < 30:
                return False
            self.last_refresh = now
            for group, event in self.events.items():
                if group not in self.busy:
                    event.set()
            return True

    def update(self, group):
        with self.lock:
            if group in self.busy:
                return
            self.busy.add(group)
            old = self.frames.get(group, {})
        try:
            try:
                raw = fetch(group)
                if raw["schemaVersion"] != "charter.status.v1":
                    raise ValueError
                frame = {k: raw[k] for k in group.split(",")}
                for value in frame.values():
                    if value["status"] not in ("ok", "degraded", "not_configured", "stale", "error"):
                        raise ValueError
                if all(v["status"] == "error" for v in frame.values()) and old:
                    raise ValueError
                for key in ("alerts", "warnings", "diagnostics"):
                    frame[key] = raw.get(key, [])
                    if not isinstance(frame[key], list):
                        raise ValueError
                frame["generatedAt"] = raw.get("generatedAt")
                frame["summary"] = raw.get("summary", {})
                frame["view"] = raw["view"]
                if not all(isinstance(v, dict) for v in (frame["summary"], frame["view"]["kpis"])):
                    raise ValueError
                if not isinstance(frame["view"]["issues"], list):
                    raise ValueError
                # Reject unsafe alternate CLI output instead of attempting to repair it.
                wire = json.dumps(frame, ensure_ascii=False, allow_nan=False)
                contracts.validate_wire(wire)
            except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, RecursionError) as exc:
                python_error = isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 78
                state = "stale" if old.get("view") else "error"
                frame = dict(old, alerts=[], warnings=[group + " unavailable"])
                frame["diagnostics"] = [dict(scope=group, source=group, title=group, state=state,
                    reason="charter 需要 Python 3.11+" if python_error else "采集失败",
                    actionHint="安装 python@3.12 或检查 CHARTER_PYTHON" if python_error else "稍后重试",
                    command=f"charter status --only {group} --json")]
                for k in group.split(","):
                    frame[k] = dict(old.get(k, {}), status=state)
            with self.lock:
                self.frames[group] = frame
        finally:
            with self.lock:
                self.busy.remove(group)

    def snapshot(self):
        with self.lock:
            frames = self.frames.copy()
        core = frames.get("ledger,runtime", {})
        data = dict(schemaVersion="charter.status.v1", scopes=SCOPES, summary=dict(core.get("summary", {})),
                    generatedAt=core.get("generatedAt") or frames.get("quota", {}).get("generatedAt"),
                    updated={k: v.get("generatedAt") for k, v in frames.items()})
        # Scoped reports contain placeholders for the other group. Only copy owned projections.
        view = dict(core.get("view", {}))
        kpis = dict(view.get("kpis", {}))
        billing = frames.get("quota", {}).get("view", {}).get("kpis", {})
        for name in ("bottleneck", "lowestQuotaPct", "lowestQuotaLabel", "platformBalanceUsd",
                     "platformRunwayDays", "platformStatus"):
            kpis[name] = billing.get(name)
        view.update(kpis=kpis, issues=[issue for group in INTERVALS
                    for issue in frames.get(group, {}).get("view", {}).get("issues", [])])
        data["view"] = view
        for group in INTERVALS:
            for key in group.split(","):
                data[key] = frames.get(group, {}).get(key, {"status": "error"})
        for key in ("alerts", "warnings", "diagnostics"):
            data[key] = [row for group in INTERVALS for row in frames.get(group, {}).get(key, [])]
        data["diagnostics"].sort(key=lambda d: isinstance(d, dict) and d.get("state") == "not_configured")
        data["quota"] = deepcopy(data["quota"])
        platform = data["quota"].get("platform") or {}
        if "keyBreakdown" in platform:
            platform["keyBreakdown"] = [{k: v for k, v in key.items() if k not in ("hidden", "modelLimits", "expiresAt")}
                                        for key in platform["keyBreakdown"] if not key.get("hidden")]
        contracts.snapshot_quota(data, core.get("view", {}).get("issues", []))
        data["diagnostics"] = [contracts.diagnostic(d) if isinstance(d, dict) else d for d in data["diagnostics"]]
        data["summary"]["alerts"] = len(data["alerts"])
        states = {data[k]["status"] for k in SCOPES}
        data["status"] = ("error" if states == {"error"} else "degraded"
                          if data["warnings"] or states - {"ok", "not_configured"} else "ok")
        return data


class Auth:
    def __init__(self, password):
        self.password = password.encode()
        self.key = secrets.token_bytes(32)
        self.lock = threading.Lock()
        self.failures = []

    def sign(self, expiry):
        return hmac.new(self.key, expiry.encode(), hashlib.sha256).hexdigest()

    def cookie(self, clear=False):
        expiry = str(int(time.time()) + TTL)
        value = "" if clear else expiry + "." + self.sign(expiry)
        secure = "; Secure" if setting("APP_COOKIE_SECURE") == "1" else ""
        return f"ws={value}; Max-Age={0 if clear else TTL}; Path=/; HttpOnly; SameSite=Strict{secure}"

    def valid(self, header):
        try:
            expiry, sig = SimpleCookie(header)["ws"].value.split(".")
            return (expiry.isascii() and expiry.isdigit() and int(expiry) > time.time()
                    and hmac.compare_digest(self.sign(expiry), sig))
        except (ValueError, TypeError, CookieError, KeyError):
            return False

    def check(self, headers, login=False):
        bearer = headers.get("Authorization", "")
        if not login and not bearer and self.valid(headers.get("Cookie", "")):
            return 200
        if not bearer and not login:
            return 401
        # A loopback reverse proxy represents one principal. Never trust forwarded IPs.
        with self.lock:
            now = time.monotonic()
            if len(self.failures) >= 5 and now - self.failures[-1] < 60:
                return 429
            self.failures = [t for t in self.failures if now - t < 60]
            if hmac.compare_digest(bearer.encode(), b"Bearer " + self.password):
                self.failures.clear()
                return 200
            self.failures.append(now)
            return 401


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # No request targets, credentials or diagnostics in logs.

    def send(self, code, data=None, mime="application/json", cookie=None):
        if not isinstance(data, bytes):
            data = json.dumps(data, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/health":
            return self.send(200, {"ok": True})
        name = "index.html" if self.path == "/" else self.path[1:]
        if name in STATIC:
            return self.send(200, (APP / "pwa" / name).read_bytes(), STATIC[name])
        if self.path != "/api/v1/snapshot":
            return self.send(404)
        code = self.server.auth.check(self.headers)
        if code != 200:
            return self.send(code)
        self.send(200, self.server.cache.snapshot())

    def do_POST(self):
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return self.send(403)
        auth = self.server.auth
        if self.path == "/api/logout":
            return self.send(200, cookie=auth.cookie(True))
        login = self.path == "/api/login"
        if not login and self.path != "/api/v1/refresh":
            return self.send(404)
        code = auth.check(self.headers, login)
        if code != 200:
            return self.send(code)
        if login:
            return self.send(200, cookie=auth.cookie())
        self.send(202 if self.server.cache.refresh() else 429)


def make_server(port, password, cache):
    http = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    http.auth, http.cache = Auth(password), cache
    return http


if __name__ == "__main__":
    gateway = make_server(int(setting("APP_PORT")), read_secret(), Cache())
    gateway.cache.start()
    gateway.serve_forever()
