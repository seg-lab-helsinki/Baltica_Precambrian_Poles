from pathlib import Path
from html.parser import HTMLParser
import html
import re
import sys

import pandas as pd


REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data"
ASSESS = REPO / "pole_assessments"

WORKBOOK = DATA / "site_level_data_site_comments_added.xlsx"
MATCH = DATA / "pole_sheet_match.csv"

# Display switches only: no source data or assessment content is deleted.
# Change either setting to True and rebuild to show that section again.
SHOW_SITE_LEVEL_LINK_STATUS = False
SHOW_SCIENTIFIC_ASSESSMENT_SCAFFOLD = False

OPTIONAL_SECTION_HEADINGS = {
    "site-level link status": "link-status",
    "scientific assessment scaffold": "assessment-scaffold",
}
OPTIONAL_SECTION_ATTRIBUTE = "data-baltica-optional-section"
OPTIONAL_STYLE_ID = "baltica-optional-section-visibility"


class OptionalSectionFinder(HTMLParser):
    """Locate the two cards without rewriting their contents or guessing IDs."""

    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.line_offsets = [0]
        for line in source.splitlines(keepends=True):
            self.line_offsets.append(self.line_offsets[-1] + len(line))
        self.stack = []
        self.heading = None
        self.targets = {}
        self.protected_containers = set()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        line, column = self.getpos()
        entry = {
            "tag": tag,
            "attrs": attributes,
            "start": self.line_offsets[line - 1] + column,
            "raw": self.get_starttag_text(),
            "card": tag in {"section", "article"} or "card" in attributes.get("class", "").split(),
        }
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            parent = next((item for item in reversed(self.stack) if item["card"]), None)
            self.heading = {"tag": tag, "parent": parent, "text": []}
        if tag not in self.VOID_TAGS:
            self.stack.append(entry)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID_TAGS:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.heading is not None:
            self.heading["text"].append(data)

    def handle_endtag(self, tag):
        if self.heading is not None and tag == self.heading["tag"]:
            title = " ".join("".join(self.heading["text"]).split()).casefold()
            key = OPTIONAL_SECTION_HEADINGS.get(title)
            parent = self.heading["parent"]
            if parent is not None and title in {
                "site-level data", "site-level direction scatter",
                "site-level vgps and mean pole", "paleosecular variation",
            }:
                self.protected_containers.add(parent["start"])
            if key and parent is not None:
                previous = parent["attrs"].get(OPTIONAL_SECTION_ATTRIBUTE)
                if previous is not None and previous != key:
                    raise ValueError("Two optional sections share a container; refusing to hide unrelated content.")
                if parent["start"] in self.targets and self.targets[parent["start"]][1] != key:
                    raise ValueError("Optional sections need separate containers.")
                self.targets[parent["start"]] = (parent, key)
            self.heading = None
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]["tag"] == tag:
                del self.stack[index:]
                break


def apply_optional_section_visibility(page_text):
    """Hide/show only the two named cards; retain every byte of their content.

    Existing assessment HTML contains these cards; this script does not create
    them. Mark their actual containers, then apply one reversible CSS rule per
    switch. The real site table, figures, navigation and workbook are unchanged.
    """
    finder = OptionalSectionFinder(page_text)
    finder.feed(page_text)
    finder.close()
    if finder.protected_containers.intersection(finder.targets):
        raise ValueError("An optional card shares a container with site data/figures; refusing to hide them.")
    for start, (entry, key) in sorted(finder.targets.items(), reverse=True):
        if OPTIONAL_SECTION_ATTRIBUTE not in entry["attrs"]:
            raw = entry["raw"]
            replacement = raw[:-1] + f' {OPTIONAL_SECTION_ATTRIBUTE}="{key}">'
            page_text = page_text[:start] + replacement + page_text[start + len(raw):]

    style_pattern = re.compile(
        rf'<style\b[^>]*\bid=["\']{re.escape(OPTIONAL_STYLE_ID)}["\'][^>]*>.*?</style>',
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not finder.targets and not style_pattern.search(page_text):
        return page_text
    rules = []
    for key, show in (
        ("link-status", SHOW_SITE_LEVEL_LINK_STATUS),
        ("assessment-scaffold", SHOW_SCIENTIFIC_ASSESSMENT_SCAFFOLD),
    ):
        if not show:
            rules.append(f'[{OPTIONAL_SECTION_ATTRIBUTE}="{key}"] {{ display: none !important; }}')
    style = f'<style id="{OPTIONAL_STYLE_ID}">\n' + "\n".join(rules) + "\n</style>"
    if style_pattern.search(page_text):
        return style_pattern.sub(lambda match: style, page_text, count=1)
    closing_head = re.search(r'</head\s*>', page_text, flags=re.IGNORECASE)
    if closing_head:
        index = closing_head.start()
        return page_text[:index] + style + "\n" + page_text[index:]
    # Support legacy fragments as well as complete HTML documents.
    return style + "\n" + page_text

PREFERRED_COLUMNS = [
    "site",
    "dir_dec",
    "dir_inc",
    "dir_k",
    "dir_alpha95",
    "dir_n_samples",
    "vgp_lat",
    "vgp_lon",
    "authors",
    "comment",
]


def norm(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s).strip().lower()).strip("_")


def read_match_table(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"Missing {path}")
    for sep in [",", ";", "\t"]:
        try:
            df = pd.read_csv(path, sep=sep, encoding="utf-8-sig")
            if len(df.columns) >= 2:
                return df
        except Exception:
            pass
    return pd.read_csv(path, encoding="utf-8-sig")


def pick_col(df, candidates):
    cols = {norm(c): c for c in df.columns}
    for c in candidates:
        key = norm(c)
        if key in cols:
            return cols[key]
    return None


def find_matching_html(pole_id, unit, html_files):
    targets = [norm(pole_id), norm(unit)]
    targets = [t for t in targets if t and t != "nan"]

    for t in targets:
        for f in html_files:
            if t and t in norm(f.stem):
                return f

    for f in html_files:
        try:
            txt = f.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        low = norm(txt)
        for t in targets:
            if t and t in low:
                return f

    return None


def clean_dataframe_for_html(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    df = df.dropna(how="all")
    df = df.dropna(axis=1, how="all")

    keep = []
    for c in df.columns:
        cs = str(c).strip()
        if not cs:
            continue
        if cs.lower().startswith("unnamed"):
            continue
        keep.append(c)
    df = df[keep]

    rename = {}
    for c in df.columns:
        cn = norm(c)
        if cn in ["dec_ti", "dec", "d", "dir_dec_deg"]:
            rename[c] = "dir_dec"
        elif cn in ["inc_ti", "inc", "i", "dir_inc_deg"]:
            rename[c] = "dir_inc"
        elif cn in ["n", "dir_n", "n_samples"]:
            rename[c] = "dir_n_samples"
        elif cn in ["k"]:
            rename[c] = "dir_k"
        elif cn in ["a95", "alpha95", "dir_a95"]:
            rename[c] = "dir_alpha95"
        elif cn in ["vgp_long", "vgp_lon", "p_long", "plon"]:
            rename[c] = "vgp_lon"
        elif cn in ["vgp_lat", "p_lat", "plat"]:
            rename[c] = "vgp_lat"
        elif cn in ["authors", "author", "reference", "source"]:
            rename[c] = "authors"
        elif cn in ["comment", "comments", "notes"]:
            rename[c] = "comment"
        elif cn in ["site", "site_name", "locality"]:
            rename[c] = "site"

    df = df.rename(columns=rename)
    df = df.loc[:, ~df.columns.duplicated()]
    cols = [c for c in PREFERRED_COLUMNS if c in df.columns]
    cols += [c for c in df.columns if c not in cols]
    return df[cols]


def fmt_value(v):
    if pd.isna(v):
        return ""
    if isinstance(v, float):
        if abs(v - round(v)) < 1e-10:
            return str(int(round(v)))
        return f"{v:.6g}"
    return str(v)


def dataframe_to_html_table(df: pd.DataFrame) -> str:
    if df.empty:
        return '<p><em>No site-level rows currently available for this matched sheet.</em></p>'

    display_names = {
        "site": "Site",
        "dir_dec": "Dec (\u00B0)",
        "dir_inc": "Inc (\u00B0)",
        "dir_k": "k",
        "dir_alpha95": "\u03B195 (\u00B0)",
        "dir_n_samples": "N",
        "vgp_lat": "VGP lat (\u00B0)",
        "vgp_lon": "VGP lon (\u00B0)",
        "authors": "Reference",
        "comment": "Comment",
    }

    parts = ['<div class="table-wrap">', '<table>', '<thead><tr>']
    for c in df.columns:
        label = display_names.get(c, str(c))
        parts.append(f"<th>{html.escape(label)}</th>")
    parts.append('</tr></thead>')
    parts.append('<tbody>')
    for _, row in df.iterrows():
        parts.append('<tr>')
        for c in df.columns:
            parts.append(f"<td>{html.escape(fmt_value(row[c]))}</td>")
        parts.append('</tr>')
    parts.append('</tbody>')
    parts.append('</table>')
    parts.append('</div>')
    return "\n".join(parts)

def build_site_level_card(sheet_name, df):
    table = dataframe_to_html_table(df)
    return f'''<section class="card" id="site-level-data">
  <h2>Site-level data</h2>
  {table}
  <p class="small-note">
    Source workbook: <code>data/site_level_data_site_comments_added.xlsx</code>;
    sheet: <strong>{html.escape(sheet_name)}</strong>.
    This table is regenerated automatically from the workbook.
  </p>
</section>'''


def build_site_level_figure_cards(sheet_name):
    slug = norm(sheet_name)
    direction_rel = f"../figures/site_level_examples/{slug}/direction_stereonet.png"
    vgp_globe_rel = f"../figures/site_level_examples/{slug}/vgp_globe.png"
    deenen_rel = f"../figures/site_level_examples/{slug}/deenen_psv.png"
    return f'''
<section class="card" id="site-level-direction-scatter">
  <h2>Site-level direction scatter</h2>
  <p>
    Tilt-corrected site directions for <strong>{html.escape(sheet_name)}</strong>.
    Filled and open symbols distinguish positive and negative inclinations.
    This plot shows the scatter of individual site directions behind the mean pole.
  </p>
  <figure>
    <img src="{direction_rel}"
         alt="{html.escape(sheet_name)} site direction stereonet"
         style="width:100%; max-width:850px; border-radius:12px;">
    <figcaption>
      Site-level direction scatter for {html.escape(sheet_name)}.
      No polarity unification is applied in this diagnostic plot.
    </figcaption>
  </figure>
</section>

<section class="card" id="site-level-vgp-globe">
  <h2>Site-level VGPs and mean pole</h2>
  <p>
    Site-level VGPs are plotted on an orthographic globe together with the Fisher mean
    pole and its circular A95 confidence region. This is the Laurentia-style view needed
    to inspect the spatial scatter of the site poles.
  </p>
  <figure>
    <img src="{vgp_globe_rel}"
         alt="{html.escape(sheet_name)} VGP globe"
         style="width:100%; max-width:850px; border-radius:12px;">
    <figcaption>
      Site-level VGPs, mean pole, and A95 confidence circle for {html.escape(sheet_name)}.
    </figcaption>
  </figure>
</section>

<section class="card" id="site-level-psv-deenen">
  <h2>Paleosecular variation</h2>
  <p>
    The Deenen et al. (2011) diagnostic compares the pole A95 with the expected range
    for the number of site-level VGPs. This provides a first-order PSV-style check.
  </p>
  <figure>
    <img src="{deenen_rel}"
         alt="{html.escape(sheet_name)} Deenen PSV diagnostic"
         style="width:100%; max-width:850px; border-radius:12px;">
    <figcaption>
      Deenen-style A95 versus number-of-sites diagnostic for {html.escape(sheet_name)}.
    </figcaption>
  </figure>
</section>'''


def replace_section_by_id(page_text, section_id, replacement):
    pattern = re.compile(
        rf'<section[^>]*id=["\']{re.escape(section_id)}["\'][^>]*>.*?</section>',
        flags=re.IGNORECASE | re.DOTALL,
    )
    if pattern.search(page_text):
        return pattern.sub(replacement, page_text, count=1)
    return page_text


def replace_site_level_content(page_text, new_card, figure_cards):
    old = page_text
    page_text = replace_section_by_id(page_text, "site-level-data", new_card)

    if page_text == old:
        h2 = re.search(r'<h2>\s*Site-level data\s*</h2>', page_text, flags=re.IGNORECASE)
        if h2:
            start = page_text.rfind("<section", 0, h2.start())
            if start == -1:
                start = h2.start()
            end = page_text.find("</section>", h2.end())
            if end != -1:
                end += len("</section>")
                page_text = page_text[:start] + new_card + page_text[end:]
        else:
            pos = page_text.lower().rfind("</main>")
            if pos != -1:
                page_text = page_text[:pos] + "\n" + new_card + "\n" + page_text[pos:]

    for sid in [
        "site-level-direction-scatter",
        "site-level-vgp-distribution",
        "site-level-vgp-globe",
        "site-level-psv-deenen",
    ]:
        page_text = replace_section_by_id(page_text, sid, "")

    site_match = re.search(
        r'<section[^>]*id=["\']site-level-data["\'][^>]*>.*?</section>',
        page_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if site_match:
        end = site_match.end()
        page_text = page_text[:end] + "\n" + figure_cards + "\n" + page_text[end:]
    else:
        pos = page_text.lower().rfind("</main>")
        if pos != -1:
            page_text = page_text[:pos] + "\n" + figure_cards + "\n" + page_text[pos:]

    return page_text


def main():
    if not WORKBOOK.exists():
        print(f"Missing workbook: {WORKBOOK}")
        sys.exit(1)
    if not ASSESS.exists():
        print(f"Missing pole_assessments folder: {ASSESS}")
        sys.exit(1)

    match = read_match_table(MATCH)
    match.columns = [str(c).strip() for c in match.columns]

    pole_col = pick_col(match, ["pole_id", "Pole ID", "id"])
    unit_col = pick_col(match, ["unit", "rockname", "ROCKNAME", "name"])
    sheet_col = pick_col(match, ["sheet_name", "sheet", "excel_sheet", "matched_sheet"])
    if sheet_col is None:
        raise KeyError("pole_sheet_match.csv must contain sheet_name or matched_sheet column.")

    xl = pd.ExcelFile(WORKBOOK)
    sheet_lookup = {norm(s): s for s in xl.sheet_names}
    html_files = list(ASSESS.glob("*.html"))

    updated = 0
    skipped = 0

    for _, row in match.iterrows():
        sheet_requested = row.get(sheet_col, "")
        if pd.isna(sheet_requested) or str(sheet_requested).strip() == "":
            skipped += 1
            continue

        sheet_key = norm(sheet_requested)
        if sheet_key not in sheet_lookup:
            print(f"Sheet not found in workbook, skipping: {sheet_requested}")
            skipped += 1
            continue

        sheet_name = sheet_lookup[sheet_key]
        pole_id = row.get(pole_col, "") if pole_col else ""
        unit = row.get(unit_col, "") if unit_col else sheet_name
        page = find_matching_html(pole_id, unit, html_files)

        if page is None:
            print(f"No matching HTML page found for sheet: {sheet_name} / pole_id: {pole_id}")
            skipped += 1
            continue

        df = pd.read_excel(WORKBOOK, sheet_name=sheet_name)
        df = clean_dataframe_for_html(df)
        new_card = build_site_level_card(sheet_name, df)
        fig_cards = build_site_level_figure_cards(sheet_name)

        old = page.read_text(encoding="utf-8", errors="ignore")
        new = replace_site_level_content(old, new_card, fig_cards)
        if new != old:
            page.write_text(new, encoding="utf-8")
            print(f"Updated page: {page.name} from sheet {sheet_name}")
            updated += 1
        else:
            print(f"No change: {page.name}")

    # Apply visibility to ALL existing pages, including unmatched/empty sheets.
    # Nothing inside the optional cards is removed, even on repeated rebuilds.
    visibility_updates = 0
    for page in html_files:
        old = page.read_text(encoding="utf-8", errors="ignore")
        new = apply_optional_section_visibility(old)
        if new != old:
            page.write_text(new, encoding="utf-8")
            visibility_updates += 1
    print(f"Done. Updated {updated} pages; skipped {skipped} rows.")
    print(f"Optional-section visibility updated on {visibility_updates} pages.")
    print(f"Show link status: {SHOW_SITE_LEVEL_LINK_STATUS}; show assessment scaffold: {SHOW_SCIENTIFIC_ASSESSMENT_SCAFFOLD}.")


if __name__ == "__main__":
    main()
