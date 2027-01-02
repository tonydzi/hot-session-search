# Linked sessions: the related session that uses other words

You search for "invoice export timeout" and find the session about the timeout. Three days earlier another session fixed the cause and spoke only of a cut-off footer. None of your words are in it, so a keyword search cannot show it. Both sessions name `pdf_layout.py`. `search --linked` follows that name.

## Use it

Three invented sessions, home folder shortened to `~`:

```
$ python3 hotmem.py ingest
$ python3 hotmem.py search --linked "invoice export timeout"
hot search (last 14 days, index built 0 min ago):
- [claude · 2026-12-26T18:57 · 3/3 words] invoice export times out for big customers | The «invoice» «export» «timeout» comes from the page loop in src/pdf_layout.py… | ~/.claude/projects/shop/invoice-timeout.jsonl
linked sessions (they name the same file or code name, your words may be missing):
- [claude · 2026-12-24T01:57] the footer is cut off when printing | shares pdf_layout.py with result 1 | ~/.claude/projects/shop/margins.jsonl
```

The first part is exactly what a search without `--linked` prints. The second part adds at most three sessions, each with the reason for the link. When one session is several files, as with helper runs in Claude Code, the path is the file that holds the shared name. A link is a lead: open the session before you rely on it.

## How it works

1. Leave out raw evidence and automated runs (with `--all`, automated runs stay in), then take the best three of the printed results that remain. They can be, say, results 2, 4 and 5.
2. Collect the names in their text: file names (including well-known extensionless variants such as `Dockerfile.worker` and `.env.staging.example`; the plain `Dockerfile`, `Makefile` and `.env.example` are too common to link on), code names with an underscore such as `retry_budget`, and session ids.
3. Look up which other sessions hold the same name. A name found in more than six sessions links nothing, and neither do names that many projects have, such as `README.md`.
4. Rank by how many names are shared and how rare they are. A session id counts as much as a name that only two sessions share.

Automated runs are not offered and do not count towards the six, unless you add `--all`. Raw evidence is never offered. The code is in `session_graph.py`, next to `hotmem.py`. It works at search time on the existing index, so nothing has to be rebuilt and nothing is written to the index. When that file is missing, broken or locked, or following the links fails, for example on a database error, the normal results are still printed, then the reason, and the exit code is 2.

Otherwise the exit codes are those of a plain search. When keyword search finds nothing there is nothing to start from, and `--linked` adds nothing. The warnings about a stale index or an unread file stay above the results; with one of them, "none outside the results above" proves nothing. Without one it means that no other session shares a name that at most six sessions hold.

Measured on two sets of 3,000 invented sessions with 300,000 messages each (macOS, Python 3.9), one query per set: 0.53 s with `--linked` against 0.25 s without, and 0.38 s against 0.11 s. Text made of long repeated runs can take longer.

## Does it help?

**This option itself has not been measured.** On 18 December 2026 we tested the idea in a different setup: another search, which also used an embedding model and other link rules, with 1,034 generated questions about 1,000 of our own sessions. With links it found all needed sessions more often for questions that need two (0.600 against 0.414 with 12 results shown), but those questions were written from pairs that were already linked; for questions that need one session there was no clear gain with 12 results (0.744 against 0.736) and a small loss with 5 (0.613 against 0.632), and the answers written from the results showed no clear gain. All numbers, the method and the code are in [the article](https://github.com/tonydzi/clawrush/blob/main/longreads/graph-rag-1000-sessions-2026-12-18.md) and [its files](https://github.com/tonydzi/clawrush/tree/main/artifacts/graph-rag-sessions-2026-12-18).

## Limits

- **Topics are not links.** Two sessions about the same thing that share no exact name stay apart.
- Only names written in messages count. A file that an agent opened with a tool and never mentioned is not in the index.
- The folder is ignored, because one session writes `src/pdf_layout.py` and another `pdf_layout.py`. So two projects that each have a `parser.py` can be linked by mistake.
- File names are recognised by a list of common extensions. Names with spaces, class names such as `InvoiceParser`, ticket numbers, code names shorter than 8 characters and names after a dot, as in `self.retry_budget`, are not recognised.
- In a very small index, six sessions can be all of them. Expect weak links there.
- The numbers three and six are choices. Six comes from that earlier test; neither was tuned.
- A result with more than 300 different names is cut to the 300 it mentions most, and a line starting with `!` says so.
- The hook does not use links.
- `--linked` can no longer be a search word.

## Undo

Leave out `--linked`. You can delete `session_graph.py`; everything else works without it.
