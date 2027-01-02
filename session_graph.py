"""session_graph.py: sessions linked to the best search results by a file, a code name or a session id.

Used only by `hotmem.py search --linked`. Keyword search misses a session that is about the same work in other words.
Such a session often still names the same file. So this module takes the best results, collects the file names, code
names and session ids in their text, and looks up which other sessions mention them.

It reads the index that `ingest` made, and nothing else: no table, no model, no network, no change to the results above
it. It does not follow links of links, and it does not know topics: two sessions that share no exact name stay unlinked.
How it does and does not relate to our benchmark is in docs/linked-sessions.md.
"""
import re
from collections import Counter

SEEDS = 3             # links start from this many of the best results
MOST_SESSIONS = 6     # a name found in more sessions than this (package.json, say) says nothing about a relation
MOST_NAMES = 300      # per result; when a session holds more, the caller gets a note that says so
SHOW = 3              # linked sessions in the answer

_END = r'(?![\w/\\-]|\.\w)'                      # a full stop may follow a name, another word part may not
_FILE = (r'(?<![\w.-])\w[\w.-]{0,100}\.(?:py|pyi|ipynb|js|jsx|mjs|cjs|ts|tsx|vue|svelte|css|scss|html|go|rs|rb|php|java|kt'
         r'|swift|c|h|cc|cpp|hpp|cs|lua|sh|bash|ps1|bat|sql|proto|graphql|tf|md|rst|txt|csv|tsv|json|jsonl|yaml|yml'
         r'|toml|ini|cfg|conf|xml|pdf|docx|xlsx|pptx)' + _END)
# retry_budget, INVOICE_DIR; not a folder inside a path. The first '_' is matched on purpose: with `\w*` in front, a long
# run of underscores took quadratic time
_CODE_NAME = r'(?<![\w./\\-])_*[^\W_]+_\w+' + _END
NAME = re.compile(_FILE + '|' + _CODE_NAME, re.I)
# a dash may stand in front: Codex names its files rollout-DATE-ID.jsonl
SESSION_ID = re.compile(r'(?<!\w)[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![\w-])', re.I)
# Names that nearly every project has. In a small index the MOST_SESSIONS rule alone would not stop them.
GENERIC = frozenset('''readme.md changelog.md claude.md agents.md skill.md memory.md license.txt requirements.txt
    package.json package-lock.json tsconfig.json settings.json config.json config.yaml config.yml pyproject.toml
    cargo.toml index.html index.js index.ts main.py main.go main.rs app.py app.js utils.py __init__.py __main__
    setup.py conftest.py docker-compose.yml node.js next.js vue.js react.js three.js d3.js node_modules snake_case
    file_path tool_use'''.split())


def names_in(text):
    """File names (without their folder) and code names of one text, in lower case, with repeats. A code name has 8 to
    120 characters: shorter ones are rarely unique, and a longer run is data, slow to look up."""
    found = (m.group(0).lower() for m in NAME.finditer(text))
    return [n for n in found if n not in GENERIC and ('.' in n or 8 <= len(n) <= 120)]


def _ids(text):
    """Session ids written in one text, in lower case, with repeats."""
    return [m.group(0).lower() for m in SESSION_ID.finditer(text)]


def _phrase(name):
    """The name as an exact FTS5 phrase. The index splits words at '_', '.' and '-', so `a_b.py` is stored as a b py."""
    return '"%s"' % ' '.join(re.findall(r'[^\W_]+', name))


def _mentions(con, name, find, skip, most=None):
    """{session: path of a file that holds `name`}. The phrase also matches `a b py`, so the text itself is checked.
    Stops as soon as there are more than `most`, because the caller drops such a name."""
    out = {}
    for session, path, text in con.execute(
            '''SELECT r.session, r.path, fts.text FROM fts JOIN rows r ON r.rid = fts.rowid WHERE fts MATCH ?''', (_phrase(name),)):
        if session not in out and session not in skip and name in find(text):
            out[session] = path
            if most is not None and len(out) > most:
                break
    return out


def linked(con, seeds, shown, everything=False):
    """-> (hits, notes).

    con         open connection to the hotmem index
    seeds       [(printed number, session key)] of the results to start from, best first; only SEEDS of them are used
    shown       session keys that are printed already and must not be repeated
    everything  include automated runs. They are left out by default, also from the count behind MOST_SESSIONS: a
                nightly job that names a file every day would otherwise make that file look common.
    hits        best first, at most SHOW: {'session', 'path', 'source', 'ts', 'title', 'why': [(printed number, text)]}.
                One session can be several files (Claude Code keeps helper runs apart): path is the file that holds
                most of the shared names, and ts and title are those of that file
    notes       one line for every result whose names were not all looked up, and a count of too-common names
                if no links were found"""
    info = {}                                            # session -> {path: (source, title, last ts, auto)}
    for session, path, *rest in con.execute(
            '''SELECT r.session, r.path, r.source, r.title, MAX(r.ts), COALESCE(f.auto, 0)
               FROM rows r LEFT JOIN files f ON f.path = r.path GROUP BY r.session, r.path'''):
        info.setdefault(session, {})[path] = rest
    # raw evidence is never offered: nobody checked it, and one export can name hundreds of files
    skip = {s for s, files in info.items() if all(f[0] == 'raw' for f in files.values())
            or (not everything and all(f[3] for f in files.values()))}
    score, why, where, notes, known = Counter(), {}, {}, [], {}

    def add(session, points, reason, path):
        # rank and number belong to the seed of the loop below. `info` lacks a session that an ingest added just now
        if session in info and session not in shown and session not in skip:
            score[session] += points / rank               # a link from the best result counts more than from the third
            why.setdefault(session, []).append((number, reason))
            where.setdefault(session, Counter())[path] += points / rank

    for rank, (number, seed) in enumerate(seeds[:SEEDS], 1):
        names, cited = Counter(), set()
        for (text,) in con.execute('SELECT fts.text FROM rows r JOIN fts ON fts.rowid = r.rid WHERE r.session = ?', (seed,)):
            names.update(names_in(text))
            cited.update(_ids(text))
        # a session id is a deliberate reference, so it counts as much as a name that only two sessions share
        for session in sorted(cited - {seed}):
            # the main transcript has the shortest path, helper runs lie in a folder below it
            add(session, 1.0, 'its session id is in', min(info.get(session, ['']), key=lambda p: (len(p), p)))
        if SESSION_ID.fullmatch(seed):
            for session, path in sorted(_mentions(con, seed, _ids, skip | {seed}).items()):
                add(session, 1.0, 'holds the session id of', path)
        if len(names) > MOST_NAMES:
            notes.append('result %d holds %d names, only the %d it mentions most were followed'
                         % (number, len(names), MOST_NAMES))
        for name, _ in sorted(names.items(), key=lambda kv: (-kv[1], kv[0]))[:MOST_NAMES]:
            if name not in known:
                known[name] = _mentions(con, name, names_in, skip, MOST_SESSIONS)
            others = {s: path for s, path in known[name].items() if s != seed}
            if len(known[name]) <= MOST_SESSIONS:
                for session, path in others.items():
                    add(session, 1.0 / len(others), name, path)

    # best score first; with equal scores the newer session
    best = sorted(score, key=lambda s: (round(score[s], 9), max(f[2] for f in info[s].values()), s), reverse=True)
    hits = []
    for s in best[:SHOW]:
        path = min(where[s], key=lambda p: (-round(where[s][p], 9), len(p), p))
        source, title, ts, _ = info[s].get(path) or min(info[s].values())     # a parallel ingest may have added the file
        hits.append({'session': s, 'path': path, 'source': source, 'title': title, 'ts': ts, 'why': why[s]})
    if not hits:
        common = sum(len(sessions) > MOST_SESSIONS for sessions in known.values())
        if common == 1:
            notes.append('1 shared name was skipped, it is in more than %d sessions' % MOST_SESSIONS)
        elif common > 1:
            notes.append('%d shared names were skipped, each is in more than %d sessions' % (common, MOST_SESSIONS))
    return hits, notes


def describe(why):
    """[(1, 'a.py'), (1, 'b.py'), (2, 'a.py')] -> 'shares a.py, b.py with result 1; shares a.py with result 2'.
    At most three names per result, then a count of the rest."""
    parts = []
    for number in sorted({n for n, _ in why}):
        said = [r for n, r in why if n == number]
        names = [r for r in said if ' ' not in r]
        parts += ['%s result %d' % (r, number) for r in said if ' ' in r]
        if names:
            more = ' and %d more' % (len(names) - 3) if len(names) > 3 else ''
            parts.append('shares %s%s with result %d' % (', '.join(names[:3]), more, number))
    return '; '.join(parts)
