"""
The UCS seeder's contract, as assertions.

The file itself is a manual download and is not in the repository, so
everything testable here is about what the module does with a file's
SHAPE rather than its contents: that it reaches no network, that it maps
the header spellings UCS actually ships, that it refuses rather than
guesses when it cannot, and that a value the schema would reject becomes
NULL here instead of a constraint violation three layers down.

Offline. No database, no network.
"""
from __future__ import annotations

import ast
import pathlib

import pytest

MODULE = (pathlib.Path(__file__).resolve().parent.parent
          / "src" / "catalog" / "seed_ucs.py")


def test_the_seeder_reaches_no_network() -> None:
    """docs/API_USAGE_POLICY.md records UCS as manual download only: the
    source is paused, the data has not changed since 2023-05-01, and a
    fetcher would add a scraping surface against a nonprofit's web host
    in exchange for re-downloading a static file.

    That is a policy, and a policy a future edit can break silently. So
    it is asserted against the parsed module rather than trusted: no
    import of requests, urllib, socket or http, at any level."""
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    banned = {"requests", "urllib", "socket", "http", "httpx", "aiohttp"}
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    assert not (found & banned), (
        f"{sorted(found & banned)} imported — UCS is manual by policy")


@pytest.mark.parametrize("header,field", [
    # The spellings the Excel and tab-delimited exports actually use.
    ("Launch Mass (kg.)", "launch_mass_kg"),
    ("Launch Mass (kg)", "launch_mass_kg"),
    ("launch_mass_kg", "launch_mass_kg"),
    ("Dry Mass (kg.)", "dry_mass_kg"),
    ("Power (watts)", "power_watts"),
    ("NORAD Number", "norad_id"),
    ("COSPAR Number", "cospar_id"),
    ("Contractor", "contractor"),
    ("Country of Contractor", "contractor_country"),
    ("Users", "users"),
    ("Purpose", "purpose"),
    ("Detailed Purpose", "detailed_purpose"),
    ("Expected Lifetime (yrs.)", "expected_lifetime_yr"),
    ("Date of Launch", "launch_date"),
    ("Class of Orbit", "orbit_class"),
])
def test_header_spellings_map(header: str, field: str) -> None:
    """Punctuation and case vary between exports and vintages, which is
    why headers are normalised rather than matched literally."""
    from src.catalog.seed_ucs import map_headers
    mapping, _unmapped = map_headers([header])
    assert mapping.get(field) == 0, f"{header!r} did not map to {field}"


def test_an_unmappable_required_header_is_refused_not_guessed() -> None:
    """The module was written without the file in hand. The failure to
    avoid is not "a header did not match" — it is matching a header to
    the wrong field and writing plausible numbers into it. So a file
    with no NORAD column reports non-zero and names what it found."""
    from src.catalog.seed_ucs import map_headers, report_mapping
    headers = ["Satellite", "Mass", "Watts"]
    mapping, unmapped = map_headers(headers)
    assert "norad_id" not in mapping
    assert report_mapping(headers, mapping, unmapped) == 1

    # And a file with a NORAD column but nothing this table is for is
    # also refused: it would add nothing the catalogue does not hold.
    headers = ["NORAD Number", "Purpose"]
    mapping, unmapped = map_headers(headers)
    assert "norad_id" in mapping
    assert report_mapping(headers, mapping, unmapped) == 1


def test_placeholders_and_impossible_values_become_null() -> None:
    """024 CHECKs mass, power and lifetime are positive. A zero or a
    "N/A" is a placeholder, not a measurement, and turning it into NULL
    here means the seeder reports coverage honestly instead of failing
    the whole batch on a constraint three layers down."""
    from src.catalog.seed_ucs import as_float, as_int, as_date
    for junk in (None, "", "N/A", "n/a", "-", "unknown", "0", "0.0", "-5"):
        assert as_float(junk) is None, junk
    assert as_float("1,250") == 1250.0        # thousands separator
    assert as_float("720 kg") == 720.0        # unit suffix
    assert as_int("25544") == 25544
    assert as_date("2023-05-01").isoformat() == "2023-05-01"
    assert as_date("5/1/2023").isoformat() == "2023-05-01"
    assert as_date("not a date") is None


def test_a_record_without_a_norad_number_is_dropped_and_counted() -> None:
    """The table is keyed on norad_id and 024 has a foreign key to
    satellites. A row without one cannot be written and must not be
    invented; build() returns None and main() counts it."""
    from src.catalog.seed_ucs import build, map_headers
    headers = ["NORAD Number", "Launch Mass (kg.)", "Power (watts)"]
    mapping, _ = map_headers(headers)
    assert build(["", "500", "1000"], mapping, "2023-05-01", "f.tsv") is None
    row = build(["25544", "500", "1000"], mapping, "2023-05-01", "f.tsv")
    assert row is not None
    assert row["norad_id"] == 25544
    assert row["launch_mass_kg"] == 500.0
    assert row["power_watts"] == 1000.0
    assert row["as_of_date"] == "2023-05-01"
    assert row["data_source"] == "ucs"


def test_a_spec_row_without_its_vintage_is_rejected_before_the_database():
    """024 makes as_of_date NOT NULL because a UCS row without its
    vintage is a 2023 number that the next chart will label with today.
    The writer rejects it first so the message names the satellite
    rather than the constraint."""
    from src.db.writer import upsert_satellite_specs
    with pytest.raises(ValueError, match="as_of_date"):
        upsert_satellite_specs([{"norad_id": 25544, "data_source": "ucs"}])
    with pytest.raises(ValueError, match="data_source"):
        upsert_satellite_specs([{"norad_id": 25544, "as_of_date": "2023-05-01"}])
    with pytest.raises(ValueError, match="norad_id"):
        upsert_satellite_specs([{"as_of_date": "2023-05-01", "data_source": "ucs"}])
    # Nothing to write is not an error.
    assert upsert_satellite_specs([]) == 0


def _sample(tmp_path) -> str:
    """A two-row file in the real header spellings."""
    f = tmp_path / "ucs-sample.tsv"
    f.write_text(
        "NORAD Number\tLaunch Mass (kg.)\tPower (watts)\tContractor\n"
        "25544\t419725\t90000\tBoeing\n"
        "39084\t2623\t4300\tOrbital Sciences\n",
        encoding="utf-8")
    return str(f)


@pytest.mark.parametrize("failure", [
    OSError("connection refused"),
    RuntimeError("DATABASE_URL is not set."),
])
def test_an_unreachable_database_is_a_sentence_not_a_traceback(
        tmp_path, capsys, monkeypatch, failure) -> None:
    """AD-123/AD-125: the same lesson was learned four times in
    sec_edgar because each fix went where the failure happened rather
    than where the class of failure closes. This module shipped without
    it anyway, and --dry-run printed a forty-line traceback over a
    message that already said what to do.

    main() parses arguments and nothing else; every mode that can touch
    a database goes through run(), so a mode added later is covered by
    this test without being named in it."""
    from src.catalog import seed_ucs

    def boom():
        raise failure

    monkeypatch.setattr(seed_ucs, "get_engine", boom)
    rc = seed_ucs.main(["--dry-run", "--file", _sample(tmp_path)])
    out = capsys.readouterr().out

    assert rc == 1
    assert "Traceback" not in out
    assert "DATABASE_URL" in out or "not reachable" in out


def test_survey_never_touches_the_database(tmp_path, monkeypatch) -> None:
    """--survey is the mode the module tells you to run first, and the
    one a user runs before any credential is set up. If it needed a
    connection, the first thing anyone did with this tool would fail
    for a reason unrelated to the file they are checking."""
    from src.catalog import seed_ucs

    def forbidden():
        raise AssertionError("--survey opened a database connection")

    monkeypatch.setattr(seed_ucs, "get_engine", forbidden)
    assert seed_ucs.main(["--survey", "--file", _sample(tmp_path)]) == 0


def test_excel_is_refused_with_the_one_step_that_fixes_it(tmp_path) -> None:
    """openpyxl is in requirements-tracking.txt, not the base set, so
    importing it from src/ puts a package the scheduled workflows do not
    install onto a reachable import path — caught by
    test_core_requirements_cover_the_scheduled_workflows on the first
    full run after this module was written. UCS publishes a
    tab-delimited file beside the Excel one, so the refusal has to name
    that, or it is just a dead end."""
    from src.catalog.seed_ucs import read_table
    f = tmp_path / "ucs-database.xlsx"
    f.write_bytes(b"PK\x03\x04not-really-a-workbook")
    with pytest.raises(SystemExit) as e:
        read_table(f)
    message = str(e.value)
    assert "Tab delimited" in message or "TAB-DELIMITED" in message


# ---------------------------------------------------------------------
# What a figure is a figure OF (027)
# ---------------------------------------------------------------------

def test_a_range_is_not_a_measurement() -> None:
    """UCS's dry mass carries '1,500-1,900' on two rows. The old regex
    took the first number and stored a confident 1500, erasing the fact
    that the source declined to be that precise. Measured against the
    real 2023-05-01 file: dry mass goes from 766 raw values to 764
    stored, which is exactly those two."""
    from src.catalog.coerce import as_float
    assert as_float("1,500-1,900") is None
    assert as_float("1500 - 1900") is None
    assert as_float("1,500") == 1500.0


@pytest.mark.parametrize("raw,figure,basis", [
    ("6,800 (EOL)", "6,800", "EOL"),
    ("1,800 (BOL)", "1,800", "BOL"),
    ("4.50", "4.50", None),
    ("", None, None),
    (None, None, None),
    # An unmodelled word is returned, not dropped, so --survey can say a
    # vocabulary nobody has seen has appeared (AD-115).
    ("900 (XYZ)", "900", "XYZ"),
])
def test_a_stated_basis_survives_the_number(raw, figure, basis) -> None:
    from src.catalog.coerce import split_qualifier
    assert split_qualifier(raw) == (figure, basis)


def test_power_keeps_its_basis_through_build() -> None:
    """End-of-life power is lower than beginning-of-life power for the
    same spacecraft. Storing 6800 twice from a BOL row and an EOL row
    gives a column where some values are best case and some worst, with
    nothing to tell them apart — AD-122, where the value survived and
    its meaning did not."""
    from src.catalog.seed_ucs import build, map_headers
    headers = ["NORAD Number", "Power (watts)"]
    mapping, _ = map_headers(headers)
    row = build(["25544", "6,800 (EOL)"], mapping, "2023-05-01", "f.txt")
    assert row["power_watts"] == 6800.0
    assert row["power_watts_basis"] == "EOL"

    row = build(["25544", "4.50"], mapping, "2023-05-01", "f.txt")
    assert row["power_watts"] == 4.5
    # 557 of 579 state nothing, and the guide does not say whether an
    # unqualified figure is BOL or EOL. Unspecified, not assumed.
    assert row["power_watts_basis"] is None


def test_the_qualifier_scan_is_general_not_a_power_special_case() -> None:
    """UCS's guide documents (BOL) on dry mass as well as on power, and
    this module was built against a synthetic sample carrying neither.
    The lesson is that a number column in a hand-maintained spreadsheet
    accumulates words, so the scan covers every numeric field and
    reports what it meets."""
    from src.catalog.seed_ucs import map_headers, qualifier_scan, _NUMERIC
    headers = ["NORAD Number", "Power (watts)", " Dry Mass (kg.) "]
    mapping, _ = map_headers(headers)
    body = [
        ["25544", "6,800 (EOL)", "370 (BOL)"],
        ["39084", "4.50", "2071"],
        ["44713", "260 (EOL)", ""],
    ]
    found = qualifier_scan(body, mapping)
    assert found["power_watts"] == {"EOL": 2}
    assert found["dry_mass_kg"] == {"BOL": 1}
    assert "power_watts" in _NUMERIC and "dry_mass_kg" in _NUMERIC


def test_the_basis_column_reaches_the_writer() -> None:
    """A value build() produces that _SPEC_COLUMNS does not name is
    silently dropped at write time, which is the quietest way to lose
    the thing 027 was added for."""
    from src.db import writer
    assert "power_watts_basis" in writer._SPEC_COLUMNS
