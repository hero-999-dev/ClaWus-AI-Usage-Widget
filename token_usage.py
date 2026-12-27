"""How many tokens the AI tools on this computer used per day, counted from their own local logs.

Claude Code, Codex and Mistral Vibe write the counts of every answer into their logs. Those logs can
take gigabytes, so each file is read once and later only from where the last reading stopped. The
counts stay when a tool deletes its old logs. Antigravity and Cursor keep no counts themselves, and
Pixel AI Orchestra runs Claude Code and Codex without a session log: those counts come from Orchestra's
records of the calls it made. Orchestra in turn gets the totals of every service (share). What is
kept (clawus-tokens.db beside the program): a hash per answer, its time and three numbers. No text, no
project names, no paths. Nothing is estimated: a tool without counts in its logs is left out. A damaged
file is not thrown away, it may hold counts whose logs are gone: the newest one stays as
clawus-tokens-damaged-<date>.db.

The counting runs in a process of its own ("--count-tokens"): inside ClaWus it made every click wait.
"""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date, timedelta, timezone
from pathlib import Path

import collectors
import office_bridge

SERVICES = ('claude', 'codex', 'mistral', 'antigravity', 'cursor')
# Orchestra's name for a service: ours. Mistral is not read there: Vibe logs Orchestra's calls like any other,
# so they would count twice. The others leave no log of them.
ORCHESTRA = {'google': 'antigravity', 'cursor': 'cursor', 'claude': 'claude', 'codex': 'codex'}
SHARE_DAYS = 370                    # days that Orchestra gets one by one; the older ones as one sum
COUNT_EVERY = 600                   # seconds between counts for Orchestra
SINCE = 1_672_531_200               # 2023: none of the tools is older, an earlier time is a wrong clock
_FORMAT = 1                         # 0 kept only the last 32 days
_COMMIT_EVERY = 1.0
_CHUNK = 4_000_000


def db_path():
    return Path(collectors._app_dir()) / 'clawus-tokens.db'


def _hash(text):
    return int.from_bytes(hashlib.blake2b(text.encode('utf-8', 'replace'), digest_size=8).digest(), 'big', signed=True)


def _epoch(at):
    """Seconds since 1970. collectors._parse_ts gives UTC without saying so."""
    return at.replace(tzinfo=timezone.utc).timestamp() if hasattr(at, 'timestamp') else at


def _count(value):
    return max(0, int(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _claude(d, _file):
    msg = d.get('message')
    use = msg.get('usage') if isinstance(msg, dict) else None
    if d.get('type') != 'assistant' or not isinstance(use, dict) or not msg.get('id'):
        return None
    # input that is written to the cache is still input; only what is read back from it is apart
    return ('claude:' + str(msg['id']), collectors._parse_ts(d.get('timestamp')),
            _count(use.get('input_tokens')) + _count(use.get('cache_creation_input_tokens')),
            _count(use.get('cache_read_input_tokens')), _count(use.get('output_tokens')))


def _openai(use):
    """OpenAI's and Mistral's input counts include the part that came from the cache."""
    cached = _count(use.get('cached_input_tokens'))
    return max(0, _count(use.get('input_tokens')) - cached), cached, _count(use.get('output_tokens'))


def _codex(d, file):
    pl = d.get('payload')
    if not isinstance(pl, dict):
        return None
    ts = collectors._parse_ts(d.get('timestamp'))
    if d.get('type') == 'token_usage_record':
        if isinstance(pl.get('usage'), dict) and pl.get('response_id'):
            file['records'] = True
            return ('codex:' + str(pl['response_id']), ts, *_openai(pl['usage']))
    elif pl.get('type') == 'token_count' and not file['records']:      # Codex versions without the records
        info = pl.get('info')
        last, total = (info.get(k) for k in ('last_token_usage', 'total_token_usage')) if isinstance(info, dict) else (0, 0)
        if isinstance(last, dict) and isinstance(total, dict):         # the same total again is a repeat
            return (f"codex:{file['id']}:{total.get('total_tokens')}", ts, *_openai(last))
    return None


LOGS = {'claude': (b'"usage"', _claude), 'codex': (b'"token_', _codex)}


def _bases():
    home = collectors.HOME
    return {'claude': Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude') / 'projects',
            'codex': Path(os.environ.get('CODEX_HOME') or home / '.codex') / 'sessions',
            'mistral': home / '.vibe' / 'logs'}


def _ledgers():
    """Where Pixel AI Orchestra keeps its calls, under its name of today and the one before."""
    base = Path(os.environ.get('APPDATA') or collectors.HOME / 'AppData' / 'Roaming')
    return [base / name / 'pixel-office' / 'office.sqlite' for name in ('Pixel AI Orchestra', 'Test Orchestra')]


def _files(since):
    """(service, path, size, changed) of every log touched since then, the newest first."""
    found = []
    for service, base in _bases().items():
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

    def __init__(self, path=None):
        self.path = path
        self.days = {}              # {'2026-12-25': {'claude': (input, cache, output)}}
        self.hours = {}             # the same for today, {'2026-12-25T14:00:00': ...}
        self.version = 0            # goes up with every new `days` or `hours`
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
            self.progress = 0
            proc = subprocess.Popen(command(path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                                    | getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0))
            while True:
                try:
                    code = proc.wait(.5)
                except subprocess.TimeoutExpired:
                    self._look(path)
                    continue
                break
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

    def _look(self, path):
        if not path.is_file():
            return
        try:
            db = sqlite3.connect(path, timeout=.2)
            try:
                found = db.execute('SELECT * FROM result').fetchone()      # an older file has no hours
            finally:
                db.close()
            if found:
                self.progress = found[1]
                days, hours = ({at: {k: tuple(v) for k, v in rows.items()} for at, rows in json.loads(text or '{}').items()}
                               for text in (*found[2:4], '')[:2])
                if (days, hours) != (self.days, self.hours):
                    self.days, self.hours = days, hours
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
        if handle:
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
        self.days, self.hours = {}, {}
        self.progress = 0

    def read(self):
        since = SINCE
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.executescript(
                'CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY, read INTEGER, changed INTEGER, records INTEGER);'
                'CREATE TABLE IF NOT EXISTS answers(id INTEGER PRIMARY KEY, at INTEGER, service TEXT, input INTEGER,'
                ' cache INTEGER, output INTEGER, file INTEGER);'
                'CREATE TABLE IF NOT EXISTS result(id INTEGER PRIMARY KEY, progress REAL, days TEXT, hours TEXT);')
            if db.execute('PRAGMA user_version').fetchone()[0] != _FORMAT:
                db.execute('DELETE FROM files')          # read every log once more for its older answers
                db.execute(f'PRAGMA user_version={_FORMAT}')
            if 'tail' not in [c[1] for c in db.execute('PRAGMA table_info(files)')]:
                db.execute('ALTER TABLE files ADD COLUMN tail INTEGER')
            if 'hours' not in [c[1] for c in db.execute('PRAGMA table_info(result)')]:
                db.execute('ALTER TABLE result ADD COLUMN hours TEXT')
            known = {row[0]: row[1:] for row in db.execute('SELECT * FROM files')}
            self._orchestra(db, since)
            if db.execute('SELECT 1 FROM answers LIMIT 1').fetchone():
                self._publish(db)
            todo = []
            for service, path, size, changed in _files(since):
                old = known.get(_hash(str(path)))
                if not old or old[1] != changed or service != 'mistral' and size != old[0]:
                    todo.append((service, path, size, changed, old))
            total = sum(max(1, size - (old[0] if old and size >= old[0] else 0)) for _s, _p, size, _c, old in todo) or 1
            done, shown = 0, time.monotonic()
            for service, path, size, changed, old in todo:
                start = old[0] if old and size >= old[0] else 0
                if start and service != 'mistral' and old[3] is not None and old[3] != self._tail(path, start):
                    start = 0                        # another log under the same name
                state = dict(id=_hash(str(path)), path=None if service == 'mistral' else path, records=bool(old and old[2] and start))
                try:
                    if service == 'mistral':
                        end = self._session(db, path, size, since)
                    else:
                        for end in self._lines(db, service, path, start, state, since):
                            self.progress = min(1, (done + end - start) / total)
                            if time.monotonic() - shown > _COMMIT_EVERY:
                                self._save(db, state, end, 0)
                                self._publish(db)
                                shown = time.monotonic()
                except OSError:
                    end = start                      # gone or locked meanwhile: next time
                    changed = 0
                self._save(db, state, end, changed)
                done += max(1, size - start)
                self.progress = min(1, done / total)
            self._publish(db)
        finally:
            db.close()

    @staticmethod
    def _tail(path, end):
        """A fingerprint of the last part that was read, to tell a longer log from another one."""
        try:
            with open(path, 'rb') as f:
                f.seek(max(0, end - 300))
                return int.from_bytes(hashlib.blake2b(f.read(min(end, 300)), digest_size=8).digest(), 'big', signed=True)
        except OSError:
            return None

    def _save(self, db, state, end, changed):
        changed = changed or int(time.time() * 1e9)
        db.execute('INSERT OR REPLACE INTO files(id, read, changed, records, tail) VALUES(?,?,?,?,?)', (
            state['id'], end, changed, state['records'], self._tail(state['path'], end) if state['path'] else None))

    def _publish(self, db):
        def sums(name, where=''):
            found = {}
            for at, service, *counts in db.execute(
                    f"SELECT strftime('{name}', at, 'unixepoch', 'localtime'), service, sum(input), sum(cache), sum(output)"
                    f' FROM answers {where} GROUP BY 1, 2'):
                found.setdefault(at, {})[service] = tuple(counts)
            return found
        self.days = sums('%Y-%m-%d')
        self.hours = sums('%Y-%m-%dT%H:00:00', "WHERE date(at, 'unixepoch', 'localtime') = date('now', 'localtime')")
        db.execute('INSERT OR REPLACE INTO result(id, progress, days, hours) VALUES(1,?,?,?)',
                   (self.progress, json.dumps(self.days), json.dumps(self.hours)))
        db.commit()

    @staticmethod
    def _add(db, service, answer, file, since):
        key, at, *counts = answer
        if at is None or not any(counts):
            return
        at = _epoch(at)
        if at < since:
            return
        # an answer is logged several times while it grows, and again in a resumed session: it counts once
        db.execute('INSERT INTO answers VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET at=min(at,excluded.at),'
                   ' input=max(input,excluded.input), cache=max(cache,excluded.cache), output=max(output,excluded.output)',
                   (_hash(key), int(at), service, *counts, file))

    def _lines(self, db, service, path, start, state, since):
        """Count the lines after `start`; yields how far it is. An unfinished last line waits."""
        needle, parse = LOGS[service]
        off = start
        rest, size = b'', _CHUNK
        with open(path, 'rb') as f:
            f.seek(start)
            while True:
                more = f.read(size)
                data = rest + more
                end = data.rfind(b'\n') + 1
                if not end:
                    if not more:
                        break
                    rest, size = data, size * 2      # a line longer than this: read on
                    continue
                at = data.find(needle, 0, end)
                while at >= 0:                       # only the lines with counts are looked at
                    stop = data.index(b'\n', at)
                    self._line(db, service, parse, data[data.rfind(b'\n', 0, at) + 1:stop], state, since)
                    at = data.find(needle, stop, end)
                off += end
                rest, size = data[end:], _CHUNK
                if not more:
                    break
                yield off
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
        if answer and state['records'] and not before and answer[1] is not None:
            # Records from here on. Only the event of this same answer goes; earlier answers have no record.
            db.execute('DELETE FROM answers WHERE file=? AND service=? AND input=? AND cache=? AND output=?'
                       ' AND abs(at-?)<=60', (state['id'], service, *answer[2:], int(_epoch(answer[1]))))
        if answer:
            self._add(db, service, answer, state['id'], since)

    def _orchestra(self, db, since):
        """The finished calls whose numbers the service itself reported; Orchestra's estimates are left out."""
        for path in _ledgers():
            if not path.is_file():
                continue
            try:
                ledger = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
                try:
                    calls = ledger.execute(
                        "SELECT id, pool, at, json_extract(data, '$.meter.in'), json_extract(data, '$.meter.cached'),"
                        " json_extract(data, '$.meter.out') FROM attempts WHERE mode='live' AND ended IS NOT NULL"
                        " AND json_extract(data, '$.meter.source')='reported'").fetchall()
                finally:
                    ledger.close()
            except sqlite3.Error as exc:             # busy, or another version's: the logs still count
                collectors._dbg(f'orchestra tokens failed: {type(exc).__name__}')
                continue
            for key, pool, at, given, cached, out in calls:
                if pool in ORCHESTRA and _count(at):
                    counts = _openai(dict(input_tokens=given, cached_input_tokens=cached, output_tokens=out))
                    self._add(db, ORCHESTRA[pool], (f'orchestra:{key}', at / 1000, *counts), _hash(str(path)), since)

    def _session(self, db, path, size, since):
        """Mistral Vibe keeps one total per session, rewritten as it grows; it counts on the day it began."""
        try:
            d = json.loads(path.read_text(encoding='utf-8'))
            s = d.get('entry', d)['session']
            use = s['tokenUsage']
            counts = _openai(dict(input_tokens=use.get('inputTokens'), cached_input_tokens=use.get('cachedInputTokens'),
                                  output_tokens=use.get('outputTokens')))
            self._add(db, 'mistral', ('mistral:' + str(s['id']), s['createdAt'] / 1000, *counts), _hash(str(path)), since)
        except (ValueError, KeyError, TypeError, AttributeError):
            pass                                     # a session without counts
        return size
