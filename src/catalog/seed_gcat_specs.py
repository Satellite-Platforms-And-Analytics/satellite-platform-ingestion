"""
Per-object mass, dimensions and builder from GCAT's main catalog.

    python -m src.catalog.seed_gcat_specs --survey
    python -m src.catalog.seed_gcat_specs --dry-run
    python -m src.catalog.seed_gcat_specs --apply

WHY THIS EXISTS WHEN seed_gcat.py ALREADY READS GCAT
====================================================
seed_gcat.py reads `tsv/derived/currentcat.tsv`, which is GCAT's
orbital-elements view: 23 columns, no physical data. For three months
this project believed UCS was the only source of per-object mass and
size, and migration 024 was written on that belief.

Checked on 2026-12-22 against GCAT's own column documentation, it is
false. The MAIN catalog, `tsv/cat/satcat.tsv`, carries Mass, DryMass,
TotMass, Length, Diameter, Span, Shape and Manufacturer - each mass and
dimension with its own quality flag. The assumption survived because
the file on disk was the wrong file, and nobody had reason to open the
other one.

GCAT and UCS are therefore complementary, not redundant:

    GCAT    mass, dimensions, shape, builder. Monthly, so CURRENT, and
            it covers the post-2023 objects UCS structurally cannot.
            No power field exists anywhere in GCAT - confirmed against
            both the object and the payload column pages.

    UCS     power in watts, users, purpose. Frozen at 2023-05-01 and
            still the only source of power that has been found.

That is why 025 re-keys satellite_specs on (norad_id, data_source):
under 024's single-row key, whichever of these ran second would have
silently overwritten the other.

POLICY
======
docs/API_USAGE_POLICY.md records GCAT as CC-BY, monthly, cached, "one
request per day at most, to a file that changes monthly" - low risk, and
NOT manual-only the way UCS is. So this fetches, through the same
`fetch_decision` rule seed_satcat.py uses, rather than reimplementing a
second cache policy beside it. `--no-fetch` refuses the network
outright, and `--file` reads a copy downloaded by hand.

**Attribution is a condition of use, not a courtesy.** Anything derived
from this that reaches a page must credit Jonathan McDowell / GCAT.

The policy note also warns that GCAT has changed column order before and
that a parser reading by hardcoded index will break silently. This one
reads BY NAME off the header line and refuses outright if a field it
needs is gone, which is the stronger form of that check: a renamed
column stops the run instead of shifting every value one place left.

VINTAGE
=======
`as_of_date` is read from the file's own `# Updated ...` line, not from
today's clock. A monthly file fetched today is not current as of today,
and 024's whole argument is that a figure without its vintage will be
read as current. If the line is absent the run refuses rather than
defaulting, because a default here is exactly the silent lie the column
exists to prevent.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

from src.env import bootstrap

bootstrap()

from src.catalog.coerce import (as_date, as_flag,               # noqa: E402
                                as_float, as_int, as_text)      # noqa: E402
from src.catalog.seed_satcat import fetch_decision              # noqa: E402
from src.catalog.seed_gcat import (load_org_names,            # noqa: E402
                                   resolve_owner)             # noqa: E402
from src.db.writer import (brief_db_error, db_hint,              # noqa: E402
                           get_engine,                           # noqa: E402
                           upsert_satellite_specs)              # noqa: E402
from src.useragent import user_agent                            # noqa: E402
from sqlalchemy import text                                     # noqa: E402
from sqlalchemy.exc import SQLAlchemyError                      # noqa: E402

REPO = Path(__file__).resolve().parent.parent.parent

SATCAT_URL = "https://planet4589.org/space/gcat/tsv/cat/satcat.tsv"

CACHE = REPO / "data" / "cache" / "gcat" / "satcat.tsv"

#: GCAT's Manufacturer is an OrgCode, not a company name, and the user
#: asked for tags carrying company names. orgs.tsv is the same table
#: seed_gcat.py already resolves Owner codes through - a hand-downloaded
#: GCAT seed file, documented in data/seed/README.md - so the resolution
#: is reused rather than reimplemented.
ORGS = REPO / "data" / "seed" / "orgs.tsv"

#: The rate claim is one this code actually enforces, via
#: fetch_decision - a claim worth making only where it is true
#: (src/useragent.py).
USER_AGENT = user_agent("per-object specifications from GCAT",
                        "<=1 req/day")

#: GCAT header name -> satellite_specs column.
#:
#: By name, never by position. `Satcat` is the NORAD number; `#JCAT` is
#: GCAT's own identifier and is deliberately not stored, because nothing
#: in this schema keys on it.
FIELDS = {
    "Satcat":       "norad_id",
    "Piece":        "cospar_id",
    "Name":         "ucs_name",
    "Mass":         "launch_mass_kg",
    "MassFlag":     "launch_mass_flag",
    "DryMass":      "dry_mass_kg",
    "DryFlag":      "dry_mass_flag",
    "TotMass":      "tot_mass_kg",
    "TotFlag":      "tot_mass_flag",
    "Length":       "length_m",
    "LFlag":        "length_flag",
    "Diameter":     "diameter_m",
    "DFlag":        "diameter_flag",
    "Span":         "span_m",
    "SpanFlag":     "span_flag",
    "Shape":        "shape",
    "Manufacturer": "contractor_code",
    "Bus":          "bus",
    "Motor":        "motor",
    "LDate":        "launch_date",
    "OpOrbit":      "orbit_type",
}

#: Without these the run has nothing to write, so their absence is a
#: stopped run rather than a thin one.
REQUIRED_HEADERS = ("Satcat", "Mass", "Span", "Manufacturer")

#: Columns whose value is a quality flag rather than a measurement.
FLAG_COLUMNS = ("launch_mass_flag", "dry_mass_flag", "tot_mass_flag",
                "length_flag", "diameter_flag", "span_flag")

#: What the chart needs, and therefore what --survey measures coverage
#: of. Anything here at low coverage is an axis that will look populated
#: and be mostly empty, which is how rcs_size wasted a week.
COVERAGE = ("launch_mass_kg", "dry_mass_kg", "span_m", "diameter_m",
            "length_m", "contractor_code", "contractor", "bus", "shape")


def fetch(force: bool, allow_network: bool) -> str:
    """The file's text, from cache when the cache is young enough."""
    age = None
    if CACHE.exists():
        age = (datetime.now(timezone.utc).timestamp()
               - CACHE.stat().st_mtime)

    decision = fetch_decision(age, CACHE.exists(), force)

    if decision == "cache":
        print(f"  Using the GCAT satcat fetched {age / 3600:.1f} h ago.")
        return CACHE.read_text(encoding="utf-8", errors="replace")

    if not allow_network:
        if CACHE.exists():
            print(f"  --no-fetch: reusing the cached copy "
                  f"({age / 3600:.1f} h old) rather than refreshing it.")
            return CACHE.read_text(encoding="utf-8", errors="replace")
        raise SystemExit(
            f"--no-fetch and no cached copy at {CACHE}.\n"
            f"Either drop --no-fetch, or download {SATCAT_URL} by hand "
            f"and pass --file.")

    import urllib.error
    import urllib.request

    print(f"  Fetching {SATCAT_URL}")
    print(f"  (CC-BY, monthly. One request. Credit McDowell / GCAT "
          f"wherever this data is shown.)")
    req = urllib.request.Request(
        SATCAT_URL,
        headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError) as exc:
        if CACHE.exists():
            print(f"  Fetch failed ({exc}); using the cached copy "
                  f"{age / 3600:.1f} h old.")
            return CACHE.read_text(encoding="utf-8", errors="replace")
        raise SystemExit(
            f"Could not fetch {SATCAT_URL}: {exc}\n"
            f"No cached copy exists either. Download it by hand and pass "
            f"--file.")

    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(body, encoding="utf-8")
        print(f"  Cached at {CACHE.relative_to(REPO)}")
    except OSError as exc:
        # Said out loud, not swallowed: a silently absent cache is what
        # makes --force look necessary (seed_satcat's lesson).
        print(f"  (could not cache: {exc})")
    return body


def parse_vintage(lines: "list[str]") -> "date | None":
    """
    The date GCAT says the file was updated, from its own header.

    Not today's date. A monthly file fetched today describes the month
    it was built in, and 024 exists because a figure without its true
    vintage gets read as current.
    """
    for line in lines[:40]:
        if not line.startswith("#"):
            break
        if "updated" in line.lower():
            d = as_date(line.split(":")[0].replace("#", "")
                        .replace("Updated", "").strip())
            if d:
                return d
    return None


def read_table(txt: str) -> "tuple[list[str], list[dict], date | None]":
    """
    Header names, rows as dicts, and the file's stated vintage.

    The header is the first '#' line carrying tabs and a `Satcat`
    column. Other '#' lines are metadata, and one of them states the
    update date.
    """
    lines = txt.splitlines()
    header, body = None, []
    for i, line in enumerate(lines):
        if header is None:
            if "\t" in line and "Satcat" in line:
                header = [h.strip().lstrip("#") for h in line.split("\t")]
                start = i + 1
            continue
        break
    if header is None:
        raise SystemExit(
            "No header row found: no line carries both tabs and a "
            "'Satcat' column. GCAT's format has changed, and this "
            "parser refuses to guess at positions (see the module "
            "docstring on column drift).")

    widths = Counter()
    for line in lines[start:]:
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != len(header):
            # COUNTED, never silently dropped. A row-width mismatch is
            # how a column-order change announces itself, and the first
            # version of this loop skipped them without a word - which
            # would have reported 0% coverage on a healthy file and
            # looked like GCAT had no mass data. The same silent-failure
            # shape the API policy note warns about for this very
            # source.
            widths[len(fields)] += 1
            continue
        body.append(dict(zip(header, fields)))

    if widths:
        total = sum(widths.values())
        shown = ", ".join(f"{n} fields x{c:,}"
                          for n, c in widths.most_common(4))
        print(f"\n  {total:,} row(s) did not have {len(header)} fields "
              f"and were skipped: {shown}")
        if total > len(body):
            raise SystemExit(
                f"More rows were skipped ({total:,}) than kept "
                f"({len(body):,}).\nThat is a format change, not dirty "
                f"data. Nothing is written from a file this parser no "
                f"longer understands.")

    return header, body, parse_vintage(lines)


def check_headers(header: "list[str]") -> int:
    missing = [h for h in REQUIRED_HEADERS if h not in header]
    if missing:
        print(f"\n  REFUSED: GCAT's header is missing {missing}.")
        print("  The columns this reads by name are gone or renamed. A "
              "parser that\n  carried on would write whatever now sits "
              "in their place.")
        print(f"  Header as received ({len(header)} fields):")
        print("    " + ", ".join(header))
        return 1

    known = set(FIELDS)
    unused = [h for h in header if h not in known]
    print(f"\n  HEADER: {len(header)} fields, "
          f"{len(known & set(header))} of {len(FIELDS)} mapped")
    if unused:
        print(f"  Not used ({len(unused)}): " + ", ".join(unused))
    return 0


def build(rec: dict, as_of: date,
          orgs: "dict | None" = None) -> "dict | None":
    norad = as_int(rec.get("Satcat"))
    if norad is None:
        return None
    row = {"norad_id": norad,
           "data_source": "gcat",
           "as_of_date": as_of.isoformat(),
           "source_file": "gcat/satcat.tsv"}
    for src, col in FIELDS.items():
        if col == "norad_id":
            continue
        raw = rec.get(src)
        if col in FLAG_COLUMNS:
            row[col] = as_flag(raw)
        elif col == "launch_date":
            d = as_date(raw)
            row[col] = d.isoformat() if d else None
        elif col.endswith(("_kg", "_m")):
            row[col] = as_float(raw)
        else:
            row[col] = as_text(raw)

    # MANUFACTURER -> A NAME SOMEONE WOULD RECOGNISE.
    #
    # GCAT writes 'SPXS', not 'SpaceX'. check_specs_coverage.py on
    # 2026-12-22 reported "... and a builder to tag it: 0" against
    # 16,049 written rows, because FIELDS put Manufacturer in
    # contractor_code and NOTHING ever wrote contractor - so the
    # resolved view faithfully resolved a column no seeder filled. The
    # apply had reported contractor_code at 100.0% and was telling the
    # truth about the wrong column.
    #
    # UNLIKE seed_gcat.py, contractor_code here keeps the RAW GCAT
    # string rather than the resolved code. That module's column is a
    # declared foreign key to organizations(code), where storing a
    # compound like 'NROC/CIA' would give a key joining to nothing. 024
    # declares no such key on this column, so its job is traceability to
    # the source, and the resolved name goes beside it in contractor.
    code = row.get("contractor_code")
    if orgs:
        _resolved, name, _how = resolve_owner(code, orgs)
        row["contractor"] = name
    else:
        row["contractor"] = None
    return row


def report(rows: "list[dict]", as_of: date, zero_mass: int = 0,
           payload: "list[bool] | None" = None) -> None:
    n = len(rows)
    print(f"\n  VINTAGE: {as_of}   <-- GCAT's own 'Updated' line, "
          f"not today")

    # SPLIT BY OBJECT KIND, AND WHY THAT IS NOT PRESENTATION.
    #
    # The first version reported one coverage figure over every
    # catalogued object and printed 53.8% for mass. Measured by decade
    # afterwards, PAYLOAD mass coverage is 100.0% in every decade
    # including the 2020s - 17,833 of 17,834 - and the 53.8% was debris
    # and rocket bodies, which GCAT quite reasonably does not weigh.
    #
    # Those two numbers lead to opposite decisions. 53.8% reads as "half
    # the data is missing, this axis is as weak as rcs_size"; the
    # payload figure says the axis is complete. A chart plots payloads.
    # So the denominator has to be the thing being plotted - AD-110's
    # rule, which this module broke on its first real run.
    groups = [("payloads", True), ("other objects", False)]
    if payload is None:
        groups = [("catalogued objects", None)]

    for label, want in groups:
        subset = (rows if want is None else
                  [r for r, p in zip(rows, payload) if p is want])
        m = len(subset)
        note = ("   <-- what the chart plots" if want is True else "")
        print(f"\n  COVERAGE over {m:,} {label}{note}")
        if not m:
            continue
        for col in COVERAGE:
            have = sum(1 for r in subset if r.get(col) is not None)
            pct = 100.0 * have / m
            mark = "   <-- sparse" if pct < 25 else ""
            print(f"    {col:<22} {have:>7,} / {m:,}  "
                  f"{pct:5.1f}%{mark}")

    print("\n  QUALITY FLAGS, as they actually occur")
    print("    GCAT documents '?' as an estimate good to about 20%. The "
          "rest are\n    measured here rather than assumed (AD-115).")
    for col in ("launch_mass_flag", "span_flag"):
        counts = Counter(r.get(col) for r in rows if r.get(col))
        if not counts:
            print(f"    {col:<22} no flags set on any row")
            continue
        shown = ", ".join(f"{v!r}x{c:,}" for v, c in counts.most_common(6))
        print(f"    {col:<22} {shown}")

    if zero_mass:
        print(f"\n    {zero_mass:,} row(s) carry a literal 0 in Mass and "
              f"are stored as\n    UNKNOWN, not as zero. GCAT's "
              f"documentation does not say which it\n    means, and a "
              f"0 kg object is not a measurement - 024 CHECKs mass is\n"
              f"    positive, so the alternative is a failed transaction. "
              f"The count is\n    printed because it is an assumption, "
              f"not a fact.")

    # Same denominator rule as the coverage block: the fraction that
    # matters is the fraction of the points a chart will actually draw.
    scope = (rows if payload is None else
             [r for r, pl in zip(rows, payload) if pl])
    which = "catalogued objects" if payload is None else "payloads"
    est = sum(1 for r in scope
              if r.get("launch_mass_kg") is not None
              and r.get("launch_mass_flag") == "?")
    known = sum(1 for r in scope if r.get("launch_mass_kg") is not None)
    if known:
        print(f"\n    Of {known:,} masses on {which}, {est:,} "
              f"({100.0 * est / known:.1f}%) are flagged as\n    "
              f"estimates good to about 20%. A chart that cannot show "
              f"that is\n    asserting they are measurements.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--survey", action="store_true",
                      help="Header mapping, vintage, coverage and the "
                           "flag vocabulary. Writes nothing, needs no "
                           "database.")
    mode.add_argument("--dry-run", action="store_true",
                      help="Match against the catalogue without writing")
    mode.add_argument("--apply", action="store_true")
    ap.add_argument("--file", help="A satcat.tsv downloaded by hand")
    ap.add_argument("--orgs", default=str(ORGS),
                    help="GCAT orgs.tsv, for turning Manufacturer codes "
                         "into company names (default data/seed/orgs.tsv)")
    ap.add_argument("--no-fetch", action="store_true",
                    help="Never touch the network. Uses the cache, or "
                         "refuses.")
    ap.add_argument("--force", action="store_true",
                    help="Refresh the cache even if it is young")
    ap.add_argument("--limit", type=int, default=8,
                    help="Sample rows to print (default 8)")
    args = ap.parse_args(argv)

    try:
        return run(args)
    except RuntimeError as exc:
        print(f"\n{exc}")
        return 1
    except (SQLAlchemyError, OSError) as exc:
        # AD-125/AD-128: every mode that can reach a database funnels
        # through run(), including modes added later.
        print("\n  The database is not reachable.")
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
    if args.file:
        path = Path(args.file)
        if not path.is_file():
            raise SystemExit(f"No such file: {path}")
        txt = path.read_text(encoding="utf-8", errors="replace")
        print(f"\n  file   : {path.name}  (passed with --file)")
    else:
        txt = fetch(args.force, allow_network=not args.no_fetch)

    header, body, vintage = read_table(txt)
    rc = check_headers(header)
    if rc:
        return rc

    if vintage is None:
        print("\n  REFUSED: the file states no update date.")
        print("  as_of_date is NOT NULL in 024 on purpose, and today's "
              "date is not\n  this file's vintage. Nothing is written "
              "from an undated snapshot.")
        return 1

    orgs_path = Path(args.orgs)
    orgs = {}
    if orgs_path.is_file():
        orgs = load_org_names(orgs_path)
        print(f"\n  orgs   : {len(orgs):,} GCAT codes with a name "
              f"({orgs_path.name})")
    else:
        print(f"\n  orgs   : {orgs_path} NOT FOUND -- builder tags will "
              f"be codes\n           only, not company names. Download "
              f"orgs.tsv per data/seed/README.md.")

    rows, payload, no_norad = [], [], 0
    seen = set()
    duplicate = 0
    for rec in body:
        r = build(rec, vintage, orgs)
        if r is None:
            no_norad += 1
            continue
        # ONE ROW PER NORAD ID, ASSERTED RATHER THAN HOPED.
        #
        # seed_gcat.py carries a warning in capitals that NORAD ids are
        # NOT unique in GCAT - its key is JCAT - and that 1,944
        # catalogue numbers carry more than one record, which silently
        # corrupted rows until it was found. satellite_specs is keyed
        # (norad_id, data_source), so a repeat would either abort the
        # statement ("cannot affect row a second time") or, chunked,
        # keep whichever landed last.
        #
        # Measured against satcat.tsv on 2026-12-22: 69,438 rows with a
        # NORAD id, 69,438 DISTINCT - no collisions at all. That warning
        # is about currentcat.tsv, the derived view, which expands
        # attached objects. The guard stays anyway, because the measured
        # fact is about today's file and the cost of being wrong is
        # silent row corruption.
        if r["norad_id"] in seen:
            duplicate += 1
            continue
        seen.add(r["norad_id"])

        rows.append(r)
        # GCAT's Type codes a payload as 'P...' and stages, debris and
        # components as R/D/C. Not stored - satellite_specs has no
        # column for it and `satellites` already knows what is a payload
        # - but it is the denominator every coverage figure here needs.
        payload.append(str(rec.get("Type", "")).strip().upper()
                       .startswith("P"))

    print(f"\n  rows     : {len(rows):,} with a NORAD number "
          f"({no_norad:,} without)")
    if duplicate:
        print(f"             {duplicate:,} later record(s) for a NORAD id "
              f"already seen, dropped")
    zero_mass = sum(1 for rec in body
                    if str(rec.get("Mass", "")).strip()
                    in ("0", "0.0"))
    report(rows, vintage, zero_mass, payload)

    if args.survey:
        print("\n  Nothing was written. Re-run with --dry-run to match "
              "these\n  against the catalogue, then --apply.")
        return 0

    with get_engine().connect() as conn:
        known = {r[0] for r in conn.execute(text(
            "SELECT norad_id FROM satellites"))}
    matched = [r for r in rows if r["norad_id"] in known]
    missed = len(rows) - len(matched)

    print("\n  MATCHED AGAINST THE CATALOGUE")
    print(f"    in satellites    : {len(matched):,}")
    print(f"    not in satellites: {missed:,}")
    print("    GCAT catalogues launch debris, rocket bodies and objects "
          "long\n    decayed, so a large miss count here is expected "
          "and is counted,\n    not raised (012's rule).")

    # A row with no mass, no size and no builder records nothing that
    # `satellites` does not already hold, and a row of NULLs reads like
    # a lookup that succeeded. Its ABSENCE is the more honest statement,
    # so those are counted and not written (AD-116's rule: an unchecked
    # or unknown thing is reported as such, never as a value).
    substantive = [r for r in matched
                   if r.get("launch_mass_kg") is not None
                   or r.get("span_m") is not None
                   or r.get("contractor_code") is not None]
    hollow = len(matched) - len(substantive)
    print(f"    carrying mass, size or builder: {len(substantive):,}")
    print(f"    carrying none of the three     : {hollow:,}  "
          f"<-- not written")

    if args.dry_run:
        print(f"\n  SAMPLE (first {args.limit} with a mass)")
        sample = [x for x in substantive if x.get("launch_mass_kg")]
        for r in sample[:args.limit]:
            print(f"    {r['norad_id']:>7}  "
                  f"{str(r['ucs_name'])[:24]:<26}"
                  f"mass {r['launch_mass_kg']:>9,.1f}"
                  f"{' ?' if r.get('launch_mass_flag') == '?' else '  '}  "
                  f"span {r.get('span_m')}  {str(r.get('contractor_code'))}")
        print("\n  --dry-run: nothing was written.")
        return 0

    written = upsert_satellite_specs(substantive)
    print(f"\n  rows written: {written:,}")
    print("  Next: the mass x span quadrant can be built from "
          "satellite_specs_resolved,\n  with power joined in once UCS "
          "lands. Credit McDowell / GCAT on it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
