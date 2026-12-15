"""The Tenga Weave: an original geometric cloth drawn from real progress.

Every record gets its own pattern, derived only from its reference, so the same
application always shows the same cloth. A tile is coloured only when the caller
says that step is done; unfinished steps show bare warp threads. The caller must
pass server-confirmed state. Nothing here reads or stores personal data.
"""

from __future__ import annotations

import hashlib

from django.utils.html import format_html
from django.utils.safestring import mark_safe

GRID = 8  # cells per tile side; tiles mirror both ways, like woven cloth
PALETTES = (
    ("#101827", "#ff6b25", "#ffc44d", "#f7f8fa"),
    ("#0f4c3a", "#ffc44d", "#f7f8fa", "#ff6b25"),
    ("#8f2f14", "#ffc44d", "#101827", "#f7f8fa"),
    ("#101827", "#16865c", "#f7f8fa", "#ff6b25"),
)


def _digest(*parts) -> bytes:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()


def _tile_paths(seed, index) -> list[tuple[str, str]]:
    """[(colour, path data)] for one 8x8 tile, horizontal runs merged."""
    h = _digest(seed, index)
    palette = PALETTES[_digest(seed)[0] % len(PALETTES)]
    metric = h[0] % 4
    rows: dict[str, list[str]] = {}
    half = GRID // 2
    for y in range(GRID):
        dy = half - 1 - y if y < half else y - half
        run_start, run_colour = 0, None
        for x in range(GRID + 1):
            colour = None
            if x < GRID:
                dx = half - 1 - x if x < half else x - half
                ring = (dx + dy, max(dx, dy), abs(dx - dy), dx * 2 + dy)[metric]
                colour = palette[h[1 + ring] % len(palette)]
            if colour != run_colour:
                if run_colour:
                    rows.setdefault(run_colour, []).append(f"M{run_start} {y}h{x - run_start}v1h-{x - run_start}z")
                run_start, run_colour = x, colour
    return [(c, "".join(d)) for c, d in rows.items()]


def weave_strip(seed, done: int, total: int, *, label: str = "", columns: int | None = None, live: bool = True):
    """SVG cloth of `total` tiles with the first `done` woven."""
    total = max(1, min(int(total or 1), 60))
    done = max(0, min(int(done or 0), total))
    cols = columns or total
    rows = -(-total // cols)
    out = []
    for i in range(total):
        x, y = (i % cols) * GRID, (i // cols) * GRID
        if i < done:
            body = "".join(f'<path fill="{c}" d="{d}"/>' for c, d in _tile_paths(seed, i))
            cls = "tf-weave__tile is-woven"
        else:
            body = '<path class="tf-weave__warp" d="M1 0v8M3 0v8M5 0v8M7 0v8"/>'
            cls = "tf-weave__tile" + (" is-next" if live and i == done else "")
        out.append(f'<g class="{cls}" style="--i:{i}" transform="translate({x} {y})"><g>{body}</g></g>')
    return format_html(
        '<svg class="tf-weave" viewBox="0 0 {} {}" role="img" aria-label="{}" shape-rendering="crispEdges">{}</svg>',
        cols * GRID, rows * GRID, label or f"{done} of {total} steps complete", mark_safe("".join(out)),
    )
