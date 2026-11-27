"""Download the remaining product photos from Wikimedia Commons.

Writes static/images/<file>.jpg and a JSON map of product -> file in
static/images/_map.json so the catalogue can be updated from it.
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

# slug -> (search terms, output filename)
TARGETS = {
    "aurora-pod-kit": (["vape pod kit", "e-cigarette pod"], "aurora_pod.jpg"),
    "midnight-tobacco": (["e-liquid bottle", "e-cigarette liquid"], "midnight_tobacco.jpg"),
    "mesh-coils": (["vape coil", "atomizer coil"], "mesh_coils.jpg"),
    "onyx-disposable": (["disposable e-cigarette", "disposable vape"], "onyx.jpg"),
    "vapour-craft-rta": (["rebuildable atomizer", "RTA vape"], "rta.jpg"),
    "mango-ice": (["e-liquid bottle", "vape juice"], "mango_ice.jpg"),
    "samsung-a17": (["Samsung Galaxy A54", "Samsung Galaxy phone"], "samsung_a17.jpg"),
    "tecno-spark-30c": (["Tecno Camon", "Tecno smartphone"], "tecno_spark30.jpg"),
    "infinix-hot-60i": (["Infinix Hot", "Infinix smartphone"], "infinix.jpg"),
    "redmi-a5": (["Xiaomi Redmi A", "Xiaomi Redmi"], "redmi_a5.jpg"),
    "iphone-16": (["iPhone 16", "iPhone front"], "iphone16.jpg"),
    "vision-plus-tv": (["QLED television", "smart TV"], "vision_tv.jpg"),
    "hisense-soundbar": (["soundbar", "sound bar speaker"], "soundbar.jpg"),
    "jbl-go-4": (["JBL Go", "JBL portable speaker"], "jbl_go.jpg"),
    "amtec-tv": (["Android TV", "LED television"], "amtec_tv.jpg"),
    "sony-wh-ch520": (["Sony headphones", "wireless headphones"], "sony_headphones.jpg"),
    "hp-15": (["HP laptop", "HP Pavilion laptop"], "hp_laptop.jpg"),
    "lenovo-ideapad": (["Lenovo IdeaPad", "Lenovo laptop"], "lenovo.jpg"),
    "logitech-m185": (["computer mouse", "wireless mouse"], "mouse.jpg"),
    "sandisk-128gb": (["USB flash drive", "USB stick"], "flashdrive.jpg"),
    "dell-monitor": (["computer monitor", "LCD monitor"], "monitor.jpg"),
    "shoe-rack": (["shoe rack", "shoe shelf"], "shoe_rack.jpg"),
    "dish-rack": (["dish rack", "dish drying rack"], "dish_rack.jpg"),
    "vacuum-flask": (["vacuum flask", "thermos bottle"], "flask.jpg"),
    "cookware-set": (["cookware set", "pots and pans"], "cookware.jpg"),
    "hisense-washer": (["washing machine", "twin tub washer"], "washer.jpg"),
    "nivea-sunscreen": (["sunscreen bottle", "sun cream"], "sunscreen.jpg"),
    "garnier-serum": (["serum bottle", "cosmetic serum"], "serum.jpg"),
    "maybelline-lipstick": (["lipstick", "lipstick tube"], "lipstick.jpg"),
    "boxers": (["boxer shorts", "underwear boxer"], "boxers.jpg"),
    "chinos": (["chinos", "trousers chino"], "chinos.jpg"),
    "tote-bag": (["tote bag", "canvas bag"], "tote.jpg"),
    "ps5-controller": (["DualSense", "PlayStation 5 controller"], "dualsense.jpg"),
    "gaming-headset": (["gaming headset", "headset microphone"], "headset.jpg"),
    "pishori-rice": (["rice bag", "white rice sack"], "rice.jpg"),
    "sunflower-oil": (["sunflower oil bottle", "cooking oil bottle"], "cooking_oil.jpg"),
    "pampers": (["baby diapers", "diaper pack"], "diapers.jpg"),
    "stroller": (["baby stroller", "pram"], "stroller.jpg"),
    "dumbbells": (["dumbbell", "dumbbell set"], "dumbbell.jpg"),
    "yoga-mat": (["yoga mat", "exercise mat"], "yoga_mat.jpg"),
}


def get_json(url, tries=3):
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            if attempt == tries - 1:
                raise
            time.sleep(4 + attempt * 4)


def get_bytes(url, tries=3):
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                return resp.read()
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(3 + attempt * 3)


def search(term, limit=8):
    url = (
        "https://commons.wikimedia.org/w/api.php?action=query&generator=search"
        "&gsrsearch=" + urllib.parse.quote(term) + "&gsrnamespace=6&gsrlimit=%d"
        "&prop=imageinfo&iiprop=url|mime|size&iiurlwidth=1000&format=json" % limit
    )
    data = get_json(url)
    pages = list(data.get("query", {}).get("pages", {}).values())
    pages.sort(key=lambda p: p.get("index", 99))
    out = []
    for page in pages:
        info = (page.get("imageinfo") or [{}])[0]
        mime = info.get("mime", "")
        if not mime.startswith("image/"):
            continue
        if mime == "image/svg+xml":
            continue
        if (info.get("width") or 0) < 500:
            continue
        out.append((page["title"], info.get("thumburl") or info.get("url")))
    return out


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
    os.makedirs(OUT, exist_ok=True)
    mapping = {}
    log = []
    for slug, (terms, fname) in TARGETS.items():
        dest = os.path.join(OUT, fname)
        if os.path.exists(dest) and os.path.getsize(dest) > 15000:
            mapping[slug] = fname
            print("skip", fname)
            continue
        done = False
        for term in terms:
            try:
                results = search(term)
            except Exception as exc:
                print("  search failed:", term, exc)
                continue
            for title, src in results:
                try:
                    size = normalise(get_bytes(src), dest)
                    if size < 15000:
                        continue
                    mapping[slug] = fname
                    log.append({"slug": slug, "file": fname, "title": title, "term": term})
                    print("ok  ", fname, "<-", title)
                    done = True
                    break
                except Exception:
                    continue
            if done:
                break
            time.sleep(1)
        if not done:
            print("FAIL", slug)
        time.sleep(2)

    with open(os.path.join(OUT, "_map.json"), "w") as fh:
        json.dump({"map": mapping, "sources": log}, fh, indent=2)
    print("\n{} of {} mapped".format(len(mapping), len(TARGETS)))
    return 0 if len(mapping) == len(TARGETS) else 1


if __name__ == "__main__":
    sys.exit(main())
