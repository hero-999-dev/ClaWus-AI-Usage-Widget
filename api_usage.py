"""What the API of a provider cost, asked from the provider with a key the user connects.

Apart from the tokens in token_usage: those are counted from logs on this computer and may be the same use.
The key is kept in the Windows Credential Manager, encrypted for this Windows user and only on this computer,
never in a file, a log or an error text. Every request is a GET that only reads. What is kept (clawus-api.json beside the program): costs, token counts and model
names per day, who spent it (with the names of workspaces, keys and members, where the provider tells them), the balance,
the limit and the user's own budget; the file is encrypted for this Windows user too. Days are the provider's, in UTC.
"""
import base64
import ctypes
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import collectors
from token_usage import _count, _model

EVERY = 3600                # seconds between two readings of a provider
AGAIN = 300                 # and the least between two the user asks for
KEEP_DAYS = 400
POINTS = 'PTS'              # the "currency" of Poe, which sells points
FLOOR = 5.0                 # a balance below this gives a message, in the provider's currency
SLOTS = 5                   # the most keys of one provider, each of another organization
PAGES = 20                  # of one answer; more than this is not a report but a loop
RING = 'ClaWus API '        # before the provider's name: what the key is called in the Credential Manager


class Refused(Exception):
    """The provider does not accept the key."""


class Denied(Refused):
    """The provider knows the key, but does not let it read this."""


def _get(url, headers):
    req = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'ClaWus', **headers})
    try:
        with collectors._response(req, 30) as answer:
            found = json.loads(answer.read(16_000_000))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise (Refused if exc.code == 401 else Denied) from None
        raise
    if not isinstance(found, dict):
        raise ValueError('not an object')
    return found


def _rows(url, params, headers, cursor):
    """All pages of a report: yields each whole answer."""
    page = None
    for _ in range(PAGES):
        found = _get(url + '?' + urlencode(params + ([(cursor, page)] if page else [])), headers)
        yield found
        page = found.get('next_page') or found.get('next_cursor')
        if not page or found.get('has_more') is False:
            return
    raise ValueError('too many pages')                  # half a report would show too little


def _money(value):
    value = float(value or 0)
    if not abs(value) < 1e12:                           # also what is not a number
        raise ValueError('not an amount')
    return value


def _add(days, day, model, cost=0.0, tokens=(0, 0, 0)):
    """`tokens`: input, from cache, output. A cost without a model has the name ''."""
    row = days.setdefault(day, {'cost': 0.0, 'tokens': [0, 0, 0], 'models': {}})
    row['cost'] += cost
    row['tokens'] = [a + b for a, b in zip(row['tokens'], tokens)]
    line = row['models'].setdefault(_model(model) or '', [0.0, 0])
    line[0] += cost
    line[1] += tokens[0] + tokens[2]


def _named(url, headers, cursor, **params):
    """{id: name} of what a provider lists."""
    out, last = {}, None
    for _ in range(PAGES):
        found = _get(url + '?' + urlencode({**params, **({cursor: last} if last else {})}), headers)
        out.update({str(row['id']): str(row.get('name') or row.get('email') or '')[:60] for row in found['data']})
        last = found.get('last_id')
        if not last or not found.get('has_more'):
            break
    return out


def _extra(what, ask):
    """Who spent it, and the names: without them the costs are still shown, so a failure is only noted."""
    try:
        return ask()
    except Exception as exc:                             # its text could hold anything
        collectors._dbg(f"api {what}: {type(exc).__name__} {getattr(exc, 'code', '')}".rstrip())
        return {}


def _spent(parts, day, what, who, cost):
    """`parts`: {what: {day: {id: cost}}}. The id '' is what the provider assigns to nobody."""
    row = parts.setdefault(what, {}).setdefault(day, {})
    row[str(who or '')] = row.get(str(who or ''), 0.0) + cost


def _join(days, parts):
    """Put who spent it to the days, but only if the provider names anybody."""
    ids = set()
    for what, found in parts.items():
        known = {who for row in found.values() for who in row} - {''}
        ids |= known
        for day, row in found.items() if known else ():
            if day in days:
                days[day].setdefault('by', {})[what] = row
    return ids


def _claude_parts(base, headers, params):
    parts, names = {}, {}
    params = [p for p in params if p[0] != 'group_by[]'] + [('group_by[]', k) for k in ('workspace_id', 'api_key_id', 'actor')]
    for page in _rows(base + 'cost', params, headers, 'page'):
        for row in page['data']:
            day, group, cost = row['starting_at'][:10], row['group'], _money(row['cost']['amount']) / 100
            actor = group.get('actor') or {}
            who = (actor.get('user_id') or actor.get('service_account_id') or actor.get('api_key_id') or
                   ':'.join(str(actor[k]) for k in ('provider', 'subject') if actor.get(k)))
            names[who] = str(actor.get('name') or actor.get('email_address') or '')[:60]
            for what, one in (('workspace', group.get('workspace_id')), ('key', group.get('api_key_id')), ('person', who)):
                _spent(parts, day, what, one, cost)
    return parts, names


def _claude(key, first, today):
    base = 'https://api.anthropic.com/v1/organizations/analytics/'
    headers = {'x-api-key': key, 'anthropic-version': '2026-10-21', 'anthropic-beta': 'analytics-usage-cost-2026-08-24'}
    params = [('starting_at', f'{first}T00:00:00Z'), ('ending_at', f'{today + timedelta(days=1)}T00:00:00Z'),
              ('time_bucket_width', '1d'), ('group_by[]', 'model'), ('limit', 1000)]
    days, fresh = {}, []
    for what in ('cost', 'usage'):
        for page in _rows(base + what, params, headers, 'page'):
            at = collectors._parse_ts(page.get('data_refreshed_at'))
            if at:
                fresh.append(at.replace(tzinfo=timezone.utc).timestamp())
            for row in page['data']:
                day, model = row['starting_at'][:10], row['group'].get('model')
                if what == 'cost':
                    if row['cost'].get('currency', 'USD') != 'USD':
                        raise ValueError('another currency')
                    _add(days, day, model, _money(row['cost']['amount']) / 100)         # it is in cents
                else:
                    use = row['usage']
                    written = sum(map(_count, (use.get('cache_creation') or {}).values()))
                    _add(days, day, model, tokens=(_count(use.get('uncached_input_tokens')) + written,
                                                   _count(use.get('cache_read_input_tokens')), _count(use.get('output_tokens'))))
    parts, names = _extra('claude parts', lambda: _claude_parts(base, headers, params)) or ({}, {})
    if _join(days, parts):
        admin = 'https://api.anthropic.com/v1/organizations/'
        # a key that reads only the costs may not see these names
        names.update(_extra('claude workspaces', lambda: _named(admin + 'workspaces', headers, 'after_id', limit=1000,
                                                                include_archived='true', include_default='true')))
        names.update(_extra('claude keys', lambda: _named(admin + 'api_keys', headers, 'after_id', limit=1000)))
    return {'days': days, 'until': min(fresh, default=None), 'names': names}


def _openai_parts(base, headers, params, groups):
    parts = {}
    for page in _rows(base + 'costs', params + [('group_by', field) for field in groups.values()], headers, 'page'):
        for bucket in page['data']:
            day = datetime.fromtimestamp(bucket['start_time'], timezone.utc).date().isoformat()
            for row in bucket['results']:
                for what, field in groups.items():
                    _spent(parts, day, what, row.get(field), _money(row['amount']['value']))
    return parts


def _openai(key, first, today):
    base = 'https://api.openai.com/v1/organization/'
    headers = {'Authorization': f'Bearer {key}'}
    start = int(datetime(first.year, first.month, first.day, tzinfo=timezone.utc).timestamp())
    days, params = {}, [('start_time', start), ('bucket_width', '1d'), ('limit', 31)]
    if today < datetime.now(timezone.utc).date():        # a month of the past
        params.append(('end_time', start + 86400 * ((today - first).days + 1)))
    for what, group in (('costs', 'line_item'), ('usage/completions', 'model')):
        for page in _rows(base + what, params + [('group_by', group)], headers, 'page'):
            for bucket in page['data']:
                day = datetime.fromtimestamp(bucket['start_time'], timezone.utc).date().isoformat()
                for row in bucket['results']:
                    if what == 'costs':
                        if str(row['amount'].get('currency') or 'usd').lower() != 'usd':
                            raise ValueError('another currency')
                        # "gpt-6.3-astra, input_tokens"
                        _add(days, day, (row.get('line_item') or '').split(',')[0].strip().replace(' ', '-'), _money(row['amount']['value']))
                    else:
                        cached = min(_count(row.get('input_cached_tokens')), _count(row.get('input_tokens')))
                        _add(days, day, row.get('model'), tokens=(_count(row.get('input_tokens')) - cached, cached,
                                                                  _count(row.get('output_tokens'))))
    # OpenAI does not take the member together with the project
    parts = {**_extra('openai projects', lambda: _openai_parts(base, headers, params, {'workspace': 'project_id', 'key': 'api_key_id'})),
             **_extra('openai members', lambda: _openai_parts(base, headers, params, {'person': 'user_id'}))}
    names = {}
    if _join(days, parts):
        names.update(_extra('openai projects', lambda: _named(base + 'projects', headers, 'after', limit=100, include_archived='true')))
        names.update(_extra('openai users', lambda: _named(base + 'users', headers, 'after', limit=100)))
        used = {who for row in parts.get('workspace', {}).values() for who in row if re.fullmatch(r'[\w-]{1,80}', who)}
        for project in sorted(used)[:PAGES]:             # its keys are listed only one project at a time
            names.update(_extra('openai keys', lambda: _named(f'{base}projects/{project}/api_keys', headers, 'after', limit=100)))
    return {'days': days, 'names': names}


def _openrouter(key, first, today):
    base = 'https://openrouter.ai/api/v1/'
    headers = {'Authorization': f'Bearer {key}'}
    about = _get(base + 'key', headers)['data']
    out = {'days': {}}
    if about.get('limit') is not None:
        out.update(limit=_money(about['limit']), left=_money(about.get('limit_remaining')), reset=about.get('limit_reset'))
    if about.get('is_management_key') or about.get('is_provisioning_key'):
        for row in _get(base + 'activity', headers)['data']:         # the completed days only
            if row['date'][:10] >= first.isoformat():
                _add(out['days'], row['date'][:10], row.get('model'), _money(row.get('usage')), (
                    max(0, _count(row.get('prompt_tokens')) - _count(row.get('cached_tokens'))),
                    _count(row.get('cached_tokens')), _count(row.get('completion_tokens'))))
    else:                                                            # this key's own use: today, and the month's sum
        _add(out['days'], today.isoformat(), None, _money(about.get('usage_daily')))
        out['month'] = [today.isoformat()[:7], _money(about.get('usage_monthly'))]
    try:
        credit = _get(base + 'credits', headers)['data']
        out['balance'] = _money(credit['total_credits']) - _money(credit['total_usage'])
    except Refused:                                                  # an organization shows it to its admins only
        pass
    return out


# Of the providers below some tell no costs per day: 'daily' is False then, and what is not told stays unknown.
def _balance(url, key):
    return _get(url, {'Authorization': f'Bearer {key}'})


def _deepseek(key, first, today):
    found = [(_money(row['total_balance']), str(row['currency'])[:3])
             for row in _balance('https://api.deepseek.com/user/balance', key)['balance_infos']]
    found.sort(key=lambda row: (not row[0], row[1] != 'USD'))        # an account can hold dollars and yuan
    (balance, currency), *others = found
    return {'days': {}, 'daily': False, 'balance': balance, 'currency': currency, 'others': [row for row in others if row[0]]}


def _kimi(key, first, today):
    return {'days': {}, 'daily': False,
            'balance': _money(_balance('https://api.moonshot.ai/v1/users/me/balance', key)['data']['available_balance'])}


def _poe(key, first, today):
    return {'days': {}, 'daily': False, 'currency': POINTS,
            'balance': _money(_balance('https://api.poe.com/usage/current_balance', key)['current_point_balance'])}


def _vercel(key, first, today):
    return {'days': {}, 'daily': False, 'balance': _money(_balance('https://ai-gateway.vercel.sh/v1/credits', key)['balance'])}


def _together(key, first, today):
    days, until = {}, []
    for month in sorted({first.isoformat()[:7], today.isoformat()[:7]}):
        params = [('month', month), ('granularity', 'day'), ('limit', 100)]
        for page in _rows('https://api.together.ai/v1/billing/usage', params, {'Authorization': f'Bearer {key}'}, 'after'):
            if str(page.get('currency') or 'USD').upper() != 'USD':
                raise ValueError('another currency')
            at = collectors._parse_ts(page.get('latest_window_end'))
            if at:
                until.append(at.replace(tzinfo=timezone.utc).timestamp())
            for bucket in page['data']:
                for row in bucket['line_items'] if bucket['date'][:10] >= first.isoformat() else ():
                    # "Serverless Inference - Input Tokens"
                    _add(days, bucket['date'][:10], re.sub(r'[^\w.:+]+', '-', str(row.get('product_name') or '')), _money(row['cost']))
    return {'days': days, 'until': max(until, default=None)}


def _xai(key, first, today):
    base, headers = 'https://management-api.x.ai/', {'Authorization': f'Bearer {key}'}
    about = _get(base + 'auth/management-keys/validation', headers)
    team = about.get('scopeId') if about.get('scope') == 'SCOPE_TEAM' else about.get('teamId')
    if not re.fullmatch(r'[\w-]{1,80}', str(team or '')):            # it goes into the address
        raise ValueError('not a team')
    base += f'v1/billing/teams/{team}/'
    bill = _get(base + 'postpaid/invoice/preview', headers)
    cost, models = 0.0, {}
    for line in (bill.get('coreInvoice') or {}).get('lines') or ():
        part = _money(line.get('amount')) / 100                      # everything is in cents
        name = _model(str(line.get('description') or '').split(' ')[-1]) or ''       # "Chat grok-5"
        old = models.get(name, (0.0, 0))
        tokens = _count(float(line.get('numUnits') or 0)) if 'token' in str(line.get('unitType')).lower() else 0
        models[name] = [old[0] + part, old[1] + tokens]
        cost += part
    cycle = bill['billingCycle']
    out = {'days': {}, 'daily': False, 'month': [f"{int(cycle['year'])}-{int(cycle['month']):02}", cost], 'lines': models,
           'balance': 0 - _money(_get(base + 'prepaid/balance', headers)['total'].get('val')) / 100}      # credit is negative
    limit = _money(bill.get('effectiveSpendingLimit')) / 100
    if limit > 0:
        out.update(limit=limit, left=limit - cost)
    return out


def _mistral(key, first, today):
    found = _get('https://api.mistral.ai/v1/billing/budget', {'x-api-key': key})['api_budget'] or {}
    out = {'days': {}, 'daily': False}
    if found.get('currency'):
        out['currency'] = str(found['currency'])[:3]
    if found.get('included') and found.get('usage_percentage') is not None:
        out['percent'] = _money(found['usage_percentage'])
    for window in found.get('windows') or ():
        if window.get('name') == 'month' and window.get('used') is not None:
            out['month'] = [today.isoformat()[:7], _money(window['used'])]
            if window.get('amount'):
                out.update(limit=_money(window['amount']), left=_money(window['amount']) - out['month'][1])
    return out


# {name: (what the user sees, its reader, where its keys are made)}
PROVIDERS = {'claude': ('Claude', _claude, 'https://platform.claude.com/settings/admin-keys'),
             'openai': ('OpenAI', _openai, 'https://platform.openai.com/settings/organization/admin-keys'),
             'openrouter': ('OpenRouter', _openrouter, 'https://openrouter.ai/settings/keys'),
             'deepseek': ('DeepSeek', _deepseek, 'https://platform.deepseek.com/api_keys'),
             'kimi': ('Kimi', _kimi, 'https://platform.kimi.ai/console/api-keys'),
             'mistral': ('Mistral', _mistral, 'https://console.mistral.ai/api-keys'),
             'together': ('Together AI', _together, 'https://api.together.ai/settings/projects/~current/api-keys'),
             'vercel': ('Vercel AI', _vercel, 'https://vercel.com/docs/ai-gateway/authentication-and-byok/authentication'),
             'xai': ('xAI', _xai, 'https://console.x.ai'),
             'poe': ('Poe', _poe, 'https://poe.com/api/keys')}


# every name a connected key can have: the provider's for its first one, "claude-2" to "claude-5" for further organizations
NAMES = tuple(k if i == 1 else f'{k}-{i}' for k in PROVIDERS for i in range(1, SLOTS + 1))
HISTORY = ('claude', 'openai', 'together')               # these tell the months before the key was connected, too


def base(name):
    """The provider of a connected key: "claude" of "claude-2"."""
    return name if name in PROVIDERS else re.sub(r'-[2-9]$', '', name)


def title(name, row=None, api=False):
    """What the user sees: "Claude", "Claude (work)" with the name they gave it, or "Claude 2"."""
    text, label = PROVIDERS[base(name)][0], (row or {}).get('label')
    if api:
        text = text.removesuffix(' AI') + ' API'
    return f'{text} ({label})' if label else text if name == base(name) else f"{text} {name.rpartition('-')[2]}"


def read(name, key, today=None):
    """The last 30 days, from the first day of the month at least. Claude and OpenAI allow 31 days at once."""
    today = today or datetime.now(timezone.utc).date()
    return PROVIDERS[base(name)][1](key, today - timedelta(days=30), today)


def _span(this):
    """The first and the last day of a month such as "2026-11"."""
    first = date.fromisoformat(this + '-01')
    return first, (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)


def months(name, row, today=None):
    """The earlier months there are numbers for, the newest first: those that were kept, and those the provider still tells."""
    today = today or datetime.now(timezone.utc).date()
    found = {k[:7] for k in row['days']} | set(row.get('months') or ())
    if base(name) in HISTORY:
        first = today
        for _ in range(11):
            first = (first.replace(day=1) - timedelta(days=1)).replace(day=1)
            # Claude tells 365 days, and none before 2026
            if (today - first).days <= 364 and (base(name) != 'claude' or first.year >= 2026):
                found.add(first.isoformat()[:7])
    return sorted((k for k in found if k < today.isoformat()[:7]), reverse=True)


def _ring():
    """The Credential Manager itself, whatever keyring is set up to use, and without copies on other computers."""
    from keyring.backends.Windows import WinVaultKeyring
    ring = WinVaultKeyring()
    ring.persist = 'local machine'                       # the library's own choice may roam in a company network
    return ring


class _Blob(ctypes.Structure):
    _fields_ = [('size', ctypes.c_uint32), ('data', ctypes.c_void_p)]


def _crypt(call, data, name):
    """Windows' own encryption (DPAPI): only this user on this computer can undo it, and only for the same name."""
    def blob(raw):
        kept = ctypes.create_string_buffer(raw, len(raw))
        return _Blob(len(raw), ctypes.cast(kept, ctypes.c_void_p)), kept
    (given, _a), (salt, _b), out = blob(data), blob((RING + name).encode()), _Blob()
    if not getattr(ctypes.WinDLL('crypt32'), call)(ctypes.byref(given), None, ctypes.byref(salt), None, None, 1, ctypes.byref(out)):
        raise ValueError(call)                           # 1: no window may ask anything
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.WinDLL('kernel32').LocalFree(ctypes.c_void_p(out.data))


def seal(name, key):
    return base64.b64encode(_crypt('CryptProtectData', key.encode(), name)).decode()


def unseal(name, text):
    return _crypt('CryptUnprotectData', base64.b64decode(text, validate=True), name).decode()


def good_key(key):
    return 16 <= len(key) <= 500 and key.isascii() and key.isprintable() and ' ' not in key


# The key of another Mistral account with a card of its own ('mistral-2'). It has nothing to do with the API page.
ACCOUNT = 'ClaWus account '


def account_key(name):
    text = _ring().get_password(ACCOUNT + name, name)
    return unseal('account ' + name, text) if text else None


def keep_account_key(name, key):
    """None deletes it. Raises when Windows refuses."""
    ring = _ring()
    if ring.get_password(ACCOUNT + name, name) is not None:      # over an old one the library would keep a copy of it
        ring.delete_password(ACCOUNT + name, name)
    if key:
        ring.set_password(ACCOUNT + name, name, seal('account ' + name, key))


class Store:
    """The connected providers and their last readings: {name: {'days', 'at', 'until', 'limit', 'budget', ...}}."""

    def __init__(self, path=None):
        self.path = Path(path or Path(collectors._app_dir()) / 'clawus-api.json')
        self.version = 0
        self.busy = {}              # {name: the reading that counts}; an older one is dropped
        self.failed = {}            # {name: 'refused' | 'denied' | 'offline' | 'failed' | 'store'}
        self.missed = {}            # {(name, month): the same}, for a month of the past
        self.asked = {}             # {name or (name, month): when}
        self._lock = threading.RLock()
        try:
            found = json.loads(self.path.read_text(encoding='utf-8'))
            plain = 'locked' not in found                # as 2.23.0 and older versions wrote it
            if not plain:
                found = json.loads(unseal(self.path.name, found['locked']))
            self.data = {k: v for k, v in found.items() if (k in NAMES or k in PROVIDERS) and isinstance(v, dict) and isinstance(v.get('days'), dict)}
        except (OSError, ValueError, AttributeError, TypeError):
            self.data = {}
        else:
            if plain:
                self._save()

    def _save(self):
        part = self.path.with_suffix('.tmp')
        try:
            part.write_text(json.dumps({'locked': seal(self.path.name, json.dumps(self.data))}), encoding='utf-8')
            os.replace(part, self.path)
        except (OSError, ValueError) as exc:             # never saved in plain text instead
            collectors._dbg(f'api: not saved: {type(exc).__name__}')
        self.version += 1

    def connect(self, name, key, label=''):
        """Try the key; it is kept only when the provider answers it. `label`: the user's name for this organization."""
        key = key.strip()
        if not good_key(key):
            self.failed[name] = 'refused'
            self.version += 1
        else:
            self._start(name, key, label=label)

    def free(self, name):
        """The next unused name for another key of the same provider, or None."""
        return next((k for k in NAMES if base(k) == base(name) and k not in self.data), None)

    def _label(self, name, label):
        """Two organizations of one provider are never called the same."""
        label = ' '.join(label.split())[:16]
        others = {row.get('label') for k, row in self.data.items() if k != name and base(k) == base(name)}
        return next((text for text in (label, *(f'{label[:14]} {i}' for i in range(2, SLOTS + 1))) if text not in others), None) if label else None

    def rename(self, name, label):
        with self._lock:
            self.data[name]['label'] = self._label(name, label)
            self._save()

    def older(self, name, this):
        """Ask for a month of the past, in the background. Its costs can still change in the week after it."""
        row, now = self.data.get(name), time.time()
        if not row or name in self.busy or base(name) not in HISTORY or this not in months(name, row):
            return
        at = (row.get('read') or {}).get(this) or 0
        end = datetime(*_span(this)[1].timetuple()[:3], tzinfo=timezone.utc).timestamp()
        if at < end + 9 * 86400 and not 0 <= now - at < EVERY and not 0 <= now - self.asked.get((name, this), 0) < AGAIN:
            self._start(name, this=this)

    def refresh(self, asked=False):
        """Ask the connected providers whose reading is old, in the background."""
        now = time.time()
        for name, row in list(self.data.items()):
            last = max(self.asked.get(name, 0), row.get('at') or 0)
            if name not in self.busy and not 0 <= now - last < (AGAIN if asked else EVERY):
                self._start(name)

    def _start(self, name, key=None, label='', this=None):
        with self._lock:
            mark = self.busy[name] = object()
            self.asked[(name, this) if this else name] = time.time()
            self.version += 1
        threading.Thread(target=self._read, args=(name, key, mark, label, this), daemon=True).start()

    def _read(self, name, key, mark, label='', this=None):
        found, wrong = None, None
        try:
            secret = key or unseal(name, _ring().get_password(RING + name, name) or self._no_key())
            found = PROVIDERS[base(name)][1](secret, *_span(this)) if this else read(name, secret)
        except Refused as exc:
            wrong = 'denied' if isinstance(exc, Denied) else 'refused'
        except urllib.error.HTTPError as exc:
            wrong = 'failed'
            collectors._dbg(f'api {name}: HTTP {exc.code}')
        except OSError:
            wrong = 'offline'
        except Exception as exc:                        # an answer of another shape; its text could hold anything
            wrong = 'failed'
            collectors._dbg(f'api {name}: {type(exc).__name__}')
        with self._lock:
            if self.busy.get(name) is not mark:         # disconnected meanwhile
                return
            if found and key:
                try:
                    self._drop(name)                     # over an old one the library would keep a copy of it
                    _ring().set_password(RING + name, name, seal(name, key))
                except Exception as exc:
                    found, wrong = None, 'store'
                    collectors._dbg(f'api {name}: key not kept: {type(exc).__name__}')
            said, slot = (self.missed, (name, this)) if this else (self.failed, name)
            said.pop(slot, None)
            if wrong:
                said[slot] = wrong
                del self.busy[name]
                self.version += 1
                return
            old = {} if key else self.data.get(name, {})             # another key may be another organization
            first = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
            days = dict(old.get('days', {}))
            for day, row in found['days'].items():
                before = days.get(day, {}).get('by')     # who spent it could not be read this time
                days[day] = {**row, 'by': {**before, **row.get('by', {})}} if before else row
            days = {k: v for k, v in days.items() if k >= first}
            ids = {who for row in days.values() for part in row.get('by', {}).values() for who in part}
            names = {**old.get('names', {}), **{k: v for k, v in (found.get('names') or {}).items() if v}}
            kept = {'days': days, 'names': {k: v for k, v in names.items() if k in ids}}
            if this:
                self.data[name] = {**old, **kept, 'read': {**(old.get('read') or {}), this: time.time()}}
            else:
                own = {k: self.data.get(name, {}).get(k) for k in ('budget', 'floor', 'label')}
                if key and label.strip():
                    own['label'] = self._label(name, label)
                sums = {**(old.get('months') or {}), **dict([found['month']] if found.get('month') else [])}
                since = old.get('since') or min([*days, (datetime.now(timezone.utc).date() - timedelta(days=30)).isoformat()])
                self.data[name] = {**found, 'at': time.time(), **own, **kept, 'since': since, 'read': old.get('read') or {},
                                   'months': {k: v for k, v in sums.items() if k >= first[:7]}}
            self._save()
            del self.busy[name]
            self.version += 1

    @staticmethod
    def _no_key():
        raise Refused

    @staticmethod
    def kept(name):
        """Whether a key is in the Credential Manager, also one whose readings are lost."""
        try:
            return _ring().get_password(RING + name, name) is not None
        except Exception:
            return False

    @staticmethod
    def _drop(name):
        if _ring().get_password(RING + name, name) is not None:
            _ring().delete_password(RING + name, name)

    def disconnect(self, name):
        """Forget the key and the readings. False if Windows would not delete the key."""
        with self._lock:
            self.busy.pop(name, None)
            self.failed.pop(name, None)
            try:
                self._drop(name)
            except Exception as exc:
                collectors._dbg(f'api {name}: key not deleted: {type(exc).__name__}')
                self.failed[name] = 'store'
                self.version += 1
                return False
            self.data.pop(name, None)
            self.missed = {k: v for k, v in self.missed.items() if k[0] != name}
            self.asked = {k: v for k, v in self.asked.items() if k != name and k[0] != name}
            self._save()
            return True

    def budget(self, name, amount, what='budget'):
        """Keep what the user entered: the 'budget', or the 'floor' under which the balance is low."""
        with self._lock:
            self.data[name][what] = amount
            self._save()


def floor(row):
    """The balance under which the user is warned; 0 is never. Five points are nothing, so Poe starts without one."""
    return (0 if row.get('currency') == POINTS else FLOOR) if row.get('floor') is None else row['floor']


def low(row):
    """Whether the balance is under the floor, in every currency there is. None without a balance or a floor."""
    if row.get('balance') is None or not floor(row):
        return None
    return all(held < floor(row) for held in (row['balance'], *(part[0] for part in row.get('others', ()))))


def told(row, day):
    """Whether the provider has told about a day, so that no costs means none: it is in the days, or it was over
    when the reading ends. Without an end, the day before the reading can still be missing."""
    until = row.get('until') or (row.get('at') or 0) - 86400
    return day.isoformat() in row['days'] or datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() + 86400 <= until


def _holds(row, today):
    """Whether the limit that was read is still the one of today: a new month, week or day starts it afresh."""
    if not row.get('at'):
        return True
    read, span = datetime.fromtimestamp(row['at'], timezone.utc).date(), row.get('reset')
    if not row.get('daily', True):                       # these tell about a month
        if row.get('month'):
            return row['month'][0] == today.isoformat()[:7]
        span = 'monthly'
    return {'daily': read == today, 'weekly': read.isocalendar()[:2] == today.isocalendar()[:2],
            'monthly': (read.year, read.month) == (today.year, today.month)}.get(span, True)


def used(row, today=None):
    """How much of the budget or the limit is used, in percent. None when there is none."""
    now = month(row, today)
    part = now['used'] / now['limit'] * 100 if now['limit'] else now['percent']
    return None if part is None else max(0, part)


def split(row, this, what):
    """Who spent how much in a month, the most first: [(name, cost, 0)]. `what`: 'workspace', 'key' or 'person'.
    '' is what the provider assigns to nobody, None (the last) what the costs hold beyond this: the breakdown is
    asked for apart and can be older. Empty where it tells nothing."""
    sums, names = {}, row.get('names') or {}
    for day, found in row['days'].items():
        if day[:7] == this:
            for who, cost in found.get('by', {}).get(what, {}).items():
                sums[who] = sums.get(who, 0) + cost
    if not any(sums):
        return []
    found = sorted(((names.get(who) or who, cost, 0) for who, cost in sums.items() if cost), key=lambda x: (-x[1], x[0]))
    rest = sum(v['cost'] for k, v in row['days'].items() if k[:7] == this) - sum(sums.values())
    return found + [(None, rest, 0)] * (rest >= .005)


def month(row, today=None, past=False):
    """What the view shows of this month: {'cost', 'today', 'tokens', 'models': [(name, cost, tokens)], 'used', 'limit',
    'percent'}.
    None is what the provider does not tell. `past`: `today` is in an earlier month, for which the provider's limit says nothing."""
    today = today or datetime.now(timezone.utc).date()
    this = today.isoformat()[:7]
    days = [v for k, v in row['days'].items() if k[:7] == this]
    models = {}
    for day in days:
        for name, (cost, tokens) in day['models'].items():
            a, b = models.get(name, (0, 0))
            models[name] = a + cost, b + tokens
    first = today.replace(day=1)
    daily = row.get('daily', True) and bool(days or this in (row.get('read') or {}) or told(row, first)
                                            and not (past and (row.get('since') or '') > first.isoformat()))
    cost = sum(day['cost'] for day in days) if daily else None
    if row.get('month') and row['month'][0] == this:
        cost = max(cost or 0, row['month'][1])
        models = models or row.get('lines') or {}
    elif this in (row.get('months') or {}):
        cost = max(cost or 0, row['months'][this])
    out = {'cost': cost, 'today': row['days'].get(today.isoformat(), {}).get('cost'),
           'tokens': [sum(day['tokens'][i] for day in days) if daily else None for i in range(3)],
           'models': sorted(((k, *v) for k, v in models.items() if any(v)), key=lambda x: (-x[1], -x[2], x[0])),
           'used': None, 'limit': None, 'percent': None}
    holds = not past and _holds(row, today)
    if row.get('budget') and cost is not None:           # the user's own number before the provider's
        out.update(used=cost, limit=row['budget'])
    elif row.get('limit') and holds:
        out.update(used=row['limit'] - row['left'], limit=row['limit'])
    if holds:
        out['percent'] = row.get('percent')
    return out
