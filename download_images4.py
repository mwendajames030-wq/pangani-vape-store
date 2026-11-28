"""Fourth pass: console, tablet and vape hardware photography.

Wikipedia lead images where they are clean product shots, exact Commons
titles otherwise. Everything is cropped square to 800x800 JPEG.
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
    "ps5.jpg": "PlayStation 5",
    "xbox_series.jpg": "Xbox Series X and Series S",
    "ipad.jpg": "IPad (10th generation)",
    "ipad_air.jpg": "IPad Air",
    "ipad_pro.jpg": "IPad Pro",
    "ipad_mini.jpg": "IPad Mini",
}

COMMONS = {
    "ps5_digital.jpg": "File:PlayStation 5 and DualSense.jpg",
    "switch_oled.jpg": "File:Nintendo Switch OLED model (white).jpg",
    "apple_pencil.jpg": "File:Apple pencil.jpg",
    "magic_keyboard.jpg": "File:Magic Keyboard for iPad (51012789578).jpg",
    "galaxy_tab.jpg": "File:Samsung Galaxy Tab S8 Ultra - S Pen's Front Side.jpg",
    "xbox_controller.jpg": "File:Microsoft-Xbox-One-controller.jpg",
    "switch_pro.jpg": "File:Nintendo-Switch-Pro-Controller-FL.jpg",
    "battery_18650.jpg": "File:18650 and 21700 lithium ion battery cell.jpg",
    "charger_bay.jpg": "File:Four 18650 lithium cells in a Liitokala PL4 charger.jpg",
    "vape_pod.jpg": "File:2023 Lost Vape Ursa Nano Pod.jpg",
    "vape_mod.jpg": "File:2024 E-papieros mod (1).jpg",
    "vape_tank.jpg": "File:2023 E-papieros Argus XT i Requiem RTA.jpg",
    "vape_box.jpg": "File:Box Mod For Vaping (144491549).jpeg",
    "vape_atomizer2.jpg": "File:Smok Baby Alien vape Atomizer and tank.jpg",
    "vape_disposable.jpg": "File:V2 Cigs Disposable Electronic Cigarette (11358950985).jpg",
}


def get_json(url, tries=4):
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(8 + attempt * 8)


def get_bytes(url, tries=4):
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=45) as resp:
                return resp.read()
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(6 + attempt * 6)


def wiki_src(title):
    data = get_json(
        "https://en.wikipedia.org/w/api.php?action=query&titles=" + urllib.parse.quote(title)
        + "&prop=pageimages&pithumbsize=1200&redirects=1&format=json")
    for page in data.get("query", {}).get("pages", {}).values():
        src = (page.get("thumbnail") or {}).get("source")
        if src:
            return src
    return None


def commons_src(title):
    data = get_json(
        "https://commons.wikimedia.org/w/api.php?action=query&titles=" + urllib.parse.quote(title)
        + "&prop=imageinfo&iiprop=url&iiurlwidth=1200&format=json")
    for page in data.get("query", {}).get("pages", {}).values():
        info = (page.get("imageinfo") or [{}])[0]
        src = info.get("thumburl") or info.get("url")
        if src:
            return src
    return None


def normalise(raw, dest):
    with Image.open(io.BytesIO(raw)) as im:
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            canvas = Image.new("RGB", im.size, (18, 18, 18))
            canvas.paste(im, mask=im.split()[-1])
            im = canvas
        else:
            im = im.convert("RGB")
        side = min(im.size)
        left = (im.width - side) // 2
        top = (im.height - side) // 2
        im = im.crop((left, top, left + side, top + side)).resize((800, 800), Image.LANCZOS)
        im.save(dest, "JPEG", quality=84, optimize=True)
    return os.path.getsize(dest)


def main():
    ok = fail = 0
    for fname, title in list(WIKI.items()) + list(COMMONS.items()):
        dest = os.path.join(OUT, fname)
        try:
            src = wiki_src(title) if fname in WIKI else commons_src(title)
            if not src:
                raise RuntimeError("no image")
            size = normalise(get_bytes(src), dest)
            print("ok  ", fname, size)
            ok += 1
        except Exception as exc:
            print("FAIL", fname, "-", str(exc)[:80])
            fail += 1
        time.sleep(4)
    print("\n{} saved, {} failed".format(ok, fail))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
