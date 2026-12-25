"""Reading bar and column charts: pairs each category label with the value printed above it."""

from __future__ import annotations

import re

_VALUE = re.compile(r"^[-\u2212+]?[$\u00a3\u20ac]?\d[\d,]*(\.\d+)?\s?(%|°C|°F|[A-Za-z]{1,3})?$")


def _groups(words: list[list]) -> list[list[list]]:
    """Rows of word groups. Words on one line that sit close together form a group."""
    rows: list[list[list]] = []
    for w in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
        centre = (w[1] + w[3]) / 2
        if rows and abs(centre - sum((x[1] + x[3]) / 2 for x in rows[-1]) / len(rows[-1])) < (w[3] - w[1]) * 0.6:
            rows[-1].append(w)
        else:
            rows.append([w])
    out = []
    for row in rows:
        row.sort(key=lambda w: w[0])
        groups = [[row[0][0], row[0][1], row[0][2], row[0][3], row[0][4]]]
        for w in row[1:]:
            last = groups[-1]
            if w[0] - last[2] < 0.022:  # fraction of the figure width
                groups[-1] = [last[0], min(last[1], w[1]), w[2], max(last[3], w[3]), f"{last[4]} {w[4]}"]
            else:
                groups.append([w[0], w[1], w[2], w[3], w[4]])
        out.append(groups)
    return out


def read_chart_values(words: list[list]) -> list[list]:
    """[category, value, box] for each column, from [x0, y0, x1, y1, text] words given as fractions of the figure,
    or [] when the figure doesn't look like a labelled column chart. The box covers the column, from
    its value down to its label."""
    rows = [r for r in _groups(words) if r]
    axis = max((r for r in rows if (r[0][1] + r[0][3]) / 2 > 0.6 and sum(not _VALUE.match(g[4]) for g in r) >= 2),
               key=len, default=None)
    if axis is None:
        return []
    axis = [g for g in axis if re.search(r"\w", g[4])]
    centres = [(g[0] + g[2]) / 2 for g in axis]
    slot = min((b - a for a, b in zip(centres, centres[1:])), default=0)
    if slot < 0.05:
        return []
    top = axis[0][1]
    values = [(g, (g[0] + g[2]) / 2) for r in rows if r is not axis for g in r if _VALUE.match(g[4]) and g[3] <= top + 0.01]
    pairs = []
    for g, centre in zip(axis, centres):
        above = [v for v, c in values if abs(c - centre) < slot * 0.3]
        if len(above) == 1:
            value = above[0]
            box = [min(g[0], value[0], centre - slot * 0.33), value[1] - 0.015, max(g[2], value[2], centre + slot * 0.33), g[3] + 0.01]
            pairs.append([g[4], value[4], [round(min(max(v, 0.0), 1.0), 4) for v in box]])
    return pairs if len(pairs) >= 2 and len(pairs) >= 0.6 * len(axis) else []


def describe_chart(points: list[list]) -> str:
    return "Chart values: " + ", ".join(f"{label}: {value}" for label, value, _ in points) if points else ""
