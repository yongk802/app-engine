"""Render the paired p95 figure from an offline upload report."""
import json
import sys
from pathlib import Path
from xml.sax.saxutils import escape

INK, SUB = "#142e41", "#445e71"
LOWER, HIGHER = "#007864", "#bb4920"
SCALE = 1.43
PANELS = (("h2", 300), ("h3", 662))


def figure(study):
    if not study["schedule"]["complete"] or len(study["blocks"]) != 20:
        raise ValueError("expected all 20 paired blocks")
    svg = [
        ('<svg xmlns="http://www.w3.org/2000/svg" width="960" height="960" viewBox="0 0 960 960" '
         'role="img" aria-labelledby="title desc">'),
        '<title id="title">Change in upload p95 with the fixed reader</title>',
        ('<desc id="desc">Twenty pairs of guests. Bars compare upload p95 on each protocol. '
         'Median intervals cross zero. Three guests missed short requests.</desc>'),
        '<rect width="960" height="740" fill="white"/>',
        '<g font-family="Helvetica Neue, Arial, sans-serif" font-size="14" fill="#142e41">',
    ]

    def label(x, y, text, size=14, color=INK, weight=400, anchor="middle"):
        svg.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" '
                   f'font-weight="{weight}" fill="{color}">{escape(text)}</text>')

    def line(x, y, end, bottom, color, width=1):
        svg.append(f'<path d="M{x:g},{y} L{end:g},{bottom}" stroke="{color}" stroke-width="{width}"/>')

    label(24, 40, "Upload p95 change with the fixed reader", 27, INK, 700, "start")
    label(24, 69, "A = ss only   ·   B = ss plus fixed   ·   Each pair compares B with A, regardless of run order.",
          16, SUB, anchor="start")
    for x, title in ((40, "Pair"), (100, "Order"), (895, "Misses")):
        label(x, 133, title, 15, SUB, 600)
    label(25, 169, "Median", 16, INK, 600, "start")
    label(25, 190, "95% interval", 14, SUB, anchor="start")
    for i in range(20):
        if i % 2 == 0:
            svg.append(f'<rect x="16" y="{213+33*i}" width="928" height="33" fill="#f2f6f8"/>')
    for lane, center in PANELS:
        label(center, 106, "HTTP/"+lane[-1], 19, INK, 700)
        for tick in (-100, -50, 0, 50, 100):
            x = center + tick * SCALE
            label(x, 133, f"{tick:+d}%" if tick else "0%", 13, SUB)
            line(x, 213, x, 873, "#96aab4" if tick == 0 else "#dce6eb")
        ratio = study["effects_ms"][lane]["p95"]["b_over_a"]
        low, high = [100*(r-1) for r in ratio["confidence_interval"]]
        mid = 100*(ratio["median"]-1)
        line(center+SCALE*low, 159, center+SCALE*high, 159, INK, 3)
        for v in (low, high):
            line(center+SCALE*v, 153, center+SCALE*v, 165, INK, 2)
        svg.append(f'<circle cx="{center+SCALE*mid:.3f}" cy="159" r="5" fill="{INK}"/>')
        label(center, 190, f"{mid:+.2f}%  [{low:+.2f}%, {high:+.2f}%]", 16, INK, 600)
    line(16, 207, 944, 207, "#aabdc6")
    for i, block in enumerate(study["blocks"], 1):
        y = 229 + (i-1)*33
        svg.append(f'<g data-block="{i}">')
        label(40, y+5, f"{i:02}", weight=600)
        label(100, y+5, block["order"].upper(), color=SUB)
        for lane, center in PANELS:
            row = block["lanes"][lane]
            change = 100*(row["b"]["p95"]/row["a"]["p95"]-1)
            if abs(change) > 100:
                raise ValueError("increase the axis range")
            end = center+SCALE*change
            color = HIGHER if change > 0 else LOWER
            line(center, y, end, y, color, 11)
            label(center+(-8 if change > 0 else 8), y+5, f"{change:+.1f}%", 15, color, 500,
                  "end" if change > 0 else "start")
        for arm in ("a", "b"):
            n = study["guests"][block[arm]]["all_unexpected"]
            if n:
                label(895, y+5, f"{arm.upper()}  {n}", 14, "#883719", 600)
        svg.append('</g>')
    label(24, 906, "Negative values mean a lower p95 with the fixed reader. Intervals use 10,000 paired bootstrap draws.",
          15, SUB, anchor="start")
    label(24, 932, "Misses count short requests that never left the client. All measured uploads succeeded.",
          15, SUB, anchor="start")
    return "\n".join([*svg, '</g>', '</svg>', ''])


if __name__ == "__main__":
    sys.stdout.write(figure(json.loads(Path(sys.argv[1]).read_bytes())["diagnostic"]))
