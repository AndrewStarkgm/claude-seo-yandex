# Яндекс Товары: фид и микроразметка

Источники: https://yandex.ru/support/merchants/ru/microdata (товары),
https://yandex.ru/support/merchants/ru/catalogs (каталоги), https://yandex.ru/support/merchants/ru/connect/about-feed (фиды).

Яндекс Товары берут товары из YML-фида или прямо с сайта и проверяют разметку страниц. Google-валидаторы
(Rich Results, `seo-schema`, `seo-ecommerce`) смотрят другие поля и **не замечают** того, что ломает Яндекс:
бренд, наличие и отдельную мобильную вёрстку. Поэтому для интернет-магазина на .ru всегда запускай
`yandex_goods_check.py`.

## Карточка товара: Product + offers

Формат - микроданные или JSON-LD. `offers` - схема `Offer` или `AggregateOffer`.

| Поле | Обязательно | Примечание |
|---|---|---|
| Product.name | да | |
| Product.brand | да | текст или Brand с name |
| Product.image | да | **URL**, не объект ImageObject |
| Product.description | нет | рекомендуется |
| offers.availability | да | InStock, PreOrder, BackOrder и т.п.; OutOfStock означает «недоступен» |
| offers.price (или lowPrice у AggregateOffer) | да | число больше 0 |
| offers.priceCurrency | да | RUB |

## Каталог: OfferCatalog

На странице только **один** OfferCatalog без вложенных списков. Все поля обязательны:
- у OfferCatalog: name, description, image;
- у каждого Offer в itemListElement: url, name, description, image, availability, price, priceCurrency.

Разметка каталога не обязательна, если товары приходят из фида или с карточек. Её отсутствие - это
рекомендация, а не ошибка.

## Типовые ошибки (встречены в аудитах)

1. **Бренда нет в разметке.** В Аспро бренд попадает в `itemprop="brand"` только внутри блока бренда,
   а блок выводится, только если у бренда есть логотип. Остальные товары остаются без бренда.
   Исправление - выводить бренд в разметку всегда, скрытым `<div itemprop="brand" itemscope ...><meta itemprop="name">`.
2. **Все товары размечены как OutOfStock, хотя их можно купить.** Шаблон считает наличие по общему остатку
   товара, а остатки ведутся по складам. В Битриксе это выглядит так: `b_catalog_product.QUANTITY = 0`,
   а остаток лежит в `b_catalog_store_product`. Ещё вариант - магазин продаёт под заказ.
   Как размечать товары под заказ (InStock или BackOrder, available в фиде) - **решение клиента**.
   Покажи ему цифры: сколько товаров на складе и сколько продаётся под заказ.
3. **Мобильная версия на отдельном шаблоне.** У Аспро это `aspro-*-mobile`. Правка десктопного шаблона
   её не затрагивает. Яндекс индексирует мобильную версию, поэтому разметку проверяй для обоих
   User-Agent: скрипт делает это сам.
4. **Фид расходится со страницей.** Цена в фиде без скидок или не того типа цены, наличие посчитано
   по-другому. Яндекс сверяет оффер с карточкой и отклоняет расхождения. Цену для фида бери тем же
   расчётом, что и сайт: в Битриксе `CCatalogProduct::GetOptimalPrice`.

## YML-фид: минимум

`<yml_catalog date>` → `<shop>`: name, company, url, currencies, categories, offers.

У оффера: `id`, `available`, `url`, `price` (`oldprice` - только при реальной скидке), `currencyId`,
`categoryId`, `picture` (абсолютные URL, до 10), `name`, `vendor`, `vendorCode`, `description`, `param`.
Срок поставки под заказ передавай в `sales_notes` или `delivery-options`.

Фид должен отдаваться по прямой ссылке с кодом 200 и обновляться по расписанию: Яндекс проверяет его
каждые 2 часа. Ссылку добавляют в кабинете: Яндекс Товары → Товары → Источники данных → Фиды.

## Команды

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/claude-seo" run yandex_goods_check.py page <карточка> <каталог> [--json]
"${CLAUDE_PLUGIN_ROOT}/scripts/claude-seo" run yandex_goods_check.py feed <url фида> --sample 5 [--json]
```

- `page` скачивает страницу с десктопным и мобильным User-Agent, проверяет обязательные поля и сравнивает версии.
- `feed` считает офферы без цены, фото, бренда и url, а также долю `available="false"`. Затем сверяет
  цену и наличие случайных офферов с разметкой их карточек.

Бери 3–5 карточек разных типов: в наличии, под заказ, со скидкой, бренд без логотипа. Добавь 1–2 страницы каталога.
