"""Compile an alternative air emissions account with allocation factors from the supply and use tables.

Why    : the main compilation (scripts 21 and 22) assigns most inventory categories to a single
         industry and splits road transport and the tertiary sector with physical keys of the
         energy accounts. An alternative, inventory-first method derives an allocation factor
         for every category from the monetary supply and use tables, guided by the Eurostat
         correspondence between CRT categories and activities and by the evidence of the
         National Inventory Document (NID) on national processes and operators. Compiling both
         shows how much the results depend on the allocation method. The main accounts are not
         changed: this script only reads their inputs and writes tables of its own.
Inputs : data/intermediate/ghg_inventory.parquet (script 20), sut.parquet (script 03),
         conversion_matrix.parquet and aea.parquet (scripts 21 and 22, for the comparison)
         data/lookups/crt_allocation_rules.csv, household_purposes.csv, nid_code_review.csv, activities.csv
         imf-tools/i2a/I2A.xlsm and I2A_Data (through scripts/imf_tools.py)
Outputs: data/intermediate/alt_output_matrix.parquet      constructed product-by-industry output (diagonal)
         data/intermediate/alt_conversion_matrix.parquet  year, tool_code, activity, factor, prefix, driver, products
         data/intermediate/alt_aea.parquet                year, gas, source, activity, kt_co2_eq
         data/intermediate/alt_comparison.parquet         emissions by activity under both methods
         data/intermediate/alt_source_changes.parquet     categories whose allocation differs, by activity
         data/intermediate/alt_code_review.parquet        NID code-label findings against the CRT codes used
         data/outputs/checks/25_alternative_allocation.csv
Method : (1) the supply table of Tunisia gives output by product only, and product and industry
         codes are the same 24 codes, so output by product and industry is built as a diagonal
         matrix from the output of each industry; (2) each tool code takes the rule with the
         longest matching prefix in crt_allocation_rules.csv; (3) an "output" rule shares the
         category among the industries that produce the selected products, in proportion to
         their output; an "ic" rule takes the complete row of intermediate consumption of the
         selected products across all 24 industries and, when the rule names a household
         purpose, adds household final consumption of the same products under one common
         denominator; a "household" rule gives the category to one household purpose;
         (4) households are split by purpose: housing and heating (HH04), transport (HH07) and
         other (HH-NS); (5) the inventory is allocated with these factors by the same explicit
         I2A layer as script 22, with OECD residence adjustments, and the tool itself is run as
         a reference.
Run    : uv run python scripts/aea/25_alternative_allocation.py

Compte alternatif des émissions atmosphériques, avec des facteurs de répartition tirés des
tableaux des ressources et des emplois. Chaque catégorie CRT reçoit un facteur calculé à
partir de la production (matrice diagonale reconstruite) ou de la ligne complète de
consommation intermédiaire des produits retenus, avec la consommation des ménages dans un
même dénominateur quand la règle le prévoit. Les ménages sont ventilés par fonction
(logement HH04, transport HH07, autres HH-NS). Les comptes principaux ne sont pas modifiés.
"""

import importlib.util
import sys
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import imf_tools  # noqa: E402
from common import HOUSEHOLDS, PSEUDO_ACTIVITIES, Checks, log, read_intermediate, read_lookup, write_intermediate  # noqa: E402

SCRIPT = "25_alternative_allocation"
HERE = Path(__file__).resolve().parent


def explicit_layer():
    """The explicit I2A layer of script 22, loaded without running it."""
    spec = importlib.util.spec_from_file_location("compile_aea", HERE / "22_compile_aea_tables.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sut_drivers(sut: pl.DataFrame, industries: list[str]) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Output by industry (diagonal matrix), intermediate consumption by product and industry, household consumption by product."""
    output = (sut.filter(pl.col("block") == "value_added", pl.col("row") == "P1", pl.col("column").is_in(industries))
              .select("year", product="column", industry="column", value="value"))
    ic = (sut.filter(pl.col("block") == "use", pl.col("column").is_in(industries), pl.col("row") != "TOTAL")
          .select("year", product="row", industry="column", value="value"))
    hfce = (sut.filter(pl.col("block") == "use", pl.col("column") == "P3_HH", pl.col("row") != "TOTAL")
            .select("year", product="row", value="value"))
    return output, ic, hfce


def main() -> pl.DataFrame:
    inventory = read_intermediate("ghg_inventory")
    sut = read_intermediate("sut")
    rules = read_lookup("crt_allocation_rules").with_columns(pl.col("products").cast(pl.String))
    activities = read_lookup("activities")
    purposes = read_lookup("household_purposes")
    review = read_lookup("nid_code_review")
    industries = [c for c in activities["code"] if c not in PSEUDO_ACTIVITIES and c != HOUSEHOLDS]
    years = sorted(inventory["year"].unique().to_list())
    checks = Checks(SCRIPT)
    i2a = explicit_layer()

    # (0) Code-label gate: codes that the NID review marks as wrong must not appear in the CRT tables used.
    # (0) Contrôle des codes : les codes que la revue du NID juge erronés ne doivent pas figurer dans les tableaux CRT utilisés.
    used = set(inventory["crt"].unique())
    code_review = review.with_columns(
        report_code_in_crt=pl.col("report_code").is_in(list(used)),
        canonical_in_crt=pl.col("canonical_code").map_elements(lambda c: any(u == c or u.startswith(c + ".") for u in used), return_dtype=pl.Boolean))
    write_intermediate(code_review, "alt_code_review")
    checks.add("no_legacy_codes", code_review.filter(pl.col("status") == "correct", pl.col("report_code_in_crt")).height, 0, "codes",
               "Codes that the NID review marks for correction and that appear in the CRT tables")

    # (1) Drivers from the supply and use tables, and the constructed output matrix.
    # (1) Inducteurs tirés des TRE, et la matrice de production reconstruite.
    output, ic, hfce = sut_drivers(sut, industries)
    write_intermediate(output, "alt_output_matrix")
    product_output = (sut.filter(pl.col("block") == "supply", pl.col("column") == "P1", pl.col("row").is_in(industries))
                      .select("year", industry="row", product_p1="value"))
    gap = output.join(product_output, on=["year", "industry"], how="full", coalesce=True).with_columns(pl.col("value", "product_p1").fill_null(0))
    checks.add("output_matrix_total", (gap["value"].sum() - output["value"].sum()), 1e-6, "million TND",
               "The diagonal output matrix keeps the output vector of industries")
    log(f"industry output against product output: largest gap {(gap['value'] - gap['product_p1']).abs().max():.1f} million TND (information)")

    # (2) The rule of each tool code: the longest prefix that covers it.
    # (2) La règle de chaque code : le préfixe le plus long qui le couvre.
    prefixes = rules["prefix"].to_list()

    def rule(code: str) -> str | None:
        code = code.rstrip(".")
        covering = [p for p in prefixes if code == p or code.startswith(p + ".")]
        return max(covering, key=len) if covering else None

    ranges = imf_tools.i2a_ranges()
    oecd_codes = [r[1] for r in ranges["CRT"][1:] if r[11] in ("Domestic Aviation", "Domestic Navigation")]
    scoped = inventory.filter(pl.col("scope") != "memo")
    codes = (pl.concat([scoped.select("tool_code"), pl.DataFrame({"tool_code": oecd_codes})]).unique()
             .with_columns(prefix=pl.col("tool_code").map_elements(rule, return_dtype=pl.String))
             .join(rules, on="prefix", how="left"))
    checks.add("all_codes_have_rule", codes["prefix"].null_count(), 0, "codes", "Tool codes without a rule in crt_allocation_rules.csv")

    # (3) Factors by year: industry values and household values share one denominator.
    # (3) Facteurs par année : les valeurs des branches et des ménages partagent un même dénominateur.
    selected = (codes.select("tool_code", "prefix", "driver", "household", product=pl.col("products").str.split(";"))
                .explode("product"))
    by_output = (selected.filter(pl.col("driver") == "output")
                 .join(output, on="product").select("year", "tool_code", activity="industry", value="value"))
    by_ic = (selected.filter(pl.col("driver") == "ic")
             .join(ic, on="product").select("year", "tool_code", activity="industry", value="value"))
    by_household = (selected.filter(pl.col("driver") == "ic", pl.col("household").is_not_null())
                    .join(hfce, on="product").select("year", "tool_code", activity="household", value="value"))
    year_table = pl.DataFrame({"year": years}, schema={"year": pl.Int16})
    whole = (codes.filter(pl.col("driver").is_in(["household", "lulucf"]))
             .with_columns(activity=pl.when(pl.col("driver") == "lulucf").then(pl.lit("LULUCF")).otherwise(pl.col("household")))
             .join(year_table, how="cross").select("year", "tool_code", "activity", value=pl.lit(1.0)))
    values = (pl.concat([by_output, by_ic, by_household, whole]).filter(pl.col("year").is_in(years))
              .group_by("year", "tool_code", "activity").agg(pl.col("value").sum()))
    denominators = values.group_by("year", "tool_code").agg(denominator=pl.col("value").sum())
    checks.add("positive_denominators", denominators.filter(pl.col("denominator") <= 0).height, 0, "codes",
               "Category-years whose driver total is not positive")
    checks.add("no_negative_values", values.filter(pl.col("value") < 0).height, 0, "cells", "Negative driver values (none expected)")
    matrix = (values.join(denominators, on=["year", "tool_code"])
              .with_columns(factor=pl.col("value") / pl.col("denominator"))
              .filter(pl.col("factor") != 0)
              .join(codes.select("tool_code", "prefix", "driver", "products", "household"), on="tool_code")
              .select("year", "tool_code", "activity", "factor", "value", "prefix", "driver", "products", "household")
              .sort("year", "tool_code", "activity"))
    sums = matrix.group_by("year", "tool_code").agg(pl.col("factor").sum())
    missing = codes.join(year_table, how="cross").join(sums, on=["year", "tool_code"], how="anti")
    checks.add("every_code_every_year", missing.height, 0, "code-years", "Tool codes without factors in a year")
    checks.add("factors_sum_to_one", (sums["factor"] - 1).abs().max(), 1e-9, "share", "Factors of each code add up to one")
    write_intermediate(matrix, "alt_conversion_matrix")

    # (4)-(5) The accounts with the alternative matrix: explicit layer and tool, with OECD data.
    # (4)-(5) Les comptes avec la matrice alternative : couche explicite et outil, avec les données de l'OCDE.
    names = dict(activities.select("code", "en").iter_rows()) | dict(purposes.select("code", "en").iter_rows())
    recipients = industries + purposes["code"].to_list()
    matrix_columns = recipients + ["LULUCF"]
    header, *default_rows = ranges["Activity"]
    start = next(i for i, r in enumerate(default_rows) if r[0] == "AEA-TOTAL")
    activity_block = [header] + [[c, names[c]] + [None] * (len(header) - 2) for c in recipients] + default_rows[start:]
    oecd = imf_tools.oecd_ranges()
    results, worst = [], 0.0
    for year in years:
        wide = (matrix.filter(pl.col("year") == year)
                .pivot("activity", index="tool_code", values="factor", aggregate_function="sum").fill_null(0).sort("tool_code"))
        block = [["POLLUTANT", "Level", "Source_Code", "Source_Description", "Check"] + matrix_columns]
        for r in wide.iter_rows(named=True):
            block.append([None, None, r["tool_code"], i2a.DESCRIPTIONS.get(r["tool_code"]), 100.0]
                         + [100.0 * float(r.get(c) or 0.0) for c in matrix_columns])
        inv_year = i2a.inventory_range(scoped, [year])
        tool = imf_tools.i2a(inv_year, block, ranges["CRT"], ranges["NFR"], activity_block, oecd, imf_tools.USE_OECD)
        explicit = i2a.explicit_i2a(inv_year, block, activity_block, oecd)
        worst = max(worst, i2a.compare(tool, explicit)["gap"].abs().max())
        results.append(explicit)
    alt = (pl.concat(results).select("year", gas="POLLUTANT", source="Source_Code", activity="Activity", kt_co2_eq="value")
           .sort("year", "gas", "activity", "source"))
    write_intermediate(alt, "alt_aea")
    checks.add("explicit_equals_tool", worst, 1e-9, "kt CO2 eq", "Largest cell gap between I2A and the explicit layer, alternative matrix")

    # Comparison with the main accounts, households summed over purposes.
    # Comparaison avec les comptes principaux, ménages additionnés sur les fonctions.
    def collapse(table: pl.DataFrame) -> pl.DataFrame:
        return table.with_columns(activity=pl.when(pl.col("activity").is_in(purposes["code"].to_list())).then(pl.lit(HOUSEHOLDS))
                                  .otherwise(pl.col("activity")))

    main_aea = read_intermediate("aea")
    accounts = industries + [HOUSEHOLDS]
    keys = ["year", "gas", "activity"]
    base = main_aea.filter(pl.col("activity").is_in(accounts)).group_by(keys).agg(main=pl.col("kt_co2_eq").sum())
    other = collapse(alt).filter(pl.col("activity").is_in(accounts)).group_by(keys).agg(alternative=pl.col("kt_co2_eq").sum())
    comparison = (base.join(other, on=keys, how="full", coalesce=True).with_columns(pl.col("main", "alternative").fill_null(0))
                  .with_columns(difference=pl.col("alternative") - pl.col("main")).sort(keys))
    write_intermediate(comparison, "alt_comparison")
    totals = comparison.group_by("year", "gas").agg(pl.col("difference").sum())
    checks.add("same_total", totals["difference"].abs().max(), 1e-6, "kt CO2 eq",
               "Both methods allocate the same total to resident industries and households")

    # Categories whose allocation changes, by activity (GHG, households by purpose kept apart).
    # Catégories dont la répartition change, par activité (GES, ménages par fonction).
    skeys = ["year", "source", "activity"]
    base_src = main_aea.filter(pl.col("gas") == "GHG", pl.col("activity").is_in(accounts)).group_by(skeys).agg(main=pl.col("kt_co2_eq").sum())
    alt_src = (alt.filter(pl.col("gas") == "GHG", pl.col("activity").is_in(recipients))
               .with_columns(purpose=pl.when(pl.col("activity").is_in(purposes["code"].to_list())).then(pl.col("activity")))
               .pipe(collapse).group_by(skeys).agg(alternative=pl.col("kt_co2_eq").sum(), purpose=pl.col("purpose").drop_nulls().unique().sort().str.join(", ")))
    source_changes = (base_src.join(alt_src, on=skeys, how="full", coalesce=True).with_columns(pl.col("main", "alternative").fill_null(0))
                      .with_columns(difference=pl.col("alternative") - pl.col("main"))
                      .with_columns(changed=(pl.col("difference").abs() > 0.05).any().over("year", "source"))
                      .filter(pl.col("changed")).drop("changed").sort(skeys))
    write_intermediate(source_changes, "alt_source_changes")
    checks.save()
    return alt


if __name__ == "__main__":
    main()
