"""Iron Sight logo masters: pure paths, no clips/masks/live text.

Usage: python build_final.py <out_dir> <Outfit[wght].ttf>
Writes logo SVGs to <out_dir> and the Open Graph source to <out_dir>/../icons/og-image.svg.
"""
import math, os, sys
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen

OUT = sys.argv[1]
FONT = sys.argv[2]
INK, PAPER, RED = "#0a0a0c", "#f2f2f2", "#ff4d4d"
C = 128

def f(v): return f"{v:.2f}".rstrip('0').rstrip('.')
def P(r, a): t = math.radians(a); return (C + r*math.cos(t), C + r*math.sin(t))
def band(ri, ro, a0, a1):
    large = 1 if (a1 - a0) > 180 else 0
    o0, o1, i1, i0 = P(ro, a0), P(ro, a1), P(ri, a1), P(ri, a0)
    return (f"M{f(o0[0])} {f(o0[1])}A{ro} {ro} 0 {large} 1 {f(o1[0])} {f(o1[1])}"
            f"L{f(i1[0])} {f(i1[1])}A{ri} {ri} 0 {large} 0 {f(i0[0])} {f(i0[1])}Z")
def annulus(ri, ro): return band(ri, ro, 0, 180) + band(ri, ro, 180, 360)
def circle(x, y, r): return f"M{f(x-r)} {f(y)}a{r} {r} 0 1 0 {f(2*r)} 0a{r} {r} 0 1 0 {f(-2*r)} 0Z"
def post(a, r0, r1, w):
    t = math.radians(a); ux, uy = math.cos(t), math.sin(t); nx, ny = -uy, ux; h = w/2
    pts = [(C+ux*r0+nx*h, C+uy*r0+ny*h), (C+ux*r1+nx*h, C+uy*r1+ny*h),
           (C+ux*r1-nx*h, C+uy*r1-ny*h), (C+ux*r0-nx*h, C+uy*r0-ny*h)]
    area = sum(pts[i][0]*pts[(i+1)%4][1]-pts[(i+1)%4][0]*pts[i][1] for i in range(4))
    if area < 0: pts.reverse()   # screen-clockwise, like the arc bands
    return "M" + "L".join(f"{f(x)} {f(y)}" for x, y in pts) + "Z"
def sweep_piece(ri, ro, xo, a1):
    """Sweep segment between radii ri..ro: trailing edge on x=C+xo, leading edge on ray a1."""
    yi, yo = C - math.sqrt(ri*ri - xo*xo), C - math.sqrt(ro*ro - xo*xo)
    po, pi = P(ro, a1), P(ri, a1)
    return (f"M{f(C+xo)} {f(yi)}L{f(C+xo)} {f(yo)}A{ro} {ro} 0 0 1 {f(po[0])} {f(po[1])}"
            f"L{f(pi[0])} {f(pi[1])}A{ri} {ri} 0 0 0 {f(C+xo)} {f(yi)}Z")

SPECS = {
    # main mark: two echo rings
    "main":  dict(scope=(100, 118), post_w=12, post_r0=30, dot=12, rings=[(44, 54), (68, 78)], gap=13,
                  a1=-34, sweep_r0=24, fresh=(89, -50, 7), old=[(89, 152, 6), (89, -150, 5)]),
    # small-size cut: heavier, one ring, bigger blips (favicon / app icon)
    "small": dict(scope=(97, 120), post_w=16, post_r0=30, dot=14, rings=[(50, 64)], gap=15,
                  a1=-30, sweep_r0=26, fresh=(81, -50, 11), old=[(81, 148, 10)]),
    # 16 px cut: scope, crosshair and sweep only
    "micro": dict(scope=(92, 122), post_w=24, post_r0=0, dot=0, rings=[], gap=20,
                  a1=-22, sweep_r0=28, fresh=None, old=[]),
}

def mark(spec, thin=0.0):
    """Return (reticle_path, sweep_path). thin>0 trims every band edge (for reversed artwork)."""
    s = dict(spec); t = thin
    s0, s1 = s["scope"]; scope = annulus(s0 + t, s1 - t)
    pw = s["post_w"] - 2*t
    posts = "".join(post(a, s["post_r0"], s0 + 4, pw) for a in (0, 90, 180, 270))
    dot = circle(C, C, s["dot"] - t) if s["dot"] else ""
    xo, a1 = s["gap"] - 1, s["a1"]
    rings = ""
    for ri, ro in s["rings"]:
        ri2, ro2 = ri + t, ro - t
        da = math.degrees(s["gap"] / ((ri + ro) / 2))
        for q in (0, 90, 180):            # three plain quadrants
            rings += band(ri2, ro2, q + da, q + 90 - da)
        rings += band(ri2, ro2, a1, -da)  # upper-right: from the sweep's leading edge to the post gap
    old = "".join(circle(*P(r, a), rr - t) for r, a, rr in s["old"])
    # sweep: radial pieces between the rings, so the rings show through as gaps
    edges = [s["sweep_r0"]] + [v for ri, ro in s["rings"] for v in (ri + t, ro - t)] + [s0 + 3]
    pieces = [sweep_piece(edges[i], edges[i+1], xo, a1) for i in range(0, len(edges), 2)]
    sweep = "".join(pieces)
    if s["fresh"]:
        fr, fa, frr = s["fresh"]; sweep += circle(*P(fr, fa), frr + t)   # blip = hole (evenodd)
    return scope + posts + dot + rings, sweep, old

# ---------- wordmark from Outfit ----------
def instance(weight):
    fnt = instancer.instantiateVariableFont(TTFont(FONT), {"wght": weight})
    return fnt.getGlyphSet(), fnt.getBestCmap(), fnt["OS/2"].sCapHeight, fnt["head"].unitsPerEm
BOLD, REGULAR = instance(700), instance(400)
def word(text, cap_px, tracking_em, font=BOLD):
    """Outline text as one path. Tracking is in em of the font size (font size = cap_px * upm / capHeight)."""
    gs, cmap, cap, upm = font
    s = cap_px / cap; x = 0; d = ""
    track = tracking_em * s * upm          # tracking_em x font size
    for ch in text:
        g = gs[cmap[ord(ch)]]
        if ch != " ":
            pen = SVGPathPen(gs)
            g.draw(TransformPen(pen, (s, 0, 0, -s, x, cap_px)))
            d += pen.getCommands()
            x += g.width * s + track
        else:
            x += g.width * s * 0.9
    return d, x - track
WORD = "IRON SIGHT"

def wrap(w, h, body, title):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {f(w)} {f(h)}" width="{f(w)}" height="{f(h)}">'
            f'<title>{title}</title>\n{body}\n</svg>\n')
def sweep_grad(spec, accent, lo, gid="sweep"):
    """Linear trail: faint at the trailing edge (behind), full at the leading edge. Measured at mid radius."""
    r = 65; xo = spec["gap"] - 1
    x0, y0 = C + xo, C - math.sqrt(r*r - xo*xo); x1, y1 = P(r, spec["a1"])
    return (f'<defs><linearGradient id="{gid}" gradientUnits="userSpaceOnUse" x1="{f(x0)}" y1="{f(y0)}" x2="{f(x1)}" y2="{f(y1)}">'
            f'<stop offset="0" stop-color="{accent}" stop-opacity="{lo}"/>'
            f'<stop offset="1" stop-color="{accent}"/></linearGradient></defs>')
def g_mark(m, fg, accent, dx=0, dy=0, k=1, spec=None, grad=None, gid="is-sweep"):
    ret, sw, old = m
    tr = f' transform="translate({f(dx)} {f(dy)}) scale({k})"' if (dx or dy or k != 1) else ""
    defs, paint = "", accent
    if grad is not None:
        defs, paint = sweep_grad(spec, accent, grad, gid), f"url(#{gid})"
    return (f'{defs}<g{tr}><path fill="{paint}" fill-rule="evenodd" d="{sw}"/>'
            f'<path fill="{fg}" d="{ret}"/><path fill="{accent}" d="{old}"/></g>')

def write(name, svg): open(os.path.join(OUT, name), "w").write(svg)

THEMES = {  # suffix: (reticle, accent, wordmark, thin, gradient trail low-opacity or None)
    "black":         ("#000000", "#000000", "#000000", 0.0, None),
    "color":         (INK, RED, INK, 0.0, True),
    "color-flat":    (INK, RED, INK, 0.0, None),
    "reversed":      (PAPER, RED, PAPER, 0.75, True),
    "reversed-flat": (PAPER, RED, PAPER, 0.75, None),
    "white":         ("#ffffff", "#ffffff", "#ffffff", 0.75, None),
}
GRAD_LO = {"main": 0.18, "small": 0.4}   # small cut keeps more red so the sweep survives tiny sizes
for key, label in (("main", "symbol"), ("small", "symbol-small"), ("micro", "symbol-micro")):
    for th, (fg, ac, wc, thin, gr) in THEMES.items():
        if key == "micro" and gr:
            continue   # a gradient is meaningless at 16 px: micro ships flat only
        m = mark(SPECS[key], thin)
        body = g_mark(m, fg, ac, spec=SPECS[key], grad=GRAD_LO[key] if gr else None, gid=f"is-sweep-{label}-{th}")
        write(f"iron-sight-{label}-{th}.svg", wrap(256, 256, body, "Iron Sight"))

# lockups: symbol height 256 (scope diameter 236 -> margins 10). Cap height = 0.36 * 256.
capH = 92; track = 0.0   # Outfit's default spacing (as approved)
wd, ww = word(WORD, capH, track)
for th, (fg, ac, wc, thin, gr) in THEMES.items():
    m = mark(SPECS["main"], thin); G = dict(spec=SPECS["main"], grad=GRAD_LO["main"] if gr else None)
    # horizontal: gap = 3 scope-ring widths (54)
    gap = 54; W = 256 + gap + ww + 10
    body = g_mark(m, fg, ac, gid=f"is-sweep-h-{th}", **G) + f'<path fill="{wc}" transform="translate({256+gap} {f((256-capH)/2)})" d="{wd}"/>'
    write(f"iron-sight-horizontal-{th}.svg", wrap(W, 256, body, "Iron Sight"))
    # stacked: wordmark width = 2.4 x symbol width
    capS = 56; wd2, ww2 = word(WORD, capS, track); k = 1.0
    W2 = max(ww2, 256) + 20; sx = (W2 - 256) / 2
    body = g_mark(m, fg, ac, sx, 0, gid=f"is-sweep-s-{th}", **G) + f'<path fill="{wc}" transform="translate({f((W2-ww2)/2)} {256+40})" d="{wd2}"/>'
    write(f"iron-sight-stacked-{th}.svg", wrap(W2, 256 + 40 + capS + 10, body, "Iron Sight"))
    write(f"iron-sight-wordmark-{th}.svg", wrap(ww + 4, capH + 4, f'<path fill="{wc}" transform="translate(2 2)" d="{wd}"/>', "Iron Sight"))

# Open Graph image source (1200x630): reversed horizontal lockup + tagline, Ink background
m = mark(SPECS["main"], THEMES["reversed"][3]); k = 0.85
LW = (256 + 54 + ww + 10) * k; lx = (1200 - LW) / 2; ly = 150
tag, tw = word("LIVE ALERT MAP FOR ISRAEL", 30, 0.18, REGULAR)
og = (f'<rect width="1200" height="630" fill="{INK}"/>'
      f'<g transform="translate({f(lx)} {ly}) scale({k})">'
      + g_mark(m, PAPER, RED, spec=SPECS["main"], grad=GRAD_LO["main"], gid="is-sweep-og")
      + f'<path fill="{PAPER}" transform="translate({256+54} {f((256-capH)/2)})" d="{wd}"/></g>'
      f'<path fill="{RED}" d="M{f((1200-tw)/2)} {ly + 256*k + 62}h{f(tw)}v3h{f(-tw)}Z"/>'
      f'<path fill="{PAPER}" fill-opacity="0.72" transform="translate({f((1200-tw)/2)} {f(ly + 256*k + 92)})" d="{tag}"/>')
icons = os.path.join(OUT, "..", "icons"); os.makedirs(icons, exist_ok=True)
open(os.path.join(icons, "og-image.svg"), "w").write(wrap(1200, 630, og, "Iron Sight - Live alert map for Israel"))
print("ok", f(ww))
