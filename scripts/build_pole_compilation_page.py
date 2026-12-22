#!/usr/bin/env python3
"""Build the eleven-column pole table directly from the source CSV."""

from __future__ import annotations

import argparse
import html
import math
import re
from pathlib import Path

import pandas as pd
from site_level_common import assessment_href


REPO = Path(__file__).resolve().parents[1]
INPUT_CSV = REPO / "data" / "Baltica_poles.csv"
OUTPUT_HTML = REPO / "pages" / "pole_compilation.html"
HEADINGS = [
    "Code", "Rockname", "Nominal age (Ma)", "Age (Ma)",
    "SLAT (°)", "SLONG (°)", "PLAT (°)", "PLONG (°)",
    "A95 (°)", "Grade", "Reference",
]

# These verified filenames may contain old ages; do not infer ages from them.
# The expected unit prefix guards against reusing a code for a different unit.
ASSESSMENT_PAGE_OVERRIDES = {
    "B12": ("mean_katav_formation", "katav_formation_800_14.html"),
    "B29": (
        "mean_1500_ragunda_dykes_group_1",
        "mean_1500_ragunda_dykes_group_1_stromsbro_rapakivi_stro_1499_32.html",
    ),
    "B33": ("land_dyke_swarm", "aland_dyke_swarm_1578_35.html"),
    "S1": ("volyn_dniestr_bug_intrusions_e", "volyn_dniestr_bug_intrusions_1722_60.html"),
    "S2": ("volyn_dniestr_bug_intrusions_c_d", "volyn_dniestr_bug_intrusions_1755_61.html"),
    "S3": ("volyn_dniestr_bug_intrusions_b", "volyn_dniestr_bug_intrusions_2000_62.html"),
}


def norm(value):
    return re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower()).strip("_")


def safe(value):
    return "" if pd.isna(value) else html.escape(str(value), quote=True)


def fmt_num(value, decimals=None):
    if pd.isna(value):
        return ""
    number = float(value)
    if decimals is None:
        return format(number, ".12g")
    text = f"{number:.{decimals}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def fmt_age_with_error(age, error):
    age_text = fmt_num(age)
    if pd.isna(error):
        return age_text
    # CSV errors are already half-widths: 14 means ±14 Ma.
    return f"{age_text} ± {fmt_num(error)}"


def fmt_age_description(row):
    """Retain the complete source age descriptions, including multiple dates."""
    for column in ("Age (Ma)", "Age_text"):
        value = row.get(column)
        if pd.notna(value) and str(value).strip():
            return str(value).strip()
    return fmt_age_with_error(row["Age_Ma"], row["Age_error_Ma"])


def read_csv_flexible(path):
    for encoding in ("utf-8-sig", "cp1252", "latin1"):
        for separator in (";", ",", "\t"):
            try:
                frame = pd.read_csv(path, sep=separator, encoding=encoding, dtype=str)
                if len(frame.columns) >= 4:
                    return frame
            except (UnicodeDecodeError, pd.errors.ParserError):
                continue
    raise ValueError(f"Could not read the CSV: {path}")


def find_assessment_page(unit, age=None, pole_dir=None, code=None):
    """Keep the existing unit-based links, but never choose an ambiguous match."""
    if code is not None:
        repo = Path(pole_dir).parent if pole_dir is not None else REPO
        return assessment_href(code, unit, repo)
    pole_dir = Path(pole_dir) if pole_dir is not None else REPO / "pole_assessments"
    if not pole_dir.is_dir():
        return ""
    unit_key = norm(unit)
    if not unit_key:
        return ""
    override = ASSESSMENT_PAGE_OVERRIDES.get(str(code).strip())
    if override:
        expected_prefix, filename = override
        if unit_key.startswith(expected_prefix) and (pole_dir / filename).is_file():
            return "../pole_assessments/" + filename
    files = sorted(path for path in pole_dir.glob("*.html") if path.name != "index.html")
    matches = [path for path in files if unit_key in norm(path.stem)]
    if len(matches) == 1:
        return "../pole_assessments/" + matches[0].name
    if not matches:
        tokens = [token for token in unit_key.split("_") if len(token) > 3]
        if len(tokens) >= 2:
            matches = [
                path for path in files
                if all(token in norm(path.stem) for token in tokens[:2])
            ]
            if len(matches) == 1:
                return "../pole_assessments/" + matches[0].name
    if matches:
        print(f"Assessment link ambiguous for {unit!r}; showing plain code.")
    return ""


def build_page(frame, pole_dir=None):
    frame = frame.copy()
    frame.columns = [str(column).strip().lstrip("\ufeff") for column in frame.columns]
    if frame.columns.duplicated().any():
        raise ValueError("Duplicate CSV column headings after removing whitespace.")

    # Normalize whitespace and remove entirely blank records.
    for column in frame.columns:
        if pd.api.types.is_object_dtype(frame[column].dtype) or isinstance(frame[column].dtype, pd.StringDtype):
            frame[column] = frame[column].astype("string").str.strip().replace("", pd.NA)
    frame = frame.dropna(how="all").copy()

    # Accept both the requested CSV headings and the legacy internal names.
    aliases = {
        "Unit": ["Rockname", "ROCKNAME"],
        "Age_Ma": ["Nominal age_Ma", "Nominal_age_Ma", "Nominal age (Ma)"],
        "Rating": ["Grade"],
    }
    for internal, choices in aliases.items():
        present = next((name for name in choices if name in frame.columns), None)
        if present:
            frame[internal] = frame[present]
    if "Terrane" not in frame.columns:
        frame["Terrane"] = ""

    required = [
        "Code", "Unit", "Age_Ma", "S_LAT", "S_LONG",
        "P_LAT", "P_LONG", "A95", "Rating", "Reference",
    ]
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError(f"CSV missing {missing}. Run the updated Table 1 exporter first.")
    if frame.empty or frame["Code"].isna().any():
        raise ValueError("Every displayed pole must have a nonempty Code.")
    frame["Code"] = frame["Code"].astype("string").str.strip()
    if frame["Code"].eq("").any():
        raise ValueError("Every displayed pole must have a nonempty Code.")
    if frame["Code"].str.casefold().duplicated().any():
        raise ValueError("Duplicate pole codes in the CSV.")

    for column in ("Age_Ma", "S_LAT", "S_LONG", "P_LAT", "P_LONG", "A95"):
        frame[column] = pd.to_numeric(frame[column], errors="raise")
        if frame[column].isna().any():
            raise ValueError(f"Missing values in {column}.")
        if not frame[column].map(math.isfinite).all():
            raise ValueError(f"{column} must contain finite values.")

    # CSV values must be uncertainty half-widths: 14 means ±14 Ma.
    error_column = "Age_error_Ma"
    if error_column not in frame.columns:
        raise ValueError(
            f"CSV missing {error_column!r}. "
            "Add this column with age uncertainties in Ma; "
            "leave individual cells blank where unknown."
        )
    frame[error_column] = pd.to_numeric(
        frame[error_column].astype("string").str.strip().replace("", pd.NA),
        errors="raise",
    )
    known_errors = frame[error_column].dropna()
    if known_errors.lt(0).any() or not known_errors.map(math.isfinite).all():
        raise ValueError("Age_error_Ma must contain finite, nonnegative values.")

    paper_codes = (
        [f"B{i}" for i in range(1, 42)]
        + [f"F{i}" for i in range(1, 6)]
        + [f"Ka{i}" for i in range(1, 8)]
        + [f"Ko{i}" for i in range(1, 3)]
        + [f"S{i}" for i in range(1, 5)]
    )
    paper_rank = {code: position for position, code in enumerate(paper_codes)}
    unknown_codes = set(frame["Code"]) - set(paper_rank)
    if unknown_codes:
        raise ValueError(f"Review Table 1 order for these codes: {sorted(unknown_codes)}")
    frame = frame.sort_values(
        "Code", key=lambda col: col.map(paper_rank), kind="stable"
    )    
    rows = []
    links = 0
    for _, row in frame.iterrows():
        unit = "" if pd.isna(row["Unit"]) else str(row["Unit"])
        code = safe(row["Code"])
        unit_html = safe(unit)
        link = find_assessment_page(unit, row["Age_Ma"], pole_dir, row["Code"])
        if link:
            code = (
                f'<a href="{safe(link)}" title="{safe(unit)}" '
                f'aria-label="{safe(row["Code"])}: {safe(unit)}">{code}</a>'
            )
            unit_html = f'<a href="{safe(link)}">{unit_html}</a>'
            links += 1
        else:
            code = f'<span title="{safe(unit)}">{code}</span>'
        grade = "" if pd.isna(row["Rating"]) else str(row["Rating"]).strip()
        grade_class = {"A": "grade-a", "B": "grade-b", "C+": "grade-c"}.get(grade, "")
        age_with_error = fmt_age_description(row)
        search = " ".join(
            str(row[column])
            for column in required + ["Terrane", error_column]
            if pd.notna(row[column])
        ) + " " + age_with_error

        # Exactly eleven cells, in the same order as HEADINGS.
        reference_text = re.sub(r"\)\s*in\b", ") in", safe(row["Reference"]))
        cells = [
            ("code", code),
            ("unit", unit_html),
            ("", fmt_num(row["Age_Ma"])),
            ("age", safe(age_with_error)),
            ("", f'{float(row["S_LAT"]):.2f}'),
            ("", f'{float(row["S_LONG"]):.2f}'),
            ("", fmt_num(row["P_LAT"], 2)),
            ("", fmt_num(row["P_LONG"], 2)),
            ("", fmt_num(row["A95"], 2)),
            ("", f'<span class="badge {grade_class}">{safe(grade)}</span>'),
            
            ("ref",
             reference_text.split(" age:")[0].replace(",", "<br>")
             + (
                "<br>Age: " + reference_text.split(" age:", 1)[1].replace(",", " ")
                 if " age:" in safe(row["Reference"])
                 else ""
             )
            ),
]            
        td = "".join(f'<td class="{class_name}">{cell}</td>' for class_name, cell in cells)
        rows.append(f'<tr data-search="{safe(search)}">{td}</tr>')

    count = len(frame)
    print(f"Table: {count} poles; {links} linked assessment pages; {count - links} unlinked codes.")
    headers = "".join(f'<th scope="col">{safe(heading)}</th>' for heading in HEADINGS)
    return f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Pole compilation — Baltica Precambrian Poles</title>
  <style>
    body {{ margin:0; font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; background:#f4f6fb; color:#07152f; }}
    .layout {{ display:grid; grid-template-columns:290px minmax(0,1fr); min-height:100vh; }}
    nav {{ background:white; border-right:1px solid #d8e0ee; padding:28px 24px; position:sticky; top:0; height:100vh; box-sizing:border-box; overflow-y:auto; }}
    nav h1 {{ font-size:24px; line-height:1.05; color:#0c3c90; margin:0 0 8px; text-transform:uppercase; letter-spacing:.02em; }}
    nav .subtitle {{ font-weight:700; font-size:14px; margin-bottom:34px; }}
    nav a {{ display:block; color:#06152f; text-decoration:none; font-weight:650; padding:10px 12px; border-radius:10px; margin:3px 0; }}
    nav a.active {{ color:#1455d9; background:#dce9ff; }}
    nav a:hover {{ background:#eef3fa; }}
    main {{ min-width:0; padding:48px 20px 70px; max-width:none; }}
    h2 {{ font-size:42px; margin:0 0 18px; letter-spacing:-.03em; }}
    .intro {{ font-size:18px; line-height:1.55; max-width:950px; margin-bottom:22px; }}
    .card {{ background:white; border-radius:22px; padding:28px; box-shadow:0 14px 38px rgba(15,23,42,.08); }}
    .table-wrap {{ overflow:auto; border:1px solid #d8e0ee; border-radius:14px; }}
    table {{ border-collapse:collapse; width:100%; min-width:1800px; font-size:14px; }}
    th {{ background:#eef3fa; text-align:left; padding:12px 10px; position:sticky; top:0; z-index:1; white-space:nowrap; }}
    td {{ padding:11px 10px; border-top:1px solid #e2e8f0; vertical-align:top; }}
    td:not(:nth-child(2)):not(:nth-child(4)):not(:last-child) {{ white-space:nowrap; }}
    td.unit {{ min-width:210px; max-width:340px; overflow-wrap:anywhere; }}
    td.age {{ min-width:180px; max-width:340px; overflow-wrap:anywhere; }}
    tr:hover {{ background:#f8fbff; }}
    .unit a, .code a {{ color:#075ec9; text-decoration:underline; }}
    .ref {{ min-width:500px; max-width:700px; white-space:normal; overflow-wrap:anywhere; }}
    .ref strong {{ display:block; margin-top:6px; }}
    .ref br {{ display:block; }}
    .badge {{ display:inline-block; padding:4px 10px; border-radius:999px; font-weight:800; }}
    .grade-a {{ background:#d6f7df; color:#085b20; }}
    .grade-b {{ background:#dbeafe; color:#123f8c; }}
    .grade-c {{ background:#fff1c2; color:#725100; }}
    .count {{ color:#526174; margin-top:14px; font-size:14px; }}
    input {{ width:100%; box-sizing:border-box; padding:12px 14px; border:1px solid #cbd5e1; border-radius:12px; font-size:16px; margin-bottom:16px; }}
    .sr-only {{ position:absolute; width:1px; height:1px; padding:0; margin:-1px; overflow:hidden; clip:rect(0,0,0,0); white-space:nowrap; border:0; }}
    @media(max-width:850px) {{
    .layout {{ display:block; }}
    nav {{ position:relative; height:auto; border-right:0; border-bottom:1px solid #d8e0ee; }}
    h2 {{ font-size:34px; }}
    main {{ padding:28px 20px 50px; }}
    .card {{ padding:18px; }}
    }}

    nav summary {{
      display:block;
      color:#06152f;
      font-weight:650;
      padding:10px 12px;
      border-radius:10px;
      cursor:pointer;
      margin:3px 0;
      }}

      .assessment-list {{
      max-height:330px;
      overflow:auto;
      border-left:2px solid #e2e8f0;
      margin-left:12px;
      padding-left:8px;
      }}

      .assessment-list a {{
      font-size:13px;
      padding:6px 8px;
      color:#334155;
      line-height:1.25;
      font-weight:400 !important;
      }}
      </style>
</head>
<body>
<div class="layout">
  <nav aria-label="Main navigation">
    <h1>Baltica<br>Precambrian Poles</h1>
    <div class="subtitle">Working database prototype</div>
    <a href="../index.html">Home / overview</a>
    <a href="interactive_pole_map.html">Interactive pole map</a>
    <a class="active" href="pole_compilation.html" aria-current="page">Pole compilation</a>
    <a href="paleolatitude.html">Baltica paleolatitude through time</a>
    <a href="revisions_and_additions.html">Revisions and additions</a>
    <details><summary>Pole Assessments</summary><div class="assessment-list"><a href="../pole_assessments/zigan_formation_clastic_rocks_c_548_1.html">Zigan formation clastic rocks C <span class="small">(548 Ma)</span></a>
    <a href="../pole_assessments/zigan_htc_thin_beds_548_2.html">Zigan HTC thin beds <span class="small">(548 Ma)</span></a>
    <a href="../pole_assessments/mean_vendian_sediments_556_3.html">MEAN Vendian sediments <span class="small">(556 Ma)</span></a>
    <a href="../pole_assessments/winter_coast_sediments_556_4.html">Winter Coast Sediments <span class="small">(556 Ma)</span></a>
    <a href="../pole_assessments/zolotitsa_redbeds_556_5.html">Zolotitsa Redbeds <span class="small">(556 Ma)</span></a>
    <a href="../pole_assessments/zolotitsa_redbeds_556_6.html">Zolotitsa Redbeds <span class="small">(556 Ma)</span></a>
    <a href="../pole_assessments/chernokamenskay_group_sediments_c_557_7.html">Chernokamenskay group sediments C <span class="small">(557 Ma)</span></a>
    <a href="../pole_assessments/basu_formation_precise_560_8.html">Basu formation precise <span class="small">(560 Ma)</span></a>
    <a href="../pole_assessments/basu_kukkarauk_formation_c_562_9.html">Basu Kukkarauk formation C <span class="small">(562 Ma)</span></a>
    <a href="../pole_assessments/kurgashlya_formation_565_10.html">Kurgashlya formation <span class="small">(565 Ma)</span></a>
    <a href="../pole_assessments/bakeevo_formation_565_11.html">Bakeevo formation <span class="small">(565 Ma)</span></a>
    <a href="../pole_assessments/volhyn_lavas_571_12.html">Volhyn lavas <span class="small">(571 Ma)</span></a>
    <a href="../pole_assessments/egersund_dykes_616_13.html">Egersund dykes <span class="small">(616 Ma)</span></a>
    <a href="../pole_assessments/katav_formation_800_14.html">Katav Formation <span class="small">(800 Ma)</span></a>
    <a href="../pole_assessments/hunnedalen_dykes_848_15.html">Hunnedalen Dykes <span class="small">(848 Ma)</span></a>
    <a href="../pole_assessments/southwestern_telemark_lithotectonic_unit_900_16.html">Southwestern Telemark lithotectonic unit <span class="small">(900 Ma)</span></a>
    <a href="../pole_assessments/mean_rogaland_igneous_cx_903_17.html">MEAN Rogaland igneous cx <span class="small">(903 Ma)</span></a>
    <a href="../pole_assessments/bratton_and_algon_igneous_rocks_916_18.html">Bratton and Algon Igneous Rocks <span class="small">(916 Ma)</span></a>
    <a href="../pole_assessments/blekinge_dalarna_dykes_group_a_943_19.html">Blekinge Dalarna dykes Group A <span class="small">(943 Ma)</span></a>
    <a href="../pole_assessments/dykes_of_central_and_southern_sweden_945_20.html">Dykes of central and southern Sweden <span class="small">(945 Ma)</span></a>
    <a href="../pole_assessments/blekinge_dalarna_dykes_group_b_971_21.html">Blekinge Dalarna dykes Group B <span class="small">(971 Ma)</span></a>
    <a href="../pole_assessments/central_telemark_lithotectonic_unit_1000_22.html">Central Telemark lithotectonic unit <span class="small">(1000 Ma)</span></a>
    <a href="../pole_assessments/laanila_ristijarvi_dykes_1044_23.html">Laanila Ristijarvi Dykes <span class="small">(1044 Ma)</span></a>
    <a href="../pole_assessments/bamble_lithotectonic_unit_1090_24.html">Bamble lithotectonic unit <span class="small">(1090 Ma)</span></a>
    <a href="../pole_assessments/salla_dyke_width_60_100_m_1122_25.html">Salla Dyke width 60 100 m <span class="small">(1122 Ma)</span></a>
    <a href="../pole_assessments/mean_post_jotnian_intrusions_1258_26.html">MEAN post Jotnian intrusions <span class="small">(1258 Ma)</span></a>
    <a href="../pole_assessments/bornholm_group_i_dykes_1326_27.html">Bornholm Group I dykes <span class="small">(1326 Ma)</span></a>
    <a href="../pole_assessments/mashak_suite_1376_28.html">Mashak suite <span class="small">(1376 Ma)</span></a>
    <a href="../pole_assessments/lake_ladoga_basalt_sill_dykes_1452_29.html">Lake Ladoga basalt sill dykes <span class="small">(1452 Ma)</span></a>
    <a href="../pole_assessments/western_dalarna_intrusions_1465_30.html">Western Dalarna intrusions <span class="small">(1465 Ma)</span></a>
    <a href="../pole_assessments/mean_bunkris_glysjon_oje_delete_see_comment_1469_31.html">MEAN Bunkris Glysjon Oje delete (see comment) <span class="small">(1469 Ma)</span></a>
    <a href="../pole_assessments/mean_1500_ragunda_dykes_group_1_plus_str_msbro_rapakivi_str_msbro_dykes_r_d_rapakivi_1499_32.html">Mean 1500 Ragunda dykes group 1 plus Strömsbro rapakivi Strömsbro dykes Rödö rapakivi <span class="small">(1499 Ma)</span></a>
    <a href="../pole_assessments/ragunda_formation_1506_33.html">Ragunda Formation <span class="small">(1506 Ma)</span></a>
    <a href="../pole_assessments/ragunda_dykes_rapakivi_group_2_1510_34.html">Ragunda dykes rapakivi group 2 <span class="small">(1510 Ma)</span></a>
    <a href="../pole_assessments/land_dyke_swarm_1578_35.html">Åland dyke swarm <span class="small">(1578 Ma)</span></a>
    <a href="../pole_assessments/satakunta_dyke_swarm_c_1578_36.html">Satakunta dyke swarm C <span class="small">(1578 Ma)</span></a>
    <a href="../pole_assessments/hoting_basic_dykes_1614_37.html">Hoting basic dykes <span class="small">(1614 Ma)</span></a>
    <a href="../pole_assessments/h_me_e_w_satakunta_1642_38.html">Häme E W Satakunta <span class="small">(1642 Ma)</span></a>
    <a href="../pole_assessments/h_me_dyke_swarm_1647_39.html">Häme dyke swarm <span class="small">(1647 Ma)</span></a>
    <a href="../pole_assessments/turinge_gabbro_diabase_1700_40.html">Turinge gabbro diabase <span class="small">(1700 Ma)</span></a>
    <a href="../pole_assessments/mean_ropruchey_sill_1751_41.html">MEAN Ropruchey sill <span class="small">(1751 Ma)</span></a>
    <a href="../pole_assessments/shoksha_sandstones_1775_42.html">Shoksha Sandstones <span class="small">(1775 Ma)</span></a>
    <a href="../pole_assessments/sm_land_intrusives_c_1777_43.html">Småland intrusives C <span class="small">(1777 Ma)</span></a>
    <a href="../pole_assessments/hoting_gabbro_1786_44.html">Hoting gabbro <span class="small">(1786 Ma)</span></a>
    <a href="../pole_assessments/lake_ladoga_mean_intr_dykes_a_1800_45.html">Lake Ladoga Mean intr dykes A <span class="small">(1800 Ma)</span></a>
    <a href="../pole_assessments/nottr_sk_gabbro_1806_46.html">Notträsk gabbro <span class="small">(1806 Ma)</span></a>
    <a href="../pole_assessments/eastern_murmansk_sills_1860_47.html">Eastern Murmansk sills <span class="small">(1860 Ma)</span></a>
    <a href="../pole_assessments/keuruu_dykes_1869_48.html">Keuruu dykes <span class="small">(1869 Ma)</span></a>
    <a href="../pole_assessments/svecofennian_gabbro_intrusions_1885_49.html">Svecofennian gabbro intrusions <span class="small">(1885 Ma)</span></a>
    <a href="../pole_assessments/onega_1975_ma_intrusions_1976_50.html">Onega 1975 Ma Intrusions <span class="small">(1976 Ma)</span></a>
    <a href="../pole_assessments/varpaisj_rvi_dolerites_basement_2295_51.html">Varpaisjärvi dolerites basement <span class="small">(2295 Ma)</span></a>
    <a href="../pole_assessments/taivalkoski_2_3_ga_dyke_2339_52.html">Taivalkoski 2.3 Ga dyke <span class="small">(2339 Ma)</span></a>
    <a href="../pole_assessments/kivakka_intrusion_2443_53.html">Kivakka intrusion <span class="small">(2443 Ma)</span></a>
    <a href="../pole_assessments/karelian_dykes_2446_54.html">Karelian Dykes <span class="small">(2446 Ma)</span></a>
    <a href="../pole_assessments/mean_d_burakovskaya_intrusion_and_remagnetized_avdeev_shalskiy_dykes_2449_55.html">Mean D Burakovskaya intrusion and remagnetized Avdeev Shalskiy dykes <span class="small">(2449 Ma)</span></a>
    <a href="../pole_assessments/mean_d_shalskiy_deda_gorelyi_glubokaya_dyke_2511_56.html">Mean D&#x27; Shalskiy Deda Gorelyi Glubokaya dyke <span class="small">(2511 Ma)</span></a>
    <a href="../pole_assessments/tsuomasvarri_gabbro_diorite_intrusion_1931_57.html">Tsuomasvarri Gabbro Diorite Intrusion <span class="small">(1931 Ma)</span></a>
    <a href="../pole_assessments/kuetsyarvi_formation_2060_58.html">Kuetsyarvi Formation <span class="small">(2060 Ma)</span></a>
    <a href="../pole_assessments/generalskaya_layered_intrusion_2505_59.html">Generalskaya Layered Intrusion <span class="small">(2505 Ma)</span></a>
    <a href="../pole_assessments/volyn_dniestr_bug_intrusions_1722_60.html">Volyn Dniestr Bug intrusions <span class="small">(1722 Ma)</span></a>
    <a href="../pole_assessments/volyn_dniestr_bug_intrusions_1755_61.html">Volyn Dniestr Bug intrusions <span class="small">(1755 Ma)</span></a>
    <a href="../pole_assessments/volyn_dniestr_bug_intrusions_2000_62.html">Volyn Dniestr Bug intrusions <span class="small">(2000 Ma)</span></a>
    <a href="../pole_assessments/volyn_dniestr_bug_intrusions_a_group_2061_63.html">Volyn Dniestr Bug intrusions A group <span class="small">(2061 Ma)</span></a></div></details>
    <a href="references.html">References</a>
    <a href="resources.html">Resources</a>
  </nav>
  <main>
    <h2>Pole compilation</h2>
    <p class="intro">
      Working Baltica Precambrian pole compilation generated directly from
      <code>data/Baltica_poles.csv</code>. This page is regenerated by the build workflow after source-data updates.
    </p>
    <section class="card" aria-label="Searchable pole compilation">
      <label class="sr-only" for="search">Search the pole compilation</label>
      <input id="search" type="search" placeholder="Search codes, unit names, terranes, references, ages, grades...">
      <div class="table-wrap" role="region" aria-label="Pole data" tabindex="0">
        <table id="poleTable">
          <caption class="sr-only">Precambrian pole compilation</caption>
          <thead><tr>{headers}</tr></thead>
          <tbody>{''.join(rows)}</tbody>
        </table>
      </div>
      <p class="count" id="count" role="status" aria-live="polite">Showing {count} of {count} poles.</p>
    </section>
  </main>
</div>
<script>
function filterTable() {{
  const query = document.getElementById("search").value.trim().toLowerCase();
  const rows = document.querySelectorAll("#poleTable tbody tr");
  let shown = 0;
  rows.forEach(row => {{
    const match = row.dataset.search.toLowerCase().includes(query);
    row.hidden = !match;
    if (match) shown++;
  }});
  document.getElementById("count").textContent = `Showing ${{shown}} of {count} poles.`;
}}
document.getElementById("search").addEventListener("input", filterTable);
</script>
</body>
</html>
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=INPUT_CSV)
    parser.add_argument("--output", type=Path, default=OUTPUT_HTML)
    parser.add_argument("--pole-dir", type=Path, default=REPO / "pole_assessments")
    args = parser.parse_args()
    page = build_page(read_csv_flexible(args.input), pole_dir=args.pole_dir)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(page, encoding="utf-8")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
