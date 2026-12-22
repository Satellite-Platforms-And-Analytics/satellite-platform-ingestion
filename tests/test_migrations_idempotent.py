"""
Every migration must be safe to run twice.

WHY
===
The schema directory is the only description of how to rebuild this
database. That claim is only true if the files can actually be applied to
a database that has already seen them — on a fresh project, a staging
copy, or a restore.

On 2026-09-05, while evaluating Supabase's GitHub integration (which
auto-applies migrations on push), a scan found `001_core_schema.sql`
could not be re-run: six `CREATE POLICY` statements with no preceding
`DROP POLICY IF EXISTS`. `CREATE POLICY` has no `IF NOT EXISTS` form, so
a second application fails partway — after some statements have already
taken effect. 006 was written with the drops; 001 predated the habit.

The integration was not adopted, but the fragility was real either way,
and it was invisible because nothing ever re-ran a migration.

This test reuses `split_statements` from the infrastructure repo's
`apply_migration.py` rather than reimplementing it, so the two cannot
disagree about where a statement ends — which they would, since naive
splitting on `;` shreds dollar-quoted function bodies.
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import re

import pytest

SCHEMA_DIR = pathlib.Path(
    os.environ.get("SCHEMA_SQL_PATH")
    or pathlib.Path(__file__).resolve().parents[2]
    / "satellite-platform-infrastructure" / "schema" / "001_core_schema.sql"
).parent

RUNNER = SCHEMA_DIR.parent / "apply_migration.py"
REQUIRE_SCHEMA = bool(os.environ.get("REQUIRE_SCHEMA"))

#: Forms that are safe to apply to a database that already has them.
IDEMPOTENT = re.compile(
    r"^\s*(CREATE\s+(TABLE|INDEX|UNIQUE\s+INDEX|EXTENSION|SCHEMA)"
    r"\s+IF\s+NOT\s+EXISTS"
    r"|CREATE\s+OR\s+REPLACE\s+(FUNCTION|VIEW|PROCEDURE|TRIGGER)"
    r"|ALTER\s+TABLE\s+\w+\s+(ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS"
    r"|ENABLE\s+ROW|DISABLE\s+ROW)"
    # `ALTER VIEW <name> SET (option = value)` sets a reloption to a
    # value. Re-applying sets the same value again and succeeds - there is
    # no "already set" error to hit, the same way ENABLE ROW LEVEL
    # SECURITY has none. Added 2026-09-14 for 010's security_invoker.
    #
    # Deliberately anchored on `SET (`: the reloptions form only. It does
    # not admit `ALTER VIEW x SET SCHEMA y` or a column default, which are
    # different statements with different re-application behaviour.
    r"|ALTER\s+VIEW\s+\w+\s+SET\s+\("
    r"|ALTER\s+DEFAULT\s+PRIVILEGES"
    r"|DROP\s+\w+(\s+\w+)?\s+IF\s+EXISTS"
    r"|COMMENT\s+ON|GRANT|REVOKE)", re.I | re.S)

_DROP_POLICY = re.compile(r'DROP POLICY IF EXISTS "([^"]+)" ON (\w+)', re.I)
_CREATE_POLICY = re.compile(r'CREATE POLICY "([^"]+)" ON (\w+)', re.I)

# The same argument as the policy pair, for constraints.
#
# ALTER TABLE ... ADD CONSTRAINT has no IF NOT EXISTS, exactly like
# CREATE POLICY, so the only way to make it repeatable is to drop it
# first in the same file. 017 does; the checker did not know the pattern
# and reported it on 2026-09-15. Recognising the PAIR is not a
# loosening - an unpaired ADD CONSTRAINT is still caught, which is the
# case that actually breaks a re-run.
_DROP_CONSTRAINT = re.compile(
    r'ALTER TABLE ([\w.]+) DROP CONSTRAINT IF EXISTS ([\w.]+)', re.I)
_ADD_CONSTRAINT = re.compile(
    r'ALTER TABLE ([\w.]+) ADD CONSTRAINT ([\w.]+)', re.I)

# THE GENERAL FORM OF THE RULE ABOVE.
#
# Three times in one day - CREATE POLICY, ADD CONSTRAINT, CREATE VIEW -
# this file met a `DROP ... IF EXISTS x` / `CREATE ... x` pair it did not
# recognise and reported a repeatable migration as broken. The pairing
# argument was never specific to policies; it is simply the only way to
# make any CREATE that lacks an IF NOT EXISTS form repeatable.
#
# So it is written once, for every object kind that has the same
# problem, instead of a fourth special case next week. An UNPAIRED
# CREATE is still flagged, which is the case that actually breaks a
# re-run, and `CREATE OR REPLACE` continues to pass on its own.
_KINDS = (r"MATERIALIZED\s+VIEW|VIEW|INDEX|TABLE|FUNCTION|TRIGGER|TYPE"
          r"|SEQUENCE")
_DROP_OBJECT = re.compile(
    rf'DROP\s+({_KINDS})\s+IF\s+EXISTS\s+([\w."]+)', re.I)
_CREATE_OBJECT = re.compile(
    rf'CREATE\s+(?:UNIQUE\s+)?({_KINDS})\s+([\w."]+)', re.I)


def _obj_key(m) -> tuple:
    return (" ".join(m.group(1).split()).upper(), m.group(2).strip('"').lower())


def _split():
    if not RUNNER.exists():
        msg = f"apply_migration.py not found at {RUNNER}"
        if REQUIRE_SCHEMA:
            pytest.fail(msg + " — REQUIRE_SCHEMA is set.")
        pytest.skip(msg)
    spec = importlib.util.spec_from_file_location("_apply_migration", RUNNER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.split_statements


def _migrations():
    if not SCHEMA_DIR.exists():
        msg = f"schema directory not found at {SCHEMA_DIR}"
        if REQUIRE_SCHEMA:
            pytest.fail(msg + " — REQUIRE_SCHEMA is set.")
        pytest.skip(msg)
    files = sorted(SCHEMA_DIR.glob("*.sql"))
    assert files, f"no migrations in {SCHEMA_DIR}"
    return files


#: A backfill that cannot run twice, because running it once makes its
#: own WHERE clause false.
#:
#: Added 2026-12-22, when 028 had to fill `confidence_basis` on rows
#: seed_gcat had been writing since September before it could add the
#: rule requiring it. Every contract column added to a populated table
#: needs exactly this shape, so there will be more.
#:
#: DELIBERATELY NARROW. It matches only `SET <col> = ... WHERE ...
#: <the same col> IS NULL`. After that statement, no row satisfies the
#: WHERE, so a second application affects nothing — that is provable
#: from the statement itself rather than from a promise in a comment.
#: An UPDATE that sets one column and tests a different one is NOT
#: matched, because its repeatability depends on data this checker
#: cannot see.
_BACKFILL = re.compile(
    r"UPDATE\s+\w+\s+SET\s+(\w+)\s*=(?P<rest>.*)", re.I | re.S)


def _is_self_falsifying_backfill(one: str) -> bool:
    m = _BACKFILL.match(one)
    if not m:
        return False
    col, rest = m.group(1), m.group("rest")
    where = rest.upper().split(" WHERE ", 1)
    if len(where) != 2:
        return False
    return f"{col.upper()} IS NULL" in where[1]


def _offenders(path, split) -> list:
    """Statements in one file that a second application would break on."""
    dropped, bad = set(), []
    for st in split(path.read_text(encoding="utf-8")):
        one = " ".join(st.split())

        m = _DROP_POLICY.match(one)
        if m:
            dropped.add((m.group(1), m.group(2)))
            continue

        m = _CREATE_POLICY.match(one)
        if m:
            # CREATE POLICY has no IF NOT EXISTS. The only way to make it
            # repeatable is to drop it first, in the same file.
            if (m.group(1), m.group(2)) not in dropped:
                bad.append(one[:120])
            continue

        m = _DROP_CONSTRAINT.match(one)
        if m:
            dropped.add((m.group(2).lower(), m.group(1).lower()))
            continue

        m = _ADD_CONSTRAINT.match(one)
        if m:
            if (m.group(2).lower(), m.group(1).lower()) not in dropped:
                bad.append(one[:120])
            continue

        # A DO $$ ... $$ block, judged by its BODY.
        #
        # The checker cannot follow PL/pgSQL, and treating every DO block
        # as safe would be a real hole - a block can contain anything.
        # So the same pairing rule is applied to the body text: for every
        # kind of object the block CREATEs, the body must also DROP that
        # kind IF EXISTS, or guard it with IF NOT EXISTS.
        #
        # KIND-LEVEL, NOT NAME-LEVEL, and deliberately so. A DO block
        # exists precisely to loop over names that are not literals -
        # 019 builds its policy names with format() - so matching names
        # here is not possible and pretending otherwise would be worse
        # than saying which granularity is checked.
        if one.upper().startswith("DO "):
            body = one
            kinds = {k.upper() for k in re.findall(
                r"CREATE\s+(?:UNIQUE\s+)?(POLICY|VIEW|INDEX|TABLE|ROLE"
                r"|FUNCTION|TRIGGER|TYPE|SEQUENCE)", body, re.I)}
            for kind in sorted(kinds):
                guarded = (
                    re.search(rf"DROP\s+{kind}\s+IF\s+EXISTS", body, re.I)
                    or re.search(rf"CREATE\s+{kind}\s+IF\s+NOT\s+EXISTS",
                                 body, re.I)
                    or re.search(r"IF\s+NOT\s+EXISTS\s*\(\s*SELECT", body, re.I)
                )
                if not guarded:
                    bad.append(f"DO block CREATEs {kind} unguarded: "
                               + one[:90])
            continue

        m = _DROP_OBJECT.match(one)
        if m:
            dropped.add(_obj_key(m))
            continue

        # Checked BEFORE the blanket IDEMPOTENT match so that a plain
        # CREATE VIEW is judged on whether its drop exists, rather than
        # falling through to a pattern that never covered it.
        m = _CREATE_OBJECT.match(one)
        if m and "IF NOT EXISTS" not in one.upper() \
                and "OR REPLACE" not in one.upper():
            if _obj_key(m) not in dropped:
                bad.append(one[:120])
            continue

        if IDEMPOTENT.match(st):
            continue
        if "ON CONFLICT" in one.upper() or "IF NOT EXISTS" in one.upper():
            continue
        if _is_self_falsifying_backfill(one):
            continue
        bad.append(one[:120])
    return bad


def test_there_are_migrations_to_check():
    _migrations()


def test_every_migration_can_be_applied_twice():
    split = _split()
    failures = {}
    for path in _migrations():
        bad = _offenders(path, split)
        if bad:
            failures[path.name] = bad
    assert not failures, (
        "these statements would fail on a second application, so the "
        "schema directory cannot rebuild the database it describes:\n"
        + "\n".join(f"  {f}: {s}"
                    for f, ss in failures.items() for s in ss))


def test_every_create_policy_is_preceded_by_its_drop():
    # Called out separately because it is the specific defect found in
    # 001 and the one most likely to recur — a new table's policy is
    # easy to write without the drop.
    split = _split()
    for path in _migrations():
        text = path.read_text(encoding="utf-8")
        dropped = set(_DROP_POLICY.findall(" ".join(text.split())))
        for st in split(text):
            m = _CREATE_POLICY.match(" ".join(st.split()))
            if m:
                assert (m.group(1), m.group(2)) in dropped, (
                    f'{path.name}: CREATE POLICY "{m.group(1)}" on '
                    f'{m.group(2)} has no DROP POLICY IF EXISTS before it. '
                    f'CREATE POLICY has no IF NOT EXISTS form.')


def test_the_backfill_exemption_is_narrow():
    """The exemption added for 028's backfills must not become a hole.

    Only an UPDATE whose WHERE requires the very column it sets to be
    NULL is exempt, because that statement provably matches nothing on
    a second run. Anything else stays flagged.
    """
    ok = ("UPDATE satellite_attribution SET confidence_basis = 'x' "
          "WHERE source = 'gcat' AND confidence_basis IS NULL")
    assert _is_self_falsifying_backfill(ok)

    # Sets one column, tests another: repeatability depends on data.
    nope = ("UPDATE satellite_attribution SET confidence_basis = 'x' "
            "WHERE source_confidence IS NULL")
    assert not _is_self_falsifying_backfill(nope)

    # No WHERE at all: runs again every time.
    assert not _is_self_falsifying_backfill(
        "UPDATE satellite_specs SET method = 'published'")

    # A plain UPDATE with an unrelated predicate.
    assert not _is_self_falsifying_backfill(
        "UPDATE satellites SET status = 'DECAYED' WHERE norad_id = 1")
