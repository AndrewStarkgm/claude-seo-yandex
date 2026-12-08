"""Yandex Products markup / feed check: offline regressions (no network)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

pytest.importorskip("bs4")
import yandex_goods_check as yg  # noqa: E402

# Aspro-style card as it was on a real shop before the fix: brand only inside the logo block
# (absent here), availability computed from total quantity = 0 although the item is buyable.
CARD_BROKEN = """
<div itemscope itemtype="http://schema.org/Product">
  <meta itemprop="name" content="Розетка AtlasDesign" />
  <meta itemprop="description" content="Механизм розетки" />
  <link href="/upload/iblock/1.jpg" itemprop="image"/>
  <div itemprop="offers" itemscope itemtype="http://schema.org/Offer">
    <link itemprop="availability" href="http://schema.org/OutOfStock" />
    <meta itemprop="price" content="630" />
    <meta itemprop="priceCurrency" content="RUB" />
  </div>
  <div class="props"><span itemprop="additionalProperty" itemscope itemtype="http://schema.org/PropertyValue">
    <meta itemprop="name" content="Артикул"><span itemprop="value">ATN1</span></span></div>
</div>
"""

CARD_OK = CARD_BROKEN.replace(
    "OutOfStock", "InStock"
).replace(
    '<meta itemprop="description"',
    '<div itemprop="brand" itemscope itemtype="https://schema.org/Brand" hidden>'
    '<meta itemprop="name" content="Systeme Electric" /></div><meta itemprop="description"',
)

# mobile template: Offer without availability
CARD_MOBILE = CARD_OK.replace('<link itemprop="availability" href="http://schema.org/InStock" />', "")

JSONLD_CARD = """<script type="application/ld+json">{"@context":"https://schema.org","@graph":[
 {"@type":"Product","name":"Кабель ВВГ","brand":{"@type":"Brand","name":"Конкорд"},
  "image":{"@type":"ImageObject","url":"https://x.ru/1.jpg"},
  "offers":{"@type":"AggregateOffer","lowPrice":"52.10","priceCurrency":"RUB","availability":"https://schema.org/InStock"}}]}
</script>"""

CATALOG = """
<ul itemscope itemtype="https://schema.org/OfferCatalog">
  <span itemprop="name">Розетки</span><span itemprop="description">Каталог розеток</span>
  <img src="https://x.ru/c.jpg" itemprop="image">
  <li itemprop="itemListElement" itemscope itemtype="https://schema.org/Offer">
    <span itemprop="name">Товар</span><span itemprop="description">Описание</span>
    <link itemprop="url" href="https://x.ru/p/1"><img src="https://x.ru/1.jpg" itemprop="image">
    <meta itemprop="price" content="750.00"><meta itemprop="priceCurrency" content="RUB">
    <link itemprop="availability" href="http://schema.org/InStock">
  </li>
  <li itemprop="itemListElement" itemscope itemtype="https://schema.org/Offer">
    <span itemprop="name">Без цены</span><link itemprop="url" href="https://x.ru/p/2">
  </li>
</ul>
"""


def titles(res):
    return [f["title"] for f in res["findings"]]


def test_broken_card_flags_missing_brand_and_out_of_stock():
    res = yg.analyze_html(CARD_BROKEN, "ПК")
    assert res["product"]["brand"] is None
    t = " | ".join(titles(res))
    assert "Product.brand" in t
    assert "недоступным (outofstock)" in t
    # property name inside additionalProperty must not leak into Product.name
    assert res["product"]["name"] == "Розетка AtlasDesign"


def test_ok_card_has_no_high_findings():
    res = yg.analyze_html(CARD_OK, "ПК")
    assert res["product"]["brand"] == "Systeme Electric"
    assert res["product"]["availability"] == "instock"
    assert res["product"]["price"] == "630"
    assert not [f for f in res["findings"] if f["severity"] in ("Critical", "High")]


def test_mobile_difference_is_reported():
    desk = yg.analyze_html(CARD_OK, "ПК")
    mob = yg.analyze_html(CARD_MOBILE, "моб")
    assert any("Offer.availability" in t for t in titles(mob))
    diff = yg.compare_versions(desk, mob)
    assert any("availability" in f["title"] for f in diff)


def test_mobile_without_product_markup():
    desk = yg.analyze_html(CARD_OK, "ПК")
    mob = yg.analyze_html("<html><body>нет разметки</body></html>", "моб")
    assert any("Мобильная версия без разметки" in f["title"] for f in yg.compare_versions(desk, mob))


def test_jsonld_aggregate_offer_and_imageobject():
    res = yg.analyze_html(JSONLD_CARD, "ПК")
    p = res["product"]
    assert p["brand"] == "Конкорд" and p["price"] == "52.10" and p["image"] == "https://x.ru/1.jpg"
    assert any("ImageObject" in t for t in titles(res))
    assert not [f for f in res["findings"] if f["severity"] in ("Critical", "High")]


def test_catalog_offer_fields():
    res = yg.analyze_html(CATALOG, "ПК")
    assert res["catalog"] == {"offer_catalog": 1, "offers": 2}
    t = " | ".join(titles(res))
    assert "нет price" in t and "нет availability" in t
    assert "OfferCatalog без" not in t


def test_feed_stats():
    xml = b"""<?xml version="1.0" encoding="UTF-8"?><yml_catalog date="2026-12-08"><shop><offers>
      <offer id="1" available="true"><url>https://x.ru/1</url><price>10</price><picture>https://x.ru/1.jpg</picture>
        <name>A</name><vendor>B</vendor></offer>
      <offer id="2" available="false"><url>https://x.ru/2</url><price>20</price><name>C</name></offer>
    </offers></shop></yml_catalog>"""
    st = yg.parse_feed(xml)
    assert st["offers"] == 2 and st["available_true"] == 1 and st["available_false"] == 1
    assert st["no_picture"] == 1 and st["no_vendor"] == 1 and st["no_price"] == 0
    assert [s["id"] for s in st["_sample_pool"]] == ["1", "2"]
