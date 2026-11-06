"""Iron Sight icon set, built from the logo masters written by build_final.py.

Usage: python build_icons.py <brand_dir> <render_png.py>
  <brand_dir>      docs/brand (reads logo/, writes icons/)
  <render_png.py>  the logo-design skill's renderer (needs Chrome, cairosvg, rsvg-convert or Inkscape)

Size rules: 16 px uses the micro cut, 32/48 px the small cut (flat), 180 px and up the small cut with gradient.
"""
import os, re, struct, subprocess, sys

BRAND, RENDER = sys.argv[1], sys.argv[2]
LOGO, ICONS = os.path.join(BRAND, "logo"), os.path.join(BRAND, "icons")
INK = "#0a0a0c"
os.makedirs(ICONS, exist_ok=True)


def inner(name, prefix):
    """SVG body without the wrapper, with gradient ids made unique for this icon."""
    s = open(os.path.join(LOGO, name)).read()
    s = re.sub(r'^.*?<title>.*?</title>\n?', '', s, flags=re.S).rsplit('</svg>', 1)[0]
    return s.replace('is-sweep-', f'is-sweep-{prefix}-')


def tile(src, out, scale, radius, prefix):
    """Mark centred on an Ink tile. radius=None means full bleed (iOS / maskable apply their own mask)."""
    off = (256 - 256 * scale) / 2
    bg = f'<rect width="256" height="256" fill="{INK}"/>' if radius is None \
        else f'<rect width="256" height="256" rx="{radius}" fill="{INK}"/>'
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">'
           f'<title>Iron Sight</title>{bg}<g transform="translate({off:.2f} {off:.2f}) scale({scale})">'
           f'{inner(src, prefix)}</g></svg>\n')
    open(os.path.join(ICONS, out), "w").write(svg)


def render(svg, png, size):
    subprocess.run([sys.executable, RENDER, os.path.join(ICONS, svg), "-o", os.path.join(ICONS, png),
                    "--size", str(size)], check=True, stdout=subprocess.DEVNULL)


def write_ico(out, pngs):
    """ICO with embedded PNG frames (supported by all current browsers)."""
    data = [open(os.path.join(ICONS, p), "rb").read() for _, p in pngs]
    head = struct.pack("<HHH", 0, 1, len(pngs))
    offset, entries = 6 + 16 * len(pngs), b""
    for (size, _), d in zip(pngs, data):
        entries += struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(d), offset)
        offset += len(d)
    open(os.path.join(ICONS, out), "wb").write(head + entries + b"".join(data))


# vector icons
tile("iron-sight-symbol-micro-reversed-flat.svg", "favicon-micro.svg", 0.906, 48, "micro")
tile("iron-sight-symbol-small-reversed-flat.svg", "favicon.svg", 0.86, 48, "fav")
tile("iron-sight-symbol-small-reversed.svg", "app-icon.svg", 0.78, 56, "app")
tile("iron-sight-symbol-small-reversed.svg", "apple-touch-icon.svg", 0.78, None, "apple")
tile("iron-sight-symbol-small-reversed.svg", "maskable.svg", 0.62, None, "mask")

# rasters
render("favicon-micro.svg", "favicon-16.png", 16)
render("favicon.svg", "favicon-32.png", 32)
render("favicon.svg", "favicon-48.png", 48)
render("app-icon.svg", "icon-192.png", 192)
render("app-icon.svg", "icon-512.png", 512)
render("apple-touch-icon.svg", "apple-touch-icon.png", 180)
render("maskable.svg", "maskable-512.png", 512)
write_ico("favicon.ico", [(16, "favicon-16.png"), (32, "favicon-32.png"), (48, "favicon-48.png")])

# Android notification badge: white silhouette on transparent (Android uses only the alpha channel)
open(os.path.join(ICONS, "badge.svg"), "w").write(
    open(os.path.join(LOGO, "iron-sight-symbol-micro-white.svg")).read())
render("badge.svg", "badge-96.png", 96)
print("icons ok")
