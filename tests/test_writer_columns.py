"""
Guards the batched writers against schema drift.

`execute_values` positions values by tuple order. If a writer's column list
stops matching the real table, values land in the wrong columns - and with
ON CONFLICT DO UPDATE that corrupts existing rows silently: no error, no
constraint violation, just wrong data.

NOTE ON WHAT IS WORTH TESTING. The first version of this file compared each
writer's column list against its own INSERT statement. That is tautological:
the SQL is an f-string built FROM the column list, so they cannot disagree.
Swapping two columns still passed. The meaningful invariant is the writer
against 001_core_schema.sql - the one thing that can actually drift, because
the schema lives in a different repository.

No database, no network - the schema is parsed from the .sql file.
"""
import os
import pathlib
import re

import pytest

pytest.importorskip("sqlalchemy", reason="writer.py requires sqlalchemy")

from src.db import writer  # noqa: E402

#: 001_core_schema.sql lives in the sibling infrastructure repo. CI checks
#: that repo out somewhere else, so allow an explicit override.
SCHEMA = pathlib.Path(
    os.environ.get("SCHEMA_SQL_PATH")
    or (pathlib.Path(__file__).resolve().parents[2]
        / "satellite-platform-infrastructure" / "schema" / "001_core_schema.sql")
)

#: Set in CI. Turns "schema not available, skip" into a hard failure.
#:
#: These three tests are the only guard against writer.py and the schema
#: drifting apart, and the schema lives in a different repository - so the
#: default is to skip when it is absent, which is right on a machine that
#: only has one repo checked out. In CI that same skip would mean the
#: guard silently never runs while the job reports green, which is the
#: failure mode this project keeps hitting. Make it loud there.
REQUIRE_SCHEMA = bool(os.environ.get("REQUIRE_SCHEMA"))


def _require_schema() -> None:
    if SCHEMA.exists():
        return
    message = (f"001_core_schema.sql not found at {SCHEMA}. Check out "
               f"satellite-platform-infrastructure beside this repo, or set "
               f"SCHEMA_SQL_PATH.")
    if REQUIRE_SCHEMA:
        pytest.fail(message + " REQUIRE_SCHEMA is set, so this guard must run.")
    pytest.skip(message)


def _migration_files() -> list:
    """
    Every .sql in the schema directory, in filename order.

    The guard used to read 001_core_schema.sql alone. That was correct
    while it was the only file, and becomes wrong the moment a migration
    adds a column: writer.py would legitimately write `users`, the guard
    would look only at the original CREATE TABLE, and it would fail
    claiming the schema has no such column. A guard that fires on correct
    code is worse than no guard, because it gets disabled.
    """
    return sorted(SCHEMA.parent.glob("*.sql"))


_ADD_COLUMN = re.compile(
    r"ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_][a-z0-9_]*)",
    re.I)


def _added_columns(table: str) -> list:
    """
    Columns introduced by ALTER TABLE ... ADD COLUMN in later migrations,
    in the order the migrations apply them.
    """
    found = []
    for path in _migration_files():
        sql = path.read_text(encoding="utf-8")
        # Strip comments first: 004 documents the columns it is *not*
        # adding, and those must not be mistaken for real ones.
        sql = "\n".join(l for l in sql.splitlines()
                         if not l.strip().startswith("--"))
        for stmt in re.split(r";", sql):
            m = re.search(rf"ALTER\s+TABLE\s+{table}\b", stmt, re.I)
            if not m:
                continue
            for col in _ADD_COLUMN.findall(stmt):
                if col not in found:
                    found.append(col)
    return found


def _table_columns(table: str) -> list:
    """
    Column names for one CREATE TABLE, in declaration order.

    Searches every migration, not just 001. The guard already knew that
    a later migration can ADD COLUMN to an existing table; it did not
    know a later migration can CREATE a table. 006_catalog_events.sql
    made that difference visible — the same blind spot one level up, and
    the same failure mode: a guard firing on correct code, which is worse
    than no guard because it gets disabled.
    """
    _require_schema()
    m = None
    for path in _migration_files():
        m = re.search(rf"CREATE TABLE IF NOT EXISTS {table}\s*\((.*?)\n\);",
                      path.read_text(encoding="utf-8"), re.S | re.I)
        if m:
            break
    assert m, (f"{table} is not created by any migration in "
               f"{SCHEMA.parent}")

    cols = []
    for line in m.group(1).splitlines():
        line = line.split("--")[0].strip()
        if not line or line.upper().startswith(("UNIQUE", "PRIMARY KEY",
                                                "FOREIGN KEY", "CONSTRAINT",
                                                "CHECK")):
            continue
        name = line.split()[0].strip(",")
        if name:
            cols.append(name)

    # Columns added by later migrations count too.
    cols.extend(c for c in _added_columns(table) if c not in cols)
    return cols


#: Columns owned by a writer other than the one under test.
#:
#: Until 2026-09-04 this test assumed one writer owned each table, which
#: was true. Migration 004 breaks that for `satellites`: the 2-hourly TLE
#: fetch owns the orbital columns, and a Phase 2 enrichment pass will own
#: attribution provenance. Listing them here is not a way to silence the
#: guard - the columns are still required to exist in the schema, and a
#: typo in this set fails the test. It records the ownership split so an
#: orphaned column cannot hide in it.
OWNED_BY_ENRICHMENT = {
    # 004_catalog_provenance.sql
    "users", "data_source", "match_method", "source_confidence",
    "matched_at",
    # 005_owner_code.sql - SATCAT's OWNER verbatim. Deliberately not in
    # _SATELLITE_COLUMNS: the 2-hourly CelesTrak fetch has no owner data
    # to write, and adding it there would mean passing NULL twelve times
    # a day into a column enrichment owns.
    "owner_code",
    # 008_deployment_date.sql - GCAT's LDate, via seed_gcat.py. Not in
    # _SATELLITE_COLUMNS for the same reason as owner_code: the 2-hourly
    # CelesTrak fetch has no deployment data, and putting it there would
    # pass NULL twelve times a day into a column enrichment owns.
    "deployment_date",
    # 011_organizations.sql - GCAT's Owner code, the exact key to
    # organizations(code). Same owner and the same reasoning as
    # deployment_date: seed_gcat.py has it, the CelesTrak fetch does not.
    #
    # Note this is the third column to arrive by exactly this route, which
    # is a shape worth naming: every field that makes the catalogue useful
    # for anything other than propagation comes from enrichment, not from
    # the 2-hourly fetch. The split is the architecture, not an exception
    # to it.
    "operator_code",
}


@pytest.mark.parametrize("writer_cols,table,generated,owned_elsewhere", [
    (writer._SATELLITE_COLUMNS, "satellites",
     {"id", "last_updated", "created_at"}, OWNED_BY_ENRICHMENT),
    (writer._VISIBILITY_COLUMNS, "visibility_windows",
     {"id", "created_at"}, set()),
    (writer._TLE_HISTORY_COLUMNS, "tle_history",
     {"id", "fetched_at"}, set()),
    # 006_catalog_events.sql. detected_at/updated_at are database
    # defaults; everything else this writer names.
    ([c for c, _ in writer._CATALOG_EVENT_COLUMNS], "catalog_events",
     {"id", "detected_at", "updated_at"}, set()),
], ids=["satellites", "visibility_windows", "tle_history",
        "catalog_events"])
def test_writer_columns_match_schema(writer_cols, table, generated,
                                     owned_elsewhere):
    """
    Every column the writer names must exist in the table, and every column
    in the table must be written by this writer, filled by the database, or
    explicitly owned by another writer.
    """
    schema_cols = _table_columns(table)
    unknown = [c for c in writer_cols if c not in schema_cols]
    assert not unknown, f"{table}: writer names columns not in the schema: {unknown}"

    # A column named as owned elsewhere must still exist - otherwise this
    # set becomes a place for typos and deleted columns to hide.
    missing = sorted(c for c in owned_elsewhere if c not in schema_cols)
    assert not missing, (
        f"{table}: OWNED_BY_ENRICHMENT names columns no schema file "
        f"declares: {missing}. This test reads schema/*.sql, so it means "
        f"the migration file is missing from the repo or the name is "
        f"misspelt - not that the migration has not been applied to the "
        f"database, which this test cannot see."
    )

    unwritten = [c for c in schema_cols
                 if c not in writer_cols
                 and c not in generated
                 and c not in owned_elsewhere]
    assert not unwritten, (
        f"{table}: schema has columns nothing writes: {unwritten}. Add them "
        "to the writer's column list, to `generated` if the database fills "
        "them, or to OWNED_BY_ENRICHMENT if another writer owns them."
    )


def test_visibility_payload_keys_match_column_list():
    """
    insert_visibility_windows builds dicts, then converts them to tuples with
    `tuple(row[c] for c in _VISIBILITY_COLUMNS)`. A key present in one and not
    the other raises KeyError at runtime, inside a scheduled job. Catch it here.
    """
    src = pathlib.Path(writer.__file__).read_text(encoding="utf-8")
    body = src[src.index("def insert_visibility_windows"):
               src.index("def upsert_imagery_scene")]
    payload_block = body[body.index("payload.append({"):body.index("})", body.index("payload.append({"))]
    keys = set(re.findall(r'"(\w+)":', payload_block))
    assert keys == set(writer._VISIBILITY_COLUMNS), (
        f"payload keys and _VISIBILITY_COLUMNS disagree.\n"
        f"  only in payload: {keys - set(writer._VISIBILITY_COLUMNS)}\n"
        f"  only in columns: {set(writer._VISIBILITY_COLUMNS) - keys}"
    )


def test_satellite_template_arity_matches_columns():
    placeholders = writer._SATELLITE_VALUES_TEMPLATE.count("%s")
    assert placeholders == len(writer._SATELLITE_COLUMNS)
    assert "now()" in writer._SATELLITE_VALUES_TEMPLATE


@pytest.mark.parametrize("sql,name", [
    (writer._UPSERT_SATELLITE_SQL, "satellites"),
    (writer._UPSERT_VISIBILITY_SQL, "visibility_windows"),
    (writer._INSERT_TLE_HISTORY_SQL, "tle_history"),
])
def test_batched_sql_uses_values_placeholder(sql, name):
    """
    execute_values needs a single `VALUES %s`. A statement reverted to named
    parameters would silently fall back to the per-row path that cost a week
    of TLE writes in August 2026.
    """
    assert "VALUES %s" in sql, f"{name} is not in execute_values form"


def test_bulk_upsert_rejects_wrong_arity():
    with pytest.raises(ValueError, match="arity"):
        writer._bulk_upsert("INSERT INTO t (a, b) VALUES %s",
                            [(1, 2), (3,)], template="(%s, %s)")


def test_gcat_fill_only_names_real_columns():
    """
    seed_gcat.FILL_ONLY is read by both its survey and its apply. A name
    that is not a descriptive attribution column would make the survey
    print a promise the writer does not keep -- and the writer rejects it
    at call time, which is far too late to be reading a report by.
    """
    from src.catalog import seed_gcat
    from src.db import writer as w
    unknown = set(seed_gcat.FILL_ONLY) - set(w._ATTRIBUTION_DESCRIPTIVE)
    assert not unknown, (
        f"seed_gcat.FILL_ONLY names non-columns: {sorted(unknown)}")


# ---------------------------------------------------------------------
# satellite_specs (024, re-keyed by 025)
# ---------------------------------------------------------------------

_ADD_PK = re.compile(
    r"ALTER\s+TABLE\s+(?:ONLY\s+)?(\w+)\s+ADD\s+PRIMARY\s+KEY\s*\(([^)]*)\)",
    re.I | re.S)


def _primary_key(table: str) -> tuple:
    """
    The table's primary key AS THE MIGRATIONS LEAVE IT, which is not
    always where it started.

    024 created satellite_specs keyed on norad_id alone. 025 re-keys it
    on (norad_id, data_source) because GCAT and UCS describe the same
    object with different fields, so one row per object meant one source
    silently overwriting the other. Reading only the CREATE TABLE would
    therefore report a key the database has not had since 025, which is
    the same blind spot _table_columns' docstring describes one level
    up: a guard that fires on correct code gets disabled.
    """
    _require_schema()
    key = None
    for path in _migration_files():
        sql = "\n".join(l for l in path.read_text(encoding="utf-8").splitlines()
                        if not l.strip().startswith("--"))
        for stmt in re.split(r";", sql):
            # A later ADD PRIMARY KEY wins over an earlier one.
            for t, cols in _ADD_PK.findall(stmt):
                if t.lower() == table.lower():
                    key = tuple(c.strip() for c in cols.split(","))
            if key is None:
                m = re.search(
                    rf"CREATE TABLE IF NOT EXISTS {table}\s*\((.*)",
                    stmt, re.S | re.I)
                if m:
                    for line in m.group(1).splitlines():
                        line = line.split("--")[0].strip()
                        if re.search(r"\bPRIMARY\s+KEY\b", line, re.I):
                            inline = re.match(r"([a-z_][a-z0-9_]*)\s", line, re.I)
                            if inline:
                                key = (inline.group(1),)
                            break
    assert key, f"no primary key found for {table}"
    return key


def test_spec_upsert_key_matches_the_schema_primary_key():
    """
    ON CONFLICT must name the real unique constraint or Postgres rejects
    the statement outright -- but only at write time, against a live
    database, which on this project has meant discovering it after a
    migration has already been applied and pushed.

    This is the guard AD-128 asks for: scoped to the repository rather
    than to the file where the lesson was learned, so it fires for the
    next writer too, without anyone remembering it exists.
    """
    assert writer._SPEC_KEY == _primary_key("satellite_specs"), (
        f"writer._SPEC_KEY is {writer._SPEC_KEY} but the migrations leave "
        f"satellite_specs keyed on {_primary_key('satellite_specs')}")


def test_spec_upsert_does_not_update_its_own_key():
    """
    A key column in the SET list is not an error, it is a tell: it means
    the list was built without reference to the key, and the next person
    to change the key will not think to change the list.
    """
    for col in writer._SPEC_KEY:
        assert f"{col} = EXCLUDED.{col}" not in writer._UPSERT_SPECS_SQL, (
            f"{col} is part of the conflict key and must not be in SET")


def test_spec_columns_exist_in_the_schema():
    """
    execute_values positions by tuple order, so a column the table does
    not have shifts every value after it into the wrong column -- and
    with ON CONFLICT DO UPDATE that corrupts rows silently.
    """
    real = set(_table_columns("satellite_specs"))
    unknown = [c for c in writer._SPEC_COLUMNS if c not in real]
    assert not unknown, (
        f"_SPEC_COLUMNS names columns satellite_specs does not have: "
        f"{unknown}")


def test_every_gcat_and_ucs_field_has_somewhere_to_land():
    """
    The fields each source actually carries, asserted against the
    writer's column list rather than against a comment.

    GCAT's physical data (checked 2026-12-22 against its own column
    documentation) and UCS's power are the whole reason 024 and 025
    exist. If a column list loses one of them, the seeder keeps running
    and the axis quietly goes missing from the chart.
    """
    needed = {
        # GCAT satcat: mass, dimensions, builder -- and the quality flags
        # without which an estimate plots as a measurement.
        "launch_mass_kg", "dry_mass_kg", "tot_mass_kg",
        "length_m", "diameter_m", "span_m", "shape",
        "contractor_code", "bus", "motor",
        "launch_mass_flag", "span_flag",
        # UCS: the only source of power that has been found.
        "power_watts", "users", "purpose",
        # provenance, per 025
        "data_source", "as_of_date",
    }
    missing = needed - set(writer._SPEC_COLUMNS)
    assert not missing, f"_SPEC_COLUMNS is missing {sorted(missing)}"


#: A per-field resolution in satellite_specs_resolved, with the
#: delimiter that follows it - which is what says whether this source is
#: the preferred one or a fallback.
#:
#:    coalesce(max(c) FILTER (... 'gcat'),     -> ','  first arm, PREFERRED
#:             max(c) FILTER (... 'ucs'))      -> ')'  later arm, fallback
#:    max(c) FILTER (... 'gcat') AS c,         -> 'AS' sole source
#:
#: The distinction is the whole test. A fallback arm naming a source
#: that writes nothing is harmless - the coalesce falls through. A
#: PREFERRED or SOLE arm naming a source that writes nothing resolves to
#: NULL and reads downstream as "that source does not have this".
_RESOLVED = re.compile(
    r"max\(\s*([a-z_][a-z0-9_]*)\s*\)\s*FILTER\s*\(\s*WHERE\s+"
    r"data_source\s*=\s*'(gcat|ucs)'\s*\)\s*(,|\)|AS)", re.I | re.S)

#: Columns the view names GCAT as preferred source for, which the GCAT
#: seeder cannot supply. NOT a silencer: each is asserted to be a real
#: column AND to still be one the view prefers gcat for, so a stale
#: entry fails the test rather than sitting here forever.
#:
#: EMPTY, AND THAT IS THE POINT. It held orbit_class for about an hour.
#: GCAT's OpOrbit is geometry (LEO/S, LLEO/I, GEO/ID) and seed_gcat.py
#: maps it to orbit_type deliberately, because SATCAT's ORBIT_TYPE is a
#: disposition and not geometry; deriving a CLASS means deciding whether
#: 'LLEO' is 'LEO', a mapping nobody has written down, so inventing one
#: would be AD-115. UCS carries "Class of Orbit" explicitly, so 026
#: flipped the preference and the staleness assertion below then
#: demanded this entry be removed. A documented exception that the test
#: itself evicts once it is fixed is the only kind worth having.
GCAT_CANNOT_SUPPLY: set = set()


def test_every_column_the_view_resolves_from_gcat_is_actually_written():
    """
    satellite_specs_resolved resolves a set of columns "from gcat". If a
    seeder never writes one of them, the view resolves it faithfully to
    NULL and every consumer reads an empty column as "GCAT does not have
    this".

    That is not hypothetical. On 2026-12-22, --apply reported
    contractor_code at 100.0% coverage and check_specs_coverage.py
    reported "... and a builder to tag it: 0" over the same 16,049 rows:
    FIELDS put GCAT's Manufacturer into contractor_code and NOTHING
    wrote contractor, so the view was correct and the answer was empty.
    The apply was telling the truth about the wrong column.

    Scoped to the repository rather than to that column, per AD-128, so
    it fires for the next one too.
    """
    _require_schema()

    # THE LAST DEFINITION WINS, NOT THE UNION OF ALL OF THEM.
    #
    # The first version of this unioned every migration's resolutions
    # together. 026 CREATE OR REPLACEs the view to flip one preference,
    # so 025's superseded text still named gcat as preferred for
    # orbit_class and the staleness assertion below could never fire -
    # the guard was holding its own exception list immortal. Same shape
    # as _primary_key, where a later ADD PRIMARY KEY wins over an
    # earlier one, and the same shape as the bug this whole test exists
    # to catch: reading a definition that is no longer in force.
    relied_on = None
    for path in _migration_files():
        sql = path.read_text(encoding="utf-8")
        if not re.search(r"VIEW\s+satellite_specs_resolved", sql, re.I):
            continue
        relied_on = {
            col for col, src, delim in _RESOLVED.findall(sql)
            if src.lower() == "gcat" and delim.strip().upper() in (",", "AS")
        }
    assert relied_on, "no gcat-preferred columns found - did the view move?"

    from src.catalog import seed_gcat_specs as g
    # Written straight from a GCAT column, plus the ones build() derives
    # or stamps itself.
    written = set(g.FIELDS.values()) | {
        "contractor",      # resolved from Manufacturer via orgs.tsv
        "data_source", "as_of_date", "source_file",
    }
    orphans = sorted(relied_on - written - GCAT_CANNOT_SUPPLY)
    assert not orphans, (
        f"satellite_specs_resolved prefers gcat for {orphans} but the "
        f"gcat seeder writes nothing into them")

    # The exception list cannot hide a typo or a column that no longer
    # exists: every name in it has to be real, and has to still be one
    # the view actually prefers gcat for.
    # Vacuous while GCAT_CANNOT_SUPPLY is empty, which is the desired
    # state. They exist so that the moment someone adds an entry, it has
    # to be a real column and a real current preference.
    real = set(_table_columns("satellite_specs"))
    assert GCAT_CANNOT_SUPPLY <= real, (
        f"GCAT_CANNOT_SUPPLY names non-columns: "
        f"{sorted(GCAT_CANNOT_SUPPLY - real)}")
    assert GCAT_CANNOT_SUPPLY <= relied_on, (
        f"GCAT_CANNOT_SUPPLY is stale - the view no longer prefers gcat "
        f"for {sorted(GCAT_CANNOT_SUPPLY - relied_on)}, so remove it")


def test_coverage_report_names_the_columns_the_chart_tags_with():
    """contractor dropped out of the coverage report once and the 0 went
    unnoticed for a full apply. It is the column the chart's tags come
    from, so its absence from the report is itself the defect."""
    from src.catalog import seed_gcat_specs as g
    for col in ("launch_mass_kg", "span_m", "contractor",
                "contractor_code"):
        assert col in g.COVERAGE, f"{col} is not reported by --survey"


# ---------------------------------------------------------------------
# The claim contract (028)
# ---------------------------------------------------------------------

#: Every table that records what a SOURCE SAYS about a subject.
#:
#: Adding a claim table means adding it here. That is not a loophole:
#: the discovery test below fails if a table carries contract columns
#: and is missing from this list, so a new claim table cannot comply
#: halfway and go unnoticed.
CLAIM_TABLES = ("cost_claims", "satellite_attribution", "satellite_specs")

#: The contract, taken from cost_claims (021) rather than invented.
#: 028's header argues each one.
CONTRACT_COLUMNS = ("as_of_date", "published_date", "method",
                    "derivation_basis", "source_url", "confidence_basis")

_CHECK = re.compile(
    r"ALTER\s+TABLE\s+(\w+)\s+ADD\s+CONSTRAINT\s+(\w+)\s+CHECK\s*\((.*?)\);",
    re.I | re.S)


def _checks(table: str) -> dict:
    """Every CHECK constraint on a table, by name, across migrations."""
    _require_schema()
    out = {}
    for path in _migration_files():
        for t, name, body in _CHECK.findall(
                path.read_text(encoding="utf-8")):
            if t.lower() == table.lower():
                out[name.lower()] = " ".join(body.split())
    return out


@pytest.mark.parametrize("table", CLAIM_TABLES)
def test_every_claim_table_carries_the_contract(table):
    """
    One claim model across three typed homes.

    By 2026-12-22 this platform had three places where a source says
    something, built months apart: cost_claims (the fullest),
    satellite_attribution, and satellite_specs — the newest and the
    thinnest, because it was built in an afternoon to get a chart
    working.

    The stated plan is one database fed by news, company, technology
    and government sources with the truth of each assessable. That
    cannot rest on three models that disagree about what a claim is,
    and a comment saying so would not survive the fourth table.
    """
    cols = set(_table_columns(table))
    missing = [c for c in CONTRACT_COLUMNS if c not in cols]
    # satellite_attribution keeps `source_confidence`, not renamed to
    # `confidence`: renaming it would break writer.py's
    # _ATTRIBUTION_COLUMNS and seed_gcat in the same commit as a schema
    # change, which is a bad trade for a tidier name.
    has_conf = "confidence" in cols or "source_confidence" in cols
    assert not missing, f"{table} is missing contract columns: {missing}"
    assert has_conf, f"{table} records no confidence at all"


@pytest.mark.parametrize("table", CLAIM_TABLES)
def test_every_claim_table_enforces_the_two_rules(table):
    """
    The rules are enforced by the DATABASE, not by whichever importer
    remembered them.

    An inference without a basis is an assertion wearing a method name.
    A confidence score without a basis is a number pretending to be a
    judgement (AD-052). Both are rejected at write time, which is the
    only place a rule survives contact with a seeder written in a
    hurry.
    """
    checks = _checks(table)
    blob = " ".join(checks.values()).lower()
    assert "derivation_basis" in blob, (
        f"{table} does not require a basis for a derived or inferred "
        f"claim")
    assert "'inferred'" in blob, (
        f"{table} has no method vocabulary constraint")
    assert "confidence" in blob and "_basis" in blob, (
        f"{table} lets a confidence score exist without a basis")


def test_no_claim_table_hides_outside_the_list():
    """
    Forward-detecting, and the reason CLAIM_TABLES is not a loophole.

    A new table that carries `derivation_basis` or `confidence_basis`
    is a claim table whatever it is called. If one appears and is not
    listed above, it has adopted half the contract and nobody has
    checked the other half — which is precisely how the three
    mechanisms this migration unifies came to differ in the first
    place.
    """
    _require_schema()
    created = set()
    for path in _migration_files():
        sql = path.read_text(encoding="utf-8")
        for m in re.finditer(
                r"CREATE TABLE IF NOT EXISTS (\w+)", sql, re.I):
            created.add(m.group(1).lower())
    bearing = {
        t for t in created
        if {"derivation_basis", "confidence_basis"} & set(_table_columns(t))
    }
    unlisted = sorted(bearing - {t.lower() for t in CLAIM_TABLES})
    assert not unlisted, (
        f"{unlisted} carry claim-contract columns but are not in "
        f"CLAIM_TABLES, so nothing checks the rest of the contract "
        f"against them")


def test_a_constraint_on_a_populated_table_backfills_first():
    """
    028 shipped, was pushed, and failed on the real database:

        check constraint "attr_confidence" ... is violated by some row

    It had been verified against a test cluster whose one
    satellite_attribution row had source_confidence NULL — and a rule
    about "a confidence without a basis" cannot fire on a NULL. The
    check was proved against data incapable of breaking it, which is
    the same family as AD-126, where a guard was satisfied in a
    function that could not exercise it.

    seed_gcat has written GCAT_CONFIDENCE = 0.95 on every claim since
    September. Adding the rule without filling the new column first
    could only fail.

    This asserts the backfill is still there and still runs BEFORE the
    constraint, because the obvious tidy-up — deleting an UPDATE that
    looks like a one-off — would make the migration unrunnable against
    any database that has not already had it applied.
    """
    _require_schema()
    path = [p for p in _migration_files()
            if p.name.startswith("028_")]
    assert path, "028 is missing"
    sql = path[0].read_text(encoding="utf-8")

    update_at = sql.find("UPDATE satellite_attribution SET confidence_basis")
    constraint_at = sql.find("ADD CONSTRAINT attr_confidence")
    assert update_at != -1, (
        "028 adds a confidence rule to a populated table and no longer "
        "backfills confidence_basis — it will fail on any database "
        "where seed_gcat has run")
    assert constraint_at != -1
    assert update_at < constraint_at, (
        "the backfill must run before the constraint, or the migration "
        "aborts on its own data")
