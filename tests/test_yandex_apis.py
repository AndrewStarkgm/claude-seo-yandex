"""Yandex Webmaster / Metrika / Wordstat clients: parsing and safety regressions."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

pytest.importorskip("requests")
import yandex_auth as ya  # noqa: E402
import yandex_metrika as ym  # noqa: E402
import yandex_webmaster as yw  # noqa: E402
import yandex_wordstat as yws  # noqa: E402


def ok(data):
    return {"ok": True, "data": data, "status": 200}


@pytest.fixture(autouse=True)
def _user_id(monkeypatch):
    monkeypatch.setattr(yw, "_user_id_cache", 42)


def test_host_id_formats():
    assert ya.host_id_from_url("https://Shop.Example.ru/catalog/") == "https:shop.example.ru:443"
    assert ya.host_id_from_url("http://example.ru") == "http:example.ru:80"
    assert ya.host_id_from_url("example.ru") == "https:example.ru:443"
    assert ya.host_id_from_url("https:example.ru:443") == "https:example.ru:443"
    with pytest.raises(ValueError):
        ya.host_id_from_url("ftp://example.ru")


def test_redact_hides_tokens():
    text = ("401 for header OAuth y0_AgAAAABBBBccccDDDDeeeeFFFFggggHHHH and Bearer abc.def-123 "
            "Api-Key AQVNsecretsecretsecretsecret1234 key AQVNotherotherotherother5678 iam t1.9euelZqabcdefghijklmnopq")
    out = ya.redact(text)
    assert "y0_AgAA" not in out and "abc.def-123" not in out
    assert "AQVNsecret" not in out and "AQVNother" not in out and "t1.9eu" not in out
    assert "<redacted>" in out


def test_summary_maps_fields():
    args = argparse.Namespace(host="https://example.ru")
    with patch.object(yw, "api_request", return_value=ok(
            {"sqi": 470, "searchable_pages_count": 120, "excluded_pages_count": 7,
             "site_problems": {"RECOMMENDATION": 2}})) as m:
        r = yw.cmd_summary("t", args)
    assert r["data"] == {"host": "https://example.ru", "iks_sqi": 470, "searchable_pages": 120,
                         "excluded_pages": 7, "site_problems": {"RECOMMENDATION": 2}}
    assert "/user/42/hosts/https%3Aexample.ru%3A443/summary" in m.call_args.args[1]


def test_diagnostics_present_only_sorted_by_severity():
    problems = {
        "NO_REGIONS": {"severity": "RECOMMENDATION", "state": "PRESENT"},
        "URL_ALERT_5XX": {"severity": "CRITICAL", "state": "PRESENT"},
        "THREATS": {"severity": "FATAL", "state": "ABSENT"},
    }
    args = argparse.Namespace(host="example.ru", all=False)
    with patch.object(yw, "api_request", return_value=ok({"problems": problems})):
        r = yw.cmd_diagnostics("t", args)
    codes = [p["code"] for p in r["data"]["problems"]]
    assert codes == ["URL_ALERT_5XX", "NO_REGIONS"]
    assert r["data"]["problems"][1]["note"].startswith("Регион")


def test_queries_ctr_and_totals():
    queries = [{"query_text": "бензопила купить", "indicators": {"TOTAL_SHOWS": 200, "TOTAL_CLICKS": 10,
                                                                  "AVG_SHOW_POSITION": 7.5}},
               {"query_text": "пила", "indicators": {"TOTAL_SHOWS": 0, "TOTAL_CLICKS": 0}}]
    args = argparse.Namespace(host="example.ru", days=28, limit=50, order_by="TOTAL_SHOWS")
    with patch.object(yw, "api_request", return_value=ok({"queries": queries})) as m:
        r = yw.cmd_queries("t", args)
    assert r["data"]["queries"][0]["ctr"] == 5.0
    assert r["data"]["queries"][1]["ctr"] == 0
    assert r["data"]["total_shows"] == 200 and r["data"]["total_clicks"] == 10
    sent = dict(m.call_args.kwargs["params"])
    assert sent["order_by"] == "TOTAL_SHOWS"


def _stats(day_values):
    out = []
    for date, imp, clk, pos in day_values:
        out += [{"date": date, "field": "IMPRESSIONS", "value": imp}, {"date": date, "field": "CLICKS", "value": clk},
                {"date": date, "field": "POSITION", "value": pos}, {"date": date, "field": "DEMAND", "value": imp + 1}]
    return out


def test_queries_from_query_analytics():
    # live shape, Dec 2026: daily statistics per query, landing page as popular_complementary_indicator
    items = [
        {"text_indicator": {"type": "QUERY", "value": "накладная розетка"},
         "popular_complementary_indicator": {"type": "URL", "value": "/catalog/rozetki/"},
         "statistics": _stats([("2026-11-22", 30, 1, 10.0), ("2026-11-23", 10, 1, 6.0)])},
        {"text_indicator": {"type": "QUERY", "value": "как подключить диммер"},
         "popular_complementary_indicator": {"type": "URL", "value": "/blog/dimmer/"},
         "statistics": _stats([("2026-11-22", 100, 6, 5.0)])},
    ]
    args = argparse.Namespace(host="example.ru", days=28, limit=50, order_by="TOTAL_SHOWS")
    with patch.object(yw, "api_request", return_value=ok({"count": 2, "text_indicator_to_statistics": items})) as m:
        r = yw.cmd_queries("t", args)
    d = r["data"]
    assert d["source"] == "query-analytics" and d["queries_total"] == 2
    assert [q["query"] for q in d["queries"]] == ["как подключить диммер", "накладная розетка"]
    rozetka = d["queries"][1]
    assert rozetka["shows"] == 40 and rozetka["clicks"] == 2 and rozetka["ctr"] == 5.0
    assert rozetka["avg_show_pos"] == 9.0  # weighted by impressions: (30*10 + 10*6) / 40
    assert rozetka["page"] == "/catalog/rozetki/"
    assert d["period"] == ["2026-11-22", "2026-11-23"]
    assert m.call_args.args[0] == "POST" and m.call_args.args[1].endswith("/query-analytics/list")


def test_queries_empty_popular_is_not_zero_traffic():
    # live case: legacy popular returns count 0 while the shows history has thousands
    def fake(method, url, token, **kw):
        if url.endswith("/query-analytics/list"):
            return {"ok": False, "status": 500, "error": "boom"}
        if url.endswith("/search-queries/popular"):
            return ok({"count": 0, "queries": []})
        return ok({"indicators": {"TOTAL_SHOWS": [{"date": "d1", "value": 5000.0}, {"date": "d2", "value": 0.0}]}})
    args = argparse.Namespace(host="example.ru", days=28, limit=50, order_by="TOTAL_SHOWS")
    with patch.object(yw, "api_request", side_effect=fake):
        d = yw.cmd_queries("t", args)["data"]
    assert d["source"] == "popular" and d["queries"] == []
    assert d["history_shows"] == 5000 and "unavailable, not zero" in d["warning"]


def test_recrawl_respects_quota_and_host(tmp_path):
    f = tmp_path / "urls.txt"
    f.write_text("https://example.ru/a/\nhttps://example.ru/b/\nhttps://other.ru/x/\n# c\n", encoding="utf-8")
    args = argparse.Namespace(host="https://example.ru", urls_file=str(f), dry_run=False)
    calls = []

    def fake(method, url, token, **kw):
        calls.append((method, url, kw.get("body")))
        if url.endswith("/recrawl/quota"):
            return ok({"daily_quota": 100, "quota_remainder": 1})
        return ok({})

    with patch.object(yw, "api_request", side_effect=fake):
        r = yw.cmd_recrawl("t", args)
    posts = [c for c in calls if c[0] == "POST"]
    assert len(posts) == 1 and posts[0][2] == {"url": "https://example.ru/a/"}
    assert r["data"]["submitted"] == 1 and r["data"]["skipped_foreign_host"] == 1


def test_recrawl_dry_run_sends_nothing(tmp_path):
    f = tmp_path / "urls.txt"
    f.write_text("https://example.ru/a/\n", encoding="utf-8")
    args = argparse.Namespace(host="example.ru", urls_file=str(f), dry_run=True)
    with patch.object(yw, "api_request", return_value=ok({"quota_remainder": 50})) as m:
        r = yw.cmd_recrawl("t", args)
    assert all(c.args[0] == "GET" for c in m.call_args_list)
    assert r["data"]["would_submit"] == 1


def test_metrika_rows_and_not_set():
    payload = {"data": [{"dimensions": [{"name": "yandex"}], "metrics": [120, 20.5, 2.1, 90]},
                        {"dimensions": [{"name": None}], "metrics": [3, 0, 1, 10]}],
               "totals": [123, 20, 2, 89], "sampled": False}
    with patch.object(ym, "api_request", return_value=ok(payload)):
        r = ym._report("t", 1, "2026-01-01", "2026-01-28", ym.METRICS, "ym:s:lastSearchEngineRoot")
    rows = r["data"]["rows"]
    assert rows[0]["dims"] == ["yandex"] and rows[0]["visits"] == 120
    assert rows[1]["dims"] == ["(not set)"]
    assert r["data"]["totals"]["visits"] == 123


def test_metrika_engine_filter():
    assert ym._engine_filter("yandex").endswith("ym:s:lastSearchEngineRoot=='yandex'")
    assert ym._engine_filter(None) == ym.ORGANIC


LEGACY = {"kind": "legacy", "token": "t", "scheme": "Bearer"}
CLOUD = {"kind": "cloud", "token": "k", "scheme": "Api-Key", "folder_id": "b1gfolder"}


def test_wordstat_legacy_top_parsing_and_bearer():
    data = {"totalCount": 5000, "topRequests": [{"phrase": "бензопила штиль", "count": 900}],
            "associations": [{"phrase": "цепь для бензопилы", "count": 300}]}
    args = argparse.Namespace(phrase="бензопила", region="65", limit=10)
    with patch.object(yws, "api_request", return_value=ok(data)) as m:
        r = yws.cmd_top(LEGACY, args)
    assert r["data"]["total_count"] == 5000 and r["data"]["regions"] == [65]
    assert m.call_args.kwargs["scheme"] == "Bearer"
    assert m.call_args.args[1] == yws.LEGACY_API + "/topRequests"
    assert m.call_args.kwargs["body"]["regions"] == [65]
    assert "folderId" not in m.call_args.kwargs["body"]


def test_wordstat_cloud_top_string_counts_and_folder():
    data = {"totalCount": "48885", "results": [{"phrase": "бензопила", "count": "48885"}],
            "associations": [{"phrase": "пила цепная", "count": "120"}]}
    args = argparse.Namespace(phrase="бензопила", region="213", limit=5000, device="phone")
    with patch.object(yws, "api_request", return_value=ok(data)) as m:
        r = yws.cmd_top(CLOUD, args)
    body = m.call_args.kwargs["body"]
    assert m.call_args.args[1] == "https://searchapi.api.cloud.yandex.net/v2/wordstat/topRequests"
    assert m.call_args.kwargs["scheme"] == "Api-Key"
    assert body["folderId"] == "b1gfolder" and body["regions"] == ["213"]
    assert body["numPhrases"] == 2000 and body["devices"] == ["DEVICE_PHONE"]
    assert r["data"]["total_count"] == 48885
    assert r["data"]["top"] == [{"phrase": "бензопила", "count": 48885}]
    assert r["data"]["associations"][0]["count"] == 120


def test_wordstat_legacy_total_falls_back_to_first_row():
    data = {"topRequests": [{"phrase": "бензопила", "count": 777}, {"phrase": "бензопила штиль", "count": 9}]}
    args = argparse.Namespace(phrase="бензопила", region=None, limit=1)
    with patch.object(yws, "api_request", return_value=ok(data)):
        assert yws.cmd_top(LEGACY, args)["data"]["total_count"] == 777


def test_wordstat_cloud_dynamics_enum_and_rfc3339():
    data = {"results": [{"date": "2026-10-01T00:00:00Z", "count": "1500", "share": "0.0123"}]}
    args = argparse.Namespace(phrase="бензопила", region=None, period="monthly")
    with patch.object(yws, "api_request", return_value=ok(data)) as m:
        r = yws.cmd_dynamics(CLOUD, args)
    body = m.call_args.kwargs["body"]
    assert body["period"] == "PERIOD_MONTHLY"
    assert body["fromDate"].endswith("-01T00:00:00Z") and body["toDate"].endswith("T00:00:00Z")
    assert r["data"]["points"] == [{"date": "2026-10-01", "count": 1500, "share": 0.0123}]


def test_wordstat_weekly_window_monday_to_sunday():
    args = argparse.Namespace(phrase="x", region=None, period="weekly")
    with patch.object(yws, "api_request", return_value=ok({"dynamics": []})) as m:
        yws.cmd_dynamics(LEGACY, args)
    body = m.call_args.kwargs["body"]
    import datetime as dt
    assert dt.date.fromisoformat(body["fromDate"]).weekday() == 0
    assert dt.date.fromisoformat(body["toDate"]).weekday() == 6


def test_wordstat_cloud_regions():
    data = {"results": [{"region": "65", "count": "10", "share": "0.1", "affinityIndex": "130.5"},
                        {"region": "213", "count": "90", "share": "0.9", "affinityIndex": "99"}]}
    args = argparse.Namespace(phrase="бензопила", type="cities", limit=10)
    with patch.object(yws, "api_request", return_value=ok(data)) as m:
        r = yws.cmd_regions(CLOUD, args)
    assert m.call_args.kwargs["body"]["region"] == "REGION_CITIES"
    assert r["data"]["regions"][0] == {"region_id": 213, "count": 90, "share": 0.9,
                                       "affinity_index": 99.0, "name": "Москва"}


def test_wordstat_backend_selection():
    assert yws.backend({"wordstat_api_key": "k", "wordstat_folder_id": "f", "wordstat_token": "t"})["kind"] == "cloud"
    assert yws.backend({"wordstat_iam_token": "i", "wordstat_folder_id": "f"})["scheme"] == "Bearer"
    assert yws.backend({"wordstat_api_key": "k", "wordstat_token": "t"})["kind"] == "legacy"  # no folder
    assert yws.backend({}) is None
    safe = yws.describe(yws.backend({"wordstat_api_key": "SECRET-KEY-123", "wordstat_folder_id": "f"}))
    assert "SECRET-KEY-123" not in str(safe) and safe["backend"] == "cloud"


def test_region_table_has_key_cities():
    for city in ("Москва", "Санкт-Петербург", "Новосибирск", "Красноярск", "Екатеринбург"):
        assert isinstance(yws.REGION_IDS[city], int)


def test_cloud_env_names_ai_studio(monkeypatch):
    monkeypatch.setattr(ya, "CONFIG_PATH", "/nonexistent/yandex-api.json")
    for e in ("YANDEX_CLOUD_API_KEY", "YANDEX_CLOUD_FOLDER_ID", "YANDEX_CLOUD_IAM_TOKEN"):
        monkeypatch.delenv(e, raising=False)
    monkeypatch.setenv("YANDEX_AI_STUDIO_API_KEY", "k1")
    monkeypatch.setenv("YANDEX_AI_STUDIO_FOLDER_ID", "f1")
    c = ya.load_config()
    assert c["wordstat_api_key"] == "k1" and c["wordstat_folder_id"] == "f1"
    monkeypatch.setenv("YANDEX_CLOUD_API_KEY", "k0")
    assert ya.load_config()["wordstat_api_key"] == "k0"


def test_metrika_find_counter_by_host():
    counters = [{"id": 1, "site2": {"site": "www.eks-electromarket.ru"}},
                {"id": 2, "site": "other.ru", "mirrors2": [{"site": "eks-electromarket.ru"}]},
                {"id": 3, "site": "eks-electromarket.ru.other.ru"}]
    assert ym.find_counter(counters, "https://eks-electromarket.ru/catalog/") == [1, 2]
    assert ym.find_counter(counters, "https://nope.ru") == []
