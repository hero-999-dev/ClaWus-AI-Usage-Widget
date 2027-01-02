"""How many tokens the AI tools on this computer used per day, counted from their own local logs.

Claude Code, Codex, Mistral Vibe and Copilot write their counts into their logs, OpenCode and Hermes
into a database of their own. Those logs can
take gigabytes, so each file is read once and later only from where the last reading stopped. The
counts stay when a tool deletes its old logs. Antigravity and Cursor keep no counts themselves, and
Pixel AI Orchestra runs Claude Code and Codex without a session log: those counts come from Orchestra's
records of the calls it made. Orchestra in turn gets the totals of every service (share). What is
kept (clawus-tokens.db beside the program): a hash per answer, its time, its counts and the name of
the model. No text, no project names, no paths. No count is estimated: a tool without counts in its logs is left out.
Only the dollars are an estimate: what the counts would cost at the API prices of prices.py. A damaged
file is not thrown away, it may hold counts whose logs are gone: the newest one stays as
clawus-tokens-damaged-<date>.db.

The counting runs in a process of its own ("--count-tokens"): inside ClaWus it made every click wait.
"""
import collections
import functools
import hashlib
import itertools
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta, timezone
from pathlib import Path

import collectors
import office_bridge
import prices

SERVICES = ('claude', 'codex', 'mistral', 'antigravity', 'cursor', 'opencode', 'hermes', 'copilot')
# Orchestra's name for a service: ours. Mistral is not read there: Vibe logs Orchestra's calls like any other,
# so they would count twice. The others leave no log of them.
ORCHESTRA = {'google': 'antigravity', 'cursor': 'cursor', 'claude': 'claude', 'codex': 'codex'}
SHARE_DAYS = 370                    # days that Orchestra gets one by one; the older ones as one sum
COUNT_EVERY = 600                   # seconds between counts for Orchestra
SINCE = 1_672_531_200               # 2023: none of the tools is older, an earlier time is a wrong clock
_FORMAT = 3                         # 0 kept only the last 32 days, 1 no models, 2 not what was written to the cache
_COMMIT_EVERY = 1.0
_CHUNK = 4_000_000
_AHEAD = 6                          # logs opened at the same time: a virus scanner makes each one wait


def db_path():
    return Path(collectors._app_dir()) / 'clawus-tokens.db'


def _hash(text):
    return int.from_bytes(hashlib.blake2b(text.encode('utf-8', 'replace'), digest_size=8).digest(), 'big', signed=True)


def _epoch(at):
    """Seconds since 1970. collectors._parse_ts gives UTC without saying so."""
    return at.replace(tzinfo=timezone.utc).timestamp() if hasattr(at, 'timestamp') else at


def _count(value):
    return max(0, int(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _model(name):
    """The bare name of a model: no folder or provider before it, no date or "[1m]" behind it. None if it is not one."""
    found = re.match(r'[A-Za-z0-9][\w.:+-]*', re.split(r'[\\/]', name)[-1]) if isinstance(name, str) else None
    return re.sub(r'-20\d{6}$', '', found[0])[:64] if found else None


def _claude(d, _file):
    msg = d.get('message')
    use = msg.get('usage') if isinstance(msg, dict) else None
    if d.get('type') != 'assistant' or not isinstance(use, dict) or not msg.get('id'):
        return None
    # input that is written to the cache is still input; only what is read back from it is apart
    written, kept = _count(use.get('cache_creation_input_tokens')), use.get('cache_creation')
    long = min(written, _count(kept.get('ephemeral_1h_input_tokens'))) if isinstance(kept, dict) else 0
    return ('claude:' + str(msg['id']), collectors._parse_ts(d.get('timestamp')),
            _count(use.get('input_tokens')) + written,
            _count(use.get('cache_read_input_tokens')), _count(use.get('output_tokens')), _model(msg.get('model')),
            written - long, long)


def _openai(use):
    """OpenAI's and Mistral's input counts include the part that came from the cache."""
    cached = _count(use.get('cached_input_tokens'))
    return max(0, _count(use.get('input_tokens')) - cached), cached, _count(use.get('output_tokens'))


def _codex(d, file):
    pl = d.get('payload')
    if not isinstance(pl, dict):
        return None
    ts = collectors._parse_ts(d.get('timestamp'))
    if d.get('type') == 'turn_context':              # the events below do not name the model
        file['model'] = _model(pl.get('model'))
    elif d.get('type') == 'token_usage_record':
        if isinstance(pl.get('usage'), dict) and pl.get('response_id'):
            file['records'] = True
            return ('codex:' + str(pl['response_id']), ts, *_openai(pl['usage']),
                    _model(pl.get('model')) or file['model'], _count(pl['usage'].get('cache_write_input_tokens')))
    elif pl.get('type') == 'token_count' and not file['records']:      # Codex versions without the records
        info = pl.get('info')
        last, total = (info.get(k) for k in ('last_token_usage', 'total_token_usage')) if isinstance(info, dict) else (0, 0)
        if isinstance(last, dict) and isinstance(total, dict):         # the same total again is a repeat
            return (f"codex:{file['id']}:{total.get('total_tokens')}", ts, *_openai(last), file['model'])
    return None


def _copilot(d, file):
    """One total per session and model, written when the session ends. A resumed session goes on with the same
    totals, so the highest counts; like Vibe's they are on the day the session began."""
    about = d.get('data')
    if d.get('type') != 'session.shutdown' or not isinstance(about, dict) or not isinstance(about.get('modelMetrics'), dict):
        return None
    began = _count(about.get('sessionStartTime'))
    at, out = began / 1000 if began else collectors._parse_ts(d.get('timestamp')), []
    for name, found in about['modelMetrics'].items():
        use = found.get('usage') if isinstance(found, dict) else None
        if isinstance(use, dict):
            out.append((f"copilot:{file['id']}:{name}", at, *_openai(dict(
                input_tokens=use.get('inputTokens'), cached_input_tokens=use.get('cacheReadTokens'),
                output_tokens=use.get('outputTokens'))), _model(name), _count(use.get('cacheWriteTokens'))))
    return out


# {service: (what a line worth reading holds, its reader)}
LOGS = {'claude': (re.compile(b'"usage"'), _claude), 'codex': (re.compile(b'"t(?:oken_|urn_context")'), _codex),
        'copilot': (re.compile(b'"modelMetrics"'), _copilot)}


def _bases():
    home = collectors.HOME
    return {'claude': Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude') / 'projects',
            'codex': Path(os.environ.get('CODEX_HOME') or home / '.codex') / 'sessions',
            'mistral': home / '.vibe' / 'logs',
            'copilot': Path(os.environ.get('COPILOT_HOME') or home / '.copilot') / 'session-state'}


def _folders():
    """(service, folder with its logs) of every account. The counting process is told the additional ones by share_accounts(),
    and the services and accounts that are switched off: their logs are not opened."""
    bases, off = _bases(), _off()
    return list(dict.fromkeys([*((key, path) for key, path in bases.items() if key not in off),
                               *((collectors.base(key), Path(folder) / bases[collectors.base(key)].name)
                                 for key, folder in _accounts().items()
                                 if folder and key not in off and collectors.base(key) in bases)]))      # without one it has no logs of its own


def home(folder):
    """What the counts know an additional account by: its folder, so that one added later does not inherit
    the counts of an account that was removed."""
    return _hash(os.path.normcase(str(Path(folder))))


def _home(service, path):
    """The additional account a log or database belongs to, None for the first one of its service."""
    path = os.path.normcase(str(path))
    for key, folder in _accounts().items():
        if folder and collectors.base(key) == service and path.startswith(os.path.join(os.path.normcase(str(Path(folder))), '')):
            return home(folder)
    return None


def _accounts():
    return dict(collectors.ACCOUNTS or json.loads(os.environ.get('CLAWUS_ACCOUNTS') or '{}'))


def _homes(service, usual):
    """The folders of OpenCode's or Hermes' accounts that are not switched off; `usual`: those of the first one."""
    off = _off()
    return [*(usual if service not in off else []), *(Path(folder) for key, folder in _accounts().items()
                                                     if folder and key not in off and collectors.base(key) == service)]


def _off():
    return set(json.loads(os.environ.get('CLAWUS_OFF') or '[]'))


def _whole_off(service):
    """Whether a service is switched off with all its accounts."""
    return {service, *(key for key in _accounts() if collectors.base(key) == service)} <= _off()


def share_accounts(off=()):
    own = collectors.own_folder('opencode')
    return {**os.environ, **({'XDG_DATA_HOME': own} if own else {}), 'CLAWUS_ACCOUNTS': json.dumps(collectors.ACCOUNTS), 'CLAWUS_OFF': json.dumps(sorted(off))}


def _ledgers():
    """Where Pixel AI Orchestra keeps its calls, under its name of today and the one before."""
    base = Path(os.environ.get('APPDATA') or collectors.HOME / 'AppData' / 'Roaming')
    return [base / name / 'pixel-office' / 'office.sqlite' for name in ('Pixel AI Orchestra', 'Test Orchestra')]


def _opencode_files():
    """OpenCode's databases, those of every account."""
    return list(dict.fromkeys(path for home in _homes('opencode', [collectors.login_folder('opencode')])
                              for path in collectors.opencode_databases(home)))


def _hermes_files():
    """The databases of Hermes' accounts and those of their profiles."""
    local = Path(os.environ.get('LOCALAPPDATA') or collectors.HOME / 'AppData' / 'Local')
    bases = ([Path(os.environ['HERMES_HOME'])] if os.environ.get('HERMES_HOME') else
             [local / ('hermes' + os.environ.get('HERMES_DATA_DIR_SUFFIX', '')), collectors.HOME / '.hermes'])
    return [path for base in dict.fromkeys(_homes('hermes', bases)) for path in (base / 'state.db', *sorted(base.glob('profiles/*/state.db')))]


def _codex_models():
    """{file id: model} from Codex's own list of its sessions. It outlives a log that was deleted."""
    found = {}
    lists = [path for service, base in _folders() if service == 'codex' for path in base.parent.glob('state_*.sqlite')]
    for path in sorted(lists, key=lambda p: int(re.sub(r'\D', '', p.stem) or 0)):         # the newest version last: it wins
        try:
            db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
            try:
                for log, model in db.execute('SELECT rollout_path, model FROM threads'):
                    if isinstance(log, str) and _model(model):
                        found[_hash(str(Path(log.removeprefix('\\\\?\\'))))] = _model(model)
            finally:
                db.close()
        except sqlite3.Error as exc:                 # busy, or another version's: the model stays unknown
            collectors._dbg(f'codex sessions failed: {type(exc).__name__}')
    return found


def _vibe_model(summary):
    """(alias, model) from the session's meta.json. Its summary holds only the alias, and only if one was picked."""
    try:
        config = json.loads(summary.with_name('meta.json').read_text(encoding='utf-8'))['config']
        return _model(config.get('active_model')), _model(config.get('model_name'))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, None                            # sessions before November 2026 name it nowhere


def _files(since):
    """(service, path, size, changed) of every log touched since then, the newest first."""
    found = []
    for service, base in _folders():
        for path in base.rglob('listing-summary.json' if service == 'mistral' else '*.jsonl'):
            try:
                st = path.stat()
            except OSError:
                continue
            if st.st_mtime >= since:
                found.append((service, path, st.st_size, st.st_mtime_ns))
    return sorted(found, key=lambda f: -f[3])


def command(path):
    """Starts work() in a process of its own: the same program again, or this source folder's."""
    program = [sys.executable] if getattr(sys, 'frozen', False) else [
        sys.executable, '-X', 'utf8', str(Path(__file__).with_name('widget.py'))]
    return [*program, '--count-tokens', str(path), str(os.getpid())]


class Store:
    """What ClaWus shows: the result the counting process has written so far."""

    def __init__(self, path=None, off=tuple):
        self.path = path
        self.off = off              # gives the services and accounts that are switched off now
        self.days = {}              # {'2026-12-25': {'claude': (input, cache, output)}}
        self.hours = {}             # the same per hour, {'2026-12-25T14:00:00': ...}
        self.models = {}            # {'2026-12-25': {'claude': {model: input + output}}}, only the answers whose log names it
        self.costs = {}             # the same in dollars at the API prices, only the models with a price
        self.accounts = {}          # the same four under 'days', 'hours', 'models' and 'costs', but per account of the services that
        #                             have several: 'claude:' is the first one, 'claude:<home()>' an additional one
        self.version = 0            # goes up with every new result
        self.progress = None        # 0..1 while counting
        self.failed = False
        self.asked = None           # when share() last had it count
        self.whole = None           # (when, days) of the last count that read everything
        self._lock = threading.Lock()

    def start(self):
        """Count what is new, in the background. Does nothing while a count runs."""
        if self._lock.acquire(blocking=False):
            self.progress, self.failed = 0, False
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            path = Path(self.path or db_path())
            self._look(path)                            # the last result, until there is a newer one
            code = None
            while code is None:
                self.progress = 0
                code = self._count(path)
            self._look(path)
            self.failed = code != 0
            if not self.failed:
                self.whole = time.time(), self.days
        except OSError as exc:
            self.failed = True
            collectors._dbg(f'tokens failed: {type(exc).__name__}')
        finally:
            self.progress = None
            self._lock.release()

    def _count(self, path):
        """One counting process: its exit code, or None when a service was switched off meanwhile. It is stopped
        then, so that it reads no more of that service; the next one goes on where it was."""
        off = set(self.off())
        proc = subprocess.Popen(command(path), env=share_accounts(off), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                                | getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0))
        while True:
            try:
                return proc.wait(.5)
            except subprocess.TimeoutExpired:
                self._look(path)
            if set(self.off()) - off:
                proc.terminate()
                proc.wait()
                return None

    def _look(self, path):
        if not path.is_file():
            return
        try:
            db = sqlite3.connect(path, timeout=.2)
            try:
                found = db.execute('SELECT * FROM result').fetchone()      # an older file has no hours or models
            finally:
                db.close()
            if found:
                self.progress = found[1]
                days, hours = ({at: {k: tuple(v) for k, v in rows.items()} for at, rows in json.loads(text or '{}').items()}
                               for text in (*found[2:4], '')[:2])
                models, costs = (json.loads(text or '{}') for text in (*found[4:6], '', '')[:2])
                accounts = json.loads((*found[6:7], '')[0] or '{}')
                if (days, hours, models, costs, accounts) != (self.days, self.hours, self.models, self.costs, self.accounts):
                    self.days, self.hours, self.models, self.costs, self.accounts = days, hours, models, costs, accounts
                    self.version += 1
        except (sqlite3.Error, ValueError):             # being written, new or damaged: work() sees to it
            pass


def summary(days, today=None):
    """The counts as Orchestra gets them: a day each for the last year, one sum for what is older."""
    names = {ours: theirs for theirs, ours in ORCHESTRA.items()}
    since = ((today or date.today()) - timedelta(days=SHARE_DAYS - 1)).isoformat()
    recent, before = {}, {}
    for day, rows in days.items():
        for service, counts in rows.items():
            name = names.get(service, service)
            if day >= since:
                recent.setdefault(day, {})[name] = list(counts)
            else:
                before[name] = [a + b for a, b in zip(before.get(name, (0, 0, 0)), counts)]
    return {'since': since, 'days': recent, 'before': before}


def share(store, filename=None):
    """Pass the totals on to Pixel AI Orchestra when it is on this computer, and count again now and then for it."""
    if not any(path.is_file() for path in _ledgers()):
        return None
    if time.time() - (store.asked or 0) >= COUNT_EVERY:
        store.asked = time.time()
        store.start()                                # its result goes out with the next scan
    if not store.whole:
        return None
    at, days = store.whole
    return office_bridge.publish_tokens({'at': int(at * 1000), **summary(days)}, filename)


def _set_aside(path):
    """Rename a damaged database, its unfinished write too, and delete the older such copies. Raises OSError."""
    copy = path.with_name(f'{path.stem}-damaged-{time.strftime("%Y%m%d-%H%M%S")}{path.suffix}')
    path.rename(copy)
    journal = Path(f'{path}-journal')
    if journal.exists():
        journal.rename(f'{copy}-journal')
    collectors._dbg(f'tokens: damaged database kept as {copy.name}')
    for old in path.parent.glob(f'{path.stem}-damaged-*'):
        if not old.name.startswith(copy.name):
            try:
                old.unlink()
            except OSError:                                     # in use: the next time
                pass


def work(path, parent=None):
    """The counting process. 0 when all logs were read. Ends together with ClaWus."""
    if parent and os.name == 'nt':
        import ctypes
        k32 = ctypes.WinDLL('kernel32')
        k32.OpenProcess.restype = ctypes.c_void_p
        handle = k32.OpenProcess(0x100000, False, int(parent))              # SYNCHRONIZE
        # ClaWus ended while this process was starting; Windows still knows it as long as anyone holds a handle
        if not handle or k32.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0:
            return 1
        threading.Thread(target=lambda: (k32.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF),
                                         os._exit(1)), daemon=True).start()
    try:
        try:
            Counter(path).read()
        except sqlite3.DatabaseError as exc:
            if isinstance(exc, sqlite3.OperationalError):       # locked, disk full: the file is fine
                raise
            _set_aside(Path(path))
            Counter(path).read()                                # again from the logs
        return 0
    except Exception as exc:
        collectors._dbg(f'tokens failed: {type(exc).__name__}')
        return 1


class Counter:
    def __init__(self, path):
        self.path = path
        self.days, self.hours, self.models, self.costs = {}, {}, {}, {}
        self.accounts = {}
        self.progress = 0

    def read(self):
        since = SINCE
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.executescript(
                'CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY, read INTEGER, changed INTEGER, records INTEGER);'
                'CREATE TABLE IF NOT EXISTS answers(id INTEGER PRIMARY KEY, at INTEGER, service TEXT, input INTEGER,'
                ' cache INTEGER, output INTEGER, file INTEGER);'
                'CREATE TABLE IF NOT EXISTS names(id INTEGER PRIMARY KEY, model TEXT);'     # apart: older versions still count
                'CREATE TABLE IF NOT EXISTS writes(id INTEGER PRIMARY KEY, short INTEGER, long INTEGER);'      # to the cache, part of input
                'CREATE TABLE IF NOT EXISTS homes(file INTEGER PRIMARY KEY, home INTEGER);'     # logs of additional accounts
                'CREATE TABLE IF NOT EXISTS result(id INTEGER PRIMARY KEY, progress REAL, days TEXT, hours TEXT);')
            if db.execute('PRAGMA user_version').fetchone()[0] != _FORMAT:
                db.execute('DELETE FROM files')          # read every log once more for its older answers
                db.execute(f'PRAGMA user_version={_FORMAT}')
            for table, column, kind in (('files', 'tail', 'INTEGER'), ('files', 'model', 'TEXT'),
                                        ('result', 'hours', 'TEXT'), ('result', 'models', 'TEXT'),
                                        ('result', 'costs', 'TEXT'), ('result', 'accounts', 'TEXT')):
                if column not in [c[1] for c in db.execute(f'PRAGMA table_info({table})')]:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {kind}')
            # the names Vibe's settings give to a model; without the table every session is read once more for them
            unread = not db.execute("SELECT 1 FROM sqlite_master WHERE name='aliases'").fetchone()
            db.execute('CREATE TABLE IF NOT EXISTS aliases(alias TEXT, model TEXT, PRIMARY KEY(alias, model))')
            known = {row[0]: row[1:] for row in db.execute('SELECT id, read, changed, records, tail, model FROM files')}
            self._orchestra(db, since)
            self._databases(db, since)
            files = _files(since)
            self._belong(db, [*((service, path) for service, path, *_rest in files), *(('opencode', path) for path in _opencode_files()),
                              *(('hermes', path) for path in _hermes_files())])
            if db.execute('SELECT 1 FROM answers LIMIT 1').fetchone():
                self._publish(db)
            todo = []
            sessions = {}
            for service, path, size, changed in files:
                if service == 'mistral':
                    sessions[_hash(str(path))] = path
                old = known.get(_hash(str(path)))
                if not old or old[1] != changed or (unread if service == 'mistral' else size != old[0]):
                    todo.append((service, path, size, changed, old))
            total = sum(max(1, size - (old[0] if old and size >= old[0] else 0)) for _s, _p, size, _c, old in todo) or 1
            done, shown = 0, time.monotonic()
            for (service, path, size, changed, old), opened in self._ahead(todo):
                # written again without growing: another log of the same size. What was counted does not count twice
                start = old[0] if old and size > old[0] else 0
                file = opened.result()               # None: gone, locked, or a session of Vibe
                if start and file and old[3] is not None and old[3] not in (self._tail(file, start), self._tail(file, start, 0)):
                    start = 0                        # another log under the same name
                state = dict(id=_hash(str(path)), file=file, records=bool(old and old[2] and start),
                             model=old[4] if old and start else None)
                try:
                    if service == 'mistral':
                        end = self._session(db, path, size, since)
                    elif not file:
                        raise OSError
                    else:
                        for end in self._lines(db, service, file, start, state, since):
                            self.progress = min(1, (done + end - start) / total)
                            if time.monotonic() - shown > _COMMIT_EVERY:
                                self._save(db, state, end, 0)
                                self._publish(db)
                                shown = time.monotonic()
                except OSError:
                    end = start                      # gone or locked meanwhile: next time
                    changed = 0
                self._save(db, state, end, changed)
                if file:
                    file.close()
                done += max(1, size - start)
                self.progress = min(1, done / total)
            listed = functools.cache(_codex_models)      # read only if an answer has no name
            self._name(db, 'codex', lambda file: listed().get(file))
            # asked at every count: Vibe may write the name after the summary was read
            self._name(db, 'mistral', lambda file: file in sessions and next(filter(None, reversed(_vibe_model(sessions[file]))), None))
            self._publish(db)
        finally:
            db.close()

    @staticmethod
    def _belong(db, files):
        """Note which account each log belongs to. That stays known when the log is deleted."""
        known = dict(db.execute('SELECT file, home FROM homes'))
        for service, path in files:
            file, owner = _hash(str(path)), _home(service, path)
            if known.get(file) != owner:
                if owner is None:
                    db.execute('DELETE FROM homes WHERE file=?', (file,))
                else:
                    db.execute('INSERT OR REPLACE INTO homes VALUES(?,?)', (file, owner))

    @staticmethod
    def _ahead(todo):
        """(log, its open file) one after the other, with the next few being opened meanwhile."""
        def start(item):
            try:
                return None if item[0] == 'mistral' else open(item[1], 'rb')
            except OSError:
                return None
        waiting, items = collections.deque(), iter(todo)
        with ThreadPoolExecutor(_AHEAD) as pool:
            try:
                while True:
                    waiting.extend((item, pool.submit(start, item)) for item in itertools.islice(items, 2 * _AHEAD - len(waiting)))
                    if not waiting:
                        return
                    yield waiting.popleft()
            finally:                                 # stopped halfway: nothing stays open
                for _item, opened in waiting:
                    if opened.result():
                        opened.result().close()

    @staticmethod
    def _name(db, service, find):
        """Give the answers without a model the one find(file id) knows for their log. A name from the log itself stays."""
        for file, in db.execute('SELECT DISTINCT file FROM answers WHERE service=? AND id NOT IN (SELECT id FROM names)', (service,)).fetchall():
            model = find(file)
            if model:
                db.execute('INSERT OR IGNORE INTO names SELECT id, ? FROM answers WHERE service=? AND file=?', (model, service, file))

    @staticmethod
    def _tail(f, end, head=300):
        """A fingerprint of the first and the last part that was read, to tell a longer log from another one.
        head=0: as versions before 3.2.2 saved it."""
        try:
            f.seek(0)
            first = f.read(min(end, head))
            f.seek(max(0, end - 300))
            return int.from_bytes(hashlib.blake2b(first + f.read(min(end, 300)), digest_size=8).digest(), 'big', signed=True)
        except OSError:
            return None

    def _save(self, db, state, end, changed):
        changed = changed or int(time.time() * 1e9)
        db.execute('INSERT OR REPLACE INTO files(id, read, changed, records, tail, model) VALUES(?,?,?,?,?,?)', (
            state['id'], end, changed, state['records'], self._tail(state['file'], end) if state['file'] else None, state['model']))

    def _publish(self, db):
        self.days, self.hours, self.models, self.costs = {}, {}, {}, {}
        whole, apart = (self.days, self.hours, self.models, self.costs), ({}, {}, {}, {})
        homes = {}                                       # {service: its accounts with counts}
        # one line per model: an alias counts as its model, unless it stood for two
        real = dict(db.execute('SELECT alias, min(model) FROM aliases GROUP BY alias HAVING count(*)=1'))
        # by quarters of an hour, the smallest step between time zones: SQLite's own local time is slow
        # how long the prompt was is only known where an answer stands for one: not for the totals of a session or call
        steps = ' + '.join(f'(input + cache > {n})' for n in prices.STEPS)
        ledgers = ','.join(str(_hash(str(path))) for path in _ledgers())
        for at, service, model, step, owner, *counts, short, long in db.execute(
                "SELECT at / 900 * 900, service, model,"
                f" CASE WHEN service IN ('claude', 'codex', 'opencode') AND file NOT IN ({ledgers}) THEN {steps} ELSE 0 END, home,"
                ' sum(input), sum(cache), sum(output), total(short), total(long)'
                ' FROM answers LEFT JOIN names USING(id) LEFT JOIN writes USING(id) LEFT JOIN homes USING(file) GROUP BY 1, 2, 3, 4, 5'):
            hour = time.strftime('%Y-%m-%dT%H:00:00', time.localtime(at))
            cost = None
            if model:
                model = real.get(model, model) if service == 'mistral' else model
                cost = prices.cost(model, counts[0], short, long, counts[1], counts[2], step)
            account = f"{service}:{'' if owner is None else owner}"
            homes.setdefault(service, set()).add(account)
            for (days, hours, models, costs), key in (whole, service), (apart, account):
                for found, at in (days, hour[:10]), (hours, hour):
                    row = found.setdefault(at, {})
                    row[key] = tuple(map(sum, zip(row.get(key, (0, 0, 0)), counts)))
                for found, more in (models, counts[0] + counts[2] if model else None), (costs, cost):
                    if more is not None:
                        row = found.setdefault(hour[:10], {}).setdefault(key, {})
                        row[model] = row.get(model, 0) + more
        several = {account for accounts in homes.values() if len(accounts) > 1 for account in accounts}
        self.accounts = {name: {at: kept for at, row in found.items() if (kept := {k: v for k, v in row.items() if k in several})}
                         for name, found in zip(('days', 'hours', 'models', 'costs'), apart)} if several else {}
        db.execute('INSERT OR REPLACE INTO result(id, progress, days, hours, models, costs, accounts) VALUES(1,?,?,?,?,?,?)',
                   (self.progress, *map(json.dumps, (self.days, self.hours, self.models, self.costs, self.accounts))))
        db.commit()

    @staticmethod
    def _add(db, service, answer, file, since):
        key, at, *counts, model = answer[:6]
        written = (*answer[6:], 0, 0)[:2]                # to the cache: for a short time, for a long one
        if at is None or not any(counts):
            return
        at = _epoch(at)
        if at < since:
            return
        # an answer is logged several times while it grows, and again in a resumed session: it counts once
        db.execute('INSERT INTO answers VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET at=min(at,excluded.at),'
                   ' input=max(input,excluded.input), cache=max(cache,excluded.cache), output=max(output,excluded.output)',
                   (_hash(key), int(at), service, *counts, file))
        if model:
            db.execute('INSERT OR REPLACE INTO names VALUES(?,?)', (_hash(key), model))
        if any(written):
            db.execute('INSERT INTO writes VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET short=max(short,excluded.short),'
                       ' long=max(long,excluded.long)', (_hash(key), *written))

    def _lines(self, db, service, f, start, state, since):
        """Count the lines after `start`; yields how far it is. An unfinished last line waits."""
        needle, parse = LOGS[service]
        off = start
        rest, size = b'', _CHUNK
        f.seek(start)
        while True:
            more = f.read(size)
            data = rest + more
            end = data.rfind(b'\n') + 1
            if not end:
                if not more:
                    break
                rest, size = data, size * 2          # a line longer than this: read on
                continue
            found = needle.search(data, 0, end)
            while found:                             # only the lines with counts are looked at
                stop = data.index(b'\n', found.start())
                self._line(db, service, parse, data[data.rfind(b'\n', 0, found.start()) + 1:stop], state, since)
                found = needle.search(data, stop, end)
            off += end
            rest, size = data[end:], _CHUNK
            if not more:
                break
            yield off
            f.seek(off + len(rest))                  # _save may have read the tail meanwhile
        yield off

    def _line(self, db, service, parse, line, state, since):
        try:
            d = json.loads(line)
        except ValueError:
            return
        if not isinstance(d, dict):
            return
        before = state['records']
        answer = parse(d, state)
        if isinstance(answer, list):
            for one in answer:
                self._add(db, service, one, state['id'], since)
            return
        if answer and state['records'] and not before and answer[1] is not None:
            # Records from here on. Only the event of this same answer goes, the nearest one with its counts:
            # earlier answers have no record, and one of them can have the same counts.
            at = int(_epoch(answer[1]))
            db.execute('DELETE FROM answers WHERE id=(SELECT id FROM answers WHERE file=? AND service=? AND input=? AND cache=?'
                       ' AND output=? AND abs(at-?)<=60 AND id<>? ORDER BY abs(at-?) LIMIT 1)',
                       (state['id'], service, *answer[2:5], at, _hash(answer[0]), at))
        if answer:
            self._add(db, service, answer, state['id'], since)

    def _orchestra(self, db, since):
        """The finished calls whose numbers the service itself reported; Orchestra's estimates are left out."""
        off = {service for service in ORCHESTRA.values() if _whole_off(service)}
        for path in _ledgers():
            if not path.is_file():
                continue
            try:
                ledger = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
                try:
                    calls = ledger.execute(
                        "SELECT id, pool, at, json_extract(data, '$.meter.in'), json_extract(data, '$.meter.cached'),"
                        " json_extract(data, '$.meter.out'), json_extract(data, '$.model') FROM attempts WHERE mode='live' AND ended IS NOT NULL"
                        " AND json_extract(data, '$.meter.source')='reported'").fetchall()
                finally:
                    ledger.close()
            except sqlite3.Error as exc:             # busy, or another version's: the logs still count
                collectors._dbg(f'orchestra tokens failed: {type(exc).__name__}')
                continue
            for key, pool, at, given, cached, out, model in calls:
                if pool in ORCHESTRA and ORCHESTRA[pool] not in off and _count(at):
                    counts = _openai(dict(input_tokens=given, cached_input_tokens=cached, output_tokens=out))
                    self._add(db, ORCHESTRA[pool], (f'orchestra:{key}', at / 1000, *counts, _model(model)), _hash(str(path)), since)

    # OpenCode's answers of today's version and of the one before. An answer that was carried over keeps its id.
    # A fork copies the answers before it, under new ids: only those made in it count.
    _OPENCODE = (
        ("SELECT m.id, m.time_created, m.data FROM session_message m LEFT JOIN session_v2 s ON s.id=m.session_id"
         " WHERE m.type IN ('assistant', 'compaction') AND (s.fork_session_id IS NULL OR m.time_created >= s.time_created)"),
        "SELECT id, time_created, data FROM message")
    # Hermes keeps one total per session and model, which grows; versions before it one per session
    _HERMES = (
        ("SELECT session_id || ':' || coalesce(model, '') || ':' || coalesce(billing_provider, '') || ':' || coalesce(billing_base_url, '')"
         " || ':' || coalesce(billing_mode, '') || ':' || coalesce(task, ''), first_seen, input_tokens, cache_write_tokens,"
         " cache_read_tokens, output_tokens, model, session_id FROM session_model_usage"),
        ("SELECT id, started_at, input_tokens, cache_write_tokens, cache_read_tokens, output_tokens, model, id FROM sessions"))

    def _databases(self, db, since):
        """The answers of OpenCode and Hermes, whose databases also hold every chat: only counts are taken."""
        for path in _opencode_files():
            for rows in self._ask(path, self._OPENCODE):
                for key, at, data in rows:
                    try:
                        d = json.loads(data)
                        use, model = d.get('tokens'), d.get('model')
                        if not isinstance(use, dict) or not _count(at) or d.get('role', 'assistant') != 'assistant':
                            continue
                        cache = use.get('cache') if isinstance(use.get('cache'), dict) else {}
                        self._add(db, 'opencode', (
                            f'opencode:{key}', at / 1000, _count(use.get('input')) + _count(cache.get('write')), _count(cache.get('read')),
                            _count(use.get('output')) + _count(use.get('reasoning')),
                            _model(model.get('id') or model.get('modelID') if isinstance(model, dict) else d.get('modelID')),
                            _count(cache.get('write'))), _hash(str(path)), since)
                    except (ValueError, TypeError, AttributeError):
                        pass                             # one odd answer
        for path in _hermes_files():
            split = set()                                # sessions whose totals are known per model
            for rows in self._ask(path, self._HERMES):
                seen = set()
                for key, at, given, written, cached, out, model, session in rows:
                    if session not in split and _count(at):
                        seen.add(session)
                        self._add(db, 'hermes', (f'hermes:{key}', at, _count(given) + _count(written), _count(cached), _count(out),
                                                 _model(model), _count(written)), _hash(str(path)), since)
                split |= seen

    @staticmethod
    def _ask(path, queries):
        """The rows of each query on another program's database. One that its version cannot answer gives none."""
        if not path.is_file():
            return
        try:
            other = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
        except sqlite3.Error:
            return
        try:
            for query in queries:
                try:
                    rows = other.execute(query).fetchall()
                except sqlite3.Error as exc:             # no such table, busy or damaged
                    if 'no such' not in str(exc):
                        collectors._dbg(f'{path.stem} tokens failed: {type(exc).__name__}')
                    rows = []
                yield rows
        finally:
            other.close()

    def _session(self, db, path, size, since):
        """Mistral Vibe keeps one total per session, rewritten as it grows; it counts on the day it began."""
        try:
            d = json.loads(path.read_text(encoding='utf-8'))
            entry = d.get('entry', d)
            s, about = entry['session'], entry.get('metadata')
            use = s['tokenUsage']
            counts = _openai(dict(input_tokens=use.get('inputTokens'), cached_input_tokens=use.get('cachedInputTokens'),
                                  output_tokens=use.get('outputTokens')))
            picked = _model(about.get('active_model') if isinstance(about, dict) else None)
            alias, model = _vibe_model(path)
            if model:
                db.executemany('INSERT OR IGNORE INTO aliases VALUES(?,?)', [(alias or model, model), (model, model)])
            if not model or picked not in (None, alias):
                model = picked                       # the two files are of different moments: the summary counts
            self._add(db, 'mistral', ('mistral:' + str(s['id']), s['createdAt'] / 1000, *counts, model), _hash(str(path)), since)
        except (ValueError, KeyError, TypeError, AttributeError):
            pass                                     # a session without counts
        return size
