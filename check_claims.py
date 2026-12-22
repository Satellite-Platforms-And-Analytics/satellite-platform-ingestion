"""
What every source says, and where they disagree.

    python check_claims.py

WHY THIS EXISTS
===============
028 gave three claim tables one contract and a `claims` view over them.
This is the report that makes the spine useful rather than merely
tidy: it asks what is in there, how it was arrived at, and — the point
of the whole exercise — **where two sources describe the same thing
differently**.

The stated goal is a database fed by news, company, technology and
government sources whose truth is assessable. Assessable means
someone can look. This is the looking.

DISAGREEMENT IS A PRODUCT SURFACE, NOT A DEBUGGING AID
======================================================
021 says that about money and it is just as true here. Two catalogues
giving different masses for one spacecraft is not a bug to be resolved
quietly by whichever importer ran last — it is a fact about how well
the world is measured, and it belongs on screen.

AD-127 is the warning that shapes this: USAspending and SEC EDGAR
could never disagree, because one reports obligations and the other
reports revenue. A conflict detector needs the SAME attribute from two
sources, which is why this report counts attributes carried by more
than one source before it counts anything else — if that number is
zero, nothing else here can mean anything.

Read-only. Every question runs under its own timeout and fails alone
(AD-124), reusing check_write_block's section().
"""
from __future__ import annotations

import sys

from src.env import bootstrap

bootstrap()

from sqlalchemy import text                                   # noqa: E402
from sqlalchemy.exc import SQLAlchemyError                    # noqa: E402

from check_write_block import section                          # noqa: E402
from src.db.writer import brief_db_error, db_hint, get_engine  # noqa: E402


#: Attributes that CHANGE WITH TIME, so two sources differing on them
#: is expected rather than contradictory.
#:
#: Measured 2026-12-22: of 68,248 numerically comparable pairs, every
#: single one was an orbital element. 46,732 "disagreements" were two
#: catalogues reading a moving object at different epochs — a decaying
#: orbit guarantees a different perigee tomorrow, and calling that a
#: conflict is a category error.
#:
#: A spacecraft's launch mass does not change. Its perigee does. Only
#: the first kind can be contradicted.
#:
#: THE DEFAULT IS 'STATIC', DELIBERATELY. An attribute nobody has
#: classified is treated as one where disagreement is real, so a new
#: attribute arrives loud rather than silently excused.
TIME_VARYING = frozenset({
    "perigee_km", "apogee_km", "period_min", "inclination_deg",
    "eccentricity", "mean_motion", "longitude_geo", "tle_epoch",
    "status",
})


def _rows(conn, sql: str):
    return list(conn.execute(text(sql)))


def inventory(conn) -> None:
    for r in _rows(conn, """
        SELECT subject_kind, source, count(*) AS claims,
               count(DISTINCT subject_id) AS subjects,
               count(DISTINCT attribute)  AS attributes
          FROM claims
         GROUP BY 1, 2 ORDER BY 3 DESC
    """):
        print(f"    {r.subject_kind:<12} {r.source:<18} "
              f"{r.claims:>8,} claims  {r.subjects:>7,} subjects  "
              f"{r.attributes:>3} attributes")


def how_arrived_at(conn) -> None:
    """method is the difference between a filing and a guess."""
    for r in _rows(conn, """
        SELECT method, count(*) AS n,
               count(*) FILTER (WHERE derivation_basis IS NOT NULL) AS based,
               count(*) FILTER (WHERE confidence IS NOT NULL) AS scored,
               count(*) FILTER (WHERE source_url IS NOT NULL) AS linked
          FROM claims GROUP BY 1 ORDER BY 2 DESC
    """):
        print(f"    {r.method:<22} {r.n:>8,}   basis {r.based:>7,}   "
              f"scored {r.scored:>7,}   with a URL {r.linked:>7,}")
    print("\n    Everything loaded so far is 'published' — read verbatim "
          "from a\n    catalogue. The other three methods exist for the "
          "sources not yet\n    built: a news figure is reported_"
          "secondhand, a number worked out\n    from two others is "
          "derived or inferred and must say how.")


def can_anything_conflict(conn) -> None:
    """AD-127: two sources that measure different things cannot
    disagree. Before counting disagreements, count whether any
    attribute is even carried by more than one source."""
    r = _rows(conn, """
        SELECT
          (SELECT count(*) FROM (
             SELECT subject_id, attribute FROM claims
              GROUP BY 1,2 HAVING count(DISTINCT source) > 1) a) AS shared,
          (SELECT count(*) FROM (
             SELECT subject_id, attribute FROM claims
              WHERE value_num IS NOT NULL
              GROUP BY 1,2 HAVING count(DISTINCT source) > 1) b)
               AS comparable
    """)[0]
    print(f"    subject+attribute pairs carried by >1 source : "
          f"{r.shared:,}")
    print(f"    ... of which numerically COMPARABLE            : "
          f"{r.comparable:,}")
    # THE DENOMINATOR THE NEXT SECTION USES.
    #
    # First run, 2026-12-22: this section reported 85,452 shared pairs
    # and the next reported no disagreements at all, because 028's view
    # left every satellite_attribution value in value_text with
    # value_num NULL — 401,515 of 402,010 claims invisible to any
    # numeric comparison. The report said the catalogues agree when
    # nothing had been compared.
    #
    # The two numbers are printed together now, from one query, so
    # "nothing disagrees" can never again mean "nothing was compared"
    # without the gap between them being on screen (AD-112, AD-116).
    if r.shared and not r.comparable:
        print("\n    NOTHING IS COMPARABLE. Pairs are shared but no "
              "attribute has a\n    numeric value from two sources, so "
              "the next section can only\n    report zero and that zero "
              "means nothing.")
    elif not r.shared:
        print("    Nothing can conflict. Not a clean bill of health — "
              "it means no\n    two sources describe the same property "
              "of the same thing yet.")
    for x in _rows(conn, """
        SELECT attribute, count(DISTINCT source) AS sources,
               string_agg(DISTINCT source, ', ' ORDER BY source) AS who
          FROM claims GROUP BY 1 HAVING count(DISTINCT source) > 1
         ORDER BY 2 DESC, 1
    """):
        print(f"    {x.attribute:<22} {x.sources} sources: {x.who}")


def disagreements(conn) -> None:
    """Split by whether the attribute can change under you."""
    total = _rows(conn, """
        SELECT count(*) AS n FROM (
          SELECT subject_id, attribute FROM claims
           WHERE value_num IS NOT NULL
           GROUP BY 1,2 HAVING count(DISTINCT source) > 1) q
    """)[0].n
    rows = _rows(conn, """
        SELECT attribute,
               count(*) AS contested,
               round(avg(hi - lo)::numeric, 3)  AS mean_abs,
               round(max(hi - lo)::numeric, 3)  AS worst_abs,
               round(avg(CASE WHEN lo > 0 THEN (hi - lo) / lo END)::numeric,
                     3)                          AS mean_ratio
          FROM (
            SELECT subject_id, attribute,
                   min(value_num) AS lo, max(value_num) AS hi
              FROM claims
             WHERE value_num IS NOT NULL
             GROUP BY 1, 2
            HAVING count(DISTINCT source) > 1
               AND count(DISTINCT value_num) > 1) q
         GROUP BY 1 ORDER BY 2 DESC
    """)
    print(f"    out of {total:,} numerically comparable pairs")
    if not rows:
        print(f"    every one of them agrees exactly.")
        if not total:
            print("    Which is a statement about the comparison, not "
                  "about the sources.")
        return

    # BOTH an absolute and a relative figure, because neither alone is
    # honest across these attributes. (max-min)/min reported 7x for
    # inclinations of 0.01 and 0.08 degrees - a 0.07 degree difference
    # on a GEO satellite, which is nothing. The same ratio on a mass is
    # enormous. A metric that cannot be read without knowing the
    # attribute's scale has to show the scale.
    for kind, want in (("TIME-VARYING — a difference is expected", True),
                       ("STATIC — a difference is a real conflict", False)):
        subset = [r for r in rows
                  if (r.attribute in TIME_VARYING) is want]
        print(f"\n    {kind}")
        if not subset:
            print("      (none)")
            continue
        for r in subset:
            print(f"      {r.attribute:<18} {r.contested:>7,} differ"
                  f"   mean abs {r.mean_abs}"
                  f"   worst abs {r.worst_abs}"
                  f"   mean ratio {r.mean_ratio}")

    static = [r for r in rows if r.attribute not in TIME_VARYING]
    if not static:
        print("\n    NOTHING STATIC IS CONTESTED, AND THAT IS NOT GOOD "
              "NEWS.\n    Every comparable attribute is an orbital "
              "element, which two\n    catalogues read at different "
              "epochs and must differ on. The\n    attributes where a "
              "disagreement would MEAN something - mass,\n    size, "
              "who built it - still have one numeric source each.\n"
              "    AD-127, one level deeper: not two sources, but two "
              "sources of a\n    quantity that can actually be "
              "contradicted.")


def worst_examples(conn) -> None:
    """Ranked by ABSOLUTE difference, and split by kind.

    The first version ordered by (max-min)/min and the resulting top
    ten was eight GEO satellites whose inclinations differ by 0.07
    degrees — 11.5x of nothing. The summary table above was fixed to
    show absolute differences and this list was left on the ratio,
    which is a half-fix: the headline a reader actually looks at kept
    being ranked by the artifact.
    """
    for kind, op in (("STATIC — these are real conflicts", "NOT IN"),
                     ("TIME-VARYING — expect differences; size is the "
                      "question", "IN")):
        varying = ", ".join(f"'{a}'" for a in sorted(TIME_VARYING))
        rows = _rows(conn, f"""
            SELECT subject_id, attribute,
                   string_agg(source || '=' || value_num::text, '  vs  '
                              ORDER BY source) AS values,
                   max(value_num) - min(value_num) AS gap
              FROM claims
             WHERE value_num IS NOT NULL
               AND attribute {op} ({varying})
             GROUP BY 1, 2
            HAVING count(DISTINCT source) > 1
               AND count(DISTINCT value_num) > 1
             ORDER BY gap DESC LIMIT 8
        """)
        print(f"\n    {kind}")
        if not rows:
            print("      (none)")
            continue
        for r in rows:
            print(f"      {r.subject_id:>7}  {r.attribute:<16} "
                  f"{str(r.values)[:46]:<48} gap {r.gap}")

    print("\n    NORAD 100125-100128 are analyst-catalogue objects "
          "(the 100000+\n    range). Four of them differing by "
          "thousands of km of perigee in\n    the same way is a "
          "pattern worth one look, not noise.")


def vintage(conn) -> None:
    for r in _rows(conn, """
        SELECT source, count(*) AS n,
               min(as_of_date) AS oldest, max(as_of_date) AS newest,
               count(*) FILTER (WHERE as_of_date IS NULL) AS no_asof,
               count(*) FILTER (WHERE published_date IS NULL) AS no_pub
          FROM claims GROUP BY 1 ORDER BY 1
    """):
        # min() and max() IGNORE NULLs, so a source whose rows mostly
        # carry no date reported a clean narrow range: gcat printed
        # "2026-12-22..2026-12-22" when only its satellite_specs rows
        # had a date at all. The count of undated rows is what makes
        # the range readable (AD-110: a number needs its denominator).
        print(f"    {r.source:<18} {r.n:>8,} claims   "
              f"as_of {str(r.oldest)}..{str(r.newest)}")
        print(f"    {'':<18} undated: {r.no_asof:>8,} as_of   "
              f"{r.no_pub:,} published")


def main() -> int:
    try:
        with get_engine().connect() as conn:
            section(conn, "WHAT IS IN THE SPINE", inventory)
            section(conn, "HOW EACH CLAIM WAS ARRIVED AT", how_arrived_at)
            section(conn, "CAN ANYTHING CONFLICT AT ALL (AD-127)",
                    can_anything_conflict)
            section(conn, "WHERE SOURCES DISAGREE", disagreements)
            section(conn, "THE TEN WIDEST DISAGREEMENTS", worst_examples)
            section(conn, "VINTAGE BY SOURCE", vintage)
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
