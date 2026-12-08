#!/usr/bin/env python3
"""
SEO check for 1C-Bitrix sites (Aspro and other marketplace templates).

Problems that keep coming back on Bitrix shops and that generic crawlers report vaguely or not at all:

  * composite cache (X-Bitrix-Composite) off - pages built by PHP on every hit, slow TTFB;
  * catalog URL without trailing slash answers 200/404 instead of 301 to the slash version;
  * smart filter: a made-up filter value (/filter/<prop>-is-<value>/apply/) answers 200 - endless duplicates;
  * pagination past the last page (?PAGEN_1=9999) answers 200 - duplicate of the last page;
  * non-existent catalog section answers 200 (soft 404);
  * AggregateRating in product markup without any reviews on the page (Aspro demo default) - a fake
    rating, risk of a manual action in Google and of losing rich results in Yandex;
  * a separate mobile template (aspro-*-mobile): every template fix and markup must be repeated there.

Usage:
    python bitrix_seo_check.py https://site.ru [--catalog <section url>] [--product <card url>] [--json]

Without --catalog / --product the first catalog section and the first product link found are used.
Exit code 0 when no Critical/High finding, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from typing import Optional
from urllib.parse import urljoin, urlparse

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPTS_DIR)

from yandex_goods_check import UA_DESKTOP, UA_MOBILE, _f, extract_items, _first  # noqa: E402

SEV_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3, "Info": 4}
TEMPLATE_RE = re.compile(r"/bitrix/templates/([A-Za-z0-9_.\-]+)/")


def _fetch(url: str, ua: str = UA_DESKTOP, follow: bool = True) -> dict:
    from fetch_page import fetch_page
    t = time.monotonic()
    r = fetch_page(url, user_agent=ua, follow_redirects=follow, max_bytes=15_000_000)
    r["elapsed"] = round(time.monotonic() - t, 2)
    if isinstance(r.get("content"), bytes):
        r["content"] = r["content"].decode("utf-8", "ignore")
    return r


def _header(r: dict, name: str) -> str:
    for k, v in (r.get("headers") or {}).items():
        if k.lower() == name.lower():
            return v
    return ""


# ---------------------------------------------------------------- pure helpers (tested offline)

def is_bitrix(html: str, headers: dict) -> bool:
    hv = " ".join(f"{k}:{v}" for k, v in (headers or {}).items()).lower()
    return "bitrix" in hv or "/bitrix/templates/" in html or "/bitrix/js/" in html


def main_template(html: str) -> Optional[str]:
    """Most referenced /bitrix/templates/<name>/ (skips .default)."""
    counts: dict = {}
    for m in TEMPLATE_RE.findall(html):
        if m != ".default":
            counts[m] = counts.get(m, 0) + 1
    return max(counts, key=counts.get) if counts else None


def find_links(html: str, base: str) -> tuple[Optional[str], Optional[str]]:
    """(catalog section url, product url) guessed from /catalog/ links of the page."""
    host = urlparse(base).netloc
    sections, products = [], []
    for href in re.findall(r'href="(/catalog/[^"?#]+)"', html):
        u = urljoin(base, href)
        if urlparse(u).netloc != host or "/filter/" in u:
            continue
        depth = len([p for p in urlparse(u).path.split("/") if p])
        if depth == 2 and u.endswith("/"):
            sections.append(u)
        elif depth >= 4 and u.endswith("/"):
            products.append(u)
    return (sections[0] if sections else None), (products[0] if products else None)


def product_from_listing(html: str, base: str) -> Optional[str]:
    """First product URL from Product/Offer markup of a listing page."""
    def walk(obj):
        if isinstance(obj, dict):
            if obj.get("@type") in ("product", "offer", "listitem"):
                u = _first(obj, "url")
                if isinstance(u, str) and u and urlparse(urljoin(base, u)).path != urlparse(base).path:
                    return urljoin(base, u)
            for k, v in obj.items():
                if not k.startswith("@"):
                    r = walk(v)
                    if r:
                        return r
        elif isinstance(obj, list):
            for v in obj:
                r = walk(v)
                if r:
                    return r
        return None

    items = extract_items(html)
    return walk([i for i in items if i["@type"] in ("product", "offer")]) or         walk([i for i in items if i["@type"] in ("itemlist", "offercatalog")])


def deeper_link(html: str, base: str) -> Optional[str]:
    """First link one path level below base (a subsection)."""
    path = urlparse(base).path.rstrip("/") + "/"
    depth = len([p for p in path.split("/") if p])
    for href in re.findall(r'href="([^"?#]+)"', html):
        u = urljoin(base, href)
        pp = urlparse(u).path
        if pp.startswith(path) and "/filter/" not in pp and pp.endswith("/")                 and len([p for p in pp.split("/") if p]) == depth + 1:
            return u
    return None


def fake_rating(html: str) -> Optional[dict]:
    """AggregateRating present but no Review items / review count 0 on the page."""
    for item in extract_items(html):
        if item["@type"] not in ("product", "productgroup"):
            continue
        ar = _first(item, "aggregateRating")
        if not isinstance(ar, dict):
            continue
        reviews = [r for r in item.get("review", []) if isinstance(r, dict)]
        rating, count = _first(ar, "ratingValue"), _first(ar, "reviewCount") or _first(ar, "ratingCount")
        try:
            n = int(float(count or 0))
        except ValueError:
            n = 0
        if not reviews:
            return {"ratingValue": rating, "count": n, "source": item["@source"]}
    return None


# ---------------------------------------------------------------- checks

def check_site(site: str, catalog: Optional[str], product: Optional[str]) -> dict:
    site = site.rstrip("/") + "/"
    out: dict = {"site": site, "checks": {}, "findings": []}
    home = _fetch(site)
    if home.get("status_code") != 200:
        out["findings"].append(_f("Critical", "Главная не открывается", str(home.get("error") or home.get("status_code")), "Проверьте сайт"))
        return out
    html = home["content"]
    if not is_bitrix(html, home.get("headers")):
        out["findings"].append(_f("Info", "Сайт не похож на 1С-Битрикс", "нет /bitrix/ в коде и заголовках",
                                  "Проверка рассчитана на Битрикс; результаты ниже ориентировочные"))
    g_cat, _ = find_links(html, site)
    catalog = catalog or g_cat
    url = catalog
    for _ in range(4):  # спуститься по разделам до списка товаров
        if product or not url:
            break
        page = _fetch(url).get("content") or ""
        product = product_from_listing(page, url)
        url = deeper_link(page, url)
    if not product:
        out["findings"].append(_f("Info", "Карточка товара не найдена автоматически", "рейтинг не проверен",
                                  "Передайте --product <url карточки>"))
    out["checks"]["catalog"], out["checks"]["product"] = catalog, product

    # composite: второй запрос должен прийти из кеша
    again = _fetch(site)
    comp = _header(again, "X-Bitrix-Composite")
    out["checks"]["composite"] = comp or None
    out["checks"]["home_seconds"] = again.get("elapsed")
    if not comp:
        out["findings"].append(_f("Medium", "Композитный кеш не отвечает", f"нет X-Bitrix-Composite, главная за {again.get('elapsed')} с",
                                  "Включите композит (Настройки → Композитный сайт); после переустановки сервера "
                                  "проверьте bitrix/html_pages/.enabled и права на папку"))

    # шаблоны ПК / мобильный
    mob = _fetch(site, UA_MOBILE)
    td, tm = main_template(html), main_template(mob.get("content") or "")
    out["checks"]["template_desktop"], out["checks"]["template_mobile"] = td, tm
    if td and tm and td != tm:
        out["findings"].append(_f("Info", "Отдельный шаблон мобильной версии", f"ПК: {td}, моб: {tm}",
                                  "Любую правку шаблона и разметки повторяйте в мобильном; проверяйте обе версии"))

    if catalog:
        bare = catalog.rstrip("/")
        r = _fetch(bare, follow=False)
        if r.get("status_code") not in (301, 308):  # перепроверка: защита от ботов/лимиты дают случайные ответы
            time.sleep(1.5)
            r = _fetch(bare, follow=False)
        loc = _header(r, "Location")
        out["checks"]["no_slash"] = f"{r.get('status_code')} {loc}".strip()
        if r.get("status_code") not in (301, 308) or not loc.rstrip().endswith("/"):
            out["findings"].append(_f("Medium", "Адрес без слэша не перенаправляет 301 на адрес со слэшем",
                                      f"{bare} -> {r.get('status_code')} {loc}", "Настройте 301 на версию со слэшем (nginx или urlrewrite)"))
        tok = uuid.uuid4().hex[:6]
        for key, url, title, fix in (
            ("filter_junk", f"{catalog}filter/zz{tok}-is-qq{tok}/apply/", "Несуществующее значение фильтра отдаёт 200",
             "Отдавайте 404 для неизвестных свойств и значений умного фильтра: иначе бесконечные дубли"),
            ("pagen_junk", f"{catalog}?PAGEN_1=9999", "Страница пагинации за пределами отдаёт 200",
             "Отдавайте 404 (или 301 на последнюю) для номера страницы больше последней"),
            ("section_404", f"{site}catalog/zz-{tok}/", "Несуществующий раздел каталога отдаёт 200 (soft 404)",
             "Несуществующий раздел должен отдавать 404"),
        ):
            r = _fetch(url, follow=False)
            if r.get("status_code") == 200:
                time.sleep(1.5)
                r = _fetch(url, follow=False)
            out["checks"][key] = r.get("status_code")
            if r.get("status_code") == 200:
                out["findings"].append(_f("High" if key != "pagen_junk" else "Medium", title, url, fix))

    if product:
        r = _fetch(product)
        if r.get("status_code") == 200:
            fr = fake_rating(r["content"])
            out["checks"]["aggregate_rating"] = fr
            if fr:
                out["findings"].append(_f("High", "Рейтинг в разметке без отзывов на странице",
                                          f"{product}: ratingValue={fr['ratingValue']}, count={fr['count']}, отзывов в разметке нет",
                                          "Уберите AggregateRating, если на странице нет настоящих отзывов (в Аспро это часто демо-значение)"))
    return out


def _print(r: dict):
    print(f"\n=== {r['site']}")
    for k, v in r["checks"].items():
        print(f"  {k}: {v}")
    for f in sorted(r["findings"], key=lambda x: SEV_ORDER.get(x["severity"], 9)):
        print(f"  {f['severity']:8} {f['title']} - {f['evidence']}\n           -> {f['fix']}")
    if not r["findings"]:
        print("  OK: замечаний нет")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="1C-Bitrix SEO check")
    ap.add_argument("site")
    ap.add_argument("--catalog")
    ap.add_argument("--product")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = check_site(a.site, a.catalog, a.product)
    print(json.dumps(r, ensure_ascii=False, indent=2)) if a.json else _print(r)
    sys.exit(1 if any(x["severity"] in ("Critical", "High") for x in r["findings"]) else 0)


if __name__ == "__main__":
    main()
