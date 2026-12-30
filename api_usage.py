"""What the API of a provider cost, asked from the provider with a key the user connects.

Apart from the tokens in token_usage: those are counted from logs on this computer and may be the same use.
The key is kept in the Windows Credential Manager, encrypted for this Windows user and only on this computer,
never in a file, a log or an error text. Every request is a GET that only reads. What is kept (clawus-api.json beside the program): costs, token counts and model
names per day, the balance, the limit and the user's own budget. Days are the provider's, in UTC.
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
FLOOR = 5.0                 # a balance below this gives a message, in the provider's currency
PAGES = 20                  # of one answer; more than this is not a report but a loop
RING = 'ClaWus API '        # before the provider's name: what the key is called in the Credential Manager


class Refused(Exception):
    """The provider does not accept the key, or not for its costs."""


def _get(url, headers):
    req = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'ClaWus', **headers})
    try:
        with collectors._response(req, 30) as answer:
            found = json.loads(answer.read(16_000_000))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise Refused from None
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
    return {'days': days, 'until': min(fresh, default=None)}


def _openai(key, first, today):
    base = 'https://api.openai.com/v1/organization/'
    headers = {'Authorization': f'Bearer {key}'}
    start = int(datetime(first.year, first.month, first.day, tzinfo=timezone.utc).timestamp())
    days = {}
    for what, group in (('costs', 'line_item'), ('usage/completions', 'model')):
        params = [('start_time', start), ('bucket_width', '1d'), ('limit', 31), ('group_by', group)]
        for page in _rows(base + what, params, headers, 'page'):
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
    return {'days': days}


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
             'xai': ('xAI', _xai, 'https://console.x.ai')}


def read(name, key, today=None):
    """The last 30 days, from the first day of the month at least. Claude and OpenAI allow 31 days at once."""
    today = today or datetime.now(timezone.utc).date()
    return PROVIDERS[name][1](key, today - timedelta(days=30), today)


def _ring():
    """The Credential Manager itself, whatever keyring is set up to use, and without copies on other computers."""
    from keyring.backends.Windows import WinVaultKeyring
    ring = WinVaultKeyring()
    ring.persist = 'local machine'                       # the library's own choice may roam in a company network
    return ring


class _Blob(ctypes.Structure):
    _fields_ = [('size', ctypes.c_uint32), ('data', ctypes.c_void_p)]


def _crypt(call, data, name):
    """Windows' own encryption (DPAPI): only this user on this computer can undo it, and only for the same provider."""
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


class Store:
    """The connected providers and their last readings: {name: {'days', 'at', 'until', 'limit', 'budget', ...}}."""

    def __init__(self, path=None):
        self.path = Path(path or Path(collectors._app_dir()) / 'clawus-api.json')
        self.version = 0
        self.busy = {}              # {name: the reading that counts}; an older one is dropped
        self.failed = {}            # {name: 'refused' | 'offline' | 'failed' | 'store'}
        self.asked = {}
        self._lock = threading.RLock()
        try:
            found = json.loads(self.path.read_text(encoding='utf-8'))
            self.data = {k: v for k, v in found.items() if k in PROVIDERS and isinstance(v, dict) and isinstance(v.get('days'), dict)}
        except (OSError, ValueError, AttributeError):
            self.data = {}

    def _save(self):
        part = self.path.with_suffix('.tmp')
        try:
            part.write_text(json.dumps(self.data), encoding='utf-8')
            os.replace(part, self.path)
        except OSError as exc:
            collectors._dbg(f'api: not saved: {type(exc).__name__}')
        self.version += 1

    def connect(self, name, key):
        """Try the key; it is kept only when the provider answers it."""
        key = key.strip()
        if not 16 <= len(key) <= 500 or not key.isascii() or not key.isprintable() or ' ' in key:
            self.failed[name] = 'refused'
            self.version += 1
        else:
            self._start(name, key)

    def refresh(self, asked=False):
        """Ask the connected providers whose reading is old, in the background."""
        now = time.time()
        for name, row in list(self.data.items()):
            last = max(self.asked.get(name, 0), row.get('at') or 0)
            if name not in self.busy and not 0 <= now - last < (AGAIN if asked else EVERY):
                self._start(name)

    def _start(self, name, key=None):
        with self._lock:
            mark = self.busy[name] = object()
            self.asked[name] = time.time()
            self.version += 1
        threading.Thread(target=self._read, args=(name, key, mark), daemon=True).start()

    def _read(self, name, key, mark):
        found, wrong = None, None
        try:
            found = read(name, key or unseal(name, _ring().get_password(RING + name, name) or self._no_key()))
        except Refused:
            wrong = 'refused'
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
            self.failed.pop(name, None)
            if wrong:
                self.failed[name] = wrong
                del self.busy[name]
                self.version += 1
                return
            old = {} if key else self.data.get(name, {})             # another key may be another organization
            first = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
            own = {k: self.data.get(name, {}).get(k) for k in ('budget', 'floor')}
            self.data[name] = {**found, 'at': time.time(), **own,
                               'days': {k: v for k, v in {**old.get('days', {}), **found['days']}.items() if k >= first}}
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
            self._save()
            return True

    def budget(self, name, amount, what='budget'):
        """Keep what the user entered: the 'budget', or the 'floor' under which the balance is low."""
        with self._lock:
            self.data[name][what] = amount
            self._save()


def floor(row):
    """The balance under which the user is warned; 0 is never."""
    return FLOOR if row.get('floor') is None else row['floor']


def low(row):
    """Whether the balance is under the floor, in every currency there is. None without a balance or a floor."""
    if row.get('balance') is None or not floor(row):
        return None
    return all(held < floor(row) for held in (row['balance'], *(part[0] for part in row.get('others', ()))))


def used(row, today=None):
    """How much of the budget or the limit is used, in percent. None when there is none."""
    now = month(row, today)
    part = now['used'] / now['limit'] * 100 if now['limit'] else row.get('percent')
    return None if part is None else max(0, part)


def month(row, today=None):
    """What the view shows of this month: {'cost', 'today', 'tokens', 'models': [(name, cost, tokens)], 'used', 'limit'}.
    None is what the provider does not tell."""
    today = today or datetime.now(timezone.utc).date()
    this = today.isoformat()[:7]
    days = [v for k, v in row['days'].items() if k[:7] == this]
    models = {}
    for day in days:
        for name, (cost, tokens) in day['models'].items():
            a, b = models.get(name, (0, 0))
            models[name] = a + cost, b + tokens
    daily = row.get('daily', True)
    cost = sum(day['cost'] for day in days) if daily else None
    if row.get('month') and row['month'][0] == this:
        cost = max(cost or 0, row['month'][1])
        models = models or row.get('lines') or {}
    out = {'cost': cost, 'today': row['days'].get(today.isoformat(), {}).get('cost'),
           'tokens': [sum(day['tokens'][i] for day in days) if daily else None for i in range(3)],
           'models': sorted(((k, *v) for k, v in models.items() if any(v)), key=lambda x: (-x[1], -x[2], x[0])),
           'used': None, 'limit': None}
    if row.get('budget') and cost is not None:           # the user's own number before the provider's
        out.update(used=cost, limit=row['budget'])
    elif row.get('limit'):
        out.update(used=row['limit'] - row['left'], limit=row['limit'])
    return out
