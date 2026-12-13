"""Malawi address directory. Stable place codes and sources in MALAWI.md."""
import json
import re
from pathlib import Path

_data = json.loads(Path(__file__).with_name("malawi_v1.json").read_text(encoding="utf-8"))
REGION_NAMES = _data["regions"]
DISTRICT_NAMES = _data["districts"]
LOCATIONS = _data["locations"]


def _sort_key(name):
    # Keep numbered areas in numeric order in the picker.
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", name)]


def _names(authorities_only):
    regions = {name: {} for name in sorted(REGION_NAMES.values())}
    for code, district in sorted(DISTRICT_NAMES.items(), key=lambda item: item[1]):
        places = []
        for key, label in LOCATIONS.items():
            if key[:3] != code:
                continue
            if label.startswith(("TA ", "STA ")):
                places.append(label.split(" ", 1)[1])
            elif not authorities_only:
                places.append(label)
        regions[REGION_NAMES[code[0]]][district] = sorted(places, key=_sort_key)
    return regions


MALAWI_TAS_BY_REGION = _names(True)  # includes sub-authorities, never city wards
DIRECTORY = _names(False)
DISTRICTS_BY_REGION = {region: list(districts) for region, districts in DIRECTORY.items()}
MALAWI_DISTRICTS = sorted(DISTRICT_NAMES.values())


def normalise_address(region, district, area):
    region = (region or "").removesuffix(" Region")
    district = {"Mzuzu": "Mzuzu City", "Nkhatabay": "Nkhata Bay"}.get(district, district)
    area = re.sub(r"^(?:S?T/?A)\s+", "", area or "", flags=re.I)
    return region, district, area


def address_directory(saved=None):
    # Never mutate the module constant or accept unverified POST values as choices.
    result = {r: {d: list(names) for d, names in districts.items()} for r, districts in DIRECTORY.items()}
    if saved:
        region, district, area = normalise_address(*saved)
        places = result.get(region, {}).get(district)
        if places is not None and area and area not in places:
            places.append(area)  # historical spelling only, scoped to its original record
    return result
