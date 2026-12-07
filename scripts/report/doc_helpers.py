"""Helpers for the documents, presentations and data explorer.

The documents never compute the accounts: they read the tables that the pipeline publishes
in data/outputs/tables/ and the labels in data/outputs/labels/, and format them. Every number
quoted in the text is an inline expression that reads these tables, so the text follows the
data whenever the pipeline runs again.

Usage in a document (the first chunk):
    import sys; sys.path.insert(0, "scripts/report")
    from doc_helpers import *
    setup("en")

Aides pour les documents, les présentations et l'explorateur de données. Les documents ne
calculent rien : ils lisent les tableaux publiés par le pipeline et les mettent en forme.
Chaque nombre cité dans le texte est une expression en ligne qui lit ces tableaux.
"""

from __future__ import annotations

import os
from pathlib import Path

import matplotlib
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
import polars as pl

ROOT = Path(__file__).resolve().parents[2]
TABLES = ROOT / "data" / "outputs" / "tables"
LABELS = ROOT / "data" / "outputs" / "labels"
REPO = "https://github.com/renatovargas/tun-pefa-aea"
LANG = "en"

# ---------------------------------------------------------------------------
# Colours. Each entity keeps its colour in every chart and language (reference palette
# of the visualisation guidance, validated for colour-vision deficiency).
# Couleurs. Chaque entité garde sa couleur dans tous les graphiques et toutes les langues.
# ---------------------------------------------------------------------------

BLUE, ORANGE, AQUA, YELLOW, MAGENTA, GREEN, VIOLET, RED = (
    "#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")
GREY, INK, INK2, GRID = "#8c8c8c", "#191919", "#666666", "#e6e6e6"
IMF_BLUE = "#204B92"

PRODUCT_COLORS = {"Natural gas": BLUE, "Oil": ORANGE, "Electricity": YELLOW, "Biofuels": GREEN, "Heat": RED,
                  "End-use of energy products for non-energy purposes": VIOLET}
GAS_COLORS = {"CO2": BLUE, "CH4": ORANGE, "N2O": AQUA, "F-gases": VIOLET}
SECTION_COLORS = {"A": GREEN, "B": ORANGE, "C": BLUE, "D": YELLOW, "E": AQUA, "F": MAGENTA, "H": VIOLET,
                  "Other": RED, "HH": "#5c5c5c"}
SECTOR_COLORS = {"1": BLUE, "2": ORANGE, "3": GREEN, "5": AQUA, "RES": VIOLET}
SEQUENTIAL = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]


# ---------------------------------------------------------------------------
# Language, labels and numbers.
# Langue, libellés et nombres.
# ---------------------------------------------------------------------------

def setup(lang: str) -> None:
    """Choose the language of labels and numbers, and set the chart style."""
    global LANG
    LANG = lang
    fm.fontManager.addfont(str(ROOT / "assets" / "fonts" / "NotoNaskhArabic.ttf"))
    matplotlib.rcParams.update({
        "font.family": ["DejaVu Sans", "Noto Naskh Arabic"], "font.size": 9,
        "axes.edgecolor": GRID, "axes.labelcolor": INK2, "axes.titlesize": 10, "axes.titleweight": "bold",
        "axes.titlelocation": "right" if lang == "ar" else "left", "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "axes.axisbelow": True,
        "xtick.color": INK2, "ytick.color": INK2, "xtick.major.size": 0, "ytick.major.size": 0,
        "legend.frameon": False, "figure.dpi": 150, "savefig.bbox": "tight", "figure.figsize": (7, 3.6),
    })
    os.environ.setdefault("BROWSER_PATH", "/usr/bin/chromium")
    import plotly.io as pio
    pio.renderers.default = "notebook_connected" if output_format() in ("html", "revealjs") else "png"
    pio.defaults.default_scale = 2


def output_format() -> str:
    """Target format of the Quarto render under way ("html", "typst", "revealjs"...); "html" outside Quarto."""
    import json
    info = os.environ.get("QUARTO_EXECUTE_INFO")
    if not info or not Path(info).exists():
        return "html"
    return json.load(open(info))["format"]["identifier"].get("base-format", "html")


def read(name: str) -> pl.DataFrame:
    """A table published by scripts/report/30_publish_tables.py."""
    return pl.read_parquet(TABLES / f"{name}.parquet")


_label_cache: dict[tuple[str, str], dict[str, str]] = {}


def lab(dimension: str, lang: str | None = None) -> dict[str, str]:
    """Labels of a dimension (activities, pefa_rows, gases, crt_categories, imf_sections, terms...)."""
    lang = lang or LANG
    if (dimension, lang) not in _label_cache:
        table = pl.read_csv(LABELS / f"{dimension}.csv", infer_schema_length=0)
        _label_cache[(dimension, lang)] = dict(zip(table["code"], table[lang]))
    return _label_cache[(dimension, lang)]


def L(dimension: str, code: str) -> str:
    """One label; the code itself when no label exists."""
    return lab(dimension).get(code, code)


def activity(code: str) -> str:
    """Label of an activity, ISIC section or Sankey node."""
    for dimension in ("activities", "imf_sections"):
        if code in lab(dimension):
            return lab(dimension)[code]
    return lab("terms").get(f"node_{code}", code)


def num(x: float, digits: int = 0) -> str:
    """A number formatted for the language of the document (French: 1 234,5; English and Arabic: 1,234.5)."""
    if x is None:
        return "–"
    text = f"{x:,.{digits}f}"
    if LANG == "fr":
        text = text.replace(",", " ").replace(".", ",")
    return text


def pct(x: float, digits: int = 0) -> str:
    return num(100 * x, digits) + (" %" if LANG == "fr" else "%")


def pj(tj: float, digits: int = 0) -> str:
    """Terajoules shown as petajoules."""
    return num(tj / 1000, digits)


def mt(kt: float, digits: int = 1) -> str:
    """Kilotonnes shown as megatonnes."""
    return num(kt / 1000, digits)


def script_link(path: str) -> str:
    """Markdown link to a script on GitHub."""
    return f"[`{Path(path).name}`]({REPO}/blob/main/scripts/{path})"


# ---------------------------------------------------------------------------
# Tables. great_tables renders to HTML and, through Quarto, to Typst for the PDF.
# Tableaux. great_tables produit le HTML et, par Quarto, le Typst du PDF.
# ---------------------------------------------------------------------------

def gt(df: pl.DataFrame, decimals: int | dict[str, int] = 0, title: str | None = None, source: str | None = None,
       stub: str | None = None, groupname: str | None = None):
    """A table with the house style: light header rule, numbers formatted for the language."""
    from great_tables import GT, loc, style

    sep, dec = (" ", ",") if LANG == "fr" else (",", ".")
    if LANG == "ar":
        # Codes such as 1.A.2.g.viii keep their order in right-to-left cells (see assets/ltr-codes.lua).
        codes = r"\b[0-9][0-9A-Za-z_.\-]*[A-Za-z][0-9A-Za-z_.\-]*"
        df = df.with_columns(pl.col(c).str.replace_all(codes, "\u200e${0}\u200e")
                             for c, t in df.schema.items() if t == pl.String)
    table = GT(df, rowname_col=stub, groupname_col=groupname)
    numeric = [c for c, t in df.schema.items() if t.is_numeric() and c not in (stub, groupname)]
    if isinstance(decimals, int):
        decimals = {c: decimals for c in numeric}
    for column, d in decimals.items():
        if column in numeric:
            table = table.fmt_number(columns=column, decimals=d, sep_mark=sep, dec_mark=dec)
    if title:
        table = table.tab_header(title=title)
    if source:
        table = table.tab_source_note(source)
    size = "18px" if output_format() == "revealjs" else "11px"
    table = (table.tab_options(table_font_size=size, heading_title_font_size="13px", column_labels_font_weight="bold",
                               table_border_top_color=IMF_BLUE, column_labels_border_bottom_color=IMF_BLUE,
                               table_body_hlines_color=GRID, row_group_font_weight="bold", data_row_padding="3px")
             .sub_missing(missing_text="–")
             .tab_style(style=style.text(color=INK2), locations=loc.column_labels()))
    return table


# ---------------------------------------------------------------------------
# Charts.
# Graphiques.
# ---------------------------------------------------------------------------

def bar_labels(ax, bars, fmt=lambda v: num(v), inside: bool = False) -> None:
    """Direct labels at the end of horizontal bars."""
    for b in bars:
        w = b.get_width()
        ax.annotate(fmt(w), (w, b.get_y() + b.get_height() / 2), xytext=(3, 0), textcoords="offset points",
                    va="center", ha="left", fontsize=7.5, color=INK2)


def mirror(ax) -> None:
    """Right-to-left layout for Arabic charts: category labels on the right."""
    if LANG == "ar":
        ax.yaxis.tick_right()
        ax.yaxis.set_label_position("right")
        ax.spines["left"].set_visible(False)
        # Leave room for the value labels, which would otherwise touch the category labels.
        # Laisser de la place aux étiquettes de valeur, qui toucheraient sinon les libellés.
        low, high = ax.get_xlim()
        ax.set_xlim(low, high + 0.12 * (high - low))


def sankey(nodes: list[str], colors: list[str], links: list[tuple[int, int, float, str]], height: int = 420, unit: str = "PJ"):
    """A plotly Sankey diagram: interactive on the website, an image in the PDF."""
    import plotly.graph_objects as go

    fig = go.Figure(go.Sankey(
        arrangement="snap",
        node=dict(label=nodes, color=colors, pad=14, thickness=14, line=dict(width=0)),
        link=dict(source=[s for s, _, _, _ in links], target=[t for _, t, _, _ in links], value=[v for _, _, v, _ in links],
                  color=[c for _, _, _, c in links], hovertemplate="%{source.label} → %{target.label}: %{value:,.1f} " + unit + "<extra></extra>"),
    ))
    # Full text width on the website; a fixed width for the static image of the PDF.
    # Toute la largeur du texte sur le site ; une largeur fixe pour l'image du PDF.
    width = None if output_format() in ("html", "revealjs") else 820
    fig.update_layout(height=height, width=width, autosize=width is None, margin=dict(l=10, r=10, t=10, b=10),
                      font=dict(family="DejaVu Sans, Noto Naskh Arabic, sans-serif", size=11, color=INK))
    return fig


def fade(hex_color: str, alpha: float = 0.45) -> str:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha})"


def lookup(name: str) -> pl.DataFrame:
    """A hand-edited lookup of data/lookups/ (mappings with their rationale)."""
    return pl.read_csv(ROOT / "data" / "lookups" / f"{name}.csv", infer_schema_length=0)


def check(script: str, name: str) -> dict:
    """One row of the checks table as a dictionary."""
    return read("checks").filter(pl.col("script") == script, pl.col("check") == name).row(0, named=True)


def excel(rows: list[list], formula: str, hit: tuple[int, int] | None = None, cell: str = "", total: list | None = None):
    """A spreadsheet mock-up for slides: column letters, row numbers, a formula bar.

    rows: the first row holds the headers; other cells are text or numbers already formatted.
    hit: (row, column) of the highlighted cell, counted from 0 in rows; cell: its address (D5).
    Une maquette de tableur pour les diapositives : lettres de colonnes, numéros de lignes et
    barre de formule ; la cellule mise en évidence est celle dont la formule est affichée.
    """
    from html import escape
    from IPython.display import HTML

    width = len(rows[0])
    letters = "".join(f"<th>{chr(65 + j)}</th>" for j in range(width))
    body = []
    for i, row in enumerate(rows + ([total] if total else [])):
        cells = []
        for j, value in enumerate(row):
            classes = []
            if i == 0:
                classes.append("hd")
            elif isinstance(value, str) and not any(ch.isdigit() for ch in value[:1]) and j == 0:
                classes.append("text")
            if hit == (i, j):
                classes.append("hit")
            cells.append(f'<td class="{" ".join(classes)}">{escape(str(value))}</td>')
        kind = ' class="total"' if total and i == len(rows) else ""
        body.append(f"<tr{kind}><th>{i + 1}</th>{''.join(cells)}</tr>")
    bar = f'<div class="fx"><b>{escape(cell)}</b>fx&nbsp;&nbsp;{escape(formula)}</div>'
    return HTML(f'<div class="excel">{bar}<table><tr><th></th>{letters}</tr>{"".join(body)}</table></div>')


# ---------------------------------------------------------------------------
# Step-by-step workbooks: links, formulas and values read from the published files.
# Classeurs pas à pas : liens, formules et valeurs lus dans les fichiers publiés.
# ---------------------------------------------------------------------------

WORKBOOK_YEAR = 2022
_workbook_cache: dict[tuple[str, str], tuple] = {}
# French names of the Excel functions used in the workbooks; Arabic Excel keeps the English names.
# Noms français des fonctions Excel utilisées dans les classeurs ; Excel en arabe garde les noms anglais.
FUNCTIONS_FR = {"SUMIFS": "SOMME.SI.ENS", "SUMIF": "SOMME.SI", "SUMPRODUCT": "SOMMEPROD", "SUM": "SOMME", "IFERROR": "SIERREUR",
                "IF": "SI", "VLOOKUP": "RECHERCHEV", "COUNTIF": "NB.SI", "NUMBERVALUE": "VALEURNOMBRE", "FALSE": "FAUX"}


def workbook_file(account: str, lang: str | None = None) -> str:
    """File name of a step-by-step workbook ("pefa" or "aea")."""
    lang = lang or LANG
    return f"{account}-{WORKBOOK_YEAR}-step-by-step-{lang}.xlsx"


def workbook_url(account: str, lang: str | None = None) -> str:
    """Download link of a step-by-step workbook in the repository (raw file on GitHub)."""
    lang = lang or LANG
    return f"{REPO}/raw/main/data/outputs/workbooks/{lang}/{workbook_file(account, lang)}"


def _workbook(account: str):
    key = (account, LANG)
    if key not in _workbook_cache:
        import openpyxl
        path = ROOT / "data" / "outputs" / "workbooks" / LANG / workbook_file(account)
        _workbook_cache[key] = (openpyxl.load_workbook(path), openpyxl.load_workbook(path, data_only=True))
    return _workbook_cache[key]


def tab(account: str, i: int) -> str:
    """Name of tab i of a workbook (0 is the guide, 1 the first source)."""
    return _workbook(account)[0].worksheets[i].title


def _local_formula(text: str) -> str:
    import re
    text = text.replace("_xlfn.", "")
    if LANG != "fr":
        return text
    parts = re.split(r'("[^"]*"|\'[^\']*\')', text)
    for k in range(0, len(parts), 2):
        p = parts[k].replace(",", ";")
        p = re.sub(r"(\d)\.(\d)", r"\1,\2", p)
        p = re.sub(r"\b(" + "|".join(FUNCTIONS_FR) + r")\b", lambda m: FUNCTIONS_FR[m.group(1)], p)
        parts[k] = p
    return "".join(parts)


def fx(account: str, i: int, cell: str) -> str:
    """Formula of a cell as Excel shows it in the language of the page."""
    value = _workbook(account)[0].worksheets[i][cell].value
    return _local_formula(str(value)) if isinstance(value, str) and value.startswith("=") else str(value)


def val(account: str, i: int, cell: str):
    """Value of a cell, as computed when the workbook was built."""
    return _workbook(account)[1].worksheets[i][cell].value


def sheet(account: str, i: int, cells: str, hit: str, digits: int = 1, width: int = 28):
    """A part of a workbook tab with its real column letters, row numbers and the formula of one cell."""
    from html import escape
    from IPython.display import HTML
    from openpyxl.utils import range_boundaries, get_column_letter
    ws = _workbook(account)[1].worksheets[i]
    formats = _workbook(account)[0].worksheets[i]
    c1, r1, c2, r2 = range_boundaries(cells)
    head = "".join(f"<th>{get_column_letter(c)}</th>" for c in range(c1, c2 + 1))
    body = []
    for r in range(r1, r2 + 1):
        tds = []
        for c in range(c1, c2 + 1):
            v = ws.cell(r, c).value
            address = f"{get_column_letter(c)}{r}"
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                percent = "%" in (formats.cell(r, c).number_format or "")
                text = (pct(v, digits) if percent else num(v, digits)) if abs(v) >= 1e-9 else "–"
                cls = []
            else:
                text, cls = ("" if v is None else str(v)), ["text"]
                text = text if len(text) <= width else text[:width - 1] + "…"
            if address == hit:
                cls.append("hit")
            tds.append(f'<td class="{" ".join(cls)}">{escape(text)}</td>')
        body.append(f"<tr><th>{r}</th>{''.join(tds)}</tr>")
    bar = f'<div class="fx"><b>{escape(hit)}</b>fx&nbsp;&nbsp;{escape(fx(account, i, hit))}</div>'
    tabname = f'<div class="tabname">{escape(tab(account, i))}</div>'
    return HTML(f'<div class="excel">{tabname}{bar}<table><tr><th></th>{head}</tr>{"".join(body)}</table></div>')


def tab_names(account: str) -> list[str]:
    """Names of all tabs of a workbook, the guide first."""
    return [ws.title for ws in _workbook(account)[0].worksheets]
