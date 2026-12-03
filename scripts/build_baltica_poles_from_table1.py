#!/usr/bin/env python3
"""Export the final Table 1, including its pole codes and terrane sections.

Default input: data/Table1_Salminen_etal_2027.xlsx
Output:        data/Baltica_poles.csv (UTF-8 BOM, semicolon-separated)

Coordinate policy is intentionally unchanged from the supplied script:
use the complete Clat/Clong pair where available, otherwise PLAT/PLONG.
The unnamed, polarity-inverted columns are NOT used without approval.
Missing numerical age bounds remain blank, not zero-width uncertainties.
Rockname, Nominal age_Ma and Grade are retained as requested. Unit, Age_Ma
and Rating contain the same values for compatibility with existing scripts.
"""

from __future__ import annotations

import argparse
import csv
import math
import re
from pathlib import Path

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
INPUT_XLSX = REPO_ROOT / "data" / "Table1_Salminen_etal_2027.xlsx"
OUTPUT_CSV = REPO_ROOT / "data" / "Baltica_poles.csv"
KEEP_GRADES = {"A", "B", "C+"}
OUTPUT_COLUMNS = [
    "Code", "Rockname", "Nominal age_Ma", "S_LAT (°)", "S_LONG (°)",
    "P_LAT (°)", "P_LONG (°)", "A95 (°)", "Grade", "Reference",
    "Terrane", "Unit", "Age_Ma", "Rating", "age_min", "age_max",
    "Age_text", "Coordinate_source",
]


def clean_text(value):
    if value is None or pd.isna(value):
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def normalize_header(value):
    text = clean_text(value).lower().replace("_", " ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def clean_number(value):
    if not clean_text(value):
        return None
    text = clean_text(value).replace(",", ".")
    text = text.replace("−", "-").replace("–", "-").replace("—", "-")
    try:
        number = float(text)
    except ValueError:
        # Retain the previous script's midpoint convention for explicit ranges.
        match = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*-+\s*([+-]?\d+(?:\.\d+)?)\s*", text)
        if not match:
            raise ValueError(f"Not an unambiguous number: {value!r}")
        number = (float(match[1]) + float(match[2])) / 2
    if not math.isfinite(number):
        raise ValueError(f"Non-finite number: {value!r}")
    return number


def fmt_number(number):
    return "" if number is None else format(number, ".12g")


def pick_column(columns, candidates, required=True):
    lookup = {normalize_header(column): column for column in columns}
    for candidate in candidates:
        if normalize_header(candidate) in lookup:
            return lookup[normalize_header(candidate)]
    if required:
        raise RuntimeError(f"Missing column: {candidates}. Found: {list(columns)}")
    return None


def find_header_row(raw):
    for index in range(min(25, len(raw))):
        fields = {normalize_header(value) for value in raw.iloc[index]}
        has_identity = bool(fields & {"code", "pole code", "terrane", "block", "craton"})
        has_unit = bool(fields & {"rockname", "rock name", "unit"})
        has_age = bool(fields & {"nominal age", "age nominal", "age ma", "age"})
        has_pole = bool(fields & {"plat", "p lat", "pole latitude"})
        if has_identity and has_unit and has_age and has_pole:
            return index
    raise RuntimeError("Could not find a Code/Terrane, ROCKNAME, nominal age, PLAT header row.")


def read_table1(path=INPUT_XLSX):
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(
            f"Missing source: {path}\n"
            "Upload the final workbook to data/ under the exact filename "
            "Table1_Salminen_etal_2027.xlsx, replacing the older workbook."
        )
    with pd.ExcelFile(path) as workbook:
        candidates = ["Table 1 FINAL", "Table 1", "Table1", "table 1", "Sheet1"]
        sheet = next((name for name in candidates if name in workbook.sheet_names), workbook.sheet_names[0])
        raw = pd.read_excel(workbook, sheet_name=sheet, header=None, dtype=object)
    header_index = find_header_row(raw)
    # Omit unnamed columns: in this source they hold unapproved polarity variants.
    positions = [position for position, value in enumerate(raw.iloc[header_index]) if clean_text(value)]
    headers = [clean_text(raw.iat[header_index, position]) for position in positions]
    if len({normalize_header(header) for header in headers}) != len(headers):
        raise RuntimeError("Duplicate named column headers. Please make them unique.")
    frame = raw.iloc[header_index + 1:, positions].copy()
    frame.columns = headers
    frame = frame.dropna(how="all")
    # Keep Excel row numbers for actionable validation errors.
    frame.index = frame.index + 1
    print(f"Read {path.name}; sheet '{sheet}'; header at Excel row {header_index + 1}.")
    return frame


def build_baltica_poles(frame):
    columns = frame.columns
    code = pick_column(columns, ["Code", "Pole code"])
    terrane = pick_column(columns, ["Terrane", "Block", "Craton"], required=False)
    unit = pick_column(columns, ["ROCKNAME", "Rock name", "Unit"])
    age = pick_column(columns, ["nominal age", "Age nominal", "Age_Ma", "Age Ma", "Age"])
    age_text = pick_column(columns, ["Age (Ma)", "Age text"], required=False)
    age_low = pick_column(columns, ["lomagage", "lowmagage", "age_min", "Age low"], required=False)
    age_high = pick_column(columns, ["himagage", "highmagage", "age_max", "Age high"], required=False)
    grade = pick_column(columns, ["Grade", "Rating"])
    site_lat = pick_column(columns, ["SLAT", "S_LAT", "SLAT°N", "site latitude", "site lat"])
    site_lon = pick_column(columns, ["SLONG", "S_LONG", "SLONG°E", "site longitude", "site lon"])
    pole_lat = pick_column(columns, ["PLAT", "P_LAT", "Pole latitude"])
    pole_lon = pick_column(columns, ["PLONG", "P_LONG", "Pole longitude"])
    corrected_lat = pick_column(columns, ["Clat", "Corrected latitude", "Corrected lat"], required=False)
    corrected_lon = pick_column(columns, ["Clong", "Corrected longitude", "Corrected long"], required=False)
    a95 = pick_column(columns, ["A95", "Alpha95"])
    reference = pick_column(columns, ["Pole ref", "Reference", "References", "Authors"])

    current_terrane = ""
    rows, errors, excluded = [], [], []
    for excel_row, row in frame.iterrows():
        pole_code = clean_text(row[code])
        rock = clean_text(row[unit])
        raw_grade = clean_text(row[grade]).upper().replace(" ", "")
        # For grouped final tables, the section name is in the Code column.
        if not terrane and pole_code and not rock and not raw_grade and not clean_text(row[age]):
            current_terrane = pole_code
            continue
        if not rock:
            if pole_code or raw_grade:
                errors.append(f"Excel row {excel_row}: pole row has no ROCKNAME.")
            continue
        if raw_grade not in KEEP_GRADES:
            if raw_grade == "D":
                excluded.append(f"row {excel_row}: {pole_code or '(uncoded)'} {rock} (D)")
            else:
                errors.append(f"Excel row {excel_row}: unrecognized grade {raw_grade!r}; expected A/B/C+/D.")
            continue
        section = clean_text(row[terrane]) if terrane else current_terrane
        try:
            if not pole_code or not section:
                raise ValueError("a retained pole needs a Code and a Terrane/section")
            nominal = clean_number(row[age])
            slat, slon = clean_number(row[site_lat]), clean_number(row[site_lon])
            plat, plon = clean_number(row[pole_lat]), clean_number(row[pole_lon])
            clat = clean_number(row[corrected_lat]) if corrected_lat else None
            clon = clean_number(row[corrected_lon]) if corrected_lon else None
            if (clat is None) != (clon is None):
                raise ValueError("Clat and Clong must be supplied as a complete pair")
            coordinate_source = "Clat/Clong" if clat is not None else "PLAT/PLONG"
            if clat is not None:
                plat, plon = clat, clon
            uncertainty = clean_number(row[a95])
            if any(value is None for value in (nominal, slat, slon, plat, plon, uncertainty)):
                raise ValueError("missing nominal age, sampling/pole coordinates, or A95")
            if not (nominal >= 0 and -90 <= slat <= 90 and -90 <= plat <= 90 and 0 <= uncertainty <= 180):
                raise ValueError("age, latitude or A95 is outside its valid range")
            if not (-360 <= slon <= 360 and -360 <= plon <= 360):
                raise ValueError("longitude is outside -360 to 360 degrees")
            low = clean_number(row[age_low]) if age_low else None
            high = clean_number(row[age_high]) if age_high else None
            if (low is not None and low > nominal) or (high is not None and high < nominal):
                raise ValueError("explicit age bounds do not bracket nominal age")
            ref = clean_text(row[reference])
            if not ref:
                raise ValueError("missing pole reference")
            rows.append({
                "Code": pole_code, "Terrane": section, "Unit": rock,
                "Age_Ma": fmt_number(nominal), "age_min": fmt_number(low), "age_max": fmt_number(high),
                "Rating": raw_grade, "S_LONG": fmt_number(slon), "S_LAT": fmt_number(slat),
                "P_LONG": fmt_number(plon % 360), "P_LAT": fmt_number(plat), "A95": fmt_number(uncertainty),
                "Reference": ref, "Age_text": clean_text(row[age_text]) if age_text else "",
                "Coordinate_source": coordinate_source,
            })
        except ValueError as exc:
            errors.append(f"Excel row {excel_row} ({pole_code}): {exc}")
    if errors:
        raise RuntimeError("Export stopped; no CSV was written:\n" + "\n".join(errors))
    result = pd.DataFrame(rows)
    if result.empty:
        raise RuntimeError("No A/B/C+ poles found.")
    # Keep both the requested names and the names expected by existing readers.
    result["Rockname"] = result["Unit"]
    result["Nominal age_Ma"] = result["Age_Ma"]
    result["Grade"] = result["Rating"]
    result = result[OUTPUT_COLUMNS]
    if result["Code"].str.casefold().duplicated().any():
        raise RuntimeError("Duplicate pole codes; no CSV was written.")
    result["_age"] = pd.to_numeric(result["Age_Ma"])
    result = result.sort_values(["_age", "Terrane", "Code"], kind="stable").drop(columns="_age").reset_index(drop=True)
    for entry in excluded:
        print("Excluded:", entry)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=INPUT_XLSX)
    parser.add_argument("--output", type=Path, default=OUTPUT_CSV)
    args = parser.parse_args()
    result = build_baltica_poles(read_table1(args.input))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    result.to_csv(args.output, sep=";", index=False, encoding="utf-8-sig", quoting=csv.QUOTE_MINIMAL)
    print(f"Saved {len(result)} A/B/C+ poles to {args.output}")
    print("Terranes:", result["Terrane"].value_counts().to_dict())
    print("Grades:", result["Rating"].value_counts().to_dict())
    print("Coordinates: Clat/Clong where available, otherwise PLAT/PLONG. No polarity inversions applied.")
    if result[["age_min", "age_max"]].eq("").any().any():
        print("NOTE: Missing explicit numerical age bounds are blank. Age_text retains the supplied age descriptions.")


if __name__ == "__main__":
    main()
