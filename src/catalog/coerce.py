"""
Turning source text into values the schema will accept, once.

WHY THIS IS ITS OWN MODULE
==========================
These four functions were written inside seed_ucs.py, which was correct
while UCS was the only source of per-object physical data. On 2026-12-22
GCAT's main catalog turned out to carry mass, dimensions and the builder
too, and a second seeder needed the same coercions.

Copying them would mean two definitions of what counts as a missing
value, and the project has already paid for that shape twice: a report
and the behaviour it describes cannot be allowed to come from two
places (seed_gcat's FILL_ONLY comment), and the same lesson appears
again as AD-112. So they move here and both seeders import them.

WHAT "MISSING" MEANS, AND WHY ZERO IS MISSING
=============================================
024 CHECKs that every mass, dimension and lifetime is positive. The
sources both use zero as a placeholder rather than as a measurement:
UCS writes 0 in power for satellites it has no figure for, and GCAT
writes 0 in Mass for debris and components. A zero that reaches the
database is either a constraint violation that kills a 15,000-row
transaction, or - worse, if the CHECK were ever relaxed - a satellite
plotted at the origin of a mass-power chart as though someone had
measured it.

So zero becomes NULL here, at the edge, where the file is still in
view. "Unknown" is a value this schema can hold. A false zero is not.
"""
from __future__ import annotations

import re
from datetime import date, datetime

#: Spellings of "no value" seen in UCS and GCAT files.
#:
#: GCAT uses a bare '-' and sometimes '?'; UCS uses 'N/A' and blanks.
#: Matched case-insensitively after stripping.
MISSING = ("", "na", "n/a", "-", "--", "?", "unknown", "unk", "none", "null")


def as_float(v) -> "float | None":
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s.lower() in MISSING:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        f = float(m.group(0))
    except ValueError:
        return None
    return f if f > 0 else None


def as_int(v) -> "int | None":
    f = as_float(v)
    return int(f) if f is not None else None


def as_date(v) -> "date | None":
    """
    A date from any spelling these two sources use.

    GCAT writes `1998 Nov 20 0640:00` - a time of day appended to a
    month-name date, and sometimes a partial date like `1998 Nov` or
    `1998` when the day is not known. A partial date is NOT guessed into
    the first of the month: it returns None, because a launch date
    invented as the 1st would be indistinguishable from a real one.
    """
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if s.lower() in MISSING:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d", "%d %b %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    # GCAT: 'YYYY Mon DD' with an optional trailing time.
    m = re.match(r"^(\d{4})\s+([A-Za-z]{3})\s+(\d{1,2})\b", s)
    if m:
        try:
            return datetime.strptime(
                f"{m.group(1)} {m.group(2)} {m.group(3)}", "%Y %b %d").date()
        except ValueError:
            return None
    return None


def as_text(v) -> "str | None":
    if v is None:
        return None
    s = str(v).strip()
    if s.lower() in MISSING:
        return None
    return s or None


def as_flag(v) -> "str | None":
    """
    A GCAT quality flag, kept verbatim.

    Deliberately NOT routed through as_text: '?' is a real, documented
    value here - it means the figure is an estimate, hopefully good to
    about 20 percent - and as_text treats '?' as missing. Dropping it
    would turn "we know this is approximate" into "we know nothing",
    which is the one thing the flag exists to prevent.
    """
    if v is None:
        return None
    s = str(v).strip()
    return s or None
