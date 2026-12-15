#!/usr/bin/env python3
"""Builds banner-dark.svg / banner-light.svg for the EvalLoop README.

Draws EvalLoop's real loop (docs/architecture/AGENT.md): watch the repo,
classify the situation, plan from the 73-technique registry, grade on the
ladder, run the statistics, write summary.md. The four dots are the four
states every plan sorts a technique into (READY / PENDING / UNAVAILABLE /
PROHIBITED, evalloop/plan/planner.py). The panel on the right is a real
result from examples/testcases-running/test1/.evalloop/summary.md: 5 of 6
passed, so 83.3% with a Wilson 95% interval of [43.6, 97.0]. The interval is
drawn wide on purpose, because six runs do not support more.

Palette: lab-notebook teal ink with one color per plan state.
Type: Newsreader (a journal serif for the name) + DM Mono (the report voice).

Run `python3 make_banner.py [outdir]` to regenerate.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from svgtext import Font, GlyphSheet

W, H = 1200, 320

FS = os.environ.get(
    "FONTSOURCE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "node_modules", "@fontsource"),
)
FONT_FILES = {
    "display": f"{FS}/newsreader/files/newsreader-latin-600-normal.woff2",
    "num": f"{FS}/newsreader/files/newsreader-latin-500-normal.woff2",
    "mono": f"{FS}/dm-mono/files/dm-mono-latin-400-normal.woff2",
    "mono_b": f"{FS}/dm-mono/files/dm-mono-latin-500-normal.woff2",
}

DARK = dict(
    bg0="#0b1b20", bg1="#10272e", grid="rgba(232,241,238,0.045)",
    title="#e8f1ee", sub="#9db4ad", muted="#63807a",
    ready="#5fd4a8", pending="#f2b84b", unavail="#6fa8dc", prohib="#ef6a55",
    node_fill="#0b1b20", node_stroke="rgba(232,241,238,0.24)", line="rgba(232,241,238,0.15)",
)
LIGHT = dict(
    bg0="#f3f6f2", bg1="#ffffff", grid="rgba(16,39,46,0.05)",
    title="#10272e", sub="#3d5a55", muted="#6b8580",
    ready="#1c8a63", pending="#a86f00", unavail="#2c6aa6", prohib="#c23a26",
    node_fill="#ffffff", node_stroke="rgba(16,39,46,0.26)", line="rgba(16,39,46,0.16)",
)

STAGES = [
    ("watch", "poller + git"),
    ("classify", "heuristics first"),
    ("plan", "73 techniques"),
    ("grade", "5-rung ladder"),
    ("statistics", "Wilson, noise floor"),
    ("report", "summary.md"),
]
NODE_Y = 176
NODE_X = [84, 230, 376, 522, 668, 814]
PLAN_I = 2

# the real result: 5 of 6 passed, Wilson 95% interval (summary.md, test1)
PASS_PCT, LO, HI = 83.3, 43.6, 97.0
AX0, AX1, AX_Y = 900, 1140, 200

T = 9.6
T_NODE0, T_STEP, T_STAT, T_HOLD, T_FADE = 0.4, 0.55, 4.4, 8.4, 9.1


def pct(t):
    return f"{(t / T) * 100:.2f}%"


def _n(v):
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def ax(v):
    return AX0 + (AX1 - AX0) * v / 100.0


def build(p, mode):
    gs = GlyphSheet()
    f = {k: Font(v, f"{mode}-{k}") for k, v in FONT_FILES.items()}
    kf = []
    cnt = [0]

    def flash(t_on):
        cnt[0] += 1
        name = f"fl-{mode}-{cnt[0]}"
        kf.append(
            f"@keyframes {name} {{0%,{pct(t_on)} {{ opacity:0; }} {pct(t_on+0.3)} {{ opacity:1; }} "
            f"{pct(T_HOLD)} {{ opacity:1; }} {pct(T_FADE)},100% {{ opacity:0; }} }}"
        )
        return f"animation: {name} {T}s linear infinite;"

    def grow(d, start, end, color, width=2.4):
        cnt[0] += 1
        name = f"gr-{mode}-{cnt[0]}"
        kf.append(
            f"@keyframes {name} {{0%,{pct(start)} {{ opacity:0; stroke-dashoffset:100; }} "
            f"{pct(end)} {{ opacity:1; stroke-dashoffset:0; }} {pct(T_HOLD)} {{ opacity:1; stroke-dashoffset:0; }} "
            f"{pct(T_FADE)},100% {{ opacity:0; stroke-dashoffset:0; }} }}"
        )
        return (
            f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linecap="round" '
            f'pathLength="100" stroke-dasharray="100" style="animation: {name} {T}s linear infinite;"/>'
        )

    def label(font, text, size, x, y, fill, anchor="start"):
        return gs.text(f[font], text, size, x, y, anchor=anchor, attrs=f'fill="{fill}"')

    o = [
        f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" role="img" aria-labelledby="t d">'
        f'<title id="t">EvalLoop</title>'
        f'<desc id="d">EvalLoop watches a repository, classifies the situation, plans from a registry of 73 '
        f'techniques, grades, runs statistics and writes a report. A sample result shows 83.3 percent with a wide '
        f'95 percent interval from 43.6 to 97.0, because only six runs back it.</desc>'
    ]
    o.append(
        f'<defs><linearGradient id="{mode}-bg" x1="0" y1="0" x2="0.1" y2="1">'
        f'<stop offset="0" stop-color="{p["bg1"]}"/><stop offset="1" stop-color="{p["bg0"]}"/></linearGradient></defs>'
    )
    o.append(f'<rect width="{W}" height="{H}" fill="url(#{mode}-bg)"/>')
    g = "".join(f'<line x1="0" y1="{y}" x2="{W}" y2="{y}" stroke="{p["grid"]}"/>' for y in range(0, H, 20))
    g += "".join(f'<line x1="{x}" y1="0" x2="{x}" y2="{H}" stroke="{p["grid"]}"/>' for x in range(0, W, 20))
    o.append(f"<g>{g}</g>")
    o.append(f'<rect x="0.5" y="0.5" width="{W-1}" height="{H-1}" rx="14" fill="none" stroke="{p["line"]}"/>')

    t, _ = label("display", "EvalLoop", 46, 44, 66, p["title"])
    o.append(t)
    t, _ = label("mono", "An autonomous evaluation harness that never claims more than the evidence supports.", 12.5, 44, 92, p["sub"])
    o.append(t)

    # connectors
    base, anim = [], []
    for i in range(len(NODE_X) - 1):
        x0, x1 = NODE_X[i] + 12, NODE_X[i + 1] - 12
        d = f"M {x0} {NODE_Y} H {x1}"
        base.append(f'<path d="{d}" fill="none" stroke="{p["line"]}" stroke-width="2"/>')
        s = T_NODE0 + i * T_STEP
        anim.append(grow(d, s, s + T_STEP, p["ready"]))
    o.append("".join(base) + "".join(anim))

    for i, (name, sub) in enumerate(STAGES):
        x = NODE_X[i]
        t_on = T_NODE0 + i * T_STEP
        if i == PLAN_I:
            pts = f"{x},{NODE_Y-13} {x+13},{NODE_Y} {x},{NODE_Y+13} {x-13},{NODE_Y}"
            o.append(f'<polygon points="{pts}" fill="{p["node_fill"]}" stroke="{p["node_stroke"]}" stroke-width="1.4"/>')
            o.append(f'<polygon points="{pts}" fill="none" stroke="{p["ready"]}" stroke-width="2" style="{flash(t_on)}"/>')
        else:
            o.append(f'<circle cx="{x}" cy="{NODE_Y}" r="10" fill="{p["node_fill"]}" stroke="{p["node_stroke"]}" stroke-width="1.4"/>')
            o.append(f'<circle cx="{x}" cy="{NODE_Y}" r="10" fill="none" stroke="{p["ready"]}" stroke-width="2" style="{flash(t_on)}"/>')
        t, _ = label("mono_b", name, 12, x, NODE_Y - 26, p["sub"], "middle")
        o.append(t)
        t, _ = label("mono", sub, 10, x, NODE_Y + 32, p["muted"], "middle")
        o.append(t)

    # the four plan states
    t, _ = label("mono", "every plan sorts each technique into one of four states", 11, 44, 252, p["muted"])
    o.append(t)
    sx = 44
    for name, col in (("ready", p["ready"]), ("pending", p["pending"]), ("unavailable", p["unavail"]), ("prohibited", p["prohib"])):
        o.append(f'<circle cx="{sx+4}" cy="{275}" r="4.5" fill="{col}"/>')
        t, w = label("mono_b", name, 11.5, sx + 15, 279, p["sub"])
        o.append(t)
        sx += 15 + w + 26

    # real result panel
    t, _ = label("mono", "A1_execution_based, n=6", 11, AX0, 128, p["muted"])
    o.append(t)
    t, _ = label("num", f"{PASS_PCT}%", 40, AX0, 172, p["title"])
    o.append(t)
    o.append(f'<line x1="{AX0}" y1="{AX_Y}" x2="{AX1}" y2="{AX_Y}" stroke="{p["line"]}" stroke-width="2"/>')
    for v in (0, 50, 100):
        o.append(f'<line x1="{ax(v)}" y1="{AX_Y-5}" x2="{ax(v)}" y2="{AX_Y+5}" stroke="{p["muted"]}" stroke-width="1.2"/>')
        t, _ = label("mono", str(v), 9.5, ax(v), AX_Y + 20, p["muted"], "middle")
        o.append(t)
    dot_x = ax(PASS_PCT)
    arms = (
        grow(f"M {_n(dot_x)} {AX_Y} H {_n(ax(LO))}", T_STAT, T_STAT + 1.6, p["pending"], 6)
        + grow(f"M {_n(dot_x)} {AX_Y} H {_n(ax(HI))}", T_STAT, T_STAT + 1.6, p["pending"], 6)
    )
    o.append(arms)
    o.append(f'<circle cx="{_n(dot_x)}" cy="{AX_Y}" r="6.5" fill="{p["title"]}" style="{flash(T_STAT)}"/>')
    t, _ = label("mono_b", f"[{LO}, {HI}]  Wilson 95%", 11.5, AX0, 246, p["sub"])
    o.append(t)
    t, _ = label("mono", "wide on purpose: six runs", 11, AX0, 264, p["muted"])
    o.append(t)
    t, _ = label("mono", "do not support more", 11, AX0, 280, p["muted"])
    o.append(t)

    t, _ = label("mono", "Python 3.10+  .  standard library only  .  mypy --strict", 10.5, W - 40, H - 14, p["muted"], "end")
    o.append(t)

    o.insert(1, f"<defs>{gs.defs_xml()}</defs>")
    o.insert(2, "<style>" + "".join(kf) +
             "@media (prefers-reduced-motion: reduce){[style*='animation']{animation:none !important;opacity:1 !important;}}</style>")
    o.append("</svg>")
    return "".join(o)


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.makedirs(out, exist_ok=True)
    for mode, p in (("dark", DARK), ("light", LIGHT)):
        svg = build(p, mode)
        with open(os.path.join(out, f"banner-{mode}.svg"), "w") as fh:
            fh.write(svg)
        print(f"wrote banner-{mode}.svg ({len(svg)} bytes)")
