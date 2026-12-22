"""
What the quadrant chart would actually plot, measured from the database.

    python check_specs_coverage.py

WHY THIS EXISTS RATHER THAN A QUERY TYPED ONCE
==============================================
`seed_gcat_specs --apply` wrote 16,049 rows on 2026-12-22 and reported
coverage over GCAT's file: 100.0% of 27,298 payloads carry a mass. That
is a statement about GCAT. It is NOT a statement about what this
catalogue holds, and the two differ by a lot - only 16,753 of GCAT's
69,438 catalogued objects are in `satellites` at all.

The sample `--dry-run` printed made the gap visible by accident: the
first eight rows with a mass were an Agena stage, a Vostok third stage,
two Dragspheres and a Calsphere, all from the 1960s, because the sample
sorts by NORAD id and the low numbers are old. A chart built without
checking would have been a museum catalogue wearing the title "space
industry analysis".

So this asks the database the question the chart actually needs: how
many POINTS, of what, from when, built by whom - and how many of those
points are estimates rather than measurements.

This is AD-130's rule applied one layer out. There, coverage over
GCAT's whole file (53.8%) led to the opposite decision from coverage
over payloads (100.0%). Here, coverage over payloads in GCAT may lead
to the opposite decision from coverage over payloads WE HOLD. Each time
the denominator moved closer to the thing being drawn.

Read-only. Every question runs under its own timeout and fails alone,
per AD-124, using check_write_block's section() rather than a second
copy of it.
"""
from __future__ import annotations

import sys

from src.env import bootstrap

bootstrap()

from sqlalchemy import text                                  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError                   # noqa: E402

from check_write_block import section                         # noqa: E402
from src.db.writer import brief_db_error, db_hint, get_engine  # noqa: E402


def _rows(conn, sql: str, **params):
    return list(conn.execute(text(sql), params))


def by_source(conn) -> None:
    for r in _rows(conn, """
        SELECT data_source, count(*) AS rows,
               min(as_of_date) AS oldest, max(as_of_date) AS newest,
               count(*) FILTER (WHERE launch_mass_kg IS NOT NULL) AS mass,
               count(*) FILTER (WHERE span_m IS NOT NULL) AS span,
               count(*) FILTER (WHERE power_watts IS NOT NULL) AS power
          FROM satellite_specs
         GROUP BY data_source ORDER BY data_source
    """):
        print(f"    {r.data_source:<6} {r.rows:>7,} rows   "
              f"as_of {r.oldest}..{r.newest}")
        print(f"           mass {r.mass:>7,}   span {r.span:>7,}   "
              f"power {r.power:>7,}")


def plottable(conn) -> None:
    """The point count, which is the number that decides the chart."""
    r = _rows(conn, """
        SELECT count(*) AS resolved,
               count(*) FILTER (WHERE launch_mass_kg IS NOT NULL
                                 AND span_m IS NOT NULL) AS both,
               count(*) FILTER (WHERE launch_mass_kg IS NOT NULL
                                 AND span_m IS NOT NULL
                                 AND contractor IS NOT NULL) AS tagged,
               count(*) FILTER (WHERE power_watts IS NOT NULL) AS powered
          FROM satellite_specs_resolved
    """)[0]
    print(f"    objects with any spec at all : {r.resolved:>7,}")
    print(f"    with BOTH mass and span      : {r.both:>7,}  "
          f"<-- the chart's points")
    print(f"    ... and a builder to tag it  : {r.tagged:>7,}")
    print(f"    with power (UCS only)        : {r.powered:>7,}")
    if r.powered == 0:
        print("    Power is absent because UCS has not been loaded. The "
              "chart is\n    mass x span until it is, and UCS stops at "
              "2023-05-01 regardless.")


def by_object_type(conn) -> None:
    """A rocket stage has a mass and a span and belongs on no chart
    about the space industry."""
    for r in _rows(conn, """
        SELECT coalesce(s.object_type, 'UNRECORDED') AS kind,
               count(*) AS n,
               count(*) FILTER (WHERE r.launch_mass_kg IS NOT NULL
                                 AND r.span_m IS NOT NULL) AS plottable
          FROM satellite_specs_resolved r
          JOIN satellites s USING (norad_id)
         GROUP BY 1 ORDER BY 3 DESC
    """):
        print(f"    {r.kind:<14} {r.n:>7,} rows   "
              f"{r.plottable:>7,} plottable")


def payloads_by_decade(conn) -> None:
    for r in _rows(conn, """
        SELECT CASE WHEN s.launch_date IS NULL THEN 'unknown'
                    ELSE (extract(year FROM s.launch_date)::int / 10 * 10)
                         || 's' END AS decade,
               count(*) AS n,
               count(*) FILTER (WHERE r.launch_mass_kg IS NOT NULL
                                 AND r.span_m IS NOT NULL) AS plottable
          FROM satellite_specs_resolved r
          JOIN satellites s USING (norad_id)
         WHERE s.object_type = 'PAYLOAD'
         GROUP BY 1 ORDER BY 1
    """):
        print(f"    {r.decade:<10} {r.n:>7,} rows   "
              f"{r.plottable:>7,} plottable")


def estimates(conn) -> None:
    r = _rows(conn, """
        SELECT count(*) FILTER (WHERE r.launch_mass_kg IS NOT NULL
                                 AND r.span_m IS NOT NULL) AS points,
               count(*) FILTER (WHERE r.launch_mass_kg IS NOT NULL
                                 AND r.span_m IS NOT NULL
                                 AND r.launch_mass_flag = '?') AS est
          FROM satellite_specs_resolved r
          JOIN satellites s USING (norad_id)
         WHERE s.object_type = 'PAYLOAD'
    """)[0]
    if not r.points:
        print("    No plottable payloads, so nothing to qualify.")
        return
    pct = 100.0 * r.est / r.points
    print(f"    payload points           : {r.points:>7,}")
    print(f"    whose mass is an estimate: {r.est:>7,}  ({pct:.1f}%)")
    print("    GCAT's '?' means good to about 20%. Those points need to "
          "be drawn\n    differently, or the chart asserts a precision "
          "nobody claimed.")


def extremes(conn) -> None:
    """Axis ranges, and a look for values that cannot be right."""
    r = _rows(conn, """
        SELECT min(r.launch_mass_kg) AS min_mass,
               max(r.launch_mass_kg) AS max_mass,
               min(r.span_m) AS min_span, max(r.span_m) AS max_span
          FROM satellite_specs_resolved r
          JOIN satellites s USING (norad_id)
         WHERE s.object_type = 'PAYLOAD'
           AND r.launch_mass_kg IS NOT NULL AND r.span_m IS NOT NULL
    """)[0]
    print(f"    mass {r.min_mass:,.2f} .. {r.max_mass:,.0f} kg")
    print(f"    span {r.min_span:,.2f} .. {r.max_span:,.1f} m")
    print("    Four orders of magnitude on each axis means log scales, "
          "not linear.")


def top_builders(conn) -> None:
    for r in _rows(conn, """
        SELECT r.contractor, count(*) AS n
          FROM satellite_specs_resolved r
          JOIN satellites s USING (norad_id)
         WHERE s.object_type = 'PAYLOAD'
           AND r.launch_mass_kg IS NOT NULL AND r.span_m IS NOT NULL
           AND r.contractor IS NOT NULL
         GROUP BY 1 ORDER BY 2 DESC LIMIT 12
    """):
        print(f"    {str(r.contractor)[:34]:<36} {r.n:>7,}")
    print("\n    These are resolved company names, not OrgCodes - the "
          "raw code is in\n    contractor_code. Two things measured "
          "2026-12-22 and worth knowing:")
    print("    - GCAT's Manufacturer can be a COUNTRY code (PL is Poland, "
          "Type CY).\n      Of 27,295 tagged payloads, exactly 1 is a "
          "country. Checked, not feared.")
    print("    - orgs.tsv has a Parent column, but rolling up to it is "
          "the WRONG move:\n      only 6,358 of 27,295 have a parent, "
          "and the top ones are historical\n      Soviet bureaus and "
          "'Lockheed Aircraft Corporation'. It is a lineage\n      "
          "pointer, not current corporate ownership. Facility-level "
          "names stay.")


def main() -> int:
    try:
        engine = get_engine()
        with engine.connect() as conn:
            section(conn, "ROWS BY SOURCE", by_source)
            section(conn, "WHAT IS PLOTTABLE", plottable)
            section(conn, "BY OBJECT TYPE", by_object_type)
            section(conn, "PAYLOADS BY LAUNCH DECADE", payloads_by_decade)
            section(conn, "MEASUREMENT VS ESTIMATE", estimates)
            section(conn, "AXIS RANGES", extremes)
            section(conn, "BUILDERS, BY PLOTTABLE PAYLOADS", top_builders)
    except RuntimeError as exc:
        print(f"\n{exc}")
        return 1
    except (SQLAlchemyError, OSError) as exc:
        print("\n  The database is not reachable.")
        print(f"    {brief_db_error(exc)}")
        hint = db_hint(str(exc))
        if hint:
            print(f"    {hint}")
        print("    Nothing was read and nothing was written.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
