"""Cross-check the allocation of combustion CO2 with an energy-first estimate from the energy accounts.

Why    : the accounts are compiled inventory-first: the emissions of the inventory are moved
         to activities. The energy accounts allow the opposite route, energy-first: the fossil
         fuels that each activity burns, multiplied by an emission factor, give its CO2 from
         combustion. Where both routes agree, the allocation is supported by physical data;
         where they differ, the allocation or the energy accounts deserve a closer look. The
         check is made for the main accounts and for the alternative of script 25.
Inputs : data/intermediate/pefa.parquet (script 13), implied_factors_crt.parquet (script 23),
         aea.parquet (script 22), alt_aea.parquet (script 25), data/lookups/household_purposes.csv
Outputs: data/intermediate/energy_first.parquet  year, activity, fossil TJ, energy-first CO2 and
                                                 inventory-first CO2 under both allocations
         data/outputs/checks/26_energy_first_check.csv
Method : the fuel burnt by each activity is its end use of natural gas and oil products in the
         energy accounts, plus the fuel that power plants transform into electricity (the
         electricity industry). Fuel transformed in refineries and used as chemical feedstock is
         not burnt and is left out. Each fuel is multiplied by the CO2 factor implied by the
         inventory for the same year: the factor of gaseous fuels for natural gas, and the
         average factor of liquid fuels, weighted by energy, for oil products (fuels outside the
         range of 50 to 110 t CO2 per TJ, such as jet kerosene whose energy includes
         international flights, are left out of the average). The result is compared with CO2
         from fuel combustion (1.A) allocated to each activity.
Run    : uv run python scripts/aea/26_energy_first_check.py

Contrôle croisé de la répartition du CO2 de combustion par une estimation « énergie d'abord »
tirée des comptes PEFA : combustibles fossiles brûlés par chaque activité, multipliés par le
facteur implicite de l'inventaire, comparés au CO2 de combustion (1.A) attribué à l'activité
par les comptes principaux et par l'alternative du script 25.
"""

import sys
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import HOUSEHOLDS, PSEUDO_ACTIVITIES, Checks, read_intermediate, read_lookup, write_intermediate  # noqa: E402

SCRIPT = "26_energy_first_check"
END_USE = "End-use of energy products by SIEC class:"
TRANSFORMATION = "Transformation of energy products by SIEC class:"
FUELS = {"Natural gas": "gas", "Oil": "oil"}
PLAUSIBLE = (50.0, 110.0)


def main() -> pl.DataFrame:
    pefa = read_intermediate("pefa")
    factors = read_intermediate("implied_factors_crt")
    purposes = read_lookup("household_purposes")["code"].to_list()
    activities = [c for c in read_lookup("activities")["code"] if c not in PSEUDO_ACTIVITIES]
    checks = Checks(SCRIPT)

    # Fuel burnt by activity: end use, and fuel transformed into electricity by power plants.
    # Combustible brûlé par activité : utilisation finale, et combustible transformé en électricité par les centrales.
    burnt = (pefa.filter(pl.col("quadrant") == "Use", pl.col("product").is_in(list(FUELS)), pl.col("activity").is_in(activities),
                         (pl.col("level2") == END_USE) | ((pl.col("level2") == TRANSFORMATION) & (pl.col("activity") == "35")))
             .with_columns(fuel=pl.col("product").replace_strict(FUELS))
             .group_by("year", "activity", "fuel").agg(tj=pl.col("tj").sum()))

    # Inventory factors by year: gaseous fuels, and the energy-weighted average of plausible liquid fuels.
    # Facteurs de l'inventaire par année : combustibles gazeux, et moyenne pondérée des combustibles liquides plausibles.
    gas = factors.filter(pl.col("fuel") == "gaseous fuels").select("year", fuel=pl.lit("gas"), t_co2_per_tj="t_co2_per_tj")
    oil = (factors.filter(pl.col("fuel") != "gaseous fuels", pl.col("t_co2_per_tj").is_between(*PLAUSIBLE))
           .group_by("year").agg(t_co2_per_tj=1000 * pl.col("co2_kt").sum() / pl.col("tj").sum()).with_columns(fuel=pl.lit("oil")))
    ef = pl.concat([gas, oil.select(gas.columns)])
    estimate = (burnt.join(ef, on=["year", "fuel"], how="left")
                .with_columns(co2_kt=pl.col("tj") * pl.col("t_co2_per_tj") / 1000)
                .group_by("year", "activity").agg(fossil_tj=pl.col("tj").sum(), energy_first_kt=pl.col("co2_kt").sum()))
    checks.add("factors_found", estimate["energy_first_kt"].null_count(), 0, "rows", "Fuels without an inventory factor")

    # CO2 of fuel combustion (1.A) by activity under both allocations, households summed over purposes.
    # CO2 de la combustion (1.A) par activité selon les deux répartitions, ménages additionnés sur les fonctions.
    def combustion(table: pl.DataFrame, name: str) -> pl.DataFrame:
        return (table.filter(pl.col("gas") == "CO2", pl.col("source").str.starts_with("1.A."))
                .with_columns(activity=pl.when(pl.col("activity").is_in(purposes)).then(pl.lit(HOUSEHOLDS)).otherwise(pl.col("activity")))
                .filter(pl.col("activity").is_in(activities))
                .group_by("year", "activity").agg(pl.col("kt_co2_eq").sum().alias(name)))

    table = (estimate.join(combustion(read_intermediate("aea"), "main_kt"), on=["year", "activity"], how="full", coalesce=True)
             .join(combustion(read_intermediate("alt_aea"), "alternative_kt"), on=["year", "activity"], how="full", coalesce=True)
             .with_columns(pl.col("fossil_tj", "energy_first_kt", "main_kt", "alternative_kt").fill_null(0))
             .sort("year", "activity"))
    write_intermediate(table, "energy_first")

    # Both routes should give similar totals; the energy balance and the inventory share their sources.
    # Les deux voies doivent donner des totaux voisins ; le bilan et l'inventaire partagent leurs sources.
    totals = table.group_by("year").agg(pl.col("energy_first_kt", "main_kt").sum())
    checks.add("totals_within_10pct", (totals["energy_first_kt"] / totals["main_kt"] - 1).abs().max(), 0.10, "share",
               "Largest relative gap between energy-first and inventory-first combustion CO2, all activities")
    checks.save()
    return table


if __name__ == "__main__":
    main()
