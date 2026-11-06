# Iron Sight — Logo Usage Guide

## The mark

A sniper scope drawn as a radar screen. The reticle and the radar range rings share one geometry; a red sweep passes over the echo rings, fading behind its leading edge like a real radar trail. The fresh contact sits just behind the leading edge (cut out of the sweep); older contacts are red dots on the far side.

## Files

| Folder | Contents |
|---|---|
| `logo/` | Symbol (main, small, micro), horizontal lockup, stacked lockup, wordmark — each in `color`, `color-flat`, `reversed`, `reversed-flat`, `black`, `white` (micro: flat and one-colour only) |
| `icons/` | `favicon.ico` (16/32/48), `favicon.svg`, `apple-touch-icon.png`, `icon-192.png`, `icon-512.png`, `maskable-512.png`, `badge-96.png` (Android notification badge), `og-image.svg` (social card source), `site.webmanifest`, `head-snippet.html` |
| `board/` | Presentation board (`board.html`) and slide PNGs |
| `source/` | `build_final.py` (logo masters + OG source) and `build_icons.py` (icon set) |
| `exploration/` | Concept sheets from the design rounds, for reference |

All logo SVGs are pure paths: no live text, clips, masks or filters.

## Which drawing at which size

| Drawing | Use at | Details |
|---|---|---|
| Main (`symbol`) | 48 px and up; header, README, print | Two echo rings, three contacts |
| Small (`symbol-small`) | 24–47 px; app icons, avatars | One ring, heavier strokes, larger contacts |
| Micro (`symbol-micro`) | 16–23 px; favicon only | Scope, crosshair, sweep |

Lockups use the main drawing; below 48 px symbol height, use the small symbol alone instead of a lockup.

## Colour

| Name | HEX | RGB | CMYK (approx.) | Pantone (nearest, verify with a swatch book) |
|---|---|---|---|---|
| Signal Red | #ff4d4d | 255 77 77 | 0 70 65 0 | 178 C |
| Ink | #0a0a0c | 10 10 12 | 70 60 60 90 | Black 6 C |
| Paper | #f2f2f2 | 242 242 242 | 0 0 0 5 | Cool Gray 1 C |

- These match the dashboard tokens `--tactical-red` and `--bg-primary`.
- Red is reserved for the sweep and contacts. The reticle and wordmark are always Ink or Paper.
- Gradient versions (`color`, `reversed`) are the default on screen. Use the `-flat` versions for print, embroidery, signage, and anywhere a gradient cannot be reproduced.
- Reversed artwork is drawn 1.5 units thinner to offset the glow of light-on-dark.
- On a red background, use the one-colour `white` version; the red sweep disappears otherwise.

## Clear space and minimum size

- Clear space on every side: the width of the outer scope ring × 2 (about 1/7 of the symbol height).
- Minimum symbol size: 16 px on screen (micro), 8 mm in print (small).
- Minimum horizontal lockup height: 24 px / 10 mm.

## Typography

The wordmark is Outfit Bold, uppercase, default spacing, converted to outlines. Outfit is licensed under the SIL Open Font License 1.1, which permits logo use. The dashboard already uses Outfit for UI text.

## Do not

- Recolour the reticle red, or the sweep any colour other than Signal Red.
- Rotate the sweep to another quadrant or animate it in the static logo files (a rotating sweep is fine as a separate loading animation).
- Use the main drawing below 48 px, or the micro drawing above 23 px.
- Add shadows, glows, outlines or 3D effects.
- Stretch, skew, or rearrange the lockup.
- Place the colour version on busy photos without a solid Ink or Paper plate.

## Open items

- No trademark clearance has been done. Run a search (e.g. trademark databases and a reverse image search) before wider use; scope-reticle and radar marks are a crowded space.

## Where it is used in the dashboard

| File in `dashboard/` | Source |
|---|---|
| `public/favicon.ico`, `favicon.svg`, `apple-touch-icon.png`, `icon-192.png`, `icon-512.png`, `maskable-512.png`, `badge-96.png` | `icons/` |
| `public/logo-mark.svg` (header, 38 px) | `logo/iron-sight-symbol-small-reversed.svg` |
| `public/logo-mark-micro.svg` (mobile header, 12 px) | `logo/iron-sight-symbol-micro-reversed-flat.svg` |
| `public/logo-splash.svg` (boot screen) | `logo/iron-sight-symbol-reversed.svg` |
| `scripts/assets/og-image.svg` → `public/og-image.png` (rendered on `prebuild`) | `icons/og-image.svg` |

The history-fixer tool uses `icons/favicon.svg` as its tab icon.

## Regenerate

Requires Python 3 with fontTools, the Outfit variable font (`Outfit[wght].ttf`, SIL OFL, from github.com/google/fonts under `ofl/outfit`), and the logo-design skill's `render_png.py` (uses Chrome, cairosvg, rsvg-convert or Inkscape).

```bash
cd docs/brand
python source/build_final.py logo path/to/Outfit[wght].ttf
python source/build_icons.py . path/to/render_png.py
```

Then copy the files listed in the table above into `dashboard/` and `history-fixer/public/`.

