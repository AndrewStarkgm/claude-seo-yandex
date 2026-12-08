#!/usr/bin/env python3
"""
Demand without product: search queries that bring impressions but find nothing on the site.

Takes the queries people already search the site for in Yandex (Webmaster «Поисковые запросы»), or a
Wordstat phrase list, runs each one through the site's own search and reports the ones that return
no products. That is a ready list for the client: what to stock, what to name differently, or where
the site search is blind (article codes with spaces, Latin vs Cyrillic, typos).

Queries file formats:
  * text: one query per line, optional demand after a TAB: "автомат ва-201 с16\t140";
  * JSON: a list of objects with a query field (query / query_text / text / phrase) and an optional
    demand field (shows / impressions / count / demand), or {"queries": [...]} - the output of
    `yandex_webmaster.py queries --json` and of the MCP webmaster_get_search_queries tool both fit.

Usage:
    python yandex_demand_gap.py --queries q.txt --search-url "https://site.ru/catalog/?q={q}" [--limit 100] [--json]

A result page counts products by Product / Offer / ItemList markup; pass --item-regex to count
something else (e.g. a CSS class of a product tile). Requests are spaced by --delay seconds.
Exit code is always 0 (this is a report, not a gate).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from typing import Optional
from urllib.parse import quote_plus

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPTS_DIR)

from yandex_goods_check import UA_DESKTOP, extract_items  # noqa: E402

QUERY_KEYS = ("query", "query_text", "text", "phrase", "keyword")
DEMAND_KEYS = ("shows", "impressions", "count", "demand", "total_shows", "frequency")


def _num(v) -> int:
    try:
        return int(float(str(v).replace(" ", "").replace(",", ".")))
    except (TypeError, ValueError):
        return 0


def load_queries(raw: str) -> list:
    """-> [{'query', 'demand'}], de-duplicated case-insensitively, sorted by demand desc."""
    out: dict = {}
    raw = raw.lstrip("﻿")
    rows: list = []
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            data = data.get("queries") or data.get("data") or data.get("items") or []
        for o in data if isinstance(data, list) else []:
            if isinstance(o, str):
                rows.append((o, 0))
            elif isinstance(o, dict):
                q = next((o[k] for k in QUERY_KEYS if o.get(k)), None)
                ind = o.get("indicators") if isinstance(o.get("indicators"), dict) else {}
                d = next((o[k] for k in DEMAND_KEYS if o.get(k) is not None), None)
                if d is None:
                    d = next((ind[k] for k in ("TOTAL_SHOWS", "shows") if ind.get(k) is not None), 0)
                if q:
                    rows.append((q, _num(d)))
    except ValueError:
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            q, _, d = line.partition("\t")
            rows.append((q.strip(), _num(d)))
    for q, d in rows:
        k = re.sub(r"\s+", " ", q.lower().strip())
        if k and (k not in out or out[k]["demand"] < d):
            out[k] = {"query": q.strip(), "demand": d}
    return sorted(out.values(), key=lambda x: -x["demand"])


def count_results(html: str, item_regex: Optional[str] = None) -> int:
    if item_regex:
        return len(re.findall(item_regex, html))
    n = 0
    for it in extract_items(html):
        if it["@type"] in ("product", "offer"):
            n += 1
        elif it["@type"] in ("itemlist", "offercatalog"):
            n += len([x for x in it.get("itemListElement", []) if x])
    return n


def _fetch(url: str) -> dict:
    from fetch_page import fetch_page
    r = fetch_page(url, user_agent=UA_DESKTOP, max_bytes=15_000_000)
    if isinstance(r.get("content"), bytes):
        r["content"] = r["content"].decode("utf-8", "ignore")
    return r


def run(queries: list, search_url: str, item_regex: Optional[str], delay: float) -> list:
    res = []
    for q in queries:
        url = search_url.replace("{q}", quote_plus(q["query"]))
        r = _fetch(url)
        n = count_results(r["content"], item_regex) if r.get("status_code") == 200 else None
        res.append({**q, "results": n, "status": r.get("status_code") or r.get("error"), "url": url})
        time.sleep(delay)
    return res


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Search demand without products on the site")
    ap.add_argument("--queries", required=True, help="text or JSON file with queries")
    ap.add_argument("--search-url", required=True, help="site search URL with {q}, e.g. https://site.ru/catalog/?q={q}")
    ap.add_argument("--limit", type=int, default=100, help="top N queries by demand")
    ap.add_argument("--item-regex", help="regex counting product tiles instead of markup")
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if "{q}" not in a.search_url:
        ap.error("--search-url must contain {q}")
    with open(a.queries, encoding="utf-8") as fh:
        qs = load_queries(fh.read())[: a.limit]
    res = run(qs, a.search_url, a.item_regex, a.delay)
    zero = [r for r in res if r["results"] == 0]
    few = [r for r in res if r["results"] in (1, 2)]
    if a.json:
        print(json.dumps({"checked": len(res), "zero": zero, "few": few, "all": res}, ensure_ascii=False, indent=2))
        return
    print(f"Проверено запросов: {len(res)}; без товаров: {len(zero)}; 1-2 товара: {len(few)}")
    for title, rows in (("НИЧЕГО НЕ НАЙДЕНО", zero), ("1-2 ТОВАРА", few)):
        if rows:
            print(f"\n{title}:")
            for r in rows:
                print(f"  {r['demand']:>7}  {r['query']}   ({r['results']})")
    errs = [r for r in res if r["results"] is None]
    if errs:
        print(f"\nНе открылись: {len(errs)} (например {errs[0]['url']} -> {errs[0]['status']})")
    if len(res) > 3 and len(zero) == len(res):
        print("\nВнимание: ни на одной странице не найдено товаров - проверьте --search-url или задайте --item-regex")


if __name__ == "__main__":
    main()
