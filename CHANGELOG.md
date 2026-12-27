# Changelog

## Unreleased

### Added

- `search --recent DAYS [--deep]`: sessions with a recent last message first, older ones only when nothing recent fits or on request ([docs/recent-first.md](docs/recent-first.md)).
- `search --linked`: up to three more sessions that name the same rare file, code name or session id as the best results, printed below them with the reason and the file that holds the name. Lives in `session_graph.py`; `hotmem.py` still works alone ([docs/linked-sessions.md](docs/linked-sessions.md)).
- `HOTMEM_NOTES`: folders of Markdown memory notes, searched next to sessions and labelled `note` ([docs/notes-and-raw-evidence.md](docs/notes-and-raw-evidence.md)).
- `HOTMEM_RAW`: folders of exported chats and transcripts, in a part of their own and labelled `raw` ([docs/notes-and-raw-evidence.md](docs/notes-and-raw-evidence.md)).
- `ingest` names the first five files or folders it could not read, each with a short reason; `search` and `stats` name the first one.
- JSON files skipped in a `HOTMEM_RAW` folder are remembered: an empty answer then returns 4 and says to convert them to text.
- `HOTMEM_ROOTS` accepts `*` in a path.
- Antigravity (`~/.gemini/antigravity/brain`, `~/.gemini/antigravity-cli/brain`) and Cursor (`~/.cursor/projects`) sessions are indexed by default.

### Changed

- Recent-first search reports matching results omitted beyond the limit of each printed part; plain search output is unchanged.

- The message about a missing `HOTMEM_ROOTS` folder now ends in "not found or not open to you".
- `--recent`, `--deep` and `--linked` are options of `search` and no longer search words.

### Fixed

- A file with thousands of private key headers and no end line stalled `ingest`: 1 MB took over a minute, now under a second.

## 1.1.0

The first `ingest` after the upgrade reads every session file again.

### Changed

- **`search` no longer returns 0 when nothing was found.** 1 means nothing found in a current index, 3 means there is no readable index, 4 means the index is stale, incomplete or empty, or that a folder or file could not be read. Unknown commands and queries without searchable words return 2. `stats` returns 3 instead of 1 without an index, and 4 when it is stale, incomplete or empty. See [docs/freshness-and-exit-codes.md](docs/freshness-and-exit-codes.md).
- Results list the share of matched query words, and `auto` for automated runs. The path is still the last field.
- The age of the index counts from the start of the last finished ingest, not from its end.

### Added

- `coverage`: session files on disk against files in the index, per agent, including agents that are not indexed ([docs/coverage.md](docs/coverage.md)).
- Masking of named passwords and tokens, URL credentials, private keys, JWTs, more token shapes and long random strings ([docs/secret-masking.md](docs/secret-masking.md)).
- `ingest --budget SECONDS`, commits in small steps, an `INCOMPLETE` marker, take-over of a lock left by a dead process ([docs/safe-ingest.md](docs/safe-ingest.md)).
- Ranking by share of matched words, automated runs weighted down and folded, `search --all` to turn that off ([docs/ranking.md](docs/ranking.md)).
- `HOTMEM_STALE_HOURS` (default 3).
- The hook says once per session when the index cannot be trusted, and does not return the current session.

### Fixed

- A broken `.json` chat is reported as unreadable instead of being indexed as a session without messages.
- One malformed or unreadable session file no longer stops the whole ingest.
- A session holding half an emoji (a lone surrogate) or an object where a string belongs no longer aborts ingest.
- A byte order mark no longer hides the first message of a file, and `.JSONL` in upper case is read.
- A `HOTMEM_DAYS` that is not a number falls back to the default with a warning.
- Sessions from an offline `HOTMEM_ROOTS` folder are no longer dropped from the index.
- Text typed after an injected `<system-reminder>` block is indexed.
- A forked Codex session keeps its own id.
- UTC timestamps are read as UTC when results are ranked by age.
- `~/.hotmem` is private also when the hook creates it before the first ingest.

## 1.0.0

First public version: ingest, search, hook and stats in one file, plus the contributed fixes listed in the README.
