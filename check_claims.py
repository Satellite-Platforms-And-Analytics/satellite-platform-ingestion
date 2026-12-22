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
    """The point of the whole thing."""
    rows = _rows(conn, """
        SELECT attribute,
               count(*) AS contested,
               round(avg(spread_ratio)::numeric, 3) AS avg_spread,
               max(spread_ratio) AS worst
          FROM (
            SELECT subject_id, attribute,
                   min(value_num) AS lo, max(value_num) AS hi,
                   CASE WHEN min(value_num) > 0
                        THEN (max(value_num) - min(value_num))
                             / min(value_num) END AS spread_ratio
              FROM claims
             WHERE value_num IS NOT NULL
             GROUP BY 1, 2
            HAVING count(DISTINCT source) > 1
               AND count(DISTINCT value_num) > 1) q
         GROUP BY 1 ORDER BY 2 DESC
    """)
    total = _rows(conn, """
        SELECT count(*) AS n FROM (
          SELECT subject_id, attribute FROM claims
           WHERE value_num IS NOT NULL
           GROUP BY 1,2 HAVING count(DISTINCT source) > 1) q
    """)[0].n
    if not rows:
        print(f"    {total:,} subject+attribute pairs were comparable, "
              f"and every one of\n    them agrees exactly.")
        if not total:
            print("    Which is a statement about the comparison, not "
                  "about the sources:\n    there was nothing to "
                  "compare.")
        return
    print(f"    out of {total:,} numerically comparable pairs\n")
    for r in rows:
        print(f"    {r.attribute:<22} {r.contested:>7,} objects disagree"
              f"   mean spread {r.avg_spread}   worst {r.worst}")


def worst_examples(conn) -> None:
    for r in _rows(conn, """
        SELECT c.subject_id, c.attribute,
               string_agg(c.source || '=' || c.value_num::text, '  vs  '
                          ORDER BY c.source) AS values,
               (max(c.value_num) - min(c.value_num)) / min(c.value_num)
                   AS spread
          FROM claims c
         WHERE c.value_num IS NOT NULL AND c.value_num > 0
         GROUP BY 1, 2
        HAVING count(DISTINCT c.source) > 1
           AND count(DISTINCT c.value_num) > 1
         ORDER BY spread DESC LIMIT 10
    """):
        print(f"    {r.subject_id:>7}  {r.attribute:<16} "
              f"{str(r.values)[:52]:<54} x{r.spread:.2f}")
    print("\n    A spread is not an error. Launch mass and dry mass are "
          "different\n    quantities, and two catalogues can mean "
          "different things by one\n    word — which is exactly what a "
          "reader needs to see rather than\n    have resolved for them.")


def vintage(conn) -> None:
    for r in _rows(conn, """
        SELECT source, min(as_of_date) AS oldest, max(as_of_date) AS newest,
               count(*) FILTER (WHERE published_date IS NULL) AS no_pub
          FROM claims GROUP BY 1 ORDER BY 1
    """):
        print(f"    {r.source:<18} as_of {str(r.oldest)}..{str(r.newest)}"
              f"   without a published date: {r.no_pub:,}")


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
