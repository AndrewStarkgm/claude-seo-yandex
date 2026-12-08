#!/usr/bin/env python3
"""
Yandex Products (Яндекс Товары) readiness check: product / catalog markup and the YML feed.

Yandex Products takes offers from a YML feed or straight from the site, and checks the page
markup itself (https://yandex.ru/support/merchants/ru/microdata, .../catalogs):

  Product card - schema.org Product + offers (Offer or AggregateOffer), microdata or JSON-LD.
    Required: name, brand, image (URL, not ImageObject), availability, price | lowPrice,
    priceCurrency. Recommended: description.
  Catalog / listing - ONE OfferCatalog per page, no nested lists, with name, description, image,
    and Offer items with url, name, description, image, availability, price, priceCurrency.

Google-oriented validators miss what breaks Yandex Products in practice, so this checks:
  * every required field, desktop AND mobile user agent separately (Aspro / Bitrix and many
    Russian CMSs render the mobile version from a separate template with its own markup);
  * availability = OutOfStock on a page you can buy from (stock kept per warehouse, product
    quantity 0) - Yandex then treats the item as unavailable;
  * brand shown only for brands with a logo (the brand block doubles as the markup);
  * feed <-> page: offer price and availability must match the card markup.

Usage:
    python yandex_goods_check.py page <url> [<url> ...] [--json]
    python yandex_goods_check.py feed <feed-url> [--sample 5] [--json]

Exit code 0 when no Critical/High finding, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from typing import Optional
from xml.etree import ElementTree as ET

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPTS_DIR)

try:
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover
    print("Error: beautifulsoup4 required. Install with: pip install beautifulsoup4", file=sys.stderr)
    sys.exit(1)

UA_DESKTOP = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
UA_MOBILE = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36")

PRODUCT_REQUIRED = ("name", "brand", "image")
OFFER_REQUIRED = ("availability", "price", "priceCurrency")
CATALOG_REQUIRED = ("name", "description", "image")
CATALOG_OFFER_REQUIRED = ("url", "name", "description", "image", "availability", "price", "priceCurrency")
AVAILABLE_VALUES = {"instock", "onlineonly", "limitedavailability", "instoreonly", "preorder", "presale", "backorder"}


# ---------------------------------------------------------------- parsing

def _type_name(t) -> str:
    """'http://schema.org/Product' / ['Product'] -> 'product'."""
    if isinstance(t, list):
        t = t[0] if t else ""
    return str(t or "").rstrip("/").rsplit("/", 1)[-1].lower()


def _md_value(el):
    if el.has_attr("itemscope"):
        return _md_item(el)
    if el.has_attr("content"):
        return el["content"].strip()
    for attr in ("href", "src", "data-src"):
        if el.name in ("a", "link", "img", "source", "area") and el.has_attr(attr) and el[attr].strip():
            return el[attr].strip()
    if el.name == "meta":
        return ""
    return el.get_text(" ", strip=True)


def _md_item(scope) -> dict:
    """Microdata item -> dict; property values are lists (a property may repeat)."""
    item = {"@type": _type_name(scope.get("itemtype", "")), "@source": "microdata"}

    def walk(node):
        for child in node.find_all(True, recursive=False):
            if child.has_attr("itemprop"):
                for prop in child["itemprop"].split():
                    item.setdefault(prop, []).append(_md_value(child))
            if not child.has_attr("itemscope"):
                walk(child)

    walk(scope)
    return item


def _ld_items(obj, out: list):
    if isinstance(obj, list):
        for o in obj:
            _ld_items(o, out)
    elif isinstance(obj, dict):
        if "@graph" in obj:
            _ld_items(obj["@graph"], out)
        if "@type" in obj:
            norm = {"@type": _type_name(obj["@type"]), "@source": "json-ld"}
            for k, v in obj.items():
                if k.startswith("@"):
                    continue
                vals = v if isinstance(v, list) else [v]
                norm[k] = [_ld_norm(x) for x in vals]
            out.append(norm)


def _ld_norm(v):
    if isinstance(v, dict) and "@type" in v:
        tmp: list = []
        _ld_items(v, tmp)
        return tmp[0] if tmp else v
    return v


def extract_items(html: str) -> list:
    """All top-level schema.org items from microdata and JSON-LD."""
    soup = BeautifulSoup(html, "lxml") if _has_lxml() else BeautifulSoup(html, "html.parser")
    items = [_md_item(s) for s in soup.find_all(attrs={"itemscope": True}) if not s.has_attr("itemprop")]
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            _ld_items(json.loads(script.string or ""), items)
        except (ValueError, TypeError):
            items.append({"@type": "invalid-json-ld", "@source": "json-ld"})
    return items


def _has_lxml() -> bool:
    try:
        import lxml  # noqa: F401
        return True
    except ImportError:
        return False


def _first(item: dict, prop: str):
    for v in item.get(prop, []):
        if isinstance(v, dict):
            return v
        if str(v).strip():
            return str(v).strip()
    return None


def _brand_name(item: dict) -> Optional[str]:
    b = _first(item, "brand")
    if isinstance(b, dict):
        return _first(b, "name")
    return b


def _image_url(item: dict) -> tuple[Optional[str], bool]:
    """(url, given_as_ImageObject)."""
    img = _first(item, "image")
    if isinstance(img, dict):
        return (_first(img, "url") or _first(img, "contentUrl")), True
    return img, False


# ---------------------------------------------------------------- checks

def _f(sev: str, title: str, evidence: str, fix: str) -> dict:
    return {"severity": sev, "title": title, "evidence": evidence, "fix": fix}


def check_product(item: dict, label: str) -> tuple[dict, list]:
    findings, summary = [], {}
    summary["name"] = _first(item, "name")
    summary["brand"] = _brand_name(item)
    summary["image"], as_obj = _image_url(item)
    summary["description"] = bool(_first(item, "description"))
    for prop in PRODUCT_REQUIRED:
        if not summary[prop]:
            fix = ("Выводите бренд в разметку всегда (например, скрытый "
                   "<div itemprop=\"brand\" itemscope itemtype=\"https://schema.org/Brand\"><meta itemprop=\"name\" ...>), "
                   "а не только в блоке бренда с логотипом") if prop == "brand" else f"Добавьте Product.{prop}"
            findings.append(_f("High", f"{label}: нет обязательного Product.{prop}",
                               f"{prop} не найден в разметке Product", fix))
    if as_obj:
        findings.append(_f("Medium", f"{label}: image задан объектом ImageObject",
                           "Яндекс Товары ждут image как URL", "Отдавайте image строкой-URL"))
    if not summary["description"]:
        findings.append(_f("Low", f"{label}: нет description", "Product.description пуст",
                           "Добавьте описание товара"))

    offer = _first(item, "offers")
    if not isinstance(offer, dict):
        findings.append(_f("Critical", f"{label}: нет offers (Offer/AggregateOffer)",
                           "Product без offers", "Добавьте offers по схеме Offer или AggregateOffer"))
        return summary, findings
    otype = offer.get("@type", "")
    summary["offer_type"] = otype
    if otype not in ("offer", "aggregateoffer"):
        findings.append(_f("High", f"{label}: offers не Offer/AggregateOffer", f"тип: {otype}",
                           "Используйте Offer или AggregateOffer"))
    price = _first(offer, "price") or (_first(offer, "lowPrice") if otype == "aggregateoffer" else None)
    summary["price"] = price
    summary["priceCurrency"] = _first(offer, "priceCurrency")
    avail = _first(offer, "availability")
    summary["availability"] = _type_name(avail) if avail else None
    for prop, val in (("price", price), ("priceCurrency", summary["priceCurrency"]), ("availability", avail)):
        if not val:
            findings.append(_f("High", f"{label}: нет обязательного Offer.{prop}", f"{prop} не найден в offers",
                               f"Добавьте Offer.{prop}" + (" (lowPrice для AggregateOffer)" if prop == "price" else "")))
    if price:
        try:
            if float(str(price).replace(",", ".").replace(" ", "")) <= 0:
                findings.append(_f("High", f"{label}: цена 0", f"price={price}", "Цена должна быть больше 0"))
        except ValueError:
            findings.append(_f("High", f"{label}: цена не число", f"price={price}",
                               "price - число без пробелов и валюты"))
    if summary["availability"] and summary["availability"] not in AVAILABLE_VALUES:
        findings.append(_f("High", f"{label}: товар размечен недоступным ({summary['availability']})",
                           f"availability={avail}",
                           "Если товар можно купить (под заказ, со склада) - это ошибка шаблона: частая причина - "
                           "доступность считается по общему остатку товара, а остатки ведутся по складам "
                           "(Битрикс: b_catalog_product.QUANTITY=0, остаток в b_catalog_store_product). "
                           "Как размечать товары под заказ - решение клиента"))
    return summary, findings


def check_catalog(items: list, label: str) -> tuple[dict, list]:
    cats = [i for i in items if i["@type"] == "offercatalog"]
    findings = []
    if not cats:
        return {"offer_catalog": 0}, []
    if len(cats) > 1:
        findings.append(_f("Medium", f"{label}: OfferCatalog больше одного", f"{len(cats)} шт.",
                           "На странице должен быть один OfferCatalog без вложенных списков"))
    cat = cats[0]
    for prop in CATALOG_REQUIRED:
        if not _first(cat, prop):
            findings.append(_f("Medium", f"{label}: OfferCatalog без {prop}", f"{prop} пуст",
                               f"Добавьте OfferCatalog.{prop}"))
    offers = [o for o in cat.get("itemListElement", []) if isinstance(o, dict)]
    bad = {}
    for o in offers:
        for prop in CATALOG_OFFER_REQUIRED:
            if not _first(o, prop):
                bad[prop] = bad.get(prop, 0) + 1
    for prop, n in bad.items():
        findings.append(_f("Medium", f"{label}: у Offer в каталоге нет {prop}", f"{n} из {len(offers)}",
                           f"Добавьте {prop} каждому Offer"))
    return {"offer_catalog": len(cats), "offers": len(offers)}, findings


def analyze_html(html: str, label: str) -> dict:
    items = extract_items(html)
    products = [i for i in items if i["@type"] in ("product", "productgroup")]
    result = {"label": label, "types": sorted({i["@type"] for i in items}), "findings": []}
    if products:
        result["product"], f = check_product(products[0], label)
        result["findings"] += f
        if len(products) > 1:
            srcs = {p["@source"] for p in products}
            result["findings"].append(_f("Low", f"{label}: Product размечен {len(products)} раза",
                                         f"источники: {', '.join(sorted(srcs))}",
                                         "Оставьте одну полную разметку Product, иначе значения могут расходиться"))
    result["catalog"], f = check_catalog(items, label)
    result["findings"] += f
    return result


def compare_versions(desk: dict, mob: dict) -> list:
    out = []
    dp, mp = desk.get("product") or {}, mob.get("product") or {}
    if dp and not mp:
        out.append(_f("High", "Мобильная версия без разметки Product", "на ПК Product есть, на телефоне нет",
                      "Проверьте шаблон мобильной версии (Аспро: aspro-*-mobile) - разметку надо добавлять туда отдельно"))
    for k in ("price", "availability", "brand"):
        if dp and mp and (dp.get(k) or None) != (mp.get(k) or None):
            out.append(_f("High", f"ПК и мобильная версия расходятся: {k}", f"ПК={dp.get(k)!r}, моб={mp.get(k)!r}",
                          "Яндекс индексирует мобильную версию - разметка должна совпадать"))
    if desk.get("catalog", {}).get("offer_catalog") and not mob.get("catalog", {}).get("offer_catalog"):
        out.append(_f("Medium", "OfferCatalog только на ПК", "в мобильной версии нет", "Добавьте в мобильный шаблон"))
    return out


# ---------------------------------------------------------------- network

def _fetch(url: str, ua: str, max_bytes: int = 15_000_000) -> dict:
    from fetch_page import fetch_page
    return fetch_page(url, user_agent=ua, max_bytes=max_bytes)


def check_page(url: str) -> dict:
    out = {"url": url, "versions": {}, "findings": []}
    for label, ua in (("ПК", UA_DESKTOP), ("моб", UA_MOBILE)):
        r = _fetch(url, ua)
        if r.get("error") or r.get("status_code") != 200:
            out["findings"].append(_f("High", f"{label}: страница не открылась",
                                      str(r.get("error") or r.get("status_code")), "Проверьте URL"))
            continue
        v = analyze_html(r["content"] if isinstance(r["content"], str) else r["content"].decode("utf-8", "ignore"), label)
        out["versions"][label] = v
        out["findings"] += v["findings"]
    if len(out["versions"]) == 2:
        out["findings"] += compare_versions(out["versions"]["ПК"], out["versions"]["моб"])
    if not any(v.get("product") or v.get("catalog", {}).get("offer_catalog") for v in out["versions"].values()):
        out["findings"].append(_f("Info", "Нет разметки Product и OfferCatalog",
                                  "если это карточка товара или каталог - Яндекс Товары её не увидят",
                                  "Карточка: Product+Offer; список товаров: OfferCatalog"))
    return out


def parse_feed(xml_bytes: bytes) -> dict:
    root = ET.fromstring(xml_bytes)
    offers = root.findall(".//offers/offer")
    st = {"offers": len(offers), "available_true": 0, "available_false": 0,
          "no_price": 0, "no_picture": 0, "no_vendor": 0, "no_name": 0, "no_url": 0}
    sample = []
    for o in offers:
        st["available_" + ("false" if o.get("available") == "false" else "true")] += 1
        price = (o.findtext("price") or "").strip()
        if not price:
            st["no_price"] += 1
        if o.find("picture") is None:
            st["no_picture"] += 1
        if not (o.findtext("vendor") or "").strip():
            st["no_vendor"] += 1
        if not ((o.findtext("name") or "").strip() or (o.findtext("model") or "").strip()):
            st["no_name"] += 1
        url = (o.findtext("url") or "").strip()
        if not url:
            st["no_url"] += 1
        else:
            sample.append({"id": o.get("id"), "url": url, "price": price, "available": o.get("available") != "false"})
    st["_sample_pool"] = sample
    return st


def check_feed(url: str, n_sample: int) -> dict:
    out = {"feed": url, "findings": []}
    r = _fetch(url, UA_DESKTOP, max_bytes=300_000_000)
    if r.get("error") or r.get("status_code") != 200:
        out["findings"].append(_f("Critical", "Фид не скачивается", str(r.get("error") or r.get("status_code")),
                                  "Фид должен отдаваться по прямой ссылке с кодом 200"))
        return out
    raw = r["content"].encode("utf-8") if isinstance(r["content"], str) else r["content"]
    try:
        st = parse_feed(raw)
    except ET.ParseError as e:
        out["findings"].append(_f("Critical", "Фид - невалидный XML", str(e), "Исправьте генерацию фида"))
        return out
    pool = st.pop("_sample_pool")
    out["stats"] = st
    n = st["offers"] or 1
    for key, sev, title, fix in (("no_price", "High", "без цены", "Заполните <price>"),
                                 ("no_url", "High", "без url", "Заполните <url> карточки"),
                                 ("no_picture", "Medium", "без фото", "Добавьте <picture> (абсолютный URL)"),
                                 ("no_vendor", "Medium", "без vendor (бренда)", "Заполните <vendor>")):
        if st[key]:
            out["findings"].append(_f(sev, f"Офферы {title}", f"{st[key]} из {st['offers']}", fix))
    if st["available_false"] / n > 0.5:
        out["findings"].append(_f("High", "Больше половины офферов available=\"false\"",
                                  f"{st['available_false']} из {st['offers']}",
                                  "Яндекс может не показывать недоступные товары. Если их можно заказать - "
                                  "согласуйте с клиентом available=\"true\" и срок в sales_notes/delivery-options"))
    random.seed(len(pool))
    for s in random.sample(pool, min(n_sample, len(pool))):
        page = _fetch(s["url"], UA_DESKTOP)
        if page.get("status_code") != 200:
            out["findings"].append(_f("High", "Ссылка из фида не открывается", f"{s['url']} -> {page.get('status_code') or page.get('error')}",
                                      "url оффера должен вести на живую карточку"))
            continue
        html = page["content"] if isinstance(page["content"], str) else page["content"].decode("utf-8", "ignore")
        prod = analyze_html(html, "ПК").get("product") or {}
        try:
            same_price = abs(float(prod.get("price") or -1) - float(s["price"])) < 0.01
        except ValueError:
            same_price = False
        if not same_price:
            out["findings"].append(_f("High", "Цена в фиде не совпадает с карточкой",
                                      f"оффер {s['id']}: фид {s['price']}, страница {prod.get('price')}",
                                      "Берите цену для фида тем же расчётом, что и на сайте (скидки, тип цены)"))
        page_avail = (prod.get("availability") or "") in AVAILABLE_VALUES
        if prod.get("availability") and page_avail != s["available"]:
            out["findings"].append(_f("High", "Наличие в фиде не совпадает с разметкой карточки",
                                      f"оффер {s['id']}: фид available={str(s['available']).lower()}, страница {prod.get('availability')}",
                                      "Наличие в фиде и в availability карточки должно считаться одинаково"))
    out["checked_offers"] = min(n_sample, len(pool))
    return out


SEV_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3, "Info": 4}


def _print(report: dict):
    head = report.get("url") or report.get("feed")
    print(f"\n=== {head}")
    if "stats" in report:
        print("  " + ", ".join(f"{k}={v}" for k, v in report["stats"].items()))
    for label, v in report.get("versions", {}).items():
        p = v.get("product")
        if p:
            print(f"  [{label}] name={'да' if p.get('name') else 'НЕТ'} brand={p.get('brand') or 'НЕТ'} "
                  f"image={'да' if p.get('image') else 'НЕТ'} price={p.get('price')} {p.get('priceCurrency') or ''} "
                  f"availability={p.get('availability')}")
        if v.get("catalog", {}).get("offer_catalog"):
            print(f"  [{label}] OfferCatalog: offers={v['catalog'].get('offers')}")
    for f in sorted(report["findings"], key=lambda x: SEV_ORDER.get(x["severity"], 9)):
        print(f"  {f['severity']:8} {f['title']} - {f['evidence']}\n           -> {f['fix']}")
    if not report["findings"]:
        print("  OK: замечаний нет")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Yandex Products markup and feed check")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("page", help="Product card or catalog page(s), desktop + mobile")
    p.add_argument("urls", nargs="+")
    p.add_argument("--json", action="store_true")
    f = sub.add_parser("feed", help="YML feed: stats + price/availability vs pages")
    f.add_argument("url")
    f.add_argument("--sample", type=int, default=5)
    f.add_argument("--json", action="store_true")
    a = ap.parse_args()
    reports = [check_page(u) for u in a.urls] if a.cmd == "page" else [check_feed(a.url, a.sample)]
    if a.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    else:
        for r in reports:
            _print(r)
    bad = any(x["severity"] in ("Critical", "High") for r in reports for x in r["findings"])
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
