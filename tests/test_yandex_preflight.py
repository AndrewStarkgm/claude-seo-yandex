"""Yandex token liveness preflight and loud Webmaster audit failures."""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

pytest.importorskip("requests")
import yandex_auth as ya  # noqa: E402
import yandex_webmaster as yw  # noqa: E402

CFG = {"oauth_token": "y0_test", "wordstat_token": None}
HOSTS = {"hosts": [
    {"host_id": "https:shop.example.ru:443", "verified": True, "main_mirror": None},
    {"host_id": "https:new.example.ru:443", "verified": False, "main_mirror": None},
    {"host_id": "http:old.example.ru:80", "verified": True,
     "main_mirror": {"unicode_host_url": "https://shop.example.ru"}},
]}


def fake(routes):
    """api_request stub: first route whose key is a substring of the URL wins."""
    def _call(method, url, token, **kw):
        for key, resp in routes.items():
            if key in url:
                return resp
        raise AssertionError(f"unexpected call {url}")
    return _call


def ok(data):
    return {"ok": True, "data": data, "status": 200}


def err(status, msg):
    return {"ok": False, "error": msg, "status": status}


ALIVE = {"/hosts": ok(HOSTS), "/v4/user": ok({"user_id": 7}), "counters": ok({"counters": []})}


@pytest.mark.parametrize("r,state", [
    (ok({}), "ok"),
    (err(401, "INVALID_OAUTH_TOKEN"), "token_invalid"),
    (err(403, "INVALID_OAUTH_TOKEN"), "token_invalid"),
    (err(403, "ACCESS_FORBIDDEN"), "no_access"),
    (err(403, "Used OAuth <redacted> is invalid or expired"), "token_invalid"),  # live Webmaster text
    (err(403, "Invalid oauth_token"), "token_invalid"),  # live Metrika text
    (err(403, "Access to this resource is not allowed ... Required scope: COMMON"), "scope_missing"),
    (err(429, "too many"), "rate_limited"),
    (err(None, "timeout"), "network"),
    (err(500, "boom"), "api_error"),
    (err(None, "SSLError: Hostname mismatch, certificate is not valid for 'api.wordstat.yandex.net'"),
     "endpoint_moved"),  # live legacy Wordstat host, Dec 2026
])
def test_classify(r, state):
    assert ya.classify(r) == state


def test_preflight_expired_token_blocks(monkeypatch):
    monkeypatch.setattr(ya, "api_request", fake({"/v4/user": err(401, "INVALID_OAUTH_TOKEN"),
                                                 "counters": err(401, "INVALID_OAUTH_TOKEN")}))
    r = ya.preflight(CFG, "https://shop.example.ru")
    assert r["verdict"] == "blocked"
    assert r["sources"]["webmaster"]["state"] == "token_invalid"
    assert "Обновите токен" in r["sources"]["webmaster"]["hint"]
    assert ya.PREFLIGHT_EXIT[r["verdict"]] == 2
    assert "y0_test" not in str(r)


def test_preflight_ok_with_host(monkeypatch):
    monkeypatch.setattr(ya, "api_request", fake(ALIVE))
    r = ya.preflight(CFG, "https://shop.example.ru/catalog/")
    assert r["verdict"] == "ok"
    assert r["sources"]["webmaster"]["host_id"] == "https:shop.example.ru:443"
    assert r["sources"]["wordstat"]["state"] == "not_configured"


def test_preflight_host_missing_is_blocking(monkeypatch):
    monkeypatch.setattr(ya, "api_request", fake(ALIVE))
    r = ya.preflight(CFG, "https://other.ru")
    assert r["verdict"] == "blocked"
    assert r["sources"]["webmaster"]["state"] == "host_not_found"


def test_preflight_unverified_and_mirror(monkeypatch):
    monkeypatch.setattr(ya, "api_request", fake(ALIVE))
    assert ya.preflight(CFG, "https://new.example.ru")["sources"]["webmaster"]["state"] == "host_unverified"
    r = ya.preflight(CFG, "https://old.example.ru")  # https asked, only http registered: matched by name
    assert r["verdict"] == "ok"
    assert any("неглавное зеркало" in w for w in r["warnings"])


SCOPE_ERR = ("Access to this resource is not allowed with scopes available for this application. "
             "Required scope: COMMON, application scopes: [ALL_SCOPES, HOST_LIST, EXTERNAL_LINKS]")  # live text


def test_preflight_token_without_data_scope_blocks(monkeypatch):
    # live case: webmaster:hostinfo only - host list works, every data endpoint is 403
    routes = {"/summary": err(403, SCOPE_ERR), **ALIVE}
    monkeypatch.setattr(ya, "api_request", fake(routes))
    r = ya.preflight(CFG, "https://shop.example.ru")
    wm = r["sources"]["webmaster"]
    assert r["verdict"] == "blocked"
    assert wm["state"] == "scope_missing"
    assert "webmaster:verify" in wm["hint"]
    assert wm["host_id"] == "https:shop.example.ru:443"


def test_preflight_metrika_down_is_degraded(monkeypatch):
    routes = dict(ALIVE, counters=err(403, "ACCESS_DENIED"))
    monkeypatch.setattr(ya, "api_request", fake(routes))
    r = ya.preflight(CFG)
    assert r["verdict"] == "degraded"
    assert ya.PREFLIGHT_EXIT["degraded"] == 0


def test_preflight_cloud_wordstat_not_probed_by_default(monkeypatch):
    cfg = dict(CFG, wordstat_api_key="k", wordstat_folder_id="f")
    monkeypatch.setattr(ya, "api_request", fake(ALIVE))
    r = ya.preflight(cfg)
    assert r["sources"]["wordstat"]["state"] == "not_probed"
    assert r["verdict"] == "ok"


def test_preflight_cloud_wordstat_probe(monkeypatch):
    import yandex_wordstat as yws
    cfg = dict(CFG, wordstat_api_key="k", wordstat_folder_id="f")
    monkeypatch.setattr(ya, "api_request", fake(ALIVE))
    monkeypatch.setattr(yws, "api_request", fake({"wordstat/topRequests": err(401, "Unknown api key")}))
    r = ya.preflight(cfg, probe_wordstat=True)
    assert r["sources"]["wordstat"]["state"] == "token_invalid"
    assert r["verdict"] == "degraded"


def test_preflight_legacy_wordstat_moved(monkeypatch):
    cfg = dict(CFG, wordstat_token="y0_test")
    routes = dict(ALIVE, userInfo=err(None, "certificate is not valid for 'api.wordstat.yandex.net'"))
    monkeypatch.setattr(ya, "api_request", fake(routes))
    r = ya.preflight(cfg)
    assert r["sources"]["wordstat"]["state"] == "endpoint_moved"
    assert "Cloud" in r["sources"]["wordstat"]["hint"]


def test_preflight_no_token():
    r = ya.preflight({"oauth_token": None, "wordstat_token": None})
    assert r["verdict"] == "no_token"


def test_token_expiry_warnings():
    today = dt.date(2026, 12, 8)
    assert ya.token_expiry({"token_expires": "2026-12-15"}, today)["state"] == "expiring"
    assert ya.token_expiry({"token_expires": "2026-12-01"}, today)["state"] == "expired"
    assert ya.token_expiry({"token_expires": "2027-06-01"}, today)["state"] == "ok"
    assert "error" in ya.token_expiry({"token_expires": "soon"}, today)
    assert ya.token_expiry({}, today) is None


def _args():
    return argparse.Namespace(host="https://shop.example.ru")


def test_audit_all_sections_failed_is_error(monkeypatch):
    monkeypatch.setattr(yw, "_user_id_cache", 7)
    monkeypatch.setattr(yw, "api_request", lambda *a, **k: err(403, "INVALID_OAUTH_TOKEN"))
    r = yw.cmd_audit("t", _args())
    assert r["ok"] is False
    assert "token_invalid" in r["error"]


def test_audit_partial_is_marked(monkeypatch):
    monkeypatch.setattr(yw, "_user_id_cache", 7)
    monkeypatch.setattr(yw, "api_request", fake({
        "/summary": ok({"sqi": 10}), "/diagnostics": ok({"problems": {}}),
        "/query-analytics": err(500, "boom"), "/search-queries": err(500, "boom")}))
    r = yw.cmd_audit("t", _args())
    assert r["ok"] is True
    assert r["data"]["complete"] is False
    assert r["data"]["failed_sections"][0]["section"] == "queries"
