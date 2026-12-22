"""
The GCAT specs seeder's contract.

GCAT's main catalog is where mass, dimensions and the builder come from,
and migration 024 was written believing UCS was the only source of any
of it. The file's real shape — space-padded fields, a single space where
a quality flag is unset, a bare hyphen for missing text, a literal 0 for
mass — is what these tests pin, because every one of those is a way to
read a healthy file as an empty one.

Offline. No database, no network.
"""
from __future__ import annotations

import pytest

pytest.importorskip("sqlalchemy", reason="writer.py requires sqlalchemy")

from src.catalog import seed_gcat_specs as g       # noqa: E402
from src.catalog.coerce import as_date, as_flag, as_float  # noqa: E402

HEADER = (
    "#JCAT Satcat Launch_Tag Piece Type Name PLName LDate Parent SDate "
    "Primary DDate Status Dest Owner State Manufacturer Bus Motor Mass "
    "MassFlag DryMass DryFlag TotMass TotFlag Length LFlag Diameter DFlag "
    "Span SpanFlag Shape ODate Perigee PF Apogee AF Inc IF OpOrbit OQUAL "
    "AltNames").split()


def _row(**kw) -> str:
    d = {h: "-" for h in HEADER}
    d.update(kw)
    return "\t".join(str(d[h]) for h in HEADER)


def _file(rows, updated: str = "# Updated 2026 Dec 19 1616:07") -> str:
    lines = ["\t".join(HEADER)]
    if updated:
        lines.append(updated)
    lines.extend(rows)
    return "\n".join(lines) + "\n"


def test_the_header_has_the_fields_this_module_reads_by_name() -> None:
    """GCAT has changed column order before, which is why nothing here
    reads by position. The flip side is that every name in FIELDS has to
    be a name GCAT actually ships."""
    unknown = set(g.FIELDS) - set(HEADER)
    assert not unknown, f"FIELDS names columns GCAT does not ship: {unknown}"
    assert set(g.REQUIRED_HEADERS) <= set(g.FIELDS)


def test_fields_only_target_columns_the_writer_can_write() -> None:
    """A FIELDS entry pointing at a column satellite_specs does not have
    would be rejected by the writer at call time — after the fetch, the
    parse and the catalogue join, which is far too late to be reading a
    report by. This is the repo-scoped guard AD-128 argues for."""
    from src.db import writer
    unknown = set(g.FIELDS.values()) - set(writer._SPEC_COLUMNS)
    assert not unknown, f"FIELDS targets non-columns: {sorted(unknown)}"


def test_the_vintage_comes_from_the_file_and_never_from_today() -> None:
    """024's entire argument is that a figure without its true vintage
    is read as current. A monthly file fetched today is not current as
    of today."""
    _h, _b, vintage = g.read_table(_file([_row(Satcat="25544", Mass="500")]))
    assert vintage is not None
    assert vintage.isoformat() == "2026-12-19"


def test_an_undated_file_is_refused_rather_than_stamped_with_today(
        tmp_path, capsys) -> None:
    f = tmp_path / "satcat.tsv"
    f.write_text(_file([_row(Satcat="25544", Mass="500")], updated=""),
                 encoding="utf-8")
    rc = g.main(["--survey", "--file", str(f)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "states no update date" in out


def test_a_missing_required_column_stops_the_run(tmp_path, capsys) -> None:
    """A renamed column must stop the run, not shift every value one
    place left — the silent failure the API policy note warns about for
    this source by name."""
    header = [h for h in HEADER if h != "Mass"]
    body = "\t".join(["x"] * len(header))
    f = tmp_path / "satcat.tsv"
    f.write_text("\t".join(header) + "\n# Updated 2026 Dec 19\n" + body
                 + "\n", encoding="utf-8")
    rc = g.main(["--survey", "--file", str(f)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "Mass" in out and "REFUSED" in out


def test_odd_width_rows_are_counted_not_silently_dropped(capsys) -> None:
    """The first version of this loop skipped them without a word, which
    on a column-order change would report 0% coverage on a healthy file
    and read as 'GCAT has no mass data'."""
    good = _row(Satcat="25544", Mass="500")
    text = _file([good, good, "S9\t99\ttruncated"])
    _h, body, _v = g.read_table(text)
    out = capsys.readouterr().out
    assert len(body) == 2
    assert "did not have" in out and "skipped" in out


def test_more_skipped_than_kept_is_a_format_change_not_dirty_data() -> None:
    text = _file([_row(Satcat="25544", Mass="500")] + ["a\tb"] * 5)
    with pytest.raises(SystemExit, match="format change"):
        g.read_table(text)


def test_padding_flags_and_placeholders_read_as_gcat_writes_them() -> None:
    """Space-padded numbers, a single space for 'no flag', a bare hyphen
    for missing text, and a literal 0 for mass."""
    assert as_float("  419725 ") == 419725.0
    assert as_float("       0 ") is None      # 0 kg is not a measurement
    assert as_float("-") is None
    assert as_flag(" ") is None               # unset flag
    assert as_flag("?") == "?"                # a documented estimate
    assert as_date("1998 Nov 20 0640:00").isoformat() == "1998-11-20"
    assert as_date("1998 Nov") is None        # partial, never guessed


def test_a_flag_is_not_routed_through_as_text() -> None:
    """as_text treats '?' as missing, which is right for a name and
    catastrophic for a flag: it turns 'this is approximate' into 'we
    know nothing', which is the one thing the flag prevents."""
    from src.catalog.coerce import as_text
    assert as_text("?") is None
    assert as_flag("?") == "?"
    for col in g.FLAG_COLUMNS:
        assert col.endswith("_flag")


def test_build_keeps_the_estimate_flag_beside_its_value() -> None:
    row = g.build(dict(zip(HEADER, _row(
        Satcat="  25544 ", Mass="  419725 ", MassFlag="?",
        Span="   109.0 ", SpanFlag=" ", Manufacturer="BOEING",
        LDate="1998 Nov 20 0640:00").split("\t"))), as_date("2026-12-19"))
    assert row["norad_id"] == 25544
    assert row["launch_mass_kg"] == 419725.0
    assert row["launch_mass_flag"] == "?"
    assert row["span_m"] == 109.0
    assert row["span_flag"] is None
    assert row["contractor_code"] == "BOEING"
    assert row["launch_date"] == "1998-11-20"
    assert row["data_source"] == "gcat"
    assert row["as_of_date"] == "2026-12-19"


def test_survey_neither_opens_a_database_nor_the_network(
        tmp_path, monkeypatch) -> None:
    """--survey is the mode the module tells you to run first. It must
    work before any credential exists, and --file must not trigger a
    fetch of a file the caller has already supplied."""
    def no_db():
        raise AssertionError("--survey opened a database connection")

    def no_net(*a, **k):
        raise AssertionError("--survey fetched with --file supplied")

    monkeypatch.setattr(g, "get_engine", no_db)
    monkeypatch.setattr(g, "fetch", no_net)
    f = tmp_path / "satcat.tsv"
    f.write_text(_file([_row(Satcat="25544", Mass="500", Span="2.0")]),
                 encoding="utf-8")
    assert g.main(["--survey", "--file", str(f)]) == 0


@pytest.mark.parametrize("failure", [
    OSError("connection refused"),
    RuntimeError("DATABASE_URL is not set."),
])
def test_an_unreachable_database_is_a_sentence_not_a_traceback(
        tmp_path, capsys, monkeypatch, failure) -> None:
    """AD-125/AD-128. main() parses arguments and nothing else, so a
    mode added later is covered without being named here."""
    def boom():
        raise failure

    monkeypatch.setattr(g, "get_engine", boom)
    f = tmp_path / "satcat.tsv"
    f.write_text(_file([_row(Satcat="25544", Mass="500")]),
                 encoding="utf-8")
    rc = g.main(["--dry-run", "--file", str(f)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "Traceback" not in out


def test_the_user_agent_names_the_purpose_and_a_rate_it_keeps() -> None:
    """src/useragent.py's rule: state a rate only where the code
    enforces it. fetch_decision is what enforces this one."""
    assert "GCAT" in g.USER_AGENT
    assert "req/day" in g.USER_AGENT
    # seed_satcat's rule, reused rather than reimplemented beside it.
    # An unknown age means fetch; a young cache is reused; --force wins.
    # 'fetch_uncached' is its third state: the fetch log says we asked
    # recently but no cached body survived, and refusing there would
    # leave --force as the only way forward, which is the habit that
    # produced 80 requests from one IP (seed_satcat's docstring).
    assert g.fetch_decision(None, False, False) == "fetch"
    assert g.fetch_decision(60.0, True, False) == "cache"
    assert g.fetch_decision(60.0, False, False) == "fetch_uncached"
    assert g.fetch_decision(60.0, True, True) == "fetch"


def test_coverage_is_reported_against_what_the_chart_plots(capsys) -> None:
    """The first real run printed one figure over every catalogued
    object: 53.8% for mass. Split by object kind, PAYLOAD coverage is
    100.0% in every decade including the 2020s and the 53.8% was debris
    and rocket bodies, which GCAT reasonably does not weigh.

    Those two numbers lead to opposite decisions - "as weak as
    rcs_size" versus "complete" - so the denominator has to be the
    thing being plotted. AD-110's rule, broken by this module on its
    first run against real data.
    """
    rows = [
        {"launch_mass_kg": 419725.0, "span_m": 109.0,
         "launch_mass_flag": "?", "contractor_code": "BOEING"},
        {"launch_mass_kg": 2623.0, "span_m": 9.0,
         "launch_mass_flag": None, "contractor_code": "ORBITAL"},
        # debris: no mass, and it must not drag the payload figure down
        {"launch_mass_kg": None, "span_m": None,
         "launch_mass_flag": None, "contractor_code": None},
        {"launch_mass_kg": None, "span_m": None,
         "launch_mass_flag": None, "contractor_code": None},
    ]
    g.report(rows, as_date("2026-12-22"), zero_mass=2,
             payload=[True, True, False, False])
    out = capsys.readouterr().out

    assert "COVERAGE over 2 payloads" in out
    assert "what the chart plots" in out
    assert "COVERAGE over 2 other objects" in out
    # The payload block must read 100%, not 50%.
    payload_block = out.split("other objects")[0]
    assert "2 / 2  100.0%" in payload_block
    # And the estimate fraction is over payloads, not everything.
    assert "on payloads" in out


def test_payload_is_decided_by_gcat_type_not_by_guesswork() -> None:
    """GCAT codes a payload as 'P...' and stages, debris and components
    as R/D/C. The flag is never stored — satellite_specs has no column
    for it — but it is the denominator every coverage figure needs."""
    text = _file([
        _row(Satcat="25544", Type="P", Mass="419725", Span="109.0"),
        _row(Satcat="37", Type="D", Mass="0"),
        _row(Satcat="38", Type="R2", Mass="4000"),
    ])
    _h, body, _v = g.read_table(text)
    kinds = [str(r.get("Type", "")).strip().upper().startswith("P")
             for r in body]
    assert kinds == [True, False, False]
    from src.db import writer
    assert "payload" not in writer._SPEC_COLUMNS


def test_manufacturer_becomes_a_company_name_not_a_code() -> None:
    """GCAT writes 'SPXS'. The chart was asked for tags with company
    names, and 'SPXS' is not one. The raw code stays in
    contractor_code for traceability to the source."""
    orgs = {"SPXS": "SpaceX", "NROC": "National Reconnaissance Office"}
    rec = dict(zip(HEADER, _row(Satcat="44713", Manufacturer="SPXS",
                                Mass="260").split("\t")))
    row = g.build(rec, as_date("2026-12-22"), orgs)
    assert row["contractor_code"] == "SPXS"
    assert row["contractor"] == "SpaceX"

    # A joint code resolves to its lead owner, per seed_gcat's rule,
    # and the raw compound is still recoverable from contractor_code.
    rec = dict(zip(HEADER, _row(Satcat="1", Manufacturer="NROC/CIA",
                                Mass="500").split("\t")))
    row = g.build(rec, as_date("2026-12-22"), orgs)
    assert row["contractor_code"] == "NROC/CIA"
    assert row["contractor"] == "National Reconnaissance Office"


def test_without_orgs_the_name_is_absent_rather_than_a_code() -> None:
    """A code sitting in a column called `contractor` would be read as a
    company name by everything downstream. Absent is honest."""
    rec = dict(zip(HEADER, _row(Satcat="44713", Manufacturer="SPXS",
                                Mass="260").split("\t")))
    row = g.build(rec, as_date("2026-12-22"), None)
    assert row["contractor_code"] == "SPXS"
    assert row["contractor"] is None


def test_a_repeated_norad_id_is_dropped_and_counted(
        tmp_path, capsys, monkeypatch) -> None:
    """seed_gcat.py warns in capitals that GCAT's key is JCAT, not
    Satcat, and that repeats silently corrupted rows there. Measured on
    satcat.tsv: 69,438 ids, 69,438 distinct, no collisions. The guard
    stays because the measurement is about one day's file and the cost
    of being wrong is silent corruption under a composite key."""
    monkeypatch.setattr(g, "get_engine",
                        lambda: (_ for _ in ()).throw(
                            AssertionError("survey hit the database")))
    f = tmp_path / "satcat.tsv"
    f.write_text(_file([
        _row(Satcat="25544", Type="P", Mass="419725", Span="109.0"),
        _row(Satcat="25544", Type="P", Mass="370000", Span="108.0"),
    ]), encoding="utf-8")
    rc = g.main(["--survey", "--file", str(f)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "1 with a NORAD number" in out
    assert "already seen, dropped" in out
