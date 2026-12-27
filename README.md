# hot-session-search

Find anything you discussed with **any** coding agent in the last 14 days: Claude Code, Codex, Gemini CLI, Antigravity, Cursor, or anything that writes JSONL. One Python file, stdlib only, SQLite full-text search. No LLM, no server, no API key.

```
$ python3 hotmem.py search "invoice export timeout"
hot search (last 14 days, index built 0 min ago):
- [claude · 2026-12-25T16:26 · 3/3 words] invoice export times out for big customers | The «invoice» «export» «timeout» comes from the PDF step. I moved it to a… | ~/.claude/projects/shop/invoices.jsonl
- [claude · auto · 2026-12-26T20:26 · 3/3 words] Nightly invoice export check 2026-12-20 (+3 similar runs) | … | ~/.claude/projects/shop/nightly0.jsonl
```

Measured on our own machines. Version 1.0: 6,614 session files (4,457 Claude Code + 2,157 Codex) indexed in 21 s, incremental refresh 0.1 s. Version 1.1 masks more secrets and is slower on a full build: 14,615 files in 110 s, against 37 s for 1.0 on the same files; a refresh with 4 changed files took 0.9 s.

## Idea in one minute

1. **One place.** Every agent already saves full transcripts on disk (`~/.claude/projects`, `~/.codex/sessions`, `~/.gemini/tmp`, `~/.gemini/antigravity/brain`, `~/.gemini/antigravity-cli/brain`, `~/.cursor/projects`). Nothing to export. If you have several machines, sync those folders into one folder (Syncthing works well) and add it to `HOTMEM_ROOTS`.
2. **A hot window.** Only the last 14 days are indexed. That keeps the index small and fast, and it means you do not need perfect cleanup.
3. **Distillation is optional.** Distillation turns a long noisy session into a few clean sentences, so with thousands of sessions you get the one right answer instead of hundreds of near-misses. It is better, but it takes time and you will forget to run it. Inside a 14-day window you do not need it: the trash bin has not gone to the city dump yet, so you can still dig out the gold watch by hand. Distill later for long-term memory; search raw for the hot window.

## Install (2 minutes)

```bash
git clone https://github.com/tonydzi/hot-session-search ~/.claude/skills/hot-session-search
python3 ~/.claude/skills/hot-session-search/hotmem.py ingest
python3 ~/.claude/skills/hot-session-search/hotmem.py search "something you worked on this week"
```

Or install it as a Claude Code plugin or an agent skill:

```bash
/plugin marketplace add tonydzi/hot-session-search
/plugin install hot-session-search@hot-session-search
# or, for any agent that reads skills folders:
npx skills add tonydzi/hot-session-search
```

With the plugin or `npx skills`, `hotmem.py` sits next to `SKILL.md` in the installed folder; use that path in the cron and hook lines below.

Cloning into `~/.claude/skills/` also makes it a Claude Code skill (`SKILL.md`): the agent will search past sessions when you say "recall" or "did we already do this". For Codex, Cursor or other agents, point them at the same folder or add one line to `AGENTS.md`: *"Before building, run `python3 <path>/hotmem.py search "<topic>"` and read the top hits."*

## Keep it fresh (every 2 hours)

macOS / Linux, `crontab -e`:

```
0 */2 * * * /usr/bin/python3 $HOME/.claude/skills/hot-session-search/hotmem.py ingest >/dev/null 2>&1
```

Windows (PowerShell):

```powershell
schtasks /Create /SC HOURLY /MO 2 /TN "hotmem ingest" /TR "python %USERPROFILE%\.claude\skills\hot-session-search\hotmem.py ingest"
```

Every 2 hours is enough. More often only burns disk reads.

## Auto-search on the first prompt (Claude Code hook)

Add to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command", "command": "python3 ~/.claude/skills/hot-session-search/hotmem.py hook" } ] }
    ]
  }
}
```

On the first real prompt of each session it injects the top 3 related past sessions into context, so the agent sees "this was already done" before it starts. It never blocks or breaks a prompt. If the index is missing or stale and nothing was found, it says so once instead of staying silent.

## When it finds nothing

An empty answer is only worth something if you know what was searched, so 1.1 tells the cases apart. Changes since 1.0 are in [CHANGELOG.md](CHANGELOG.md).

**Freshness and exit codes.** `search` returns 0 when it found something, 1 when nothing was found in a current index, 3 when there is no readable index, and 4 when an empty answer proves nothing: the index is stale, incomplete or empty, or a folder or file could not be read or was skipped. [docs/freshness-and-exit-codes.md](docs/freshness-and-exit-codes.md)

**Coverage.** `python3 hotmem.py coverage` compares the session files on disk with the index, per agent. It also names agents on this machine that are not searched at all. [docs/coverage.md](docs/coverage.md)

**Safe ingest.** A killed ingest keeps its finished work, continues next time and is reported as `INCOMPLETE` until it is done. `ingest --budget 60` stops cleanly after about a minute. [docs/safe-ingest.md](docs/safe-ingest.md)

## What it ranks and what it hides

**Ranking.** A message with all your words beats a message repeating one of them. Automated runs are marked `auto`, ranked below human sessions and folded when they repeat; `search --all` turns this off. [docs/ranking.md](docs/ranking.md)

**Secret masking.** Tokens, passwords and private keys are replaced with `[secret]` before text enters the index. It is a filter, not a guarantee. [docs/secret-masking.md](docs/secret-masking.md)

## Optional: recent first, linked sessions, notes and raw evidence

All four are off by default and leave a plain search as it is.

**Recent first.** With a long window, `search --recent 7 "invoice export"` answers from sessions whose last message is at most 7 days old. Older ones open only when nothing recent fits, or with `--deep`. [docs/recent-first.md](docs/recent-first.md)

**Linked sessions.** `search --linked "invoice export"` adds up to three sessions that name the same rare file, code name or session id as the best results, even when they hold none of your words. In our test of the idea, links helped with questions that need two sessions and gave no clear gain or a small loss on questions that need one; this option itself is not measured. [docs/linked-sessions.md](docs/linked-sessions.md)

**Memory notes.** `HOTMEM_NOTES="~/.claude/projects/*/memory"` puts the Markdown notes of all your projects next to the sessions, labelled `note`. [docs/notes-and-raw-evidence.md](docs/notes-and-raw-evidence.md)

**Raw evidence.** `HOTMEM_RAW="~/exports"` searches exported chats and transcripts, printed in a part of their own and labelled `raw`. [docs/notes-and-raw-evidence.md](docs/notes-and-raw-evidence.md)

## Several machines, all harnesses, one search

```
laptop  ~/.claude/projects  ─┐
laptop  ~/.codex/sessions   ─┼─ Syncthing ─▶  ~/sessions-all/<machine>/...  ─▶  HOTMEM_ROOTS=~/sessions-all
desktop ~/.claude/projects  ─┘
```

```bash
export HOTMEM_ROOTS="$HOME/sessions-all"      # ';' separates folders on Windows, ':' on mac/linux
python3 hotmem.py ingest && python3 hotmem.py coverage
```

## Settings

| env | default | meaning |
|---|---|---|
| `HOTMEM_DAYS` | `14` | window in days (by file modification time) |
| `HOTMEM_ROOTS` | none | extra folders to index |
| `HOTMEM_NOTES` | none | folders of Markdown memory notes, no age limit |
| `HOTMEM_RAW` | none | folders of exported chats and transcripts as text, no age limit |
| `HOTMEM_STALE_HOURS` | `3` | an index older than this is reported as stale |
| `HOTMEM_DB` | `~/.hotmem/hotmem.db` | index file; delete it to rebuild from scratch |

## Honest limits

- Keyword search with crude word-form matching (long words are matched by their first 5 letters, which helps Russian and other inflected languages). It is not semantic search.
- A message longer than 4000 characters is indexed as several rows (cut at a newline or space), up to 10 rows per message. Text past 40000 characters of a single message is not indexed.
- "Nothing found" means nothing in the indexed folders in the window, not that it never happened. `coverage` lists those folders.
- The index stays on your disk. Common secrets are masked on ingest, but masking misses some and transcripts can contain private data: do not commit `hotmem.db`.
- Remove it: delete the folder, the cron line and `~/.hotmem`.

## What is not verified yet

- Windows and Linux: run on macOS only (Python 3.9 and 3.11).
- Session formats of grok, kimi, muse and zcode were not tried with the parser. Mistral Vibe's legacy `messages.jsonl` layout is covered by an invented fixture using `HOTMEM_ROOTS`; other Vibe formats have not been verified. `hotmem.py coverage` shows `NO TEXT` when a format is not understood.
- Secret masking is best effort: a password written in plain prose is not recognised.
- `--recent`, `HOTMEM_NOTES` and `HOTMEM_RAW` were tested on invented files only. The two-thirds rule that decides when a recent session is enough was not measured on real questions, and no person outside the project has reviewed this code yet.
- `--linked` was tested on invented sessions only, its effect on real questions was not measured, and no person outside the project has reviewed it. Its tests come from the same model that wrote it.
- Two model families (OpenAI and Google) read `--linked` twice. After the first fixes Google had no objection; OpenAI found one more fault in how failures are reported. It is fixed, and OpenAI has not read that fix.
- Four other model families read version 1.1.0. One (OpenAI) objected; its findings are fixed; it has read all of the fixes except the last one, for a chat file whose `messages` is not a list.
- Two model families read `--recent`, `HOTMEM_NOTES` and `HOTMEM_RAW`: Qwen had no objection, OpenAI did. Its findings are fixed and have not been sent back.

Found something? The [open issues](https://github.com/tonydzi/hot-session-search/issues) are free to take, and pull requests are welcome.

## How it is built

`hotmem.py` (about 1270 lines): walks the roots, parses each JSONL message (Claude Code, Codex rollout, Gemini chat, generic `role/content`), reads notes and raw text files whole, skips injected system instructions, stores messages in SQLite FTS5, ranks by BM25 with a gentle age decay and the share of matched words, groups hits by session. `session_graph.py` (about 140 lines) is loaded only by `search --linked`. Tests: `python3 -m unittest` and `python3 -m unittest discover -s tests`, standard library only. This is a distillation of a larger hot-memory engine that runs across several machines.

## Contributors

- [@Beehtrix](https://github.com/Beehtrix): chunked indexing of long messages instead of a 4000-character cut, with bounded search heaps (#5, closes #3); stopword handling in queries (#6); UTF-8 for stdout, stderr and hook stdin on every platform (#7); index directory created before the ingest lock (#8).
- [@shengwen0928](https://github.com/shengwen0928): upper-case two-letter terms such as `CI` match in search (#9).

MIT. Built by Mycroft and Tony, Palo Alto AI Research Lab · github.com/tonydzi
