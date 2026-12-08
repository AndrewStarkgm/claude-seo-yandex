#!/usr/bin/env python3
"""
Yandex API credentials and shared HTTP client for Claude SEO.

One OAuth token covers Yandex.Webmaster, Yandex.Metrika and (when access is
approved) the Wordstat API. The token is never printed or written to reports.

Config file: ~/.config/claude-seo/yandex-api.json
    {
      "oauth_token": "<YANDEX_OAUTH_TOKEN>",
      "wordstat_api_key": "<Yandex Cloud API key, scope yc.search-api.execute>",
      "wordstat_folder_id": "<Yandex Cloud folder id>",
      "wordstat_token": "<legacy Wordstat OAuth token, defaults to oauth_token>",
      "metrika_counter_id": 12345678,
      "default_host": "https://example.ru",
      "token_expires": "2027-11-30"
    }

token_expires is optional: the date the OAuth token stops working (tokens live
about a year). The preflight warns 14 days ahead.

Wordstat now lives in the Yandex Cloud Search API (API key or IAM token +
folder id); wordstat_token is the legacy OAuth API, used only as a fallback.

Environment fallbacks: YANDEX_OAUTH_TOKEN, YANDEX_WORDSTAT_TOKEN,
YANDEX_CLOUD_API_KEY, YANDEX_CLOUD_IAM_TOKEN, YANDEX_CLOUD_FOLDER_ID (or the
YANDEX_AI_STUDIO_* names),
YANDEX_METRIKA_COUNTER, YANDEX_DEFAULT_HOST.

Usage:
    python yandex_auth.py --check [--json]
    python yandex_auth.py --preflight [--host https://example.ru] [--probe-wordstat] [--json]

--preflight runs before a Yandex audit. Exit codes: 0 = Webmaster usable,
2 = Webmaster blocked (expired/revoked token, no access to the host),
1 = no token configured. Never start an audit as if Webmaster data exists
when the preflight did not return 0.
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from typing import Optional
from urllib.parse import urlparse

try:
    import requests
except ImportError:
    print("Error: requests library required. Install with: pip install requests", file=sys.stderr)
    sys.exit(1)

CONFIG_PATH = os.path.expanduser("~/.config/claude-seo/yandex-api.json")
USER_AGENT = "ClaudeSEO-Yandex/1.0"
REQUEST_TIMEOUT = 30
REQUEST_DELAY = 0.35  # Webmaster API allows ~10 rps; stay well below

_last_request = 0.0


def load_config() -> dict:
    """Load config file, then fill gaps from environment variables."""
    config = {
        "oauth_token": None,
        "wordstat_token": None,
        "wordstat_api_key": None,
        "wordstat_iam_token": None,
        "wordstat_folder_id": None,
        "metrika_counter_id": None,
        "default_host": None,
        "token_expires": None,
    }
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                config.update({k: v for k, v in json.load(f).items() if v})
        except (OSError, json.JSONDecodeError) as e:
            print(f"Warning: Could not read {CONFIG_PATH}: {e}", file=sys.stderr)
    config["oauth_token"] = config["oauth_token"] or os.environ.get("YANDEX_OAUTH_TOKEN")
    config["wordstat_token"] = (config["wordstat_token"] or os.environ.get("YANDEX_WORDSTAT_TOKEN")
                                or config["oauth_token"])
    for key, envs in (("wordstat_api_key", ("YANDEX_CLOUD_API_KEY", "YANDEX_AI_STUDIO_API_KEY")),
                      ("wordstat_iam_token", ("YANDEX_CLOUD_IAM_TOKEN", "YANDEX_AI_STUDIO_IAM_TOKEN")),
                      ("wordstat_folder_id", ("YANDEX_CLOUD_FOLDER_ID", "YANDEX_AI_STUDIO_FOLDER_ID"))):
        config[key] = config[key] or next((os.environ[e] for e in envs if os.environ.get(e)), None)
    config["metrika_counter_id"] = config["metrika_counter_id"] or os.environ.get("YANDEX_METRIKA_COUNTER")
    config["default_host"] = config["default_host"] or os.environ.get("YANDEX_DEFAULT_HOST")
    return config


def redact(text: object) -> str:
    """Strip anything that looks like an OAuth token from error text."""
    s = str(text)
    s = re.sub(r"(OAuth|Bearer|Api-Key)\s+[A-Za-z0-9_\-\.]+", r"\1 <redacted>", s, flags=re.I)
    s = re.sub(r"\bt1\.[A-Za-z0-9_\-\.]{20,}", "<redacted>", s)  # Yandex Cloud IAM token
    s = re.sub(r"\bAQVN[A-Za-z0-9_\-]{20,}", "<redacted>", s)  # Yandex Cloud API key
    return re.sub(r"y[0-3]_[A-Za-z0-9_\-]{20,}", "<redacted>", s)


def _throttle():
    global _last_request
    wait = REQUEST_DELAY - (time.time() - _last_request)
    if wait > 0:
        time.sleep(wait)
    _last_request = time.time()


def api_request(method: str, url: str, token: str, *, scheme: str = "OAuth",
                params: Optional[object] = None, body: Optional[dict] = None) -> dict:
    """
    Call a Yandex API. Returns {"ok": True, "data": ...} or {"ok": False, "error": ..., "status": ...}.
    Retries once on 429/5xx. Token never appears in the result.
    """
    headers = {"Authorization": f"{scheme} {token}", "User-Agent": USER_AGENT,
               "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    for attempt in range(2):
        _throttle()
        try:
            resp = requests.request(method, url, headers=headers, params=params,
                                    data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
                                    timeout=REQUEST_TIMEOUT)
        except requests.RequestException as e:
            if attempt == 0:
                time.sleep(2)
                continue
            return {"ok": False, "error": redact(e), "status": None}
        if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
            time.sleep(3)
            continue
        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            data = {"raw": resp.text[:500]}
        if resp.status_code >= 400:
            msg = data.get("error_message") or data.get("message") or data.get("error_code") or resp.text[:300]
            return {"ok": False, "error": redact(msg), "status": resp.status_code}
        return {"ok": True, "data": data, "status": resp.status_code}
    return {"ok": False, "error": "unreachable", "status": None}


def host_id_from_url(url: str) -> str:
    """https://example.ru/ -> https:example.ru:443 (Webmaster API host_id format)."""
    if re.match(r"^https?:[^/]+:\d+$", url):
        return url
    if "://" not in url:
        url = "https://" + url
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError(f"Not a site URL: {url}")
    port = p.port or (443 if p.scheme == "https" else 80)
    return f"{p.scheme}:{p.hostname.lower()}:{port}"


def check(config: dict) -> dict:
    """Probe each API with the configured token. Never returns the token."""
    out = {"config_path": CONFIG_PATH, "config_file_exists": os.path.exists(CONFIG_PATH),
           "webmaster": "no_token", "metrika": "no_token", "wordstat": "no_token",
           "metrika_counter_id": config.get("metrika_counter_id"), "default_host": config.get("default_host")}
    token = config.get("oauth_token")
    if token:
        r = api_request("GET", "https://api.webmaster.yandex.net/v4/user", token)
        out["webmaster"] = "ok" if r["ok"] else f"error {r['status']}: {r['error']}"
        if r["ok"]:
            out["webmaster_user_id"] = r["data"].get("user_id")
        r = api_request("GET", "https://api-metrika.yandex.net/management/v1/counters", token,
                        params={"per_page": 1})
        out["metrika"] = "ok" if r["ok"] else f"error {r['status']}: {r['error']}"
    ws = wordstat_status(config, probe=False)
    out["wordstat"] = ws["state"] if ws["state"] in ("ok", "not_configured", "not_probed") else f"{ws['state']}: {ws.get('detail', '')}"
    out["wordstat_backend"] = ws.get("backend")
    return out


def wordstat_status(config: dict, probe: bool = False) -> dict:
    """
    Wordstat liveness. Legacy: free /v1/userInfo. Cloud: a 1-phrase topRequests,
    only when probe=True (Cloud Search API usage may be billed to the folder).
    """
    import yandex_wordstat  # local import: yandex_wordstat imports this module
    be = yandex_wordstat.backend(config)
    if not be:
        return _source("not_configured")
    if be["kind"] == "legacy":
        r = api_request("POST", f"{yandex_wordstat.LEGACY_API}/userInfo", be["token"], scheme="Bearer", body={})
    elif not probe:
        return dict(_source("not_probed"), backend="cloud")
    else:
        r = yandex_wordstat._call(be, "topRequests", {"phrase": "купить", "numPhrases": 1})
    out = _source(classify(r), None if r["ok"] else f"{r['status']}: {r['error']}")
    out["backend"] = be["kind"]
    return out


# Webmaster: "Used OAuth token is invalid or expired"; Metrika: "Invalid oauth_token".
AUTH_ERROR_MARKERS = ("INVALID_OAUTH_TOKEN", "INVALID_TOKEN", "EXPIRED_TOKEN", "TOKEN_EXPIRED",
                      "UNAUTHORIZED", "invalid oauth", "invalid or expired", "expired")
EXPIRY_WARN_DAYS = 14
WEBMASTER_BASE = "https://api.webmaster.yandex.net/v4"


def classify(r: dict) -> str:
    """Map an api_request result to a state: ok, token_invalid, no_access, scope_missing, rate_limited, network, api_error."""
    if r.get("ok"):
        return "ok"
    status, err = r.get("status"), str(r.get("error") or "")
    if status == 401 or any(m.lower() in err.lower() for m in AUTH_ERROR_MARKERS):
        return "token_invalid"
    if status == 403:
        return "scope_missing" if "required scope" in err.lower() else "no_access"
    if status == 429:
        return "rate_limited"
    if status is None:
        if "hostname mismatch" in err.lower() or "certificate is not valid for" in err.lower():
            return "endpoint_moved"
        return "network"
    return "api_error"


STATE_HINTS = {
    "token_invalid": "Токен отклонён (истёк или отозван). Обновите токен; без этого аудит не будет содержать данных.",
    "no_access": "Токен жив, но у аккаунта нет доступа к этому API или ресурсу.",
    "scope_missing": "Токен жив, но выпущен без нужного права. Для данных сайта Вебмастер требует scope COMMON, "
                     "это право webmaster:verify (webmaster:hostinfo даёт только внешние ссылки). Добавьте право "
                     "в OAuth-приложение и выпустите токен заново: старые токены новых прав не получают.",
    "rate_limited": "Лимит запросов. Повторите через минуту.",
    "network": "API недоступен по сети.",
    "api_error": "API вернул ошибку.",
    "endpoint_moved": "Хост API отдаёт чужой сертификат: API переехал. Для Вордстата - Yandex Cloud Search API "
                      "(wordstat_api_key + wordstat_folder_id, см. /seo yandex setup).",
    "not_probed": "Настроен, но не проверялся: запросы к Cloud Search API могут тарифицироваться. Проверка: --probe-wordstat.",
    "not_configured": "Токен не задан.",
}


def _source(state: str, detail: Optional[str] = None) -> dict:
    out = {"state": state}
    if state != "ok":
        out["hint"] = STATE_HINTS.get(state, "")
    if detail:
        out["detail"] = redact(detail)
    return out


def token_expiry(config: dict, today: Optional[dt.date] = None) -> Optional[dict]:
    """Days left before the configured token_expires date, or None if not set."""
    raw = config.get("token_expires")
    if not raw:
        return None
    try:
        exp = dt.date.fromisoformat(str(raw)[:10])
    except ValueError:
        return {"error": f"token_expires is not YYYY-MM-DD: {raw}"}
    left = (exp - (today or dt.date.today())).days
    return {"expires": exp.isoformat(), "days_left": left,
            "state": "expired" if left < 0 else "expiring" if left <= EXPIRY_WARN_DAYS else "ok"}


def _find_host(hosts: list, host: str) -> Optional[dict]:
    want = host_id_from_url(host)
    bare = want.split(":")[1]
    exact = [h for h in hosts if h.get("host_id") == want]
    if exact:
        return exact[0]
    same_name = [h for h in hosts if (h.get("host_id") or "").split(":")[1:2] == [bare]]
    return same_name[0] if same_name else None


def preflight(config: dict, host: Optional[str] = None, probe_wordstat: bool = False) -> dict:
    """
    Liveness check before an audit. Webmaster is the blocking source: an audit
    without it silently loses ИКС, diagnostics and queries.
    """
    out = {"sources": {}, "warnings": []}
    token = config.get("oauth_token")
    exp = token_expiry(config)
    if exp:
        out["token_expiry"] = exp
        if exp.get("state") == "expired":
            out["warnings"].append(f"token_expires {exp['expires']} уже прошёл")
        elif exp.get("state") == "expiring":
            out["warnings"].append(f"Токен истекает через {exp['days_left']} дн. ({exp['expires']}) - обновите заранее")
        elif exp.get("error"):
            out["warnings"].append(exp["error"])

    if not token:
        out["sources"]["webmaster"] = _source("not_configured")
        out["sources"]["metrika"] = _source("not_configured")
    else:
        r = api_request("GET", f"{WEBMASTER_BASE}/user", token)
        wm = _source(classify(r), None if r["ok"] else f"{r['status']}: {r['error']}")
        if r["ok"] and host:
            uid = r["data"].get("user_id")
            hr = api_request("GET", f"{WEBMASTER_BASE}/user/{uid}/hosts", token)
            if not hr["ok"]:
                wm = _source(classify(hr), f"hosts {hr['status']}: {hr['error']}")
            else:
                try:
                    found = _find_host(hr["data"].get("hosts", []), host)
                except ValueError as e:
                    found, wm = None, _source("api_error", str(e))
                if found is None and wm["state"] == "ok":
                    wm = {"state": "host_not_found",
                          "hint": "Токен жив, но сайта нет в Вебмастере этого аккаунта: другой аккаунт, другое зеркало "
                                  "(www/без www, http/https) или сайт не добавлен."}
                elif found is not None:
                    wm["host_id"] = found.get("host_id")
                    wm["verified"] = found.get("verified")
                    mirror = found.get("main_mirror")
                    if isinstance(mirror, dict):
                        mirror = mirror.get("unicode_host_url") or mirror.get("ascii_host_url")
                    if found.get("verified") is False:
                        wm["state"] = "host_unverified"
                        wm["hint"] = "Сайт добавлен, но права не подтверждены: данные Вебмастера недоступны."
                    if mirror:
                        out["warnings"].append(f"Сайт - неглавное зеркало, главное: {mirror}")
                        wm["main_mirror"] = mirror
                    if wm["state"] == "ok":
                        # the host list needs fewer rights than the data: probe one data endpoint
                        sr = api_request("GET", f"{WEBMASTER_BASE}/user/{uid}/hosts/{found.get('host_id')}/summary",
                                         token)
                        if not sr["ok"]:
                            keep = {k: wm[k] for k in ("host_id", "verified", "main_mirror") if k in wm}
                            wm = dict(_source(classify(sr), f"summary {sr['status']}: {sr['error']}"), **keep)
        out["sources"]["webmaster"] = wm
        r = api_request("GET", "https://api-metrika.yandex.net/management/v1/counters", token,
                        params={"per_page": 1})
        out["sources"]["metrika"] = _source(classify(r), None if r["ok"] else f"{r['status']}: {r['error']}")

    out["sources"]["wordstat"] = wordstat_status(config, probe=probe_wordstat)

    wm_state = out["sources"]["webmaster"]["state"]
    if wm_state == "not_configured":
        out["verdict"] = "no_token"
    elif wm_state != "ok":
        out["verdict"] = "blocked"
    elif any(s["state"] not in ("ok", "not_configured", "not_probed") for s in out["sources"].values()):
        out["verdict"] = "degraded"
    else:
        out["verdict"] = "ok"
    out["host"] = host
    return out


PREFLIGHT_EXIT = {"ok": 0, "degraded": 0, "blocked": 2, "no_token": 1}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Check Yandex API credentials for Claude SEO")
    parser.add_argument("--check", action="store_true", help="Probe Webmaster, Metrika and Wordstat")
    parser.add_argument("--preflight", action="store_true",
                        help="Liveness check before an audit; exit 2 if Webmaster is unusable")
    parser.add_argument("--host", help="--preflight: site that the audit is for (checks access to it)")
    parser.add_argument("--probe-wordstat", action="store_true",
                        help="--preflight: also make one real Cloud Wordstat request (may be billed)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    config = load_config()
    if args.preflight:
        result = preflight(config, args.host or config.get("default_host"), args.probe_wordstat)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"verdict: {result['verdict']}")
            for name, src in result["sources"].items():
                print(f"  {name:10s} {src['state']}  {src.get('hint', '')}")
            for w in result["warnings"]:
                print(f"  ! {w}")
        return PREFLIGHT_EXIT[result["verdict"]]
    if not args.preflight and not any(config.get(k) for k in (
            "oauth_token", "wordstat_token", "wordstat_api_key", "wordstat_iam_token")):
        result = {"configured": False,
                  "hint": f"Create {CONFIG_PATH} with oauth_token, or set YANDEX_OAUTH_TOKEN. See /seo yandex setup."}
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else result["hint"])
        return 1
    result = check(config) if args.check else {"configured": True}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for k, v in result.items():
            print(f"{k:22s} {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
