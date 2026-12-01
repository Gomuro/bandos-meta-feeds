# BANDOS - Meta Commerce Manager product feeds

Daily-updated XML product feeds (RSS 2.0 + `g:` namespace) for the Meta (Facebook/Instagram)
catalogue of https://bandos.com.ua/ .

| Feed | URL |
|---|---|
| All menu | https://gomuro.github.io/bandos-meta-feeds/all.xml |
| Pizza | https://gomuro.github.io/bandos-meta-feeds/pizza.xml |
| Sushi & rolls | https://gomuro.github.io/bandos-meta-feeds/sushi.xml |
| Signature dishes | https://gomuro.github.io/bandos-meta-feeds/signature.xml |

## How it works

1. `build_feeds.py` reads the menu exactly as the site shows it (home page `__NEXT_DATA__` ->
   `catalog`: categories, dish ID, name, description, price, photo) and `sitemap.xml`.
2. It writes the 4 feeds + `index.html` + `report.json` into `public/`.
3. `validate_feeds.py` checks well-formedness, Meta required fields, price format, unique IDs
   (and, when run locally without `--offline`, image reachability/size and a live-site comparison).
4. GitHub Actions (`.github/workflows/build.yml`) runs this every day at 03:17 UTC and publishes
   `public/` to GitHub Pages. Free, no server, no secrets.

Polite crawling: 1.5 s between requests, ETag cache, normal requests only (home page + sitemap,
product pages only when needed). About 2 requests per day with the default config.

## Item fields

`id` (dish ID from the URL `/product/<id>`), `title`, `description` (HTML stripped; if the site has
no description the title is used, because Meta requires one), `availability`, `condition=new`,
`price` (`220.00 UAH`), `link`, `image_link`, `brand=BANDOS`, `google_product_category`
(Prepared Foods / Beverages), `product_type` (site category path, e.g. `Піца від BANDOS > Піца 30 см`).

## Configuration (`config.json`)

* **Signature dishes:** put the IDs or URLs into `feeds.signature.products`, e.g.
  `"products": [476, "https://bandos.com.ua/product/1020"]`, commit - the workflow rebuilds at once.
* **Pizza / sushi:** site category IDs (`21` = Піца від BANDOS, `114` = Суші та сети; sub-categories
  are included automatically).
* **`unlisted_products`:** products that exist in `sitemap.xml` but are hidden from the menu
  (sauces, toppings, bar/alcohol, old seasonal dishes). `skip` (default) / `out_of_stock` / `in_stock`.

## Availability

Products shown in the site menu = `in stock`. The site (Poster shop) does not publish a separate
stock flag, so a dish the restaurant hides from the menu disappears from the feed (Meta then removes
it from the catalogue on the next fetch).

## Run locally

```
python build_feeds.py
python validate_feeds.py --images 10 --compare 5
```
Python 3.9+, standard library only (Pillow optional, used to check image sizes).

If the build fails (site down / redesigned), the previous feeds stay online and GitHub e-mails the
repo owner.
