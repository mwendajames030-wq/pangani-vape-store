"""Download local product photography into static/images/.

Sources are Wikimedia Commons (product-accurate, freely licensed) and, where
Commons has no good shot, the Wikipedia lead image. Files are normalised to
square 800x800 JPEGs so every card lines up.

Run once:  python download_images.py
"""
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request

from PIL import Image

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "images")
UA = "PanganiStore/1.0 (https://github.com/mwendajames030-wq/pangani-vape-store)"

# local filename -> exact Commons file title
COMMONS = {
    "elfbar.jpg": "File:Elf Bar Vape.webp",
    "vuse.jpg": "File:Vuse Digital Electronic Cigarette.jpg",
    "relx.jpg": "File:Vuse chilled mint pod.png",
    "lostmary.jpg": "File:Disposable E-Cigarette (11359046364).jpg",
    "nasty_juice.jpg": "File:E-Cigarette E-liquid by Vaping Monkey (9628487175).jpg",
    "tecno.jpg": "File:Tecno Spark 20.png",
    "redmi.jpg": "File:Xiaomi Redmi Note 10 Pro.jpg",
    "oraimo.jpg": "File:2023 Powerbank Green Cell PowerPlay 20 (2).jpg",
    "jbl.jpg": "File:Speaker JBL GO.jpg",
    "sneakers.jpg": "File:Air Jordan 1 Banned.jpg",
    "handbag.jpg": "File:Leather handbag by Les cuirs d'Agathe (DSC07738).jpg",
    "tv.jpg": "File:AKIRA LED Smart TV (Pakistan).jpg",
    "charger.jpg": "File:Multi-USB and charger.jpg",
    "earbuds.jpg": "File:ActiveSound wireless earbuds by Hykker (POJM200483).jpg",
    "watch.jpg": "File:Huawei Smartwatch Fit 2.jpg",
    "perfume.jpg": "File:Armani perfume 1.7oz.JPG",
    "kettle.jpg": "File:2023 Czajnik elektryczny Bosch (1).jpg",
    "microwave.jpg": "File:Microwave Oven.jpg",
    "fridge.jpg": "File:Panasonic HOME REFRIGERATOR NR-C320WP-N.jpg",
}

# local filename -> Wikipedia article (lead image)
WIKI = {
    "blender.jpg": "Blender (appliance)",
}


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=45) as resp:
        return resp.read()


def commons_url(title):
    url = (
        "https://commons.wikimedia.org/w/api.php?action=query&titles="
        + urllib.parse.quote(title)
        + "&prop=imageinfo&iiprop=url&iiurlwidth=1000&format=json"
    )
    data = get_json(url)
    for page in data.get("query", {}).get("pages", {}).values():
        info = (page.get("imageinfo") or [{}])[0]
        return info.get("thumburl") or info.get("url")
    return None


def wiki_url(title):
    url = (
        "https://en.wikipedia.org/w/api.php?action=query&titles="
        + urllib.parse.quote(title)
        + "&prop=pageimages&pithumbsize=1000&redirects=1&format=json"
    )
    data = get_json(url)
    for page in data.get("query", {}).get("pages", {}).values():
        return (page.get("thumbnail") or {}).get("source")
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
    os.makedirs(OUT_DIR, exist_ok=True)
    ok = fail = 0

    for name, title in COMMONS.items():
        dest = os.path.join(OUT_DIR, name)
        if os.path.exists(dest) and os.path.getsize(dest) > 15000:
            print("skip", name)
            ok += 1
            continue
        try:
            src = commons_url(title)
            if not src:
                raise RuntimeError("no image URL for " + title)
            size = normalise(get_bytes(src), dest)
            print("ok  ", name, size, "bytes")
            ok += 1
        except Exception as exc:
            print("FAIL", name, "-", exc)
            fail += 1
        time.sleep(2)

    for name, title in WIKI.items():
        dest = os.path.join(OUT_DIR, name)
        if os.path.exists(dest) and os.path.getsize(dest) > 15000:
            print("skip", name)
            ok += 1
            continue
        try:
            src = wiki_url(title)
            if not src:
                raise RuntimeError("no lead image for " + title)
            size = normalise(get_bytes(src), dest)
            print("ok  ", name, size, "bytes")
            ok += 1
        except Exception as exc:
            print("FAIL", name, "-", exc)
            fail += 1
        time.sleep(2)

    print("\n{} ready, {} failed".format(ok, fail))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
