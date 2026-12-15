"""Generer ikon for Kirkevarme-integrasjonen (brand/icon.png 256 + brand/icon@2x.png 512).

Design: mørk marineblå bakgrunn, hvit kirkesilhuet (tårn + spire + kors,
skip med saltak), oransje varmebølger som stiger fra taket.
Tegnes ved 1024 px og nedskaleres for antialiasing.
"""
from PIL import Image, ImageDraw

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
draw = ImageDraw.Draw(img)

# --- Bakgrunn: vertikal gradient (mørk marineblå) i avrundet firkant ---
NAVY_TOP = (14, 30, 51)
NAVY_BOT = (28, 58, 94)
grad = Image.new("RGBA", (S, S))
gd = ImageDraw.Draw(grad)
for y in range(S):
    t = y / (S - 1)
    c = tuple(round(a + (b - a) * t) for a, b in zip(NAVY_TOP, NAVY_BOT))
    gd.line([(0, y), (S, y)], fill=c + (255,))
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle([8, 8, S - 8, S - 8], radius=210, fill=255)
img.paste(grad, (0, 0), mask)
draw = ImageDraw.Draw(img)

WHITE = (244, 247, 250, 255)
ORANGE = (255, 152, 40, 255)
ORANGE_LIGHT = (255, 187, 92, 255)

# --- Kirkesilhuet (hvit) ---
# Skip (hovedbygning)
draw.rectangle([430, 590, 780, 830], fill=WHITE)
# Saltak over skipet
draw.polygon([(405, 590), (605, 440), (805, 590)], fill=WHITE)
# Tårn (venstre)
draw.rectangle([255, 430, 415, 830], fill=WHITE)
# Spire
draw.polygon([(230, 430), (335, 285), (440, 430)], fill=WHITE)
# Kors på spiret
draw.rectangle([323, 165, 347, 300], fill=ORANGE)      # vertikal
draw.rectangle([270, 215, 400, 239], fill=ORANGE)      # horizontal
# Vinduer i skipet (spissbuede — tegnes som sirkel + firkant i bakgrunnsfarge)
for wx in (505, 665):
    draw.rectangle([wx, 660, wx + 55, 760], fill=NAVY_TOP + (255,))
    draw.ellipse([wx, 625, wx + 55, 680], fill=NAVY_TOP + (255,))
# Portal (bue) i tårnet
draw.rectangle([295, 700, 375, 830], fill=NAVY_TOP + (255,))
draw.ellipse([295, 660, 375, 740], fill=NAVY_TOP + (255,))

# --- Varmebølger (oransje) som stiger fra saltaket ---
def wave(x: int, top: int, bottom: int, amp: int, width: int, color) -> None:
    points = []
    n = 40
    for i in range(n + 1):
        y = top + (bottom - top) * i / n
        import math
        dx = math.sin(i / n * 2.2 * math.pi) * amp
        points.append((x + dx, y))
    draw.line(points, fill=color, width=width, joint="curve")
    r = width // 2
    draw.ellipse([points[0][0] - r, points[0][1] - r,
                  points[0][0] + r, points[0][1] + r], fill=color)
    draw.ellipse([points[-1][0] - r, points[-1][1] - r,
                  points[-1][0] + r, points[-1][1] + r], fill=color)

wave(870, 240, 470, 26, 24, ORANGE)
wave(930, 300, 470, 26, 24, ORANGE_LIGHT)
# Demp de øverste delene av bølgene mot gradienten er ikke nødvendig — hold rent.

img = img.resize((512, 512), Image.LANCZOS)
img.save("/opt/data/repos/HA-Church-Heating/custom_components/church_heating/brand/icon@2x.png")

img256 = img.resize((256, 256), Image.LANCZOS)
img256.save("/opt/data/repos/HA-Church-Heating/custom_components/church_heating/brand/icon.png")
print("Ikon generert")
