"""What Grok, GLM (z.ai), Kimi Code and MiniMax say about a plan's limits, turned into ClaWus' three windows.

Every function takes the decoded answer and returns {'h5'|'week'|'month': {pct, reset, ...}, 'na': [...]}, with the
plan's name when the answer has it. None: nothing in it was understood, which is not the same as 0 % used.
"""
import time
from datetime import datetime, timezone

from office_bridge import PERIODS, number, stamp

NO_PLAN = {'na': ['h5', 'week'], 'month': {'na': True, 'note': 'no limits on this plan'}}
SIGNED_OUT = {'signed_out': True}
MINUTES = {300: 'h5', 7 * 1440: 'week', 30 * 1440: 'month'}


def _row(pct, reset=None, longest=None, **more):
    """reset: seconds, milliseconds or ISO. One further ahead than `longest` seconds is no reset of this window."""
    ends = stamp(reset) if reset else None
    if ends and longest and ends / 1000 > time.time() + longest + 60:
        ends = None
    return dict(pct=min(100.0, max(0.0, pct)),
                reset=datetime.fromtimestamp(ends / 1000, timezone.utc).isoformat() if ends else None, **more)


def _done(out, plan=None):
    if not out:
        return None
    out['na'] = [w for w in PERIODS if w not in out]
    if isinstance(plan, str) and plan.strip():
        out['plan'] = plan.strip()[:24]
    return out


def _dicts(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def grok(data):
    """`grok usage --json`: one limit, of a week or a month."""
    if not isinstance(data, dict) or data.get('status') != 'ok':
        return None
    slot, used = {'weekly': 'week', 'monthly': 'month'}.get(data.get('period')), number(data.get('usedPercent'))
    return _done({slot: _row(used, data.get('resetsAt'))} if slot and used is not None and used >= 0 else {}, data.get('plan'))


def glm(data):
    """z.ai answers 200 for everything; `code` says what it was."""
    if not isinstance(data, dict):
        return None
    if data.get('success') is not True:
        if data.get('code') in (401, 1000, 1001, 1002, 1003, 1004):
            return SIGNED_OUT
        return NO_PLAN if 'coding plan' in str(data.get('msg')).lower() else None
    body, out = data.get('data') if isinstance(data.get('data'), dict) else {}, {}
    for limit in _dicts(body.get('limits')):
        cap, used, left = (number(limit.get(k)) for k in ('usage', 'currentValue', 'remaining'))
        pct = number(limit.get('percentage'))
        if cap and cap > 0 and (used is not None or left is not None):       # finer than the whole percent beside them
            used = used if used is not None else cap - left
            pct = 100 * used / cap
        if pct is None or pct < 0:
            continue
        if limit.get('type') in ('TOKENS_LIMIT', 'CREDIT_LIMIT'):
            unit, count = {1: 1440, 3: 60, 5: 1, 6: 7 * 1440}.get(limit.get('unit')), number(limit.get('number'))
            slot = MINUTES.get(unit * count) if unit and count else None
            if slot and slot not in out:
                out[slot] = _row(pct, limit.get('nextResetTime'), 5 * 3600 if slot == 'h5' else None)
        elif limit.get('type') == 'TIME_LIMIT':                              # the calls of its MCP tools, by the month
            out.setdefault('tools', _row(pct, limit.get('nextResetTime'), label='MCP', period='month',
                                         **({'count': (used, cap)} if cap and used is not None and 0 <= used <= cap else {})))
    tools = out.pop('tools', None)
    if out and tools and 'month' not in out:
        out['month'] = tools
    return _done(out, next((body[k] for k in ('planName', 'plan', 'plan_type', 'packageName', 'level')
                            if isinstance(body.get(k), str) and body[k]), None))


_KIMI_PLANS = {'FREE': 'Adagio', 'TRIAL': 'Andante', 'BASIC': 'Moderato', 'INTERMEDIATE': 'Allegretto', 'ADVANCED': 'Allegro'}


def kimi(data):
    """Two forms of the answer are in use: `usages` with ratios, and `usage` (the week) beside `limits`."""
    if not isinstance(data, dict):
        return None
    out = {}
    new = data.get('usages') if isinstance(data.get('usages'), dict) else {}
    for slot, name, more in (('h5', 'limit_5h', {}), ('week', 'limit_7d', {}), ('month', 'limit_month_total', {}),
                             ('month', 'limit_month_code', {'label': 'Code'})):
        limit = new.get(name) if isinstance(new.get(name), dict) else {}
        used = number(limit.get('used_ratio'))
        if used is not None and used >= 0 and slot not in out:
            out[slot] = _row(100 * used, limit.get('reset_time'), **more)

    def older(slot, limit):
        cap, used, left = (number(limit.get(k)) for k in ('limit', 'used', 'remaining'))
        if used is None and cap is not None and left is not None:
            used = cap - left
        if slot and slot not in out and cap and cap > 0 and used is not None and used >= 0:
            out[slot] = _row(100 * used / cap, next((limit[k] for k in ('resetTime', 'resetAt', 'reset_time', 'reset_at')
                                                     if limit.get(k)), None))
    for limit in _dicts(data.get('limits')):
        window = limit.get('window') if isinstance(limit.get('window'), dict) else {}
        unit = {'TIME_UNIT_MINUTE': 1, 'TIME_UNIT_HOUR': 60, 'TIME_UNIT_DAY': 1440}.get(window.get('timeUnit'))
        length = number(window.get('duration'))
        if unit and length and isinstance(limit.get('detail'), dict):
            older(MINUTES.get(unit * length), limit['detail'])
    if isinstance(data.get('usage'), dict):
        older('week', data['usage'])
    user = data.get('user') if isinstance(data.get('user'), dict) else {}
    member = user.get('membership') if isinstance(user.get('membership'), dict) else {}
    level = str(member.get('level') or '').removeprefix('LEVEL_')
    return _done(out, _KIMI_PLANS.get(level) if member.get('version') in (None, 'GOODS_VERSION_V1') else None)


def _percent(value):
    return number(value.strip().removesuffix('%') if isinstance(value, str) else value)


def _minimax_used(row, kind):
    """Percent used of one window, 'unlimited', or None when the answer does not say."""
    used, whole, left = (_percent(row.get(f'current_{kind}_{k}')) for k in ('used_percent', 'total_percent', 'remaining_percent'))
    total, rest = (number(row.get(f'current_{kind}_{k}')) for k in ('total_count', 'usage_count'))      # `usage` is what is left
    if number(row.get(f'current_{kind}_status')) == 3 and not total and (left is None or left >= 100) and not used:
        return 'unlimited' if kind == 'weekly' else None
    if used is not None:
        return 100 * used / whole if whole and whole > 0 else used
    if left is not None:
        return 100 - left
    return 100 * (total - rest) / total if total and total > 0 and rest is not None else None


def minimax(data):
    """MiniMax answers 200 for everything; base_resp says what it was."""
    if not isinstance(data, dict):
        return None
    said = data.get('base_resp') if isinstance(data.get('base_resp'), dict) else {}
    if said.get('status_code') == 1004:
        return SIGNED_OUT
    if said.get('status_code') not in (None, 0):
        return None

    def first(row):                      # the limit of the text models; others are for pictures, speech and video
        name = str(row.get('model_name') or '').lower()
        return 0 if name == 'general' else 1 if name.startswith('minimax-m') or 'text' in name else 2
    rows = [row for row in _dicts(data.get('model_remains')) if first(row) < 2]
    for row in sorted(rows, key=first):
        out = {}
        for slot, kind, ends, longest in (('h5', 'interval', 'end_time', 5 * 3600), ('week', 'weekly', 'weekly_end_time', None)):
            used = _minimax_used(row, kind)
            if used == 'unlimited':
                out[slot] = {'na': True, 'note': 'unlimited'}
            elif used is not None:
                out[slot] = _row(used, row.get(ends), longest)
        if any('pct' in limit for limit in out.values()):
            return _done(out, data.get('current_subscribe_title'))
    return None
