"""Second pass: replace weak Commons search hits with clean product shots.

Wikipedia lead images for generic goods, exact Commons titles for products.
Run: python download_images3.py
"""
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request

from PIL import Image

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "static", "images")
UA = "PanganiStore/1.0 (https://github.com/mwendajames030-wq/pangani-vape-store)"

WIKI = {
    "boxers.jpg": "Boxer shorts",
    "cookware.jpg": "Cookware and bakeware",
    "diapers.jpg": "Diaper",
    "dumbbell.jpg": "Dumbbell",
    "headset.jpg": "Headset (audio)",
    "lipstick.jpg": "Lipstick",
    "monitor.jpg": "Computer monitor",
    "mouse.jpg": "Computer mouse",
    "serum.jpg": "Serum (cosmetics)",
    "stroller.jpg": "Baby transport",
    "tote.jpg": "Tote bag",
    "washer.jpg": "Washing machine",
    "flask.jpg": "Vacuum flask",
    "yoga_mat.jpg": "Yoga mat",
    "cooking_oil.jpg": "Cooking oil",
    "iphone16.jpg": "IPhone 16",
    "shoe_rack.jpg": "Shoe rack",
}

COMMONS = {
    "lenovo.jpg": "File:Lenovo IdeaPad 110.jpg",
    "rice.jpg": "File:Plain white rice-min-min.jpg",
    "samsung_a17.jpg": "File:Samsung Galaxy A30s (front).jpg",
    "amtec_tv.jpg": "File:A flat-screen television.jpg",
    "aurora_pod.jpg": "File:JUUL Labs Vape Electronic Cigarette Device (42273672421).jpg",
    "midnight_tobacco.jpg": "File:E-Juice - E-Liquid - Vape Juice (24981241626).jpg",
    "mango_ice.jpg": "File:Vape juice.jpg",
}


def get_json(url, tries=4):
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(5 + attempt * 5)


def get_bytes(url, tries=4):
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                return resp.read()
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(4 + attempt * 4)


def wiki_url(title):
    url = (
        "https://en.wikipedia.org/w/api.php?action=query&titles="
        + urllib.parse.quote(title)
        + "&prop=pageimages&pithumbsize=1200&redirects=1&format=json"
    )
    data = get_json(url)
    for page in data.get("query", {}).get("pages", {}).values():
        src = (page.get("thumbnail") or {}).get("source")
        if src:
            return src
    return None


def commons_url(title):
    url = (
        "https://commons.wikimedia.org/w/api.php?action=query&titles="
        + urllib.parse.quote(title)
        + "&prop=imageinfo&iiprop=url&iiurlwidth=1200&format=json"
    )
    data = get_json(url)
    for page in data.get("query", {}).get("pages", {}).values():
        info = (page.get("imageinfo") or [{}])[0]
        src = info.get("thumburl") or info.get("url")
        if src:
            return src
    return None


def normalise(raw, dest):
    with Image.open(io.BytesIO(raw)) as im:
        im = im.convert("RGB")
        side = min(im.size)
        left = (im.width - side) // 2
        top = (im.height - side) // 2
        im = im.crop((left, top, left + side, top + side)).resize((800, 800), Image.LANCZOS)
        im.save(dest, "JPEG", quality=84, optimize=True)
    return os.path.getsize(dest)


def main():
    ok = fail = 0
    for fname, title in WIKI.items():
        dest = os.path.join(OUT, fname)
        try:
            src = wiki_url(title)
            if not src:
                raise RuntimeError("no lead image")
            size = normalise(get_bytes(src), dest)
            print("ok  ", fname, size, "<- wiki:", title)
            ok += 1
        except Exception as exc:
            print("FAIL", fname, "-", exc)
            fail += 1
        time.sleep(2)

    for fname, title in COMMONS.items():
        dest = os.path.join(OUT, fname)
        try:
            src = commons_url(title)
            if not src:
                raise RuntimeError("no image")
            size = normalise(get_bytes(src), dest)
            print("ok  ", fname, size, "<-", title)
            ok += 1
        except Exception as exc:
            print("FAIL", fname, "-", exc)
            fail += 1
        time.sleep(2)

    print("\n{} replaced, {} failed".format(ok, fail))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
