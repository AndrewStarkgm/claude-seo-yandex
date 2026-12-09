#!/usr/bin/env python3
"""
Commercial factors check for Yandex (online shops and service sites).

Yandex weighs trust and commercial signals of a shop much more than Google: contacts, legal details,
delivery / payment / return terms, a public offer, prices and a cart, and the SAME company data
everywhere (site pages, Organization markup, Яндекс Бизнес). Contradictions - a city in the home title
that the contacts page does not mention, different working hours in the footer and on the contacts
page, several phones - are found in audits only by eye; this script collects them.

What it does:
  1. Loads the home page, finds service pages by link text/URL: contacts, delivery, payment,
     returns, public offer, privacy policy, about / requisites (same host only, up to 12 pages).
  2. Looks for: tel: link, e-mail, ИНН / ОГРН(ИП), address, working hours, prices, cart link.
  3. Compares phones, hours and cities across pages and the Organization / LocalBusiness markup.

Usage:
    python yandex_commerce_check.py https://site.ru [--pages <url> ...] [--json]

Exit code 0 when no Critical/High finding, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Optional
from urllib.parse import urljoin, urlparse

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPTS_DIR)

from bs4 import BeautifulSoup  # noqa: E402
from yandex_goods_check import UA_DESKTOP, _f, _first, extract_items  # noqa: E402

SEV_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3, "Info": 4}

# page kind -> (link text / url patterns, severity if missing, why)
PAGE_KINDS = {
    "contacts": (r"контакт|contacts?\b", "High", "контакты с адресом и телефоном"),
    "delivery": (r"доставк|delivery|shipping", "Medium", "условия и стоимость доставки"),
    "payment": (r"оплат|payment", "Medium", "способы оплаты"),
    "returns": (r"возврат|обмен[а-я]*\b|return|garant|гарант", "Medium", "условия возврата и гарантии"),
    "offer": (r"оферт|offer|договор|terms|соглашени", "Medium", "публичная оферта / условия продажи"),
    "privacy": (r"политик|конфиденц|privacy|персональн|personal[-_]?data|/policy", "Medium", "политика обработки персональных данных (152-ФЗ)"),
    "about": (r"о компании|о нас|about|company|реквизит|requisite", "Low", "о компании / реквизиты"),
}

PHONE_RE = re.compile(r"(?:\+7|8)[\s\-(]*\d{3}[\s\-)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}")
INN_RE = re.compile(r"ИНН[\s:№]*(\d{10}|\d{12})\b")
OGRN_RE = re.compile(r"ОГРН(?:ИП)?[\s:№]*(\d{13}|\d{15})\b")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
HOURS_RE = re.compile(r"\b([01]?\d|2[0-4])[:.]([0-5]\d)\s*(?:до|[^\w\s:.,])\s*([01]?\d|2[0-4])[:.]([0-5]\d)\b")
PRICE_RE = re.compile(r"\d[\d\s ]*(?:[.,]\d{1,2})?\s*(?:₽|руб\.?|р\.)", re.I)
ADDRESS_RE = re.compile(r"(?:\bг\.\s*[А-ЯЁ][а-яё\-]+|\bул\.\s*[А-ЯЁ]|\bулиц[аы]\s+[А-ЯЁ]|\bпр(?:-кт|оспект)\.?\s*[А-ЯЁ]|\bш(?:оссе|\.)\s*[А-ЯЁ]?)")
CART_RE = re.compile(r'href="[^"]*(?:basket|cart|korzina|корзин)[^"]*"', re.I)

# stems of common city names for title-vs-contacts comparison
CITY_STEMS = {
    "Москв": "Москва", "Санкт-Петербург": "Санкт-Петербург", "Петербург": "Санкт-Петербург", "Екатеринбург": "Екатеринбург",
    "Новосибирск": "Новосибирск", "Казан": "Казань", "Нижн": "Нижний Новгород", "Челябинск": "Челябинск",
    "Самар": "Самара", "Омск": "Омск", "Ростов": "Ростов-на-Дону", "Уф": "Уфа", "Красноярск": "Красноярск",
    "Воронеж": "Воронеж", "Перм": "Пермь", "Волгоград": "Волгоград", "Краснодар": "Краснодар",
    "Тюмен": "Тюмень", "Саратов": "Саратов", "Ижевск": "Ижевск", "Барнаул": "Барнаул", "Иркутск": "Иркутск",
    "Хабаровск": "Хабаровск", "Владивосток": "Владивосток", "Ярославл": "Ярославль", "Томск": "Томск",
    "Оренбург": "Оренбург", "Кемеров": "Кемерово", "Рязан": "Рязань", "Сочи": "Сочи", "Тул": "Тула",
    "Калининград": "Калининград", "Люберц": "Люберцы", "Балаших": "Балашиха", "Подольск": "Подольск",
    "Химк": "Химки", "Мытищ": "Мытищи", "Королёв": "Королёв", "Королев": "Королёв", "Раменск": "Раменское",
    "Красногорск": "Красногорск", "Одинцов": "Одинцово", "Домодедов": "Домодедово", "Щёлков": "Щёлково",
    "Щелков": "Щёлково", "Серпухов": "Серпухов", "Коломн": "Коломна", "Электросталь": "Электросталь",
}
CITY_RE = re.compile(r"(?<![А-Яа-яЁё])(" + "|".join(sorted(map(re.escape, CITY_STEMS), key=len, reverse=True)) + r")[а-яё]*")


# ---------------------------------------------------------------- pure helpers (tested offline)

def norm_phone(p: str) -> str:
    d = re.sub(r"\D", "", p)
    return "7" + d[1:] if len(d) == 11 and d[0] in "78" else d


def norm_hours(h: tuple) -> str:
    return f"{int(h[0]):02d}:{h[1]}-{int(h[2]):02d}:{h[3]}"


_ADJ_END = re.compile(r"ск(ий|ая|ое|ого|ом|ой|ому|их|ую)$")


def cities(text: str) -> set:
    """City names in text. Street adjectives are not cities: «Волгоградский проспект» is Moscow."""
    out = set()
    for m in CITY_RE.finditer(text or ""):
        city = CITY_STEMS[m.group(1)]
        if _ADJ_END.search(m.group(0)) and not city.endswith("ское"):
            continue
        out.add(city)
    return out


def page_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "template"]):
        t.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True))


def signals(html: str) -> dict:
    text = page_text(html)
    tel = {norm_phone(m) for m in re.findall(r'href="tel:([^"]+)"', html)}
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(strip=True) if soup.title else ""
    return {
        "title": title,
        "tel_links": sorted(tel),
        "phones": sorted({norm_phone(m) for m in PHONE_RE.findall(text)} | tel),
        "emails": sorted({e.lower() for e in EMAIL_RE.findall(text) if not e.lower().endswith((".png", ".jpg", ".webp"))})[:5],
        "inn": sorted(set(INN_RE.findall(text))),
        "ogrn": sorted(set(OGRN_RE.findall(text))),
        "hours": sorted({norm_hours(h) for h in HOURS_RE.findall(text)}),
        "has_address": bool(ADDRESS_RE.search(text)),
        "prices": len(PRICE_RE.findall(text)),
        "cart_link": bool(CART_RE.search(html)),
        "cities": sorted(cities(text)),
        "title_cities": sorted(cities(title)),
    }


def org_markup(html: str) -> list:
    out = []
    for it in extract_items(html):
        if it["@type"] in ("organization", "localbusiness", "store", "onlinestore", "electronicsstore",
                           "homeandconstructionbusiness", "hardwarestore", "corporation"):
            addr = _first(it, "address")
            out.append({
                "type": it["@type"],
                "name": _first(it, "name"),
                "telephone": norm_phone(_first(it, "telephone") or "") or None,
                "address": (" ".join(str(_first(addr, k) or "") for k in ("addressLocality", "streetAddress")).strip()
                            if isinstance(addr, dict) else addr),
                "openingHours": [str(v) for v in it.get("openingHours", []) if v],
            })
    return out


def classify_links(html: str, base: str) -> dict:
    """kind -> first matching same-host URL."""
    host = urlparse(base).netloc
    found: dict = {}
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("tel:", "mailto:", "javascript:", "#")):
            continue
        u = urljoin(base, href).split("#")[0]
        if urlparse(u).netloc != host or urlparse(u).path in ("", "/"):
            continue
        hay = (a.get_text(" ", strip=True) + " " + urlparse(u).path).lower()
        for kind, (pat, _, _) in PAGE_KINDS.items():
            if kind not in found and re.search(pat, hay):
                found[kind] = u
    return found


# ---------------------------------------------------------------- check

def _fetch(url: str) -> dict:
    from fetch_page import fetch_page
    r = fetch_page(url, user_agent=UA_DESKTOP, max_bytes=15_000_000)
    if isinstance(r.get("content"), bytes):
        r["content"] = r["content"].decode("utf-8", "ignore")
    return r


def analyze(pages: dict, links: dict) -> list:
    """pages: url -> {'kind', 'signals', 'org'}; returns findings."""
    fs = []
    home = next((p for p in pages.values() if p["kind"] == "home"), None)
    allsig = [p["signals"] for p in pages.values()]
    for kind, (_, sev, why) in PAGE_KINDS.items():
        if kind not in links:
            fs.append(_f(sev, f"Не найдена страница: {why}", "нет ссылки с главной",
                         f"Добавьте страницу и ссылку на неё в шапку или подвал ({why})"))
    if home and not home["signals"]["tel_links"]:
        fs.append(_f("High", "На главной нет кликабельного телефона", "нет ссылки tel:",
                     "Телефон в шапке ссылкой tel: - сильный коммерческий сигнал"))
    if not any(s["inn"] or s["ogrn"] for s in allsig):
        fs.append(_f("High", "Нет ИНН / ОГРН на сайте", "не найдены на главной и служебных страницах",
                     "Укажите юрлицо, ИНН и ОГРН (подвал или «Реквизиты»); для магазина это требование закона и сигнал доверия"))
    if not any(s["has_address"] for s in allsig):
        fs.append(_f("Medium", "Не найден адрес", "нет «г.», «ул.» и т.п. на проверенных страницах",
                     "Укажите адрес склада/офиса/пункта выдачи на странице контактов"))
    if not any(s["emails"] for s in allsig):
        fs.append(_f("Low", "Не найден e-mail", "", "Укажите e-mail для связи"))
    if home and not home["signals"]["cart_link"]:
        fs.append(_f("Info", "На главной нет ссылки на корзину", "", "Если это магазин - корзина должна быть в шапке"))
    contacts = next((p for p in pages.values() if p["kind"] == "contacts"), None)
    if home and contacts and home["signals"]["hours"] and contacts["signals"]["hours"]:
        only_home = sorted(set(home["signals"]["hours"]) - set(contacts["signals"]["hours"]))
        if only_home:
            fs.append(_f("Medium", "Часы работы на главной не совпадают с контактами",
                         f"только на главной: {', '.join(only_home)}; в контактах: {', '.join(contacts['signals']['hours'])}",
                         "Часы в шапке/подвале, в контактах и в Яндекс Бизнесе должны совпадать"))
    phones = {ph for s in allsig for ph in s["phones"]}
    if len(phones) > 3:
        fs.append(_f("Low", f"Много разных телефонов: {len(phones)}", ", ".join(sorted(phones)[:8]),
                     "Убедитесь, что основной номер один и совпадает с Яндекс Бизнесом и разметкой"))
    if home:
        contact_cities = set()
        for p in pages.values():
            if p["kind"] in ("contacts", "about"):
                contact_cities |= set(p["signals"]["cities"])
        extra = set(home["signals"]["title_cities"]) - contact_cities
        if contact_cities and extra:
            fs.append(_f("High", "Город в title главной не совпадает с контактами",
                         f"title: {home['signals']['title']!r}; в контактах: {', '.join(sorted(contact_cities))}",
                         "Город в title должен совпадать с регионом сайта и адресом в контактах - иначе Яндекс путается с регионом"))
    orgs = [o for p in pages.values() for o in p["org"]]
    if not orgs:
        fs.append(_f("Low", "Нет разметки Organization / LocalBusiness", "",
                     "Добавьте Organization (name, telephone, address, openingHours) на главную или в контакты"))
    for o in orgs:
        if o["telephone"] and phones and o["telephone"] not in phones:
            fs.append(_f("Medium", "Телефон в разметке Organization не встречается на страницах",
                         f"разметка: {o['telephone']}", "Приведите телефон в разметке к телефону на сайте"))
        oc = cities(str(o.get("address") or ""))
        if oc and home and set(home["signals"]["title_cities"]) and not (oc & set(home["signals"]["title_cities"])):
            fs.append(_f("Medium", "Город в разметке Organization и в title главной разный",
                         f"разметка: {o.get('address')}; title: {home['signals']['title']}", "Согласуйте город"))
    if home and home["signals"]["prices"] == 0:
        fs.append(_f("Info", "На главной не видно цен", "", "Для магазина цены на главной и в каталоге - коммерческий сигнал"))
    return fs


def check(site: str, extra: list) -> dict:
    site = site.rstrip("/") + "/"
    out: dict = {"site": site, "pages": {}, "links": {}, "findings": []}
    home = _fetch(site)
    if home.get("status_code") != 200:
        out["findings"].append(_f("Critical", "Главная не открывается", str(home.get("error") or home.get("status_code")), ""))
        return out
    links = classify_links(home["content"], site)
    out["links"] = links
    todo = [("home", site, home)] + [(k, u, None) for k, u in links.items()] + [("extra", u, None) for u in extra]
    seen = set()
    for kind, url, resp in todo[:13]:
        if url in seen:
            continue
        seen.add(url)
        r = resp or _fetch(url)
        if r.get("status_code") != 200:
            out["findings"].append(_f("Medium", f"Страница «{kind}» не открывается", f"{url} -> {r.get('status_code') or r.get('error')}", "Исправьте ссылку"))
            continue
        out["pages"][url] = {"kind": kind, "signals": signals(r["content"]), "org": org_markup(r["content"])}
    out["findings"] += analyze(out["pages"], links)
    return out


def _print(r: dict):
    print(f"\n=== {r['site']}")
    for k, u in r["links"].items():
        print(f"  {k:9} {u}")
    for u, p in r["pages"].items():
        s = p["signals"]
        print(f"  [{p['kind']}] тел={len(s['phones'])} ИНН={','.join(s['inn']) or '-'} ОГРН={','.join(s['ogrn']) or '-'} "
              f"часы={','.join(s['hours']) or '-'} города={','.join(s['cities']) or '-'} цен={s['prices']}")
    for f in sorted(r["findings"], key=lambda x: SEV_ORDER.get(x["severity"], 9)):
        print(f"  {f['severity']:8} {f['title']} - {f['evidence']}\n           -> {f['fix']}")
    if not r["findings"]:
        print("  OK: замечаний нет")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Yandex commercial factors check")
    ap.add_argument("site")
    ap.add_argument("--pages", nargs="*", default=[], help="extra pages to include (e.g. a store page)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = check(a.site, a.pages)
    print(json.dumps(r, ensure_ascii=False, indent=2)) if a.json else _print(r)
    sys.exit(1 if any(x["severity"] in ("Critical", "High") for x in r["findings"]) else 0)


if __name__ == "__main__":
    main()
