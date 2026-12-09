#!/usr/bin/env python3
"""
Yandex Wordstat client for Claude SEO - search demand for keyword research.

Two backends, chosen automatically:
  cloud  - Yandex Search API, Wordstat section (current):
           POST https://searchapi.api.cloud.yandex.net/v2/wordstat/{topRequests,dynamics,regions}
           Auth: service-account API key (scope yc.search-api.execute, role
           search-api.webSearch.user) or IAM token, plus folderId in the body.
           Config: wordstat_api_key or wordstat_iam_token, and wordstat_folder_id.
  legacy - the old OAuth Wordstat API at api.wordstat.yandex.net/v1. As of December 2026
           that host answers with the wordstat website certificate (TLS hostname
           mismatch), so it is only a fallback when no Cloud credentials are set.

Usage:
    python yandex_wordstat.py top "бензопила" [--region 65] [--limit 50] [--device phone] [--json]
    python yandex_wordstat.py dynamics "бензопила" [--region 65] [--period monthly] [--json]
    python yandex_wordstat.py regions "бензопила" [--type cities] [--json]
    python yandex_wordstat.py batch phrases.txt [--region 65] [--json]   # total demand per phrase
    python yandex_wordstat.py region-id "Новосибирск"                    # lookup from built-in table
    python yandex_wordstat.py backend                                    # which backend is configured

Wordstat operators work inside phrases: "!купить !бензопилу", "[купить бензопилу]", "бензопила -stihl".
"""

import argparse
import datetime as dt
import json
import os
import sys

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPTS_DIR)
from yandex_auth import api_request, load_config  # noqa: E402

CLOUD_API = "https://searchapi.api.cloud.yandex.net/v2/wordstat"
LEGACY_API = "https://api.wordstat.yandex.net/v1"
DEVICES = ("all", "desktop", "phone", "tablet")

# Yandex region ids (geobase) for the largest Russian cities. Full tree: /v1/getRegionsTree.
REGION_IDS = {
    "Россия": 225, "Москва": 213, "Москва и область": 1, "Санкт-Петербург": 2, "Новосибирск": 65,
    "Екатеринбург": 54, "Казань": 43, "Нижний Новгород": 47, "Челябинск": 56, "Красноярск": 62,
    "Самара": 51, "Уфа": 172, "Ростов-на-Дону": 39, "Омск": 66, "Краснодар": 35, "Воронеж": 193,
    "Пермь": 50, "Волгоград": 38, "Тюмень": 55, "Иркутск": 63, "Барнаул": 197, "Томск": 67,
    "Кемерово": 64, "Новокузнецк": 237, "Хабаровск": 76, "Владивосток": 75,
}


def backend(config=None):
    """
    Pick the Wordstat backend from config. Returns a dict (never printed: holds the secret)
    or None when nothing is configured.
    """
    c = config if config is not None else load_config()
    folder = c.get("wordstat_folder_id")
    if folder and c.get("wordstat_api_key"):
        return {"kind": "cloud", "token": c["wordstat_api_key"], "scheme": "Api-Key", "folder_id": str(folder)}
    if folder and c.get("wordstat_iam_token"):
        return {"kind": "cloud", "token": c["wordstat_iam_token"], "scheme": "Bearer", "folder_id": str(folder)}
    if c.get("wordstat_token"):
        return {"kind": "legacy", "token": c["wordstat_token"], "scheme": "Bearer"}
    return None


def describe(be):
    """Safe description of a backend (no secret)."""
    if not be:
        return {"backend": None}
    out = {"backend": be["kind"], "auth": "api_key" if be["scheme"] == "Api-Key" else "bearer"}
    if be["kind"] == "cloud":
        out["folder_id"] = be["folder_id"]
    return out


def _backend_or_exit():
    be = backend()
    if not be:
        print("Error: Wordstat is not configured. Set wordstat_api_key + wordstat_folder_id "
              "(Yandex Cloud Search API). See /seo yandex setup.", file=sys.stderr)
        sys.exit(1)
    return be


def _int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def _float(x):
    try:
        return round(float(x), 4)
    except (TypeError, ValueError):
        return None


def _regions(arg):
    return [int(x) for x in str(arg).split(",")] if arg else None


def _call(be, method, body):
    """method is the cloud name: topRequests, dynamics, regions (same names in legacy /v1)."""
    if be["kind"] == "cloud":
        body = dict(body, folderId=be["folder_id"])
        url = f"{CLOUD_API}/{method}"
    else:
        url = f"{LEGACY_API}/{method}"
    return api_request("POST", url, be["token"], scheme=be["scheme"], body=body)


def _devices(be, device):
    if not device or device == "all":
        return None
    return [f"DEVICE_{device.upper()}"] if be["kind"] == "cloud" else [device]


def _pairs(items):
    return [{"phrase": x.get("phrase"), "count": _int(x.get("count"))} for x in items or []]


def cmd_top(be, args):
    regions = _regions(args.region)
    body = {"phrase": args.phrase, "numPhrases": max(1, min(args.limit, 2000))}
    if regions:
        body["regions"] = [str(r) for r in regions] if be["kind"] == "cloud" else regions
    dev = _devices(be, getattr(args, "device", None))
    if dev:
        body["devices"] = dev
    r = _call(be, "topRequests", body)
    if r["ok"]:
        d = r["data"]
        top = _pairs(d.get("results") if "results" in d else d.get("topRequests"))
        total = _int(d.get("totalCount"))
        if total is None and top:
            total = top[0]["count"]  # legacy: the phrase itself is the first row
        r["data"] = {"phrase": args.phrase, "regions": regions, "backend": be["kind"],
                     "total_count": total, "top": top, "associations": _pairs(d.get("associations"))[:30]}
    return r


def _month_window(today=None):
    to_date = (today or dt.date.today()).replace(day=1) - dt.timedelta(days=1)
    from_date = (to_date - dt.timedelta(days=365)).replace(day=1)
    return from_date, to_date


def cmd_dynamics(be, args):
    from_date, to_date = _month_window()
    if args.period == "weekly":  # Monday .. Sunday
        from_date -= dt.timedelta(days=from_date.weekday())
        to_date -= dt.timedelta(days=(to_date.weekday() + 1) % 7)
    elif args.period == "daily":  # API rejects fromDate older than 60 days counted from today
        to_date = dt.date.today() - dt.timedelta(days=1)
        from_date = dt.date.today() - dt.timedelta(days=58)
    if be["kind"] == "cloud":
        body = {"phrase": args.phrase, "period": f"PERIOD_{args.period.upper()}",
                "fromDate": f"{from_date.isoformat()}T00:00:00Z", "toDate": f"{to_date.isoformat()}T00:00:00Z"}
    else:
        body = {"phrase": args.phrase, "period": args.period,
                "fromDate": from_date.isoformat(), "toDate": to_date.isoformat()}
    regions = _regions(args.region)
    if regions:
        body["regions"] = [str(x) for x in regions] if be["kind"] == "cloud" else regions
    dev = _devices(be, getattr(args, "device", None))
    if dev:
        body["devices"] = dev
    r = _call(be, "dynamics", body)
    if r["ok"]:
        rows = r["data"].get("results") if "results" in r["data"] else r["data"].get("dynamics")
        r["data"] = {"phrase": args.phrase, "period": args.period, "backend": be["kind"],
                     "points": [{"date": str(x.get("date") or "")[:10], "count": _int(x.get("count")),
                                 "share": _float(x.get("share"))} for x in rows or []]}
    return r


def cmd_regions(be, args):
    if be["kind"] == "cloud":
        body = {"phrase": args.phrase, "region": f"REGION_{args.type.upper()}"}
    else:
        body = {"phrase": args.phrase, "regionType": args.type}
    dev = _devices(be, getattr(args, "device", None))
    if dev:
        body["devices"] = dev
    r = _call(be, "regions", body)
    if r["ok"]:
        raw = r["data"].get("results") if "results" in r["data"] else r["data"].get("regions")
        rows = [{"region_id": _int(x.get("region", x.get("regionId"))), "count": _int(x.get("count")),
                 "share": _float(x.get("share")), "affinity_index": _float(x.get("affinityIndex"))}
                for x in raw or []]
        rows.sort(key=lambda x: -(x["count"] or 0))
        names = {v: k for k, v in REGION_IDS.items()}
        for row in rows:
            row["name"] = names.get(row["region_id"])
        r["data"] = {"phrase": args.phrase, "backend": be["kind"], "regions": rows[:args.limit]}
    return r


def cmd_batch(be, args):
    with open(args.phrase, encoding="utf-8") as f:
        phrases = [x.strip() for x in f if x.strip() and not x.startswith("#")]
    out = []
    for ph in phrases:
        args_one = argparse.Namespace(phrase=ph, region=args.region, limit=1, device=getattr(args, "device", None))
        r = cmd_top(be, args_one)
        out.append({"phrase": ph, "total_count": r["data"]["total_count"] if r["ok"] else None,
                    "error": None if r["ok"] else r["error"]})
    out.sort(key=lambda x: -(x["total_count"] or 0))
    return {"ok": True, "data": {"regions": _regions(args.region), "backend": be["kind"], "phrases": out}}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="Yandex Wordstat for Claude SEO (Cloud Search API or legacy)")
    p.add_argument("command", choices=["top", "dynamics", "regions", "batch", "region-id", "backend"])
    p.add_argument("phrase", nargs="?", help="phrase, file (batch) or city name (region-id)")
    p.add_argument("--region", help="Yandex region id(s), comma-separated, e.g. 213 or 65,54")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--period", default="monthly", choices=["monthly", "weekly", "daily"])
    p.add_argument("--type", default="cities", choices=["cities", "regions", "all"])
    p.add_argument("--device", default="all", choices=DEVICES)
    p.add_argument("--json", action="store_true")
    args = p.parse_args()
    if args.command == "backend":
        print(json.dumps(describe(backend()), ensure_ascii=False, indent=2))
        return 0
    if not args.phrase:
        p.error("phrase is required")
    if args.command == "region-id":
        hits = {k: v for k, v in REGION_IDS.items() if args.phrase.lower() in k.lower()}
        print(json.dumps(hits or {"error": "not in built-in table; use Wordstat getRegionsTree"},
                         ensure_ascii=False, indent=2))
        return 0 if hits else 1
    fn = {"top": cmd_top, "dynamics": cmd_dynamics, "regions": cmd_regions, "batch": cmd_batch}[args.command]
    r = fn(_backend_or_exit(), args)
    if not r["ok"]:
        print(f"Error ({r.get('status')}): {r['error']}", file=sys.stderr)
        return 1
    print(json.dumps(r["data"], ensure_ascii=False, indent=2 if args.json else 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
