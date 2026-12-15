#!/usr/bin/env python3
"""Footer banner: the same six-stage loop, smaller, with a tagline.
Run `python3 make_footer.py [outdir]` to regenerate footer-dark.svg / footer-light.svg."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from svgtext import Font, GlyphSheet
from make_banner import DARK, LIGHT, FONT_FILES, STAGES, PLAN_I

W, H = 1200, 200
Y = 100
XS = [150 + i * 180 for i in range(len(STAGES))]


def build(p, mode):
    gs = GlyphSheet()
    f = {k: Font(v, f"f-{mode}-{k}") for k, v in FONT_FILES.items()}
    o = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" role="img" aria-label="EvalLoop footer">']
    o.append(
        f'<defs><linearGradient id="{mode}-fg" x1="0" y1="0" x2="0.1" y2="1">'
        f'<stop offset="0" stop-color="{p["bg1"]}"/><stop offset="1" stop-color="{p["bg0"]}"/></linearGradient></defs>'
    )
    o.append(f'<rect width="{W}" height="{H}" fill="url(#{mode}-fg)"/>')
    o.append(f'<rect x="0.5" y="0.5" width="{W-1}" height="{H-1}" rx="12" fill="none" stroke="{p["line"]}"/>')
    for i in range(len(XS) - 1):
        o.append(f'<path d="M {XS[i]+10} {Y} H {XS[i+1]-10}" stroke="{p["ready"]}" stroke-width="2" stroke-linecap="round" opacity="0.85"/>')
    for i, x in enumerate(XS):
        if i == PLAN_I:
            pts = f"{x},{Y-11} {x+11},{Y} {x},{Y+11} {x-11},{Y}"
            o.append(f'<polygon points="{pts}" fill="{p["node_fill"]}" stroke="{p["ready"]}" stroke-width="2"/>')
        else:
            o.append(f'<circle cx="{x}" cy="{Y}" r="8.5" fill="{p["node_fill"]}" stroke="{p["ready"]}" stroke-width="2"/>')
        t, _ = gs.text(f["mono_b"], STAGES[i][0], 11.5, x, Y - 22, anchor="middle", attrs=f'fill="{p["sub"]}"')
        o.append(t)
    t, _ = gs.text(f["mono"], "Watch the work, pick the right evaluations, and report only what the evidence supports.", 13, W / 2, H - 38, anchor="middle", attrs=f'fill="{p["sub"]}"')
    o.append(t)
    t, _ = gs.text(f["display"], "EvalLoop", 17, W / 2, H - 14, anchor="middle", attrs=f'fill="{p["muted"]}"')
    o.append(t)
    o.insert(1, f"<defs>{gs.defs_xml()}</defs>")
    o.append("</svg>")
    return "".join(o)


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.makedirs(out, exist_ok=True)
    for mode, p in (("dark", DARK), ("light", LIGHT)):
        svg = build(p, mode)
        with open(os.path.join(out, f"footer-{mode}.svg"), "w") as fh:
            fh.write(svg)
        print(f"wrote footer-{mode}.svg ({len(svg)} bytes)")
