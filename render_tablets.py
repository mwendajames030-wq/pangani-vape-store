"""Ad-style renders for tablets.

Wikimedia's tablet photos are either mislabelled, dark or unboxing shots.
These are drawn clean: dark card, gold light, device with a live screen.
"""
import os
from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "images")
S = 800
GOLD = (212, 175, 55)


def font(size, bold=False):
    candidates = [
        "/system/fonts/Roboto-Bold.ttf" if bold else "/system/fonts/Roboto-Regular.ttf",
        "/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSans-Bold.ttf" if bold
        else "/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def glow(base, centre, radius, colour):
    layer = Image.new("RGB", (S, S), (0, 0, 0))
    d = ImageDraw.Draw(layer)
    for i in range(radius, 0, -8):
        alpha = int(38 * (1 - i / radius) ** 2)
        d.ellipse([centre[0] - i, centre[1] - i, centre[0] + i, centre[1] + i],
                  fill=tuple(int(c * alpha / 255) for c in colour))
    return Image.blend(base, Image.blend(base, layer, 0.9), 0.75)


def screen_gradient(size, top, bottom):
    w, h = size
    grad = Image.new("RGB", (1, h))
    for y in range(h):
        t = y / max(h - 1, 1)
        grad.putpixel((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return grad.resize((w, h))


def draw_tablet(body, screen_top, screen_bottom, label, sub, storage, accent=GOLD,
                wide=False):
    img = Image.new("RGB", (S, S), (9, 9, 9))
    img = glow(img, (400, 330), 330, accent)

    w, h = (430, 620) if wide else (400, 600)
    x0, y0 = (S - w) // 2, (S - h) // 2 - 40

    shadow = Image.new("RGB", (S, S), (0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle([x0 + 14, y0 + 26, x0 + w + 14, y0 + h + 26], 34, fill=(0, 0, 0))
    shadow = shadow.filter(ImageFilter.GaussianBlur(26))
    img = Image.blend(img, shadow, 0.55)
    img = Image.blend(img, Image.new("RGB", (S, S), (9, 9, 9)), 0.0)

    d = ImageDraw.Draw(img)
    # metal frame
    d.rounded_rectangle([x0 - 4, y0 - 4, x0 + w + 4, y0 + h + 4], 36,
                        fill=(58, 58, 62) if body != "silver" else (176, 176, 180))
    d.rounded_rectangle([x0, y0, x0 + w, y0 + h], 32, fill=body)

    # screen
    inset = 16
    sw, sh = w - inset * 2, h - inset * 2
    scr = screen_gradient((sw, sh), screen_top, screen_bottom)
    mask = Image.new("L", (sw, sh), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, sw, sh], 22, fill=255)
    img.paste(scr, (x0 + inset, y0 + inset), mask)
    d = ImageDraw.Draw(img)

    # screen furniture: status bar, app grid, dock
    for i in range(3):
        d.rounded_rectangle([x0 + inset + 26 + i * 26, y0 + inset + 20,
                             x0 + inset + 40 + i * 26, y0 + inset + 32], 6, fill=(255, 255, 255, 90))
    cell = 44
    for row in range(3):
        for col in range(4):
            cx = x0 + inset + 40 + col * 78
            cy = y0 + inset + 90 + row * 78
            shade = (255, 255, 255, 46) if (row + col) % 3 else (255, 255, 255, 78)
            d.rounded_rectangle([cx, cy, cx + cell, cy + cell], 12, fill=shade)
    d.rounded_rectangle([x0 + inset + 34, y0 + h - inset - 76,
                         x0 + w - inset - 34, y0 + h - inset - 26], 18, fill=(255, 255, 255, 34))

    # camera
    d.ellipse([x0 + w // 2 - 5, y0 + 7, x0 + w // 2 + 5, y0 + 17], fill=(20, 20, 22))

    # copy
    d.text((S // 2, S - 132), label, font=font(34, True), fill=(242, 239, 230), anchor="mm")
    d.text((S // 2, S - 92), sub, font=font(17), fill=(150, 146, 136), anchor="mm")
    d.text((S // 2, S - 58), storage, font=font(15, True), fill=accent, anchor="mm")

    # gold hairline + brand
    d.line([(300, S - 34), (500, S - 34)], fill=(60, 55, 40), width=1)
    d.text((S // 2, S - 20), "PANGANI", font=font(12), fill=(120, 112, 92), anchor="mm")
    return img


TABLETS = [
    ("ipad.jpg", (62, 118, 196), (26, 52, 96), "iPad", "10th generation · A14 Bionic", "64GB · Wi-Fi"),
    ("ipad_air.jpg", (44, 46, 52), (18, 18, 22), "iPad Air", "11-inch · Apple M2", "128GB · Wi-Fi"),
    ("ipad_pro.jpg", (30, 32, 38), (10, 10, 14), "iPad Pro", "11-inch · Apple M4 · ProMotion", "256GB · Wi-Fi"),
    ("ipad_mini.jpg", (108, 84, 148), (44, 30, 70), "iPad mini", "8.3-inch · A17 Pro", "64GB · Wi-Fi"),
    ("galaxy_tab.jpg", (40, 44, 50), (14, 16, 20), "Galaxy Tab A9+", "11-inch · Snapdragon 695", "128GB · Wi-Fi"),
    ("lenovo_tab.jpg", (52, 56, 62), (18, 20, 24), "Lenovo Tab M11", "11-inch · MediaTek Helio G88", "128GB · Wi-Fi"),
]


def main():
    for fname, top, bottom, label, sub, storage in TABLETS:
        img = draw_tablet((34, 36, 40), top, bottom, label, sub, storage)
        img.save(os.path.join(OUT, fname), "JPEG", quality=90, optimize=True)
        print("rendered", fname)


if __name__ == "__main__":
    main()
