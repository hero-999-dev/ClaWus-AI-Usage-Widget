# -*- coding: utf-8 -*-
"""ClaWus usage collectors.

Asks each service for the limits of the signed-in account; Codex and Antigravity are asked through their own
programs, and the rate limits that Codex writes into its session files are its fallback. Nothing is estimated from conversations. All timestamps are naive UTC datetimes.
"""

import hashlib
import json
import office_bridge
import plan_answers
from cursor_plan import parse_cursor_plan
import os
import sqlite3
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _app_dir():
    return (Path(sys.executable).parent
            if getattr(sys, 'frozen', False) else Path(__file__).parent)


def _snapshot_path(key='claude'):
    """Last good Claude usage snapshot (percentages and resets, no token)."""
    return _app_dir() / f'clawus-{key}-snapshot.json'


def drop_snapshot(key='claude'):
    try:
        _snapshot_path(key).unlink(missing_ok=True)
    except OSError:
        pass


VERSION = '3.6.2'


LOG_MAX = 256 * 1024                # bytes


def shorten(f, limit, more=0):
    """Cut a log, open as a+b, to the newest half of `limit` when `more` bytes would not fit any more."""
    size = f.seek(0, 2)
    if size + more > limit:
        f.seek(max(0, size - limit // 2))
        tail = f.read()
        f.truncate(0)
        f.write(tail[tail.find(b'\n') + 1:])


def _hold(f):
    """Keep other writers of the log `f` waiting until it is closed; the counting process writes to it too.
    False when another one holds it for longer than about a second."""
    if os.name != 'nt':
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX)
        return True
    import msvcrt
    for _ in range(100):            # a busy computer: written without the lock, a line can be cut away
        f.seek(1 << 30)             # a byte far behind the end: the text itself stays readable
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            time.sleep(.01)
    return False


def _dbg(msg):
    line = (datetime.now(timezone.utc).isoformat() + ' ' + msg + os.linesep).encode('utf-8', 'replace')
    try:
        with open(_app_dir() / 'clawus-debug.log', 'a+b') as f:
            if _hold(f):
                try:
                    shorten(f, LOG_MAX, len(line))
                except OSError:         # another program has the log mapped: longer, but with this line
                    pass
            f.write(line)
    except Exception:
        pass


def _ssl_ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


_SSL = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _urlopen(req, timeout=15):
    global _SSL
    if req.type != 'https':
        raise ValueError('Provider requests require HTTPS')
    if _SSL is None:
        _SSL = _ssl_ctx()
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=_SSL))
    return opener.open(req, timeout=timeout)


def _response(req, timeout=15):
    # urllib.HTTPError owns a response stream even when the caller uses a with block.
    try:
        return _urlopen(req, timeout)
    except urllib.error.HTTPError as error:
        error.close()
        raise

HOME = Path.home()
CLAUDE_JSON = HOME / '.claude.json'

# These programs keep everything in one folder, and each has a variable that moves it: (variable, usual folder,
# file with the sign-in). A folder chosen in ClaWus is set as that variable for ClaWus itself, so its readers, the token
# counter and the programs it starts all follow. Nothing changes outside ClaWus. OpenCode's variable belongs to many
# programs: it is only handed to OpenCode's sign-in and to the token counter (account_environment, own_folder).
FOLDERS = {'claude': ('CLAUDE_CONFIG_DIR', '.claude', '.credentials.json'), 'codex': ('CODEX_HOME', '.codex', 'auth.json'),
           'copilot': ('COPILOT_HOME', '.copilot', 'config.json'), 'grok': ('GROK_HOME', '.grok', 'auth.json'),
           'opencode': ('XDG_DATA_HOME', '.local/share', 'opencode/auth.json'),
           'hermes': ('HERMES_HOME', 'AppData/Local/hermes' if os.name == 'nt' else '.hermes', 'auth.json')}
_chosen = {}                 # service -> (the folder chosen here, what the variable was before)


# More accounts of one service: 'claude-2' -> its folder. The folder is handed over with each call and never set as a
# variable, so that the accounts cannot mix. Cursor and Mistral have no folder to choose (''): another account of Cursor
# has a browser sign-in of its own in ClaWus (cursor_login), one of Mistral an API key of its own (api_usage.account_key).
# Antigravity is not among them: agy knows one sign-in only.
SEVERAL = (*FOLDERS, 'cursor', 'mistral', 'glm', 'kimi', 'minimax')
# Read with a key that the user gives to ClaWus, for their first account too: there is no program to ask.
# service -> (what it is called, the page where its keys are made)
KEYED = {'glm': ('GLM (z.ai)', 'https://z.ai/manage-apikey/apikey-list'), 'kimi': ('Kimi Code', 'https://www.kimi.com/code/console'),
         'minimax': ('MiniMax', 'https://platform.minimax.io/user-center/payment/coding-plan')}
ACCOUNTS = {}
MAX_ACCOUNTS = 5             # of one service, the first one included
_account_caches = {}


def base(key):
    """The service of an account: 'claude' for 'claude-2'. Every other key is its own."""
    name, _, number = key.partition('-')
    return name if name in SEVERAL and number.isdigit() else key


def needs_key(key):
    """True when this account is read with a key of its own in ClaWus (api_usage.account_key)."""
    return base(key) in KEYED or base(key) == 'mistral' and key != 'mistral'


def _account_cache(key):
    if key == base(key):
        return {'claude': _remote_cache, 'codex': _codex_cache, 'cursor': _cursor_cache,
                'mistral': _mistral_cache, 'copilot': _copilot_cache, 'opencode': _opencode_cache,
                'hermes': _hermes_cache, 'grok': _grok_cache, **_keyed_caches}[key]
    return _account_caches.setdefault(key, {'at': 0.0, 'data': None, 'retry': 0.0, 'loaded': False})


def account_environment(key):
    """The environment for a program that works for this account; None: the one of ClaWus."""
    folder = ACCOUNTS.get(key) or key == 'opencode' and own_folder(key)
    if not folder:
        return None
    env = {**os.environ, FOLDERS[base(key)][0]: folder}
    if base(key) == 'opencode':          # where its background service is noted: that of another account keeps its sign-in
        env['XDG_STATE_HOME'] = folder
        env.pop('OPENCODE_DB', None)
    if base(key) == 'copilot':           # these would win over the sign-in of its folder
        for name in ('COPILOT_GITHUB_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN'):
            env.pop(name, None)
    if base(key) == 'grok':              # so would these
        for name in ('GROK_AUTH', 'GROK_AUTH_PATH', 'XAI_API_KEY'):
            env.pop(name, None)
    return env


def _which(key):
    """The argument for a reader: none for the first account."""
    return () if key == base(key) else (key,)


def folder_taken(key, folder):
    """True when another account of the same service already reads this folder ('' is the usual one)."""
    def plain(path):
        return os.path.normcase(os.path.realpath(path))
    mine = plain(folder or usual_folder(base(key)))
    return any(plain(login_folder(k)) == mine for k in (base(key), *list(ACCOUNTS)) if k != key and base(k) == base(key))


def drop_account(key):
    """Forget one of the additional accounts. Its folder and its sign-in stay as they are."""
    ACCOUNTS.pop(key, None)
    _account_caches.pop(key, None)
    drop_snapshot(key)


def own_folder(name):
    """The folder chosen in ClaWus for the first account, '' without one."""
    return (_chosen.get(name) or ('',))[0]


def usual_folder(name):
    if name == 'hermes':
        local = Path(os.environ.get('LOCALAPPDATA') or HOME / 'AppData' / 'Local')
        here, older = local / ('hermes' + os.environ.get('HERMES_DATA_DIR_SUFFIX', '')), HOME / '.hermes'
        return here if os.name == 'nt' and (here.is_dir() or not older.is_dir()) else older
    return HOME / FOLDERS[name][1]


def new_folder(key):
    """Where a new account keeps its sign-in unless the user chooses: ~/.claude-2, beside the usual ~/.claude."""
    number = key[len(base(key)):]
    return str(HOME / ('.opencode' + number) if base(key) == 'opencode' else str(usual_folder(base(key))) + number)


def login_folder(name):
    if name in ACCOUNTS:
        return Path(ACCOUNTS[name])
    return Path(own_folder(name) or os.environ.get(FOLDERS[name][0]) or usual_folder(name))


def use_folder(name, folder):
    """Read this service from `folder`; '' goes back to the usual one. True when that changed something."""
    if name != base(name):
        changed, ACCOUNTS[name] = ACCOUNTS.get(name) != folder, folder
        return changed
    variable = FOLDERS[name][0]
    now, before = _chosen.get(name) or ('', os.environ.get(variable))
    if folder == now:
        return False
    if name == 'opencode':
        _chosen.pop(name, None)
        if folder:
            _chosen[name] = folder, before
    elif folder:
        _chosen[name] = folder, before
        os.environ[variable] = folder
    else:
        del _chosen[name]
        os.environ.pop(variable, None)
        if before is not None:
            os.environ[variable] = before
    return True


def own_environment():
    """The environment without the folders chosen here, for a ClaWus that starts afresh."""
    env = dict(os.environ)
    for name, (_folder, before) in _chosen.items():
        if name == 'opencode':           # never set
            continue
        env.pop(FOLDERS[name][0], None)
        if before is not None:
            env[FOLDERS[name][0]] = before
    return env


def has_login(name, folder):
    try:
        if base(name) == 'copilot':      # it writes the file before anybody has signed in
            return bool(_copilot_user(folder))
        if base(name) == 'grok':         # signing out can leave an empty one
            return bool(_grok_user(folder))
        if base(name) in _PLAN_LOGINS:   # it holds the sign-ins of many providers
            return bool(_PLAN_LOGINS[base(name)](folder))
        return (Path(folder) / FOLDERS[base(name)][2]).is_file()
    except (OSError, ValueError, AttributeError, sqlite3.Error):
        return False


def picked_folder(name, folder):
    """The folder meant by a choice: the user's folder above it, `C:\\Users\\x` for `C:\\Users\\x\\.claude`, counts too.
    So does OpenCode's own folder, which lies in the one that its variable names."""
    folder = Path(folder)
    others = [folder / FOLDERS[base(name)][1], *([folder.parent] if base(name) == 'opencode' and folder.name == 'opencode' else [])]
    return str(folder if has_login(name, folder) else next((f for f in others if has_login(name, f)), folder))

def claude_plan_info(key='claude', plan='Pro'):
    """The plan's name from Claude Code's local config, ~/.claude.json; `plan` when that cannot be read."""
    try:
        moved = ACCOUNTS.get(key) or os.environ.get('CLAUDE_CONFIG_DIR')
        file = Path(moved) / '.claude.json' if moved else CLAUDE_JSON
        if key in ACCOUNTS and not file.is_file() and Path(moved) == HOME / '.claude':
            file = CLAUDE_JSON
        d = json.loads(file.read_text(encoding='utf-8'))
        oa = d.get('oauthAccount') or {}
        tier = oa.get('organizationRateLimitTier') or 'default_claude_ai'
        if 'max_20x' in tier:
            plan = 'Max 20x'
        elif 'max_5x' in tier:
            plan = 'Max 5x'
        else:
            org = (oa.get('organizationType') or '').replace('claude_', '')
            plan = {'pro': 'Pro', 'max_5x': 'Max 5x',
                    'max_20x': 'Max 20x'}.get(org, 'Pro')
    except Exception:
        pass
    return plan

# ── incremental file reading ─────────────────────────────────────────────────
# Transcripts are append-only and can be hundreds of MB, so each file is read
# once and afterwards only its new bytes, line by line, never as a whole.
# (kind, path) -> dict(off=bytes consumed, ev=[events])
_INC = {}
# Files untouched for this long hold nothing the 5h/week/month windows need.
MAX_FILE_AGE_DAYS = 40


def _parse_ts(s):
    """Parse an ISO-8601 timestamp into a naive UTC datetime."""
    if not s:
        return None
    try:
        if s.endswith('Z'):
            s = s[:-1] + '+00:00'
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _scan(kind, path, needle, on_record):
    """Read the lines appended to `path` since the last call and return the
    file's accumulated events. Only lines containing `needle` (bytes) are
    JSON-decoded; on_record(dict, state) returns an event or None. A file
    that shrank (rotated / rewritten) is read again from the start; a line
    still being written (no newline yet) is left for the next call."""
    key = (kind, str(path))
    try:
        size = os.stat(path).st_size
    except OSError:
        _INC.pop(key, None)
        return []
    s = _INC.get(key)
    if s is None or size < s['off']:
        s = _INC[key] = dict(off=0, ev=[])
    if size == s['off']:
        return s['ev']
    off = s['off']
    try:
        with open(path, 'rb') as f:
            f.seek(off)
            for line in f:
                if not line.endswith(b'\n'):
                    break
                off += len(line)
                if needle not in line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if not isinstance(d, dict):
                    continue
                e = on_record(d, s)
                if e is not None:
                    s['ev'].append(e)
    except OSError:
        pass
    s['off'] = off
    return s['ev']


def _recent_jsonl(base, kind):
    """*.jsonl under base modified within MAX_FILE_AGE_DAYS; drops the
    cached state of files that are gone or too old."""
    cutoff = datetime.now().timestamp() - MAX_FILE_AGE_DAYS * 86400
    keep = []
    for p in base.rglob('*.jsonl'):
        try:
            if os.stat(p).st_mtime >= cutoff:
                keep.append(p)
        except OSError:
            pass
    live = {str(p) for p in keep}
    for k in [k for k in _INC if k[0] == kind and k[1] not in live]:
        del _INC[k]
    return keep


# ── Claude: live server usage (OAuth) ─────────────────────────────────────────
CLAUDE_USAGE_URL = 'https://api.anthropic.com/api/oauth/usage'
_remote_cache = {'at': 0.0, 'data': None, 'retry': 0.0,   # throttle remote fetches
                 'loaded': False}                        # snapshot file read yet?


_CURRENCY = {'USD': '$', 'EUR': '€', 'GBP': '£'}


def _claude_credit(data):
    """Usage credits the user has added, as '+€12.50', or None when there are none.
    Amounts come in minor units (cents) with their own exponent."""
    sp = data.get('spend') or {}
    bal = sp.get('balance')
    if isinstance(bal, dict) and bal.get('amount_minor') is not None:
        amt = bal['amount_minor'] / 10 ** int(bal.get('exponent', 2))
        cur = bal.get('currency')
    else:
        eu = data.get('extra_usage') or {}
        if not (eu.get('is_enabled') and eu.get('monthly_limit') is not None):
            return None
        amt = ((eu['monthly_limit'] - (eu.get('used_credits') or 0))
               / 10 ** int(eu.get('decimal_places', 2)))
        cur = eu.get('currency')
    if not 0 < amt < float('inf'):
        return None
    sym = _CURRENCY.get(cur or 'USD', f'{cur} ')
    return f'+{sym}{amt:.2f}'


def _why(exc):
    """An error's HTTP code or the kind of its cause, for the log. Never its text."""
    reason = getattr(exc, 'reason', None)
    return getattr(exc, 'code', None) or (type(reason).__name__ if reason else '-')


def _unknown(cache, name, why, now, wait=300):
    """Leave the service alone for `wait` seconds, and log the reason once: `why` has field names and types only."""
    cache['retry'] = now + wait
    if cache.get('why') != why:
        cache['why'] = why
        _dbg(f'{name}: {why}')


def _claude_pct(node, field):
    """(percent, None), (None, None) when the service says there is no such limit, or (None, what is unreadable)."""
    if not isinstance(node, dict):
        return None, node if node is None else type(node).__name__
    if field not in node:
        return None, field + ' missing'
    value = node[field]
    pct = office_bridge.number(value) if isinstance(value, (int, float)) else None
    if value is None or pct is not None and pct >= 0:
        return pct, None
    return None, f'{field} {type(value).__name__}'


def _claude_family(name):
    return next((f for f in ('fable', 'opus', 'sonnet', 'haiku') if f in name), name)


def _claude_models(limits, held, now, why):
    """(the weekly limits of single models, one row each; whether the answer says anything about them). What
    cannot be read goes to `why` and keeps its row of `held`; a row without a model name comes last."""
    def names(row):
        return {row['name'], row['scope']}      # older snapshot files know only the family

    rows, gone, faults, vague = [], set(), len(why), not isinstance(limits, list)
    if vague:
        why.append('limits ' + type(limits).__name__)
        limits = []
    for lim in limits:
        if not isinstance(lim, dict) or not isinstance(lim.get('kind'), str):
            vague = True
            why.append('limits item without a kind')
            continue
        if lim['kind'] != 'weekly_scoped':
            continue
        name = lim
        for field in ('scope', 'model', 'display_name'):
            name = name.get(field) if isinstance(name, dict) else None
        if not isinstance(name, str) or not name:
            name, vague = 'Model', True
            why.append('limits item without a model name')
        row = dict(reset=lim.get('resets_at'), pool=None, period='week', label=name[:7], name=name.lower(),
                   scope=_claude_family(name.lower()), observed=now)
        pct, bad = _claude_pct(lim, 'percent')
        if bad:
            why.append('limits ' + bad)
            row = next((r for known in (row['name'], row['scope']) for r in held if r['name'] == known), None)
            if row:
                rows.append(row)
        elif pct is None:
            gone |= names(row)
        else:
            rows.append(dict(row, pct=pct))
    known = len(why) == faults or bool(gone) or any(r['observed'] == now for r in rows)
    if vague:
        rows += [r for r in held if r['name'] not in gone.union(*map(names, rows))]
    single = {}
    for r in rows:                              # one row per name: the newest, then the fullest
        if r['name'] not in single or (r['observed'], r['pct']) > (single[r['name']]['observed'], single[r['name']]['pct']):
            single[r['name']] = r
    return sorted(single.values(), key=lambda r: r['name'] == 'model'), known


def _claude_held(cache):
    """(the five-hour and weekly windows, the model rows) of the last answer, each with the time it was read."""
    data, ok = cache['data'] or {}, cache.get('ok') or cache['at']
    plain = {w: {'observed': ok, **data[w]} for w in ('h5', 'week') if w in data}
    month, scoped = data.get('month'), data.get('scoped') or []
    if scoped and all('name' in s for s in scoped):
        return plain, scoped                    # the month row is one of them
    name = month.get('scope') or str(month.get('label')).lower() if month else ''
    first = [{'observed': ok, **month, 'name': name, 'scope': _claude_family(name)}] if month else []
    return plain, first + [{'observed': ok, 'pool': None, 'label': s['scope'].title(), 'name': s['scope'], **s}
                           for s in scoped if s['scope'] not in name]


def _mark(token):
    """Tells one token from another without keeping it."""
    return hashlib.sha256(token.encode()).digest()


def _claude_ended(login, key='claude'):
    """True when Anthropic refused the stored token and Claude Code cannot renew it by itself. A token that only
    ran out is no reason: Claude Code renews it the next time it is used. One that should still be valid counts
    from its second refusal, ten minutes after the first."""
    mark, times = _account_cache(key).get('refused') or (None, 0)
    if mark != _mark(login['accessToken']):
        return False
    now, renew_until = time.time() * 1000, login.get('refreshTokenExpiresAt')
    if not login.get('refreshToken') or renew_until and renew_until <= now:
        return True
    return times > 1 and (login.get('expiresAt') or 0) > now


def claude_remote_usage(max_age=120, key='claude'):
    """Fetch live plan usage from Anthropic's OAuth usage endpoint.

    Uses the token Claude Code stores in ~/.claude/.credentials.json, or in the account's folder.
    Returns {'h5'|'week': dict(pct, reset, pool=None, observed=when it was read, in seconds),
             'month': the model-scoped weekly limit (Fable) with period='week',
             'scoped': the weekly limits of all models, that one included,
             'credit': '+€12.50' when usage credits are available},
    {} when the service says that there are no limits, or None when nothing is known or nobody is signed in.
    Result is cached for max_age seconds. A window that is null in the answer does not exist. One that is
    missing or unreadable keeps its last reading and that reading's time; so does everything after a failure.
    An unreadable credit keeps the last one; a missing one means that there is none.
    """
    import time as _time
    now = _time.time()
    cache = _account_cache(key)
    if not cache.get('loaded'):
        # after a restart, show the last snapshot until the server answers
        cache['loaded'] = True
        try:
            snap = json.loads(_snapshot_path(key).read_text(encoding='utf-8'))
            if cache['data'] is None and isinstance(snap['data'], dict) and snap['data']:
                at = float(snap.get('at', 0))
                _claude_held(dict(data=snap['data'], at=at))     # raises when it is not usable
                cache.update(data=snap['data'], at=at, ok=at)
        except Exception:
            pass
    if now - cache['at'] < max_age and cache['data'] is not None:
        return _last(cache, now, None)
    if now < cache['retry']:          # backing off after a failure or an unknown answer
        return _last(cache, now, None)
    try:
        creds = json.loads((login_folder(key) / '.credentials.json')
                           .read_text(encoding='utf-8'))
        tok = (creds.get('claudeAiOauth') or {}).get('accessToken')
    except FileNotFoundError:
        return None
    except Exception:                         # half-written while Claude Code renews its login
        return _last(cache, now, None)
    if not tok:
        return None
    req = urllib.request.Request(
        CLAUDE_USAGE_URL,
        headers={'Authorization': f'Bearer {tok}',
                 'anthropic-beta': 'oauth-2025-04-20',
                 'User-Agent': 'clawus-widget/2.1'})
    try:
        with _response(req, 15) as r:
            data = json.loads(r.read().decode('utf-8'))
    except Exception as exc:
        _dbg(f"claude_remote failed: {type(exc).__name__} {_why(exc)}")
        # 401/429: asking again every minute only extends the block
        code = getattr(exc, 'code', None)
        cache['retry'] = now + (600 if code in (401, 429) else 120)
        if code == 401:
            mark, (last, times) = _mark(tok), cache.get('refused') or (None, 0)
            cache['refused'] = mark, times + 1 if mark == last else 1
        # keep showing the last good snapshot: its reset times stay right,
        # and the widget rolls a window forward once its reset has passed
        return _last(cache, now, None)
    out, why = {}, []
    if not isinstance(data, dict):
        why.append('answer ' + type(data).__name__)
        data = {}
    held, models = _claude_held(cache)
    known = False
    for w, field in (('h5', 'five_hour'), ('week', 'seven_day')):
        pct, bad = _claude_pct(data[field], 'utilization') if field in data else (None, 'missing')
        known = known or not bad
        if bad:
            why.append(f'{field} {bad}')
            if w in held:
                out[w] = held[w]
        elif pct is not None:
            out[w] = dict(pct=pct, reset=data[field].get('resets_at'), pool=None, observed=now)
    # The plan has no monthly limit; the third row is the weekly limit of one
    # model (Fable today), from the 'limits' list.
    rows, told = _claude_models(data.get('limits'), models, now, why)
    known = known or told
    if rows:
        out['month'] = max((r for r in rows if r['scope'] == 'fable'), key=lambda r: r['observed'], default=rows[0])
        out['scoped'] = rows                    # the widget lifts a fuller one, also one without a name, to the card
    try:
        credit = _claude_credit(data)
    except (AttributeError, TypeError, ValueError, ArithmeticError) as exc:
        credit = (cache['data'] or {}).get('credit')
        why.append('credit ' + type(exc).__name__)
    if credit:
        out['credit'] = credit
    if why:
        _unknown(cache, 'claude answer', ', '.join(dict.fromkeys(why)), now, 120)
    else:
        cache.update(why=None, retry=0.0 if out else now + 120)
    if not known:
        return _last(cache, now, None)
    cache.update(at=now, ok=now, data=out, refused=None)
    try:
        if key != 'claude' and key not in ACCOUNTS:      # removed meanwhile
            return None
        _snapshot_path(key).write_text(json.dumps({'at': now, 'data': out}), encoding='utf-8')
    except Exception:
        pass
    return _last(cache, now, None)


# ── Codex / ChatGPT: server rate-limit snapshots ─────────────────────────────
# The Codex CLI writes the server's rate_limits record into its session
# rollouts. The latest snapshot gives real percent + reset for the 5-hour
# and weekly windows.

def _find_rate_limits(o):
    # some versions nest it one level deeper
    if isinstance(o, dict):
        if isinstance(o.get('rate_limits'), dict):
            return o['rate_limits']
        for v in o.values():
            r = _find_rate_limits(v)
            if r:
                return r
    if isinstance(o, list):
        for v in o:
            r = _find_rate_limits(v)
            if r:
                return r
    return None


def _codex_rl_record(d, s):
    """Keeps only the file's latest snapshot: older ones are never read."""
    pl = d.get('payload')
    rl = pl.get('rate_limits') if isinstance(pl, dict) else None
    rl = rl or _find_rate_limits(d)
    ts = _parse_ts(d.get('timestamp'))
    if (isinstance(rl, dict) and ts is not None and office_bridge.codex_windows(rl)
            and rl.get('limit_id') in (None, '', 'codex')
            and (not s['ev'] or ts >= s['ev'][0][0])):
        s['ev'][:] = [(ts, rl)]
    return None


def codex_rate_limits(key='codex'):
    """Latest server rate-limit snapshot from local Codex sessions.

    Returns {'plan': 'plus', 'fetched': utc_dt,
             'h5': {pct, reset_iso}, 'week': {pct, reset_iso},
             'credits': {unlimited, has, balance}} or None.
    """
    out = []
    sessions, kind = login_folder(key) / 'sessions', 'codex_rl' if key == 'codex' else 'codex_rl ' + key
    if sessions.is_dir():
        def written(p):
            try:
                return os.stat(p).st_mtime
            except OSError:
                return 0.0
        newest = 0.0
        for mtime, p in sorted(((written(p), p) for p in _recent_jsonl(sessions, kind)),
                               key=lambda x: x[0], reverse=True):
            if mtime < newest:       # last written before the snapshot in hand: nothing newer there
                break
            ev = _scan(kind, p, b'rate_limits', _codex_rl_record)
            out.extend(ev)
            for ts, _rl in ev:
                newest = max(newest, ts.replace(tzinfo=timezone.utc).timestamp())
    if not out:
        return None
    out.sort(key=lambda e: e[0])
    ts, rl = out[-1]

    return _codex_reading(ts, rl)


def _codex_reading(ts, rl):
    unread = {}
    res = {'fetched': ts, **office_bridge.codex_windows(rl, unread)}
    if unread:
        res['unread'] = list(unread)
    plan = rl.get('plan_type')
    if plan:
        res['plan'] = {'plus': 'Plus', 'pro': 'Pro', 'prolite': 'Pro',
                       'free': 'Free'}.get(str(plan).lower(), str(plan).title())
        res['tier'] = {'pro': 'Pro 200', 'prolite': 'Pro 100'}.get(str(plan).lower())     # two prices, one name
    cr = rl.get('credits')
    if isinstance(cr, dict):
        res['credits'] = dict(unlimited=bool(cr.get('unlimited')),
                              has=bool(cr.get('has_credits')),
                              balance=str(cr.get('balance') or '0'))
    return res


def program_dirs():
    """Absolute folders of PATH, never a project folder. Windows gives a running program the PATH of
    its start, so the current one is read too: a CLI installed a minute ago counts."""
    names = list(os.get_exec_path())
    if os.name == 'nt':
        import winreg
        for root, sub in ((winreg.HKEY_CURRENT_USER, 'Environment'),
                          (winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment')):
            try:
                with winreg.OpenKey(root, sub) as k:
                    names += os.path.expandvars(str(winreg.QueryValueEx(k, 'Path')[0])).split(os.pathsep)
            except OSError:
                pass
    names = (n.strip().strip('"') for n in names)
    return list(dict.fromkeys(n for n in names if os.path.isabs(n)))


def _codex_binary():
    """The Codex program itself (absolute folders only, never a project folder or a script)."""
    import shutil
    exe = 'codex.exe' if os.name == 'nt' else 'codex'
    names = program_dirs()
    found = shutil.which(exe, path=os.pathsep.join([str(HOME / 'cli' / 'codex' / 'bin')] + names))
    if found:
        return found
    npm = Path(os.environ.get('APPDATA') or HOME) / 'npm' / 'node_modules' / '@openai'
    return next((str(p) for p in npm.glob('codex/node_modules/@openai/*/vendor/*/bin/' + exe)), None)


def _codex_live(key='codex'):
    """Ask the installed Codex for the account's limits (account/rateLimits/read of its app-server).
    No model is called and the login stays with Codex. None when it cannot say."""
    import subprocess
    import threading
    binary = _codex_binary()
    if not binary or key in ACCOUNTS and not login_folder(key).is_dir():
        return None
    try:
        proc = subprocess.Popen([binary, 'app-server'], cwd=str(Path(binary).parent), env=account_environment(key),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError:
        return None
    timer = threading.Timer(20, proc.kill)
    timer.start()

    def send(message):
        proc.stdin.write(json.dumps(message).encode() + b'\n')
        proc.stdin.flush()

    try:
        send({'id': 1, 'method': 'initialize',
              'params': {'clientInfo': {'name': 'clawus', 'version': VERSION}}})
        for line in proc.stdout:
            message = json.loads(line)
            if message.get('id') == 1:
                if 'error' in message:
                    return None
                send({'method': 'initialized'})
                send({'id': 2, 'method': 'account/rateLimits/read'})
            elif message.get('id') == 2:
                return codex_answer(message.get('result'), key)
    except (OSError, ValueError, AttributeError):
        pass
    finally:
        timer.cancel()
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()
    return None


def codex_answer(result, key='codex'):
    """The app-server's answer in the shape of a session file's record."""
    if not isinstance(result, dict):
        return None
    pools = result.get('rateLimitsByLimitId')
    rl = (pools.get('codex') if isinstance(pools, dict) else None) or result.get('rateLimits')
    if not isinstance(rl, dict) or rl.get('limitId') not in (None, '', 'codex'):
        return None
    def window(node):
        return node and {'used_percent': node.get('usedPercent'), 'resets_at': node.get('resetsAt'),
                         'window_minutes': node.get('windowDurationMins')}
    cr = rl.get('credits')
    old = {'primary': window(rl.get('primary')), 'secondary': window(rl.get('secondary')),
           'plan_type': rl.get('planType'),
           'credits': cr and {'unlimited': cr.get('unlimited'), 'has_credits': cr.get('hasCredits'),
                              'balance': cr.get('balance')}}
    unread = {}
    known = office_bridge.codex_windows(old, unread)
    if unread:
        _unknown(_account_cache(key), 'codex answer', ', '.join(unread.values()), time.time())
    if not known:
        return None
    return dict(_codex_reading(datetime.now(timezone.utc).replace(tzinfo=None), old), source='service')


_codex_cache = {'at': 0.0, 'data': None, 'retry': 0.0}


def _codex_kept(new, held):
    """`new`, plus the windows of `held` that `new` has but that could not be read, each with the time it was read."""
    kept = {w: {'observed': held['fetched'], **held[w]} for w in new.get('unread') or ()
            if held and w in held and w not in new}
    return {**new, **kept} if kept else new


def codex_usage(key='codex'):
    """Live limits from Codex itself, at most every five minutes. The session files, which only
    change while Codex is used on this computer, are the fallback. A window that is null or missing in the
    answer does not exist; one that is there but unreadable keeps its last live reading."""
    now = time.time()
    cache, more = _account_cache(key), () if key == 'codex' else (key,)
    held = cache['data']
    if held and now - cache['at'] < 300:
        return held
    if now >= cache['retry']:
        live = _codex_live(*more)
        if live:
            cache.update(at=now, data=_codex_kept(live, held), retry=0.0)
            if not live.get('unread'):
                cache['why'] = None
            return cache['data']
        cache['retry'] = now + 300
    known = [r for r in (held, codex_rate_limits(*more)) if r]
    return _codex_kept(max(known, key=lambda r: r['fetched']), held) if known else None


# ── Cursor: live usage (dashboard API) ───────────────────────────────────────
_cursor_cache = {'at': 0.0, 'data': None}


def _cursor_own(key='cursor'):
    """The token of ClaWus's own sign-in, or None. The Orchestra copy of this file comes without that module."""
    try:
        import cursor_login
    except ImportError:
        return None
    return cursor_login.token(key)


def _cursor_token(key='cursor'):
    """Use the signed-in Cursor CLI's own login. No browser cookies or token refresh here.

    A CLI login takes precedence, even if it is temporarily unreadable. Mixing
    the IDE's billing with a different CLI user's generation would be misleading.
    Another account has only its own sign-in in ClaWus.
    """
    own = _cursor_own(*_which(key))      # the user signed in here on purpose
    if own or key != 'cursor':
        return own, None
    base = os.environ.get('APPDATA')
    if not base or not Path(base).is_absolute():
        return None, None
    login = Path(base) / 'Cursor' / 'auth.json'
    if login.is_symlink() or login.exists():
        try:
            if not login.is_file() or login.is_symlink() or login.stat().st_size > 256000:
                return None, None
            value = json.loads(login.read_text(encoding='utf-8-sig'))
            if isinstance(value, dict) and value.get('storedIn') == 'os-secret-store':
                return None, 'managed_login'
            token = value.get('accessToken') if isinstance(value, dict) else None
            if (isinstance(token, str) and 16 <= len(token) <= 16384
                    and token.isascii() and all(32 < ord(c) < 127 for c in token)
                    and not token.startswith('cursor-safe-storage:')):
                return token, None
        except (ValueError, OSError, RecursionError):
            pass
        return None, None
    return _cursor_editor_token()


def _cursor_editor_token():
    """Legacy Cursor editor session, for machines without a CLI login."""
    try:
        import sqlite3
        p = (Path(os.environ.get('APPDATA', '')) / 'Cursor' / 'User'
             / 'globalStorage' / 'state.vscdb')
        if not p.is_file():
            return None, None
        from contextlib import closing
        import re
        with closing(sqlite3.connect(p.as_uri() + '?mode=ro', uri=True, timeout=1)) as con:
            pairs = dict(con.execute("SELECT key,value FROM ItemTable WHERE key IN "
                                     "('cursorAuth/accessToken','cursorAuth/stripeMembershipType')"))
        tok = pairs.get('cursorAuth/accessToken')
        plan = pairs.get('cursorAuth/stripeMembershipType')
        if isinstance(tok, bytes):
            tok = tok.decode('ascii')
        if isinstance(tok, str) and tok.startswith('cursor-safe-storage:'):
            # Cursor from December 2026 locks its login with the OS. Signed in, but the
            # login is Cursor's own: it is not unlocked here.
            return None, 'managed_login'
        if (not isinstance(tok, str) or len(tok) > 16384 or
                not re.fullmatch(r'eyJ[\w-]+\.[\w-]+\.[\w-]+', tok, flags=re.ASCII)):
            return None, None
        return tok, plan if plan in ('free','pro','pro_plus','ultra','business') else None
    except Exception:
        return None, None


def cursor_usage(max_age=60, key='cursor'):
    """Fetch plan usage for the same login the local agent uses, without generating a turn."""
    import time as _time
    import hashlib
    now, cache = _time.time(), _account_cache(key)
    tok, plan = _cursor_token(*_which(key))
    if not tok and plan == 'managed_login':
        # Newer Windows launchers manage their own sign-in. Leave protected
        # storage to Cursor. Never try the IDE, cookies or cached credentials.
        cache.update(at=0.0, data=None, session=None)
        return {'managed_login': True}
    if not tok:
        cache.update(at=0.0, data=None, session=None)
        return {'signed_out': True}
    # In-memory key only. Never return the key, credential or account identity.
    session = hashlib.sha256(tok.encode('ascii')).digest()
    if cache.get('session') != session:
        cache.update(at=0.0, data=None, session=session, retry=0.0, why=None)
    if 0 <= now - cache['at'] < max_age and cache['data'] is not None:
        return cache['data']

    def held():
        cached = cache['data']
        if cached and 'month' in cached and 0 <= now - cache['at'] < 600:
            return {**cached, 'stale': True}
        return None
    if now < cache.get('retry', 0):   # its last answer was not understood
        return held()
    req = urllib.request.Request(
        'https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage',
        data=b'{}', method='POST',
        headers={'Authorization': f'Bearer {tok}',
                 'Content-Type': 'application/json',
                 'Connect-Protocol-Version': '1',
                 'User-Agent': 'clawus-widget/' + VERSION})
    try:
        with _response(req, 15) as r:
            response = r.read(1_048_577)
            if len(response) > 1_048_576:
                raise ValueError('Unexpected usage response size')
            # Keep JSON decimal literals exact until parse_cursor_plan validates
            # them. A tiny invalid percentage must not underflow into zero usage.
            from decimal import Decimal
            data = json.loads(response.decode('utf-8'), parse_float=Decimal)
    except Exception as exc:
        if getattr(exc, 'code', None) in (401,403):
            cache['at'] = now
            cache['data'] = {'plan': plan or None, 'signed_out': True}
            return cache['data']
        _dbg(f'{key} failed: {type(exc).__name__} {_why(exc)}')
        return held()
    out = parse_cursor_plan(data)
    if out is None:
        _unknown(cache, key, 'no plan usage in its answer', now)
        return held()
    out.update(plan=plan, fetched=now, source='service', na=['h5', 'week'])
    cache.update(at=now, data=out, retry=0.0, why=None)
    return out


# ── Mistral: plan (whoami) + live per-minute rate limits ─────────────────────
_mistral_cache = {'at': 0.0, 'ok': 0.0, 'data': None}      # at, ok: as in _antigravity_cache
MISTRAL_WHOAMI_URL = 'https://console.mistral.ai/api/vibe/whoami'


def _mistral_key(key='mistral'):
    try:
        if key != 'mistral':             # Vibe keeps one key for the whole computer, so this one is in ClaWus
            import api_usage
            return api_usage.account_key(key)
        import keyring
        return keyring.get_password('ai.mistral.vibe', 'MISTRAL_API_KEY')
    except Exception:
        return None


_MISTRAL_FAMILIES = ('mistral', 'open-mistral', 'ministral', 'codestral',
                     'devstral', 'magistral', 'pixtral')


def _mistral_active_model():
    """The user's active Vibe model name (aliases resolved) from config.toml.
    Vibe can run other providers' models; the probe goes to api.mistral.ai,
    so anything that is not a Mistral model falls back to the light default."""
    try:
        import tomllib
        with open(HOME / '.vibe' / 'config.toml', 'rb') as f:
            cfg = tomllib.load(f)
        m = cfg.get('active_model')
        if isinstance(m, str) and m:
            for entry in cfg.get('models') or []:
                if isinstance(entry, dict) and entry.get('alias') == m \
                        and entry.get('name'):
                    m = entry['name']
                    break
            if m.split('/')[-1].startswith(_MISTRAL_FAMILIES):
                return m
            # unknown alias -> probe the light default instead
            return 'mistral-small-latest'
    except Exception:
        pass
    return 'mistral-small-latest'


def mistral_budget(data, headers=None, now=None):
    """Normalize Vibe's first-party budget. Accept 5h/week only when reported."""
    detail = data.get('vibe_budget') if isinstance(data, dict) else None
    d = detail if isinstance(detail, dict) else {}
    result = {'source': 'service'}

    def add(period, value, reset, used=None, cap=None):
        pct = office_bridge.number(value)
        if pct is None or pct < 0:
            return
        money = office_bridge.budget({'currency':d.get('currency'), 'used':used, 'cap':cap})
        if (period not in result or result[period]['pct'] < pct or
                result[period]['pct'] == pct and money and not result[period].get('money')):
            result[period] = dict(pct=min(100.0, pct), reset=reset, pool=None)
            if money:
                result[period]['money'] = money

    if (office_bridge.number(d.get('initial_budget')) or 0) > 0:
        add('month', d.get('usage_percentage'), d.get('reset_at'), d.get('used'), d.get('initial_budget'))
    windows = d.get('windows')
    for window in windows if isinstance(windows, list) else []:
        if not isinstance(window, dict):
            continue
        period = {'month': 'month', '5h': 'h5', 'week': 'week'}.get(str(window.get('name')))
        amount = office_bridge.number(window.get('amount'))
        if period and (amount is None or amount > 0):
            add(period, window.get('usage_percentage'), window.get('resets_at'), window.get('used'), amount)
    if 'month' not in result and headers:
        # Some versions expose token headers on ordinary GETs. Never invoke inference.
        limit = office_bridge.number(headers.get('x-ratelimit-limit-tokens-month'))
        remaining = office_bridge.number(headers.get('x-ratelimit-remaining-tokens-month'))
        if limit and limit > 0 and remaining is not None and 0 <= remaining <= limit:
            today = now or datetime.now(timezone.utc)
            start = today.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            nxt = (start + timedelta(days=32)).replace(day=1)
            add('month', (1-remaining/limit)*100, nxt.isoformat())
            result['source'] = 'header'
    result['na'] = [p for p in office_bridge.PERIODS if p not in result]
    return result if len(result['na']) < 3 else None


def _without_budget(data):
    """Whether Vibe says that the plan has no budget, unlike an answer of an unknown shape."""
    if not isinstance(data, dict) or 'vibe_budget' not in data:
        return False
    d = data['vibe_budget']
    if not isinstance(d, dict):
        return d is None
    windows = d.get('windows') or []
    return ('initial_budget' in d and (d['initial_budget'] is None or office_bridge.number(d['initial_budget']) == 0)
            and isinstance(windows, list)
            and all(isinstance(w, dict) and office_bridge.number(w.get('amount')) == 0 for w in windows))


def mistral_usage(max_age=300, key='mistral'):
    """GET-only billing status for the Vibe account. Never send a chat prompt. {} when the plan has no budget."""
    import time
    now, cache = time.time(), _account_cache(key)
    if now - cache['at'] < max_age and cache['data'] is not None:
        return cache['data']
    if now < cache.get('retry', 0):  # no budget, or its last answer was not understood
        return _last(cache, now)
    tok = _mistral_key(*_which(key))
    if not tok:
        return None
    def read(endpoint):
        req = urllib.request.Request('https://api.mistral.ai/v1/billing/' + endpoint, method='GET',
            headers={'Authorization': 'Bearer ' + tok, 'User-Agent': 'ClaWus/2.1', 'Accept': 'application/json'})
        with _response(req, 10) as r:
            return json.loads(r.read().decode('utf-8')), r.headers
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=1)
    plan_read = pool.submit(read, 'subscription')      # beside the budget, not after it
    pool.shutdown(wait=False)
    try:
        data, headers = read('budget')
        out = mistral_budget(data, headers)
        if not out:
            if _without_budget(data):
                _unknown(cache, key, 'the plan has no budget', now)
                cache.update(at=now, ok=now, data={})
            else:
                _unknown(cache, key, 'no budget in its answer', now)
                held = cache['data']
                if held and not any((held.get(w) or {}).get('pct') is not None for w in office_bridge.PERIODS):
                    cache['data'] = {}         # it answers again: neither blocked nor signed out
            return _last(cache, now)
    except Exception as exc:
        code = getattr(exc, 'code', None)
        if code == 402:
            out = {'na': ['h5', 'week'], 'month': {'na': True, 'note': 'payment failed, API blocked'}}
        elif code == 401:
            out = {'signed_out': True}
        else:
            _dbg(f'{key} failed: {type(exc).__name__} {_why(exc)}')
            return _last(cache, now)
    if not out.get('signed_out') and (out.get('month') or {}).get('pct') is not None:
        try:
            plan, _ = plan_read.result()
            if plan.get('plan_name'):
                out['plan'] = str(plan['plan_name'])[:24]
        except Exception:
            pass
    cache.update(at=now, ok=now, data=out, retry=0.0, why=None)
    return out


def agy_buckets(data):
    """Parse agy usage --json. Preserve independent Gemini and third-party buckets."""
    if not isinstance(data, dict):
        return None
    command = data.get('command') or {}
    groups = (command.get('data') or {}).get('groups') or []
    scoped = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        for bucket in group.get('buckets') or []:
            if not isinstance(bucket, dict):
                continue
            label = str(bucket.get('id', '')).lower()
            prefix = label.split('-')[0]
            scope = {'gemini': 'gemini', '3p': 'external', 'argon': 'argon',
                     'neon': 'neon', 'external': 'external'}.get(prefix)
            period = {'weekly': 'week', 'week': 'week', 'monthly': 'month',
                      '5h': 'h5', 'five_hour': 'h5'}.get(bucket.get('window'))
            frac = office_bridge.number(bucket.get('remaining_fraction'))
            if not scope or not period or frac is None or not 0 <= frac <= 1:
                continue
            reset = bucket.get('reset_time')
            key = (scope, period)
            pct = round((1-frac)*100, 4)
            if key not in scoped or scoped[key]['pct'] < pct:
                scoped[key] = dict(pct=pct, period=period, scope=scope, reset=reset, pool=None)
    if not scoped:
        return None
    out = {'scoped': list(scoped.values()), 'source': 'service', 'meter': 'agy'}
    for dest, key, label in [
            ('h5', ('gemini', 'h5'), '5h'), ('week', ('gemini', 'week'), 'Weekly'),
            ('month', ('external', 'week'), '3P week')]:
        if key in scoped:
            out[dest] = dict(scoped[key], label=label)
    out['na'] = [w for w in office_bridge.PERIODS if w not in out]
    return out


def _end_tree(p):
    """End a program with the programs it started."""
    import subprocess
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill', '/PID', str(p.pid), '/T', '/F'], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.TimeoutExpired):
            pass
    p.kill()


def _run(command, timeout, cwd, env=None):
    """(stdout, exit code) of a console program. On time-out it is ended with the programs it started:
    a child left behind keeps the pipe open, and waiting for that has no end."""
    import subprocess
    quiet = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=quiet) as p:
        try:
            return p.communicate(timeout=timeout)[0], p.returncode
        except subprocess.TimeoutExpired:
            _end_tree(p)
            p.stdout.close()
            raise


def _agy_binary():
    """The agy program itself (absolute folders only, never a project folder or a script), or None. The last
    two folders are where its installers put it, also when they are not on PATH."""
    exe = 'agy.exe' if os.name == 'nt' else 'agy'
    names = program_dirs() + [str(Path(os.environ.get('LOCALAPPDATA') or HOME) / 'agy' / 'bin'), str(HOME / '.local' / 'bin')]
    return next((p for p in (os.path.join(n, exe) for n in names) if os.path.isfile(p)), None)


def _agy_cli_usage():
    import subprocess
    binary = _agy_binary()
    if not binary:
        return None
    try:
        command = [binary, 'usage', '--json'], 20, str(Path(binary).parent)      # it answers in 4 to 6 seconds
        try:
            stdout, code = _run(*command)
        except subprocess.TimeoutExpired:
            stdout, code = _run(*command)                # now and then it hangs; the next one answers
        if code or len(stdout) > 512*1024:
            _dbg(f'agy usage failed: exit code {code}')
            return None
        found = agy_buckets(json.loads(stdout.decode('utf-8-sig')))
        if not found:
            _dbg('agy usage failed: no limits in its answer')
        return found
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        _dbg('agy usage failed: ' + type(exc).__name__)
        return None


# at: when to ask again counts from here (Refresh sets it to 0); ok: when `data` was read
_antigravity_cache = {'at': 0.0, 'ok': 0.0, 'data': None}


def read_ago(age):
    size, unit = next((s, u) for s, u in ((86400, 'd'), (3600, 'h'), (60, 'm')) if age >= (2 * s if s > 60 else 0))
    return f'read {age / size:.0f}{unit} ago'


def _last(cache, now, keep=3600):
    """The last good answer, for `keep` seconds (None: always). A window read more than ten minutes ago has
    its age as a note, and so has a limit of `scoped`; `observed` is the time of one that is older than the rest."""
    data, ok = cache['data'], cache.get('ok') or cache['at']
    if data is None or keep and now - ok >= keep:
        return None
    def aged(row):
        age = now - (row.get('observed') or ok)
        return dict(row, note=read_ago(age)) if row.get('pct') is not None and age >= 600 else row
    out = {k: aged(v) if k in office_bridge.PERIODS and v else v for k, v in data.items()}
    if data.get('scoped'):
        out['scoped'] = [aged(s) for s in data['scoped']]
    return out if not data or now - ok < 600 else {'fetched': ok, **out}


def _antigravity_credential():
    try:
        import keyring
        raw = keyring.get_password('gemini:antigravity', 'antigravity')
        if not raw:
            return None
        d = json.loads(raw)
        tok = d.get('token') or {}
        if tok.get('refresh_token'):
            return tok
    except Exception:
        pass
    return None


def antigravity_usage(max_age=300):
    """The limits that agy reports (see agy_buckets). When it fails, its last answer for up to an hour.
    Without agy on this computer no window has a reading, only the note that says so."""
    now = time.time()
    if now - _antigravity_cache['at'] < max_age and _antigravity_cache['data'] is not None:
        return _antigravity_cache['data']
    if not _agy_binary():
        gap = {'na': True, 'note': 'needs agy'}
        return {'h5': gap, 'week': gap, 'month': dict(gap, label='3P week')}
    data = _agy_cli_usage()
    if not data:
        return _last(_antigravity_cache, now)
    _antigravity_cache.update(at=now, ok=now, data=data)
    return data


# ── GitHub Copilot: its own program says the quota ───────────────────────────
_copilot_cache = {'at': 0.0, 'ok': 0.0, 'data': None, 'retry': 0.0}


def _program_folders():
    return ([Path(d) for d in program_dirs()] +
            [HOME / '.local' / 'bin', HOME / '.opencode' / 'bin', HOME / '.grok' / 'bin',
             Path(os.environ.get('APPDATA') or HOME) / 'npm'])


def _copilot_binary():
    """The Copilot program itself, or None. Beside npm's `copilot.cmd`, which takes four times as long to answer."""
    exe = 'copilot.exe' if os.name == 'nt' else 'copilot'
    for folder in _program_folders():
        try:
            inner = folder / 'node_modules' / '@github' / 'copilot' / 'node_modules' / '@github'
            found = next(inner.glob('copilot-*/' + exe), None) or folder / exe
            if found.is_file():
                return str(found)
        except OSError:
            pass
    return None


def _copilot_user(folder):
    """Who is signed in to the Copilot of this folder, or None. Its token is not looked at."""
    lines = (Path(folder) / 'config.json').read_text(encoding='utf-8-sig').splitlines()
    who = json.loads('\n'.join(x for x in lines if not x.lstrip().startswith('//'))).get('lastLoggedInUser') or {}
    return f"{who.get('host')}/{who['login']}" if who.get('login') else None


def _copilot_live(key='copilot'):
    """Ask the installed Copilot for the account's quota, as GitHub's own SDK does (account.getQuota over its stdio).
    No model is called and the login stays with Copilot. None when it cannot say.
    Without a sign-in of its own Copilot borrows the one of `gh`, which is the first account's: not for another one."""
    import subprocess
    import threading
    binary = program('copilot')
    if not binary:
        return None
    if key != 'copilot' and not has_login(key, login_folder(key)):
        return {'signed_out': True}
    quiet = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        proc = subprocess.Popen([binary, '--headless', '--no-auto-update', '--log-level', 'none', '--stdio'],
                                cwd=str(Path(binary).parent), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, creationflags=quiet, env=account_environment(key))
    except OSError:
        return None

    def end():
        if proc.poll() is None:
            _end_tree(proc)
    timer = threading.Timer(60, end)
    timer.start()

    def ask(number, method):
        body = json.dumps({'jsonrpc': '2.0', 'id': number, 'method': method, 'params': {}}).encode()
        proc.stdin.write(b'Content-Length: %d\r\n\r\n' % len(body) + body)
        proc.stdin.flush()
        size = 0
        while line := proc.stdout.readline():
            if line.lower().startswith(b'content-length:'):
                size = int(line.split(b':')[1])
            elif not line.strip() and size:
                message, size = json.loads(proc.stdout.read(size)), 0
                if message.get('id') == number and 'method' not in message:
                    return message.get('result')
        return None

    try:
        login = ask(1, 'auth.getStatus')
        if isinstance(login, dict) and (login.get('isAuthenticated') is False or
                                        key != 'copilot' and login.get('authType') in ('gh-cli', 'env')):
            return {'signed_out': True}
        return copilot_answer(ask(2, 'account.getQuota'))
    except (OSError, ValueError, AttributeError):
        pass
    finally:
        timer.cancel()
        end()
        proc.wait()
        for pipe in (proc.stdin, proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass
    return None


def copilot_answer(result):
    """The quotas of an account.getQuota result: `month` the premium requests, `chat` and `code` (completions) beside
    them. None when it is not one. Each is {pct, count, reset}, or {na, note} when it has no limit or is not reported."""
    quotas = result.get('quotaSnapshots') if isinstance(result, dict) else None
    if not isinstance(quotas, dict):
        return None
    now = time.time()

    def read(quota):
        if not isinstance(quota, dict):
            return {'na': True, 'note': 'not reported'}
        if quota.get('isUnlimitedEntitlement') is True or quota.get('entitlementRequests') == -1:
            return {'na': True, 'note': 'unlimited'}
        left = office_bridge.number(quota.get('remainingPercentage'))
        if left is None:
            return {'na': True, 'note': 'not reported'}
        out = {'pct': min(100, max(0, 100 - left))}
        used, cap = (office_bridge.number(quota.get(k)) for k in ('usedRequests', 'entitlementRequests'))
        if used is not None and cap and 0 <= used <= cap and abs(100 * used / cap - out['pct']) <= 2:
            out['count'] = used, cap                     # only when it says the same as the percentage
        reset = office_bridge.stamp(quota.get('resetDate'))
        if reset and reset / 1000 > now + 3600:          # it can also say the present moment, which is no reset
            out['reset'] = quota['resetDate']
        return out

    return {'fetched': now, 'source': 'service', 'na': ['h5', 'week'], 'month': read(quotas.get('premium_interactions')),
            'chat': read(quotas.get('chat')), 'code': read(quotas.get('completions'))}


def copilot_usage(max_age=1800, key='copilot'):
    """The quota that Copilot reports, at most every half hour: its program needs about ten seconds to start.
    When it fails, its last answer for up to three hours."""
    now, cache = time.time(), _account_cache(key)
    if now - cache['at'] < max_age and cache['data'] is not None:
        return cache['data']
    if now >= cache['retry']:
        data = _copilot_live(*_which(key))
        if data:
            cache.update(at=now, ok=now, data=data, retry=0.0)
            return data
        cache['retry'] = now + 900
    return _last(cache, now, 3 * 3600)


# ── OpenCode Go and Nous (Hermes): asked with the sign-in that their programs keep ──
_opencode_cache = {'at': 0.0, 'ok': 0.0, 'data': None, 'retry': 0.0}
_hermes_cache = {'at': 0.0, 'ok': 0.0, 'data': None, 'retry': 0.0}
_NO_PLAN = plan_answers.NO_PLAN


def opencode_databases(folder):
    """OpenCode's databases in the folder XDG_DATA_HOME names: one per release channel, or the one OPENCODE_DB names."""
    inside, named = Path(folder) / 'opencode', os.environ.get('OPENCODE_DB')
    return sorted({*inside.glob('opencode*.db'), *([inside / named] if named and named != ':memory:' else [])})


def _plan_login(token, ends, **more):
    """ends: when the token runs out, in seconds; None when that is not known."""
    return dict(more, token=token, ends=ends) if isinstance(token, str) and token.isascii() and token.isprintable() and token else None


def _opencode_login(folder):
    """OpenCode's sign-in to its own service, only read: version 2 keeps it in its database, version 1 in a file."""
    from contextlib import closing
    found = []
    for path in opencode_databases(folder):
        if not path.is_file():
            continue
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            try:
                found += db.execute("SELECT active, time_created, value FROM credential "
                                    "WHERE integration_id IN ('opencode', 'opencode-go')").fetchall()
            except sqlite3.OperationalError as exc:
                if 'no such' not in str(exc):
                    raise
    logins = [json.loads(value) for _on, _at, value in sorted(found, key=lambda r: (bool(r[0]), r[1] or 0), reverse=True)]
    try:
        stored = json.loads((Path(folder) / 'opencode' / 'auth.json').read_text(encoding='utf-8'))
        logins += [stored.get('opencode-go'), stored.get('opencode')]
    except FileNotFoundError:
        pass
    for login in logins:
        if not isinstance(login, dict):
            continue
        more = login.get('metadata') if isinstance(login.get('metadata'), dict) else {}
        ends = office_bridge.number(login.get('expires')) if login.get('type') == 'oauth' else None
        read = _plan_login(login.get('access') if login.get('type') == 'oauth' else login.get('key'),
                           ends / 1000 if ends else None, org=more.get('orgID'), server=more.get('server'))
        if read:
            return read
    return None


def _hermes_login(folder):
    """Hermes' sign-in to Nous, only read."""
    try:
        stored = json.loads((Path(folder) / 'auth.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    login = (stored.get('providers') or {}).get('nous')
    if not isinstance(login, dict):
        return None
    ends = office_bridge.stamp(login.get('expires_at'))
    return _plan_login(login.get('access_token'), ends / 1000 if ends else None, server=login.get('portal_base_url'))


_PLAN_LOGINS = {'opencode': lambda folder: _opencode_login(folder), 'hermes': lambda folder: _hermes_login(folder)}


def _plan_server(login, usual):
    """The address to ask, or None: a token goes only to the company it belongs to, not to a server named in a file."""
    from urllib.parse import urlsplit
    try:
        at = urlsplit(login.get('server') or 'https://' + usual)
        ours = at.hostname == usual or usual == 'opencode.ai' and (at.hostname or '').endswith('.opencode.ai')
        return f'https://{at.hostname}' if at.scheme == 'https' and ours and at.port in (None, 443) else None
    except (ValueError, AttributeError, TypeError):
        return None


def _ask_plan(url, login, **headers):
    req = urllib.request.Request(url, method='GET', headers={
        'Authorization': 'Bearer ' + login['token'], 'User-Agent': 'ClaWus/2.1', 'Accept': 'application/json', **headers})
    with _response(req, 10) as r:
        return json.loads(r.read().decode('utf-8'))


def opencode_limits(data):
    """The three limits of OpenCode Go, None when there are none in the answer."""
    usage, out = data.get('usage') if isinstance(data, dict) else None, {}
    for w, name in (('h5', 'rolling'), ('week', 'weekly'), ('month', 'monthly')):
        row = usage.get(name) if isinstance(usage, dict) else None
        pct = office_bridge.number(row.get('percent')) if isinstance(row, dict) else None
        if pct is not None and pct >= 0:
            out[w] = dict(pct=100.0 if row.get('status') == 'rate-limited' else min(100.0, pct), reset=row.get('resetsAt'))
    return dict(out, na=[w for w in office_bridge.PERIODS if w not in out]) if out else None


def hermes_limits(data):
    """The limits of a Nous plan: a day, a week, a month, and a month for the large models alone."""
    if not isinstance(data, dict) or 'usage_window' not in data:
        return None
    if data['usage_window'] is None:
        return _NO_PLAN
    gauges = data['usage_window'].get('gauges') if isinstance(data['usage_window'], dict) else None
    out, now = {}, time.time() * 1000
    for g in gauges if isinstance(gauges, list) else []:
        used = g.get('used_bp') if isinstance(g, dict) else None
        if isinstance(used, bool) or not isinstance(used, (int, float)) or not 0 <= used <= 10000:
            continue
        ends = office_bridge.number(g.get('resets_at_ms'))
        row = dict(pct=used / 100, reset=datetime.fromtimestamp(ends / 1000, timezone.utc).isoformat()
                   if ends and 0 < ends < now + 366 * 86_400_000 else None)
        slot = {('day', 'all'): 'h5', ('week', 'all'): 'week', ('month', 'all'): 'month',
                ('top_tier', 'top_tier'): 'scoped'}.get((g.get('id'), g.get('scope')))
        if slot == 'h5':
            row.update(period='day', label='Day')
        if slot and slot not in out:
            out[slot] = [dict(row, scope='top_tier', name='Large', period='month')] if slot == 'scoped' else row
    return dict(out, na=[w for w in office_bridge.PERIODS if w not in out]) if out else None


def _plan_usage(key, max_age, ask):
    """What the service says with the stored sign-in, which is never renewed here: a token that has run out is not
    sent, and the last answer stays until the program itself has a new one."""
    now, cache, day = time.time(), _account_cache(key), 86400
    if now - cache['at'] < max_age and cache['data'] is not None:
        return cache['data']
    if now < cache.get('retry', 0):
        return _last(cache, now, day)
    try:
        login = _PLAN_LOGINS[base(key)](login_folder(key))
        if not login:
            cache['data'] = None                         # signed out
            return None
        if login['ends'] and login['ends'] <= now:
            held = cache['data'] and not cache['data'].get('signed_out') and _last(cache, now, day)
            return held or {'na': ['h5', 'week'], 'month': {'na': True, 'note': 'awaiting next reading'}}
        out = ask(login)
    except Exception as exc:
        code = getattr(exc, 'code', None)
        if code not in (401, 403):
            _dbg(f'{key} failed: {type(exc).__name__} {_why(exc)}')
            return _last(cache, now, day)
        out = {'signed_out': True} if code == 401 else _NO_PLAN
    if not out:
        _unknown(cache, key, 'no limits in its answer', now)
        return _last(cache, now, day)
    cache.update(at=now, ok=now, data=out, retry=0.0, why=None)
    return out


def opencode_usage(max_age=300, key='opencode'):
    """The limits of OpenCode Go."""
    def ask(login):
        server = _plan_server(login, 'opencode.ai')
        org = {'x-opencode-org-id': login['org']} if isinstance(login['org'], str) else {}
        return opencode_limits(_ask_plan(server + '/zen/go/v1/usage', login, **org)) if server else _NO_PLAN
    return _plan_usage(key, max_age, ask)


def hermes_usage(max_age=300, key='hermes'):
    """The limits of the Nous plan that Hermes is signed in to."""
    def ask(login):
        server = _plan_server(login, 'portal.nousresearch.com')
        return hermes_limits(_ask_plan(server + '/api/oauth/account', login)) if server else _NO_PLAN
    return _plan_usage(key, max_age, ask)


# ── Grok: its own program says the limit ─────────────────────────────────────
_grok_cache = {'at': 0.0, 'ok': 0.0, 'data': None, 'retry': 0.0}


def _grok_user(folder):
    """Who is signed in to the Grok of this folder, or None. Its tokens are not looked at."""
    try:
        stored = json.loads((Path(folder) / 'auth.json').read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return None
    return repr(sorted((name, str(row.get('user_id') or row.get('email') or ''))
                       for name, row in stored.items() if isinstance(row, dict) and row)) if stored else None


def _grok_live(key='grok'):
    """`grok usage --json`. No model is called and the sign-in stays with Grok. None when it cannot say."""
    import subprocess
    binary = program('grok')
    if not binary:
        return None
    if not has_login(key, login_folder(key)):            # the first account can also have its sign-in in a variable
        if key != 'grok' or not any(os.environ.get(k) for k in ('GROK_AUTH', 'GROK_AUTH_PATH', 'XAI_API_KEY')):
            return plan_answers.SIGNED_OUT
    try:
        said, _code = _run([binary, 'usage', '--json'], 60, str(Path(binary).parent), account_environment(key))
        return plan_answers.grok(json.loads(said))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def grok_usage(max_age=1800, key='grok'):
    """The limit that Grok reports, at most every half hour. When it fails, its last answer for up to three hours."""
    now, cache = time.time(), _account_cache(key)
    if now - cache['at'] < max_age and cache['data'] is not None:
        return cache['data']
    if now >= cache['retry']:
        data = _grok_live(*_which(key))
        if data:
            cache.update(at=now, ok=now, data=data, retry=0.0)
            return data
        cache['retry'] = now + 900
    return _last(cache, now, 3 * 3600)


# ── GLM, Kimi Code, MiniMax: asked with a key that the user gave to ClaWus ───
_keyed_caches = {name: {'at': 0.0, 'ok': 0.0, 'data': None, 'retry': 0.0} for name in KEYED}


def _own_key(key):
    """The key given for this account, or None."""
    try:
        import api_usage
        return api_usage.account_key(key)
    except Exception:
        return None


def _ask_minimax(login):
    """The newer address, and the older one for a key that only that one knows."""
    usual, out = 'https://api.minimax.io/v1/', None
    for path in ('token_plan/remains', 'api/openplatform/coding_plan/remains'):
        try:
            found = plan_answers.minimax(_ask_plan(usual + path, login))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            continue
        if found and not found.get('signed_out'):
            return found
        out = out or found
    return out


_ASK = {'glm': lambda login: plan_answers.glm(_ask_plan('https://api.z.ai/api/monitor/usage/quota/limit', login)),
        'kimi': lambda login: plan_answers.kimi(_ask_plan('https://api.kimi.com/coding/v1/usages', login)),
        'minimax': _ask_minimax}


def keyed_usage(max_age=300, key='glm'):
    """The limits of a plan that is read with a key. Each key goes only to the address of its own company."""
    now, cache, day = time.time(), _account_cache(key), 86400
    if now - cache['at'] < max_age and cache['data'] is not None:
        return cache['data']
    if now < cache.get('retry', 0):
        return _last(cache, now, day)
    token = _own_key(key)
    if not token:
        cache['data'] = None
        return None
    try:
        out = _ASK[base(key)]({'token': token})
    except Exception as exc:
        code = getattr(exc, 'code', None)
        if code != 401:
            _dbg(f'{key} failed: {type(exc).__name__} {_why(exc)}')
            cache['retry'] = now + 300
            return _last(cache, now, day)
        out = plan_answers.SIGNED_OUT
    if not out:
        _unknown(cache, key, 'no limits in its answer', now)
        return _last(cache, now, day)
    cache.update(at=now, ok=now, data=out, retry=0.0, why=None)
    return out


def measured_at():
    # The cache times reflect successful responses, never the UI's repaint time.
    # Refresh sets `at` to 0 to ask again, so `ok` comes first.
    more = [(k, _account_cache(k)) for k in list(ACCOUNTS) if base(k) != 'codex']
    return {k: v.get('ok') or v.get('at') for k, v in [*more, ('claude', _remote_cache), ('cursor', _cursor_cache),
            ('mistral', _mistral_cache), ('google', _antigravity_cache), ('copilot', _copilot_cache),
            ('opencode', _opencode_cache), ('hermes', _hermes_cache), ('grok', _grok_cache), *_keyed_caches.items()]}


def login_state():
    """{service: fingerprint of its stored login, or None}. Hashes only, kept in memory: they
    exist to notice that a login changed, and never leave this process. Antigravity's covers agy too:
    only agy can read its limits, and agy may keep a login that is not visible here."""
    import hashlib

    def claude(key='claude'):
        d = json.loads((login_folder(key) / '.credentials.json').read_text(encoding='utf-8'))
        return (d.get('claudeAiOauth') or {}).get('accessToken')

    def codex(key='codex'):  # the account: its tokens change by themselves
        d = json.loads((login_folder(key) / 'auth.json').read_text(encoding='utf-8'))
        return (d.get('tokens') or {}).get('account_id')

    def cursor():
        base = Path(os.environ.get('APPDATA') or '')
        login = base / 'Cursor' / 'auth.json'
        cli = login.read_text(encoding='utf-8-sig') if login.is_file() else ''
        import sqlite3
        from contextlib import closing
        db = base / 'Cursor' / 'User' / 'globalStorage' / 'state.vscdb'
        editor = None
        if db.is_file():
            with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=1)) as con:
                editor = con.execute("SELECT value FROM ItemTable WHERE key="
                                     "'cursorAuth/accessToken'").fetchone()
        own = _cursor_own() or ''
        return own + cli + repr(editor) if own or cli or editor else None

    def antigravity():
        agy = _agy_binary()
        return agy and agy + ((_antigravity_credential() or {}).get('refresh_token') or '')

    def copilot(key='copilot'):
        return _copilot_user(login_folder(key))

    def grok(key='grok'):
        return _grok_user(login_folder(key))

    def plan(key):           # its token changes by itself, and then it may be asked again
        login = _PLAN_LOGINS[base(key)](login_folder(key))
        return login and login['token'] + str(login.get('org'))

    more = {'claude': claude, 'codex': codex, 'copilot': copilot, 'cursor': _cursor_own, 'mistral': _mistral_key,
            'opencode': plan, 'hermes': plan, 'grok': grok, **dict.fromkeys(KEYED, _own_key)}
    out = {}
    for name, read in (('claude', claude), ('codex', codex), ('cursor', cursor), ('mistral', _mistral_key),
                       ('antigravity', antigravity), ('copilot', copilot),
                       ('opencode', lambda: plan('opencode')), ('hermes', lambda: plan('hermes')), ('grok', grok),
                       *((k, lambda k=k: _own_key(k)) for k in KEYED),
                       *((k, lambda k=k: more[base(k)](k)) for k in list(ACCOUNTS))):
        try:
            value = read()
        except FileNotFoundError:
            value = None
        except Exception:
            continue            # locked or half-written: say nothing, look again next time
        out[name] = hashlib.sha256(value.encode('utf-8')).digest() if value else None
    return out


_COMMANDS = {'claude': 'claude', 'codex': 'codex', 'cursor': 'cursor-agent', 'mistral': 'vibe', 'copilot': 'copilot',
             'opencode': 'opencode', 'hermes': 'hermes', 'grok': 'grok'}


def program(name):
    """The full path of a service's command-line program, or None. Absolute folders only, never a project folder."""
    name = base(name)
    if name in KEYED:
        return None
    if name == 'antigravity':
        return _agy_binary()
    found = _codex_binary() if name == 'codex' else _copilot_binary() if name == 'copilot' else None
    if found:
        return found
    files = (d / (_COMMANDS[name] + end) for d in _program_folders() for end in (('.exe', '.cmd') if os.name == 'nt' else ('',)))
    for p in files:
        try:
            if p.is_file():
                return str(p)
        except OSError:
            pass
    return None


def login_gap(name, data):
    """Why a service gave no limits: 'login' when nobody is signed in to its program, 'program' when that is not
    on this computer, None when it answered or when the reason is something else. When in doubt, None.
    Claude's `data` can be the last answer from before its sign-in ended."""
    data, key, name = data or {}, name, base(name)
    try:
        if name == 'claude':
            try:
                stored = json.loads((login_folder(key) / '.credentials.json').read_text(encoding='utf-8'))
            except FileNotFoundError:
                stored = {}
            login = stored.get('claudeAiOauth') or {}
            gone = _claude_ended(login, key) if login.get('accessToken') else not data
        elif name == 'codex':
            if data.get('source') == 'service':
                return None
            home = login_folder(key)
            config = home / 'config.toml'
            if config.is_file() and 'cli_auth_credentials_store' in config.read_text(encoding='utf-8'):
                return None                              # the login may be where it cannot be seen
            try:
                stored = json.loads((home / 'auth.json').read_text(encoding='utf-8'))
            except FileNotFoundError:
                stored = {}
            gone = not (stored.get('tokens') or stored.get('OPENAI_API_KEY'))
        elif name == 'mistral':
            gone = bool(data.get('signed_out')) or not data and not _mistral_key(*_which(key))
            if key != name:                              # it needs its key, not Vibe
                return 'login' if gone else None
        elif name == 'antigravity':
            binary = _agy_binary()
            if not binary:
                return 'program'
            gone = not data and _run([binary, 'login', '--status'], 20, str(Path(binary).parent))[1] == 1
        elif name == 'copilot':
            gone = bool(data.get('signed_out')) or not data and not program(name)
        elif name in KEYED:
            return 'login' if data.get('signed_out') or not data and not _own_key(key) else None
        elif name == 'grok':
            gone = bool(data.get('signed_out')) or not data and not program(name)
        elif name in _PLAN_LOGINS:
            gone = bool(data.get('signed_out')) or not _PLAN_LOGINS[name](login_folder(key))
        else:
            return None
    except Exception as exc:                             # half-written, or it did not answer: ask next time
        _dbg(f'{name} login: {type(exc).__name__}')
        return None
    return ('login' if program(name) else 'program') if gone else None


def installed():
    """{service: 'login' or 'program'} for what this computer has: a stored login, or only the
    program. For Antigravity 'login' means that agy is here, 'program' only the Antigravity app.
    Nothing is started and no network is used; a service that is missing was not found."""
    out = {name: 'login' for name, value in login_state().items() if value}
    local = Path(os.environ.get('LOCALAPPDATA') or HOME)
    for name, app in (('claude', None), ('codex', None), ('mistral', None), ('copilot', None),
                      ('opencode', None), ('hermes', None), ('grok', None),
                      ('cursor', local / 'Programs' / 'cursor' / 'Cursor.exe'),
                      ('antigravity', local / 'Programs' / 'antigravity' / 'Antigravity.exe')):
        if name in out:
            continue
        try:
            if app and app.is_file() or program(name):
                out[name] = 'program'
        except OSError:
            pass
    return out


def forget_account(name):
    """Another folder can be another account: its predecessor's numbers go, also Claude's saved ones."""
    forget([name])
    if base(name) in _RENEWED:
        _account_cache(name).update(data=None, loaded=True)
    if base(name) == 'claude':
        drop_snapshot(name)


_RENEWED = ('claude', 'opencode', 'hermes')      # their stored token changes by itself


def forget(changed=None):
    """Make the next scan ask the services again. `changed`: services whose login changed, which
    also drops their old answers and tokens. None (the Refresh button) keeps the last answers
    until new ones arrive, and keeps Claude's back-off."""
    caches = {'claude': _remote_cache, 'codex': _codex_cache, 'cursor': _cursor_cache,
              'mistral': _mistral_cache, 'antigravity': _antigravity_cache, 'copilot': _copilot_cache,
              'opencode': _opencode_cache, 'hermes': _hermes_cache, 'grok': _grok_cache, **_keyed_caches,
              **{k: _account_cache(k) for k in list(ACCOUNTS)}}
    for name in caches if changed is None else [k for k in changed if k in caches]:      # its card may be gone by now
        cache = caches[name]
        if changed is None:
            if base(name) != 'cursor':    # its cache age is also the reading's age, 60 s
                cache['at'] = 0.0
            if base(name) != 'claude':
                cache['retry'] = 0.0
        elif base(name) in _RENEWED:      # a renewed token is the usual change: keep the answer
            cache.update(at=0.0, retry=0.0)
        else:
            cache.update(at=0.0, data=None, retry=0.0, why=None)


_LIVE = {'claude': 'claude_remote', 'codex': 'codex_rl', 'cursor': 'cursor_remote',
         'mistral': 'mistral_remote', 'antigravity': 'antigravity_remote', 'copilot': 'copilot_remote',
         'opencode': 'opencode_remote', 'hermes': 'hermes_remote', 'grok': 'grok_remote', **{k: k + '_remote' for k in KEYED}}


def live_key(name):
    """Where collect_all puts a service's answer: 'claude_remote', 'claude-2_remote'."""
    found = _LIVE.get(base(name))
    return found and found.replace(base(name), name, 1)


def answered(name, res):
    """True when `res` holds this service's answer, also when that is "nothing"."""
    return live_key(name) in res


def collect_all(enabled=None, on_result=None, on_raw=None):
    """Run every collector; returns per-service live snapshots under *_remote / *_rl keys, and under 'logins'
    the login_gap of the services that have one.
    on_raw gets what is known so far after each answer."""
    res = {}
    enabled = enabled or {}
    active = dict(enabled, google=enabled.get('antigravity', True))
    def push(key):
        if on_raw is not None and key:
            on_raw(dict(res))
        if on_result is None:
            return
        try:
            snap = office_bridge.make_snapshot(res, measured_at(), active)
            snap['providers'] = {name: row for name, row in snap['providers'].items()
                                 if office_bridge.SOURCES[name] == key or row['status'] == 'disabled'}
            on_result(snap)
        except Exception as exc:
            _dbg('office export: ' + type(exc).__name__)
    from concurrent.futures import ThreadPoolExecutor, as_completed
    readers = {'claude': claude_remote_usage, 'codex': codex_usage, 'cursor': cursor_usage,
               'mistral': mistral_usage, 'copilot': copilot_usage, 'opencode': opencode_usage, 'hermes': hermes_usage,
               'grok': grok_usage, **dict.fromkeys(KEYED, keyed_usage)}
    more = [(live_key(k), lambda k=k: readers[base(k)](key=k)) for k in list(ACCOUNTS)]
    with ThreadPoolExecutor(max_workers=9 + len(KEYED) + len(more)) as pool:
        running = {}
        for name, fn in (('codex_rl', codex_usage),
                         ('claude_remote', claude_remote_usage),
                         ('cursor_remote', cursor_usage),
                         ('mistral_remote', mistral_usage),
                         ('antigravity_remote', antigravity_usage),
                         ('copilot_remote', copilot_usage),
                         ('opencode_remote', opencode_usage), ('hermes_remote', hermes_usage), ('grok_remote', grok_usage),
                         *((k + '_remote', lambda k=k: keyed_usage(key=k)) for k in KEYED), *more):
            if enabled.get(name.split('_')[0], True):
                running[pool.submit(fn)] = name
        push(None)
        for task in as_completed(running):
            name = running[task]
            try:
                res[name] = task.result()
            except Exception as exc:
                _dbg(f'{name} failed: {type(exc).__name__}')
                res[name] = None
            service = name.split('_')[0]
            if service in ACCOUNTS and base(service) == 'claude' and res[name]:     # signed in after the start: its plan
                res[name] = {**res[name], 'plan': claude_plan_info(service, None)}
            gap = login_gap(service, res[name])
            if gap:
                res['logins'] = {**res.get('logins', {}), service: gap}
            push(name)
    return res
