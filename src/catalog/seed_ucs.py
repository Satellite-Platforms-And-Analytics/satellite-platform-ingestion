#!/usr/bin/env python
"""
UCS Satellite Database -> `satellite_specs`.

    python -m src.catalog.seed_ucs --survey      # read the file, write nothing
    python -m src.catalog.seed_ucs --dry-run
    python -m src.catalog.seed_ucs --apply

Mass, power, contractor and purpose per object — the four axes this
schema could not previously supply. Of the five asked for on 2026-12-21,
`rcs_size` was the only one present and it is failing: 17.6% coverage
overall and **0.0% for the 2020s** (seed_satcat.py measures it).

THERE IS NO FETCHER HERE, AND THAT IS THE POLICY
================================================
docs/API_USAGE_POLICY.md: the source is **paused**, data current through
**2023-05-01**, and acquisition is **manual download only**. The file
has not changed in over three years, so a fetcher would add a scraping
surface against a nonprofit's web host in exchange for re-downloading a
static file. Download it by hand from

    https://www.ucs.org/resources/satellite-database

and put it in `data/seed/`. A test asserts this module imports neither
`requests` nor `urllib` nor `socket`, so the policy cannot quietly stop
being true.

THE VINTAGE IS THE POINT
========================
Every row carries `as_of_date`, NOT NULL in 024. This is a 2023
snapshot being joined to a catalogue refreshed every two hours, and a
mass without its date is a 2023 number that the next chart will label
with today. `--as-of` defaults to the date the policy doc records, and
the default is printed every run rather than assumed silently.

HEADERS ARE MAPPED, NOT ASSUMED
===============================
This module was written without the file in hand, which is the honest
situation for a manual download: the exact header text — "Launch Mass
(kg.)", "Launch Mass (kg)", "Power (watts)" — varies between the Excel
and tab-delimited exports and between vintages. So headers are
normalised and matched against alias sets, and when a required field
cannot be mapped the module **prints every header it found and
refuses**, rather than guessing a column and writing plausible numbers
into the wrong field. Run `--survey` first; it exists to show you the
mapping before anything is written.
"""
from __future__ import annotations

import argparse
import csv
import pathlib
import re
import sys

from src.env import bootstrap

bootstrap()

from src.catalog.coerce import (as_date, as_float,             # noqa: E402
                               as_int, as_text,                # noqa: E402
                               split_qualifier)                # noqa: E402
from src.db.writer import (brief_db_error, db_hint,            # noqa: E402
                           get_engine,                         # noqa: E402
                           upsert_satellite_specs)            # noqa: E402
from sqlalchemy import text                                   # noqa: E402
from sqlalchemy.exc import SQLAlchemyError                    # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent.parent
SEED_DIR = REPO / "data" / "seed"

#: What the data is ABOUT, from docs/API_USAGE_POLICY.md. Printed every
#: run. If UCS ever resumes, pass --as-of rather than editing this.
UCS_AS_OF = "2023-05-01"

#: Normalised header -> field. A header matches if its normalised form
#: equals any alias. Normalisation drops case, punctuation and spaces,
#: so "Launch Mass (kg.)" and "launch_mass_kg" collapse together.
ALIASES: "dict[str, tuple[str, ...]]" = {
    "norad_id": ("noradnumber", "norad", "noradid", "noradcatalognumber"),
    "cospar_id": ("cosparnumber", "cospar", "internationaldesignator"),
    "ucs_name": ("nameofsatellitealternatenames", "nameofsatellite",
                 "name"),
    "operator": ("operatorowner", "operator", "owner"),
    "operator_country": ("countryofoperatorowner", "countryoperatorowner"),
    "contractor": ("contractor", "primecontractor", "manufacturer"),
    "contractor_country": ("countryofcontractor", "contractorcountry"),
    "users": ("users", "user"),
    "purpose": ("purpose",),
    "detailed_purpose": ("detailedpurpose",),
    "launch_mass_kg": ("launchmasskg", "launchmass", "launchmasskg."),
    "dry_mass_kg": ("drymasskg", "drymass", "drymasskg."),
    "power_watts": ("powerwatts", "power", "powerw"),
    "expected_lifetime_yr": ("expectedlifetimeyrs", "expectedlifetime",
                             "expectedlifetimeyears", "expectedlifetimeyrs."),
    "launch_date": ("dateoflaunch", "launchdate"),
    "launch_site": ("launchsite",),
    "launch_vehicle": ("launchvehicle",),
    "orbit_class": ("classoforbit", "orbitclass"),
    "orbit_type": ("typeoforbit", "orbittype"),
}

#: Without these the table cannot be keyed or is not worth filling.
REQUIRED = ("norad_id",)
#: At least one of these must map, or this seeder has nothing to add
#: that the catalogue does not already hold.
NEEDED_ONE_OF = ("launch_mass_kg", "dry_mass_kg", "power_watts")


def normalise(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(header).lower())


def map_headers(headers: "list[str]") -> "tuple[dict[str, int], list[str]]":
    """-> (field -> column index, unmapped headers)."""
    found: "dict[str, int]" = {}
    norm = [normalise(h) for h in headers]
    for field, aliases in ALIASES.items():
        for i, n in enumerate(norm):
            if n in aliases and field not in found:
                found[field] = i
    used = set(found.values())
    unmapped = [h for i, h in enumerate(headers) if i not in used]
    return found, unmapped


def read_table(path: pathlib.Path) -> "tuple[list[str], list[list]]":
    """Headers and rows from a delimited text file.

    Excel is refused rather than parsed. openpyxl lives in
    requirements-tracking.txt, not the base set, and importing it from
    src/ puts a package the five scheduled workflows do not install on
    the import path of a module they can reach - which is exactly what
    test_core_requirements_cover_the_scheduled_workflows exists to
    catch, and did. Writing an .xlsx reader by hand instead would mean
    decoding shared strings and Excel's date serial numbers, where a
    launch date silently becomes 1998-11-20 or 36118 depending on a
    cell's format flag. UCS publishes a tab-delimited file beside the
    Excel one on the same page, so the fix is a different download, not
    a dependency and not a parser."""
    suffix = path.suffix.lower()
    if suffix in (".tsv", ".txt", ".csv"):
        delim = "," if suffix == ".csv" else "\t"
        with path.open(encoding="utf-8-sig", errors="replace",
                       newline="") as fh:
            rows = list(csv.reader(fh, delimiter=delim))
        if not rows:
            raise SystemExit(f"{path.name} is empty.")
        return rows[0], rows[1:]
    if suffix in (".xlsx", ".xlsm"):
        raise SystemExit(
            f"{path.name} is an Excel workbook, and this seeder reads "
            f"text only (see read_table's docstring for why).\n\n"
            f"Two ways forward, both one step:\n"
            f"  - Download the TAB-DELIMITED file from the same UCS "
            f"page, or\n"
            f"  - open this workbook and File > Save As > "
            f"'Text (Tab delimited) (*.txt)'\n\n"
            f"then put that file in data/seed/ with 'ucs' in the name "
            f"and re-run.")

    raise SystemExit(
        f"Unrecognised file type {path.suffix!r}. Expected .tsv, .csv or "
        f".xlsx — whichever UCS gave you.")


def find_file(explicit: "str | None") -> pathlib.Path:
    if explicit:
        p = pathlib.Path(explicit)
        if not p.is_file():
            raise SystemExit(f"No such file: {p}")
        return p
    candidates = sorted(
        p for p in SEED_DIR.glob("*")
        if "ucs" in p.name.lower()
        and p.suffix.lower() in (".tsv", ".txt", ".csv",
                                 ".xlsx", ".xlsm"))
    if not candidates:
        raise SystemExit(
            f"No UCS file found in {SEED_DIR}.\n\n"
            f"This source is MANUAL BY POLICY (docs/API_USAGE_POLICY.md):\n"
            f"  1. Download from https://www.ucs.org/resources/satellite-database\n"
            f"  2. Save it into data/seed/ with 'ucs' in the filename\n"
            f"  3. Re-run with --survey\n\n"
            f"Nothing here fetches it, deliberately: the data has not "
            f"changed since 2023-05-01 and the source is paused.")
    if len(candidates) > 1:
        raise SystemExit(
            "More than one UCS file in data/seed/; pass --file to say "
            "which:\n  " + "\n  ".join(p.name for p in candidates))
    return candidates[0]


def build(rec: list, m: "dict[str, int]", as_of: str,
          source_file: str) -> "dict | None":
    """One table row, or None when the record carries no NORAD number."""
    def cell(field):
        i = m.get(field)
        return rec[i] if i is not None and i < len(rec) else None

    norad = as_int(cell("norad_id"))
    if norad is None:
        return None
    power_raw, power_basis = split_qualifier(cell("power_watts"))
    return {
        "norad_id": norad,
        "cospar_id": as_text(cell("cospar_id")),
        "ucs_name": as_text(cell("ucs_name")),
        "operator": as_text(cell("operator")),
        "operator_country": as_text(cell("operator_country")),
        "contractor": as_text(cell("contractor")),
        "contractor_country": as_text(cell("contractor_country")),
        "users": as_text(cell("users")),
        "purpose": as_text(cell("purpose")),
        "detailed_purpose": as_text(cell("detailed_purpose")),
        "launch_mass_kg": as_float(cell("launch_mass_kg")),
        "dry_mass_kg": as_float(cell("dry_mass_kg")),
        # The figure and what it is a figure OF, kept together (027).
        "power_watts": as_float(power_raw),
        "power_watts_basis": power_basis,
        "expected_lifetime_yr": as_float(cell("expected_lifetime_yr")),
        "launch_date": as_date(cell("launch_date")),
        "launch_site": as_text(cell("launch_site")),
        "launch_vehicle": as_text(cell("launch_vehicle")),
        "orbit_class": as_text(cell("orbit_class")),
        "orbit_type": as_text(cell("orbit_type")),
        "data_source": "ucs",
        "as_of_date": as_of,
        "source_file": source_file,
    }


#: Fields read as numbers, and therefore fields where a bracketed word
#: would be silently discarded by as_float.
_NUMERIC = ("launch_mass_kg", "dry_mass_kg", "power_watts",
            "expected_lifetime_yr")


def qualifier_scan(body: list, mapping: dict) -> dict:
    """
    Every bracketed word appended to a numeric field, counted.

    Written general rather than as a power special case. UCS's guide
    documents (BOL) and (EOL) on power AND on dry mass, this file was
    built against a synthetic sample that had neither, and the real
    2023-05-01 file turned out to carry 22 of them. The lesson is not
    "handle BOL" - it is that a number column in a hand-maintained
    spreadsheet accumulates words, and the parser should report the
    ones it meets instead of quietly dropping them (AD-115).
    """
    import re as _re
    found: dict = {}
    for field in _NUMERIC:
        i = mapping.get(field)
        if i is None:
            continue
        for rec in body:
            if i >= len(rec):
                continue
            raw = str(rec[i]).strip()
            m = _re.search(r"\(\s*([^)]{1,12})\s*\)\s*$", raw)
            if m:
                key = m.group(1).strip().upper()
                found.setdefault(field, {})
                found[field][key] = found[field].get(key, 0) + 1
    return found


def report_mapping(headers, mapping, unmapped) -> int:
    # Named columns one per line, unnamed ones counted.
    #
    # The real 2023-05-01 file has 68 columns, of which 28 are blank
    # trailing headers and 7 are all called "Source". Printing one line
    # each produced 28 lines reading "(not used)" against nothing,
    # which buries the mapping it exists to show. A reader needs to
    # know unnamed columns were SEEN and skipped, which is a count, not
    # 28 lines.
    named = [h for h in headers if str(h).strip()]
    blank = len(headers) - len(named)
    print(f"\n  HEADERS IN THE FILE ({len(headers)})")
    for h in named:
        field = next((f for f, i in mapping.items()
                      if i < len(headers) and headers[i] == h), None)
        mark = f"-> {field}" if field else "   (not used)"
        print(f"    {str(h)[:48]:<50}{mark}")
    if blank:
        print(f"    ({blank} unnamed trailing column(s), skipped)")

    missing_req = [f for f in REQUIRED if f not in mapping]
    have_one = [f for f in NEEDED_ONE_OF if f in mapping]
    print(f"\n  mapped {len(mapping)} of {len(ALIASES)} known fields; "
          f"{len(unmapped)} headers unused")
    if missing_req:
        print(f"\n  CANNOT PROCEED. Required field(s) unmapped: "
              f"{missing_req}")
        print("  Add the header's normalised form to ALIASES in this "
              "file — the\n  normalised forms of what was found are "
              "printed above. Guessing a\n  column here would write "
              "plausible numbers into the wrong field.")
        return 1
    if not have_one:
        print(f"\n  CANNOT PROCEED. None of {list(NEEDED_ONE_OF)} mapped, "
              f"so this\n  seeder would add nothing the catalogue does "
              f"not already hold.")
        return 1
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--survey", action="store_true",
                      help="Show the header mapping and field coverage. "
                           "Writes nothing. Run this first.")
    mode.add_argument("--dry-run", action="store_true",
                      help="Build rows and match them against the "
                           "catalogue without writing")
    mode.add_argument("--apply", action="store_true")
    ap.add_argument("--file", help="Path to the downloaded UCS file")
    ap.add_argument("--as-of", default=UCS_AS_OF,
                    help=f"Date the data is ABOUT (default {UCS_AS_OF}, "
                         f"from docs/API_USAGE_POLICY.md)")
    ap.add_argument("--limit", type=int, default=8,
                    help="Sample rows to print (default 8)")
    args = ap.parse_args(argv)

    try:
        return run(args)
    except RuntimeError as exc:
        # get_engine() raises this when DATABASE_URL is unset - a
        # sentence that tells you exactly what to do, wrapped in forty
        # lines of traceback that tell you nothing.
        print(f"\n{exc}")
        return 1
    except (SQLAlchemyError, OSError) as exc:
        # AD-123 and AD-125: four times in one module the fix went where
        # the failure happened rather than where the CLASS of failure
        # could be closed. This module was written after that was
        # written down and still shipped without it, which is the
        # lesson failing to transfer rather than the lesson being wrong.
        # --survey never reaches a database; --dry-run and --apply both
        # funnel through here, and so will any mode added later.
        print(f"\n  The database is not reachable.")
        print(f"    {brief_db_error(exc)}")
        hint = db_hint(str(exc))
        if hint:
            print(f"    {hint}")
        print("    Nothing was written. --survey needs no database and "
              "still works.")
        return 1


def run(args) -> int:
    """Everything after argument parsing, so main() can be the one place
    a database failure becomes a sentence."""

    path = find_file(args.file)
    headers, body = read_table(path)
    print(f"\n  file   : {path.name}  ({len(body)} data rows)")
    print(f"  as_of  : {args.as_of}"
          + ("   <-- the default, from docs/API_USAGE_POLICY.md"
             if args.as_of == UCS_AS_OF else "   <-- overridden"))

    mapping, unmapped = map_headers(headers)
    rc = report_mapping(headers, mapping, unmapped)
    if rc:
        return rc

    rows, no_norad = [], 0
    for rec in body:
        row = build(rec, mapping, args.as_of, path.name)
        if row is None:
            no_norad += 1
        else:
            rows.append(row)

    print(f"\n  COVERAGE, over {len(rows)} rows with a NORAD number "
          f"({no_norad} without)")
    for field in ("launch_mass_kg", "dry_mass_kg", "power_watts",
                  "expected_lifetime_yr", "contractor", "purpose", "users"):
        n = sum(1 for r in rows if r.get(field) is not None)
        pct = (100.0 * n / len(rows)) if rows else 0.0
        flag = "" if pct >= 50 else "   <-- sparse"
        print(f"    {field:<22}{n:>6} / {len(rows)}  {pct:5.1f}%{flag}")

    quals = qualifier_scan(body, mapping)
    if quals:
        print("\n  BRACKETED QUALIFIERS ON NUMERIC FIELDS")
        print("    UCS appends a word to a figure to say what the "
              "figure is OF.\n    Only power_watts_basis has a column "
              "(027); the rest are reported\n    here so a meaning "
              "nobody has modelled cannot be dropped in silence.")
        for field, counts in sorted(quals.items()):
            shown = ", ".join(f"{k} x{v:,}"
                              for k, v in sorted(counts.items(),
                                                 key=lambda kv: -kv[1]))
            mark = "" if field == "power_watts" else "   <-- NOT STORED"
            print(f"    {field:<22} {shown}{mark}")

    if args.survey:
        print("\n  Nothing was written. Re-run with --dry-run to match "
              "these against\n  the catalogue, then --apply.")
        return 0

    # Only objects this catalogue already carries. 024's foreign key
    # enforces it; filtering here means the gap is COUNTED and reported
    # rather than raised as an error (012's rule).
    with get_engine().connect() as conn:
        known = {r[0] for r in conn.execute(text(
            "SELECT norad_id FROM satellites"))}
    matched = [r for r in rows if r["norad_id"] in known]
    missed = len(rows) - len(matched)

    print(f"\n  MATCHED AGAINST THE CATALOGUE")
    print(f"    in satellites    : {len(matched)}")
    print(f"    not in satellites: {missed}")
    print("    A miss is ordinary: UCS is a 2023 snapshot and this "
          "catalogue is\n    current, so it lists objects since decayed "
          "and misses objects since\n    launched. Counted, not written.")

    if args.dry_run:
        print(f"\n  SAMPLE (first {args.limit})")
        for r in matched[:args.limit]:
            print(f"    {r['norad_id']:>7}  {str(r['ucs_name'])[:28]:<30}"
                  f"mass {r['launch_mass_kg']}  power {r['power_watts']}  "
                  f"{str(r['contractor'])[:24]}")
        print("\n  --dry-run: nothing was written.")
        return 0

    written = upsert_satellite_specs(matched)
    print(f"\n  rows written: {written}")
    print("  Next: python check_catalog.py, then the quadrant can be "
          "built on\n  launch_mass_kg x power_watts with contractor as "
          "the tag.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
