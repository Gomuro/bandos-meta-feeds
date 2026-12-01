"""Validate generated feeds against Meta catalog feed rules + compare with the live site.

Usage: python validate_feeds.py [--dir public] [--images 10] [--compare 5] [--offline]
Exit code 1 if any hard error is found.
"""
import argparse
import io
import json
import os
import random
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
G = "{http://base.google.com/ns/1.0}"
REQUIRED = ["id", "title", "description", "availability", "condition",
            "price", "link", "image_link", "brand"]
AVAIL = {"in stock", "out of stock", "available for order", "discontinued", "preorder"}
COND = {"new", "refurbished", "used"}
PRICE_RE = re.compile(r"^\d+\.\d{2} [A-Z]{3}$")
NEXT_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def get(url, ua, binary=False):
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
        return r.status, r.headers.get("Content-Type", ""), body if binary else body.decode("utf-8")


def parse_feed(path):
    root = ET.parse(path).getroot()
    items = []
    for it in root.iter("item"):
        items.append({c.tag.replace(G, "g:"): (c.text or "").strip() for c in it})
    return root, items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.join(HERE, "public"))
    ap.add_argument("--images", type=int, default=10, help="how many image links to download (0 = none, -1 = all)")
    ap.add_argument("--compare", type=int, default=5)
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()
    cfg = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
    ua = cfg["user_agent"]
    rnd = random.Random(args.seed)
    errors, warnings = [], []
    all_items = {}

    for key, fc in cfg["feeds"].items():
        path = os.path.join(args.dir, fc["file"])
        try:
            root, items = parse_feed(path)
        except ET.ParseError as e:
            errors.append(f"{fc['file']}: NOT well-formed XML: {e}")
            continue
        if root.tag != "rss" or root.get("version") != "2.0":
            errors.append(f"{fc['file']}: root must be <rss version=2.0>")
        ids = set()
        for it in items:
            iid = it.get("g:id", "?")
            for f in REQUIRED:
                if not it.get("g:" + f):
                    errors.append(f"{fc['file']} id={iid}: missing {f}")
            if iid in ids:
                errors.append(f"{fc['file']}: duplicate id {iid}")
            ids.add(iid)
            if it.get("g:availability") not in AVAIL:
                errors.append(f"{fc['file']} id={iid}: bad availability {it.get('g:availability')}")
            if it.get("g:condition") not in COND:
                errors.append(f"{fc['file']} id={iid}: bad condition")
            pr = it.get("g:price", "")
            if not PRICE_RE.match(pr):
                errors.append(f"{fc['file']} id={iid}: bad price format '{pr}'")
            elif float(pr.split()[0]) <= 0:
                errors.append(f"{fc['file']} id={iid}: price is zero")
            if len(it.get("g:title", "")) > 200:
                errors.append(f"{fc['file']} id={iid}: title > 200 chars")
            if len(it.get("g:description", "")) > 9999:
                errors.append(f"{fc['file']} id={iid}: description > 9999 chars")
            if it.get("g:description") == it.get("g:title"):
                warnings.append(f"{fc['file']} id={iid}: no description on site, title used as description ({it.get('g:title')})")
            for f in ("link", "image_link"):
                if not it.get("g:" + f, "").startswith("https://"):
                    errors.append(f"{fc['file']} id={iid}: {f} not https")
            all_items[iid] = it
        print(f"[{'OK' if items or key == 'signature' else 'FAIL'}] {fc['file']}: {len(items)} items, {len(ids)} unique ids")
        if not items:
            warnings.append(f"{fc['file']}: feed is empty")

    # de-duplicate warnings that repeat across feeds
    warnings = list(dict.fromkeys(warnings))

    if not args.offline and all_items:
        pool = list(all_items.values())
        sample = pool if args.images < 0 else rnd.sample(pool, min(args.images, len(pool)))
        try:
            from PIL import Image
        except ImportError:
            Image = None
        print(f"\nImages ({len(sample)} checked):")
        for it in sample:
            url = it["g:image_link"]
            try:
                st, ct, body = get(url, ua, binary=True)
                dims = ""
                if Image:
                    w, h = Image.open(io.BytesIO(body)).size
                    dims = f"{w}x{h}"
                    if w < 500 or h < 500:
                        warnings.append(f"id={it['g:id']}: image {dims} smaller than Meta minimum 500x500")
                ok = st == 200 and ct.startswith("image/")
                print(f"  [{'OK' if ok else 'FAIL'}] id={it['g:id']} {st} {ct} {len(body)}B {dims}")
                if not ok:
                    errors.append(f"id={it['g:id']}: image not reachable ({st} {ct})")
            except Exception as e:
                errors.append(f"id={it['g:id']}: image error {e}")
                print(f"  [FAIL] id={it['g:id']} {e}")
            time.sleep(0.3)

        print(f"\nLive comparison ({args.compare} items):")
        for it in rnd.sample(pool, min(args.compare, len(pool))):
            time.sleep(cfg.get("request_delay_seconds", 1.5))
            st, _, page = get(it["g:link"], ua)
            p = json.loads(NEXT_RE.search(page).group(1))["props"]["pageProps"]["product"]
            live_price = f"{float(p['price']):.2f} {cfg['currency']}"
            checks = {
                "title": p["name"].strip() == it["g:title"],
                "price": live_price == it["g:price"],
                "image": p["photo"] == it["g:image_link"],
                "id": str(p["pos_id"]) == it["g:id"],
            }
            bad = [k for k, v in checks.items() if not v]
            print(f"  [{'OK' if not bad else 'FAIL'}] id={it['g:id']} | feed: {it['g:title']} / {it['g:price']} | live: {p['name'].strip()} / {live_price}")
            if bad:
                errors.append(f"id={it['g:id']}: differs from live site in {bad}")

    print("\nWARNINGS:" if warnings else "\nWARNINGS: none")
    for w in warnings:
        print("  [WARN]", w)
    print("ERRORS:" if errors else "ERRORS: none")
    for e in errors:
        print("  [FAIL]", e)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
