#!/usr/bin/env python3
"""hotmem.py: hot search over the last N days of ALL your agent sessions (Claude Code, Codex, Gemini, any JSONL).

One file, except that search --linked also needs session_graph.py. Python stdlib only, SQLite FTS5.
No LLM, no network, no server.

  python3 hotmem.py ingest              # (re)index sessions modified in the last 14 days (incremental)
  python3 hotmem.py search "my query"   # best sessions first: path, date, snippet
  python3 hotmem.py hook                # Claude Code UserPromptSubmit hook: injects top hits on first prompt
  python3 hotmem.py stats               # what is indexed and how fresh
  python3 hotmem.py coverage            # sessions on disk vs in the index, per agent: is silence real?

Options: ingest --budget SECONDS (stop cleanly, continue next run) | search --all (no demotion of automated runs)
         search --recent DAYS [--deep] (recent sessions first, older ones only when needed)
         search --linked (also sessions that name the same rare file, code name or session id as the best results)
         coverage --json, --ignore NAME[,NAME]
Exit codes: 0 found / done / covered, 1 nothing found or a coverage gap, 2 bad usage or --linked failed,
            3 no readable index, 4 index stale, incomplete or empty, so "nothing found" proves nothing.

Where it looks (edit with env HOTMEM_ROOTS, separated by ':' on mac/linux, ';' on Windows):
  ~/.claude/projects   (Claude Code, also Claude Desktop Code tab)
  ~/.codex/sessions    (Codex CLI / app)
  ~/.gemini/tmp        (Gemini CLI chats)
  ~/.gemini/antigravity/brain, ~/.gemini/antigravity-cli/brain  (Antigravity)
  ~/.cursor/projects   (Cursor agent transcripts)
  + any folder you add, e.g. a Syncthing folder where other machines drop their sessions.

Why no distillation is required: the window is short (14 days), so raw sessions are still searchable
"by hand". Distillation (a few clean sentences per session) improves ranking when you have thousands of
sessions; it is an optional upgrade, not a precondition.

Env: HOTMEM_DB (default ~/.hotmem/hotmem.db), HOTMEM_DAYS (default 14), HOTMEM_ROOTS (extra roots),
     HOTMEM_STALE_HOURS (default 3: an index older than this is reported as stale),
     HOTMEM_NOTES, HOTMEM_RAW (off by default: folders of memory notes and of exported chats, see docs/).
License MIT. github.com/tonydzi
"""
import datetime
import functools
import glob
import hashlib
import heapq
import json
import math
import os
import re
import socket
import sqlite3
import sys
import time
import unicodedata
import uuid
from pathlib import Path

HOME = Path.home()
DB = Path(os.environ.get('HOTMEM_DB', HOME / '.hotmem' / 'hotmem.db'))


def _env_number(name, default):
    """A typo in a setting must not crash the hook or look like exit code 1, "nothing found"."""
    try:
        value = float(os.environ.get(name) or default)
        if not math.isfinite(value):
            raise ValueError
        return value
    except ValueError:
        print('%s is not a number, using %g' % (name, default), file=sys.stderr)
        return float(default)


DAYS = _env_number('HOTMEM_DAYS', 14)
STALE_HOURS = _env_number('HOTMEM_STALE_HOURS', 3)               # the suggested 2-hour schedule plus an hour of slack
OK, NOTHING, USAGE, NO_INDEX, NOT_CURRENT = 0, 1, 2, 3, 4        # exit codes, see the module docstring
DEFAULT_ROOTS = [
    ('claude', HOME / '.claude' / 'projects'),
    ('codex', HOME / '.codex' / 'sessions'),
    ('gemini', HOME / '.gemini' / 'tmp'),
    ('antigravity', HOME / '.gemini' / 'antigravity' / 'brain'),
    ('antigravity', HOME / '.gemini' / 'antigravity-cli' / 'brain'),
    ('cursor', HOME / '.cursor' / 'projects'),
]
NOTE_FILES = ('.md',)                            # read from HOTMEM_NOTES folders
RAW_FILES = ('.md', '.txt', '.srt', '.vtt')      # read from HOTMEM_RAW folders
RAW_JSON = 'HOTMEM_RAW: skipped %d JSON files. Convert them to text, or put JSONL chats into HOTMEM_ROOTS'
TIMELESS = ('note', 'raw')                       # sources without an age limit: they do not leave the window or fade
DATE = re.compile(r'(?<!\d)\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?!\d)')     # an order number is not a date
MAX_FILE = 20 * 1024 * 1024                      # a bigger note or export is reported as unreadable, not cut silently
MAX_TEXT = 4000        # one index row holds at most this many characters
MAX_CHUNKS = 10        # a message longer than MAX_TEXT * MAX_CHUNKS is cut there (see README, Honest limits)
INDEX_VERSION = '7'      # bump when parsing or masking changes what is stored, so existing indexes are rebuilt
BATCH_FILES, BATCH_SECONDS = 200, 5.0   # ingest commits this often, so a killed run loses at most one batch
LOCK_TIMEOUT = 1800      # a lock with no heartbeat for this long belongs to a dead run
AUTO_WEIGHT = 0.3        # automated runs repeat the same words every day; rank them below human sessions
# Agents that keep sessions on disk but are not indexed by default. Only `coverage` uses this list.
OTHER_AGENTS = [
    ('grok', '.grok/sessions', r'chat_history\.jsonl', 'jsonl'),
    ('mistral-vibe', '.vibe/logs/session', r'.*\.jsonl', 'jsonl'),
    ('kimi', '.kimi-code/sessions', r'wire\.jsonl', 'jsonl'),
    ('muse', '.local/share/muse/sessions', r'session\.jsonl', 'jsonl'),
    ('zcode', '.zcode/cli/rollout', r'.*\.jsonl', 'jsonl'),
    ('cursor', '.cursor/chats', r'store\.db', 'sqlite'),
    ('hermes', '.hermes', r'state\.db', 'sqlite'),
]
SKIP_ROLES = {'system', 'developer', 'tool'}
NOISE_PREFIXES = ('# AGENTS.md instructions', '<environment_context', '<user_instructions', '<permissions',
                  '<system-reminder', '<command-name>', '<local-command', 'Caveat: The messages below')
# Blocks the harness injects INSIDE a user message. Only closed blocks are cut: an unclosed tag may be a quote.
HARNESS_BLOCK = re.compile(r'<(system-reminder|task-notification|local-command-[\w-]+|user-prompt-submit-hook)\b[^>]*>'
                           r'.*?</\1\s*>', re.S | re.I)
# Opening words of prompts written by schedulers and orchestrators, not typed by a person.
AUTO_PROMPT = re.compile(r'\s*(<scheduled-task|\[(robot|routine|cron|automation|scheduled)\b'
                         r'|You are an? (autonomous |background )?(sub-?)?agent\b'
                         r'|Run the /[\w:-]+ skill now|Follow the instructions in \S.{0,200}? exactly\b)', re.I)


# ---------- secret masking: runs before any text enters the index ----------

SECRET_RE = re.compile(
    r'(\bsk-[A-Za-z0-9_-]{16,}|\b[sr]k_live_[A-Za-z0-9]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}'
    r'|\bglpat-[A-Za-z0-9_-]{16,}|\bnpm_[A-Za-z0-9]{30,}|\bhf_[A-Za-z0-9]{20,}|\bA[KS]IA[0-9A-Z]{16}'
    r'|\bxox[abeprs]-[A-Za-z0-9-]{10,}|\bAIza[0-9A-Za-z_-]{30,}|\b\d{8,10}:AA[A-Za-z0-9_-]{30,}'      # chat bot token
    r'|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})')                                                      # JWT
KEY_BLOCK = re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----', re.S)
KEY_END = re.compile(r'-----END [A-Z ]*PRIVATE KEY-----')
# A plain substring test is much cheaper than the regex above, and most messages hold none of these.
SECRET_HINTS = ('sk-', '_live_', 'ghp_', 'gho_', 'ghu_', 'ghs_', 'ghr_', 'github_pat_', 'glpat-', 'npm_', 'hf_', 'AKIA',
                'ASIA', 'xox', 'AIza', ':AA', 'eyJ')
# Between a name and its value: optional quotes, Markdown marks or backslashes (JSON inside a string) around ':' or '='.
_SEP = r'["\'`*\\]*\s*[:=]\**\s*["\'`*\\]*'
# The value. Inside quotes it runs to the closing quote and may hold spaces.
_VALUE = r'(?![`*\\])(?:(?<=")[^"\n]{%d,200}(?=")|(?<=\')[^\'\n]{%d,200}(?=\')|[^\s&"\'<>,;]{%d,})'
_CALL = r'(?![\w.\[\]]*\()'                                                                     # get_password(user)
_WORD = r'(?!(?:true|false|none|null)[)\]}.:`*\\]*(?:[\s&"\'<>,;]|$))' + _CALL                  # not a value
_PLAIN = r'(?!\d{1,9}[)\]}.:`*\\]*(?:[\s&"\'<>,;]|$))' + _WORD                                   # nor a counter: 4000
# Named secrets are masked by their NAME, whatever the value looks like. Each regex keeps group 1.
NAMED_SECRETS = [                                      # (one of these words must be present, regex)
    (('otp', 'one-time', 'one_time', 'one time', 'verification', '2fa', 'mfa', 'token', 'api'), re.compile(
        # An explicit authentication/one-time code has stronger context than bare "token: 4000".
        r'(?i)((?:\b(?:totp|otp|(?:one[-_ ]time|verification|2fa|mfa)[-_ ]?(?:code|password|token)'
        r'|(?:access|auth|bearer)[-_]?token|api[-_]?key)\b' + _SEP
        + r'|--(?:totp|otp|verification-code|one-time-code|2fa-code|mfa-code|(?:access|auth|bearer)-?token|token|api-?key)'
        r'(?:[ \t]+|=)["\x27\x60]*))'
        r'[0-9]{4,9}(?=[)"\x27\x60\]}.:\s&,;<>]|$)')),
    (('bearer', 'basic'), re.compile(
        r'(?i)(\b(?:Bearer|Basic)\s+)(?=[^\s]*\d)[A-Za-z0-9._~+/-]{12,}=*')),
    (('://',), re.compile(                             # scheme://user:password@host, the user may be empty
        r'(?i)(\b[a-z][a-z0-9+.-]{1,20}://[^\s/:@]{0,80}:)[^\s/@]{3,}(?=@)')),
    (('--',), re.compile(                              # command line flags: --token VALUE
        r'(?i)(--(?:(?:access|auth|bearer)-?token|token|password|passwd|pwd|(?:client-)?secret|api-?key|key|hmac'
        r'|sig|signature)(?:\s+|=)["\']?)(?!-)' + _PLAIN + r'[^\s"\'<>]{6,}')),
    (('pwd', 'passw', 'passcode', 'passphrase', 'пароль'), re.compile(        # may be all digits
        r'(?i)((?:pwd|passw(?:or)?d|passcode|passphrase|пароль)\b' + _SEP + ')'
        + _WORD + _VALUE % (3, 3, 3))),
    (('token', 'secret', 'api', 'hmac', 'private', 'signing', 'encryption'), re.compile(     # also at the end of a
        r'(?i)((?:token|secret'                                                              # word: accessToken
        r'|(?:api|private|signing|encryption|secret)[_-]?(?:access[_-]?)?key|hmac)\b' + _SEP + ')'
        + _PLAIN + _VALUE % (3, 3, 3))),
    (('key', 'sig', 'auth', 'credential'), re.compile(  # vaguer names: only with '=' and a longer value
        r'(?i)(\b(?:(?:api|access|secret|private|signing|client|x-amz|x-goog)[_-])?'
        r'(?:key|sig|signature|auth|credentials?)\b["\']?\s*=\s*["\']?)' + _PLAIN + _VALUE % (8, 8, 8))),
    (('_key', '_pass', '_pat', '_cred', '_auth'), re.compile(                # environment variables: PAYMENTS_KEY=...
        r'(\b[A-Z][A-Z0-9_]*_(?:KEY|PASS|PAT|CREDENTIALS?|AUTH)\s*=\s*["\']?)' + _PLAIN + _VALUE % (6, 6, 6))),
]
LONG_RUN = re.compile(r'[A-Za-z0-9_\-.=/+]{40,}')
UUID_RE = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
GIT_SHA = re.compile(r'[0-9a-f]{40}')


def _looks_random(piece):
    """A key without a known prefix: 20+ letters and digits that switch between digit, lower and upper case at
    40% or more of the neighbouring pairs. File names, dates and camelCase switch less often."""
    kinds = [None if not c.isalnum() else 0 if c.isdigit() else 1 if c.islower() else 2 for c in piece]
    known = [k for k in kinds if k is not None]
    if len(known) < 20 or 0 not in known or len(set(known)) < 2:
        return False
    pairs = [(a, b) for a, b in zip(kinds, kinds[1:]) if a is not None and b is not None]
    return bool(pairs) and sum(a != b for a, b in pairs) >= 0.4 * len(pairs)


def _mask_long(m):
    run = m.group(0)
    if GIT_SHA.fullmatch(run):                               # people search for commit hashes; not a secret
        return run
    pieces = re.split(r'[/.\s]+', UUID_RE.sub(' ', run))      # session ids and paths stay searchable
    return '[secret]' if any(_looks_random(p) for p in pieces) else run


def mask_secrets(text):
    """Replace keys, tokens and passwords with [secret]. Best effort: see docs/secret-masking.md for what it misses."""
    ends = [m.end() for m in KEY_END.finditer(text)] if 'PRIVATE KEY' in text else []
    if ends:                                             # look no further than the last END: a file full of BEGIN lines
        text = KEY_BLOCK.sub('[secret]', text[:ends[-1]]) + text[ends[-1]:]         # would take hours otherwise
    if any(map(text.__contains__, SECRET_HINTS)):
        text = SECRET_RE.sub('[secret]', text)
    low = text.lower()
    # Only Bearer/Basic can match without a colon, equals sign or double hyphen.
    rules = NAMED_SECRETS
    if ':' not in text and '=' not in text and '--' not in text:
        rules = (rule for rule in NAMED_SECRETS if 'bearer' in rule[0] and 'basic' in rule[0])
    for hints, rx in rules:
        if any(map(low.__contains__, hints)):
            text = rx.sub(lambda m: m.group(1) + '[secret]', text)
    return LONG_RUN.sub(_mask_long, text) if len(text) >= 40 else text


def _folders(env):
    """Folders named in one setting -> (present, missing). `*` works, for example ~/.claude/projects/*/memory."""
    present, missing = [], []
    for raw in os.environ.get(env, '').split(os.pathsep):
        if not raw.strip():
            continue
        path = os.path.expanduser(raw)
        # a folder that exists under this exact name wins, even when the name holds [ or *
        found = [path] if os.path.isdir(path) or not glob.has_magic(path) else sorted(glob.glob(path))
        dirs = [Path(p) for p in found if os.path.isdir(p)]
        present += dirs
        if not dirs:
            missing.append(Path(path))
        if glob.has_magic(path) and found != [path]:
            missing += [Path(p) for p in _closed(path)]
    return present, missing


def _closed(pattern):
    """Folders on the way of a pattern that cannot be opened, and links whose target is offline. glob skips both
    without a word. Each step is really tried, because os.access does not know about Windows or macOS privacy rules."""
    out, name = [], ''
    part = pattern.rstrip(os.sep + (os.altsep or ''))
    while True:
        for p in sorted(glob.glob(part)):
            try:
                if os.path.islink(p) and not os.path.exists(p):
                    out.append(p)
                elif glob.has_magic(name):
                    os.scandir(p).close()
                elif name:
                    os.stat(os.path.join(p, name))
            except (FileNotFoundError, NotADirectoryError):
                pass
            except OSError:
                out.append(p)
        if not glob.has_magic(part):
            return out
        part, name = os.path.split(part)


FOLDER_SETTINGS = (('HOTMEM_ROOTS', 'extra'), ('HOTMEM_NOTES', 'note'), ('HOTMEM_RAW', 'raw'))


def missing_roots():
    """[(setting, source, folder)] named in a setting but not there now: a typo, or a drive or sync folder that is
    offline."""
    return [(env, source, p) for env, source in FOLDER_SETTINGS for p in _folders(env)[1]]


def roots():
    """[(source, folder)] that ingest reads: agent folders first, then HOTMEM_ROOTS, notes and raw evidence."""
    return [(n, p) for n, p in DEFAULT_ROOTS if p.is_dir()] \
        + [(source, p) for env, source in FOLDER_SETTINGS for p in _folders(env)[0]]


def _timeless_settings():
    """The note and raw folder settings as one string, stored by ingest: a search with other settings can then tell."""
    named = {env: [os.path.expanduser(raw) for raw in os.environ.get(env, '').split(os.pathsep) if raw.strip()]
             for env, source in FOLDER_SETTINGS if source in TIMELESS}
    return json.dumps({env: folders for env, folders in named.items() if folders}, sort_keys=True)


def _ensure_db_dir():
    default_dir = HOME / '.hotmem'
    is_default = DB.parent == default_dir
    existed = DB.parent.exists()
    if os.name == 'posix' and is_default and not existed:
        DB.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(DB.parent, 0o700)
    else:
        DB.parent.mkdir(parents=True, exist_ok=True)


def _tighten_db_permissions():
    if os.name != 'posix':
        return
    if not DB.exists():
        fd = os.open(str(DB), os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
    for suffix in ('', '-wal', '-shm', '-journal'):
        p = Path(str(DB) + suffix)
        if p.exists():
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass


def connect():
    _ensure_db_dir()
    con = sqlite3.connect(DB)
    con.executescript('''
    CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL, size INT, source TEXT,
                                     ver TEXT DEFAULT '', auto INT DEFAULT 0);
    CREATE TABLE IF NOT EXISTS rows(rid INTEGER PRIMARY KEY, path TEXT, source TEXT, session TEXT,
                                    role TEXT, ts TEXT, title TEXT);
    CREATE INDEX IF NOT EXISTS ix_rows_path ON rows(path);
    CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(text, tokenize="unicode61 remove_diacritics 2");
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    ''')
    have = {row[1] for row in con.execute('PRAGMA table_info(files)')}
    for col, decl in (('ver', "TEXT DEFAULT ''"), ('auto', 'INT DEFAULT 0'), ('unread_lines', 'INT DEFAULT 0')):      # index made by 1.0
        if col not in have:
            con.execute('ALTER TABLE files ADD COLUMN %s %s' % (col, decl))
    return con


# ---------- parsing: pull (role, text, ts, session) out of any session format ----------

def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for it in content:
            if isinstance(it, str):
                parts.append(it)
            elif isinstance(it, dict) and it.get('type') in (None, 'text', 'input_text', 'output_text'):
                parts.append(it.get('text') or '')
        return '\n'.join(p for p in parts if p)
    if isinstance(content, dict):
        return content.get('text') or ''
    return ''


def _msg(o):
    """Return (role, text, ts, session) or None. Knows Claude Code, Codex, Gemini, Antigravity, Cursor, generic chat JSON."""
    if not isinstance(o, dict):
        return None
    ts = o.get('timestamp') or o.get('ts') or o.get('created_at') or ''
    sid = o.get('sessionId') or o.get('session_id') or ''
    if o.get('type') in ('user', 'assistant') and isinstance(o.get('message'), dict):      # Claude Code
        m = o['message']
        return m.get('role') or o['type'], _text_of(m.get('content')), ts, sid
    if o.get('role') in ('user', 'assistant') and isinstance(o.get('message'), dict):      # Cursor
        return o['role'], _text_of(o['message'].get('content')), ts, sid
    if o.get('type') in ('USER_INPUT', 'PLANNER_RESPONSE'):                               # Antigravity
        return ('user' if o['type'] == 'USER_INPUT' else 'assistant'), _text_of(o.get('content')), ts, sid
    if o.get('type') == 'response_item' and isinstance(o.get('payload'), dict):            # Codex rollout
        p = o['payload']
        if p.get('type') == 'message':
            return p.get('role', ''), _text_of(p.get('content')), ts, sid
        return None
    if o.get('type') == 'message' and 'role' in o:                                          # old Codex
        return o.get('role', ''), _text_of(o.get('content')), ts, sid
    if o.get('type') in ('user', 'gemini', 'model') and 'content' in o:                     # Gemini CLI
        return ('user' if o['type'] == 'user' else 'assistant'), _text_of(o.get('content')), ts, sid
    if o.get('role') in ('user', 'assistant', 'model') and ('content' in o or 'text' in o):  # generic
        return o['role'], _text_of(o.get('content', o.get('text'))), ts, sid
    return None


def _iter_objects(path, skipped):
    if path.suffix.lower() == '.jsonl':                     # utf-8-sig: a byte order mark must not hide the first message
        with path.open('r', encoding='utf-8-sig', errors='replace') as f:
            for line in f:
                line = line.strip()
                if line.startswith('{'):
                    try:
                        yield json.loads(line)
                    except (ValueError, RecursionError):    # broken or absurdly nested line: skip only this line
                        skipped[0] += 1
                        continue
                elif line:
                    skipped[0] += 1
    else:                                                   # .json: a chat file with a list of messages
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig', errors='replace'))
        except RecursionError as e:
            raise ValueError('nested too deeply') from e
        # A broken file raises: ingest then reports it as unreadable and tries again next time.
        msgs = data.get('messages') if isinstance(data, dict) else data
        if msgs is not None and not isinstance(msgs, list):
            raise ValueError('messages is not a list')
        if isinstance(msgs, list):
            sid = data.get('sessionId', '') if isinstance(data, dict) else ''
            for m in msgs:
                if isinstance(m, dict):
                    m.setdefault('sessionId', sid)
                    yield m
                else:
                    skipped[0] += 1


def _chunks(text, most=MAX_CHUNKS):
    """Split one long message into rows of at most MAX_TEXT characters, cut at a newline or space so
    words stay whole. Everything past MAX_TEXT * most is dropped."""
    out, at = [], 0
    while at < len(text) and len(out) < most:
        end = at + MAX_TEXT
        if len(text) <= end:
            out.append(text[at:])
            break
        cut = max(text.rfind('\n', at, end + 1), text.rfind(' ', at, end + 1))
        if cut < at + MAX_TEXT // 2:                         # no good break point: hard cut
            cut = end
        out.append(text[at:cut].rstrip())
        at = cut
        while at < len(text) and text[at].isspace():
            at += 1
    return out


def _plain(value):
    """Text that SQLite can store. Half an emoji (a lone surrogate, left when an agent cuts a string) becomes '?';
    a list or object where a string belongs becomes ''."""
    return str(value).encode('utf-8', 'replace').decode('utf-8') if isinstance(value, (str, int, float)) else ''


def _origin(o):
    """Who started this turn, as recorded by the harness: 'human', 'sdk', 'scheduled', ... or '' when not recorded."""
    origin = o.get('origin')
    kind = origin.get('kind') if isinstance(origin, dict) else origin
    if 'human' in (kind, o.get('turnOrigin')) or o.get('promptSource') in ('typed', 'queued'):
        return 'human'
    return str(o.get('turnOrigin') or kind or '')


def _antigravity_session(path):
    """Every Antigravity file is named transcript.jsonl; the folder under brain/ is the session id."""
    if path.name.lower() == 'transcript.jsonl':
        if path.parent.name == 'logs' and path.parent.parent.name == '.system_generated':
            return path.parent.parent.parent.name
        for p in path.parents:
            if p.parent.name == 'brain':
                return p.name
    return ''


def parse_file(path):
    """Read one session file -> {'session', 'title', 'auto', 'rows': [(role, text, ts), ...]}.

    auto is True for runs no person took part in: headless calls, scheduled tasks, orchestrator prompts. One reply
    from a person on top of the opening prompt makes it a human session again."""
    out, title, session = [], '', _antigravity_session(path)
    first, headless, scheduled, recorded = '', False, False, False
    user_turns = human_turns = 0
    seed_human = False
    skipped = [0]
    for o in _iter_objects(path, skipped):
        if isinstance(o, dict) and o.get('type') == 'session_meta':                          # Codex header
            meta = o['payload'] if isinstance(o.get('payload'), dict) else {}
            session = session or _plain(meta.get('id', ''))           # a forked session repeats its parent's header: first wins
            headless = headless or meta.get('originator') == 'codex_exec'
        try:
            m = _msg(o)
        except (TypeError, ValueError, RecursionError):
            skipped[0] += 1
            continue
        if not m:
            continue
        role, text, ts, sid = m[0], unicodedata.normalize('NFC', _plain(m[1])), _plain(m[2]), _plain(m[3])
        if not isinstance(role, str):
            skipped[0] += 1
            continue
        session = session or sid
        if role in SKIP_ROLES or not text or o.get('isMeta'):
            continue
        if role == 'user':
            text = HARNESS_BLOCK.sub(' ', text)
        text = text.strip()
        if not text or text.startswith(NOISE_PREFIXES):       # injected instructions, not the human
            continue
        if role == 'user':
            origin = _origin(o)
            user_turns += 1
            human_turns += origin == 'human'
            recorded = recorded or bool(origin)
            if not first:
                first, seed_human = text, origin == 'human'
                headless = headless or o.get('entrypoint') == 'sdk-cli'
                scheduled = origin == 'scheduled'
        if len(text) < 3:
            continue
        text = mask_secrets(text)                             # mask before splitting: a key cannot straddle a cut
        if role == 'user' and not title and not text.startswith('<'):
            title = text.splitlines()[0][:120]
        for chunk in _chunks(text):
            out.append((role, chunk, ts))
    if skipped[0] and not out:
        raise ValueError('no readable messages in damaged session')
    if not recorded and not headless:                         # older logs do not say who typed: count every user turn
        human_turns, seed_human = user_turns, True
    auto = headless or scheduled or bool(AUTO_PROMPT.match(first))
    if human_turns - int(seed_human) >= 1:
        auto = False
    if not title and first:                                   # e.g. <scheduled-task name="...">
        title = mask_secrets(first).splitlines()[0].strip('<> ')[:120]
    return {'session': session or path.stem, 'title': title, 'auto': auto, 'rows': out, 'unread_lines': skipped[0]}


def parse_text(path, source):
    """Read one note or one exported chat or transcript -> the same dict as parse_file, with the file as one session.

    What it keeps: the whole text, masked, with the file name in front so that a search can match it. The title comes
    from the front matter (name: or title:), else the first heading, else the file name. A note is dated by its file. A
    raw file is dated by the first YYYY-MM-DD in its front matter or name, else 'undated': the date of an exported file
    is the day of the export. Raises ValueError for a file that is too big or is not text, and ingest names it."""
    if not path.is_file():                                   # opening a named pipe would wait forever
        raise ValueError('not a regular file')
    with path.open('rb') as f:
        data = f.read(MAX_FILE + 1)
        mtime = os.fstat(f.fileno()).st_mtime
    if len(data) > MAX_FILE:
        raise ValueError('bigger than %d bytes' % MAX_FILE)
    text = data.decode('utf-16' if data[:2] in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig', errors='replace')
    if '\0' in text or text.count('\ufffd') * 100 > len(text):     # one bad byte is fine, an old code page is not
        raise ValueError('not UTF-8 or UTF-16 text')
    # NFC: macOS file names and some exports store a letter and its accent apart, and a search would then miss them
    name, stem = unicodedata.normalize('NFC', path.name), unicodedata.normalize('NFC', path.stem)
    text = unicodedata.normalize('NFC', text.replace('\r\n', '\n').replace('\r', '\n')).strip()
    front = re.match(r'---\n(.*?)(?<=\n)---(?:\n|$)', text, re.S)
    head = front.group(1) if front else ''
    named = re.search(r'(?mi)^(?:name|title):[ \t]*(\S.*)$', head) \
        or re.search(r'(?m)^#{1,6}[ \t]+(\S.*)$', text[front.end():] if front else text)
    title = mask_secrets(_plain(named.group(1).strip(' "\'') if named else stem))[:120]
    if source == 'note':
        ts = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(mtime))
        # copies of one note in several project folders become one result
        session = 'note:' + hashlib.sha256((name + '\n' + text).encode('utf-8', 'replace')).hexdigest()
    else:
        day = DATE.search(head) or DATE.search(name)
        ts, session = day.group(0) if day else 'undated', 'raw:' + str(path)
    body = mask_secrets(_plain(stem + '\n' + text)) if text else ''
    return {'session': session, 'title': title, 'auto': False,
            'rows': [(source, chunk, ts) for chunk in _chunks(body, most=MAX_FILE)]}


# ---------- ingest ----------

def _get(con, key):
    row = con.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    return row[0] if row else None


def _put(con, key, value):
    con.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, value))


def _lock_path():
    return Path(str(DB) + '.lock')


def _lock_is_dead(lock):
    """True when the run that made this lock is gone: its process no longer exists, or it has stopped touching the lock."""
    try:
        if time.time() - lock.stat().st_mtime >= LOCK_TIMEOUT:
            return True
        owner = json.loads(lock.read_text(encoding='utf-8'))
        pid, host = int(owner['pid']), owner['host']
    except FileNotFoundError:
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False                                          # lock from 1.0 or half written: wait for the timeout
    if os.name != 'posix' or host != socket.gethostname():    # os.kill(pid, 0) is not a harmless probe on Windows
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


def _take_lock():
    """Create the lock file and return its content, or None when a live ingest holds it."""
    lock = _lock_path()
    token = json.dumps({'pid': os.getpid(), 'host': socket.gethostname(), 'id': uuid.uuid4().hex})
    for _ in range(2):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if not _lock_is_dead(lock):
                return None
            lock.unlink(missing_ok=True)
            continue
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(token)
        return token
    return None


def _release_lock(token):
    lock = _lock_path()
    try:
        if lock.read_text(encoding='utf-8') == token:         # never remove a lock another run has taken over
            lock.unlink()
    except OSError:
        pass


def _why(e):
    """A short reason for an unreadable file or folder, masked, on one line."""
    text = getattr(e, 'strerror', None) or '%s: %s' % (type(e).__name__, e)
    return ' '.join(mask_secrets(_plain(text)).split())[:120]


def _walk(root, cutoff, errors, source='', skipped=None):
    """Yield (path, mtime, size) of session-like files under root modified since cutoff. Unreadable folders go to
    errors, a dict of path -> reason. Other files are skipped by name, before the slower stat call. For notes and raw evidence the age does not
    count, and hidden files and folders (.git, .obsidian) are skipped."""
    timeless = source in TIMELESS
    exts = ('.jsonl', '.json', '.jsonl.zst', '.jsonl.gz', '.db')
    if timeless:
        exts = NOTE_FILES if source == 'note' else RAW_FILES + exts[:4]
    def bad(e):
        errors[str(e.filename or root)] = _why(e)
    for folder, subdirs, names in os.walk(str(root), onerror=bad):
        if timeless:
            subdirs[:] = [d for d in subdirs if not d.startswith('.')]
        for name in names:
            if timeless and name.startswith('.'):
                continue
            path = os.path.join(folder, name)
            if not name.lower().endswith(exts):
                if source == 'raw' and skipped is not None:
                    skipped.add(path)
                continue
            try:
                st = os.stat(path)
            except FileNotFoundError:                         # deleted while we walk
                continue
            except OSError as e:
                errors[path] = _why(e)
                continue
            if timeless or st.st_mtime >= cutoff:
                yield path, st.st_mtime, st.st_size


def _wanted(source, path):
    """Is this a file that ingest reads? In extra folders a .json file counts only when its path says it is a chat."""
    low = str(path).lower()
    p = Path(path)
    # Antigravity keeps transcript_full.jsonl next to transcript.jsonl; reading both indexes the session twice.
    if source == 'antigravity' or (p.parent.name == 'logs' and p.parent.parent.name == '.system_generated'):
        if p.name.lower() != 'transcript.jsonl':
            return False
    if source == 'cursor':      # other .json files under ~/.cursor/projects are tool settings, not chats
        return low.endswith('.jsonl')
    if source in TIMELESS:
        return low.endswith(NOTE_FILES if source == 'note' else RAW_FILES)
    return low.endswith('.jsonl') or (low.endswith('.json') and (source != 'extra' or 'chat' in low))


def ingest(quiet=False, budget=None):
    _ensure_db_dir()                                     # fresh install: the lock lives next to the index
    token = _take_lock()
    if token is None:
        print('another ingest is running, skip')
        return OK
    con = None
    try:
        _tighten_db_permissions()
        con = connect()
        return _ingest(con, quiet, budget)
    finally:
        if con is not None:
            con.close()
        _release_lock(token)


def _ingest(con, quiet, budget):
    """Update the index in small committed steps.

    Each file is replaced inside one transaction, so a killed run never leaves half a session. While files are still
    waiting, meta 'incomplete' says so, and it is removed only at the very end: a run that died half way cannot look
    finished. The next run continues with the files that are left."""
    t0 = time.time()
    cutoff = t0 - DAYS * 86400
    if _get(con, 'index_version') != INDEX_VERSION:      # stored by an older parser: every file must be read again
        if con.execute('SELECT 1 FROM files LIMIT 1').fetchone():
            _put(con, 'compact', '1')
        con.execute("UPDATE files SET ver=''")
        _put(con, 'index_version', INDEX_VERSION)
        _put(con, 'incomplete', '{}')
        con.commit()
    found, errors, raw_json = {}, {}, 0
    raw_skipped = set()
    for source, root in roots():
        for path, mtime, size in _walk(root, cutoff, errors, source, raw_skipped):
            if _wanted(source, path):
                found.setdefault(path, (source, mtime, size))
            elif source == 'raw' and path not in found:      # HOTMEM_ROOTS may read the same folder
                raw_json += 1
                raw_skipped.add(path)
    known = {p: (m, s, v) for p, m, s, v in con.execute('SELECT path, mtime, size, ver FROM files')}
    ageless = dict(con.execute("SELECT path, source FROM files WHERE source IN ('note', 'raw')"))
    # A folder that is offline or unreadable now is not proof that its sessions were deleted: keep them until they age out.
    # For a pattern such as projects/*/memory that is everything below the part before the first `*`.
    gone = [re.split(r'[^\\/]*[*?\[]', str(p))[0] for _, _, p in missing_roots()]
    offline = tuple(p.rstrip('\\/') + os.sep for p in gone + list(errors))
    for key, (mtime, _, ver) in known.items():           # aged out of the window or deleted
        kept = key in errors or key.startswith(offline)
        if key not in found and not (kept and (key in ageless or mtime >= cutoff) and ver == INDEX_VERSION):
            _drop(con, key)
            con.execute('DELETE FROM files WHERE path=?', (key,))
    # a folder moved from HOTMEM_RAW to HOTMEM_NOTES or back: the same files need the other label
    todo = [k for k, (source, m, s) in found.items() if known.get(k) != (m, s, INDEX_VERSION)
            or ageless.get(k, source) != source]
    todo.sort(key=lambda k: found[k][1], reverse=True)   # newest first: an interrupted run has read the useful part
    if todo:
        _put(con, 'incomplete', json.dumps({'done': 0, 'total': len(todo)}))
    con.commit()
    done, last_commit, stopped = 0, time.time(), False
    for key in todo:
        if done and budget is not None and time.time() - t0 >= budget:    # always read one file, so runs make progress
            stopped = True
            break
        source, mtime, size = found[key]
        try:
            key.encode('utf-8')                          # a file name that is not valid text cannot be stored
            s = parse_text(Path(key), source) if source in TIMELESS else parse_file(Path(key))
        except Exception as e:                           # one broken or locked file must not stop the others
            errors[key] = _why(e)
            if known.get(key, ('', '', INDEX_VERSION))[2] != INDEX_VERSION:
                _drop(con, key)                          # its old rows were masked by older rules: do not keep them
                con.execute('DELETE FROM files WHERE path=?', (key,))
        else:
            _drop(con, key)
            for role, text, ts in s['rows']:
                cur = con.execute('INSERT INTO rows(path, source, session, role, ts, title) VALUES(?,?,?,?,?,?)',
                                  (key, source, s['session'], role, ts, s['title']))
                con.execute('INSERT INTO fts(rowid, text) VALUES(?,?)', (cur.lastrowid, text))
            con.execute('INSERT OR REPLACE INTO files(path, mtime, size, source, ver, auto, unread_lines) VALUES(?,?,?,?,?,?,?)',
                        (key, mtime, size, source, INDEX_VERSION, int(s['auto']), s.get('unread_lines', 0)))
        done += 1
        if done % BATCH_FILES == 0 or time.time() - last_commit >= BATCH_SECONDS:
            _put(con, 'incomplete', json.dumps({'done': done, 'total': len(todo)}))
            con.commit()
            last_commit = time.time()
            try:
                os.utime(str(_lock_path()))              # heartbeat: this run is alive
            except OSError:                              # someone removed the lock file: the data is still fine
                pass
    if stopped:
        _put(con, 'incomplete', json.dumps({'done': done, 'total': len(todo)}))
        con.commit()
        print('stopped at the %gs budget: %d of %d changed files read, newest first. Run ingest again to continue'
              % (budget, done, len(todo)))
        return NOT_CURRENT
    _put(con, 'last_ingest', str(t0))                    # the start: anything written later is not in the index
    _put(con, 'window_days', str(DAYS))
    unread = ['%s (%s)' % (_plain(p), why) for p, why in errors.items()]
    _put(con, 'read_errors', json.dumps(unread))
    _put(con, 'raw_json', str(raw_json))
    _put(con, 'timeless', _timeless_settings())
    con.execute("DELETE FROM meta WHERE key='incomplete'")
    con.commit()
    if _get(con, 'compact'):                             # wipe text stored by older masking rules from free pages too
        con.execute("INSERT INTO fts(fts) VALUES('optimize')")
        con.commit()
        con.execute('VACUUM')
        con.execute("DELETE FROM meta WHERE key='compact'")      # only now: an interrupted compaction is repeated
        con.commit()
    if not quiet:
        print('ok: %d files in window, %d re-indexed, %.1fs' % (len(found), done, time.time() - t0))
        if unread:
            print('could not read %d files or folders, see: hotmem.py coverage' % len(unread))
            print('\n'.join(['  ' + line for line in unread[:5]] + ['  ...'] * (len(unread) > 5)))
        partial = _partial_reads(con)
        if partial:
            print(partial)
        if raw_json:
            print(RAW_JSON % raw_json)
        skipped_counts = {}
        for path in raw_skipped.difference(found):
            name = os.path.basename(path).lower()
            ext = next((suffix for suffix in ('.jsonl.gz', '.jsonl.zst') if name.endswith(suffix)),
                       os.path.splitext(name)[1])
            label = repr(mask_secrets(_plain(ext))) if ext else '(no extension)'
            skipped_counts[label] = skipped_counts.get(label, 0) + 1
        if skipped_counts:
            print('HOTMEM_RAW: skipped files by extension: ' + ', '.join(
                '%s: %d' % item for item in sorted(skipped_counts.items())))
        for env, _, p in missing_roots():
            print('%s folder not found or not open to you: %s' % (env, p))
    return OK


def _drop(con, key):
    rids = [r for (r,) in con.execute('SELECT rid FROM rows WHERE path=?', (key,))]
    con.executemany('DELETE FROM fts WHERE rowid=?', [(r,) for r in rids])
    con.execute('DELETE FROM rows WHERE path=?', (key,))


# ---------- can the index be trusted right now? ----------

def _ago(seconds):
    return '%d min' % (seconds / 60) if seconds < 7200 else '%d h' % (seconds / 3600) if seconds < 172800 \
        else '%d days' % (seconds / 86400)


def _partial_reads(con):
    files = list(con.execute("SELECT path, unread_lines FROM files WHERE unread_lines > 0 ORDER BY path"))
    if not files:
        return ''
    return '%d unreadable records in %d session files; first is %s (%d)' % (
        sum(n for _, n in files), len(files), _plain(files[0][0]), files[0][1])


def health(con):
    """-> {'last': epoch or None, 'problems': [...], 'notes': [...]}.

    problems: reasons why an empty answer proves nothing (exit code 4). notes: smaller holes worth printing."""
    problems, notes = [], []
    last = _get(con, 'last_ingest')
    last = float(last) if last else None
    inc = _get(con, 'incomplete')
    if last is None:
        problems.append('no ingest has finished yet')
    elif time.time() - last > STALE_HOURS * 3600:
        problems.append('STALE: last finished ingest was %s ago' % _ago(time.time() - last))
    elif last - time.time() > 300:
        problems.append('last ingest is in the future: check the clock')
    if inc is not None:
        n = json.loads(inc)
        running = _lock_path().exists() and not _lock_is_dead(_lock_path())
        problems.append('INCOMPLETE: ingest %s%s' % ('is still running' if running else 'was interrupted',
                        ', %d of %d changed files read' % (n['done'], n['total']) if n else ''))
    elif last is not None and _get(con, 'index_version') != INDEX_VERSION:
        problems.append('index was built by another version of hotmem.py')
    if not problems and not con.execute('SELECT 1 FROM files LIMIT 1').fetchone():
        problems.append('the index is empty: no session files were found in the indexed folders')
    window = _get(con, 'window_days')
    if window and float(window) < DAYS:
        problems.append('index covers %g days, you asked for %g' % (float(window), DAYS))
    if last is not None and _timeless_settings() not in ('{}', _get(con, 'timeless')):
        problems.append('HOTMEM_NOTES or HOTMEM_RAW is not what the last ingest used: run ingest with the same setting')
    bad = json.loads(_get(con, 'read_errors') or '[]')
    if bad:
        notes.append('%d files or folders could not be read, the first is %s' % (len(bad), _plain(bad[0])))
    partial = _partial_reads(con)
    if partial:
        notes.append(partial)
    raw_json = int(_get(con, 'raw_json') or 0)
    if raw_json:
        notes.append(RAW_JSON % raw_json)
    notes += ['%s folder not found or not open to you: %s' % (env, p) for env, _, p in missing_roots()]
    return {'last': last, 'problems': problems, 'notes': notes}


# ---------- search ----------

STOPWORDS = frozenset(
    'the and for with this that from have has had was were are not but you your what when where which who how '
    'can will would should could about into over than then there their them they its our out all any use using '
    'как что это для или при так его она они мне вот уже был все еще если когда чтобы'.split())


def _terms(q):
    """Words -> list of prefix terms, without repeats. Stopwords are skipped, unless the query has nothing else. Long words are cut to 5 letters: a crude stemmer that catches word forms
    in Russian and other inflected languages (памяти/память, sessions/session). Two-letter words written in upper case (CI, UI, DB, PR) are kept as exact
    tokens: they are usually acronyms, and a prefix term would also match longer words starting with them. The case check has to happen before
    lower-casing, so it runs on the original query. Stopwords fall back to being searched only when the query has neither content words nor acronyms:
    otherwise a stopword next to an acronym would match every session containing the stopword."""
    q = unicodedata.normalize('NFC', q)
    words = [w for w in re.findall(r'\w+', q.lower()) if len(w) >= 3]
    words = [w for w in words if w not in STOPWORDS]
    acronyms = ['"%s"' % w.lower() for w in re.findall(r'\w+', q) if len(w) == 2 and w.isupper() and w.isalpha()]
    if not words and not acronyms:
        words = [w for w in re.findall(r'\w+', q.lower()) if len(w) >= 3]
    terms = ['"%s"*' % (w[:5] if len(w) > 6 else w) for w in words]
    terms += acronyms
    return list(dict.fromkeys(terms))


def _fts_query(q):
    return ' OR '.join(_terms(q))


def _group(source, last_days, recent):
    """Which part of the answer a session belongs to: 'main', 'older' (only with --recent) or 'raw'."""
    if source == 'raw':
        return 'raw'
    return 'older' if recent is not None and source != 'note' and last_days > recent else 'main'


def search(q, n=8, everything=False, recent=None):
    """-> (hits, last ingest). A row that holds all the words of the query beats a row that repeats one of them: the
    text score is multiplied by the squared share of matched words. Automated runs are weighted down and repeats of
    the same run are folded into one hit, unless everything=True.

    Hits come in groups, each ranked on its own and cut to n: hit['group'] is 'main', 'older' or 'raw', and
    hit['group_size'] counts the sessions of the group before the cut. Raw evidence is a group of its own, so an archive
    cannot push sessions out. With recent=DAYS, sessions whose last message is older than that become 'older'."""
    if not DB.exists():
        return [], None
    con = connect()
    try:
        last = con.execute("SELECT value FROM meta WHERE key='last_ingest'").fetchone()
        terms = _terms(q)
        fq = ' OR '.join(terms)
        if not fq:
            return [], last and float(last[0])
        # one read transaction for the candidate query and the snippet lookups below, so a concurrent ingest()
        # cannot delete a kept row in between
        con.execute('BEGIN')
        # no snippet() here: it is costly, so it runs below only for the one row kept per session. The rows are
        # streamed: only the 10 best per session are held (the ranking counts no more hits than that)
        matched = {}                                    # rowid -> how many different query words it holds
        if len(terms) > 1:
            for term in terms:
                for (rid,) in con.execute('SELECT rowid FROM fts WHERE fts MATCH ?', (term,)):
                    matched[rid] = matched.get(rid, 0) + 1
        now = time.time()
        top = {}                                        # session -> min-heap of its best (score, rid, ...) rows
        for rid, path, source, session, ts, title, auto, s in con.execute(
                '''SELECT r.rid, r.path, r.source, r.session, r.ts, r.title, COALESCE(f.auto, 0), bm25(fts)
                   FROM fts JOIN rows r ON r.rid = fts.rowid LEFT JOIN files f ON f.path = r.path
                   WHERE fts MATCH ?''', (fq,)):
            words = matched.get(rid, 1)
            # relevance, gently decayed by age; notes and raw evidence do not fade
            score = -s / (1 + (0 if source in TIMELESS else _age_days(ts, path, now) / 7.0))
            score *= (words / len(terms)) ** 2
            if auto and not everything:
                score *= AUTO_WEIGHT
            heap = top.setdefault(session, [])
            item = (score, -rid, path, source, ts, title, auto, words)
            if len(heap) < 10:
                heapq.heappush(heap, item)
            elif item > heap[0]:
                heapq.heapreplace(heap, item)
        # the date of the last message of each file: a copied or synced file has a new file date and old messages
        ends = dict(con.execute('''SELECT path, MAX(CASE WHEN ts GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T*'
                                   THEN ts END) FROM rows GROUP BY path''')) if recent is not None else {}
        groups = {'main': {}, 'older': {}, 'raw': {}}
        for session, heap in top.items():
            age = min(_age_days(ends.get(it[2]), it[2], now) for it in heap) if ends else 0
            groups[_group(heap[0][3], age, recent)][session] = heap
        out = []
        for group, sessions in groups.items():
            ranked = _rank(sessions, len(terms))
            if not everything:
                ranked = _fold_repeats(ranked)
            if group == 'main':
                ranked = _leave_room(ranked, n)
            left = n
            for b in ranked:
                if not left:
                    break
                row = con.execute("SELECT snippet(fts, 0, '«', '»', '…', 14), text FROM fts WHERE fts MATCH ? AND rowid = ?",
                                  (fq, b.pop('rid'))).fetchone()
                if row is None:                          # not expected inside one transaction; skip, do not crash
                    continue
                left -= 1
                clean = mask_secrets(row[1])             # rows of an index built by 1.0 may still hold a key
                b['snippet'] = row[0] if clean == row[1] else clean[:200]
                b['title'] = mask_secrets(b['title'])
                b['group'], b['group_size'] = group, len(ranked)
                if ends:
                    b['last_days'] = min(_age_days(ends.get(p), p, now) for p in b['paths'])
                    b['file_date'] = all(_ts_epoch(ends.get(p)) is None for p in b['paths'])
                out.append(b)
    finally:
        con.close()
    return out, last and float(last[0])


def _rank(top, terms):
    """{session: its best rows} -> one hit per session, best first."""
    # the best 400 of those rows overall, so a session with many long, chunked messages cannot fill the
    # candidate limit and push other sessions out
    kept = heapq.nlargest(400, ((it, session) for session, heap in top.items() for it in heap))
    best = {}
    for (score, nrid, path, source, ts, title, auto, words), session in kept:
        b = best.get(session)
        if b is None:
            best[session] = {'score': score, 'hits': 1, 'path': path, 'source': source, 'ts': ts, 'title': title,
                             'rid': -nrid, 'session': session, 'auto': bool(auto), 'matched': words, 'terms': terms,
                             'most': words, 'paths': {path}, 'similar': 0}
        else:
            b['hits'] += 1
            b['auto'] = b['auto'] and bool(auto)
            b['most'] = max(b['most'], words)
            b['paths'].add(path)
    # rank before the cut to n, so snippet() (one FTS MATCH each) runs only for the sessions returned
    return sorted(best.values(), key=lambda b: b['score'] * (1 + 0.1 * min(b['hits'], 10)), reverse=True)


def _leave_room(ranked, n):
    """Notes do not fade with age, so a folder of them could fill all n places. Notes after the best n // 2 (at least
    one) go behind the sessions; they are still shown when places are left. Without notes nothing moves."""
    notes = [b for b in ranked if b['source'] == 'note'][max(1, n // 2):]
    late = {b['session'] for b in notes}
    return [b for b in ranked if b['session'] not in late] + notes


def recent_is_enough(hits, everything=False):
    """Does a recent session answer the query on its own? Yes when one message holds two thirds of the words, rounded
    up. An automated run does not count, because a nightly job would answer every time; nor does a note."""
    return any(h['group'] == 'main' and h['source'] != 'note' and h['most'] * 3 >= h['terms'] * 2
               and (everything or not h['auto']) for h in hits)


def _fold_repeats(ranked):
    """Keep the best run of each repeated automated job. Runs are the same job when their titles match once digits
    (dates, counters) are ignored. Human sessions are never folded."""
    out, first = [], {}
    for b in ranked:
        key = re.sub(r'[\d\W_]+', ' ', b['title'].lower()).strip() if b['auto'] else ''
        if key and key in first:
            first[key]['similar'] += 1
            continue
        if key:
            first[key] = b
        out.append(b)
    return out


@functools.lru_cache(maxsize=8192)
def _ts_epoch(ts):
    """Epoch seconds of a stored timestamp, or None when it cannot be parsed. Chunks of one message share a ts.
    Explicit offsets and UTC (Z) identify an instant; a timestamp without a zone is read as local time."""
    try:
        # Python 3.9 does not accept a trailing Z in fromisoformat.
        if not isinstance(ts, str) or len(ts) < 19:
            return None
        parsed = datetime.datetime.fromisoformat(ts[:-1] + '+00:00' if ts.endswith('Z') else ts)
        return parsed.timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _age_days(ts, path, now):
    epoch = _ts_epoch(ts)
    if epoch is not None:
        return max(0.0, (now - epoch) / 86400)
    try:
        return (now - os.path.getmtime(path)) / 86400
    except OSError:
        return DAYS


def _scope():
    """What an answer covers, in words."""
    on = {source for source, _ in roots()}
    return 'last %d days%s%s' % (DAYS, ', notes' if 'note' in on else '', ', raw evidence' if 'raw' in on else '')


GROUP_TITLES = {'older': 'older sessions:', 'raw': 'raw evidence (exported text, nobody checked or summarised it):'}


def _fmt(hits, last, state=None, recent=None):
    age = _ago(max(0, time.time() - last)) + ' ago' if last else 'never'
    lines = ['hot search (%s, index built %s):' % (_scope(), age)]
    lines += _warnings(state)
    group = 'main'
    if recent is not None:
        lines.append('recent, last message within %g days:' % recent)
        if not any(h['group'] == 'main' for h in hits):
            lines.append('  nothing')
    shown, sizes = {}, {}
    if recent is not None:
        for h in hits:
            g = h['group']
            shown[g] = shown.get(g, 0) + 1
            sizes[g] = h['group_size']

    def omitted(g):
        count = sizes.get(g, 0) - shown.get(g, 0)
        if count > 0:
            lines.append('  ... %d more matching %s' % (count, 'files' if g == 'raw' else 'sessions'))

    for h in hits:
        if h['group'] != group:
            omitted(group)
            group = h['group']
            lines.append(GROUP_TITLES[group])
        tags = [h['source']] + (['auto'] if h['auto'] else []) + [(h['ts'] or '')[:16]]
        if h['terms'] > 1:
            tags.append('%d/%d words' % (h['matched'], h['terms']))
        if 'last_days' in h and h['source'] not in TIMELESS:
            tags.append('%s %s ago' % ('file date' if h['file_date'] else 'last message', _ago(h['last_days'] * 86400)))
        title = h['title'][:80] + (' (+%d similar runs)' % h['similar'] if h['similar'] else '')
        lines.append('- [%s] %s | %s | %s' % (' · '.join(tags), title, h['snippet'].replace('\n', ' '), h['path']))
    omitted(group)
    return '\n'.join(lines)


def _warnings(state):
    return ['! ' + w for w in state['problems'] + state['notes']] if state else []


def _state():
    con = connect()
    try:
        return health(con)
    finally:
        con.close()


def _shown_and_hidden(hits, deep, everything):
    """Split the hits of a --recent search: what to print, and one line about what was left out ('' when nothing)."""
    if deep or not recent_is_enough(hits, everything):
        return hits, ''
    shown = [h for h in hits if h['group'] == 'main']
    sizes = {h['group']: h['group_size'] for h in hits}
    left = ['%s: %d' % (name, sizes[g]) for g, name in (('older', 'older sessions'), ('raw', 'raw files')) if g in sizes]
    return shown, 'not shown, but matching at least one word: %s. Add --deep to see them' % ', '.join(left) if left else ''


def _linked_part(shown, everything):
    """The extra lines of --linked: other sessions that name the same rare file, code name or session id as the best
    results. Nothing above these lines changes. Printed also when empty, so that silence is not mistaken for a search."""
    import session_graph                                 # search_cli has called _link_module_problem
    # 'result N' in the text is the Nth printed result; raw evidence and automated runs have a number but start no links
    start = [(i, h['session']) for i, h in enumerate(shown, 1) if h['source'] != 'raw' and (everything or not h['auto'])]
    con = connect()
    try:
        hits, notes = session_graph.linked(con, start, {h['session'] for h in shown}, everything)
    finally:
        con.close()
    lines = ['linked sessions (they name the same file or code name, your words may be missing):']
    for h in hits:
        lines.append('- [%s · %s] %s | %s | %s' % (h['source'], h['ts'][:16], mask_secrets(h['title'])[:80],
                                                  mask_secrets(session_graph.describe(h['why'])), h['path']))
    if not hits:
        lines.append('  none outside the results above' if start else '  none: every result above is raw or automated')
    return '\n'.join(lines + ['! ' + note for note in notes])


def _link_module_problem():
    """Why session_graph.py, the only optional file, cannot be used; '' when it can. A plain search never asks."""
    if not Path(__file__).resolve().with_name('session_graph.py').is_file():
        return '--linked needs session_graph.py in the same folder as hotmem.py'
    try:
        from session_graph import describe, linked  # noqa: F401
    except Exception as e:                               # broken, locked or half copied: name it, not the index
        return '--linked cannot load session_graph.py: %s' % _why(e)
    return ''


def search_cli(args):
    """The `search` command: read the options, print the results or say why there are none, return the exit code.
    A failure while reading the index is left to main()."""
    everything, deep, linked, recent = '--all' in args, '--deep' in args, '--linked' in args, None
    args = [part for a in args if a not in ('--all', '--deep', '--linked')
            for part in (a.split('=', 1) if a.startswith('--recent=') else [a])]
    if '--recent' in args:
        i = args.index('--recent')
        if i + 1 < len(args) and re.fullmatch(r'\d+(\.\d+)?', args[i + 1]):
            recent = float(args[i + 1])
            if math.isfinite(recent):
                del args[i:i + 2]
    if '--recent' in args or (deep and recent is None):
        print('usage: hotmem.py search [--all] [--linked] [--recent DAYS [--deep]] WORDS')
        return USAGE
    q = ' '.join(args)
    if not _terms(q):
        print('nothing found: the query has no searchable words (3+ letters, or an upper-case pair like CI)')
        return USAGE
    if not DB.exists():
        print('no index at %s, so this is not an answer. Run: python3 hotmem.py ingest' % DB)
        return NO_INDEX
    hits, last = search(q, everything=everything, recent=recent)
    state = _state()
    if hits:
        shown, hidden = _shown_and_hidden(hits, deep, everything) if recent is not None else (hits, '')
        print(_fmt(shown, last, state, recent))
        more, failed = '', ''
        if linked:                                       # the search itself worked: whatever fails here, keep it
            failed = _link_module_problem()
            try:
                more = '' if failed else _linked_part(shown, everything)
            except Exception as e:
                failed = '--linked failed: %s' % _why(e)
            failed += '. The results above do not depend on it. Run again without --linked' if failed else ''
        for part in (more, hidden, failed):
            if part:
                print(part)
        return USAGE if failed else OK
    if state['problems'] or state['notes']:                # an unread folder or file may hold the answer
        print('nothing found, but the index cannot prove absence:')
        print('\n'.join(_warnings(state)))
        print('Run: python3 hotmem.py ingest, then search again')
        return NOT_CURRENT
    print('nothing found in the %s (index built %s ago)' % (_scope(), _ago(max(0, time.time() - last))))
    print('\n'.join(_warnings(state) + ['This covers indexed folders only: python3 hotmem.py coverage']))
    return NOTHING


# ---------- coverage: is silence real? ----------

def coverage_rows(con, last):
    """One row per agent folder: session files on disk in the window vs files the index has read.

    It walks the disk again and does not trust what ingest reported about itself.
      pending  changed after the last finished ingest: the next ingest picks it up
      missing  older than that ingest and still not in the index: a real hole
      unread   files hotmem.py cannot open: compressed sessions, JSON in a HOTMEM_RAW folder"""
    cutoff = time.time() - DAYS * 86400
    known = {p: (m, s) for p, m, s in con.execute('SELECT path, mtime, size FROM files')}
    with_text = {p for (p,) in con.execute('SELECT DISTINCT path FROM rows')}
    partial = {p for (p,) in con.execute('SELECT path FROM files WHERE unread_lines > 0')}
    out, seen = [], set()
    scan = roots()
    present = {n for n, _ in scan}
    for source, root in scan:
        errors = {}
        r = {'agent': source, 'folder': str(root), 'on_disk': 0, 'indexed': 0, 'pending': 0, 'missing': 0, 'unread': 0}
        texts = 0
        for path, mtime, size in _walk(root, cutoff, errors, source):
            if path in seen:
                continue
            seen.add(path)
            low = path.lower()
            if low.endswith(('.jsonl.zst', '.jsonl.gz')) or (source == 'raw' and low.endswith(('.jsonl', '.json'))):
                r['on_disk'] += 1
                r['unread'] += 1
            elif _wanted(source, path):
                r['on_disk'] += 1
                if known.get(path) == (mtime, size):
                    r['indexed'] += 1
                    texts += path in with_text
                    r['unread'] += path in partial
                else:
                    r['pending' if mtime > last else 'missing'] += 1
        r['unread'] += len(errors)
        r['status'] = 'GAP' if r['missing'] or r['unread'] else 'ok'
        if r['indexed'] and not texts:
            r['status'] = 'NO TEXT'                       # files were read, but the format was not understood
        out.append(r)
    for name, root in DEFAULT_ROOTS:
        if name not in present:
            out.append({'agent': name, 'folder': str(root), 'on_disk': 0, 'indexed': 0, 'pending': 0, 'missing': 0,
                        'unread': 0, 'status': 'no folder'})
    for _, source, root in missing_roots():
        out.append({'agent': source, 'folder': str(root), 'on_disk': 0, 'indexed': 0, 'pending': 0, 'missing': 0,
                    'unread': 0, 'status': 'OFFLINE'})
    for name, rel, pattern, kind in OTHER_AGENTS:
        root = HOME / rel
        if not root.is_dir():
            continue
        n = sum(1 for path, _, _ in _walk(root, cutoff, {}) if path not in seen
                and re.fullmatch(pattern, os.path.basename(path)))
        if n:
            out.append({'agent': name, 'folder': str(root), 'on_disk': n, 'indexed': 0, 'pending': 0, 'missing': n,
                        'unread': 0, 'status': 'NOT INDEXED (%s)' % kind})
    return out


def coverage(args):
    as_json, ignore, rest = '--json' in args, set(), [a for a in args if a != '--json']
    if len(rest) == 2 and rest[0] == '--ignore':
        ignore = set(rest[1].split(','))
    elif rest:
        print('usage: hotmem.py coverage [--json] [--ignore NAME[,NAME]]')
        return USAGE
    if not DB.exists():
        print('no index at %s, cannot judge coverage. Run: python3 hotmem.py ingest' % DB)
        return NO_INDEX
    con = connect()
    try:
        state = health(con)
        rows = [r for r in coverage_rows(con, state['last'] or 0) if r['agent'] not in ignore]
    finally:
        con.close()
    gaps = [r for r in rows if r['status'] not in ('ok', 'no folder')]
    if state['problems'] or not any(r['on_disk'] for r in rows):
        verdict, code = 'CANNOT JUDGE', NOT_CURRENT       # an old index, or no sessions at all, proves nothing
    elif gaps:
        verdict, code = 'GAPS', NOTHING
    else:
        verdict, code = 'COVERED', OK
    if as_json:
        print(json.dumps({'verdict': verdict, 'days': DAYS, 'last_ingest': state['last'], 'problems': state['problems'],
                          'notes': state['notes'], 'rows': rows}, ensure_ascii=False, indent=1))
        return code
    print('coverage (last %g days, index built %s)' % (DAYS, _ago(max(0, time.time() - state['last'])) + ' ago'
                                                      if state['last'] else 'never'))
    print('\n'.join(_warnings(state) + ['%-13s %8s %8s %8s %8s %7s  %-20s %s' % (
        'agent', 'on disk', 'indexed', 'pending', 'missing', 'unread', 'status', 'folder')]))
    for r in rows:
        print('%-13s %8d %8d %8d %8d %7d  %-20s %s' % (r['agent'], r['on_disk'], r['indexed'], r['pending'],
                                                      r['missing'], r['unread'], r['status'], r['folder']))
    print('verdict: %s' % verdict)
    return code


# ---------- Claude Code hook ----------

def hook():
    """UserPromptSubmit hook. Searches once per session (first real prompt). Never breaks the prompt.
    When the index cannot be trusted and nothing was found, it says so once and tries again on the next prompt."""
    try:
        data = json.loads(sys.stdin.buffer.read().decode('utf-8', errors='replace'))
        prompt, sid = (data.get('prompt') or '').strip(), data.get('session_id') or 'x'
        mark = DB.parent / 'seen' / re.sub(r'[^\w-]', '_', sid)
        warned = mark.exists() and mark.read_text(encoding='utf-8') == 'unavailable'
        if len(prompt) < 12 or prompt.startswith('/') or (mark.exists() and not warned):
            return 0
        hits, problems = [], ['no index yet, run: hotmem.py ingest']
        try:
            if DB.exists():
                found, last = search(prompt[:300], n=4)
                # a resumed session must not find itself; raw evidence is too noisy to push into a prompt unasked
                hits = [h for h in found if h['session'] != sid and h['group'] == 'main'][:3]
                state = _state()
                problems = state['problems']
        except sqlite3.Error as e:
            hits, problems = [], ['index not readable (%s)' % type(e).__name__]
        _ensure_db_dir()                                     # keeps ~/.hotmem private when the hook runs first
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text('unavailable' if problems and not hits else str(time.time()), encoding='utf-8')
        if hits:
            ctx = _fmt(hits, last, state) + '\nMaybe this was already done: check before starting.'
        elif problems and not warned:
            ctx = ('hot search is not available: %s. This does NOT mean the topic is new: check past sessions another way.'
                   % '; '.join(problems))
        else:
            return 0
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': ctx}}))
    except Exception:
        pass
    return 0


def stats():
    if not DB.exists():
        print('no index yet: run  python3 hotmem.py ingest')
        return NO_INDEX
    con = connect()
    try:
        for source, files, auto, rows in con.execute(
                '''SELECT f.source, COUNT(*), SUM(f.auto), SUM((SELECT COUNT(*) FROM rows r WHERE r.path=f.path))
                   FROM files f GROUP BY f.source'''):
            print('%-7s files=%-6d automated=%-6d messages=%d' % (source, files, auto or 0, rows or 0))
        state = health(con)
    finally:
        con.close()
    last = state['last']
    print('last ingest: %s' % ('%s (%s ago)' % (time.strftime('%Y-%m-%d %H:%M', time.localtime(last)),
                                               _ago(max(0, time.time() - last))) if last else 'never'))
    print('\n'.join(_warnings(state) + ['roots: ' + ', '.join(str(p) for _, p in roots())]))
    return NOT_CURRENT if state['problems'] else OK


def _utf8_stdio():
    """Pipes use the locale code page on Windows; agents and hooks exchange UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def main(argv):
    _utf8_stdio()
    cmd, args = (argv[1] if len(argv) > 1 else 'help'), argv[2:]
    try:
        if cmd == 'ingest':
            if not args:
                return ingest()
            if len(args) == 2 and args[0] == '--budget' and re.fullmatch(r'\d+(\.\d+)?', args[1]):
                budget = float(args[1])
                if math.isfinite(budget):
                    return ingest(budget=budget)
            print('usage: hotmem.py ingest [--budget SECONDS]')
            return USAGE
        if cmd == 'search' and args:
            return search_cli(args)
        if cmd == 'coverage':
            return coverage(args)
        if cmd == 'stats':
            if args:
                print('usage: hotmem.py stats')
                return USAGE
            return stats()
    except sqlite3.Error as e:
        print('index not readable: %s (%s). If it is not just busy, delete the file and run ingest' % (DB, e))
        return NO_INDEX
    except OSError as e:                                 # e.g. no permission: must not exit with 1, "nothing found"
        print('cannot use the index %s: %s' % (DB, e))
        return NO_INDEX
    if cmd == 'hook':
        return hook()
    print(__doc__)
    return OK if cmd in ('help', '-h', '--help') else USAGE


if __name__ == '__main__':
    sys.exit(main(sys.argv))
