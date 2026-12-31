"""ClaWus -> Pixel Office. Only allow-listed utilization, reset times, model names
and token totals per day cross this boundary.

Reading normally does not contact a service, scan prompts, issue model calls, or change settings.
The tray publishes after scans. Older trays are supported through Claude's usage snapshot and the
bounded tails of Codex rate-limit events. Times on the wire are Unix milliseconds, always UTC.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time

SCHEMA = 1
SOURCES = {'claude': 'claude_remote', 'codex': 'codex_rl', 'cursor': 'cursor_remote',
           'mistral': 'mistral_remote', 'google': 'antigravity_remote',
           'copilot': 'copilot_remote'}
SCOPES = {'all', 'fable', 'opus', 'sonnet', 'haiku', 'argon', 'gemini', 'external', 'neon', 'auto', 'api'}
PERIODS = ('h5', 'week', 'month')
KINDS = ('service', 'snapshot', 'manual', 'header')
MAX_AGE = 40 * 86400 * 1000


def target():
    base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share')
    return base / 'ClaWus' / 'office-usage-v1.json'


def number(val):
    try:
        if val is None or isinstance(val, bool):
            return None
        n = float(val)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None


def stamp(value):
    """Parse seconds, milliseconds, ISO (including naive UTC), or datetime."""
    num = number(value)
    if num is not None:
        n = num if num >= 100_000_000_000 else num * 1000
        return int(n) if 0 < n < 253402300800000 else None
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return round(dt.timestamp() * 1000)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def budget(value):
    """Allow monetary counters in their original currency only. Never copy billing account data."""
    if not isinstance(value, dict):
        return None
    used, cap = number(value.get('used')), number(value.get('cap'))
    currency = value.get('currency')
    if currency not in ('USD', 'EUR', 'GBP', 'TRY', 'PLN', 'CNY', 'CAD', 'AUD', 'JPY', 'INR', 'CHF'):
        return None
    if used is None or cap is None or not 0 <= used <= 1e9 or not 0 < cap <= 1e9:
        return None
    return {'currency': currency, 'used': round(used, 8), 'cap': round(cap, 8)}


def row(period, scope, pct, reset, observed, source):
    pct, observed = number(pct), stamp(observed)
    if (period not in PERIODS or scope not in SCOPES or pct is None or not observed or
            pct < 0 or source not in KINDS):
        return None
    return {'period': period, 'scope': scope, 'used': round(min(100.0, pct), 3),
            'reset': stamp(reset), 'observed': observed, 'source': source}


def model_names(value, now):
    """{'at', 'from', 'ids'}: names of models only. 'list': all the tool offers; 'used': those seen in its logs."""
    if not isinstance(value, dict) or not isinstance(value.get('ids'), list):
        return None
    at = stamp(value.get('at'))
    ids = [m for m in value['ids'] if isinstance(m, str) and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}', m)]
    if not ids or not at or not now - MAX_AGE <= at <= now + 120_000 or value.get('from') not in ('list', 'used'):
        return None
    return {'at': at, 'from': value['from'], 'ids': list(dict.fromkeys(ids))[:200]}


def token_days(value, now, off=()):
    """{'at', 'since', 'days': {date: {provider: [input, cache, output]}}, 'before': {provider: [...]}}: numbers only."""
    def counts(rows):
        found = {}
        for name in SOURCES:
            three = rows.get(name) if isinstance(rows, dict) and name not in off else None
            if (isinstance(three, (list, tuple)) and len(three) == 3 and any(three) and
                    all(type(n) is int and 0 <= n < 10**13 for n in three)):
                found[name] = list(three)
        return found

    def day(text):
        try:
            return isinstance(text, str) and datetime.strptime(text, '%Y-%m-%d').strftime('%Y-%m-%d') == text
        except ValueError:
            return False

    if not isinstance(value, dict) or not isinstance(value.get('days'), dict) or not day(value.get('since')):
        return None
    at = stamp(value.get('at'))
    if not at or not now - MAX_AGE <= at <= now + 120_000:
        return None
    dates = sorted((d for d in value['days'] if day(d) and d >= value['since']), reverse=True)[:400]
    days = {d: rows for d in reversed(dates) if (rows := counts(value['days'][d]))}
    return {'at': at, 'since': value['since'], 'days': days, 'before': counts(value.get('before'))}


def sanitize(snapshot, now=None):
    """Validate older files as if supplied by an outside integration."""
    now = now or int(time.time() * 1000)
    result = {'schema': SCHEMA, 'at': now, 'providers': {}}
    if not isinstance(snapshot, dict) or snapshot.get('schema') != SCHEMA:
        return result
    groups = snapshot.get('providers')
    if not isinstance(groups, dict):
        return result
    for name in SOURCES:
        group = groups.get(name)
        if not isinstance(group, dict):
            continue
        windows = group.get('windows')
        items = {}
        for r in (windows[:32] if isinstance(windows, list) else []):
            if not isinstance(r, dict):
                continue
            t = row(*(r.get(k) for k in ('period', 'scope', 'used', 'reset', 'observed', 'source')))
            if not t or t['observed'] < now-MAX_AGE or t['observed'] > now+120_000:
                continue
            money = budget(r.get('money'))
            if t['scope'] in ('auto', 'api') and (name != 'cursor' or t['period'] != 'month' or t['source'] != 'service'):
                continue
            if money and name in ('cursor', 'mistral') and t['source'] == 'service' and t['scope'] == 'all':
                t['money'] = money
            key = t['period'], t['scope']
            if key not in items or (t['observed'], t['used']) > (items[key]['observed'], items[key]['used']):
                items[key] = t
        state = group.get('status')
        if state == 'managed_login' and name != 'cursor':
            state = 'missing'
        if state not in ('ok', 'missing', 'signed_out', 'blocked', 'disabled', 'unavailable', 'managed_login'):
            state = 'missing'
        if state in ('disabled', 'signed_out', 'blocked', 'managed_login'):
            items.clear()
        if not items and state == 'ok':
            state = 'missing'
        result['providers'][name] = {'status': state, 'windows': list(items.values())}
        answered = stamp(group.get('answered'))
        if answered and now-MAX_AGE <= answered <= now+120_000 and state != 'disabled':
            result['providers'][name]['answered'] = answered
        if group.get('manual') is True:
            result['providers'][name]['manual'] = True
        models = model_names(group.get('models'), now)
        if models and state not in ('disabled', 'signed_out'):
            result['providers'][name]['models'] = models
    # Cursor's and Antigravity's counts come from Orchestra itself, so switching their card off hides nothing from it.
    tokens = token_days(snapshot.get('tokens'), now, [k for k, v in result['providers'].items()
                                                      if v['status'] == 'disabled' and k not in ('cursor', 'google')])
    if tokens:
        result['tokens'] = tokens
    return result


def make_snapshot(raw, measured=None, enabled=None, now=None):
    """Normalize native ClaWus keys without leaking accounting data, settings or provider responses.
    A window with its own `observed` keeps that time; the others have the time of their service. `answered` is the
    time of the service's last answer, for merge(): a window that is not in it is gone. {} is an answer, None is not."""
    now = now or int(time.time() * 1000)
    measured = measured or {}
    groups = {}
    for key, raw_name in SOURCES.items():
        data = raw.get(raw_name)
        r = data if isinstance(data, dict) else {}
        observed = r.get('fetched') or measured.get(key) or now
        kind = r.get('source') or ('snapshot' if key == 'codex' else 'header' if key == 'mistral' else 'service')
        windows = []
        status = 'missing' if not r else 'ok'
        for period in PERIODS:
            item = r.get(period)
            if not isinstance(item, dict):
                continue
            if item.get('na'):
                if 'blocked' in str(item.get('note', '')).lower():
                    status = 'blocked'
                continue
            scope = 'all'
            if key == 'claude' and period == 'month':
                name = str(item.get('label', '')).lower()
                scope = next((s for s in ('fable','haiku','opus','sonnet') if s in name), '')
            if key == 'google':
                scope = {'month': 'argon', 'h5': 'gemini', 'week': 'external'}[period]
            scope = item.get('scope', scope)
            period = item.get('period') or ('week' if key in ('claude','google') and period=='month' else period)
            x = row(period, scope, item.get('pct'), item.get('reset'), item.get('observed') or observed, kind)
            if x:
                money = item.get('money')
                pool = item.get('pool')
                if key == 'cursor' and isinstance(pool, (list, tuple)) and len(pool) == 2:
                    money = {'currency':'USD', 'used':pool[0], 'cap':pool[1]}
                if money:
                    x['money'] = money
                windows.append(x)
        for item in (r.get('scoped') or []):
            if isinstance(item, dict):
                x = row(item.get('period'), item.get('scope'), item.get('pct'), item.get('reset'),
                        item.get('observed') or observed, kind)
                if x:
                    windows.append(x)
        if r.get('signed_out'):
            status = 'signed_out'
        if key == 'cursor' and r.get('managed_login') is True:
            status = 'managed_login'
        if enabled is not None and enabled.get(key, True) is False:
            status = 'disabled'
        groups[key] = {'status': status, 'windows': windows}
        if isinstance(data, dict):
            groups[key]['answered'] = r.get('fetched') or measured.get(key)
    return sanitize({'schema': SCHEMA, 'providers': groups}, now)


def apply_manual(snapshot, settings, tz=0):
    """Use only intentional, timestamped edits. Default 0% boxes are not quota claims."""
    now = time.time() * 1000
    for name in SOURCES:
        key = 'antigravity' if name == 'google' else name
        cfg = settings.get(key) or {}
        if cfg.get('enabled', True) is False:
            snapshot['providers'][name] = {'status':'disabled', 'windows':[]}
        elif cfg.get('mode') == 'manual':
            items = []
            for period in PERIODS:
                rec = (cfg.get('manual') or {}).get(period) or {}
                at = stamp(rec.get('observed'))
                if not at or at>now+120000:
                    continue
                reset = None
                if rec.get('reset'):
                    try:
                        dt=datetime.strptime(rec['reset'].strip(), '%Y-%m-%d %H:%M')
                        reset=int((dt.replace(tzinfo=timezone.utc).timestamp()-float(tz)*3600)*1000)
                    except (TypeError, ValueError, AttributeError):
                        continue
                x=row(period, 'all', rec.get('pct'), reset, at, 'manual')
                if x:
                    items.append(x)
            snapshot['providers'][name] = {'status':'ok' if items else 'missing',
                                            'manual':True,'windows':items}
    return snapshot


def merge(previous, current, now=None):
    """Keep good observations on transient errors without ever renewing their timestamps. The result has no `answered`."""
    result, current = sanitize(previous, now), sanitize(current, now)
    for old in result['providers'].values():
        old.pop('answered', None)
    if 'tokens' in current:                                 # limits come more often than token totals
        result['tokens'] = current['tokens']
    for k, item in current['providers'].items():
        old = result['providers'].get(k)
        answered = item.pop('answered', 0)
        if old and 'models' in old and item['status'] not in ('disabled', 'signed_out'):
            item.setdefault('models', old['models'])        # limits come more often than lists of models
        if old and not old.get('manual') and not item.get('manual'):
            previous_at = max((w['observed'] for w in old['windows']), default=0)
            if item['status'] in ('missing', 'unavailable') and answered <= previous_at:
                item['windows'] = old['windows'] + item['windows']
                if item['status'] == 'missing':
                    item['status'] = 'unavailable' if old['windows'] else old['status']
            elif item['status'] == 'ok' and old['windows']:
                # One successful provider response is one coherent set. Retire windows
                # no longer offered, e.g. switching from a two-window to a weekly plan.
                incoming_at = max(answered, *(w['observed'] for w in item['windows']))
                if incoming_at < previous_at:
                    continue
                if incoming_at == previous_at:
                    item['windows'] = old['windows'] + item['windows']
        result['providers'][k] = item
    return sanitize(result, now)


def read_json(path):
    try:
        if path.stat().st_size <= 256 * 1024:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError, UnicodeError):
        pass
    return {}


@contextmanager
def _write_lock(path):
    """Serialize tray and Office refresh merges. OS releases a dead process's lock."""
    with path.with_suffix(path.suffix + '.lock').open('a+b') as handle:
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            for i in range(60):
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if i == 59:
                        raise
                    time.sleep(.02)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def publish(snapshot, filename=None, *, auxiliary=False):
    path = filename or target()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _write_lock(path):
        previous = sanitize(read_json(path))
        if auxiliary:
            # A user may have disabled a source while its billing request was running.
            snapshot = sanitize(snapshot)
            for name, old in previous['providers'].items():
                if old.get('manual') or old['status'] == 'disabled':
                    snapshot['providers'].pop(name, None)
        clean = merge(previous, snapshot)
        atomic_json(path, clean)
        return clean


def publish_models(models, filename=None):
    """Add {provider: {'at', 'from', 'ids'}} to the published file. The limits in it stay as they are."""
    path = filename or target()
    if not models or not path.is_file():
        return None
    with _write_lock(path):
        before = sanitize(read_json(path))
        after = {**before, 'providers': {k: dict(v, models=models[k]) if k in models else v
                                         for k, v in before['providers'].items()}}
        after = sanitize(after)
        if after['providers'] != before['providers']:
            atomic_json(path, after)
        return after


def publish_tokens(tokens, filename=None):
    """Put the token totals (see token_days) into the published file. The rest of it stays as it is."""
    path = filename or target()
    if not tokens or not path.is_file():
        return None
    with _write_lock(path):
        before = sanitize(read_json(path))
        after = sanitize({**before, 'tokens': tokens})
        if after.get('tokens') != before.get('tokens'):
            atomic_json(path, after)
        return after


def atomic_json(path, clean):
    """Replace one JSON file after successful serialization. Tolerate a reader briefly holding it."""
    encoded = json.dumps(clean, ensure_ascii=True, allow_nan=False)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
            out.write(encoded)
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(.015)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def codex_windows(snapshot, unread=None):
    """Use actual window minutes. Primary/secondary order can be reversed or a window can be absent.
    A dict `unread` gets {period: what is unreadable} for the windows that are there but cannot be used."""
    result = {}
    if not isinstance(snapshot, dict):
        return result
    for field, fallback in (('primary', 'h5'), ('secondary', 'week')):
        node = snapshot.get(field)
        if not isinstance(node, dict):
            continue
        minutes = number(node.get('window_minutes'))
        period = ({300: 'h5', 10080: 'week', 43200: 'month', 44640: 'month'}.get(minutes)
                  if minutes is not None else fallback)
        pct = number(node.get('used_percent'))
        reset = stamp(node.get('resets_at'))
        if not period:
            continue
        if pct is None or pct < 0 or not reset:
            if unread is not None:
                unread[period] = f"{field} {'resets_at' if pct is not None and pct >= 0 else 'used_percent'}"
            continue
        iso = datetime.fromtimestamp(reset/1000, tz=timezone.utc).isoformat()
        if period not in result or result[period]['pct'] < pct:
            result[period] = {'pct': min(100, pct), 'reset': iso}
    return result


def local_codex(base):
    """Small, read-only fallback for a tray which predates exports. No prompt text is returned."""
    if not base.is_dir():
        return None
    recent = []
    for path in base.rglob('*.jsonl'):
        try:
            ts = path.stat().st_mtime
            if time.time()-ts < MAX_AGE/1000:
                recent.append((ts, path))
        except OSError:
            continue
    best, data = 0, None
    for ts, path in sorted(recent, reverse=True)[:12]:
        if ts*1000 < best-3000:
            break
        try:
            with path.open('rb') as f:
                size = f.seek(0, 2)
                f.seek(max(0, size - 2*1024*1024))
                lines = f.read(2*1024*1024).split(b'\n')[:-1]
            for line in reversed(lines):
                if len(line)>196608 or b'"rate_limits"' not in line:
                    continue
                try:
                    d = json.loads(line)
                    payload = d.get('payload') or {}
                    if d.get('type') not in ('event_msg','token_count','token_usage_record') or payload.get('type') not in ('token_count','token_usage_record',None):
                        continue
                    rl = payload.get('rate_limits')
                    if not isinstance(rl, dict) or rl.get('limit_id') not in (None, '', 'codex'):
                        continue
                    seen = stamp(d.get('timestamp'))
                    rows = codex_windows(rl)
                    if rows and seen and best<seen<=time.time()*1000+120000:
                        best,data = seen,dict(rows, fetched=seen)
                        break
                except (ValueError, AttributeError, TypeError):
                    continue
        except OSError:
            continue
    return data


def read_for_office(data_home=None):
    from collectors import _snapshot_path
    original = sanitize(read_json(target()))
    snapshot_path = (Path(data_home) / 'clawus-claude-snapshot.json'
                     if data_home is not None else _snapshot_path())
    snap = read_json(snapshot_path)
    raw = {}
    if stamp(snap.get('at')):
        raw['claude_remote'] = snap.get('data')
    base = Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')/'sessions'
    raw['codex_rl'] = local_codex(base)
    local = make_snapshot(raw, {'claude': snap.get('at')})
    for key, group in list(local['providers'].items()):
        if not group['windows'] or original['providers'].get(key,{}).get('manual') or original['providers'].get(key,{}).get('status') in ('disabled','blocked','signed_out'):
            del local['providers'][key]
    return merge(original, local)


def refresh_unmetered(data_home=None):
    """User-triggered fallback for an older tray. Never issue a model/probe request."""
    import collectors
    from concurrent.futures import ThreadPoolExecutor, as_completed
    home = Path(data_home) if data_home is not None else collectors._app_dir()
    settings = read_json(home / 'settings.json')
    prefs = settings.get('services') or {}
    if not isinstance(prefs, dict):
        prefs = {}
    previous = read_for_office(data_home)
    raw, disabled = {}, {}
    now = time.time()
    # Read-only billing only. The tray already fetches Claude with its own cooldown.
    choices = {'cursor': collectors.cursor_usage, 'google': collectors.antigravity_usage,
               'mistral': collectors.mistral_usage}
    with ThreadPoolExecutor(max_workers=2) as pool:
        running = {}
        for service, fetch in choices.items():
            name = 'antigravity' if service == 'google' else service
            config = prefs.get(name)
            if not isinstance(config, dict):
                config = {}
            old = previous['providers'].get(service, {})
            if config.get('enabled') is False:
                disabled[service] = False
                continue
            # A packaged reader can run without the original settings folder.
            # The tray owns opt-ins and manual overrides in the shared snapshot.
            if (config.get('mode') == 'manual' or old.get('manual') or
                    old.get('status') in ('disabled', 'blocked')):
                continue
            rows = old.get('windows', [])
            if rows and max(r['observed'] for r in rows) > (now-300)*1000:
                continue
            running[pool.submit(fetch)] = service
        for future in as_completed(running):
            key = SOURCES[running[future]]
            try:
                raw[key] = future.result()
            except Exception:
                raw[key] = None
    incoming = make_snapshot(raw, collectors.measured_at(), disabled)
    incoming['providers'] = {k: v for k, v in incoming['providers'].items()
                             if SOURCES[k] in raw or k in disabled}
    return publish(incoming, auxiliary=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--refresh', action='store_true', help='Refresh non-generation usage endpoints')
    print(json.dumps(refresh_unmetered() if parser.parse_args().refresh else read_for_office(),
                     allow_nan=False))
