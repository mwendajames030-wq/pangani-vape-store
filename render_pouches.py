"""Nicotine pouch tin renders — four brands, same lighting as the tablets."""
import os
from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "images")
S = 800


def font(size, bold=False):
    for path in [
        "/system/fonts/Roboto-Bold.ttf" if bold else "/system/fonts/Roboto-Regular.ttf",
        "/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSans-Bold.ttf" if bold
        else "/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSans.ttf",
    ]:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def tin(brand, sub, accent, body):
    img = Image.new("RGB", (S, S), (9, 9, 9))
    layer = Image.new("RGB", (S, S), (0, 0, 0))
    d = ImageDraw.Draw(layer)
    for i in range(300, 0, -8):
        a = int(34 * (1 - i / 300) ** 2)
        d.ellipse([400 - i, 380 - i, 400 + i, 380 + i],
                  fill=tuple(int(c * a / 255) for c in accent))
    img = Image.blend(img, layer, 0.85)

    w, h = 380, 210
    x0, y0 = (S - w) // 2, (S - h) // 2 - 30

    shadow = Image.new("RGB", (S, S), (0, 0, 0))
    ImageDraw.Draw(shadow).ellipse([x0 - 10, y0 + h - 30, x0 + w + 10, y0 + h + 60],
                                   fill=(0, 0, 0))
    img = Image.blend(img, shadow.filter(ImageFilter.GaussianBlur(30)), 0.7)

    d = ImageDraw.Draw(img)
    d.rounded_rectangle([x0, y0, x0 + w, y0 + h], 26, fill=body)
    d.rounded_rectangle([x0 + 6, y0 + 6, x0 + w - 6, y0 + h - 6], 22,
                        outline=accent, width=2)
    d.rounded_rectangle([x0 + 34, y0 + 28, x0 + w - 34, y0 + 74], 12, fill=accent)
    d.text((S // 2, y0 + 51), brand, font=font(34, True), fill=(12, 12, 12), anchor="mm")
    d.text((S // 2, y0 + 112), sub, font=font(19), fill=(235, 232, 222), anchor="mm")
    d.text((S // 2, y0 + 152), "20 POUCHES  ·  TOBACCO FREE", font=font(13),
           fill=(150, 146, 136), anchor="mm")
    d.text((S // 2, S - 96), brand, font=font(30, True), fill=(242, 239, 230), anchor="mm")
    d.text((S // 2, S - 58), sub, font=font(16), fill=(150, 146, 136), anchor="mm")
    d.line([(300, S - 34), (500, S - 34)], fill=(60, 55, 40), width=1)
    d.text((S // 2, S - 20), "PANGANI", font=font(12), fill=(120, 112, 92), anchor="mm")
    return img


TINS = [
    ("pouch_velo.jpg", "VELO", "Ice Cool · 6 Dot", (150, 205, 255), (24, 34, 52)),
    ("pouch_zyn.jpg", "ZYN", "Cool Mint · 4 Dot", (200, 235, 210), (26, 40, 32)),
    ("pouch_pablo.jpg", "PABLO", "Frosted Mint", (245, 200, 120), (44, 32, 20)),
    ("pouch_garant.jpg", "GARANT", "Extreme Freeze", (235, 120, 120), (48, 22, 24)),
]


def main():
    for fname, brand, sub, accent, body in TINS:
        tin(brand, sub, accent, body).save(os.path.join(OUT, fname), "JPEG",
                                           quality=90, optimize=True)
        print("rendered", fname)


if __name__ == "__main__":
    main()
