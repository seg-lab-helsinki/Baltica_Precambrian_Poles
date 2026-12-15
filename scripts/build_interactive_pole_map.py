#!/usr/bin/env python3
"""Build the interactive sampling map on maps/Webpage_Map.svg (no tile API).

The SVG's existing geographic grid is calibrated to Leaflet's EPSG:3857.
Only its viewport is cropped; the supplied geological vectors are not redrawn.
Its geological legend is displayed separately, below the interactive map.
Run from the repository with: python scripts/build_interactive_pole_map.py
Requires the same pandas, folium and branca dependencies as the original.
"""

from pathlib import Path
import base64
import copy
import html
import math
import re
import xml.etree.ElementTree as ET

import pandas as pd
from site_level_common import assessment_href
import folium
from branca.colormap import linear
from branca.element import MacroElement, Template


REPO = Path(__file__).resolve().parents[1]
INPUT_CSV = REPO / "data" / "Baltica_poles.csv"
OUTPUT_HTML = REPO / "pages" / "interactive_pole_map.html"
GEOLOGICAL_SVG = REPO / "maps" / "Webpage_Map.svg"


def _numbers(text):
    return [float(v) for v in re.findall(r"[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?", text)]


def _axis_transform(element):
    """The supplied SVG uses axis-aligned affine matrices for its grid."""
    transform = element.get("transform", "")
    if not transform:
        return (1.0, 1.0, 0.0, 0.0)
    values = _numbers(transform)
    if not transform.startswith("matrix(") or len(values) != 6:
        raise ValueError("Unsupported SVG grid transform; recalibration is required.")
    a, b, c, d, tx, ty = values
    if abs(b) > 1e-10 or abs(c) > 1e-10 or a <= 0 or d <= 0:
        raise ValueError("SVG grid has rotation/skew; recalibration is required.")
    return a, d, tx, ty


def _line_fit(xs, ys):
    xm = sum(xs) / len(xs)
    ym = sum(ys) / len(ys)
    slope = sum((x - xm) * (y - ym) for x, y in zip(xs, ys)) / sum((x - xm)**2 for x in xs)
    offset = ym - slope * xm
    error = max(abs(y - (offset + slope * x)) for x, y in zip(xs, ys))
    return slope, offset, error


def _mercator_y(latitude):
    return math.log(math.tan(math.pi / 4 + math.radians(latitude) / 2))


def _svg_uri(root, viewport):
    root.set("viewBox", " ".join(str(v) for v in viewport))
    root.set("width", str(viewport[2]))
    root.set("height", str(viewport[3]))
    root.set("preserveAspectRatio", "none")
    root.set("style", "background:white")
    # Explicit background also works in SVG renderers that ignore root CSS.
    background = ET.Element("{http://www.w3.org/2000/svg}rect", {
        "x": str(viewport[0]), "y": str(viewport[1]),
        "width": str(viewport[2]), "height": str(viewport[3]), "fill": "white",
    })
    root.insert(0, background)
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    return "data:image/svg+xml;base64," + base64.b64encode(ET.tostring(root, encoding="utf-8")).decode("ascii")


def geological_background(path):
    """Calibrate this particular supplied artwork from 10-degree graticules.

    Grid IDs/latitude labels and the legend crop refer to Webpage_Map.svg.
    Fail visibly if a different layout is supplied: never silently misplace data.
    Bounds include the map's label margins, but NOT the geological legend.
    Returns (image data URI, geographic bounds, legend data URI).
    """
    if not path.is_file():
        raise FileNotFoundError(f"Upload the geological map to {path}")
    root = ET.parse(path).getroot()
    elements = {e.get("id"): e for e in root.iter() if e.get("id")}
    required = ["Map 1: Grids", "g606", "Legend"] + [f"path{i}" for i in range(586, 606, 2)]
    missing = [key for key in required if key not in elements]
    if missing:
        raise ValueError(f"Different SVG layout ({missing}); please recalibrate the map.")
    viewport = _numbers(root.get("viewBox", ""))
    if len(viewport) != 4 or any(abs(a-b) > 0.02 for a, b in zip(viewport, [0, 0, 2671.321, 2991.8636])):
        raise ValueError("SVG layout/size changed; please recalibrate the map.")
    # Refuse active SVG content or linked images; the supplied map is standalone.
    for element in root.iter():
        if element.tag.split("}")[-1] in {"script", "foreignObject", "image"}:
            raise ValueError("Use the original standalone vector geological SVG.")
        if any(key.lower().split("}")[-1].startswith("on") for key in element.attrib):
            raise ValueError("Unexpected active SVG content.")
    outer_x, outer_y, outer_tx, outer_ty = _axis_transform(elements["Map 1: Grids"])
    inner_x, inner_y, inner_tx, inner_ty = _axis_transform(elements["g606"])

    def canvas_xy(element):
        x, y = _numbers(element.get("d", ""))[:2]
        return (outer_x * (inner_x * x + inner_tx) + outer_tx,
                outer_y * (inner_y * y + inner_ty) + outer_ty)

    longitudes = list(range(0, 61, 10))
    canvas_x = [canvas_xy(elements[f"path{i}"])[0] for i in range(592, 606, 2)]
    latitudes = [70, 60, 50]
    canvas_y = [canvas_xy(elements[f"path{i}"])[1] for i in (586, 588, 590)]
    sx, tx, ex = _line_fit(longitudes, canvas_x)
    sy, ty, ey = _line_fit([_mercator_y(lat) for lat in latitudes], canvas_y)
    if ex > 0.05 or ey > 0.05 or sx <= 0 or sy >= 0:
        raise ValueError("SVG grid no longer matches Mercator; cannot align markers safely.")
    # A true Mercator image must also have equal horizontal/vertical scale.
    if abs(abs(sy) / (sx * 180 / math.pi) - 1) > 0.0001:
        raise ValueError("SVG grid scale changed; cannot align markers safely.")
    print(f"Geological SVG calibration residual: {max(ex, ey):.4f} SVG units.")
    # Map frame ends at about y=2428; labels end before y=2540.
    # The supplied legend starts below this, and is not georeferenced.
    _, _, width, height = viewport
    map_height = 2540.0
    west = (0 - tx) / sx
    east = (width - tx) / sx
    north = math.degrees(2 * math.atan(math.exp((0 - ty) / sy)) - math.pi / 2)
    south = math.degrees(2 * math.atan(math.exp((map_height - ty) / sy)) - math.pi / 2)
    bounds = [[south, west], [north, east]]

    map_root = copy.deepcopy(root)
    for child in list(map_root):
        if child.get("id") == "Legend":
            map_root.remove(child)
    legend_root = copy.deepcopy(root)
    for child in list(legend_root):
        if child.tag.split("}")[-1] != "defs" and child.get("id") != "Legend":
            legend_root.remove(child)
    return (_svg_uri(map_root, [0, 0, width, map_height]), bounds,
            _svg_uri(legend_root, [0, map_height, width, height - map_height]))


class MapLegend(MacroElement):
    def __init__(self):
        super().__init__()
        self._name = "MapLegend"
        self._template = Template("""
        {% macro script(this, kwargs) %}
        var legend = L.control({position: 'bottomleft'});
        legend.onAdd = function (map) {
            var div = L.DomUtil.create('div', 'map-legend');
            div.innerHTML = `
                <div style="
                    background: rgba(255,255,255,0.94);
                    padding: 12px 14px;
                    border: 1px solid #888;
                    border-radius: 6px;
                    font-size: 13px;
                    line-height: 1.45;
                    box-shadow: 0 1px 5px rgba(0,0,0,0.25);
                    min-width: 190px;
                ">
                    <b>Sampling localities</b><br>

                    <span style="
                        display:inline-block;
                        width:13px;
                        height:13px;
                        background:#777;
                        border:1.6px solid #111;
                        transform:rotate(45deg);
                        margin-right:7px;
                    "></span>
                    A-grade<br>

                    <span style="
                        display:inline-block;
                        width:13px;
                        height:13px;
                        background:#777;
                        border:1.6px solid #111;
                        margin-right:7px;
                    "></span>
                    B-grade<br>

                    <span style="
                        display:inline-block;
                        width:13px;
                        height:13px;
                        border-radius:50%;
                        background:#777;
                        border:1.6px solid #111;
                        margin-right:7px;
                    "></span>
                    C+-grade<br>

                    <span style="font-size:12px;color:#444;">
                        Colour = nominal age
                    </span>
                </div>
            `;
            L.DomEvent.disableClickPropagation(div);
            return div;
        };
        legend.addTo({{this._parent.get_name()}});
        {% endmacro %}
        """)


def norm(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s).strip().lower()).strip("_")


def read_csv_flexible(path):
    encodings = ["utf-8-sig", "cp1252", "latin1"]
    separators = [";", ",", "\t"]

    for enc in encodings:
        for sep in separators:
            try:
                df = pd.read_csv(
                    path,
                    sep=sep,
                    engine="python",
                    encoding=enc,
                    dtype=str,
                )
                if len(df.columns) >= 4:
                    print(f"Read {path} using encoding={enc}, separator={repr(sep)}")
                    return df
            except (UnicodeDecodeError, pd.errors.ParserError):
                pass

    raise ValueError(f"Could not read CSV file correctly: {path}")


def pick_col(df, names, required=False):
    lookup = {norm(c): c for c in df.columns}

    for n in names:
        key = norm(n)
        if key in lookup:
            return lookup[key]

    if required:
        raise KeyError(
            f"Missing required column. Tried {names}. Available columns: {list(df.columns)}"
        )

    return None


def safe(x):
    return "—" if pd.isna(x) else html.escape(str(x))


def num(x, nd=1):
    try:
        if pd.isna(x):
            return "—"
        return f"{float(x):.{nd}f}"
    except Exception:
        return safe(x)


def marker_html(color, grade):
    """
    Marker convention matched to manuscript geology map:
        A-grade  = diamond
        B-grade  = square
        C+-grade = circle
    """
    g = str(grade).upper().strip().replace(" ", "")

    # A-grade = diamond
    if g.startswith("A"):
        return f"""
        <div style="
            width:14px;
            height:14px;
            background:{color};
            border:1.8px solid #111;
            transform:rotate(45deg);
            opacity:.95;
        "></div>
        """

    # B-grade = square
    if g.startswith("B"):
        return f"""
        <div style="
            width:14px;
            height:14px;
            background:{color};
            border:1.8px solid #111;
            opacity:.95;
        "></div>
        """

    # C+ grade = circle
    return f"""
    <div style="
        width:14px;
        height:14px;
        background:{color};
        border:1.8px solid #111;
        border-radius:50%;
        opacity:.95;
    "></div>
    """


def assessment_link(pole_id="", unit="", age="", code=None):
    """
    Try to link a marker to a pole-assessment page.

    The current Baltica_poles.csv may not contain pole_id, so this function
    also searches by normalized unit name.
    """
    if code is not None:
        return assessment_href(code, unit, REPO)
    pole_dir = REPO / "pole_assessments"
    if not pole_dir.exists():
        return ""

    html_files = list(pole_dir.glob("*.html"))

    search_terms = []

    if pole_id and str(pole_id).lower() != "nan":
        search_terms.append(norm(pole_id))

    if unit and str(unit).lower() != "nan":
        unit_slug = norm(unit)
        search_terms.append(unit_slug)

        # Also try a simplified version without common suffix words.
        simplified = re.sub(r"(_c|_precise|_group_a|_group_b)$", "", unit_slug)
        if simplified and simplified != unit_slug:
            search_terms.append(simplified)

    # First: exact or strong filename match
    for term in search_terms:
        if not term:
            continue

        for f in html_files:
            if term in norm(f.stem):
                return "../pole_assessments/" + f.name

    return ""


def main():
    if not INPUT_CSV.exists():
        raise FileNotFoundError(f"Cannot find {INPUT_CSV}")

    df = read_csv_flexible(INPUT_CSV)
    df.columns = [str(c).strip() for c in df.columns]

    c_unit = pick_col(df, ["Unit", "ROCKNAME", "rockname", "unit", "name"])
    c_age = pick_col(df, ["Age_Ma", "age_ma", "age", "nominal_age_ma"], required=True)
    c_grade = pick_col(df, ["Rating", "rating", "grade", "Grade"], required=True)

    # IMPORTANT: these are sampling/locality coordinates, not paleomagnetic pole coordinates.
    c_slat = pick_col(
        df,
        ["S_LAT", "site_lat", "Site_lat", "SLAT", "lat", "sampling_lat"],
        required=True,
    )
    c_slon = pick_col(
        df,
        ["S_LONG", "site_lon", "Site_lon", "SLONG", "lon", "lng", "sampling_lon"],
        required=True,
    )

    c_plat = pick_col(df, ["P_LAT", "Plat", "pole_lat", "paleopole_lat"])
    c_plon = pick_col(df, ["P_LONG", "Plon", "pole_lon", "paleopole_lon"])
    c_a95 = pick_col(df, ["A95", "a95", "alpha95"])
    c_ref = pick_col(df, ["Reference", "reference", "Authors", "authors"])
    c_pid = pick_col(df, ["pole_id", "id"])
    c_code = pick_col(df, ["Code"])

    for c in [c_age, c_slat, c_slon, c_plat, c_plon, c_a95]:
        if c:
            df[c] = pd.to_numeric(df[c], errors="coerce")

    df = df.dropna(subset=[c_slat, c_slon]).copy()

    if df.empty:
        raise ValueError("No valid site coordinates found in Baltica_poles.csv")

    valid = df[c_slat].between(-85, 85) & df[c_slon].between(-180, 360)
    if not valid.all():
        raise ValueError("Invalid sampling coordinates. Check S_LAT and S_LONG in the source data.")
    map_image, map_bounds, geological_legend = geological_background(GEOLOGICAL_SVG)

    m = folium.Map(
        location=[df[c_slat].median(), df[c_slon].median()],
        zoom_start=4,
        tiles=None,
        min_zoom=2,
        max_zoom=10,
        zoom_snap=0.1,
        zoom_delta=0.5,
        # The supplied SVG already contains its own printed scale.
        control_scale=False,
        # Hide the on-map Leaflet label/flag; leave the library itself intact.
        attribution_control=False,
        prefer_canvas=True,
    )

    folium.raster_layers.ImageOverlay(
        image=map_image,
        bounds=map_bounds,
        name="Geological map",
        overlay=False,
        control=True,
        opacity=1.0,
        interactive=False,
        pixelated=False,
        zindex=1,
        alt="Geological map of Baltica and its cratonic components",
    ).add_to(m)

    cmap = None
    if df[c_age].notna().any():
        cmap = linear.viridis.scale(float(df[c_age].min()), float(df[c_age].max()))
        cmap.caption = "Nominal age (Ma)"
        cmap.width = 350
        cmap.max_labels = 5
        cmap.add_to(m)

    layer = folium.FeatureGroup(name="Paleomagnetic poles", show=True)

    for _, row in df.iterrows():
        color = (
            cmap(float(row[c_age]))
            if cmap is not None and pd.notna(row[c_age])
            else "#666666"
        )

        unit = row[c_unit] if c_unit else row[c_pid] if c_pid else "Pole"
        pole_id = str(row[c_pid]).strip() if c_pid else ""

        link = assessment_link(
            code=row[c_code] if c_code else None,
            pole_id=pole_id,
            unit=str(unit),
            age=str(row[c_age]) if pd.notna(row[c_age]) else "",
        )

        link_html = (
            f'<p><a href="{link}" target="_blank">Open pole assessment page</a></p>'
            if link
            else ""
        )

        popup = f"""
        <div style="font-size:13px;line-height:1.35;min-width:260px;">
          <h4 style="margin:0 0 6px 0;">{safe(unit)}</h4>
          {f'<b>Code:</b> {safe(row[c_code])}<br>' if c_code else ''}
          <b>Age:</b> {num(row[c_age], 0)} Ma<br>
          <b>Grade:</b> {safe(row[c_grade])}<br>
          <b>Sampling locality:</b> {num(row[c_slat], 3)}°N, {num(row[c_slon], 3)}°E<br>
          <b>Pole:</b> Plat {num(row[c_plat], 2) if c_plat else "—"}°,
          Plon {num(row[c_plon], 2) if c_plon else "—"}°E<br>
          <b>A95:</b> {num(row[c_a95], 1) if c_a95 else "—"}°<br>
          <b>Reference:</b> {safe(row[c_ref]) if c_ref else "—"}
          {link_html}
        </div>
        """

        folium.Marker(
            location=[float(row[c_slat]), float(row[c_slon])],
            icon=folium.DivIcon(
                html=marker_html(color, row[c_grade]),
                icon_size=(18, 18),
                icon_anchor=(9, 9),
            ),
            popup=folium.Popup(popup, max_width=380),
            tooltip=safe(unit),
        ).add_to(layer)

    layer.add_to(m)
    MapLegend().add_to(m)
    folium.LayerControl(collapsed=False).add_to(m)
    # Show the whole map (not just the cluster of sampling points) on opening.
    # Include any future sites outside the fixed geological-map coverage.
    visible_bounds = [
        [min(map_bounds[0][0], float(df[c_slat].min())),
         min(map_bounds[0][1], float(df[c_slon].min()))],
        [max(map_bounds[1][0], float(df[c_slat].max())),
         max(map_bounds[1][1], float(df[c_slon].max()))],
    ]
    m.fit_bounds(visible_bounds, padding=(20, 20))

    m.get_root().html.add_child(
        folium.Element(
            """
    <style>
    .folium-map {
        width: 100% !important;
        height: 100% !important;
    }
    .leaflet-container {
        width: 100% !important;
        height: 100% !important;
        background: white;
    }
    .leaflet-control-layers {
        margin-top: 70px !important;
    }
    .map-legend {
        pointer-events: auto;
    }
    @media (max-width: 600px) {
        .map-legend { display: none; }
        .legend { max-width: 92vw; }
    }
    </style>
    """
        )
    )

    # Keep Folium's complete HTML document inside an iframe, not nested in <main>.
    map_html = html.escape(m.get_root().render(), quote=True)

    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Interactive pole map — Baltica Precambrian Poles</title>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>
    body {{
      margin:0;
      font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
      background:#f4f6fb;
      color:#07152f;
    }}
    .layout {{
      display:grid;
      grid-template-columns:290px minmax(0,1fr);
      min-height:100vh;
    }}
    nav {{
      background:white;
      border-right:1px solid #d8e0ee;
      padding:28px 24px;
      position:sticky;
      top:0;
      height:100vh;
      box-sizing:border-box;
      overflow-y:auto;
    }}
    nav h1 {{
      font-size:24px;
      line-height:1.05;
      color:#0c3c90;
      margin:0 0 8px 0;
      text-transform:uppercase;
      letter-spacing:.02em;
    }}
    nav .subtitle {{
      font-weight:700;
      font-size:14px;
      margin-bottom:34px;
    }}
    nav a {{
      display:block;
      color:#06152f;
      text-decoration:none;
      font-weight:650;
      padding:10px 12px;
      border-radius:10px;
      margin:3px 0;
    }}
    nav a.active {{
      color:#1455d9;
      background:#dce9ff;
    }}
    main {{
      min-width:0;
      padding:48px 56px 70px;
      max-width:1250px;
    }}
    h2 {{
      font-size:42px;
      margin:0 0 24px 0;
      letter-spacing:-0.03em;
    }}
    .card {{
      background:white;
      border-radius:22px;
      padding:28px;
      box-shadow:0 14px 38px rgba(15,23,42,.08);
      margin-bottom:28px;
    }}
    .intro {{
      font-size:18px;
      line-height:1.65;
      max-width:1000px;
      margin-bottom:24px;
    }}
    .map-frame {{ width:100%; height:820px; border:0; display:block; }}
    .geological-legend {{ display:block; width:100%; height:auto; max-width:950px; margin:18px auto 0; }}
    .key {{ font-size:14px; color:#40516c; line-height:1.6; }}
    @media (max-width:850px) {{
      .layout {{ display:block; }}
      nav {{ position:relative; height:auto; border-right:0; border-bottom:1px solid #d8e0ee; }}
      main {{ padding:28px 18px; }}
      .card {{ padding:12px; }}
      h2 {{ font-size:32px; }}
      .map-frame {{ height:700px; }}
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
nav .assessment-list a {{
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
  <nav>
    <h1>Baltica<br>Precambrian Poles</h1>
    <div class="subtitle">Working database prototype</div>
    <a href="../index.html">Home / overview</a>
    <a class="active" href="interactive_pole_map.html">Interactive pole map</a>
    <a href="pole_compilation.html">Pole compilation</a>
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
    <h2>Interactive pole map</h2>
    <p class="intro">
      Interactive map of the Baltica Precambrian pole compilation. Markers show
      present-day sampling localities from the master pole table. Marker colour
      indicates nominal age, and marker shape indicates reliability grade:
      diamond = A-grade, square = B-grade, circle = C+-grade. Click a marker
      to view pole information and links to available pole-assessment pages.
      The geological background is supplied by the Baltica project; it does not
      use an external map-tile service.
    </p>
    <section class="card">
      <iframe class="map-frame" title="Interactive geological map and sampling localities" srcdoc="{map_html}"></iframe>
      <img class="geological-legend" src="{geological_legend}" alt="Geological legend from the supplied Baltica map">
      <p class="key"><a href="../maps/Webpage_Map.svg" target="_blank" rel="noopener">Open original geological map</a></p>
    </section>
  </main>
</div>
</body>
</html>"""

    OUTPUT_HTML.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_HTML.write_text(page, encoding="utf-8")

    print(f"Wrote {OUTPUT_HTML}")
    print(f"Displayed {len(df)} sampling localities over {GEOLOGICAL_SVG.name}.")


if __name__ == "__main__":
    main()
