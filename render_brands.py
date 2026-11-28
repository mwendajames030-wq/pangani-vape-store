"""Brand-specific device art so the grid stops repeating one generic photo."""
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


BRANDS = [
    ("brand_tugboat", "TUGBOAT", "MASTER · PULSE", (90, 170, 255), (18, 30, 46)),
    ("brand_happybar", "HAPPY BAR", "3000 · 12000 PUFFS", (255, 190, 70), (44, 32, 14)),
    ("brand_solobar", "SOLO BAR", "50000 PUFFS", (180, 255, 120), (24, 40, 18)),
    ("brand_yuoto", "YUOTO", "XXL · THANOS", (255, 120, 120), (46, 20, 22)),
    ("brand_vapengin", "VAPENGIN", "JUPITER 10000", (140, 220, 255), (18, 34, 44)),
    ("brand_aaok", "AAOK", "12000 PUFFS", (230, 230, 230), (30, 30, 32)),
    ("brand_kk", "KK ENERGY", "10000 PUFFS", (255, 235, 90), (40, 38, 12)),
    ("brand_vapeman", "VAPEMAN", "SOLO X", (200, 160, 255), (32, 22, 44)),
    ("brand_randm", "RANDM", "TORNADO", (120, 255, 200), (16, 38, 32)),
    ("brand_vozol", "VOZOL", "GEAR 10000", (255, 160, 210), (42, 20, 32)),
    ("brand_alfakher", "AL FAKHER", "CROWN BAR", (235, 200, 120), (40, 32, 16)),
    ("brand_wotofo", "WOTOFO", "NEXBAR", (150, 255, 170), (18, 38, 24)),
    ("brand_elux", "ELUX", "LEGEND", (255, 180, 120), (44, 28, 14)),
    ("brand_nastybar", "NASTY BAR", "8500 PUFFS", (200, 120, 255), (30, 18, 44)),
    ("brand_smok", "SMOK", "NOVO · RPM", (255, 120, 90), (46, 22, 18)),
    ("brand_uwell", "UWELL", "CALIBURN · CROWN", (150, 200, 255), (18, 28, 46)),
    ("brand_vaporesso", "VAPORESSO", "XROS · LUXE", (180, 255, 220), (18, 40, 32)),
    ("brand_aspire", "ASPIRE", "VILTER · CYBER", (255, 210, 140), (42, 32, 16)),
    ("brand_innokin", "INNOKIN", "KLYPSE", (160, 230, 255), (18, 34, 44)),
    ("brand_lostvape", "LOST VAPE", "URSA NANO", (255, 170, 200), (42, 22, 30)),
    ("brand_relx", "RELX", "ESSENTIAL · INFINITY", (120, 200, 255), (16, 30, 44)),
    ("brand_voopoo", "VOOPOO", "ARGUS", (255, 200, 100), (44, 34, 14)),
    ("brand_geekvape", "GEEKVAPE", "AEGIS · WENAX", (140, 255, 180), (16, 38, 26)),
    ("brand_ske", "SKE", "CRYSTAL", (120, 220, 255), (18, 32, 44)),
    ("brand_hayati", "HAYATI", "PRO MAX · ULTRA", (255, 180, 90), (44, 30, 14)),
    ("brand_geekbar", "GEEK BAR", "PULSE", (140, 255, 200), (16, 38, 30)),
    ("brand_oxbar", "OXBAR", "G8000 · TRI-FUSION", (255, 150, 120), (44, 22, 18)),
    ("brand_crystal", "CRYSTAL", "PRIME 7000", (200, 180, 255), (28, 22, 44)),
]

BOTTLES = [
    ("liq_podsalt", "POD SALT", "20MG NIC SALT", (150, 220, 255), (18, 32, 44)),
    ("liq_ivg", "IVG", "60ML SHORTFILL", (255, 170, 200), (42, 22, 30)),
    ("liq_nasty", "NASTY JUICE", "60ML", (190, 255, 140), (22, 40, 18)),
    ("liq_justjuice", "JUST JUICE", "60ML", (255, 210, 120), (44, 34, 14)),
    ("liq_ultimate", "ULTIMATE PUFF", "30ML SALTS", (255, 150, 150), (44, 20, 20)),
    ("liq_naked", "NAKED 100", "60ML", (160, 220, 255), (18, 30, 44)),
    ("liq_dinnerlady", "DINNER LADY", "60ML", (255, 200, 160), (40, 30, 20)),
    ("liq_vampire", "VAMPIRE VAPE", "60ML", (200, 150, 255), (30, 20, 42)),
    ("liq_doozy", "DOOZY", "100ML", (150, 255, 220), (16, 38, 32)),
    ("liq_twelve", "TWELVE MONKEYS", "60ML", (255, 220, 130), (40, 34, 14)),
    ("liq_zeus", "ZEUS JUICE", "60ML", (180, 200, 255), (20, 26, 44)),
    ("liq_riot", "RIOT SQUAD", "60ML", (255, 140, 160), (44, 18, 26)),
    ("liq_elfliq", "ELFLIQ", "10ML", (255, 190, 120), (42, 30, 14)),
    ("liq_maryliq", "MARYLIQ", "10ML", (255, 160, 220), (42, 20, 34)),
    ("liq_ohmbrew", "OHM BREW", "10ML", (200, 255, 180), (22, 38, 18)),
    ("liq_barjuice", "BAR JUICE", "10ML", (160, 200, 255), (18, 28, 44)),
    ("liq_reymont", "REYMONT", "30ML 60MG", (255, 180, 140), (44, 26, 16)),
]


def device(fname, brand, sub, accent, body):
    img = Image.new("RGB", (S, S), (8, 8, 9))

    # halo
    layer = Image.new("RGB", (S, S), (0, 0, 0))
    d = ImageDraw.Draw(layer)
    for i in range(340, 0, -10):
        a = int(30 * (1 - i / 340) ** 2)
        d.ellipse([400 - i, 340 - i, 400 + i, 340 + i],
                  fill=tuple(int(c * a / 255) for c in accent))
    img = Image.blend(img, layer, 0.9)

    w, h = 190, 470
    x0, y0 = (S - w) // 2, 130

    shadow = Image.new("RGB", (S, S), (0, 0, 0))
    ImageDraw.Draw(shadow).ellipse([x0 - 40, y0 + h - 40, x0 + w + 40, y0 + h + 70], fill=(0, 0, 0))
    img = Image.blend(img, shadow.filter(ImageFilter.GaussianBlur(34)), 0.75)

    d = ImageDraw.Draw(img)
    d.rounded_rectangle([x0, y0, x0 + w, y0 + h], 34, fill=body)
    d.rounded_rectangle([x0 + 5, y0 + 5, x0 + w - 5, y0 + h - 5], 30, outline=accent, width=2)

    # mouthpiece
    d.rounded_rectangle([x0 + 55, y0 - 34, x0 + w - 55, y0 + 8], 14, fill=(28, 28, 30))
    d.rounded_rectangle([x0 + 62, y0 - 30, x0 + w - 62, y0 + 2], 10, fill=(52, 50, 46))

    # screen
    d.rounded_rectangle([x0 + 34, y0 + 44, x0 + w - 34, y0 + 148], 14, fill=(10, 12, 14))
    d.rounded_rectangle([x0 + 40, y0 + 50, x0 + w - 40, y0 + 142], 10,
                        outline=accent, width=1)
    d.text((400, y0 + 84), "100%", font=font(26, True), fill=accent, anchor="mm")
    d.text((400, y0 + 118), "AUTHENTIC", font=font(13), fill=(140, 140, 140), anchor="mm")

    # brand text down the body
    d.text((400, y0 + 250), brand, font=font(30, True), fill=(240, 237, 228), anchor="mm")
    d.text((400, y0 + 292), sub, font=font(14), fill=(150, 146, 136), anchor="mm")

    # base light
    d.rounded_rectangle([x0 + 70, y0 + h - 44, x0 + w - 70, y0 + h - 26], 8, fill=accent)

    d.text((400, S - 92), brand, font=font(34, True), fill=(242, 239, 230), anchor="mm")
    d.text((400, S - 54), sub, font=font(15), fill=(146, 142, 132), anchor="mm")
    d.line([(300, S - 32), (500, S - 32)], fill=(58, 52, 38), width=1)
    d.text((400, S - 18), "PANGANI", font=font(12), fill=(118, 110, 90), anchor="mm")

    img.save(os.path.join(OUT, fname + ".jpg"), "JPEG", quality=90, optimize=True)
    print("rendered", fname)


def bottle(fname, brand, sub, accent, body):
    img = Image.new("RGB", (S, S), (8, 8, 9))
    layer = Image.new("RGB", (S, S), (0, 0, 0))
    d = ImageDraw.Draw(layer)
    for i in range(330, 0, -10):
        a = int(26 * (1 - i / 330) ** 2)
        d.ellipse([400 - i, 400 - i, 400 + i, 400 + i],
                  fill=tuple(int(c * a / 255) for c in accent))
    img = Image.blend(img, layer, 0.9)

    w, h = 250, 380
    x0, y0 = (S - w) // 2, 230

    shadow = Image.new("RGB", (S, S), (0, 0, 0))
    ImageDraw.Draw(shadow).ellipse([x0 - 40, y0 + h - 30, x0 + w + 40, y0 + h + 60], fill=(0, 0, 0))
    img = Image.blend(img, shadow.filter(ImageFilter.GaussianBlur(32)), 0.75)

    d = ImageDraw.Draw(img)
    # cap
    d.rounded_rectangle([x0 + 70, y0 - 96, x0 + w - 70, y0 + 6], 12, fill=(30, 30, 32))
    d.rounded_rectangle([x0 + 78, y0 - 88, x0 + w - 78, y0], 8, fill=(52, 50, 46))
    # neck + body
    d.rounded_rectangle([x0 + 62, y0 - 8, x0 + w - 62, y0 + 34], 8, fill=body)
    d.rounded_rectangle([x0, y0 + 18, x0 + w, y0 + h], 30, fill=body)
    d.rounded_rectangle([x0 + 5, y0 + 23, x0 + w - 5, y0 + h - 5], 26, outline=accent, width=2)
    # label
    d.rounded_rectangle([x0 + 22, y0 + 74, x0 + w - 22, y0 + 268], 14, fill=(12, 12, 14))
    d.rounded_rectangle([x0 + 28, y0 + 80, x0 + w - 28, y0 + 262], 10, outline=accent, width=1)
    d.text((400, y0 + 120), brand, font=font(24, True), fill=accent, anchor="mm")
    d.text((400, y0 + 162), sub, font=font(15), fill=(230, 226, 216), anchor="mm")
    d.text((400, y0 + 206), "100% AUTHENTIC", font=font(12), fill=(140, 136, 126), anchor="mm")
    d.text((400, y0 + 234), "NAIROBI", font=font(11), fill=(110, 104, 92), anchor="mm")

    d.text((400, S - 92), brand, font=font(32, True), fill=(242, 239, 230), anchor="mm")
    d.text((400, S - 54), sub, font=font(15), fill=(146, 142, 132), anchor="mm")
    d.line([(300, S - 32), (500, S - 32)], fill=(58, 52, 38), width=1)
    d.text((400, S - 18), "PANGANI", font=font(12), fill=(118, 110, 90), anchor="mm")
    img.save(os.path.join(OUT, fname + ".jpg"), "JPEG", quality=90, optimize=True)
    print("rendered", fname)


def main():
    for args in BRANDS:
        device(*args)
    for args in BOTTLES:
        bottle(*args)


if __name__ == "__main__":
    main()
