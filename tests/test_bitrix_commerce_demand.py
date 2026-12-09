"""Offline regressions: bitrix_seo_check, yandex_commerce_check, yandex_demand_gap (no network)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

pytest.importorskip("bs4")
import bitrix_seo_check as bx  # noqa: E402
import yandex_commerce_check as yc  # noqa: E402
import yandex_demand_gap as dg  # noqa: E402

# ---------------------------------------------------------------- bitrix

FAKE_RATING = """
<div itemscope itemtype="http://schema.org/Product"><meta itemprop="name" content="Розетка">
 <div itemprop="aggregateRating" itemscope itemtype="http://schema.org/AggregateRating">
  <meta itemprop="ratingValue" content="5"><meta itemprop="reviewCount" content="1"></div>
</div>"""

REAL_RATING = FAKE_RATING.replace(
    "</div>\n</div>",
    '</div><div itemprop="review" itemscope itemtype="http://schema.org/Review">'
    '<span itemprop="reviewBody">Хорошая</span></div>\n</div>',
)


def test_fake_rating_detected_and_real_one_passes():
    fr = bx.fake_rating(FAKE_RATING)
    assert fr and fr["ratingValue"] == "5" and fr["count"] == 1
    assert bx.fake_rating(REAL_RATING) is None
    assert bx.fake_rating("<html></html>") is None


def test_templates_and_bitrix_detection():
    html = ('<link href="/bitrix/templates/aspro-lite-mobile/styles.css"><script src="/bitrix/templates/.default/x.js">'
            '<img src="/bitrix/templates/aspro-lite-mobile/i.png">')
    assert bx.main_template(html) == "aspro-lite-mobile"
    assert bx.is_bitrix(html, {}) and bx.is_bitrix("", {"X-Powered-CMS": "Bitrix Site Manager"})
    assert not bx.is_bitrix("<html></html>", {"Server": "nginx"})


def test_links_and_listing_product():
    base = "https://shop.ru/"
    html = '<a href="/catalog/lampy/">Лампы</a><a href="/catalog/lampy/filter/a-is-b/apply/">f</a>'
    assert bx.find_links(html, base)[0] == "https://shop.ru/catalog/lampy/"
    assert bx.deeper_link('<a href="/catalog/lampy/led/">LED</a>', "https://shop.ru/catalog/lampy/") == \
        "https://shop.ru/catalog/lampy/led/"
    listing = ('<div itemscope itemtype="http://schema.org/ItemList"><div itemprop="itemListElement" itemscope '
               'itemtype="http://schema.org/Product"><a itemprop="url" href="/catalog/lampy/lampa-1/">x</a></div></div>')
    assert bx.product_from_listing(listing, "https://shop.ru/catalog/lampy/") == "https://shop.ru/catalog/lampy/lampa-1/"


# ---------------------------------------------------------------- commerce

HOME = """<html><head><title>Электротовары купить в Люберцах</title></head><body>
<header><a href="tel:+7 (929) 644-14-68">+7 (929) 644-14-68</a> Пн-Пт 9:00-18:00
<a href="/basket/">Корзина</a></header>
<a href="/contacts/">Контакты</a><a href="/help/delivery/">Доставка</a><a href="/help/payment/">Оплата</a>
<a href="/personal/">Личный кабинет</a>
<div>Розетка 630 ₽</div></body></html>"""

CONTACTS = """<html><body>Москва, ул. Ленина, 1. Телефон 8 929 644 14 68. Пн-Пт 09:00-19:00.
ИНН 502714197286 ОГРН 307502704600066 info@shop.ru</body></html>"""


def test_signals_parse_phone_inn_hours_city():
    s = yc.signals(CONTACTS)
    assert s["phones"] == ["79296441468"]
    assert s["inn"] == ["502714197286"] and s["ogrn"] == ["307502704600066"]
    assert s["hours"] == ["09:00-19:00"] and s["has_address"]
    assert s["cities"] == ["Москва"] and s["emails"] == ["info@shop.ru"]
    h = yc.signals(HOME)
    assert h["title_cities"] == ["Люберцы"] and h["tel_links"] == ["79296441468"] and h["cart_link"] and h["prices"] == 1


def test_links_classified_personal_is_not_privacy():
    links = yc.classify_links(HOME, "https://shop.ru/")
    assert links["contacts"].endswith("/contacts/") and links["delivery"].endswith("/delivery/")
    assert "privacy" not in links


def test_analyze_title_city_hours_and_missing_pages():
    links = yc.classify_links(HOME, "https://shop.ru/")
    pages = {
        "https://shop.ru/": {"kind": "home", "signals": yc.signals(HOME), "org": []},
        "https://shop.ru/contacts/": {"kind": "contacts", "signals": yc.signals(CONTACTS), "org": []},
    }
    titles = " | ".join(f["title"] for f in yc.analyze(pages, links))
    assert "Город в title главной не совпадает" in titles
    assert "Часы работы на главной не совпадают" in titles
    assert "условия возврата" in titles and "публичная оферта" in titles
    assert "Нет ИНН" not in titles and "кликабельного телефона" not in titles


def test_org_markup_phone():
    html = ('<script type="application/ld+json">{"@type":"Store","name":"ЕКС","telephone":"+7 929 644-14-68",'
            '"address":{"@type":"PostalAddress","addressLocality":"Москва","streetAddress":"ул. Ленина, 1"}}</script>')
    o = yc.org_markup(html)[0]
    assert o["telephone"] == "79296441468" and "Москва" in o["address"]


# ---------------------------------------------------------------- demand gap

def test_load_queries_text_and_json():
    q = dg.load_queries("щур\t60\nавтомат ВА-201\t140\nщур\t10\n# comment\n")
    assert [x["query"] for x in q] == ["автомат ВА-201", "щур"] and q[1]["demand"] == 60
    js = json.dumps({"queries": [{"query_text": "ce307", "indicators": {"TOTAL_SHOWS": 90}}, {"query": "гмл50-11", "shows": "40"}]})
    q = dg.load_queries(js)
    assert q == [{"query": "ce307", "demand": 90}, {"query": "гмл50-11", "demand": 40}]


def test_count_results():
    tiles = ('<div itemscope itemtype="http://schema.org/Product"><meta itemprop="name" content="a"></div>'
             '<div itemscope itemtype="http://schema.org/Product"><meta itemprop="name" content="b"></div>')
    assert dg.count_results(tiles) == 2
    assert dg.count_results("<div>ничего не найдено</div>") == 0
    assert dg.count_results('<div class="tile"></div><div class="tile"></div>', r'class="tile"') == 2


def test_street_adjective_is_not_a_city():
    # live eks-electromarket.ru: «Волгоградский проспект» is a Moscow street, not Volgograd
    assert yc.cities("Москва, ул. Волгоградский проспект д. 32") == {"Москва"}
    assert yc.cities("Рязанский проспект, Ярославское шоссе") == set()
    assert yc.cities("г. Люберцы, Раменское, в Раменском") == {"Люберцы", "Раменское"}


def test_info_queries_skipped_and_blind_search(monkeypatch):
    assert dg.is_info("что такое пуэ") and dg.is_info("шввп расшифровка") and dg.is_info('"как установить автомат')
    assert dg.is_info("osram или philips что лучше")
    assert not dg.is_info("накладная розетка") and not dg.is_info("реле времени на дин рейку")
    js = json.dumps({"queries": [{"query": "розетка анам купить", "shows": 44, "page": "/catalog/rozetki/anam/"}]})
    q = dg.load_queries(js)
    assert q[0]["page"] == "/catalog/rozetki/anam/"
    monkeypatch.setattr(dg, "_fetch", lambda url: {"status_code": 200, "content": "<div>пусто</div>"})
    res = dg.run(q + [{"query": "шинка", "demand": 5}], "https://shop.ru/catalog/?q={q}", None, 0)
    assert res[0]["blind"] is True and "blind" not in res[1]
