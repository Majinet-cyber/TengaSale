"""Build the landing page's Africa map from Natural Earth country outlines.

Usage (from the repository root):
    python tools/build_africa_map.py path/to/ne_110m_admin_0_countries.geojson

Natural Earth (https://www.naturalearthdata.com/) is public domain. The geojson
is only needed to rebuild the map; it is not stored in the repository.

Writes the land paths into tengasale/templates/website/partials/region_map.svg,
between the "LAND:START" and "LAND:END" markers. The projection must match
MAP_PROJECTION in tengasale/website/views.py:
    x = (lon - LON0) * SCALE,  y = (LAT0 - lat) * SCALE
"""
import json
import re
import sys
from pathlib import Path

LON0, LAT0, SCALE = -19.0, 38.5, 7.0
WIDTH, HEIGHT = 553, 522
MARKETS = {"MWI": "malawi", "ZMB": "zambia", "ZWE": "zimbabwe", "KEN": "kenya"}
SVG = Path(__file__).resolve().parents[1] / "tengasale/templates/website/partials/region_map.svg"


def project(lon, lat):
    return (lon - LON0) * SCALE, (LAT0 - lat) * SCALE


def ring_path(ring):
    points, last = [], None
    for lon, lat in ring:
        x, y = project(lon, lat)
        # Whole pixels are plenty at this size; points far outside the frame
        # are pinned to its edge (invisible) to keep the page light.
        x = min(max(x, -12), WIDTH + 12)
        y = min(max(y, -12), HEIGHT + 12)
        p = f"{x:.0f},{y:.0f}"
        if p != last:
            points.append(p)
            last = p
    return "M" + " ".join(points) + "Z" if len(points) > 2 else ""


def in_view(rings):
    for ring in rings:
        for lon, lat in ring:
            x, y = project(lon, lat)
            if -40 <= x <= WIDTH + 40 and -40 <= y <= HEIGHT + 40:
                return True
    return False


def main(geojson_path):
    data = json.loads(Path(geojson_path).read_text(encoding="utf-8"))
    africa, other = [], []
    for feature in data["features"]:
        props, geom = feature["properties"], feature["geometry"]
        if not geom:
            continue
        polygons = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
        rings = [ring for poly in polygons for ring in poly[:1]]  # outer rings only
        if not in_view(rings):
            continue
        code = props.get("ADM0_A3") or props.get("ISO_A3")
        d = "".join(ring_path(r) for r in rings)
        if not d:
            continue
        if props.get("CONTINENT") == "Africa":
            if code in MARKETS:
                key = MARKETS[code]
                africa.append(f'<path id="land-{code}" class="market-country market-country--{key}" data-market="{key}" d="{d}"/>')
            else:
                africa.append(f'<path id="land-{code}" d="{d}"/>')
        else:
            other.append(f'<path class="beyond" d="{d}"/>')
    # Market countries last, so their borders draw on top of neighbours.
    africa.sort(key=lambda p: "market-country" in p)
    block = "\n".join(other + africa)
    svg = SVG.read_text(encoding="utf-8")
    svg, n = re.subn(r"(<!-- LAND:START -->\n)(?:.*?\n)?(<!-- LAND:END -->)", lambda m: m.group(1) + block + "\n" + m.group(2), svg, flags=re.S)
    if n != 1:
        sys.exit("LAND markers not found in region_map.svg")
    SVG.write_text(svg, encoding="utf-8")
    print(f"Wrote {len(africa)} African and {len(other)} neighbouring outlines ({len(block):,} bytes).")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
