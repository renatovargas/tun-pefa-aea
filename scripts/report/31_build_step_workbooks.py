"""Build the step-by-step workbooks of 2022 for energy (PEFA) and air emissions (AEA).

Why    : the accounts are easier to learn on one year in a spreadsheet, the way they were
         compiled before scripts. Each tab is one step of the method; each number is either
         a copy of a source file as received, a yellow decision, or an Excel formula that
         points to an earlier tab. Nothing is pasted from the pipeline.
Inputs : data/sources/energy-balance/balance2022.xlsx, national-accounts/TRE 2015-2023 SD.xlsx,
         ghg-inventory/crt/2022_Tables_CRT_AR5.xlsm, imf-tools/i2a/I2A_Data/DSD_*_TUN.csv
         data/lookups/*.csv (correspondences, labels)
         data/intermediate/ghg_inventory.parquet (list of inventory rows of 2022, codes only)
Outputs: data/outputs/workbooks/<lang>/pefa-2022-step-by-step-<lang>.xlsx
         data/outputs/workbooks/<lang>/aea-2022-step-by-step-<lang>.xlsx
         data/outputs/checks/31_build_step_workbooks.csv
Method : openpyxl writes the source sheets and the formulas. LibreOffice (headless) then
         recalculates each workbook, so that the files open with their values, and the script
         compares the recalculated tables with the published accounts of 2022.
Run    : uv run python scripts/report/31_build_step_workbooks.py

Construction des classeurs pas à pas de 2022 pour l'énergie (PEFA) et les émissions (AEA).
Chaque onglet est une étape ; chaque nombre est une copie d'un fichier source, une décision
en jaune ou une formule Excel qui renvoie à un onglet précédent. LibreOffice recalcule les
classeurs et le script compare leurs tableaux aux comptes publiés de 2022.
"""

import math
import shutil
import subprocess
import sys
import tempfile
from copy import copy
from pathlib import Path

import openpyxl
import polars as pl
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as col_letter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import step_workbook_texts as TX  # noqa: E402
from common import KTOE_TO_TJ, LANGUAGES, OUTPUTS, SOURCES, IMF_TOOLS, Checks, log, read_intermediate, read_lookup  # noqa: E402

SCRIPT = "31_build_step_workbooks"
YEAR = 2022
FOLDER = OUTPUTS / "workbooks"
BALANCE_FILE = SOURCES / "energy-balance" / f"balance{YEAR}.xlsx"
SUT_FILE = SOURCES / "national-accounts" / "TRE 2015-2023 SD.xlsx"
CRT_FILE = SOURCES / "ghg-inventory" / "crt" / f"{YEAR}_Tables_CRT_AR5.xlsm"
OECD_AIR = IMF_TOOLS / "i2a" / "I2A_Data" / "DSD_AIR_TRANSPORT_TUN.csv"
OECD_SEA = IMF_TOOLS / "i2a" / "I2A_Data" / "DSD_MARITIME_TRANSPORT_TUN.csv"

# ---------------------------------------------------------------------------
# Styles shared by both workbooks.
# Styles communs aux deux classeurs.
# ---------------------------------------------------------------------------

FILLS = {k: PatternFill("solid", start_color=v, end_color=v) for k, v in {
    "source": "DDEBF7", "decision": "FFF2CC", "share": "E4DFEC", "special": "FCE4D6", "total": "E7E6E6",
    "result": "E2EFDA", "check": "C6EFCE", "header": "1F4E79", "title": "004C97", "note": "F2F2F2", "formula": "FFFFFF",
    "bad": "FFC7CE"}.items()}
TAB_COLOURS = {"guide": "404040", "source": "2F75B5", "prepare": "00B0F0", "correspondence": "FFC000",
               "share": "7030A0", "table": "70AD47", "check": "C00000"}
THIN = Side(style="thin", color="BFBFBF")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
DECISION_BORDER = Border(left=Side(style="medium", color="ED7D31"), right=Side(style="medium", color="ED7D31"),
                         top=Side(style="medium", color="ED7D31"), bottom=Side(style="medium", color="ED7D31"))
FMT_TJ = '#,##0.0;-#,##0.0;"–"'
FMT_KT = '#,##0.000;-#,##0.000;"–"'
FMT_PCT = '0.00%'
FMT_MTND = '#,##0.0'
AUTHOR = "PEFA-AEA"


def q(name: str) -> str:
    """Sheet name quoted for a formula."""
    return "'" + name.replace("'", "''") + "'"


def ref(sheet: str, cell: str) -> str:
    return f"{q(sheet)}!{cell}"


def style(cell, kind: str | None = None, fmt: str | None = None, bold: bool = False, italic: bool = False,
          border: bool = True, wrap: bool = False, colour: str | None = None, size: int | None = None) -> None:
    """Apply a fill kind, number format and font to a cell."""
    if kind:
        cell.fill = FILLS[kind]
    if fmt:
        cell.number_format = fmt
    if bold or italic or colour or size:
        cell.font = Font(bold=bold, italic=italic, color=colour, size=size or 11)
    if border:
        cell.border = DECISION_BORDER if kind == "decision" else BOX
    if wrap:
        cell.alignment = Alignment(wrap_text=True, vertical="top")


def header(cell, text: str) -> None:
    cell.value = text
    cell.fill = FILLS["header"]
    cell.font = Font(bold=True, color="FFFFFF")
    cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
    cell.border = BOX


def status_rules(ws, rng: str, lang: str) -> None:
    """Green for OK, red otherwise."""
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"OK"'], fill=FILLS["check"],
                                                  font=Font(bold=True, color="006100")))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=[f'"{TX.pick(TX.W["verify"], lang)}"'],
                                                  fill=FILLS["bad"], font=Font(bold=True, color="9C0006")))


def status_formula(test: str, lang: str) -> str:
    return f'=IF({test},"OK","{TX.pick(TX.W["verify"], lang)}")'


def top_box(ws, lang: str, title, purpose, notes, last_col: int, width_chars: int, start_row: int = 1, fmt: dict | None = None) -> int:
    """Title, purpose and notes merged across the first columns. Returns the next free row."""
    rows = [(TX.pick(title, lang), "title"), (TX.pick(purpose, lang), "purpose")]
    rows += [("• " + TX.pick(n, lang).format(**(fmt or {})), "note") for n in notes]
    r = start_row
    for text, kind in rows:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=last_col)
        c = ws.cell(r, 1, text)
        if kind == "title":
            c.fill, c.font = FILLS["title"], Font(bold=True, size=14, color="FFFFFF")
            ws.row_dimensions[r].height = 24
        elif kind == "purpose":
            c.fill, c.font = FILLS["note"], Font(bold=True, size=11, color="1F4E79")
        else:
            c.fill, c.font = FILLS["note"], Font(size=10)
        c.alignment = Alignment(wrap_text=True, vertical="center")
        if kind != "title":
            ws.row_dimensions[r].height = 15 * max(1, math.ceil(len(text) * 1.1 / width_chars))
        r += 1
    return r


def side_box(ws, lang: str, col: int, title, purpose, notes, start_row: int = 1) -> int:
    """Title, purpose and notes in one wide column to the right of a grid. Returns the next free row."""
    ws.column_dimensions[col_letter(col)].width = 70
    rows = [(TX.pick(title, lang), "title"), (TX.pick(purpose, lang), "purpose")] + [("• " + TX.pick(n, lang), "note") for n in notes]
    r = start_row
    for text, kind in rows:
        c = ws.cell(r, col, text)
        c.alignment = Alignment(wrap_text=True, vertical="top")
        c.fill = FILLS["title" if kind == "title" else "note"]
        c.font = Font(bold=kind != "note", size=13 if kind == "title" else 10, color="FFFFFF" if kind == "title" else None)
        r += 1
    return r


def copy_sheet(src, dst, values_only_from=None) -> None:
    """Copy values, styles, merged cells and sizes of a sheet. `values_only_from` gives cached values for formulas."""
    for row in src.iter_rows():
        for c in row:
            if c.__class__.__name__ == "MergedCell":
                continue
            value = c.value
            if values_only_from is not None:
                value = values_only_from[c.coordinate].value
            d = dst.cell(c.row, c.column, value)
            if c.has_style:
                d.font, d.fill, d.border = copy(c.font), copy(c.fill), copy(c.border)
                d.alignment, d.number_format, d.protection = copy(c.alignment), c.number_format, copy(c.protection)
    for rng in src.merged_cells.ranges:
        dst.merge_cells(str(rng))
    for k, dim in src.column_dimensions.items():
        dst.column_dimensions[k].width = dim.width
    for k, dim in src.row_dimensions.items():
        if dim.height:
            dst.row_dimensions[k].height = dim.height


def labels(lookup: str, lang: str, key: str = "code") -> dict[str, str]:
    table = read_lookup(lookup)
    return dict(zip(table[key].to_list(), table[lang].to_list()))


def legend_block(ws, lang: str, row: int) -> int:
    kinds = {"source": "source", "formula": "formula", "decision": "decision", "share": "share", "special": "special",
             "total": "total", "result": "result", "check": "check"}
    for key, text in TX.LEGEND:
        sw = ws.cell(row, 1, "")
        style(sw, kinds[key])
        c = ws.cell(row, 2, TX.pick(text, lang))
        c.alignment = Alignment(wrap_text=True, vertical="center")
        row += 1
    return row


def guide_sheet(wb, lang: str, tabs: dict, title, intro, story, steps: dict) -> None:
    ws = wb.create_sheet(TX.pick(tabs["guide"], lang))
    ws.sheet_properties.tabColor = TAB_COLOURS["guide"]
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 120
    c = ws.cell(1, 1, TX.pick(title, lang))
    c.font = Font(bold=True, size=16, color="FFFFFF")
    for col in (1, 2):
        ws.cell(1, col).fill = FILLS["title"]
    ws.row_dimensions[1].height = 28
    r = 3
    for line in intro:
        ws.cell(r, 1, TX.pick(line, lang)).font = Font(size=11)
        r += 1
    r += 1
    # The reasoning behind the steps, one paragraph per line.
    # Le raisonnement derrière les étapes, un paragraphe par ligne.
    ws.cell(r, 1, TX.pick(TX.STORY_HEADING, lang)).font = Font(bold=True, size=12)
    r += 1
    for line in story:
        c = ws.cell(r, 2, TX.pick(line, lang))
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[r].height = 15 * max(1, math.ceil(len(c.value) * 1.1 / 120))
        r += 1
    r += 1
    header(ws.cell(r, 1), TX.pick(("Tab", "Onglet", "الورقة"), lang))
    header(ws.cell(r, 2), TX.pick(("What it does", "Ce qu'il fait", "ما تقوم به"), lang))
    r += 1
    for key, text in steps.items():
        a = ws.cell(r, 1, TX.pick(tabs[key], lang))
        a.font = Font(bold=True)
        a.hyperlink = f"#{q(TX.pick(tabs[key], lang))}!A1"
        b = ws.cell(r, 2, TX.pick(text, lang))
        b.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[r].height = 15 * max(1, math.ceil(len(b.value) * 1.1 / 120))
        for x in (a, b):
            x.border = BOX
        r += 1
    r += 1
    ws.cell(r, 1, TX.pick(("Colours", "Couleurs", "الألوان"), lang)).font = Font(bold=True, size=12)
    r = legend_block(ws, lang, r + 1) + 1
    ws.cell(r, 1, TX.pick(("How to use it", "Mode d'emploi", "طريقة الاستعمال"), lang)).font = Font(bold=True, size=12)
    r += 1
    for line in TX.COMMON_GUIDE:
        c = ws.cell(r, 2, "• " + TX.pick(line, lang))
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[r].height = 15 * max(1, math.ceil(len(c.value) * 1.1 / 120))
        r += 1


def right_to_left(wb, lang: str, keep_ltr: set[str]) -> None:
    if lang != "ar":
        return
    for ws in wb.worksheets:
        if ws.title not in keep_ltr:
            ws.sheet_view.rightToLeft = True


# ---------------------------------------------------------------------------
# Reading the layout of the sources (by labels, as script 01 does).
# Lecture de la présentation des sources (par les libellés, comme le script 01).
# ---------------------------------------------------------------------------

BLOCK_HEADINGS = {"Entrées en transformation": "transformation_input", "Sortie de transformation": "transformation_output",
                  "Echanges, transfer, restitutions": "transfers", "Consommation finale non énergétique": "non_energy",
                  "Consommation finale énergétique": "energy"}


def clean(text) -> str | None:
    if text is None:
        return None
    return " ".join(str(text).split()) or None


def balance_layout(ws) -> tuple[dict[str, int], dict[str, str], int]:
    """Row of each flow code, column letter of each product code, and the last row of the balance."""
    flow_sources = read_lookup("balance_flow_sources")
    product_sources = read_lookup("balance_product_sources")
    flows = {(b, s): c for b, s, c in flow_sources.select("block", "source_label", "code").iter_rows()}
    products = dict(product_sources.select("source_label", "code").iter_rows())
    head = next(r for r in range(1, ws.max_row + 1) if str(ws.cell(r, 1).value or "").startswith("en 1000 tep"))
    cols = {}
    for j in range(2, ws.max_column + 1):
        label = clean(" ".join(str(x) for x in (ws.cell(head, j).value, ws.cell(head + 1, j).value) if x))
        cols[products[label]] = col_letter(j)
    start = next(r for r in range(1, ws.max_row + 1) if clean(ws.cell(r, 1).value) == "Production primaire")
    rows, block, last = {}, "supply", start
    for r in range(start, ws.max_row + 1):
        label = clean(ws.cell(r, 1).value)
        if not label:
            continue
        block = BLOCK_HEADINGS.get(label, block)
        rows[flows[(block, label)]] = r
        last = r
    return rows, cols, last


def sut_layout(ws) -> tuple[dict[str, str], dict[str, int], str]:
    """Column of each industry code in the use block, row of each product code, and the household column."""
    head = next(r for r in range(1, 20) if str(ws.cell(r, 1).value or "").strip().startswith("Unité"))
    cols, hh = {}, None
    for j in range(1, ws.max_column + 1):
        v = ws.cell(head, j).value
        if v is None:
            continue
        text = clean(v)
        if j > 13 and (isinstance(v, (int, float)) or (text.isdigit() and len(text) <= 2)):
            cols[str(int(v)).zfill(2)] = col_letter(j)
        if text == "DCF Ménages":
            hh = col_letter(j)
    rows = {}
    for r in range(head + 1, ws.max_row + 1):
        v = ws.cell(r, 1).value
        if v is not None and clean(v).isdigit():
            rows[str(int(clean(v))).zfill(2)] = r
    return cols, rows, hh


# ---------------------------------------------------------------------------
# Shares (both workbooks): road transport (product 19) and services (product 35).
# Parts (deux classeurs) : transport routier (produit 19) et services (produit 35).
# ---------------------------------------------------------------------------

def key_activities() -> dict[str, list[str]]:
    mapping = read_lookup("balance_to_activities").filter(pl.col("method") == "key")
    return {"road": mapping.filter(pl.col("iea_flow") == "Road")["activity"].to_list(),
            "services": mapping.filter(pl.col("iea_flow") == "Commercial and public services")["activity"].to_list()}


def shares_sheet(wb, lang: str, name: str, sut_name: str, sut_ws, title, purpose, notes) -> dict:
    """Write the shares tab. Returns {key: {activity: row}} and the total rows."""
    ws = wb.create_sheet(name)
    ws.sheet_properties.tabColor = TAB_COLOURS["share"]
    names = labels("activities", lang)
    cols, prod_rows, hh = sut_layout(sut_ws)
    widths = {"A": 20, "B": 8, "C": 48, "D": 22, "E": 12, "F": 14}
    for k, v in widths.items():
        ws.column_dimensions[k].width = v
    top_box(ws, lang, title, purpose, notes, 6, 120)
    out, totals = {}, {}
    row = 7
    lab = TX.PEFA_LABELS
    for key, product, purchase_label in (("road", "19", lab["purchases_19"]), ("services", "35", lab["purchases_35"])):
        for j, text in enumerate([TX.pick(TX.W["key"], lang).capitalize(), TX.pick(TX.W["code"], lang), TX.pick(TX.W["activity"], lang),
                                  TX.pick(purchase_label, lang), TX.pick(TX.W["share"], lang), TX.pick(TX.W["source_cell"], lang)], start=1):
            header(ws.cell(row, j), text)
        ws.row_dimensions[row].height = 45
        first = row + 1
        out[key] = {}
        acts = key_activities()[key]
        last = first + len(acts) - 1
        for i, act in enumerate(acts):
            r = first + i
            src_col = hh if act == "HH" else cols[act]
            src = f"{src_col}{prod_rows[product]}"
            ws.cell(r, 1, TX.pick(TX.W[key], lang))
            ws.cell(r, 2, act)
            ws.cell(r, 3, names[act])
            style(ws.cell(r, 4, "=" + ref(sut_name, src)), "formula", FMT_MTND)
            style(ws.cell(r, 5, f"=D{r}/D${last + 1}"), "share", FMT_PCT, bold=True)
            ws.cell(r, 6, f"{sut_name}!{src}").font = Font(italic=True, color="7F7F7F")
            for j in (1, 2, 3, 6):
                ws.cell(r, j).border = BOX
            out[key][act] = r
        t = last + 1
        ws.cell(t, 3, TX.pick(TX.W["total"], lang)).font = Font(bold=True)
        style(ws.cell(t, 4, f"=SUM(D{first}:D{last})"), "result", FMT_MTND, bold=True)
        style(ws.cell(t, 5, f"=SUM(E{first}:E{last})"), "result", FMT_PCT, bold=True)
        totals[key] = t
        row = t + 2
    ws.freeze_panes = "A8"
    return {"rows": out, "totals": totals}


# ---------------------------------------------------------------------------
# PEFA workbook.
# Classeur PEFA.
# ---------------------------------------------------------------------------

PRODUCTS = ["Oil", "Natural gas", "Electricity", "Heat", "Biofuels"]
GROUP_COL = dict(zip(PRODUCTS, "CDEFG"))
TOTAL_FLOWS = {"GIC", "TI", "TO", "TRF", "AVAIL", "NEU", "FEC", "IND", "TRA", "OTH"}
TOTAL_PRODUCTS = {"TOTAL", "OILPROD", "RENEW"}
PLUS = {"PROD", "IMP", "STOCK", "TO_MAINPLANT", "TO_AUTOPLANT", "TO_REFINERY", "TO_CHARCOAL", "TRF_PROD", "TRF_TRANSF", "TRF_PETCHEM"}
PROD_ACTIVITY = {"CRUDE": "06", "NGL": "06", "NATGAS": "06", "BIOMASS": "01", "HYDRO": "35", "WIND": "35", "SOLARPV": "35",
                 "SOLARTH": "HH", "HEAT": "20", "GEOTHERM": "HH"}
TI_ACT = {"TI_MAINPLANT": "35", "TI_AUTOPLANT": "20", "TI_REFINERY": "19", "TI_CHARCOAL": "01"}
TO_ACT = {"TO_MAINPLANT": "35", "TO_AUTOPLANT": "20", "TO_REFINERY": "19", "TO_CHARCOAL": "01"}
DIRECT_END = {"BUNKERS": "49", "IND_METAL": "24", "IND_CHEM": "20", "IND_NONMET": "23", "IND_MINING": "07", "IND_FOOD": "10",
              "IND_TEXTILE": "13", "IND_PAPER": "16", "IND_MACH": "24", "IND_OTHER": "16", "TRA_RAIL": "49", "TRA_AIR": "49",
              "TRA_PIPE": "49", "OTH_RES": "HH", "OTH_AGR": "01", "EXP": "ROW", "STATDIFF": "STATDIFF"}
OWNUSE_ACT = {"REFGAS": "19", "FUELOIL": "19", "ELEC": "35"}
LOSSES_ACT = {"CRUDE": "06", "NGL": "06"}


def build_pefa(lang: str) -> Path:
    tabs = {k: TX.pick(v, lang) for k, v in TX.PEFA_TABS.items()}
    lab = {k: TX.pick(v, lang) for k, v in TX.PEFA_LABELS.items()}
    product_names = labels("pefa_rows", lang, key="key")
    pname = {p: product_names[p] for p in PRODUCTS + ["Natural resource inputs", "Inputs of energy from renewable sources",
                                                       "End-use of energy products for non-energy purposes", "Energy residuals from end-use",
                                                       "Energy residuals from losses", "Residuals from end-use for non-energy purposes",
                                                       "Energy from solid waste"]}
    act_names = labels("activities", lang)
    activities = read_lookup("activities")["code"].to_list()
    industries = [a for a in activities if a not in ("HH", "ROW", "ACC", "ENV", "STATDIFF")]

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    guide_sheet(wb, lang, TX.PEFA_TABS, TX.PEFA_TITLE, TX.PEFA_INTRO, TX.PEFA_STORY, TX.PEFA_STEPS)

    # Tab 1: the balance as received.
    # Onglet 1 : le bilan tel que reçu.
    src_wb = openpyxl.load_workbook(BALANCE_FILE)
    src = src_wb.worksheets[0]
    bal = wb.create_sheet(tabs["balance"])
    bal.sheet_properties.tabColor = TAB_COLOURS["source"]
    copy_sheet(src, bal)
    rows, cols, last = balance_layout(src)
    max_col = src.max_column
    value = {(r, c): src.cell(r, c).value for r in range(1, last + 1) for c in range(1, max_col + 1)}
    is_num = {k: isinstance(v, (int, float)) for k, v in value.items()}
    col_of = {v: k for k, v in cols.items()}
    row_of = {v: k for k, v in rows.items()}
    total_rows = {rows[f] for f in TOTAL_FLOWS if f in rows}
    total_cols = {cols[p] for p in TOTAL_PRODUCTS}
    elem_rows = [r for r in sorted(row_of) if r not in total_rows]
    letters = [col_letter(j) for j in range(2, max_col + 1)]
    product_letters = [c for c in letters if c not in total_cols]

    def nonempty(r: int, letter: str) -> bool:
        return is_num.get((r, openpyxl.utils.column_index_from_string(letter)), False)

    # Tab 2: terajoules, same layout.
    # Onglet 2 : térajoules, même présentation.
    tj = wb.create_sheet(tabs["tj"])
    tj.sheet_properties.tabColor = TAB_COLOURS["prepare"]
    factor_col = max_col + 2  # Z
    zc = col_letter(factor_col)
    for (r, c), v in value.items():
        if v is None:
            continue
        cell = tj.cell(r, c)
        s = src.cell(r, c)
        cell.font, cell.border, cell.alignment = copy(s.font), copy(s.border), copy(s.alignment)
        if isinstance(v, (int, float)) and r in row_of:
            cell.value = f"={ref(tabs['balance'], s.coordinate)}*${zc}$4"
            cell.number_format = FMT_TJ
            if r in total_rows or col_letter(c) in total_cols:
                style(cell, "total", italic=True, border=False)
        elif r == 5 and c == 1:
            cell.value = TX.pick(TX.W["unit_tj"], lang)
            style(cell, "decision", bold=True)
        else:
            cell.value = f"={ref(tabs['balance'], s.coordinate)}"
    for k, dim in src.column_dimensions.items():
        tj.column_dimensions[k].width = dim.width
    side_box(tj, lang, factor_col, TX.PEFA_TABS["tj"], TX.PEFA_STEPS["tj"], TX.PEFA_NOTES["tj"], start_row=6)
    tj.cell(3, factor_col, lab["factor"]).font = Font(bold=True)
    style(tj.cell(4, factor_col, KTOE_TO_TJ), "decision", "0.000", bold=True)
    tj.cell(4, factor_col).comment = Comment(TX.pick(("1 tonne of oil equivalent = 41.868 gigajoules (IEA convention).",
                                                      "1 tonne d'équivalent pétrole = 41,868 gigajoules (convention de l'AIE).",
                                                      "1 طن مكافئ نفط = 41.868 جيجاجول (اصطلاح الوكالة الدولية للطاقة)."), lang), AUTHOR)
    tj.freeze_panes = "B8"

    # Tab 3: the balance with signs; each column adds up to about zero.
    # Onglet 3 : le bilan avec des signes ; chaque colonne somme à environ zéro.
    ck = wb.create_sheet(tabs["check"])
    ck.sheet_properties.tabColor = TAB_COLOURS["check"]
    sign_col = max_col + 1  # Y
    yc = col_letter(sign_col)
    for (r, c), v in value.items():
        if v is None or r in row_of:
            continue
        cell = ck.cell(r, c, f"={ref(tabs['balance'], src.cell(r, c).coordinate)}")
        cell.font, cell.border, cell.alignment = copy(src.cell(r, c).font), copy(src.cell(r, c).border), copy(src.cell(r, c).alignment)
    ck.cell(7, sign_col, lab["sign"]).font = Font(bold=True)
    for r in sorted(row_of):
        a = ck.cell(r, 1, f"={ref(tabs['balance'], f'A{r}')}")
        if r in total_rows:
            style(a, "total", italic=True)
            for letter in letters:
                style(ck[f"{letter}{r}"], "total", border=False)
            continue
        style(ck.cell(r, sign_col, 1 if row_of[r] in PLUS else -1), "decision", "+0;-0", bold=True)
        for letter in letters:
            if nonempty(r, letter):
                style(ck[f"{letter}{r}"], fmt=FMT_TJ, border=False)
                ck[f"{letter}{r}"] = f"={ref(tabs['tj'], f'{letter}{r}')}*${yc}{r}"
    s_row, k_row, t_row = last + 2, last + 3, last + 4
    ck.cell(s_row, 1, lab["col_sum"]).font = Font(bold=True)
    ck.cell(k_row, 1, lab["col_sum_ktoe"]).font = Font(bold=True)
    ck.cell(t_row, 1, lab["col_status"]).font = Font(bold=True)
    for letter in letters:
        style(ck[f"{letter}{s_row}"], "result", FMT_TJ, bold=True)
        ck[f"{letter}{s_row}"] = f"=SUM({letter}{rows['PROD']}:{letter}{last})"
        style(ck[f"{letter}{k_row}"], "result", '0.0;-0.0;"0"')
        ck[f"{letter}{k_row}"] = f"={letter}{s_row}/{ref(tabs['tj'], f'${zc}$4')}"
        ck[f"{letter}{t_row}"] = status_formula(f"ABS({letter}{k_row})<=2.5", lang)
        ck[f"{letter}{t_row}"].alignment = Alignment(horizontal="center")
    status_rules(ck, f"B{t_row}:{letters[-1]}{t_row}", lang)
    for k, dim in src.column_dimensions.items():
        ck.column_dimensions[k].width = dim.width
    ck.column_dimensions[yc].width = 7
    side_box(ck, lang, factor_col, TX.PEFA_TABS["check"], TX.PEFA_STEPS["check"], TX.PEFA_NOTES["check"])
    ck.freeze_panes = "B8"
    check_status_range = f"B{t_row}:{letters[-1]}{t_row}"

    # Tab 4: correspondence of columns (products).
    # Onglet 4 : correspondance des colonnes (produits).
    pr = wb.create_sheet(tabs["products"])
    pr.sheet_properties.tabColor = TAB_COLOURS["correspondence"]
    for k, dim in src.column_dimensions.items():
        pr.column_dimensions[k].width = max(dim.width or 10, 12)
    pr.column_dimensions["A"].width = 34
    top_box(pr, lang, TX.PEFA_TABS["products"], TX.PEFA_STEPS["products"], TX.PEFA_NOTES["products"], len(letters) + 1, 200)
    for j in range(2, max_col + 1):
        for r in (5, 6):
            if value.get((r, j)) is not None:
                c = pr.cell(r + 1, j, f"={ref(tabs['balance'], f'{col_letter(j)}{r}')}")
                c.font = Font(bold=True)
                c.alignment = Alignment(horizontal="center", wrap_text=True)
    pr.cell(6, 1, TX.pick(("Column of the balance", "Colonne du bilan", "عمود الميزان"), lang)).font = Font(bold=True)
    prod_row, nat_row = 9, 10
    pr.cell(prod_row, 1, lab["product_row"]).font = Font(bold=True)
    pr.cell(nat_row, 1, lab["natural_row"]).font = Font(bold=True)
    for letter in letters:
        code = col_of[letter]
        if letter in total_cols:
            style(pr[f"{letter}{prod_row}"], "total", italic=True)
            pr[f"{letter}{prod_row}"] = TX.pick(TX.W["total_left_out"], lang)
            style(pr[f"{letter}{nat_row}"], "total")
            continue
        style(pr[f"{letter}{prod_row}"], "decision", bold=True, wrap=True)
        pr[f"{letter}{prod_row}"] = pname[TX.PRODUCT_GROUP[code]]
        if code in TX.NATURAL_INPUT:
            style(pr[f"{letter}{nat_row}"], "decision", wrap=True)
            pr[f"{letter}{nat_row}"] = pname[TX.NATURAL_INPUT[code]]
        else:
            style(pr[f"{letter}{nat_row}"], "formula")
    pr.row_dimensions[prod_row].height = 48
    pr.row_dimensions[nat_row].height = 75
    r = nat_row + 2
    pr.cell(r, 1, lab["special_cases"]).font = Font(bold=True, size=12)
    for text in TX.SPECIAL_CASES:
        r += 1
        pr.merge_cells(start_row=r, start_column=1, end_row=r, end_column=len(letters) + 1)
        c = pr.cell(r, 1, "• " + TX.pick(text, lang))
        c.fill, c.alignment = FILLS["special"], Alignment(wrap_text=True, vertical="center")
        pr.row_dimensions[r].height = 15 * max(1, math.ceil(len(c.value) / 200))
    pr.freeze_panes = "B8"
    prod_range = f"{ref(tabs['products'], f'$C${prod_row}')}:{f'${letters[-1]}${prod_row}'}"
    nat_range = f"{ref(tabs['products'], f'$C${nat_row}')}:{f'${letters[-1]}${nat_row}'}"

    # Tab 5: the 22 columns grouped into the 5 products, row by row.
    # Onglet 5 : les 22 colonnes regroupées en 5 produits, ligne par ligne.
    gr = wb.create_sheet(tabs["grouped"])
    gr.sheet_properties.tabColor = TAB_COLOURS["prepare"]
    gr.column_dimensions["A"].width = 46
    gr.column_dimensions["B"].width = 3
    for letter in "CDEFGHIJ":
        gr.column_dimensions[letter].width = 14
    top_box(gr, lang, TX.PEFA_TABS["grouped"], TX.PEFA_STEPS["grouped"], TX.PEFA_NOTES["grouped"], 10, 130)
    header(gr.cell(6, 1), lab["balance_row"])
    for p in PRODUCTS:
        header(gr[f"{GROUP_COL[p]}6"], pname[p])
    header(gr["H6"], lab["sum_products"])
    header(gr["I6"], lab["balance_total"])
    header(gr["J6"], TX.pick(TX.W["difference"], lang))
    gr.row_dimensions[6].height = 45
    gr.cell(7, 3, TX.pick(TX.W["unit_tj"], lang)).font = Font(italic=True)
    special_rows = {rows[f] for f in ("PROD", "TRF_PROD", "OWNUSE", "LOSSES")}
    total_letter = cols["TOTAL"]
    for r in sorted(row_of):
        a = gr.cell(r, 1, f"={ref(tabs['balance'], f'A{r}')}")
        if r in total_rows:
            style(a, "total", italic=True)
            continue
        style(a, "special" if r in special_rows else None)
        for p in PRODUCTS:
            c = gr[f"{GROUP_COL[p]}{r}"]
            c.value = f"=SUMIF({prod_range},{GROUP_COL[p]}$6,{ref(tabs['tj'], f'$C{r}')}:${letters[-1]}{r})"
            style(c, fmt=FMT_TJ)
        style(gr[f"H{r}"], "result", FMT_TJ)
        gr[f"H{r}"] = f"=SUM(C{r}:G{r})"
        if nonempty(r, total_letter):
            style(gr[f"I{r}"], fmt=FMT_TJ)
            gr[f"I{r}"] = f"={ref(tabs['tj'], f'{total_letter}{r}')}"
        style(gr[f"J{r}"], fmt=FMT_TJ, italic=True)
        gr[f"J{r}"] = f"=H{r}-I{r}"
    gr.freeze_panes = "C8"

    def g(p: str, flow: str) -> str:
        return ref(tabs["grouped"], f"{GROUP_COL[p]}{rows[flow]}")

    def gsum(flow: str) -> str:
        return ref(tabs["grouped"], f"H{rows[flow]}")

    def t(product_code: str, flow: str) -> str:
        return ref(tabs["tj"], f"{cols[product_code]}{rows[flow]}")

    def group_nonempty(p: str, flow: str) -> bool:
        return any(nonempty(rows[flow], cols[c]) for c, grp in TX.PRODUCT_GROUP.items() if grp == p and c in cols)

    def row_nonempty(flow: str) -> bool:
        return flow in rows and any(nonempty(rows[flow], letter) for letter in product_letters)

    # Tab 6: correspondence of rows (activities).
    # Onglet 6 : correspondance des lignes (activités).
    ac = wb.create_sheet(tabs["activities"])
    ac.sheet_properties.tabColor = TAB_COLOURS["correspondence"]
    for letter, w in zip("ABCDE", (46, 36, 26, 12, 90)):
        ac.column_dimensions[letter].width = w
    top_box(ac, lang, TX.PEFA_TABS["activities"], TX.PEFA_STEPS["activities"], TX.PEFA_NOTES["activities"], 5, 200)
    for j, text in enumerate([lab["balance_row"], lab["where"], TX.pick(TX.W["activity"], lang), lab["method"], lab["why"]], start=1):
        header(ac.cell(6, j), text)
    for r in sorted(row_of):
        a = ac.cell(r, 1, f"={ref(tabs['balance'], f'A{r}')}")
        flow = row_of[r]
        if r in total_rows or flow not in TX.FLOW_RULES:
            style(a, "total", italic=True)
            continue
        where, act, method, why = TX.FLOW_RULES[flow]
        ac.cell(r, 2, TX.pick(TX.WHERE[where], lang)).border = BOX
        c = ac.cell(r, 3, TX.pick(act, lang))
        style(c, "share" if method == "key" else "decision", bold=True)
        ac.cell(r, 4, TX.pick(TX.W[method], lang)).border = BOX
        w = ac.cell(r, 5, TX.pick(why, lang))
        w.alignment, w.border = Alignment(wrap_text=True, vertical="top"), BOX
        if r in special_rows:
            a.fill = FILLS["special"]
    ac.freeze_panes = "B7"

    # Tab 7: the supply and use tables as received; tab 8: shares.
    # Onglet 7 : le TRE tel que reçu ; onglet 8 : parts.
    sut_wb = openpyxl.load_workbook(SUT_FILE)
    sut_src = sut_wb[f"{YEAR} C"]
    sut = wb.create_sheet(tabs["sut"])
    sut.sheet_properties.tabColor = TAB_COLOURS["source"]
    copy_sheet(sut_src, sut)
    sh = shares_sheet(wb, lang, tabs["shares"], tabs["sut"], sut_src, TX.PEFA_TABS["shares"], TX.PEFA_STEPS["shares"], TX.PEFA_NOTES["shares"])

    # Tab 9: road transport and services split with the shares.
    # Onglet 9 : transport routier et services répartis avec les parts.
    sp = wb.create_sheet(tabs["split"])
    sp.sheet_properties.tabColor = TAB_COLOURS["share"]
    for letter, w in zip("ABCDEFGHI", (10, 48, 12, 14, 14, 14, 14, 14, 14)):
        sp.column_dimensions[letter].width = w
    keys = key_activities()
    road_line = 7
    svc_line = road_line + len(keys["road"]) + 5
    top_box(sp, lang, TX.PEFA_TABS["split"], TX.PEFA_STEPS["split"], TX.PEFA_NOTES["split"], 9, 140,
            fmt={"road_line": road_line, "svc_line": svc_line})
    split_cells = {}
    for key, flow, line in (("road", "TRA_ROAD", road_line), ("services", "OTH_COM", svc_line)):
        h = line - 1
        for j, text in enumerate([TX.pick(TX.W["code"], lang), TX.pick(TX.W["activity"], lang), TX.pick(TX.W["share"], lang)]
                                 + [pname[p] for p in PRODUCTS] + [TX.pick(TX.W["total"], lang)], start=1):
            header(sp.cell(h, j), text)
        sp.row_dimensions[h].height = 30
        sp.cell(line, 2, f"{lab['line_to_split']}: " + TX.pick(TX.W[key], lang)).font = Font(bold=True)
        for p in PRODUCTS:
            c = sp[f"{chr(ord('D') + PRODUCTS.index(p))}{line}"]
            c.value = "=" + g(p, flow)
            style(c, "special", FMT_TJ, bold=True)
        style(sp[f"I{line}"], "special", FMT_TJ, bold=True)
        sp[f"I{line}"] = f"=SUM(D{line}:H{line})"
        first = line + 1
        for i, act in enumerate(keys[key]):
            r = first + i
            sp.cell(r, 1, act).border = BOX
            sp.cell(r, 2, act_names[act]).border = BOX
            style(sp.cell(r, 3, "=" + ref(tabs["shares"], f"E{sh['rows'][key][act]}")), "share", FMT_PCT)
            for p in PRODUCTS:
                letter = chr(ord("D") + PRODUCTS.index(p))
                style(sp[f"{letter}{r}"], fmt=FMT_TJ)
                sp[f"{letter}{r}"] = f"={letter}${line}*$C{r}"
                split_cells[(flow, p, act)] = ref(tabs["split"], f"{letter}{r}")
            style(sp[f"I{r}"], "result", FMT_TJ)
            sp[f"I{r}"] = f"=SUM(D{r}:H{r})"
        tr = first + len(keys[key])
        sp.cell(tr, 2, lab["total_split"]).font = Font(bold=True)
        for letter in "CDEFGHI":
            style(sp[f"{letter}{tr}"], "result", FMT_PCT if letter == "C" else FMT_TJ, bold=True)
            sp[f"{letter}{tr}"] = f"=SUM({letter}{first}:{letter}{tr - 1})"
    sp.freeze_panes = "C6"

    # Formulas of the supply and use tables: lists of references by (row key, activity).
    # Formules des tableaux des ressources et des emplois : listes de références par (ligne, activité).
    supply, use = {}, {}

    def add(table: dict, key: str, act: str, term: str) -> None:
        table.setdefault((key, act), []).append(term)

    # Natural inputs: the environment supplies them; the extracting industry uses them.
    # Ressources naturelles : l'environnement les fournit ; la branche qui extrait les utilise.
    prod_row_tj = f"{ref(tabs['tj'], f'$C${rows['PROD']}')}:${letters[-1]}${rows['PROD']}"
    for nat in ("Natural resource inputs", "Inputs of energy from renewable sources"):
        add(supply, nat, "ENV", f"SUMIF({nat_range},\"{pname[nat]}\",{prod_row_tj})")
    for code, letter in cols.items():
        if code in PROD_ACTIVITY and nonempty(rows["PROD"], letter):
            act = PROD_ACTIVITY[code]
            add(use, TX.NATURAL_INPUT[code], act, t(code, "PROD"))
            add(supply, ("prod", TX.PRODUCT_GROUP[code]), act, t(code, "PROD"))
    # Imports, transformation outputs and transfers.
    # Importations, sorties de transformation et transferts.
    for p in PRODUCTS:
        if group_nonempty(p, "IMP"):
            add(supply, ("prod", p), "ROW", g(p, "IMP"))
        for flow, act in TO_ACT.items():
            if flow in rows and group_nonempty(p, flow):
                add(supply, ("prod", p), act, g(p, flow))
        for flow, act in TI_ACT.items():
            if flow in rows and group_nonempty(p, flow):
                add(use, ("trans", p), act, g(p, flow))
    transformation_out = {act: [gsum(flow)] for flow, act in TO_ACT.items() if row_nonempty(flow)}
    for letter in product_letters:
        if not nonempty(rows["TRF_PROD"], letter):
            continue
        code = col_of[letter]
        if TX.PRODUCT_GROUP[code] == "Oil":
            continue
        if code == "ELEC":
            add(supply, ("prod", "Electricity"), "35", t(code, "TRF_PROD"))
            transformation_out.setdefault("35", []).append(t(code, "TRF_PROD"))
        elif code in ("WIND", "SOLARPV", "HYDRO"):
            add(use, ("trans", "Electricity"), "35", "-" + t(code, "TRF_PROD"))
        else:
            raise ValueError(f"Unexpected transfer of {code}")
    if group_nonempty("Oil", "TRF_PROD"):
        add(supply, ("prod", "Oil"), "19", g("Oil", "TRF_PROD"))
    for flow in ("TRF_TRANSF", "TRF_PETCHEM"):
        if row_nonempty(flow):
            add(supply, ("prod", "Oil"), "19", g("Oil", flow))
            add(supply, "Energy from solid waste", "ACC", gsum(flow))
            add(use, "Energy from solid waste", "19", gsum(flow))
    # End use: direct lines, stocks, own use, losses, keyed lines and non-energy use.
    # Utilisation finale : lignes directes, stocks, autoconsommation, pertes, lignes à clé et usages non énergétiques.
    for p in PRODUCTS:
        for flow, act in DIRECT_END.items():
            if flow in rows and group_nonempty(p, flow):
                add(use, ("end", p), act, g(p, flow))
        if group_nonempty(p, "STOCK"):
            add(use, ("end", p), "ACC", "-" + g(p, "STOCK"))
        for flow, key in (("TRA_ROAD", "road"), ("OTH_COM", "services")):
            if group_nonempty(p, flow):
                for act in keys[key]:
                    add(use, ("end", p), act, split_cells[(flow, p, act)])
    distribution_losses = {}
    for letter in product_letters:
        code = col_of[letter]
        if nonempty(rows["OWNUSE"], letter):
            add(use, ("end", TX.PRODUCT_GROUP[code]), OWNUSE_ACT.get(code, "06"), t(code, "OWNUSE"))
        if nonempty(rows["LOSSES"], letter):
            act = LOSSES_ACT.get(code, "35")
            add(use, ("end", TX.PRODUCT_GROUP[code]), act, t(code, "LOSSES"))
            distribution_losses.setdefault(act, []).append(t(code, "LOSSES"))
    for flow in ("NEU_CHEM", "NEU_OTHER"):
        if row_nonempty(flow):
            add(use, "End-use of energy products for non-energy purposes", "41", gsum(flow))
            add(supply, "Residuals from end-use for non-energy purposes", "41", gsum(flow))

    # Columns of the tables.
    # Colonnes des tableaux.
    sup_acts = industries + ["HH", "ROW", "ACC", "ENV"]
    use_acts = industries + ["HH", "ROW", "ACC", "ENV", "STATDIFF"]
    res_acts = industries + ["HH"]

    def table_sheet(key: str, acts: list[str], layout: list[tuple]) -> tuple:
        ws = wb.create_sheet(tabs[key])
        ws.sheet_properties.tabColor = TAB_COLOURS["table"]
        ws.column_dimensions["A"].width = 26
        ws.column_dimensions["B"].width = 34
        top_box(ws, lang, TX.PEFA_TABS[key], TX.PEFA_STEPS[key], TX.PEFA_NOTES[key], 14, 170)
        col = {a: col_letter(3 + i) for i, a in enumerate(acts)}
        tot = col_letter(3 + len(acts))
        header(ws["A6"], lab["category"])
        header(ws["B6"], lab["product"])
        ws.merge_cells("A6:A7")
        ws.merge_cells("B6:B7")
        for a in acts:
            header(ws[f"{col[a]}6"], act_names[a])
            header(ws[f"{col[a]}7"], a)
            ws.column_dimensions[col[a]].width = 12
        header(ws[f"{tot}6"], TX.pick(TX.W["total"], lang))
        ws.merge_cells(f"{tot}6:{tot}7")
        ws.column_dimensions[tot].width = 14
        ws.row_dimensions[6].height = 90
        for j in range(3, 4 + len(acts)):
            ws.cell(6, j).alignment = Alignment(wrap_text=True, vertical="bottom", horizontal="center", text_rotation=90)
        return ws, col, tot

    def fill_rows(ws, col, tot, layout, start: int) -> dict:
        positions = {}
        r = start
        previous = None
        for category, key, label, kind in layout:
            if category != previous:
                ws.cell(r, 1, category).font = Font(bold=True)
                previous = category
            ws.cell(r, 2, label)
            for x in (1, 2):
                ws.cell(r, x).border = BOX
                ws.cell(r, x).alignment = Alignment(wrap_text=True, vertical="center")
            for a, letter in col.items():
                c = ws[f"{letter}{r}"]
                style(c, fmt=FMT_TJ)
                formula = kind(key, a)
                if formula:
                    c.value = "=" + formula
                    if any(s in formula for s in (tabs["tj"],)) and kind is not None:
                        c.fill = FILLS["special"]
            style(ws[f"{tot}{r}"], "result", FMT_TJ, bold=True)
            ws[f"{tot}{r}"] = f"=SUM(C{r}:{col_letter(2 + len(col))}{r})"
            positions[key] = r
            r += 1
        ws.cell(r, 2, TX.pick(TX.W["total"], lang)).font = Font(bold=True)
        for letter in list(col.values()) + [tot]:
            style(ws[f"{letter}{r}"], "result", FMT_TJ, bold=True)
            ws[f"{letter}{r}"] = f"=SUM({letter}{start}:{letter}{r - 1})"
        positions["total"] = r
        ws.freeze_panes = "C8"
        return positions

    def from_dict(table):
        return lambda key, act: "+".join(table.get((key, act), [])) or None

    nat_cat, prod_cat, res_cat = lab["natural_inputs"], lab["products_produced"], lab["residuals"]
    # Residual rows of the supply table read tab 12, which is built below.
    # Les lignes de résidus du tableau des ressources lisent l'onglet 12, construit plus bas.
    res_rows = {"end": 10, "losses": 13}

    def supply_formula(key, act):
        if key == "Energy residuals from end-use" and act in res_acts:
            return ref(tabs["residuals"], f"{res_col[act]}{res_rows['end']}")
        if key == "Energy residuals from losses" and act in res_acts:
            return ref(tabs["residuals"], f"{res_col[act]}{res_rows['losses']}")
        return from_dict(supply)(key, act)

    res_col = {a: col_letter(3 + i) for i, a in enumerate(res_acts)}
    sup_layout = ([(nat_cat, n, pname[n], supply_formula) for n in ("Natural resource inputs", "Inputs of energy from renewable sources")]
                  + [(prod_cat, ("prod", p), pname[p], supply_formula) for p in PRODUCTS]
                  + [(res_cat, n, pname[n], supply_formula) for n in ("Energy residuals from end-use", "Energy residuals from losses",
                                                                      "Residuals from end-use for non-energy purposes", "Energy from solid waste")])
    ws_sup, sup_col, sup_tot = table_sheet("supply", sup_acts, sup_layout)
    sup_pos = fill_rows(ws_sup, sup_col, sup_tot, sup_layout, 8)

    def use_formula(key, act):
        if act == "ENV" and key in ("Energy residuals from end-use", "Energy residuals from losses"):
            return ref(tabs["supply"], f"{sup_tot}{sup_pos[key]}")
        if act == "ACC" and key == "Residuals from end-use for non-energy purposes":
            return ref(tabs["supply"], f"{sup_tot}{sup_pos[key]}")
        return from_dict(use)(key, act)

    use_layout = ([(nat_cat, n, pname[n], use_formula) for n in ("Natural resource inputs", "Inputs of energy from renewable sources")]
                  + [(lab["products_transformation"], ("trans", p), pname[p], use_formula) for p in PRODUCTS]
                  + [(lab["products_end_use"], ("end", p), pname[p], use_formula) for p in PRODUCTS]
                  + [(lab["products_end_use"], "End-use of energy products for non-energy purposes",
                      pname["End-use of energy products for non-energy purposes"], use_formula)]
                  + [(res_cat, n, pname[n], use_formula) for n in ("Energy residuals from end-use", "Energy residuals from losses",
                                                                  "Residuals from end-use for non-energy purposes", "Energy from solid waste")])
    ws_use, use_col, use_tot = table_sheet("use", use_acts, use_layout)
    use_pos = fill_rows(ws_use, use_col, use_tot, use_layout, 8)

    # Tab 12: residuals by activity.
    # Onglet 12 : résidus par activité.
    rs = wb.create_sheet(tabs["residuals"])
    rs.sheet_properties.tabColor = TAB_COLOURS["table"]
    rs.column_dimensions["A"].width = 6
    rs.column_dimensions["B"].width = 50
    top_box(rs, lang, TX.PEFA_TABS["residuals"], TX.PEFA_STEPS["residuals"], TX.PEFA_NOTES["residuals"], 14, 170)
    header(rs["B6"], lab["product"])
    rs.merge_cells("B6:B7")
    for a, letter in res_col.items():
        header(rs[f"{letter}6"], act_names[a])
        header(rs[f"{letter}7"], a)
        rs[f"{letter}6"].alignment = Alignment(wrap_text=True, vertical="bottom", horizontal="center", text_rotation=90)
        rs.column_dimensions[letter].width = 12
    rs.row_dimensions[6].height = 90
    end_rows = [use_pos[("end", p)] for p in PRODUCTS]
    trans_rows = [use_pos[("trans", p)] for p in PRODUCTS]
    lines = {8: lab["end_use"], 9: lab["distribution_losses"], 10: lab["residual_end_use"], 11: lab["transformation_in"],
             12: lab["transformation_out"], 13: lab["residual_losses"]}
    for r, text in lines.items():
        rs.cell(r, 1, f"({r})").font = Font(bold=True)
        c = rs.cell(r, 2, text)
        c.font = Font(bold=r in (10, 13))
        c.alignment = Alignment(wrap_text=True)
    for a, letter in res_col.items():
        u = use_col[a]
        rs[f"{letter}8"] = f"=SUM({ref(tabs['use'], f'{u}{end_rows[0]}')}:{u}{end_rows[-1]})"
        rs[f"{letter}9"] = "=" + "+".join(distribution_losses[a]) if a in distribution_losses else None
        rs[f"{letter}10"] = f"={letter}8-{letter}9"
        rs[f"{letter}11"] = f"=SUM({ref(tabs['use'], f'{u}{trans_rows[0]}')}:{u}{trans_rows[-1]})"
        rs[f"{letter}12"] = "=" + "+".join(transformation_out[a]) if a in transformation_out else None
        rs[f"{letter}13"] = f"={letter}11-{letter}12+{letter}9"
        for r in range(8, 14):
            style(rs[f"{letter}{r}"], "result" if r in (10, 13) else ("special" if r in (9, 12) and rs[f"{letter}{r}"].value else None),
                  FMT_TJ, bold=r in (10, 13))
    rs.freeze_panes = "C8"

    # Tab 13: checks and the accounts in one screen.
    # Onglet 13 : contrôles et les comptes en un écran.
    ch = wb.create_sheet(tabs["checks"])
    ch.sheet_properties.tabColor = TAB_COLOURS["check"]
    for letter, w in zip("ABCDEFGHIJ", (46, 16, 16, 14, 14, 12, 12, 14, 14, 14)):
        ch.column_dimensions[letter].width = w
    top_box(ch, lang, TX.PEFA_TABS["checks"], TX.PEFA_STEPS["checks"], TX.PEFA_NOTES["checks"], 8, 150)
    hdr = 5
    for j, text in enumerate([lab["product"], lab["total_supply"], lab["total_use"], TX.pick(TX.W["difference"], lang) + " (TJ)",
                              lab["gap_ktoe"], TX.pick(TX.W["tolerance"], lang), TX.pick(TX.W["status"], lang)], start=1):
        header(ch.cell(hdr, j), text)
    ch.row_dimensions[hdr].height = 32

    def sup_total(key):
        return ref(tabs["supply"], f"{sup_tot}{sup_pos[key]}")

    def use_total(*keys_):
        return "+".join(ref(tabs["use"], f"{use_tot}{use_pos[k]}") for k in keys_)

    check_rows = [
        (pname["Natural resource inputs"], sup_total("Natural resource inputs"), use_total("Natural resource inputs"), 0.001),
        (pname["Inputs of energy from renewable sources"], sup_total("Inputs of energy from renewable sources"),
         use_total("Inputs of energy from renewable sources"), 0.001),
        (lab["oil_incl_non_energy"], sup_total(("prod", "Oil")),
         use_total(("trans", "Oil"), ("end", "Oil"), "End-use of energy products for non-energy purposes"), 5),
    ] + [(pname[p], sup_total(("prod", p)), use_total(("trans", p), ("end", p)), 5) for p in PRODUCTS[1:]] + [
        (pname[n], sup_total(n), use_total(n), 0.001) for n in ("Energy residuals from end-use", "Energy residuals from losses",
                                                                 "Residuals from end-use for non-energy purposes", "Energy from solid waste")
    ] + [(TX.pick(TX.W["total"], lang), ref(tabs["supply"], f"{sup_tot}{sup_pos['total']}"),
          ref(tabs["use"], f"{use_tot}{use_pos['total']}"), 5)]
    r = hdr + 1
    for text, s_ref, u_ref, tol in check_rows:
        ch.cell(r, 1, text).border = BOX
        style(ch.cell(r, 2, "=" + s_ref), fmt=FMT_TJ)
        style(ch.cell(r, 3, "=" + u_ref), fmt=FMT_TJ)
        style(ch.cell(r, 4, f"=B{r}-C{r}"), fmt=FMT_TJ)
        style(ch.cell(r, 5, f"=D{r}/{ref(tabs['tj'], f'${zc}$4')}"), fmt="0.000")
        style(ch.cell(r, 6, tol), "decision", "0.000")
        ch.cell(r, 7, status_formula(f"ABS(E{r})<=F{r}", lang)).border = BOX
        r += 1
    ch.cell(r, 1, lab["balance_check_tab"]).border = BOX
    n_cols = len(letters)
    ch.cell(r, 2, f'=COUNTIF({ref(tabs["check"], check_status_range)},"OK")').border = BOX
    ch.cell(r, 3, n_cols).border = BOX
    ch.cell(r, 7, status_formula(f"B{r}=C{r}", lang)).border = BOX
    status_rules(ch, f"G{hdr + 1}:G{r}", lang)
    last_check = r

    # The accounts in one screen.
    # Les comptes en un écran.
    r += 3
    ch.cell(r, 1, lab["glance"]).font = Font(bold=True, size=12)
    r += 1
    groups = [(lab["industries"], industries), (act_names["HH"], ["HH"]), (act_names["ROW"], ["ROW"]),
              (act_names["ACC"], ["ACC"]), (act_names["ENV"], ["ENV"])]
    cats = [(lab["natural_inputs"], ["Natural resource inputs", "Inputs of energy from renewable sources"]),
            (lab["energy_products"], [("prod", p) for p in PRODUCTS]),
            (lab["residuals"], ["Energy residuals from end-use", "Energy residuals from losses",
                                "Residuals from end-use for non-energy purposes", "Energy from solid waste"])]
    use_cats = [(lab["natural_inputs"], ["Natural resource inputs", "Inputs of energy from renewable sources"]),
                (lab["energy_products"], [(s, p) for s in ("trans", "end") for p in PRODUCTS]
                 + ["End-use of energy products for non-energy purposes"]),
                (lab["residuals"], ["Energy residuals from end-use", "Energy residuals from losses",
                                    "Residuals from end-use for non-energy purposes", "Energy from solid waste"])]
    for title_key, sheet, colmap, pos, cat_list, extra in ((TX.W["supply"], tabs["supply"], sup_col, sup_pos, cats, []),
                                                            (TX.W["use"], tabs["use"], use_col, use_pos, use_cats,
                                                             [(act_names["STATDIFF"], ["STATDIFF"])])):
        header(ch.cell(r, 1), TX.pick(title_key, lang))
        gs = groups + extra
        for j, (gname, _) in enumerate(gs, start=2):
            header(ch.cell(r, j), gname)
        header(ch.cell(r, 2 + len(gs)), TX.pick(TX.W["total"], lang))
        ch.row_dimensions[r].height = 32
        first = r + 1
        for cname, keys_ in cat_list:
            r += 1
            ch.cell(r, 1, cname).border = BOX
            for j, (_, acts_) in enumerate(gs, start=2):
                parts = []
                for k in keys_:
                    rr = pos[k]
                    letters_ = [colmap[a] for a in acts_ if a in colmap]
                    if len(letters_) > 1:
                        parts.append(f"SUM({ref(sheet, f'{letters_[0]}{rr}')}:{letters_[-1]}{rr})")
                    else:
                        parts.append(ref(sheet, f"{letters_[0]}{rr}"))
                style(ch.cell(r, j, "=" + "+".join(parts)), "result", FMT_TJ)
            style(ch.cell(r, 2 + len(gs), f"=SUM(B{r}:{col_letter(1 + len(gs))}{r})"), "result", FMT_TJ, bold=True)
        r += 1
        ch.cell(r, 1, TX.pick(TX.W["total"], lang)).font = Font(bold=True)
        for j in range(2, 3 + len(gs)):
            style(ch.cell(r, j, f"=SUM({col_letter(j)}{first}:{col_letter(j)}{r - 1})"), "result", FMT_TJ, bold=True)
        r += 3

    right_to_left(wb, lang, {tabs["balance"], tabs["sut"]})
    wb.active = 0
    path = FOLDER / lang / f"pefa-{YEAR}-step-by-step-{lang}.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    PEFA_POSITIONS[lang] = {"tabs": tabs, "sup_col": sup_col, "sup_pos": sup_pos, "use_col": use_col, "use_pos": use_pos,
                            "sup_tot": sup_tot, "use_tot": use_tot, "checks": (hdr + 1, last_check), "check_tab": (t_row, letters)}
    return path


PEFA_POSITIONS: dict = {}
AEA_POSITIONS: dict = {}


# ---------------------------------------------------------------------------
# AEA workbook.
# Classeur AEA.
# ---------------------------------------------------------------------------

SEA = "sea"
GWP = {"CO2": 1, "CH4": 28, "N2O": 265, "CO2bio": 1}
GASES = ["CO2", "CH4", "N2O", "F-gases"]


def category_label(code: str, names: dict[str, str]) -> str:
    parts = code.split(".")
    for k in range(len(parts), 0, -1):
        candidate = ".".join(parts[:k])
        if candidate in names:
            return names[candidate]
    return ""


def build_aea(lang: str) -> Path:
    tabs = {k: TX.pick(v, lang) for k, v in TX.AEA_TABS.items()}
    lab = {k: TX.pick(v, lang) for k, v in TX.AEA_LABELS.items()}
    act_names = labels("activities", lang)
    gas_names = labels("gases", lang)
    crt_names = labels("crt_categories", lang)
    activities = read_lookup("activities")["code"].to_list()
    industries = [a for a in activities if a not in ("HH", "ROW", "ACC", "ENV", "STATDIFF")]
    w_direct, w_key = TX.pick(TX.W["direct"], lang), TX.pick(TX.W["key"], lang)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    guide_sheet(wb, lang, TX.AEA_TABS, TX.AEA_TITLE, TX.AEA_INTRO, TX.AEA_STORY, TX.AEA_STEPS)

    # Tab 1: the Data sheet as received, with a column that reads its text values as numbers.
    # Onglet 1 : la feuille Data telle que reçue, avec une colonne qui lit ses valeurs texte comme nombres.
    crt_values = openpyxl.load_workbook(CRT_FILE, read_only=True, data_only=True)
    data_rows = list(crt_values["Data"].iter_rows(values_only=True))
    da = wb.create_sheet(tabs["data"])
    da.sheet_properties.tabColor = TAB_COLOURS["source"]
    for row in data_rows:
        da.append(list(row))
    n = len(data_rows)
    for j in range(1, 9):
        c = da.cell(1, j)
        c.font, c.fill = Font(bold=True), FILLS["source"]
    header(da["I1"], lab["number"])
    da["I1"].fill = PatternFill("solid", start_color="7030A0", end_color="7030A0")
    da["I1"].comment = Comment(TX.pick(TX.AEA_NOTES["data"][0], lang), AUTHOR)
    for r in range(2, n + 1):
        da[f"I{r}"] = f'=IFERROR(_xlfn.NUMBERVALUE(H{r},"."),0)'
        da[f"I{r}"].fill = FILLS["share"]
    for letter, w in zip("ABCDEFGHI", (70, 16, 12, 18, 18, 10, 8, 14, 16)):
        da.column_dimensions[letter].width = w
    da.auto_filter.ref = f"A1:I{n}"
    da.freeze_panes = "A2"

    # Tab 2: Summary2 as received (values).
    # Onglet 2 : Summary2 tel que reçu (valeurs).
    crt_styles = openpyxl.load_workbook(CRT_FILE, keep_vba=False)
    s2_src = crt_styles["Summary2"]
    crt_full_values = openpyxl.load_workbook(CRT_FILE, data_only=True)
    s2 = wb.create_sheet(tabs["summary2"])
    s2.sheet_properties.tabColor = TAB_COLOURS["source"]
    copy_sheet(s2_src, s2, values_only_from=crt_full_values["Summary2"])
    s2_rows = {}
    for r in range(1, s2_src.max_row + 1):
        text = clean(crt_full_values["Summary2"].cell(r, 2).value)
        if text:
            s2_rows[text.split(" ")[0].rstrip(".")] = r
    s2_total_row = next(r for r in range(1, s2_src.max_row + 1)
                        if str(crt_full_values["Summary2"].cell(r, 2).value or "").startswith("Total (net emissions)"))
    s2_head = next(r for r in range(1, 20) if str(crt_full_values["Summary2"].cell(r, 2).value or "").startswith("GREENHOUSE GAS SOURCE"))
    s2_cols = {clean(crt_full_values["Summary2"].cell(s2_head, j).value): col_letter(j) for j in range(3, 12)
               if crt_full_values["Summary2"].cell(s2_head, j).value}
    f_cols = [s2_cols[k] for k in s2_cols if k.split(" ")[0] in ("HFCs", "PFCs", "Unspecified", "SF6", "NF3")]
    total_col = s2_cols[next(k for k in s2_cols if k.startswith("Total"))]

    # Tab 3: the inventory as one list.
    # Onglet 3 : l'inventaire en une liste.
    inv = read_intermediate("ghg_inventory").filter(pl.col("year") == YEAR)
    iv = wb.create_sheet(tabs["inventory"])
    iv.sheet_properties.tabColor = TAB_COLOURS["prepare"]
    for letter, w in zip("ABCDEFGHIJKLMNO", (14, 48, 10, 14, 10, 16, 34, 3, 3, 3, 14, 16, 16, 16, 16)):
        iv.column_dimensions[letter].width = w
    top_box(iv, lang, TX.AEA_TABS["inventory"], TX.AEA_STEPS["inventory"], TX.AEA_NOTES["inventory"], 7, 120)
    header(iv["K4"], TX.pick(TX.W["gas"], lang))
    header(iv["L4"], TX.pick(TX.W["gwp"], lang))
    for i, (gas, v) in enumerate(GWP.items()):
        iv.cell(5 + i, 11, gas).border = BOX
        style(iv.cell(5 + i, 12, v), "decision", "0", bold=True)
    for j, text in enumerate([TX.pick(TX.W["code"], lang), TX.pick(TX.W["description"], lang), TX.pick(TX.W["gas"], lang),
                              TX.pick(TX.W["kt"], lang), TX.pick(TX.W["gwp"], lang), TX.pick(TX.W["unit_kt"], lang), lab["scope"]], start=1):
        header(iv.cell(7, j), text)
    scope_label = {"inventory": lab["inside"], "lulucf": lab["lulucf"], "memo": lab["memo"]}
    gas_order = {"CO2": 0, "CH4": 1, "N2O": 2, "F-gases": 3, "CO2bio": 4}
    blocks = []
    r = 8
    inv_rows = {}
    for scope in ("inventory", "lulucf", "memo"):
        part = (inv.filter(pl.col("scope") == scope)
                .with_columns(o=pl.col("gas").replace_strict(gas_order, return_dtype=pl.Int8)).sort("crt", "o"))
        iv.merge_cells(start_row=r, start_column=1, end_row=r, end_column=7)
        c = iv.cell(r, 1, scope_label[scope])
        c.font, c.fill = Font(bold=True, color="FFFFFF"), FILLS["header" if scope == "inventory" else "title"]
        if scope != "inventory":
            c.fill = PatternFill("solid", start_color="7F7F7F", end_color="7F7F7F")
        r += 1
        first = r
        for code, gas in part.select("crt", "gas").iter_rows():
            iv.cell(r, 1, code).border = BOX
            iv.cell(r, 2, category_label(code, crt_names)).border = BOX
            iv.cell(r, 3, gas).border = BOX
            if gas == "F-gases":
                srow = s2_rows[code[:3]]
                style(iv.cell(r, 6, f"=SUM({ref(tabs['summary2'], f'{f_cols[0]}{srow}')}:{f_cols[-1]}{srow})"), "source", FMT_KT)
                iv.cell(r, 6).comment = Comment(TX.pick(("Fluorinated gases are read in CO2 equivalent from Summary2.",
                                                         "Les gaz fluorés sont lus en équivalent CO2 dans Summary2.",
                                                         "تقرأ الغازات المفلورة بمكافئ CO2 من Summary2."), lang), AUTHOR)
            else:
                style(iv.cell(r, 4, f"=SUMIFS({ref(tabs['data'], '$I:$I')},{ref(tabs['data'], '$B:$B')},$A{r},"
                                    f"{ref(tabs['data'], '$C:$C')},\"emission\",{ref(tabs['data'], '$F:$F')},$C{r})"), fmt="#,##0.000000")
                style(iv.cell(r, 5, f"=VLOOKUP($C{r},$K$5:$L$8,2,FALSE)"), fmt="0")
                style(iv.cell(r, 6, f"=D{r}*E{r}"), "result", FMT_KT)
            style(iv.cell(r, 7, scope_label[scope]), wrap=False)
            inv_rows[(code, gas)] = r
            r += 1
        blocks.append((scope, first, r - 1))
        r += 1
    last_inv = r - 1
    # Totals by gas and scope.
    # Totaux par gaz et par champ.
    tr = 11
    iv.cell(tr, 11, lab["subtotals"]).font = Font(bold=True)
    header(iv.cell(tr + 1, 11), TX.pick(TX.W["gas"], lang))
    short = {"inventory": TX.pick(("Accounts", "Comptes", "الحسابات"), lang), "lulucf": "LULUCF",
             "memo": TX.pick(("Memo", "Mémoire", "تذكيري"), lang)}
    for j, scope in enumerate(("inventory", "lulucf", "memo"), start=12):
        header(iv.cell(tr + 1, j), short[scope])
    subtotal = {}
    for i, gas in enumerate(GASES + ["CO2bio"]):
        rr = tr + 2 + i
        iv.cell(rr, 11, gas).border = BOX
        for j, scope in enumerate(("inventory", "lulucf", "memo"), start=12):
            style(iv.cell(rr, j, f'=SUMIFS($F$8:$F${last_inv},$C$8:$C${last_inv},$K{rr},$G$8:$G${last_inv},"{scope_label[scope]}")'),
                  "result", FMT_KT)
            subtotal[(gas, scope)] = f"{col_letter(j)}{rr}"
    rr = tr + 2 + len(GASES) + 1
    iv.cell(rr, 11, TX.pick(TX.W["total"], lang)).font = Font(bold=True)
    for j, scope in enumerate(("inventory", "lulucf", "memo"), start=12):
        style(iv.cell(rr, j, f"=SUM({col_letter(j)}{tr + 2}:{col_letter(j)}{rr - 1})"), "result", FMT_KT, bold=True)
        subtotal[("total", scope)] = f"{col_letter(j)}{rr}"
    iv.freeze_panes = "A8"

    # Tab 4: rules of correspondence.
    # Onglet 4 : règles de correspondance.
    rules = read_lookup("crt_to_activities")
    ru = wb.create_sheet(tabs["rules"])
    ru.sheet_properties.tabColor = TAB_COLOURS["correspondence"]
    for letter, w in zip("ABCDEF", (14, 12, 40, 12, 22, 90)):
        ru.column_dimensions[letter].width = w
    top_box(ru, lang, TX.AEA_TABS["rules"], TX.AEA_STEPS["rules"], TX.AEA_NOTES["rules"], 6, 180)
    for j, text in enumerate([lab["prefix"], TX.pick(TX.W["code"], lang), TX.pick(TX.W["activity"], lang), lab["method"], lab["key"],
                              lab["why"]], start=1):
        header(ru.cell(6, j), text)
    key_names = {"Road": TX.pick(TX.W["road"], lang), "Commercial and public services": TX.pick(TX.W["services"], lang)}
    reason_col = {"en": "rationale_en", "fr": "rationale_fr"}.get(lang)
    for i, row in enumerate(rules.iter_rows(named=True)):
        rr = 7 + i
        ru.cell(rr, 1, row["prefix"])
        style(ru.cell(rr, 1), "decision", bold=True)
        act = row["activity"] or ""
        ru.cell(rr, 2, act).border = BOX
        ru.cell(rr, 3, act_names.get(act, lab["lulucf_col"] if act == "LULUCF" else "")).border = BOX
        method = w_key if row["method"] == "key" else w_direct
        style(ru.cell(rr, 4, method), "share" if row["method"] == "key" else None)
        ru.cell(rr, 5, key_names.get(row["key"] or "", "")).border = BOX
        if reason_col:
            why = row[reason_col]
        else:
            why = category_label(row["prefix"], crt_names)
            if row["method"] == "key":
                why += " ← " + key_names[row["key"]]
            elif act:
                why += " → " + (act_names.get(act) or lab["lulucf_col"])
        c = ru.cell(rr, 6, why)
        c.alignment, c.border = Alignment(wrap_text=True, vertical="top"), BOX
    last_rule = 6 + rules.height
    ru.freeze_panes = "A7"
    rule_range = f"{ref(tabs['rules'], '$A$7')}:$E${last_rule}"

    # Tab 5: the supply and use tables as received; tab 6: shares.
    # Onglet 5 : le TRE tel que reçu ; onglet 6 : parts.
    sut_wb = openpyxl.load_workbook(SUT_FILE)
    sut_src = sut_wb[f"{YEAR} C"]
    sut = wb.create_sheet(tabs["sut"])
    sut.sheet_properties.tabColor = TAB_COLOURS["source"]
    copy_sheet(sut_src, sut)
    sh = shares_sheet(wb, lang, tabs["shares"], tabs["sut"], sut_src, TX.AEA_TABS["shares"], TX.AEA_STEPS["shares"], TX.AEA_NOTES["shares"])
    sh_last = max(sh["totals"].values())

    # Tab 7: allocation with one formula.
    # Onglet 7 : attribution avec une seule formule.
    al = wb.create_sheet(tabs["allocation"])
    al.sheet_properties.tabColor = TAB_COLOURS["correspondence"]
    acts = industries + ["HH", "LULUCF"]
    first_act = 8
    act_col = {a: col_letter(first_act + i) for i, a in enumerate(acts)}
    tot_col = col_letter(first_act + len(acts))
    gap_col = col_letter(first_act + len(acts) + 1)
    top_box(al, lang, TX.AEA_TABS["allocation"], TX.AEA_STEPS["allocation"], TX.AEA_NOTES["allocation"], 20, 200,
            fmt={"tot": tot_col, "gap": gap_col})
    for letter, w in zip("ABCDEFG", (14, 9, 14, 12, 9, 10, 18)):
        al.column_dimensions[letter].width = w
    for j, text in enumerate([TX.pick(TX.W["code"], lang), TX.pick(TX.W["gas"], lang), lab["emissions"], lab["prefix"],
                              TX.pick(TX.W["activity"], lang), lab["method"], lab["key"]], start=1):
        header(al.cell(7, j), text)
        al.merge_cells(start_row=6, start_column=j, end_row=7, end_column=j)
        header(al.cell(6, j), text)
    for a, letter in act_col.items():
        header(al[f"{letter}6"], act_names.get(a, lab["lulucf_col"]))
        al[f"{letter}6"].alignment = Alignment(wrap_text=True, vertical="bottom", horizontal="center", text_rotation=90)
        header(al[f"{letter}7"], a)
        al.column_dimensions[letter].width = 12
    header(al[f"{tot_col}6"], lab["row_total"])
    header(al[f"{gap_col}6"], lab["row_gap"])
    al.merge_cells(f"{tot_col}6:{tot_col}7")
    al.merge_cells(f"{gap_col}6:{gap_col}7")
    al.column_dimensions[tot_col].width = 14
    al.column_dimensions[gap_col].width = 14
    al.row_dimensions[6].height = 110

    prefixes = rules["prefix"].to_list()

    def rule(code: str) -> str:
        covering = [p for p in prefixes if code == p or code.startswith(p + ".")]
        return max(covering, key=len)

    shares_tab = tabs["shares"]
    r = 8
    alloc_first = r
    for scope, first, last in blocks:
        if scope == "memo":
            continue
        for ir in range(first, last + 1):
            al.cell(r, 1, f"={ref(tabs['inventory'], f'A{ir}')}").border = BOX
            al.cell(r, 2, f"={ref(tabs['inventory'], f'C{ir}')}").border = BOX
            style(al.cell(r, 3, f"={ref(tabs['inventory'], f'F{ir}')}"), fmt=FMT_KT)
            r += 1
    # The rule of each row needs the code itself: read it back from the inventory rows.
    # La règle de chaque ligne a besoin du code lui-même : relu depuis les lignes de l'inventaire.
    inv_by_row = {v: k for k, v in inv_rows.items()}
    r = alloc_first
    for scope, first, last in blocks:
        if scope == "memo":
            continue
        for ir in range(first, last + 1):
            code, gas = inv_by_row[ir]
            style(al.cell(r, 4, rule(code)), "decision", bold=True)
            style(al.cell(r, 5, f'=IF(VLOOKUP($D{r},{rule_range},2,FALSE)="","",VLOOKUP($D{r},{rule_range},2,FALSE))'))
            style(al.cell(r, 6, f'=VLOOKUP($D{r},{rule_range},4,FALSE)'))
            style(al.cell(r, 7, f'=IF(VLOOKUP($D{r},{rule_range},5,FALSE)="","",VLOOKUP($D{r},{rule_range},5,FALSE))'))
            for a, letter in act_col.items():
                al[f"{letter}{r}"] = (f'=IF($F{r}="{w_key}",$C{r}*SUMIFS({ref(shares_tab, "$E$8")}:$E${sh_last},'
                                      f'{ref(shares_tab, "$A$8")}:$A${sh_last},$G{r},{ref(shares_tab, "$B$8")}:$B${sh_last},{letter}$7),'
                                      f'IF($E{r}={letter}$7,$C{r},0))')
                style(al[f"{letter}{r}"], fmt=FMT_KT, border=False)
            style(al[f"{tot_col}{r}"], "result", FMT_KT)
            al[f"{tot_col}{r}"] = f"=SUM({act_col[acts[0]]}{r}:{act_col[acts[-1]]}{r})"
            style(al[f"{gap_col}{r}"], fmt=FMT_KT)
            al[f"{gap_col}{r}"] = f"={tot_col}{r}-C{r}"
            r += 1
    alloc_last = r - 1
    al.cell(r, 1, TX.pick(TX.W["total"], lang)).font = Font(bold=True)
    for letter in ["C"] + list(act_col.values()) + [tot_col, gap_col]:
        style(al[f"{letter}{r}"], "result", FMT_KT, bold=True)
        al[f"{letter}{r}"] = f"=SUM({letter}{alloc_first}:{letter}{alloc_last})"
    alloc_total_row = r
    al.freeze_panes = "H8"

    # Tabs 8 and 9: OECD files as received.
    # Onglets 8 et 9 : fichiers de l'OCDE tels que reçus.
    def oecd_sheet(key: str, path: Path) -> tuple[str, dict]:
        ws = wb.create_sheet(tabs[key])
        ws.sheet_properties.tabColor = TAB_COLOURS["source"]
        table = pl.read_csv(path, infer_schema_length=0)
        ws.append(table.columns)
        for row in table.iter_rows():
            out = []
            for name, v in zip(table.columns, row):
                if v is None or v == "":
                    out.append(None)
                elif name in ("OBS_VALUE", "UNIT_MULT", "DECIMALS", "REF_AREA_Mapped") or (name == "TIME_PERIOD" and v.isdigit()):
                    try:
                        out.append(float(v) if "." in v or "e" in v.lower() else int(v))
                    except ValueError:
                        out.append(v)
                else:
                    out.append(v)
            ws.append(out)
        for j in range(1, len(table.columns) + 1):
            c = ws.cell(1, j)
            c.font, c.fill = Font(bold=True), FILLS["source"]
            ws.column_dimensions[col_letter(j)].width = 16
        ws.auto_filter.ref = f"A1:{col_letter(len(table.columns))}{table.height + 1}"
        ws.freeze_panes = "A2"
        ws["A1"].comment = Comment(TX.pick(TX.AEA_STEPS[key], lang), AUTHOR)
        return ws.title, {name: col_letter(j) for j, name in enumerate(table.columns, start=1)}

    air_name, air_cols = oecd_sheet("air", OECD_AIR)
    sea_name, sea_cols = oecd_sheet("sea", OECD_SEA)

    def oecd_sum(sheet: str, cols_: dict, criteria: dict) -> str:
        parts = [ref(sheet, f"${cols_['OBS_VALUE']}:${cols_['OBS_VALUE']}")]
        for k, v in criteria.items():
            parts += [ref(sheet, f"${cols_[k]}:${cols_[k]}"), v]
        return f"SUMIFS({','.join(parts)})/1000"

    # Tab 10: residence adjustments.
    # Onglet 10 : ajustements de résidence.
    re_ = wb.create_sheet(tabs["residence"])
    re_.sheet_properties.tabColor = TAB_COLOURS["prepare"]
    for letter, w in zip("ABCDEF", (30, 20, 20, 16, 18, 20)):
        re_.column_dimensions[letter].width = w
    top_box(re_, lang, TX.AEA_TABS["residence"], TX.AEA_STEPS["residence"], TX.AEA_NOTES["residence"], 6, 140)

    def inv_sum(code: str, gas_cell: str) -> str:
        return (f"SUMIFS({ref(tabs['inventory'], '$F$8')}:$F${last_inv},{ref(tabs['inventory'], '$A$8')}:$A${last_inv},\"{code}\","
                f"{ref(tabs['inventory'], '$C$8')}:$C${last_inv},{gas_cell},{ref(tabs['inventory'], '$G$8')}:$G${last_inv},\"{lab['inside']}\")")

    def block_title(row: int, text: str) -> None:
        re_.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        c = re_.cell(row, 1, text)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), FILLS["title"]

    adj = {}
    # Domestic flights.
    block_title(7, lab["air_domestic"] + " (1.A.3.a, RES_DOM_IN)")
    for j, text in enumerate([TX.pick(TX.W["gas"], lang), lab["inventory_value"], lab["oecd_value"], lab["gap"], lab["to_49"], lab["nrt"]], start=1):
        header(re_.cell(8, j), text)
    re_.row_dimensions[8].height = 32
    for i, gas in enumerate(GASES[:3]):
        rr = 9 + i
        re_.cell(rr, 1, gas).border = BOX
        style(re_.cell(rr, 2, "=" + inv_sum("1.A.3.a", f"$A{rr}")), fmt=FMT_KT)
        style(re_.cell(rr, 3, "=" + oecd_sum(air_name, air_cols, {"POLLUTANT": f"$A{rr}", "FREQ": '"A"', "FLIGHT_TYPE": '"_T"',
                                                                  "EMISSIONS_SOURCE": '"RES_DOM_IN"', "TIME_PERIOD": str(YEAR)})), "source", FMT_KT)
        style(re_.cell(rr, 4, f"=C{rr}-B{rr}"), fmt=FMT_KT)
        style(re_.cell(rr, 5, f"=D{rr}"), "result", FMT_KT)
        style(re_.cell(rr, 6, f"=IF(D{rr}<0,-D{rr},0)"), "result", FMT_KT)
        adj[("dom", gas)] = rr
    # Tunisian carriers abroad.
    block_title(13, lab["air_abroad"])
    header(re_.cell(14, 1), lab["source"])
    header(re_.cell(14, 2), TX.pick(TX.W["unit_kt"], lang) + " (CO2)")
    sources = ["RES_DOM_OUT", "RES_INT_FROM", "RES_INT_TO", "RES_INT_OUT"]
    for i, s in enumerate(sources):
        rr = 15 + i
        re_.cell(rr, 1, s).border = BOX
        style(re_.cell(rr, 2, "=" + oecd_sum(air_name, air_cols, {"POLLUTANT": '"CO2"', "FREQ": '"A"', "FLIGHT_TYPE": '"_T"',
                                                                  "EMISSIONS_SOURCE": f'"{s}"', "TIME_PERIOD": str(YEAR)})), "source", FMT_KT)
    abroad_row = 15 + len(sources)
    re_.cell(abroad_row, 1, lab["nra"]).font = Font(bold=True)
    style(re_.cell(abroad_row, 2, f"=SUM(B15:B{abroad_row - 1})"), "result", FMT_KT, bold=True)
    # Tunisian ships.
    sea_title = abroad_row + 2
    block_title(sea_title, lab["sea"] + " (1.A.3.d, ALL_VESSELS)")
    for j, text in enumerate([TX.pick(TX.W["gas"], lang), lab["inventory_value"], lab["oecd_value"], lab["gap"], lab["to_49"], lab["nrt"]], start=1):
        header(re_.cell(sea_title + 1, j), text)
    re_.row_dimensions[sea_title + 1].height = 32
    for i, gas in enumerate(GASES[:3]):
        rr = sea_title + 2 + i
        re_.cell(rr, 1, gas).border = BOX
        style(re_.cell(rr, 2, "=" + inv_sum("1.A.3.d", f"$A{rr}")), fmt=FMT_KT)
        style(re_.cell(rr, 3, "=" + oecd_sum(sea_name, sea_cols, {"POLLUTANT": f"$A{rr}", "FREQ": '"A"', "VESSEL": '"ALL_VESSELS"',
                                                                  "TIME_PERIOD": str(YEAR)})), "source", FMT_KT)
        style(re_.cell(rr, 4, f"=C{rr}-B{rr}"), fmt=FMT_KT)
        style(re_.cell(rr, 5, f"=D{rr}"), "result", FMT_KT)
        style(re_.cell(rr, 6, f"=IF(D{rr}<0,-D{rr},0)"), "result", FMT_KT)
        adj[(SEA, gas)] = rr
    # Total adjustment of industry 49.
    sum_title = sea_title + 6
    block_title(sum_title, lab["adjust_total"])
    header(re_.cell(sum_title + 1, 1), TX.pick(TX.W["gas"], lang))
    header(re_.cell(sum_title + 1, 2), lab["to_49"])
    for i, gas in enumerate(GASES[:3]):
        rr = sum_title + 2 + i
        re_.cell(rr, 1, gas).border = BOX
        abroad = f"+B{abroad_row}" if gas == "CO2" else ""
        style(re_.cell(rr, 2, f"=E{adj[('dom', gas)]}+E{adj[(SEA, gas)]}{abroad}"), "result", FMT_KT, bold=True)
        adj[("total", gas)] = rr

    # Tab 11: the air emissions account and the bridge table.
    # Onglet 11 : le compte des émissions atmosphériques et le tableau de passage.
    ae = wb.create_sheet(tabs["aea"])
    ae.sheet_properties.tabColor = TAB_COLOURS["table"]
    top_box(ae, lang, TX.AEA_TABS["aea"], TX.AEA_STEPS["aea"], TX.AEA_NOTES["aea"], 14, 170)
    ae.column_dimensions["A"].width = 12
    ae.column_dimensions["B"].width = 44
    aea_acts = industries + ["HH"]
    aea_col = {a: col_letter(3 + i) for i, a in enumerate(aea_acts)}
    aea_tot = col_letter(3 + len(aea_acts))
    header(ae["A6"], TX.pick(TX.W["gas"], lang))
    header(ae["B6"], TX.pick(TX.W["description"], lang))
    ae.merge_cells("A6:A7")
    ae.merge_cells("B6:B7")
    for a, letter in aea_col.items():
        header(ae[f"{letter}6"], act_names[a])
        ae[f"{letter}6"].alignment = Alignment(wrap_text=True, vertical="bottom", horizontal="center", text_rotation=90)
        header(ae[f"{letter}7"], a)
        ae.column_dimensions[letter].width = 11
    header(ae[f"{aea_tot}6"], TX.pick(TX.W["total"], lang))
    ae.merge_cells(f"{aea_tot}6:{aea_tot}7")
    ae.column_dimensions[aea_tot].width = 14
    ae.row_dimensions[6].height = 110
    gas_rows = {}
    for i, gas in enumerate(GASES):
        rr = 8 + i
        ae.cell(rr, 1, gas).border = BOX
        ae.cell(rr, 2, gas_names[gas]).border = BOX
        for a, letter in aea_col.items():
            al_letter = act_col[a]
            f = (f"=SUMIF({ref(tabs['allocation'], f'$B${alloc_first}')}:$B${alloc_last},$A{rr},"
                 f"{ref(tabs['allocation'], f'{al_letter}${alloc_first}')}:{al_letter}${alloc_last})")
            if a == "49" and gas in GASES[:3]:
                f += "+" + ref(tabs["residence"], f"B{adj[('total', gas)]}")
            style(ae[f"{letter}{rr}"], "special" if a == "49" and gas in GASES[:3] else None, FMT_KT)
            ae[f"{letter}{rr}"] = f
        style(ae[f"{aea_tot}{rr}"], "result", FMT_KT, bold=True)
        ae[f"{aea_tot}{rr}"] = f"=SUM(C{rr}:{aea_col[aea_acts[-1]]}{rr})"
        gas_rows[gas] = rr
    ghg_row = 8 + len(GASES)
    ae.cell(ghg_row, 1, "GHG").font = Font(bold=True)
    ae.cell(ghg_row, 2, gas_names["GHG"]).font = Font(bold=True)
    for letter in list(aea_col.values()) + [aea_tot]:
        style(ae[f"{letter}{ghg_row}"], "result", FMT_KT, bold=True)
        ae[f"{letter}{ghg_row}"] = f"=SUM({letter}8:{letter}{ghg_row - 1})"
    ae.freeze_panes = "C8"
    # Bridge.
    br = ghg_row + 3
    ae.merge_cells(start_row=br, start_column=1, end_row=br, end_column=7)
    c = ae.cell(br, 1, lab["bridge"])
    c.font, c.fill = Font(bold=True, color="FFFFFF"), FILLS["title"]
    header(ae.cell(br + 1, 2), "")
    bridge_gases = GASES + ["GHG"]
    for j, gas in enumerate(bridge_gases, start=3):
        header(ae.cell(br + 1, j), gas)
    inv_ref = lambda gas, scope: ref(tabs["inventory"], subtotal[(gas, scope)])  # noqa: E731
    lines = [("inv_with_lulucf", lambda gas, rr: f"={inv_ref(gas, 'inventory')}+{inv_ref(gas, 'lulucf')}"),
             ("minus_lulucf", lambda gas, rr: f"=-{inv_ref(gas, 'lulucf')}"),
             ("inv_without", lambda gas, rr: f"={col}{rr - 2}+{col}{rr - 1}"),
             ("plus_nra_air", lambda gas, rr: f"={ref(tabs['residence'], f'B{abroad_row}')}" if gas == "CO2" else "=0"),
             ("plus_sea", lambda gas, rr: f"=MAX({ref(tabs['residence'], f'D{adj[(SEA, gas)]}')},0)"
              if gas in GASES[:3] else "=0"),
             ("minus_nrt", lambda gas, rr: f"=-{ref(tabs['residence'], f'F{adj[('dom', gas)]}')}-{ref(tabs['residence'], f'F{adj[(SEA, gas)]}')}"
              if gas in GASES[:3] else "=0"),
             ("aea_total", lambda gas, rr: f"=SUM({col}{rr - 4}:{col}{rr - 1})"),
             ("sum_activities", lambda gas, rr: f"={aea_tot}{gas_rows.get(gas, ghg_row)}"),
             ("difference", lambda gas, rr: f"={col}{rr - 2}-{col}{rr - 1}")]
    bridge_rows = {}
    for i, (key, fn) in enumerate(lines):
        rr = br + 2 + i
        text = TX.pick(TX.W["difference"], lang) if key == "difference" else lab[key]
        ae.cell(rr, 2, text).font = Font(bold=key in ("inv_without", "aea_total"))
        ae.cell(rr, 2).data_type = "s"
        ae.cell(rr, 2).border = BOX
        for j, gas in enumerate(bridge_gases, start=3):
            col = col_letter(j)
            if gas == "GHG":
                f = f"=SUM(C{rr}:{col_letter(j - 1)}{rr})"
            else:
                f = fn(gas, rr)
            style(ae.cell(rr, j, f), "result" if key in ("inv_without", "aea_total") else None, FMT_KT, bold=key in ("inv_without", "aea_total"))
        bridge_rows[key] = rr

    # Tab 12: checks.
    # Onglet 12 : contrôles.
    ck = wb.create_sheet(tabs["checks"])
    ck.sheet_properties.tabColor = TAB_COLOURS["check"]
    for letter, w in zip("ABCDE", (60, 16, 16, 14, 14)):
        ck.column_dimensions[letter].width = w
    top_box(ck, lang, TX.AEA_TABS["checks"], TX.AEA_STEPS["checks"], TX.AEA_NOTES["checks"], 5, 140)
    for j, text in enumerate([TX.pick(TX.W["description"], lang), lab["value"], lab["expected"], TX.pick(TX.W["tolerance"], lang),
                              TX.pick(TX.W["status"], lang)], start=1):
        header(ck.cell(5, j), text)
    n2o_row = inv_rows.get(("1.B.2.b.ii", "N2O"))
    checks = [
        (lab["allocation_conserves"], f"=SUMPRODUCT(ABS({ref(tabs['allocation'], f'{gap_col}{alloc_first}')}:{gap_col}{alloc_last}))", "0", 1e-6),
        (lab["shares_100"] + f" ({TX.pick(TX.W['road'], lang)})", f"={ref(tabs['shares'], f'E{sh['totals']['road']}')}", "1", 1e-9),
        (lab["shares_100"] + f" ({TX.pick(TX.W['services'], lang)})", f"={ref(tabs['shares'], f'E{sh['totals']['services']}')}", "1", 1e-9),
        (lab["bridge_equals"], f"={ref(tabs['aea'], f'G{bridge_rows['difference']}')}", "0", 1e-6),
        (lab["vs_summary2"], f"={ref(tabs['aea'], f'G{bridge_rows['inv_with_lulucf']}')}-{ref(tabs['summary2'], f'{total_col}{s2_total_row}')}",
         f"={ref(tabs['inventory'], f'F{n2o_row}')}" if n2o_row else "0", 0.01),
    ]
    for i, (text, value_f, expected, tol) in enumerate(checks):
        rr = 6 + i
        c = ck.cell(rr, 1, text)
        c.alignment, c.border = Alignment(wrap_text=True), BOX
        style(ck.cell(rr, 2, value_f), fmt="#,##0.000000")
        style(ck.cell(rr, 3, f"={expected.lstrip('=')}" if expected.startswith("=") else float(expected)), fmt="#,##0.000000")
        style(ck.cell(rr, 4, tol), "decision", "0.0E+0")
        ck.cell(rr, 5, status_formula(f"ABS(B{rr}-C{rr})<=D{rr}", lang)).border = BOX
    if n2o_row:
        ck.cell(6 + len(checks), 1, "• " + lab["known_gap"]).font = Font(italic=True)
    status_rules(ck, f"E6:E{5 + len(checks)}", lang)

    right_to_left(wb, lang, {tabs["data"], tabs["summary2"], tabs["sut"], tabs["air"], tabs["sea"]})
    wb.active = 0
    path = FOLDER / lang / f"aea-{YEAR}-step-by-step-{lang}.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    AEA_POSITIONS[lang] = {"tabs": tabs, "aea_col": aea_col, "gas_rows": gas_rows, "ghg_row": ghg_row, "aea_tot": aea_tot,
                           "bridge_rows": bridge_rows, "checks": (6, 5 + len(checks)), "act_col": act_col,
                           "alloc_total_row": alloc_total_row}
    return path


# ---------------------------------------------------------------------------
# Recalculation with LibreOffice and comparison with the published accounts.
# Recalcul avec LibreOffice et comparaison avec les comptes publiés.
# ---------------------------------------------------------------------------

def recalculate(path: Path) -> bool:
    """Open and save the workbook with LibreOffice so that it stores the values of its formulas."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        log("LibreOffice not found: workbooks are saved without computed values (Excel computes them on opening)")
        return False
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([soffice, f"-env:UserInstallation=file://{tmp}/profile", "--headless", "--calc", "--convert-to",
                        "xlsx:Calc MS Excel 2007 XML", "--outdir", tmp, str(path)], check=True, capture_output=True, timeout=600)
        shutil.copy(Path(tmp) / path.name, path)
    return True


def read_values(path: Path) -> openpyxl.Workbook:
    return openpyxl.load_workbook(path, data_only=True)


def compare_pefa(path: Path, lang: str) -> tuple[float, int]:
    """Largest gap (TJ) between the workbook tables and the published PEFA of 2022, and the number of failed checks."""
    pos = PEFA_POSITIONS[lang]
    wb = read_values(path)
    published = (read_intermediate("pefa").filter(pl.col("year") == YEAR)
                 .with_columns(pl.col("level2").fill_null("")))
    level2 = {"prod": "Production of energy products by SIEC class:", "trans": "Transformation of energy products by SIEC class:",
              "end": "End-use of energy products by SIEC class:"}
    worst = 0.0
    for quadrant, sheet, colmap, positions in (("Supply", pos["tabs"]["supply"], pos["sup_col"], pos["sup_pos"]),
                                               ("Use", pos["tabs"]["use"], pos["use_col"], pos["use_pos"])):
        ws = wb[sheet]
        for key, row in positions.items():
            if key == "total":
                continue
            if isinstance(key, tuple):
                lv2, product = level2[key[0]], key[1]
            else:
                lv2 = "End-use of energy products by SIEC class:" if key == "End-use of energy products for non-energy purposes" else ""
                product = key
            for act, letter in colmap.items():
                got = ws[f"{letter}{row}"].value or 0.0
                expected = published.filter(pl.col("quadrant") == quadrant, pl.col("level2") == lv2, pl.col("product") == product,
                                            pl.col("activity") == act)["tj"].sum()
                worst = max(worst, abs(got - expected))
    first, last = pos["checks"]
    statuses = [wb[pos["tabs"]["checks"]][f"G{r}"].value for r in range(first, last + 1)]
    return worst, sum(1 for s in statuses if s != "OK")


def compare_aea(path: Path, lang: str) -> tuple[float, int]:
    """Largest gap (kt CO2 eq) between the workbook account and the published AEA of 2022, and the number of failed checks."""
    pos = AEA_POSITIONS[lang]
    wb = read_values(path)
    ws = wb[pos["tabs"]["aea"]]
    published = read_intermediate("aea").filter(pl.col("year") == YEAR)
    worst = 0.0
    for gas, row in list(pos["gas_rows"].items()) + [("GHG", pos["ghg_row"])]:
        for act, letter in pos["aea_col"].items():
            got = ws[f"{letter}{row}"].value or 0.0
            expected = published.filter(pl.col("gas") == gas, pl.col("activity") == act)["kt_co2_eq"].sum()
            worst = max(worst, abs(got - expected))
        got = ws[f"{pos['aea_tot']}{row}"].value or 0.0
        expected = published.filter(pl.col("gas") == gas, pl.col("activity") == "AEA-TOTAL")["kt_co2_eq"].sum()
        worst = max(worst, abs(got - expected))
    first, last = pos["checks"]
    statuses = [wb[pos["tabs"]["checks"]][f"E{r}"].value for r in range(first, last + 1)]
    return worst, sum(1 for s in statuses if s != "OK")


def main() -> None:
    checks = Checks(SCRIPT)
    for lang in LANGUAGES:
        pefa_path = build_pefa(lang)
        aea_path = build_aea(lang)
        log(f"wrote {pefa_path.name} and {aea_path.name}")
        if recalculate(pefa_path) and recalculate(aea_path):
            gap, failed = compare_pefa(pefa_path, lang)
            checks.add(f"pefa_{lang}_equals_published", gap, 1e-6, "TJ", f"PEFA workbook ({lang}) against the published accounts of {YEAR}")
            checks.add(f"pefa_{lang}_checks_ok", failed, 0, "checks", f"Checks of the PEFA workbook ({lang}) that are not OK")
            gap, failed = compare_aea(aea_path, lang)
            checks.add(f"aea_{lang}_equals_published", gap, 1e-6, "kt CO2 eq", f"AEA workbook ({lang}) against the published accounts of {YEAR}")
            checks.add(f"aea_{lang}_checks_ok", failed, 0, "checks", f"Checks of the AEA workbook ({lang}) that are not OK")
    checks.save()


if __name__ == "__main__":
    main()
