# START HERE

Getting back into this repo after a day or a month. Windows PowerShell.

## 1. Every session, these three lines

```powershell
cd D:\Projects\Satellite-Platform\satellite-platform-ingestion
conda activate satellite-base
python -m pytest tests/ -q
```

The test run **is** the environment check. Expect **430 passed, ~50
skipped**. The skips are meant to be there: the database-backed tests
skip when the database is unreachable, and the taxonomy tests skip when
`WIT_PATH` does not resolve. An import error, or a pass count well below
430, means the environment is wrong and nothing below will work.

Requirements: **Python 3.11+** (`requirements.txt` says so at the top)
and the `satellite-base` conda environment. Configuration comes from
`.env` at the repo root — never committed, never printed by any tool
here. `.env.example` lists the key names.

## 2. Is the database up?

```powershell
python check_db_endpoints.py
```

Most of this repo reads or writes Supabase, so ask before assuming.
`OK` on the session pooler means proceed. Anything else: that script's
docstring is where this project records what each driver message means,
and `src/db/writer.py` holds the same signatures in `DB_HINTS` for the
tools to read. The short version:

| What you see | What it means |
|---|---|
| `OK` | proceed |
| `(EAUTHQUERY) ... connection to database not available` | the **pooler** answering for a database that is not there. Not a code problem — the project has to come back, from the Supabase dashboard |
| `server didn't return client encoding` | same family, without naming itself |
| `timeout expired` | the endpoint would not accept a connection at all |
| `canceling statement due to statement timeout` | the connection **succeeded** and the statement did not. The database is up and not serving — not a reachability problem |
| `password authentication failed` | the only one on this list that is about `.env` |
| `could not translate host name` | DNS. Use the pooler host, not the retired per-project direct host |

**Use a 5432 endpoint, not 6543.** The transaction pooler hands out a
different backend per statement, so `SET ROLE`, session GUCs and
advisory locks do not survive it — which matters for migrations and for
anything that proves a privilege by *becoming* a role.

## 3. What runs, and what each needs

Nothing in the left column writes anything unless its name says so.

| Command | Database? | Network? |
|---|---|---|
| `python -m src.funding.sec_edgar --survey --facts-for 16 --max-requests 120` | no | EDGAR (mostly cached, 7-day TTL) |
| `python -m src.funding.sec_edgar --apply --dry-run --max-requests 120` | no — continues past an unreachable DB and says what went unchecked | EDGAR |
| `python -m src.funding.sec_edgar --apply --max-requests 120` | **yes, writes** — one transaction, idempotent on re-run | EDGAR |
| `python -m src.funding.sec_edgar --frames 2025` | **yes, reads** | EDGAR |
| `python -m src.funding.usaspending --survey` / `--verify` / `--apply` | `--apply` writes | USAspending |
| `python -m src.funding.edgar_universe --limit 1000` | no | **none** — fully offline, reads `D:\Projects\Data\SEC_EDGAR\submissions\` |
| `python -m src.feeds.watch --list` | no | none |
| `python -m src.feeds.watch --verify` | no | the feed hosts |
| `python -m src.feeds.watch --poll --dry-run` | no | the feed hosts |
| `python check_write_block.py` | **yes** | none |
| `python check_grants.py --role pipeline` | **yes** | none |

Every mode of `sec_edgar` reports a database failure in sentences and
returns 1 rather than raising — `main()` catches it for every mode
including ones not yet written. A traceback from a database failure is
a bug; see AD-123 and AD-125.

## 4. Where the state lives

| | |
|---|---|
| `data/seed/sec_ciks.tsv` | which filers are ingested, and why. `--apply` refuses the file while any row says `pending` |
| `data/seed/feeds.tsv` | the feed registry: claimed cadence and *our* staleness threshold in separate columns, on purpose |
| `data/cache/sec_edgar/` | 7-day response cache. Safe to delete; costs requests to rebuild |
| `D:\Projects\Data\SEC_EDGAR\` | the EDGAR bulk dumps, extracted into `submissions\` and `companyfacts\` — **never into the same directory**, their members collide |
| `docs/API_USAGE_POLICY.md` | every external rate limit and rule, each one naming the document that states it |
| `D:\Knowledge\02_Projects\Satellite-Platform\` | the architecture-decision log. Read the last few AD rows before changing anything in the money layer |

## 5. Rate limits are policy here, not suggestions

`docs/API_USAGE_POLICY.md` is the source. In short: EDGAR publishes
10 req/s and this repo holds itself to 5; arXiv publishes 1 req/3 s and
the feed watcher applies that interval to **every** host; every client
declares a contact address and `sec_edgar` refuses to start without
`CONTACT_EMAIL`. `--max-requests` exists so a bug cannot spend hundreds
of calls unattended.

## 6. The other program

The **Satellite Visibility Tool** is a separate thing in a separate
folder and needs no PowerShell: double-click
`D:\Projects\Satellite Project\Satellite Visibility Tool\Run_Satellite_Tool.bat`.
`Setup (Run Once).bat` if its environment has been disturbed,
`Diagnose.bat` if it misbehaves.
