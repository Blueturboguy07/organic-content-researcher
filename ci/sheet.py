import json
from PIL import Image, ImageDraw
names = json.load(open("out/list.json"))
def sheet(sub, out, w, h, cols, top):
    if not sub: return
    s = Image.new("RGB", (cols * w, ((len(sub) + cols - 1) // cols) * h), "#ff00ff")
    for i, n in enumerate(sub):
        im = Image.open(f"out/{n}.png").convert("RGB")
        if top: im = im.crop((0, 0, im.width, min(im.height, top)))
        im.thumbnail((w - 6, h - 20))
        x, y = (i % cols) * w, (i // cols) * h
        s.paste(im, (x + 3, y + 17)); d = ImageDraw.Draw(s); d.rectangle([x, y, x + w, y + 16], fill="black"); d.text((x + 4, y + 3), n, fill="white")
    s.save(f"out/{out}.png", optimize=True)
sheet([n for n in names if n.startswith("s-")], "sheet-small", 300, 560, 5, 0)
sheet([n for n in names if n.startswith("w-")], "sheet-wide", 600, 395, 2, 0)
