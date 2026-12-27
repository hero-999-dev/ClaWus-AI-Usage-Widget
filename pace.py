"""Pace of a limit and the moments worth a message. Pure functions, no clock and no UI."""
import calendar
import datetime

from language import tr

LEVELS = (80, 95)            # percent used that are announced, unless the user chose others
CHOICES = (50, 60, 70, 80, 90, 95)
RENEWED = 10                 # points below the lowest level that count as available again


def window_start(period, reset):
    """When the window that ends at `reset` began."""
    if period == 'h5':
        return reset - datetime.timedelta(hours=5)
    if period == 'week':
        return reset - datetime.timedelta(days=7)
    y, m = (reset.year, reset.month - 1) if reset.month > 1 else (reset.year - 1, 12)
    return reset.replace(year=y, month=m, day=min(reset.day, calendar.monthrange(y, m)[1]))


def pace(period, pct, reset, now):
    """(share of the window that has passed 0..1, when the limit runs out at this pace).

    The second value is None if the limit lasts until its reset, is used up already, or if it is
    too early to tell (less than a tenth of the window or of the limit). (None, None) without a reset.
    """
    if reset is None or pct is None:
        return None, None
    start = window_start(period, reset)
    passed = (now - start) / (reset - start)
    if not 0 <= passed <= 1:
        return None, None
    if passed < .1 or not 10 <= pct < 100:
        return passed, None
    out = now + (now - start) * ((100 - pct) / pct)
    return passed, out if out < reset else None


def is_quiet(hour, start, end):
    """Whether `hour` lies in the quiet hours from `start` up to `end` (full hours, over midnight too)."""
    return start <= hour < end if start < end else hour >= start or hour < end


def alert(told, pct, levels=LEVELS):
    """(level to remember, what to announce). `told` is the level announced before, None at the first
    reading: that one is only remembered. What: a level, 'renewed' or None."""
    level = max((n for n in levels if pct >= n), default=0)
    if told is None:
        return level, None
    if level > told:
        return level, level
    if told and pct <= min(levels) - RENEWED:
        return 0, 'renewed'
    if level and pct <= told - RENEWED:
        return level, None
    return told, None


def explain(passed, pct, empty='', left=False):
    """The note for a bar with a line on it, in plain sentences: the limit, the line, what to expect."""
    time_, used = round(passed * 100), round(pct)
    if left:
        lines = [tr('You have {}% of this limit left.', max(0, 100 - used)),
                 tr('The line is the time: {}% is left until the reset.', 100 - time_)]
    else:
        lines = [tr('You have used {}% of this limit.', used), tr('The line is the time: {}% has passed.', time_)]
    if used >= 100:
        lines.append(tr('You can use it again after the reset.'))
    elif empty:
        lines.append(tr('At this speed, your limit runs out at about {}.', empty))
    elif passed < .1:
        lines.append(tr('It is too early to say how long it will last.'))
    else:
        lines.append(tr('At this speed, your limit lasts until the reset.'))
    return '\n'.join(lines)
