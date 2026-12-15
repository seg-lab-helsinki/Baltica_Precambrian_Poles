"""Explicit assessment identities shared by links, site tables and plots.

No source measurements are modified. Configuration lives in
data/site_level_bindings.json; do not infer identity from similar filenames.
"""
import json
import math
import re
import unicodedata
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]


def unit_key(value):
    value = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")


def figure_slug(value):
    # Keep existing image-directory names; Unicode spellings are intentional.
    return re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower()).strip("_")


def load_master(repo=REPO):
    path = Path(repo) / "data/Baltica_poles.csv"
    frame = pd.read_csv(path, sep=";", encoding="utf-8-sig", dtype=str).fillna("")
    if frame["Code"].duplicated().any():
        raise ValueError("Duplicate master pole codes")
    return frame


def load_bindings(repo=REPO):
    repo = Path(repo)
    config = json.loads((repo / "data/site_level_bindings.json").read_text(encoding="utf-8"))["poles"]
    used_pages = {}
    active = {}
    for _, row in load_master(repo).iterrows():
        code = row["Code"].strip()
        if code not in config:
            raise ValueError(f"Add an explicit site-level binding for new pole {code}.")
        binding = dict(config[code])
        if unit_key(row["Rockname"]) != unit_key(binding["unit"]):
            raise ValueError(f"Pole {code} unit changed; review its page/sheet binding.")
        for filename in [binding["page"]] + binding.get("aliases", []):
            if Path(filename).name != filename or not filename.endswith(".html"):
                raise ValueError(f"Unsafe assessment filename for {code}: {filename}")
            if not (repo / "pole_assessments" / filename).is_file():
                raise FileNotFoundError(f"Assessment page missing for {code}: {filename}")
            if filename in used_pages:
                raise ValueError(f"Assessment page shared by {code} and {used_pages[filename]}")
            used_pages[filename] = code
        binding["code"] = code
        binding["master"] = row.to_dict()
        active[code] = binding
    return active


def assessment_href(code, unit, repo=REPO):
    code = str(code).strip()
    binding = load_bindings(repo).get(code)
    if binding is None:
        raise ValueError(f"No assessment binding for {code}")
    if unit_key(unit) != unit_key(binding["unit"]):
        raise ValueError(f"Unit mismatch for {code}")
    return "../pole_assessments/" + binding["page"]


def resolve_sheet(requested, sheet_names):
    if not requested:
        return None
    if requested in sheet_names:
        return requested
    matches = [s for s in sheet_names if unit_key(s) == unit_key(requested)]
    if len(matches) != 1:
        raise ValueError(f"Worksheet {requested!r} has {len(matches)} matches; review binding.")
    return matches[0]


def angular_distance(lat1, lon1, lat2, lon2):
    a, b = math.radians(float(lat1)), math.radians(float(lat2))
    c = math.sin(a)*math.sin(b) + math.cos(a)*math.cos(b)*math.cos(math.radians(float(lon1)-float(lon2)))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def source_note(binding):
    notes = ["Calculated from workbook VGP rows, not substituted with the Table 1 pole."]
    if binding.get("display_antipode"):
        notes.append("Whole-group antipodal display: latitude sign reversed and longitude shifted by 180 degrees; original workbook values unchanged.")
    if binding["master"].get("Coordinate_source") == "Clat/Clong":
        notes.append("Table 1 uses Clat/Clong corrected coordinates. No correction/rotation has been invented for the individual workbook VGPs.")
    notes.append("Rows can include grouped means or repeated observations; row count is not automatically a count of independent sites.")
    return " ".join(notes)
