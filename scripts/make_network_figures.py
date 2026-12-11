"""Generate the figures of ``docs/design/transmission_networks.rst``.

The figures are flat SVGs in the style of the other design figures. The growth
figure is animated with CSS keyframes computed from a schedule of when each
node is ready and done, so edit the schedule here and regenerate rather than
editing the SVG. Run from the repository root::

    python scripts/make_network_figures.py
"""

from pathlib import Path

OUT = (
    Path(__file__).resolve().parent.parent
    / "docs/_static/images/design/networks"
)
FONT = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
GREY, GREY_FILL, INK, MUTED = "#4b5563", "#f3f4f6", "#111827", "#6b7280"
BLUE, BLUE_FILL = "#1d4ed8", "#dbeafe"
AMBER, AMBER_FILL = "#b45309", "#fef3c7"
W, H = 40, 26  # node size
DX, DY = 64, 52  # spacing


def header(width, height):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" font-family="{FONT}">',
        "<defs>",
        *(
            f'<marker id="arrow-{name}" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="7" markerHeight="7" orient="auto">'
            f'<path d="M0,0 L10,5 L0,10 z" fill="{colour}"/></marker>'
            for name, colour in [("grey", MUTED), ("blue", BLUE), ("amber", AMBER)]
        ),
        "</defs>",
        f'<rect width="{width}" height="{height}" rx="10" fill="#ffffff"/>',
    ]


def text(x, y, s, size=13.5, fill=INK, anchor="middle", extra=""):
    return f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" {extra}>{s}</text>'


def title(x, y, s):
    return text(x, y, s.upper(), 10, GREY, extra='font-weight="600" letter-spacing="0.6"')


def line(x1, y1, x2, y2, colour="grey", width=1.5):
    stroke = {"grey": MUTED, "blue": BLUE, "amber": AMBER}[colour]
    return (
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{stroke}" '
        f'stroke-width="{width}" marker-end="url(#arrow-{colour})"/>'
    )


class Grid:
    """Chains as rows and generations as columns, drawn from (x0, y0)."""

    def __init__(self, x0, y0, chains, n_gen):
        self.x0, self.y0, self.chains, self.n_gen = x0, y0, chains, n_gen

    def pos(self, chain, gen):
        return self.x0 + 50 + gen * DX, self.y0 + 24 + self.chains.index(chain) * DY

    def draw(self, links, highlight=None, inputs=()):
        out = []
        for g in range(self.n_gen):
            x, _ = self.pos(self.chains[0], g)
            out.append(text(x + W / 2, self.y0 + 12, f"Gen {g}", 11, MUTED))
        for c in self.chains:
            x, y = self.pos(c, 0)
            out.append(text(self.x0 + 4, y + H / 2 + 4.5, c, 12, MUTED, "start"))
        for c in self.chains:
            for g in range(self.n_gen - 1):
                (x1, y1), (x2, y2) = self.pos(c, g), self.pos(c, g + 1)
                hot = (c, g + 1) == highlight
                out.append(
                    line(x1 + W, y1 + H / 2, x2 - 1, y2 + H / 2, "amber" if hot else "grey")
                )
        for origin, target in links:
            for g in range(self.n_gen - 1):
                (x1, y1), (x2, y2) = self.pos(origin, g), self.pos(target, g + 1)
                down = y2 > y1
                hot = (target, g + 1) == highlight
                out.append(
                    line(
                        x1 + W - 6, y1 + (H if down else 0),
                        x2 + 6, y2 + (0 if down else H) - (1 if down else -1),
                        "amber" if hot else "blue", 1.3,
                    )
                )
        for c in self.chains:
            for g in range(self.n_gen):
                x, y = self.pos(c, g)
                if (c, g) == highlight:
                    fill, stroke = BLUE_FILL, BLUE
                elif (c, g) in inputs:
                    fill, stroke = AMBER_FILL, AMBER
                else:
                    fill, stroke = GREY_FILL, GREY
                out.append(
                    f'<rect x="{x}" y="{y}" width="{W}" height="{H}" rx="6" '
                    f'fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
                )
                out.append(text(x + W / 2, y + H / 2 + 4.5, f"{c}{g}", 12))
        return out


def legend(x, y, items):
    out = []
    for colour, label in items:
        out.append(line(x, y, x + 26, y, colour))
        out.append(text(x + 32, y + 4, label, 12, MUTED, "start"))
        x += 44 + 6.6 * len(label)
    return out


def chains_to_network():
    width, height = 640, 250
    chains = ["A", "B", "C"]
    out = header(width, height)
    out.append(title(160, 22, "Independent chains"))
    out += Grid(14, 30, chains, 4).draw(links=[])
    out.append(title(480, 22, "Linked chains"))
    out += Grid(334, 30, chains, 4).draw(links=[("A", "B"), ("B", "C")])
    out += legend(150, 222, [("grey", "down the chain"), ("blue", "along a link")])
    out.append("</svg>")
    return "\n".join(out)


def graph_and_unrolled():
    width, height = 600, 250
    chains = ["A", "B", "C"]
    out = header(width, height)
    out.append(title(80, 22, "The network"))
    grid = Grid(170, 30, chains, 4)
    r = 15
    cx = 80
    ys = {c: grid.pos(c, 0)[1] + H / 2 for c in chains}
    # A <-> B as two parallel arrows, B -> C as one.
    out.append(line(cx - 6, ys["A"] + r, cx - 6, ys["B"] - r - 1, "blue", 1.3))
    out.append(line(cx + 6, ys["B"] - r, cx + 6, ys["A"] + r + 1, "blue", 1.3))
    out.append(line(cx, ys["B"] + r, cx, ys["C"] - r - 1, "blue", 1.3))
    for c in chains:
        out.append(
            f'<circle cx="{cx}" cy="{ys[c]}" r="{r}" fill="{GREY_FILL}" '
            f'stroke="{GREY}" stroke-width="1.5"/>'
        )
        out.append(text(cx, ys[c] + 4.5, c, 12))
    out.append(title(380, 22, "Over generations"))
    out += grid.draw(
        links=[("A", "B"), ("B", "A"), ("B", "C")],
        highlight=("B", 2),
        inputs={("B", 1), ("A", 1)},
    )
    out.append(
        text(width / 2, 222, "B2 is made from B1, down its own chain, and from A1, along the link from A.",
             12, MUTED, extra='font-style="italic"')
    )
    out.append("</svg>")
    return "\n".join(out)


LOOP = 11.0  # seconds
SCALE = 1.4  # seconds of animation per unit of schedule time
SNAPSHOT = 2.7  # the frame shown when motion is reduced
CHAINS4 = ["A", "B", "C", "D"]
SOURCES = {"A": [], "B": ["A"], "C": ["B"], "D": ["C"]}
DURATION = {
    "A": [1.0, 1.5, 1.0, 1.0],
    "B": [2.0, 1.0, 0.9, 1.0],
    "C": [1.1, 1.0, 1.0, 1.4],
    "D": [0.9, 1.1, 1.6, 1.0],
}
TIME_LIMIT = 2.2
N_GEN = 5
SW, SH, SDX, SDY = 36, 24, 54, 40  # node size and spacing for the growth figure


def async_schedule():
    """Return {(chain, gen): (ready, done)} when each chain grows once its sources are ready."""
    times = {(c, 0): (0.0, 0.0) for c in CHAINS4}
    for g in range(1, N_GEN):
        for c in CHAINS4:
            ready = max(times[(s, g - 1)][1] for s in [c, *SOURCES[c]])
            times[(c, g)] = (ready, ready + DURATION[c][g - 1])
    return times, None


def lockstep_schedule():
    """Return node times and round windows when every round waits for all members, up to the time limit."""
    times = {(c, 0): (0.0, 0.0) for c in CHAINS4}
    rounds, start = [], 0.0
    for g in range(1, N_GEN):
        durs = {c: min(DURATION[c][g - 1], TIME_LIMIT) for c in CHAINS4}
        end = start + max(durs.values())
        for c in CHAINS4:
            times[(c, g)] = (start, start + durs[c])
        rounds.append((g, start, end))
        start = end
    return times, rounds


def pct(t):
    return f"{100 * t * SCALE / LOOP:.2f}%"


def window_keyframes(name, t0, t1):
    """Keyframes for opacity 1 between t0 and t1 (or until the loop resets), 0 otherwise."""
    t1 = min(t1, (LOOP - 0.4) / SCALE)
    frames = []
    if t0 > 0:
        frames += ["0%{opacity:0}", f"{pct(t0)}{{opacity:0}}"]
    frames += [f"{pct(t0 + 0.05) if t0 > 0 else '0%'}{{opacity:1}}", f"{pct(t1)}{{opacity:1}}"]
    frames += [f"{pct(t1 + 0.05)}{{opacity:0}}", "100%{opacity:0}"]
    return f"@keyframes {name}{{{''.join(frames)}}}"


def growth_panel(x0, y0, times, rounds, prefix, css):
    out = []

    def pos(c, g):
        return x0 + 22 + g * SDX, y0 + 20 + CHAINS4.index(c) * SDY

    def animated(name, t0, t1, element):
        css.append(window_keyframes(name, t0, t1))
        visible = t0 <= SNAPSHOT < t1
        css.append(f".{name}{{opacity:{1 if visible else 0};animation:{name} {LOOP}s linear infinite}}")
        return element.replace("<rect ", f'<rect class="{name}" ', 1)

    if rounds:
        for g, t0, t1 in rounds:
            x, _ = pos("A", g)
            band = (
                f'<rect x="{x - 8}" y="{y0 + 10}" width="{SW + 16}" '
                f'height="{SDY * 3 + SH + 20}" rx="8" fill="{AMBER_FILL}" opacity="0.6"/>'
            )
            out.append(animated(f"{prefix}r{g}", t0, t1, band))
    for g in range(N_GEN):
        x, _ = pos("A", g)
        out.append(text(x + SW / 2, y0 + 8, f"Gen {g}", 10.5, MUTED))
    for c in CHAINS4:
        x, y = pos(c, 0)
        out.append(text(x0 + 2, y + SH / 2 + 4, c, 11.5, MUTED, "start"))
        for g in range(N_GEN - 1):
            (x1, y1), (x2, y2) = pos(c, g), pos(c, g + 1)
            out.append(line(x1 + SW, y1 + SH / 2, x2 - 1, y2 + SH / 2, "grey", 1.2))
            for s in SOURCES[c]:
                sx, sy = pos(s, g)
                out.append(line(sx + SW - 5, sy + SH, x2 + 5, y2 - 1, "blue", 1.1))
    for c in CHAINS4:
        for g in range(N_GEN):
            x, y = pos(c, g)
            ready, done = times[(c, g)]
            base = (
                f'<rect x="{x}" y="{y}" width="{SW}" height="{SH}" rx="5" fill="#ffffff" '
                f'stroke="#9ca3af" stroke-width="1.2" stroke-dasharray="3 3"/>'
            )
            busy = (
                f'<rect x="{x}" y="{y}" width="{SW}" height="{SH}" rx="5" fill="{AMBER_FILL}" '
                f'stroke="{AMBER}" stroke-width="1.5"/>'
            )
            finished = (
                f'<rect x="{x}" y="{y}" width="{SW}" height="{SH}" rx="5" fill="{BLUE_FILL}" '
                f'stroke="{BLUE}" stroke-width="1.5"/>'
            )
            out.append(base)
            if g > 0:
                out.append(animated(f"{prefix}{c}{g}b", ready, done, busy))
            out.append(animated(f"{prefix}{c}{g}d", done, LOOP, finished))
            out.append(text(x + SW / 2, y + SH / 2 + 4, f"{c}{g}", 11))
    return out


def growth():
    width, height = 680, 300
    css = []
    body = []
    body.append(title(170, 20, "Different people at each step"))
    body += growth_panel(14, 34, *async_schedule(), "a", css)
    body.append(title(510, 20, "The same people throughout"))
    body += growth_panel(354, 34, *lockstep_schedule(), "s", css)
    caption = 'font-style="italic"'
    body.append(text(170, 236, "Chains run ahead. B1 is slow, so B, then C,", 11.5, MUTED, extra=caption))
    body.append(text(170, 251, "then D wait for it, one link further each generation.", 11.5, MUTED, extra=caption))
    body.append(text(510, 236, "Each round waits for its slowest member, up to a", 11.5, MUTED, extra=caption))
    body.append(text(510, 251, "time limit, so every slow response holds up everyone.", 11.5, MUTED, extra=caption))
    x = 150
    for fill, stroke, dash, label in [
        ("#ffffff", "#9ca3af", ' stroke-dasharray="3 3"', "waiting for its inputs"),
        (AMBER_FILL, AMBER, "", "being answered"),
        (BLUE_FILL, BLUE, "", "done"),
    ]:
        body.append(
            f'<rect x="{x}" y="270" width="22" height="15" rx="4" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="1.3"{dash}/>'
        )
        body.append(text(x + 28, 282, label, 11.5, MUTED, "start"))
        x += 50 + 6.3 * len(label)
    style = (
        "<style>"
        + "".join(css)
        + "@media (prefers-reduced-motion: reduce){rect{animation:none !important}}"
        + "</style>"
    )
    out = header(width, height)
    out.insert(-1, style)
    out += body
    out.append("</svg>")
    return "\n".join(out)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "growth.svg").write_text(growth() + "\n")
    (OUT / "chains_to_network.svg").write_text(chains_to_network() + "\n")
    (OUT / "graph_and_unrolled.svg").write_text(graph_and_unrolled() + "\n")
