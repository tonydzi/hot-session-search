# Freshness and exit codes

If the scheduled ingest stopped three days ago, version 1.0 still answered "nothing found" with exit code 0. An agent reads that as "we never did this" and builds it again. Now every answer carries the state of the index, and an empty answer has its own exit code.

## Use it

```
$ python3 hotmem.py search "warehouse robot"; echo "exit $?"
nothing found in the last 14 days (index built 0 min ago)
This covers indexed folders only: python3 hotmem.py coverage
exit 1
```

The same query while the first ingest is not finished:

```
$ python3 hotmem.py search "warehouse robot"; echo "exit $?"
nothing found, but the index cannot prove absence:
! no ingest has finished yet
! INCOMPLETE: ingest was interrupted, 1 of 8 changed files read
Run: python3 hotmem.py ingest, then search again
exit 4
```

And with no index at all:

```
$ python3 hotmem.py search "invoice export timeout"; echo "exit $?"
no index at ~/.hotmem/hotmem.db, so this is not an answer. Run: python3 hotmem.py ingest
exit 3
```

| code | `search` | `ingest` | `stats` |
|---|---|---|---|
| 0 | found something (warnings may be printed) | finished, or another ingest is already running | index is current |
| 1 | nothing found, index is current | | |
| 2 | bad usage, no searchable words, or `--linked` failed | bad usage | |
| 3 | no index, or it cannot be opened | index cannot be opened | no index, or it cannot be opened |
| 4 | nothing found, and the index is stale, incomplete or empty, or a folder or file could not be read or was skipped | stopped at its time budget | index is stale, incomplete or empty |

`coverage` has [its own table](coverage.md).

## How it works

The age counts from the **start** of the last ingest that ran to the end, because later messages may not be in it. An index older than `HOTMEM_STALE_HOURS` (default 3: the suggested 2-hour schedule plus an hour) is stale. An index built with a shorter `HOTMEM_DAYS` than you ask for is reported as well. An index without a single session file proves nothing either. The same goes for a search with `HOTMEM_NOTES` or `HOTMEM_RAW` set when the last ingest [had other values](notes-and-raw-evidence.md).

The Claude Code hook uses the same check. When it finds nothing in an index it cannot trust, it says so once per session and tries again on the next prompt. A search that found nothing in a current index stays silent. The hook always exits with 0.

## Limits

- **Changed since 1.0:** `search` used to return 0 when nothing was found. Scripts running under `set -e` need `|| true` or a check of the code.
- A search during a running ingest can return 4. Repeat it when the ingest is done.
- Exit code 1 covers the indexed folders only. [Coverage](coverage.md) tells you which folders those are.
- One session file that can never be read turns every empty answer into 4. `ingest` names the first five: repair it, delete it or move it out of the folder.

## Undo

Set `HOTMEM_STALE_HOURS=1000000` to switch off the age check. The exit codes stay.
