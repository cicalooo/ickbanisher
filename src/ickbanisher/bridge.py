"""Localhost HTTP bridge between the userscript and the state directory."""

import hmac
import json
import sys
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import urlsplit

from . import __version__, config, rules

MAX_BODY = 64 * 1024
EVENT_FIELDS = {  # field -> max length; anything else the client sends is dropped
    "subreddit": 30,
    "author": 30,
    "title": 300,
    "flair": 100,
    "body": 500,
    "url": 300,
    "rule": 200,
}


def clean_event(data) -> dict:
    if not isinstance(data, dict) or data.get("action") not in ("block", "allow"):
        raise ValueError("action must be block or allow")
    event = {"ts": datetime.now(UTC).isoformat(timespec="seconds"), "action": data["action"]}
    for key, limit in EVENT_FIELDS.items():
        value = data.get(key)
        if isinstance(value, str) and value:
            event[key] = value[:limit]
    for key in ("subreddit", "author"):
        if key in event:
            event[key] = event[key].lower().removeprefix("r/").removeprefix("u/")
    return event


class Handler(BaseHTTPRequestHandler):
    server_version = f"ickbanisher/{__version__}"

    def log_message(self, fmt, *args):  # keep the token out of the journal
        sys.stderr.write((fmt % args).replace(self.server.token, "<token>") + "\n")

    def _send(self, code: int, body: bytes = b"", ctype: str = "application/json", etag=None):
        self.send_response(code)
        if etag:
            self.send_header("ETag", etag)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj, etag=None):
        self._send(code, json.dumps(obj).encode(), etag=etag)

    def _checks_fail(self, need_token: bool = True) -> bool:
        """Send an error and return True if Host or token is wrong."""
        if self.headers.get("Host") not in self.server.hosts:  # blocks DNS rebinding
            self._json(400, {"error": "bad Host header"})
            return True
        sent = self.headers.get("X-Ickbanisher-Token", "")
        if need_token and not hmac.compare_digest(sent.encode(), self.server.token.encode()):
            self._json(401, {"error": "missing or wrong token"})
            return True
        return False

    def do_GET(self):
        path = urlsplit(self.path).path
        state = self.server.cfg["state_dir"]
        parts = path.split("/")
        if len(parts) == 3 and parts[2] == "ickbanisher.user.js":
            if self._checks_fail(need_token=False):
                return
            if not hmac.compare_digest(parts[1].encode(), self.server.token.encode()):
                return self._json(401, {"error": "wrong token"})
            return self._send(200, self.server.userscript, "text/javascript; charset=utf-8")
        if path == "/v1/health":
            if not self._checks_fail(need_token=False):
                self._json(200, {"ok": True, "version": rules.load(state)["version"]})
            return
        if path == "/v1/rules":
            if self._checks_fail():
                return
            current = rules.load(state)
            etag = f'"{current["version"]}"'
            if self.headers.get("If-None-Match") == etag:
                return self._send(304, etag=etag)
            return self._json(200, current, etag=etag)
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if self._checks_fail():
            return
        state = self.server.cfg["state_dir"]
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > MAX_BODY:
                raise ValueError("request body too large")
            data = json.loads(self.rfile.read(length) or b"null")
            path = urlsplit(self.path).path
            if path == "/v1/events":
                with open(state / "events.jsonl", "a") as f:
                    f.write(json.dumps(clean_event(data)) + "\n")  # one write per line
                return self._json(200, {"ok": True})
            if path == "/v1/rules/manual":
                if not isinstance(data, dict) or not ({"add", "rm"} & set(data)):
                    raise ValueError('send {"add": "<rule>"} or {"rm": "<rule>"}')
                op, text = (rules.add, data["add"]) if "add" in data else (rules.remove, data["rm"])
                if not isinstance(text, str):
                    raise ValueError("the rule must be a string")
                return self._json(200, rules.update(state, lambda r: op(r, text)))
        except ValueError as e:  # includes bad JSON and bad rules
            return self._json(400, {"error": str(e)})
        self._json(404, {"error": "not found"})


def make_server(cfg: dict) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", cfg["port"]), Handler)
    port = server.server_address[1]
    server.cfg = cfg
    server.token = config.token(cfg)
    server.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    template = (files("ickbanisher") / "data" / "ickbanisher.user.js").read_text()
    server.userscript = (
        template.replace("__ICKB_PORT__", str(port))
        .replace("__ICKB_TOKEN__", server.token)
        .replace("__ICKB_VERSION__", __version__)
        .encode()
    )
    return server


def serve(cfg: dict) -> None:
    server = make_server(cfg)
    print(f"ickbanisher bridge on http://127.0.0.1:{server.server_address[1]}", flush=True)
    server.serve_forever()
