"""Build Meta (Facebook) Commerce Manager product feeds for bandos.com.ua.

Data source: the public site itself (Next.js, Poster shop).
  * Home page __NEXT_DATA__ -> pageProps.catalog: the menu as customers see it
    (categories + products with id, name, description, price, photo).
  * sitemap.xml -> every /product/<id> URL, used to detect products that exist
    on the site but are not shown in the menu ("unlisted").
  * /product/<id> pages are fetched only for unlisted products (and only when
    config says to include them), politely: delay between requests + ETag cache.

Output: RSS 2.0 + g: namespace XML files in ./public (one per feed) plus
index.html and a small report.json.

Standard library only. Usage:  python build_feeds.py [--out public]
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, ".cache")
G_NS = "http://base.google.com/ns/1.0"

NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


class Fetcher:
    """Polite HTTP GET: fixed delay between requests, ETag/Last-Modified cache, retries."""

    def __init__(self, user_agent, delay):
        self.ua = user_agent
        self.delay = delay
        self._last = 0.0
        self.requests = 0
        self.not_modified = 0
        os.makedirs(CACHE_DIR, exist_ok=True)

    def _cache_path(self, url):
        name = re.sub(r"[^A-Za-z0-9]+", "_", url)[-150:]
        return os.path.join(CACHE_DIR, name + ".json")

    def get(self, url, retries=3):
        cpath = self._cache_path(url)
        cached = None
        if os.path.exists(cpath):
            with open(cpath, encoding="utf-8") as f:
                cached = json.load(f)
        headers = {"User-Agent": self.ua, "Accept-Language": "uk,en;q=0.8"}
        if cached and cached.get("etag"):
            headers["If-None-Match"] = cached["etag"]
        if cached and cached.get("last_modified"):
            headers["If-Modified-Since"] = cached["last_modified"]

        for attempt in range(1, retries + 1):
            wait = self.delay - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            self.requests += 1
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=30) as r:
                    body = r.read().decode("utf-8")
                    entry = {"etag": r.headers.get("ETag"),
                             "last_modified": r.headers.get("Last-Modified"),
                             "body": body}
                    with open(cpath, "w", encoding="utf-8") as f:
                        json.dump(entry, f, ensure_ascii=False)
                    return body
            except urllib.error.HTTPError as e:
                if e.code == 304 and cached:
                    self.not_modified += 1
                    return cached["body"]
                if e.code in (404, 410):
                    return None
                err = e
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                err = e
            print(f"  [WARN] {url} attempt {attempt}: {err}", file=sys.stderr)
            time.sleep(5 * attempt)
        raise RuntimeError(f"Failed to fetch {url}: {err}")


def next_data(page_html):
    m = NEXT_DATA_RE.search(page_html or "")
    if not m:
        return None
    return json.loads(m.group(1))


def html_to_text(s):
    if not s:
        return ""
    s = re.sub(r"<\s*br\s*/?>|</p>|</li>|</div>", " ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = s.replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


def walk_catalog(categories, path=(), ids=()):
    """Yield (product, category_path_labels, category_id_chain) for the menu tree."""
    for c in categories or []:
        p = path + (c["label"].strip(),)
        i = ids + (c["id"],)
        for prod in c.get("products") or []:
            yield prod, p, i
        yield from walk_catalog(c.get("categories"), p, i)


def product_id_from_ref(ref):
    m = re.search(r"(\d+)\s*/?\s*$", str(ref))
    return int(m.group(1)) if m else None


def build_items(cfg, fetcher):
    site = cfg["site"].rstrip("/")
    home = fetcher.get(site + "/")
    data = next_data(home)
    if not data:
        raise RuntimeError("Home page has no __NEXT_DATA__ - site structure changed?")
    pp = data["props"]["pageProps"]
    catalog = pp.get("catalog")
    if not catalog:
        raise RuntimeError("pageProps.catalog missing - site structure changed?")
    cur = (pp.get("settings") or {}).get("currency", {}).get("iso_code")
    if cur and cur != cfg["currency"]:
        raise RuntimeError(f"Site currency is {cur}, config says {cfg['currency']}")

    items = {}  # pos_id -> item
    for prod, path, chain in walk_catalog(catalog):
        pid = int(prod["pos_id"])
        if pid in items:  # product listed in several categories
            items[pid]["category_ids"].update(chain)
            continue
        items[pid] = {
            "id": pid,
            "title": prod["name"].strip(),
            "description_html": prod.get("description") or "",
            "price": prod.get("price"),
            "photo": prod.get("photo"),
            "listed": True,
            "product_type": " > ".join(path),
            "category_ids": set(chain),
        }

    # Sitemap: detect products that exist on the site but are not in the menu.
    sitemap = fetcher.get(site + "/sitemap.xml") or ""
    sitemap_ids = [int(x) for x in re.findall(r"/product/(\d+)", sitemap)]
    unlisted_ids = [i for i in dict.fromkeys(sitemap_ids) if i not in items]
    stats = {"menu_products": len(items), "sitemap_products": len(set(sitemap_ids)),
             "unlisted_products": len(unlisted_ids)}

    mode = cfg.get("unlisted_products", "skip")
    wanted_unlisted = set(unlisted_ids) if mode != "skip" else set()
    # signature dishes may reference an unlisted product - fetch those too
    for ref in cfg["feeds"].get("signature", {}).get("products", []):
        pid = product_id_from_ref(ref)
        if pid and pid not in items:
            wanted_unlisted.add(pid)

    for pid in sorted(wanted_unlisted):
        page = fetcher.get(f"{site}/product/{pid}")
        d = next_data(page)
        prod = d and d["props"]["pageProps"].get("product")
        if not prod:
            print(f"  [WARN] product {pid}: no product data on page", file=sys.stderr)
            continue
        items[pid] = {
            "id": pid,
            "title": prod["name"].strip(),
            "description_html": prod.get("description") or "",
            "price": prod.get("price"),
            "photo": prod.get("photo"),
            "listed": False,
            "product_type": "",
            "category_ids": set(),
        }
    stats["unlisted_mode"] = mode
    return items, stats, site


def to_feed_item(it, cfg, site, availability):
    desc = html_to_text(it["description_html"]) or it["title"]
    drink = bool(it["category_ids"] & set(cfg.get("drink_category_ids", [])))
    gpc = cfg["google_product_category_drinks" if drink else "google_product_category_food"]
    return {
        "id": str(it["id"]),
        "title": it["title"][:200],
        "description": desc[:9999],
        "availability": availability,
        "condition": "new",
        "price": f"{float(it['price']):.2f} {cfg['currency']}",
        "link": f"{site}/product/{it['id']}",
        "image_link": it["photo"],
        "brand": cfg["brand"],
        "google_product_category": gpc,
        "product_type": it["product_type"],
    }


def render_rss(title, link, description, rows):
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<rss version="2.0" xmlns:g="{G_NS}">',
           "<channel>",
           f"<title>{escape(title)}</title>",
           f"<link>{escape(link)}</link>",
           f"<description>{escape(description)}</description>"]
    for r in rows:
        out.append("<item>")
        for k, v in r.items():
            if v in (None, ""):
                continue
            out.append(f"  <g:{k}>{escape(str(v))}</g:{k}>")
        out.append("</item>")
    out += ["</channel>", "</rss>", ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "public"))
    ap.add_argument("--config", default=os.path.join(HERE, "config.json"))
    args = ap.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = json.load(f)
    fetcher = Fetcher(cfg["user_agent"], float(cfg.get("request_delay_seconds", 1.5)))
    items, stats, site = build_items(cfg, fetcher)

    os.makedirs(args.out, exist_ok=True)
    mode = cfg.get("unlisted_products", "skip")
    generated = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    report = {"generated": generated, "stats": stats, "feeds": {}, "problems": []}

    for key, fc in cfg["feeds"].items():
        rows, missing = [], []
        if "products" in fc:
            for ref in fc["products"]:
                pid = product_id_from_ref(ref)
                it = items.get(pid)
                if not it:
                    missing.append(ref)
                    continue
                avail = "in stock" if it["listed"] else "out of stock"
                rows.append(to_feed_item(it, cfg, site, avail))
        else:
            cats = fc["categories"]
            for it in items.values():
                if it["listed"]:
                    if cats != "*" and not (it["category_ids"] & set(cats)):
                        continue
                    rows.append(to_feed_item(it, cfg, site, "in stock"))
                elif cats == "*" and mode != "skip":
                    avail = "in stock" if mode == "in_stock" else "out of stock"
                    rows.append(to_feed_item(it, cfg, site, avail))
        # basic sanity: drop rows that Meta would reject, but REPORT them
        good = []
        for r in rows:
            bad = [k for k in ("id", "title", "description", "price", "link", "image_link")
                   if not r.get(k)]
            if bad:
                report["problems"].append(f"{key}: item {r.get('id')} missing {bad} - skipped")
            else:
                good.append(r)
        xml = render_rss(fc["title"], site + "/",
                         f"{fc['title']}. Оновлено {generated}", good)
        ET.fromstring(xml.encode("utf-8"))  # must be well-formed
        with open(os.path.join(args.out, fc["file"]), "w", encoding="utf-8", newline="\n") as f:
            f.write(xml)
        report["feeds"][key] = {"file": fc["file"], "items": len(good)}
        if missing:
            report["problems"].append(f"{key}: not found on site: {missing}")
        print(f"[OK] {fc['file']}: {len(good)} items")

    report["http"] = {"requests": fetcher.requests, "not_modified": fetcher.not_modified}
    with open(os.path.join(args.out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    links = "\n".join(
        f'<li><a href="{escape(v["file"])}">{escape(cfg["feeds"][k]["title"])}</a> - {v["items"]} items</li>'
        for k, v in report["feeds"].items())
    with open(os.path.join(args.out, "index.html"), "w", encoding="utf-8") as f:
        f.write(f"""<!doctype html><html lang="uk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>BANDOS Meta feeds</title></head><body style="font-family:sans-serif;max-width:640px;margin:24px auto;padding:0 16px">
<h1>BANDOS - фіди для Meta Commerce Manager</h1><ul>{links}</ul>
<p>Оновлено: {generated}</p></body></html>
""")
    with open(os.path.join(args.out, ".nojekyll"), "w") as f:
        f.write("")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    # Fail the job (so GitHub e-mails the owner) if the menu came back empty / tiny.
    if stats["menu_products"] < 20:
        print("[FAIL] menu has fewer than 20 products - not publishing", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
