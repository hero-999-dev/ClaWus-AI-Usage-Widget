"""Cursor DashboardService plan kullanim verisi icin saf ayristirici.

Ag, dosya, hesap veya dis arac erisimi yoktur; yalnizca verilen sozlugu isler.
Eksik veya gecersiz olcumler asla 0 sayilmaz.
"""
from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

__all__ = ['parse_cursor_plan']

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_SCOPES = (('auto', 'autoPercentUsed'), ('api', 'apiPercentUsed'))


def _num(value: Any) -> Optional[float]:
    """Sonlu sayi dondurur; eksik/gecersiz/tasan degerde None (asla 0 degil)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            num = float(value)
        elif isinstance(value, (str, Decimal)):
            text = str(value).strip()
            if len(text) > 128 or not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', text):
                return None
            exact = Decimal(text)
            num = float(exact)
            if not num and not exact.is_zero():
                return None
        else:
            return None
    except (OverflowError, ValueError, InvalidOperation):
        return None
    return num if math.isfinite(num) and math.copysign(1, num) > 0 else None


def _non_negative(value: Any) -> Optional[float]:
    num = _num(value)
    if num is None or num < 0:
        return None
    return num


def _reset(ms: Any) -> Optional[str]:
    """Epoch milisaniyesini UTC ISO dizgesine cevirir; gecersizse None."""
    num = _num(ms)
    if num is None or num <= 0 or not num.is_integer():
        return None
    try:
        moment = _EPOCH + timedelta(milliseconds=num)
    except (OverflowError, ValueError):
        return None
    return moment.isoformat(timespec='milliseconds' if moment.microsecond else 'seconds').replace('+00:00', 'Z')


def _pool(plan: dict) -> Optional[tuple]:
    """(harcanan USD, limit USD); turetilemiyorsa None.

    - limit eksik, gecersiz veya 0 ise None.
    - totalSpend hic yoksa (None) limit - remaining ile turetilir.
    - totalSpend var ama bozuksa None; remaining ile ezilmez.
    - Asim (spent > limit) kirpilmaz.
    """
    limit = _non_negative(plan.get('limit'))
    if limit is None or limit == 0:
        return None
    raw_spend = plan.get('totalSpend')
    if raw_spend is None:
        remaining = _non_negative(plan.get('remaining'))
        if remaining is None or remaining > limit:
            return None
        spent = limit - remaining
    else:
        spent = _non_negative(raw_spend)
        if spent is None:
            return None
    # Keep sub-cent precision if supplied. Never round a nonzero measurement to a false zero.
    if (spent and not spent / 100.0) or not limit / 100.0:
        return None
    return (spent / 100.0, limit / 100.0)


def parse_cursor_plan(data: Any) -> Optional[dict]:
    """DashboardService verisini {month:{pct,reset,pool},scoped:[...]} yapar.

    Toplam yuzde (planUsage.totalPercentUsed) eksik/gecersizse None doner.
    auto/api yuzdeleri gecersizse yalnizca ilgili scoped ogesi atlanir.
    """
    if not isinstance(data, dict) or data.get('enabled', True) is not True:
        return None
    plan = data.get('planUsage')
    if not isinstance(plan, dict):
        return None

    pct = _non_negative(plan.get('totalPercentUsed'))
    if pct is None:
        return None

    reset = _reset(data.get('billingCycleEnd'))
    if reset is None:
        reset = _reset(plan.get('billingCycleEnd'))

    scoped = []
    for scope, key in _SCOPES:
        scope_pct = _non_negative(plan.get(key))
        if scope_pct is not None:
            scoped.append({
                'period': 'month',
                'scope': scope,
                'pct': scope_pct,
                'reset': reset,
            })

    return {
        'month': {'pct': pct, 'reset': reset, 'pool': _pool(plan)},
        'scoped': scoped,
    }
