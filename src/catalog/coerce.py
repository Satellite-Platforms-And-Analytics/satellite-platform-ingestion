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


#: A range written as one cell: UCS's dry mass carries '1,500-1,900'.
#:
#: The old regex took the first number it saw, so '1,500-1,900' became a
#: confident 1500 with nothing recording that the source declined to be
#: that precise. A range is a statement that the value is not known to
#: the precision a single number implies, and storing its lower bound as
#: though it were a measurement is the same defect as AD-122: a figure
#: that looks deliberate and is not.
_RANGE = re.compile(r"\d\s*(?:-|–|to)\s*\d")


def as_float(v) -> "float | None":
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s.lower() in MISSING:
        return None
    if _RANGE.search(s):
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


#: Qualifiers UCS appends to a figure, documented in its User Guide.
#:
#: BOL and EOL are beginning and end of the planned lifetime. The guide
#: says power "typically decreases over time", so for one satellite
#: these are two different numbers, and 22 of the 579 populated power
#: values state which one they are.
QUALIFIERS = ("BOL", "EOL")


def split_qualifier(v) -> "tuple[str | None, str | None]":
    """
    Separate a figure from a stated basis: '6,800 (EOL)' -> ('6,800',
    'EOL').

    WHY THIS IS NOT JUST STRIPPING THE BRACKETS
    ===========================================
    as_float's number regex already ignores a trailing '(EOL)', so the
    old path stored 6800 and discarded the one word saying what 6800
    meant. End-of-life power is lower than beginning-of-life power for
    the same spacecraft; merging them produces a column where some rows
    are the best case and some the worst, with nothing to tell them
    apart. That is AD-122 exactly - the value survived and its meaning
    did not.

    Returns the basis only when UCS actually stated one. 557 of the 579
    populated values state nothing, and the guide does not say whether
    an unqualified figure is BOL, EOL or neither, so those come back
    None rather than being assumed to be either.
    """
    if v is None:
        return None, None
    s = str(v).strip()
    if not s:
        return None, None
    m = re.search(r"\(\s*([A-Za-z]{2,4})\s*\)\s*$", s)
    if not m:
        return s, None
    word = m.group(1).upper()
    if word not in QUALIFIERS:
        # An unrecognised bracketed word is not silently dropped: the
        # figure is kept and the word is returned so --survey can report
        # a vocabulary nobody has seen before (AD-115).
        return s[: m.start()].strip(), word
    return s[: m.start()].strip(), word
