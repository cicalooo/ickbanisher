import http.client
import json
import threading

import pytest

from ickbanisher import bridge


@pytest.fixture
def srv(cfg):
    cfg["port"] = 0
    server = bridge.make_server(cfg)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def call(srv, method, path, body=None, token=True, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
    h = {"X-Ickbanisher-Token": srv.token} if token else {}
    h.update(headers or {})
    data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
    conn.request(method, path, data, h)
    resp = conn.getresponse()
    return resp.status, resp.getheader("ETag"), resp.read()


def test_health_needs_no_token(srv):
    assert call(srv, "GET", "/v1/health", token=False)[0] == 200


def test_token_required(srv):
    assert call(srv, "GET", "/v1/rules", token=False)[0] == 401
    assert call(srv, "GET", "/v1/rules", headers={"X-Ickbanisher-Token": "wrong"})[0] == 401
    assert call(srv, "POST", "/v1/events", {"action": "block"}, token=False)[0] == 401


def test_bad_host_rejected(srv):
    assert call(srv, "GET", "/v1/health", headers={"Host": "evil.example:47821"})[0] == 400
    assert call(srv, "GET", "/v1/rules", headers={"Host": "evil.example"})[0] == 400


def test_etag_and_304(srv):
    status, etag, body = call(srv, "GET", "/v1/rules")
    assert status == 200 and etag == '"0"' and json.loads(body)["version"] == 0
    assert call(srv, "GET", "/v1/rules", headers={"If-None-Match": etag})[0] == 304
    call(srv, "POST", "/v1/rules/manual", {"add": "r/pics"})
    assert call(srv, "GET", "/v1/rules", headers={"If-None-Match": etag})[0] == 200


def test_events_are_cleaned_and_appended(srv):
    event = {"action": "block", "subreddit": "r/Pics", "title": "t" * 999, "evil": "x"}
    assert call(srv, "POST", "/v1/events", event)[0] == 200
    assert call(srv, "POST", "/v1/events", {"action": "delete_everything"})[0] == 400
    assert call(srv, "POST", "/v1/events", b"{not json")[0] == 400
    assert call(srv, "POST", "/v1/events", b"x" * (bridge.MAX_BODY + 1))[0] == 400
    lines = (srv.cfg["state_dir"] / "events.jsonl").read_text().splitlines()
    assert len(lines) == 1
    saved = json.loads(lines[0])
    assert saved["subreddit"] == "pics" and len(saved["title"]) == 300 and "evil" not in saved


def test_manual_rules(srv):
    status, _, body = call(srv, "POST", "/v1/rules/manual", {"add": "u/Spammer"})
    assert status == 200 and json.loads(body)["pinned"]["users"] == ["spammer"]
    assert call(srv, "POST", "/v1/rules/manual", {"add": "nonsense"})[0] == 400
    assert call(srv, "POST", "/v1/rules/manual", {"add": 5})[0] == 400
    status, _, body = call(srv, "POST", "/v1/rules/manual", {"rm": "u/spammer"})
    assert status == 200 and json.loads(body)["pinned"]["users"] == []


def test_userscript_served_with_token_in_path(srv):
    status, _, body = call(srv, "GET", f"/{srv.token}/ickbanisher.user.js", token=False)
    script = body.decode()
    assert status == 200 and "__ICKB_" not in script
    assert f"127.0.0.1:{srv.server_address[1]}" in script and srv.token in script
    assert call(srv, "GET", "/wrong/ickbanisher.user.js", token=False)[0] == 401
