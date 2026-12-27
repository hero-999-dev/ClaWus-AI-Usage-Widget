# -*- coding: utf-8 -*-
"""ClaWus usage collectors.

Asks each service for the limits of the signed-in account; Codex is asked through its own program, and
the rate limits it writes into its session files are the fallback. Nothing is estimated from conversations. All timestamps are naive UTC datetimes.
"""

import json
import office_bridge
from cursor_plan import parse_cursor_plan
import os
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


def _snapshot_path():
    """Last good Claude usage snapshot (percentages and resets, no token)."""
    return _app_dir() / 'clawus-claude-snapshot.json'


def drop_snapshot():
    try:
        _snapshot_path().unlink(missing_ok=True)
    except OSError:
        pass


VERSION = '2.15.0'


def _dbg(msg):
    try:
        with open(_app_dir() / 'clawus-debug.log', 'a', encoding='utf-8') as f:
            f.write(datetime.now(timezone.utc).isoformat() + ' ' + msg + '\n')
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

def claude_plan_info():
    """The plan's name from Claude Code's local config, ~/.claude.json."""
    plan = 'Pro'
    try:
        d = json.loads(CLAUDE_JSON.read_text(encoding='utf-8'))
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
    if amt <= 0:
        return None
    sym = _CURRENCY.get(cur or 'USD', f'{cur} ')
    return f'+{sym}{amt:.2f}'


def _why(exc):
    """An error's HTTP code or the kind of its cause, for the log. Never its text."""
    reason = getattr(exc, 'reason', None)
    return getattr(exc, 'code', None) or (type(reason).__name__ if reason else '-')


def claude_remote_usage(max_age=120):
    """Fetch live plan usage from Anthropic's OAuth usage endpoint.

    Uses the token Claude Code stores in ~/.claude/.credentials.json.
    Returns {'h5'|'week': dict(pct, reset_iso, pool=None),
             'month': the model-scoped weekly limit (Fable) with period='week',
             'credit': '+€12.50' when usage credits are available}
    or None on any failure. Result is cached for max_age seconds.
    """
    import time as _time
    now = _time.time()
    if not _remote_cache.get('loaded'):
        # after a restart, show the last snapshot until the server answers
        _remote_cache['loaded'] = True
        try:
            snap = json.loads(_snapshot_path().read_text(encoding='utf-8'))
            if _remote_cache['data'] is None and snap.get('data'):
                _remote_cache['data'] = snap['data']
                _remote_cache['at'] = _remote_cache['ok'] = float(snap.get('at', 0))
        except Exception:
            pass
    if now - _remote_cache['at'] < max_age and _remote_cache['data'] is not None:
        return _remote_cache['data']
    if now < _remote_cache['retry']:          # backing off after a failure
        return _last(_remote_cache, now, None)
    try:
        creds = json.loads((HOME / '.claude' / '.credentials.json')
                           .read_text(encoding='utf-8'))
        tok = (creds.get('claudeAiOauth') or {}).get('accessToken')
    except Exception:
        return None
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
        _remote_cache['retry'] = now + (600 if code in (401, 429) else 120)
        # keep showing the last good snapshot: its reset times stay right,
        # and the widget rolls a window forward once its reset has passed
        return _last(_remote_cache, now, None)
    out = {}
    fh = data.get('five_hour') or {}
    if fh.get('utilization') is not None:
        out['h5'] = dict(pct=float(fh['utilization']),
                         reset=fh.get('resets_at'), pool=None)
    sd = data.get('seven_day') or {}
    if sd.get('utilization') is not None:
        out['week'] = dict(pct=float(sd['utilization']),
                           reset=sd.get('resets_at'), pool=None)
    # The plan has no monthly limit; the third row is the weekly limit of one
    # model (Fable today), from the 'limits' list.
    scoped = [lim for lim in data.get('limits') or []
              if isinstance(lim, dict) and lim.get('kind') == 'weekly_scoped'
              and lim.get('percent') is not None]

    def _model(lim):
        return (((lim.get('scope') or {}).get('model') or {})
                .get('display_name')) or 'Model'
    pick = next((lim for lim in scoped if _model(lim) == 'Fable'),
                scoped[0] if scoped else None)
    if pick:
        out['month'] = dict(pct=float(pick['percent']), reset=pick.get('resets_at'),
                            pool=None, period='week', label=_model(pick)[:7], scope=_model(pick).lower())
    out_scoped = []
    for lim in scoped:
        model_name = _model(lim).lower()
        for family in ('fable', 'opus', 'sonnet', 'haiku'):
            if family in model_name:
                out_scoped.append(dict(period='week', scope=family, pct=lim['percent'], reset=lim.get('resets_at')))
                break
    if out_scoped:
        out['scoped'] = out_scoped
    credit = _claude_credit(data)
    if credit:
        out['credit'] = credit
    _remote_cache['at'] = _remote_cache['ok'] = now
    _remote_cache['data'] = out or None
    if out:
        try:
            _snapshot_path().write_text(json.dumps({'at': now, 'data': out}),
                                        encoding='utf-8')
        except Exception:
            pass
    return _remote_cache['data']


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


def codex_rate_limits():
    """Latest server rate-limit snapshot from local Codex sessions.

    Returns {'plan': 'plus', 'fetched': utc_dt,
             'h5': {pct, reset_iso}, 'week': {pct, reset_iso},
             'credits': {unlimited, has, balance}} or None.
    """
    out = []
    base = Path(os.environ.get('CODEX_HOME') or HOME / '.codex') / 'sessions'
    if base.is_dir():
        def written(p):
            try:
                return os.stat(p).st_mtime
            except OSError:
                return 0.0
        newest = 0.0
        for mtime, p in sorted(((written(p), p) for p in _recent_jsonl(base, 'codex_rl')),
                               key=lambda x: x[0], reverse=True):
            if mtime < newest:       # last written before the snapshot in hand: nothing newer there
                break
            ev = _scan('codex_rl', p, b'rate_limits', _codex_rl_record)
            out.extend(ev)
            for ts, _rl in ev:
                newest = max(newest, ts.replace(tzinfo=timezone.utc).timestamp())
    if not out:
        return None
    out.sort(key=lambda e: e[0])
    ts, rl = out[-1]

    return _codex_reading(ts, rl)


def _codex_reading(ts, rl):
    res = {'fetched': ts, **office_bridge.codex_windows(rl)}
    plan = rl.get('plan_type')
    if plan:
        res['plan'] = {'plus': 'Plus', 'pro': 'Pro', 'prolite': 'Pro',
                       'free': 'Free'}.get(str(plan).lower(), str(plan).title())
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


def _codex_live():
    """Ask the installed Codex for the account's limits (account/rateLimits/read of its app-server).
    No model is called and the login stays with Codex. None when it cannot say."""
    import subprocess
    import threading
    binary = _codex_binary()
    if not binary:
        return None
    try:
        proc = subprocess.Popen([binary, 'app-server'], cwd=str(Path(binary).parent),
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
                return codex_answer(message.get('result'))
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


def codex_answer(result):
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
    if not office_bridge.codex_windows(old):
        return None
    return dict(_codex_reading(datetime.now(timezone.utc).replace(tzinfo=None), old), source='service')


_codex_cache = {'at': 0.0, 'data': None, 'retry': 0.0}


def codex_usage():
    """Live limits from Codex itself, at most every five minutes. The session files, which only
    change while Codex is used on this computer, are the fallback."""
    now = time.time()
    held = _codex_cache['data']
    if held and now - _codex_cache['at'] < 300:
        return held
    if now >= _codex_cache['retry']:
        live = _codex_live()
        if live:
            _codex_cache.update(at=now, data=live, retry=0.0)
            return live
        _codex_cache['retry'] = now + 300
    known = [r for r in (held, codex_rate_limits()) if r]
    return max(known, key=lambda r: r['fetched']) if known else None


# ── Cursor: live usage (dashboard API) ───────────────────────────────────────
_cursor_cache = {'at': 0.0, 'data': None}


def _cursor_token():
    """Use the signed-in Cursor CLI's own login. No browser cookies or token refresh here.

    A CLI login takes precedence, even if it is temporarily unreadable. Mixing
    the IDE's billing with a different CLI user's generation would be misleading.
    """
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


def cursor_usage(max_age=60):
    """Fetch plan usage for the same login the local agent uses, without generating a turn."""
    import time as _time
    import hashlib
    now = _time.time()
    tok, plan = _cursor_token()
    if not tok and plan == 'managed_login':
        # Newer Windows launchers manage their own sign-in. Leave protected
        # storage to Cursor. Never try the IDE, cookies or cached credentials.
        _cursor_cache.update(at=0.0, data=None, session=None)
        return {'managed_login': True}
    if not tok:
        _cursor_cache.update(at=0.0, data=None, session=None)
        return {'signed_out': True}
    # In-memory key only. Never return the key, credential or account identity.
    session = hashlib.sha256(tok.encode('ascii')).digest()
    if _cursor_cache.get('session') != session:
        _cursor_cache.update(at=0.0, data=None, session=session)
    if 0 <= now - _cursor_cache['at'] < max_age and _cursor_cache['data'] is not None:
        return _cursor_cache['data']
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
            _cursor_cache['at'] = now
            _cursor_cache['data'] = {'plan': plan or None, 'signed_out': True}
            return _cursor_cache['data']
        _dbg(f'cursor failed: {type(exc).__name__} {_why(exc)}')
        cached = _cursor_cache['data']
        if cached and 'month' in cached and 0 <= now - _cursor_cache['at'] < 600:
            return {**cached, 'stale': True}
        return None
    out = parse_cursor_plan(data)
    if out is None:
        return None
    out.update(plan=plan, fetched=now, source='service', na=['h5', 'week'])
    _cursor_cache['at'] = now
    _cursor_cache['data'] = out
    return out


# ── Mistral: plan (whoami) + live per-minute rate limits ─────────────────────
_mistral_cache = {'at': 0.0, 'ok': 0.0, 'data': None}      # at, ok: as in _antigravity_cache
MISTRAL_WHOAMI_URL = 'https://console.mistral.ai/api/vibe/whoami'


def _mistral_key():
    try:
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
    for window in (d.get('windows') or []):
        if not isinstance(window, dict):
            continue
        period = {'month': 'month', '5h': 'h5', 'week': 'week'}.get(window.get('name'))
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


def mistral_usage(max_age=300):
    """GET-only billing status for the Vibe account. Never send a chat prompt."""
    import time
    now = time.time()
    if now - _mistral_cache['at'] < max_age and _mistral_cache['data'] is not None:
        return _mistral_cache['data']
    tok = _mistral_key()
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
            return None
    except Exception as exc:
        code = getattr(exc, 'code', None)
        if code == 402:
            out = {'na': ['h5', 'week'], 'month': {'na': True, 'note': 'payment failed, API blocked'}}
        elif code == 401:
            out = {'signed_out': True}
        else:
            _dbg(f'mistral failed: {type(exc).__name__} {_why(exc)}')
            return _last(_mistral_cache, now)
    if not out.get('signed_out') and (out.get('month') or {}).get('pct') is not None:
        try:
            plan, _ = plan_read.result()
            if plan.get('plan_name'):
                out['plan'] = str(plan['plan_name'])[:24]
        except Exception:
            pass
    _mistral_cache.update(at=now, ok=now, data=out)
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


def _run(command, timeout, cwd):
    """(stdout, exit code) of a console program. On time-out it is ended with the programs it started:
    a child left behind keeps the pipe open, and waiting for that has no end."""
    import subprocess
    quiet = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    with subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=quiet) as p:
        try:
            return p.communicate(timeout=timeout)[0], p.returncode
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(p.pid), '/T', '/F'], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False,
                               creationflags=quiet)
            p.kill()
            p.stdout.close()
            raise


def _agy_cli_usage():
    import shutil
    import subprocess
    # Absolute folders only, never a project folder or a shell script. The last two: where installed() finds
    # an agy whose folder is not on PATH.
    names = program_dirs() + [str(Path(os.environ.get('LOCALAPPDATA') or HOME) / 'agy' / 'bin'), str(HOME / '.local' / 'bin')]
    binary = shutil.which('agy.exe' if os.name == 'nt' else 'agy', path=os.pathsep.join(names))
    if not binary or not os.path.isabs(binary):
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
_antigravity_cache = {'at': 0.0, 'ok': 0.0, 'data': None, 'access': None, 'access_exp': 0.0}


def read_ago(age):
    size, unit = next((s, u) for s, u in ((86400, 'd'), (3600, 'h'), (60, 'm')) if age >= (2 * s if s > 60 else 0))
    return f'read {age / size:.0f}{unit} ago'


def _last(cache, now, keep=3600):
    """The last good answer after a failed one, for `keep` seconds (None: always); its age is noted
    after ten minutes."""
    data, age = cache['data'], now - (cache.get('ok') or cache['at'])
    if data is None or keep and age >= keep:
        return None
    if age < 600:
        return data
    return {'fetched': now - age,
            **{k: dict(v, note=read_ago(age)) if k in office_bridge.PERIODS and v.get('pct') is not None
               else v for k, v in data.items()}}


AG_CLIENT_ID = ('1071006060591-tmhssin2h21lcre235vtolojh4g403ep'
                '.apps.googleusercontent.com')
AG_CLIENT_SECRET = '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'
AG_MODELS_URL = ('https://daily-cloudcode-pa.googleapis.com'
                 '/v1internal:fetchAvailableModels')
AG_UA = ('antigravity/hub/2.24.0 (aidev_client; os_type=windows; '
         'arch=x86_64; cl=fix_871)')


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


def _antigravity_access(tok, now_ts):
    """A fresh Google access token for the Antigravity credential."""
    if (_antigravity_cache['access'] and
            now_ts < _antigravity_cache['access_exp'] - 120):
        return _antigravity_cache['access']
    import urllib.parse
    body = urllib.parse.urlencode({
        'grant_type': 'refresh_token',
        'refresh_token': tok['refresh_token'],
        'client_id': AG_CLIENT_ID,
        'client_secret': AG_CLIENT_SECRET,
    }).encode()
    req = urllib.request.Request('https://oauth2.googleapis.com/token', data=body,
                                 method='POST',
                                 headers={'Content-Type':
                                          'application/x-www-form-urlencoded'})
    with _response(req, 15) as r:
        d = json.loads(r.read().decode('utf-8'))
    _antigravity_cache['access'] = d['access_token']
    _antigravity_cache['access_exp'] = now_ts + int(d.get('expires_in', 3600))
    return d['access_token']


def _antigravity_plan(access, now_ts):
    """The Google AI subscription (paidTier) as 'Pro' / 'Ultra' / 'Free'.
    currentTier stays 'free-tier' even with Google AI Pro; paidTier is the real plan.
    Asked once an hour; None when the call fails."""
    if _antigravity_cache.get('plan') and now_ts - _antigravity_cache.get('plan_at', 0) < 3600:
        return _antigravity_cache['plan']
    body = json.dumps({'metadata': {'ideType': 'ANTIGRAVITY',
                                    'platform': 'PLATFORM_UNSPECIFIED',
                                    'pluginType': 'GEMINI'}}).encode()
    req = urllib.request.Request(AG_MODELS_URL.rsplit('/', 1)[0] + '/v1internal:loadCodeAssist',
                                 data=body, method='POST',
                                 headers={'Authorization': f'Bearer {access}',
                                          'Content-Type': 'application/json',
                                          'User-Agent': AG_UA})
    try:
        with _response(req, 15) as r:
            d = json.loads(r.read().decode('utf-8'))
    except Exception:
        return _antigravity_cache.get('plan')
    tier = str((d.get('paidTier') or {}).get('id') or '').lower()
    plan = 'Ultra' if 'ultra' in tier else 'Pro' if 'pro' in tier else 'Free'
    _antigravity_cache['plan'], _antigravity_cache['plan_at'] = plan, now_ts
    return plan


def _antigravity_row(model_id, model):
    """Which card row a model's quota belongs to: Gemini Argon has its own
    weekly limit, other Gemini models share a 5-hour one, and the other
    providers' models (Claude, GPT-OSS) share a weekly one."""
    if 'argon' in model_id:
        return 'month'
    if (model or {}).get('modelProvider') == 'MODEL_PROVIDER_GOOGLE':
        return 'h5'
    return 'week'


def antigravity_usage(max_age=300):
    """Live Antigravity model quotas, one row per quota group.

    Returns {'h5': Gemini 5-hour, 'week': Claude/GPT-OSS weekly,
             'month': Argon weekly (period='week', label='Argon'), 'na': [...]}.
    pct is the group's most-used model. An unused group reports
    "now + window" as its reset, so it gets no reset time until first use.
    """
    import time as _time
    now = _time.time()
    if now - _antigravity_cache['at'] < max_age and _antigravity_cache['data'] is not None:
        return _antigravity_cache['data']
    cli_data = _agy_cli_usage()
    if cli_data:
        _antigravity_cache.update(at=now, ok=now, data=cli_data)
        return cli_data
    tok = _antigravity_credential()
    if not tok:
        return _last(_antigravity_cache, now)
    try:
        access = _antigravity_access(tok, now)
        req = urllib.request.Request(AG_MODELS_URL, data=b'{}', method='POST',
            headers={'Authorization': f'Bearer {access}',
                     'Content-Type': 'application/json',
                     'User-Agent': AG_UA})
        with _response(req, 15) as r:
            data = json.loads(r.read().decode('utf-8'))
    except Exception:
        return _last(_antigravity_cache, now)
    groups = {}                     # row -> (remaining fraction, reset)
    neon = []
    for mid, m in (data.get('models') or {}).items():
        qi = (m or {}).get('quotaInfo') or {}
        frac = qi.get('remainingFraction')
        if frac is None or not qi.get('resetTime'):
            continue                # tab/autocomplete models have no quota window
        frac = office_bridge.number(frac)
        if frac is None:
            continue
        frac = max(0.0, min(1.0, frac))
        w = _antigravity_row(mid, m)
        if 'neon' in mid.lower():
            neon.append((frac, qi['resetTime']))
        if w not in groups or frac < groups[w][0]:
            groups[w] = (frac, qi['resetTime'])
    if not groups:
        return _last(_antigravity_cache, now)
    out = {'na': [w for w in ('h5', 'week', 'month') if w not in groups]}
    for w, (frac, reset) in groups.items():
        row = dict(pct=(1 - frac) * 100, reset=reset, pool=None)
        if frac >= 1:
            row.update(reset=None, note='starts with next use')
        if w == 'month':
            row.update(period='week', label='Argon')
        out[w] = row
    if neon:
        fraction, reset = min(neon)
        out['scoped'] = [dict(scope='neon', period='h5', pct=(1-fraction)*100,
                              reset=reset if fraction < 1 else None)]
    plan = _antigravity_plan(access, now)
    if plan:
        out['plan'] = plan
    _antigravity_cache.update(at=now, ok=now, data=out)
    return out


def measured_at():
    # The cache times reflect successful responses, never the UI's repaint time.
    # Refresh sets `at` to 0 to ask again, so `ok` comes first.
    return {k: v.get('ok') or v.get('at') for k, v in [('claude', _remote_cache), ('cursor', _cursor_cache),
            ('mistral', _mistral_cache), ('google', _antigravity_cache)]}


def login_state():
    """{service: fingerprint of its stored login, or None}. Hashes only, kept in memory: they
    exist to notice that a login changed, and never leave this process."""
    import hashlib

    def claude():
        d = json.loads((HOME / '.claude' / '.credentials.json').read_text(encoding='utf-8'))
        return (d.get('claudeAiOauth') or {}).get('accessToken')

    def codex():             # the account: its tokens change by themselves
        home = Path(os.environ.get('CODEX_HOME') or HOME / '.codex')
        d = json.loads((home / 'auth.json').read_text(encoding='utf-8'))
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
        return cli + repr(editor) if cli or editor else None

    out = {}
    for name, read in (('claude', claude), ('codex', codex), ('cursor', cursor), ('mistral', _mistral_key),
                       ('antigravity', lambda: (_antigravity_credential() or {}).get('refresh_token'))):
        try:
            value = read()
        except FileNotFoundError:
            value = None
        except Exception:
            continue            # locked or half-written: say nothing, look again next time
        out[name] = hashlib.sha256(value.encode('utf-8')).digest() if value else None
    return out


def installed():
    """{service: 'login' or 'program'} for what this computer has: a stored login, or only the
    program. Nothing is started and no network is used; a service that is missing was not found."""
    out = {name: 'login' for name, value in login_state().items() if value}
    local = Path(os.environ.get('LOCALAPPDATA') or HOME)
    dirs = [Path(d) for d in program_dirs()] + [HOME / '.local' / 'bin', Path(os.environ.get('APPDATA') or HOME) / 'npm']
    for name, command, apps in (
            ('claude', 'claude', ()),
            ('codex', 'codex', ()),
            ('cursor', 'cursor-agent', (local / 'Programs' / 'cursor' / 'Cursor.exe',)),
            ('mistral', 'vibe', ()),
            ('antigravity', 'agy', (local / 'agy' / 'bin' / 'agy.exe',
                                    local / 'Programs' / 'antigravity' / 'Antigravity.exe'))):
        if name in out:
            continue
        files = [d / (command + end) for d in dirs for end in (('.exe', '.cmd') if os.name == 'nt' else ('',))]
        try:
            if any(p.is_file() for p in (*files, *apps)):
                out[name] = 'program'
                # agy keeps its login where only agy can read it, so having agy is the best sign there is
                if name == 'antigravity' and any(p.is_file() for p in (*files, apps[0])):
                    out[name] = 'login'
        except OSError:
            pass
    return out


def forget(changed=None):
    """Make the next scan ask the services again. `changed`: services whose login changed, which
    also drops their old answers and tokens. None (the Refresh button) keeps the last answers
    until new ones arrive, and keeps Claude's back-off after a 429."""
    caches = {'claude': _remote_cache, 'codex': _codex_cache, 'cursor': _cursor_cache,
              'mistral': _mistral_cache, 'antigravity': _antigravity_cache}
    for name in caches if changed is None else changed:
        cache = caches[name]
        if changed is None:
            if name != 'cursor':          # its cache age is also the reading's age, 60 s
                cache['at'] = 0.0
                if name == 'codex':
                    cache['retry'] = 0.0
        elif name == 'claude':            # a renewed token is the usual change: keep the answer
            cache.update(at=0.0, retry=0.0)
        elif name == 'antigravity':
            cache.update(at=0.0, data=None, access=None, access_exp=0.0, plan=None)
        elif name == 'codex':
            cache.update(at=0.0, data=None, retry=0.0)
        else:
            cache.update(at=0.0, data=None)


_LIVE = {'claude': 'claude_remote', 'codex': 'codex_rl', 'cursor': 'cursor_remote',
         'mistral': 'mistral_remote', 'antigravity': 'antigravity_remote'}


def answered(name, res):
    """True when `res` holds this service's answer, also when that is "nothing"."""
    return _LIVE.get(name) in res


def collect_all(enabled=None, on_result=None, on_raw=None):
    """Run every collector; returns per-service live snapshots under *_remote / *_rl keys.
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
    with ThreadPoolExecutor(max_workers=5) as pool:
        running = {}
        for name, fn in (('codex_rl', codex_usage),
                         ('claude_remote', claude_remote_usage),
                         ('cursor_remote', cursor_usage),
                         ('mistral_remote', mistral_usage),
                         ('antigravity_remote', antigravity_usage)):
            if enabled.get(name.split('_')[0], True):
                running[pool.submit(fn)] = name
        push(None)
        for task in as_completed(running):
            name = running[task]
            try:
                res[name] = task.result()
            except Exception:
                res[name] = None
            push(name)
    return res
