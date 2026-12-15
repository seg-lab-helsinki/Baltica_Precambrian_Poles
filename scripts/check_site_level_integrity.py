#!/usr/bin/env python3
"""Check explicit links, workbook tables, plots, and display-only antipodes.

Run AFTER the plot, assessment, compilation and interactive-map builders.
Scientific differences are reported, not repaired by changing source data.
"""
import html
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

import rebuild_pole_assessment_pages as pages
from make_site_level_example_plots import prepare_vgps, pick_col, fisher_mean_pole, a95_circle
from site_level_common import REPO, load_bindings, resolve_sheet, figure_slug


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def main():
    bindings = load_bindings()
    audit_path = REPO / "figures/site_level_examples/site_level_audit.json"
    audit = {row["code"]: row for row in json.loads(audit_path.read_text())}
    require(set(audit) == set(bindings), "Plot audit does not cover current master codes")
    compilation = (REPO / "pages/pole_compilation.html").read_text()
    map_text = (REPO / "pages/interactive_pole_map.html").read_text()
    warnings = []
    plot_groups = 0
    aliases = 0
    with pd.ExcelFile(pages.WORKBOOK) as workbook:
        for code, binding in bindings.items():
            sheet = resolve_sheet(binding["sheet"], workbook.sheet_names)
            df = pages.clean_dataframe_for_html(pd.read_excel(workbook, sheet_name=sheet)) if sheet else pd.DataFrame()
            path = pages.ASSESS / binding["page"]
            text = path.read_text(encoding="utf-8")
            require(len(re.findall(r'id=[\"\']site-level-data[\"\']', text)) == 1,
                    f"{code}: missing or duplicate site-level section")
            expected = pages.build_site_level_card(sheet, df, binding)
            require(expected in text, f"{code}: published table does not match configured worksheet")
            require("../pole_assessments/" + binding["page"] in compilation,
                    f"{code}: compilation link is not canonical")
            require(binding["page"] in map_text, f"{code}: map link missing")
            require(f'<h1>{html.escape(binding["unit"])}</h1>' in text,
                    f"{code}: stale assessment identity")
            figures = pages.build_site_level_figure_cards(sheet) if sheet and not df.empty else ""
            regenerated = pages.sync_current_pole_information(
                pages.replace_site_level_content(text, expected, figures), binding)
            require(regenerated == text, f"{code}: rebuild is not idempotent")
            for alias in binding.get("aliases", []):
                alias_text = (pages.ASSESS / alias).read_text()
                require('content="0; url=' + html.escape(binding["page"], quote=True) + '"' in alias_text,
                        f"{code}: legacy URL does not redirect to canonical page")
                require('id="legacy-assessment-source" hidden' in alias_text,
                        f"{code}: legacy HTML archive missing")
                require(pages.legacy_redirect(alias_text, binding) == alias_text,
                        f"{code}: repeated redirect rewrite changes archive")
                aliases += 1
            if df.empty:
                require('id="site-level-vgp-globe"' not in text,
                        f"{code}: stale plot displayed for absent/empty worksheet")
                warnings.append(f"{code}: {audit[code]['status']}")
                continue
            lat = pick_col(df, ["vgp_lat", "VGP_lat", "Plat", "P_LAT"])
            lon = pick_col(df, ["vgp_lon", "VGP_long", "VGP_lon", "Plon", "P_LONG"])
            display, calculated = prepare_vgps(df, lat, lon, binding)
            for key in ["raw_mean_lat", "raw_mean_lon", "display_mean_lat", "display_mean_lon", "calculated_a95", "difference_deg"]:
                require(np.isclose(calculated[key], audit[code][key], atol=1e-8),
                        f"{code}: stale audit field {key}")
            original = df[[lat, lon]].apply(pd.to_numeric, errors="coerce").dropna()
            mean_before = fisher_mean_pole(original[lon].values, original[lat].values)
            mean_after = fisher_mean_pole(display[lon].values, display[lat].values)
            require(np.isclose(mean_before["R"], mean_after["R"], atol=1e-10) and
                    np.isclose(mean_before["a95"], mean_after["a95"], atol=1e-8),
                    f"{code}: display transformation changed scatter")
            for section, image in [("site-level-direction-scatter", "direction_stereonet.png"),
                                   ("site-level-vgp-globe", "vgp_globe.png"),
                                   ("site-level-psv-deenen", "deenen_psv.png")]:
                require(f'id="{section}"' in text, f"{code}: missing figure card {section}")
                image_path = REPO / "figures/site_level_examples" / figure_slug(sheet) / image
                require(image_path.is_file() and image_path.read_bytes()[:8] == b'\x89PNG\r\n\x1a\n',
                        f"{code}: missing/invalid plot {image}")
            if calculated["difference_deg"] > 5:
                warnings.append(f"{code}: mean/Table 1 difference {calculated['difference_deg']:.2f} degrees ({calculated['coordinate_source']})")
            plot_groups += 1

    # Dateline regression: the projected A95 boundary must be a small, closed
    # disk about the view centre, not a polygon covering the outside of Earth.
    import cartopy.crs as ccrs
    group = audit["S4"]
    lons, lats = a95_circle(group["display_mean_lon"], group["display_mean_lat"], group["calculated_a95"])
    projection = ccrs.Orthographic(group["display_mean_lon"], group["display_mean_lat"])
    xy = projection.transform_points(ccrs.PlateCarree(), lons, lats)[:, :2]
    radii = np.linalg.norm(xy, axis=1)
    require(np.isfinite(xy).all() and np.ptp(radii) < 1 and np.max(np.linalg.norm(np.diff(xy, axis=0), axis=1)) < 100000,
            "Volyn A confidence circle has a projection discontinuity")
    print(f"PASS: {len(bindings)} poles; {plot_groups} plot groups; {aliases} legacy redirects; tables and links verified.")
    print("PASS: rebuild idempotence, antipodal scatter invariance, and Volyn A dateline-circle regression.")
    print("Scientific review / unavailable data (not modified):")
    for warning in warnings:
        print(" -", warning)


if __name__ == "__main__":
    main()
