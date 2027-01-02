# -*- coding: utf-8 -*-
"""ClaWus 3.8.0 - AI Limit Widget  |  System tray dot + limit dashboard popup.

Shows rate-limit windows (5-hour, weekly, monthly) for Claude, Cursor,
ChatGPT/Codex, Cursor, Antigravity and Mistral: percent used, reset time and countdown,
refreshed continuously. Keeps the original ClaWus customizations: themes,
color-blindness filters. Times follow the zone and clock format of Windows.

Usage:  python widget.py
Deps :  pystray, Pillow  (see requirements.txt)
"""

import ctypes
import calendar
import json
import threading
import time
import datetime
import faulthandler
import sys
import traceback
import webbrowser
from pathlib import Path

if __name__ == '__main__' and sys.argv[1:2] == ['--count-tokens']:     # the counting process, no window
    import token_usage
    raise SystemExit(token_usage.work(*sys.argv[2:4]))

try:
    import tkinter as tk
    from tkinter import font as tkfont, ttk
except ImportError:
    raise SystemExit("tkinter is missing — reinstall Python and tick the 'tcl/tk' option.")

try:
    import pystray
    from PIL import Image, ImageDraw, ImageTk
except ImportError as _e:
    import tkinter.messagebox as _mb
    _mb.showerror("ClaWus — missing packages",
                  f"Required package not found: {_e}\n\npip install -r requirements.txt")
    raise SystemExit(1)

import api_usage
import collectors
import cli_login
import cursor_login
import language
import model_list
import office_bridge
import office_dashboard
import pace
import screens
import subscriptions
import token_chart
import token_usage
import updater
import copy
from language import tr

# Frozen (PyInstaller exe): keep settings.json beside the exe so they
# persist; fall back to the bundle dir for the bundled logo.
if getattr(sys, 'frozen', False):
    HERE = Path(sys.executable).parent
    _BUNDLE = Path(getattr(sys, '_MEIPASS', HERE))
else:
    HERE = Path(__file__).parent
    _BUNDLE = HERE

# ── Time: always the zone and the clock format of Windows ────────────────────
def local_offset():
    """Hours between UTC and the computer's own time, daylight saving included."""
    return datetime.datetime.now().astimezone().utcoffset().total_seconds() / 3600.0

def windows_24h():
    """True when Windows writes times as 14:30, False for 2:30 PM."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Control Panel\International') as k:
            return 'H' in winreg.QueryValueEx(k, 'sShortTime')[0]
    except (ImportError, OSError):
        return True

# ── Themes ────────────────────────────────────────────────────────────────────
# A theme is a background family plus three usage colours:
#   best = plenty left (green) · good = getting used (yellow) · avoid = nearly gone (red).
# Every theme works with both styles. _mk_colors() checks each text colour against the
# card and lifts or darkens it until it reads (WCAG 4.5:1), so no theme or filter can
# put dark text on a dark card.
THEMES = {
 'Dark': dict(
    bg='#0F172A', card='#1E293B', border='#334155', text='#F1F5F9', muted='#94A3B8',
    accent='#FA520F', accent2='#F5D300',
    best='#22C55E', good='#F59E0B', avoid='#EF4444'),
 'Light': dict(
    bg='#FDF4E7', card='#FFF8F0', border='#E8D8C4', text='#2D1F0E', muted='#8A6A4A',
    accent='#FA520F', accent2='#F5D300',
    best='#16A34A', good='#D97706', avoid='#DC2626'),
 'Mocha': dict(
    bg='#1E1E2E', card='#313244', border='#45475A', text='#CDD6F4', muted='#A6ADC8',
    accent='#FA520F', accent2='#F5D300',
    best='#A6E3A1', good='#F9E2AF', avoid='#F38BA8'),
 'Macchiato': dict(
    bg='#0B1E2D', card='#112638', border='#1E3F57', text='#D4EAF7', muted='#6FA8C8',
    accent='#FA520F', accent2='#F5D300',
    best='#34D399', good='#FB923C', avoid='#F87171'),
 'Frappe': dict(
    bg='#303446', card='#414559', border='#51576D', text='#C6D0F5', muted='#A5ADCE',
    accent='#FA520F', accent2='#F5D300',
    best='#A6D189', good='#E5C890', avoid='#E78284'),
 'Latte': dict(
    bg='#EFF1F5', card='#FFFFFF', border='#CCD0DA', text='#4C4F69', muted='#6C6F85',
    accent='#FA520F', accent2='#F5D300',
    best='#40A02B', good='#DF8E1D', avoid='#D20F39'),
}
THEME_NAMES = list(THEMES)
# names used 2026-11-14 … 2026-12-23 and the removed Mistral theme: their settings.json files still load
OLD_THEMES = {'Mistral': 'Dark', 'Mistral Black': 'Dark', 'Navy': 'Dark', 'Slate': 'Frappe',
              'Purple': 'Mocha', 'Ocean': 'Macchiato', 'Cream': 'Light', 'White': 'Latte'}

# ── Styles ────────────────────────────────────────────────────────────────────
# Only the shape changes; colours come from the theme.
#   Pixel   : Consolas, block bars, 2 px borders.
#   Classic : Segoe UI, smooth bars, 1 px borders.
STYLES = ['Pixel', 'Classic']

# ── Color filters (colour-blindness) ──────────────────────────────────────────
# "Weak ..." swaps the three usage colours (bars, percentages, dots) for ones that eye type can tell
# apart, and the orange and yellow of the title, the switch and the plan names with them (to a weak eye
# that orange is the red of a full limit). The token chart has its own set per filter
# (token_chart.SERVICE_COLORS). The usage colours are chosen for each theme: as light and as strong as the theme's own, at least 4.5 : 1 on its
# card, and still blue or green / yellow / red. tests/test_widget.py checks them with a
# colour-blindness simulation. Grayscale and High contrast change the whole popup.
FILTERS = {
 'Off': None,
 'Weak green': {
  'Dark': ('#42A3FD', '#EEC027', '#F15F63'),
  'Light': ('#146DB7', '#886E1F', '#900000'),
  'Mocha': ('#8CC3FC', '#FBE5A9', '#FA8978'),
  'Macchiato': ('#5BABFA', '#EEC027', '#E86A59'),
  'Frappe': ('#8CC3FC', '#FEEEC1', '#F6A78F'),
  'Latte': ('#1F74BF', '#886E1F', '#900000'),
 },
 'Weak red': {
  'Dark': ('#42A3FD', '#E6B816', '#F1624F'),
  'Light': ('#146DB7', '#886E1F', '#BA0329'),
  'Mocha': ('#8CC3FC', '#FBE5A9', '#F09080'),
  'Macchiato': ('#5BABFA', '#E6B816', '#F17260'),
  'Frappe': ('#8CC3FC', '#FBE5A9', '#F6A78F'),
  'Latte': ('#1F74BF', '#886E1F', '#BA0329'),
 },
 'Weak blue': {
  'Dark': ('#00C75C', '#E6B816', '#F15F67'),
  'Light': ('#0E803B', '#936823', '#DD1A3E'),
  'Mocha': ('#7AE7BA', '#FBE5A9', '#F08E8E'),
  'Macchiato': ('#16D59C', '#E6B816', '#FA676E'),
  'Frappe': ('#7CD2AE', '#F6E5B9', '#F8A4A3'),
  'Latte': ('#1C8742', '#886E1F', '#D40237'),
 },
 # no hue anywhere: usage reads as quiet → loud
 'Grayscale': dict(gray=True),
 # black or white behind strong text and frames; blue / yellow / red stay apart for every eye type
 'High contrast': dict(dark=('#40C4FF', '#FFF033', '#FF8A5C'), light=('#0050E0', '#8F6B00', '#900000'), strong=True),
}
OLD_FILTERS = {'None': 'Off', 'Deuteranopia (green-weak)': 'Weak green', 'Weak green (deutan)': 'Weak green',
               'Protanopia (red-weak)': 'Weak red', 'Weak red (protan)': 'Weak red',
               'Tritanopia (blue-yellow)': 'Weak blue', 'Weak blue (tritan)': 'Weak blue',
               'Grayscale Inverted': 'Grayscale'}

# Hover help for the settings row.
SETTING_HELP = {
    'Language': 'The language of ClaWus',
    'Startup': 'Start ClaWus when Windows starts',
    'Style': 'The shape of the popup.\nPixel: mono font, block bars.\nClassic: Segoe UI, smooth bars.',
    'Theme': 'The colours of the popup. Every theme works with both styles.\n'
             'Dark: Dark, Mocha, Macchiato, Frappe.  Light: Light, Latte.',
    'Subscriptions': 'What your subscriptions cost per month, and what you have paid so far.',
    'Limits': 'What the bars and percentages show.\nUsed: how much is spent.\nLeft: how much remains.\n'
              'The colours mean the same in both.',
    'Filter': 'For colour-blind eyes: changes the colours of the limits\n'
                    'and of the token chart to ones you can tell apart.\n'
                    'Weak green = deuteranopia, weak red = protanopia, weak blue = tritanopia.\n'
                    'Grayscale: no colour at all.  High contrast: brighter text and colours.',
}


def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _lum(h):
    def ch(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = _rgb(h)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def _gray(h):
    """The grey that is as bright as the colour."""
    v = _lum(h)
    v = round(255 * (v * 12.92 if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055))
    return '#%02X%02X%02X' % (v, v, v)


def contrast(a, b):
    """WCAG contrast ratio of two '#rrggbb' colours (1 … 21)."""
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def is_dark(bg):
    return _lum(bg) < 0.18


def readable(fg, bg, need=4.5):
    """fg, moved towards white (dark bg) or black (light bg) just far enough to reach
    `need` contrast on bg. The hue stays, so a green stays a green."""
    if contrast(fg, bg) >= need:
        return fg
    target = (255, 255, 255) if is_dark(bg) else (0, 0, 0)
    src = _rgb(fg)
    for step in range(1, 41):
        t = step / 40
        c = '#%02x%02x%02x' % tuple(round(s + (d - s) * t) for s, d in zip(src, target))
        if contrast(c, bg) >= need:
            return c
    return '#%02x%02x%02x' % target


def text_on(bg):
    """Black or white, whichever reads better on a filled button of colour bg."""
    return '#000000' if contrast('#000000', bg) >= contrast('#FFFFFF', bg) else '#FFFFFF'


def theme_colors(theme, cf):
    """The final colour set for a theme + filter: every text colour checked on the card."""
    theme = OLD_THEMES.get(theme, theme)
    theme = theme if theme in THEMES else 'Dark'
    C = dict(THEMES[theme])
    f = FILTERS.get(OLD_FILTERS.get(cf, cf)) or {}
    dark = is_dark(C['card'])
    if f.get('gray'):
        for k in ('bg', 'card', 'border', 'text', 'muted'):
            C[k] = _gray(C[k])
        if dark:
            low = int(readable('#808080', C['card'])[1:3], 16)      # the quietest grey that still reads
            mid = (low + 255) // 2
            C.update(best='#%02X%02X%02X' % ((low,) * 3), good='#%02X%02X%02X' % ((mid,) * 3), avoid='#FFFFFF')
        else:
            C.update(best='#767676', good='#404040', avoid='#000000')
        C['accent'] = C['accent2'] = C['text']
    else:
        C.update(zip(('best', 'good', 'avoid'), f.get(theme) or f.get('dark' if dark else 'light', ())))
        if f:
            C['accent'], C['accent2'] = C['best'], C['good']
    if f.get('strong'):
        C['bg'] = C['card'] = '#000000' if dark else '#FFFFFF'
        C['text'] = '#FFFFFF' if dark else '#000000'
        C['muted'] = C['text']
        C['border'] = '#8A8A8A' if dark else '#555555'
        C['accent'] = readable(C['accent'], C['card'], 7)
        C['track'] = '#000000' if dark else '#FFFFFF'
    C.setdefault('track', C['border'])                    # the empty part of a bar
    for k in ('text', 'muted', 'accent', 'accent2', 'best', 'good', 'avoid'):
        C[k] = readable(C[k], C['card'])
    C['on_accent'] = text_on(C['accent'])
    C['on_border'] = readable(C['text'], C['border'])     # unselected buttons
    _keep_roles_apart(C)
    C['edge'] = C['border'] if f.get('strong') else C['track']      # the frame around a bar
    for st in ('best', 'good', 'avoid'):
        C[f'{st}_dot'] = C[f'{st}_hi'] = C[st]
    return C


def chart_colors(C, cf):
    """{service: (input, output)} for the token chart, for the colours of theme_colors(theme, cf)."""
    cf = OLD_FILTERS.get(cf, cf)
    base = token_chart.service_colors(is_dark(C['card']), cf if cf in FILTERS else 'Off')
    return {k: token_chart.series_colors(c, C, contrast, _rgb) for k, c in base.items()}


# what a widget can be coloured with; App._recolor swaps these in place
_COLOR_OPTS = ('bg', 'fg', 'activebackground', 'activeforeground', 'highlightbackground',
               'highlightcolor', 'selectcolor')
_ROLES = ('bg', 'card', 'border', 'text', 'muted', 'accent', 'accent2',
          'best', 'good', 'avoid', 'on_accent', 'on_border', 'track')


def _keep_roles_apart(C):
    """Give every colour role its own hex value (e.g. a theme's accent2 = its yellow), moving a
    clash one unit at a time (invisible; light colours down, dark ones up, so it never sticks
    at #FFFFFF or #000000). Lets a theme change recolour the open popup by value, without a
    rebuild."""
    used = set()
    for k in _ROLES:
        v = C[k].upper()
        if v in used:
            r, g, b = _rgb(v)
            step = -1 if _lum(v) > 0.5 else 1
            while v in used:
                b = min(255, max(0, b + step))
                if b in (0, 255):
                    g = min(255, max(0, g + step))
                v = '#%02X%02X%02X' % (r, g, b)
        used.add(v)
        C[k] = v

# ── Services ─────────────────────────────────────────────────────────────────
SERVICES = {
    'claude':  dict(name='Claude', plans=('Pro', 'Max 5x', 'Max 20x'), default_plan='Pro'),
    'codex':   dict(name='ChatGPT / Codex', plans=('Plus', 'Pro'), default_plan='Plus'),
    'cursor':  dict(name='Cursor', plans=('Pro', 'Ultra'), default_plan='Pro'),
    'mistral': dict(name='Mistral', plans=('Free', 'EDU', 'Pro'), default_plan='Free'),
    'antigravity': dict(name='Antigravity', plans=('Free', 'Pro', 'Ultra'), default_plan='Free'),
    'copilot': dict(name='Copilot', plans=(), default_plan=''),          # it does not say which plan
    'opencode': dict(name='OpenCode', plans=(), default_plan=''),
    'hermes': dict(name='Hermes', plans=(), default_plan=''),
    'grok': dict(name='Grok', plans=(), default_plan=''),
    'glm': dict(name='GLM', plans=(), default_plan=''),
    'kimi': dict(name='Kimi Code', plans=(), default_plan=''),
    'minimax': dict(name='MiniMax', plans=(), default_plan=''),
}
# A service ClaWus cannot read, added by hand under a name of the user's choice. Its key is 'own-1', …
# and it joins SERVICES when the settings are loaded or when it is saved.
OWN = dict(name='', plans=(), default_plan='')

def is_own(key):
    return key.startswith('own-')

# Another account of a service: 'claude-2', … with a name and a sign-in of its own (collectors.SEVERAL, ACCOUNTS).
base = collectors.base

def is_account(key):
    return base(key) != key

def add_account(key, name):
    """Its card follows those of the same service."""
    SERVICES[key] = dict(SERVICES[base(key)], name=name)
    first = [k for k in SERVICES if not is_account(k)]
    rows = sorted(SERVICES.items(), key=lambda row: (first.index(base(row[0])), len(row[0]), row[0]))
    SERVICES.clear()
    SERVICES.update(rows)

# Per-service row-label overrides (services whose real windows differ).
# third row = a model's own weekly limit where the service has no monthly one
ROW_LABELS = {'claude': {'month': 'Fable'}, 'antigravity': {'month': '3P week'}}
WINDOWS = [('h5', '5h'), ('week', 'Weekly'), ('month', 'Monthly')]
# windows a plan does not have; a live reading for one still shows it
NO_WINDOW = {('codex', 'Pro'): ('h5',), ('copilot', ''): ('h5', 'week'), ('grok', ''): ('h5',), ('minimax', ''): ('month',),
             **{('mistral', plan): ('h5', 'week') for plan in SERVICES['mistral']['plans']}}


def plan_windows(key, plan):
    return [(w, label) for w, label in WINDOWS if w not in NO_WINDOW.get((base(key), plan), ())]


def theme_title(win, C):
    """Windows' own title bar in the theme's colours (Windows 11; elsewhere nothing changes)."""
    if sys.platform != 'win32':
        return
    import ctypes
    from ctypes import wintypes
    def ref(color):
        r, g, b = _rgb(color)
        return r | g << 8 | b << 16
    win.update_idletasks()
    hwnd = wintypes.HWND(ctypes.windll.user32.GetParent(win.winfo_id()))
    dark = sum(_rgb(C['card'])) < 384
    # 3: no opening animation, 20: dark buttons, 34-36: border, caption and text
    for attribute, value in ((3, 1), (20, int(dark)), (34, ref(C['border'])), (35, ref(C['card'])), (36, ref(C['text']))):
        data = ctypes.c_int(value)
        try:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(data), 4)
        except (OSError, AttributeError):
            return

def reveal(win):
    """Show a finished window in one piece: Windows paints a new one widget by widget, so let it do
    that unseen."""
    win.attributes('-alpha', 0)
    win.deiconify()
    win.update()
    if win.winfo_exists():
        win.attributes('-alpha', 1)
        win.grab_set()
        win.focus_force()       # focus_set alone can leave the window inactive: its first click is lost

# ── Settings ──────────────────────────────────────────────────────────────────
DEFAULTS = dict(style='Pixel', theme='Dark', cf='Off', startup=False, show='used', alerts=True, icon='all',
                levels=pace.LEVELS, quiet=False, quiet_from=22, quiet_to=8, use='', parked=(), region='')
# `use`: which cards the user wants; '' until they say so. `parked`: the services that 'api' switched off.
USES = {'plans': 'Subscriptions', 'api': 'API', 'both': 'Both'}
# settings that no longer exist (removed 2026-12-23), left out when an older file is loaded
OLD_SETTINGS = ('tz_label', 'season')

def _default_service_cfg(key):
    cfg = dict(enabled=True, mode='manual' if is_own(key) else 'auto',
               plan=SERVICES.get(base(key), OWN)['default_plan'], manual={})
    for w, _ in WINDOWS:
        cfg['manual'][w] = dict(pct=0, reset='')
    return cfg

# Their tokens were counted before they had a card: `count` goes on with that until the user has shown the card once.
LATER = ('opencode', 'hermes')
NEWER = ('grok', *collectors.KEYED)          # came with 3.4.0; ClaWus does not count their tokens

SCHEMA = 5      # bump to force service defaults to be rebuilt on upgrade

def this_computer():
    """A mark for this Windows account, so that a copied folder notices it is somewhere new."""
    import hashlib
    import platform
    return hashlib.sha256(f'{platform.node()}|{Path.home()}'.encode()).hexdigest()[:16]

def load_cfg():
    d = {}
    try:
        with open(HERE / 'settings.json', encoding='utf-8') as f:
            d = json.load(f)
    except Exception:
        pass
    s = {**DEFAULTS, **{k: v for k, v in d.items() if k not in ('services', 'computer', 'schema') and k not in OLD_SETTINGS}}
    if s.get('style') not in STYLES:
        s['style'] = 'Pixel'
    s['theme'] = OLD_THEMES.get(s['theme'], s['theme'])
    if s['theme'] not in THEMES:
        s['theme'] = DEFAULTS['theme']
    s['cf'] = OLD_FILTERS.get(s['cf'], s['cf'])
    if s['cf'] not in FILTERS:
        s['cf'] = DEFAULTS['cf']
    if s['show'] not in ('used', 'left'):
        s['show'] = DEFAULTS['show']
    levels = s['levels'] if isinstance(s['levels'], (list, tuple)) else ()
    s['levels'] = [n for n in pace.CHOICES if n in levels] or list(DEFAULTS['levels'])
    hours = s['quiet_from'], s['quiet_to']
    if any(type(n) is not int or not 0 <= n < 24 for n in hours) or hours[0] == hours[1]:
        s['quiet_from'], s['quiet_to'] = DEFAULTS['quiet_from'], DEFAULTS['quiet_to']
    if s.get('lang') not in language.NAMES:
        s['lang'] = language.system()
    language.use(s['lang'])
    s['tz_off'], s['use24'] = local_offset(), windows_24h()
    svc = d.get('services') if d.get('schema') == SCHEMA else None
    svc = svc or {}
    # new here: no settings yet, or a folder copied from another computer. None: not marked yet.
    mark = d.get('computer')
    s['new_here'] = True if not (HERE / 'settings.json').exists() else mark and mark != this_computer()
    for k in [k for k in SERVICES if is_own(k) or is_account(k)]:
        del SERVICES[k]
    collectors.ACCOUNTS.clear()
    for k, cfg in svc.items():
        if is_own(k) and isinstance(cfg, dict) and cfg.get('name'):
            SERVICES[k] = dict(OWN, name=str(cfg['name']))
        elif is_account(k) and not s['new_here'] and isinstance(cfg, dict) and cfg.get('name') \
                and (base(k) not in collectors.FOLDERS or isinstance(cfg.get('folder'), str) and cfg['folder']):
            add_account(k, str(cfg['name']))         # a folder or sign-in of another computer means nothing here
    if s['new_here']:                    # start with the services that are signed in on this computer
        found = collectors.installed()
        svc = {k: cfg for k, cfg in svc.items() if is_own(k)}
        svc.update({k: dict(enabled=found.get(k) == 'login') for k in SERVICES if not is_own(k)})
        s['startup'] = False
        for k in LATER:
            svc[k]['count'] = not svc[k]['enabled']
    else:                                # came with 2.22.0, 3.3.0 and 3.4.0: found under Add, not put between the user's cards
        svc = {**{k: dict(enabled=False) for k in ('copilot', *NEWER)}, **{k: dict(enabled=False, count=True) for k in LATER}, **svc}
    s['services'] = {k: {**_default_service_cfg(k), **(svc.get(k) or {})}
                     for k in SERVICES}
    parked = s['parked'] if isinstance(s['parked'], (list, tuple)) else ()
    s['parked'] = [k for k in SERVICES if k in parked]
    if s['new_here']:                    # asked again here; the services added by hand came along
        for k in s['parked']:
            s['services'][k]['enabled'] = s['services'][k]['enabled'] or is_own(k)
        s['use'], s['parked'] = '', []
    rates = s.get('rates')
    if not isinstance(rates, dict) or not all(type(n) in (int, float) and n > 0 for n in rates.values()):
        s.pop('rates', None)
    if s['region'] not in subscriptions.REGIONS:
        s['region'] = subscriptions.system_region()
    if s['use'] not in ('', *USES):
        s['use'] = ''
    if s['icon'] not in ('all', *SERVICES, *('api:' + k for k in api_usage.NAMES)):
        s['icon'] = DEFAULTS['icon']
    for k in SERVICES:
        s['services'][k].pop('limits', None)      # estimated limits, used until 2.4.1
        s['services'][k].setdefault('manual', {})
        for w, _ in WINDOWS:
            s['services'][k]['manual'].setdefault(w, dict(pct=0, reset=''))
    for k in [k for k in SERVICES if base(k) in collectors.FOLDERS or is_account(k)]:
        folder = s['services'][k].get('folder')
        s['services'][k]['folder'] = folder = folder if isinstance(folder, str) else ''
        collectors.use_folder(k, folder)
    # Claude: the plan from Claude Code's local config (~/.claude.json).
    try:
        plan = collectors.claude_plan_info()
        if plan in SERVICES['claude']['plans']:
            s['services']['claude']['plan'] = plan
        for k in [k for k in SERVICES if is_account(k) and base(k) == 'claude']:
            s['services'][k]['plan'] = collectors.claude_plan_info(k, s['services'][k]['plan'])
    except Exception:
        pass
    return s

def save_cfg(s):
    try:
        out = {k: v for k, v in s.items() if k not in ('tz_off', 'use24', 'new_here')}
        out['schema'], out['computer'] = SCHEMA, this_computer()
        # Replace atomically so concurrent read-only meter refreshes see a complete file.
        office_bridge.atomic_json(HERE / 'settings.json', out)
        return True
    except Exception as exc:
        collectors._dbg('settings: ' + type(exc).__name__)
        return False

# ── Registry startup ─────────────────────────────────────────────────────────
def set_startup(enable):
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\CurrentVersion\Run', 0,
            winreg.KEY_SET_VALUE)
        if enable:
            if getattr(sys, 'frozen', False):
                # the exe itself; there is no widget.py beside it to run
                cmd = f'"{sys.executable}"'
            else:
                py = sys.executable.replace('python.exe', 'pythonw.exe')
                cmd = f'"{py}" "{HERE / "widget.py"}"'
            winreg.SetValueEx(k, 'ClaWus', 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, 'ClaWus')
            except FileNotFoundError:
                pass
        winreg.CloseKey(k)
    except Exception:
        pass

# ── Formatting helpers ────────────────────────────────────────────────────────
def unow():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

def lnow(off):
    return unow() + datetime.timedelta(hours=off)

def fmt_clock(dt, u24):
    if u24: return dt.strftime('%H:%M')
    h = dt.hour; m = dt.strftime('%M')
    if h == 0:  return f"12:{m} AM"
    if h < 12:  return f"{h}:{m} AM"
    if h == 12: return f"12:{m} PM"
    return f"{h-12}:{m} PM"

def fmt_dt_short(dt, u24):
    return f"{language.day(dt)} {fmt_clock(dt, u24)}"

def fmt_countdown(delta):
    sec = int(delta.total_seconds())
    if sec < 0: sec = 0
    span = language.span
    if sec < 3600:              return span(sec // 60, 'm')
    if sec < 86400:             return f"{span(sec // 3600, 'h')} {span((sec % 3600) // 60, 'm')}"
    return f"{span(sec // 86400, 'd')} {span((sec % 86400) // 3600, 'h')}"

def parse_reset(text):
    """Parse 'YYYY-MM-DD HH:MM' into a naive local datetime, or None."""
    try:
        return datetime.datetime.strptime(text.strip(), '%Y-%m-%d %H:%M')
    except Exception:
        return None

# ── Image helpers ─────────────────────────────────────────────────────────────
def make_dot(hex_col, size=64):
    r, g, b = int(hex_col[1:3],16), int(hex_col[3:5],16), int(hex_col[5:7],16)
    img = Image.new('RGBA', (size, size), (0,0,0,0))
    d = ImageDraw.Draw(img); p = 4
    d.ellipse([p, p, size-p, size-p], fill=(r,g,b,255),
              outline=(255,255,255,180), width=2)
    return img

NO_READING = '#8e8e93'      # the dot while there is no current reading

def load_logo(px=28):
    # logo-small.png is logo.png at 256 px: decoding the 2000 px original took 0.3 s of every start
    for path in (base / name for name in ('logo-small.png', 'logo.png') for base in (HERE, _BUNDLE)):
        if path.exists():
            return Image.open(path).convert('RGBA').resize((px, px), Image.LANCZOS)
    img = Image.new('RGBA', (px, px), (0,0,0,0))
    ImageDraw.Draw(img).ellipse([1,1,px-2,px-2], outline=(250,82,15,200), width=2)
    return img

# ── Usage computation ─────────────────────────────────────────────────────────
def _iso_to_local(iso, tz_off):
    """Parse an ISO-8601 timestamp (server-provided) into naive local time."""
    if not iso:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(iso))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return (dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
                + datetime.timedelta(hours=tz_off))
    except Exception:
        return None

def _codex_credits(cr):
    """The ChatGPT credit balance from the rate_limits snapshot, or None when there is none."""
    if not cr:
        return None
    if cr.get('unlimited'):
        return 'unlimited'
    try:
        bal = float(cr.get('balance') or 0)
    except ValueError:
        return str(cr.get('balance'))
    if not cr.get('has') or bal <= 0:
        return None
    return f"{bal:,.0f} left" if bal == int(bal) else f"{bal:,.2f} left"


SIGN_IN = 'Sign in required'


def _remote_windows(key, raw):
    """Normalize live snapshots from collectors into
    ({window: {pct|na, reset, pool}}, meta) per service."""
    gap = (raw.get('logins') or {}).get(key)
    if gap:
        return {w: {'na': True, 'note': SIGN_IN} for w, _ in WINDOWS}, {'sign_in': gap}
    if base(key) == 'claude':
        r = raw.get(collectors.live_key(key)) or {}
        out = {w: r[w] for w, _ in WINDOWS if w in r}
        if 'month' not in out:       # the model limit only comes from the API
            out['month'] = {'na': True,
                            'note': 'no model limit' if r else 'no live data'}
        return out, r
    if base(key) == 'codex':
        r = raw.get(collectors.live_key(key)) or {}
        out = {}
        for w in ('h5', 'week'):
            if r.get(w):
                out[w] = dict(r[w])
                read = r[w].get('observed') or r.get('fetched')
                age = (unow() - read).total_seconds() / 3600 if read else 0
                if age >= 1:
                    out[w]['note'] = (f"{age:.0f}h-old" if age < 48 else f"{age / 24:.0f}d-old") + ' snapshot'
        if r.get('h5') or r.get('week'):
            for k in ('h5', 'week'):
                out.setdefault(k, {'na': True, 'note': 'not reported'})
        return out, dict(r, credit=_codex_credits(r.get('credits')))
    src = collectors.live_key(key)
    if not src:
        return {}, {}
    r = raw.get(src) or {}
    if base(key) == 'cursor' and r.get('managed_login'):
        r = dict(r, signed_out=True)                     # Cursor's program is signed in, ClaWus is not
    if r.get('signed_out'):
        return {w: {'na': True, 'note': SIGN_IN} for w, _ in WINDOWS}, r
    out = {w: r[w] for w, _ in WINDOWS if r.get(w)}
    for w in r.get('na', []):
        out[w] = {'na': True}
    if base(key) == 'cursor' and r.get('month'):
        # Reuse the two unused card slots. The bridge always exports the actual month.
        parts = {s['scope']: s for s in r.get('scoped', []) if isinstance(s, dict) and 'scope' in s}
        for slot, scope, label in (('h5', 'auto', 'Auto'), ('week','api','API'), ('month','all','Total')):
            window = r['month'] if scope == 'all' else parts.get(scope)
            out[slot] = dict(window or {'na': True, 'note': 'not reported'}, period='month', label=label)
            if r.get('stale') and window:           # the last answer, under ten minutes old
                age = (time.time() - (r.get('fetched') or 0)) / 60
                out[slot]['note'] = f'read {max(1, round(age))}m ago'
    if base(key) == 'copilot' and r.get('month'):              # the same slots; the bridge exports the premium requests
        for slot, part, label in (('h5', 'month', 'Premium'), ('week', 'chat', 'Chat'), ('month', 'code', 'Code')):
            out[slot] = dict(r.get(part) or {'na': True, 'note': 'not reported'}, period='month', label=label)
    return out, r


CLOSE = 70                  # percent: from here a limit without a row of its own takes the third row
_SCOPE_NAMES = {'external': '3P'}
_SPAN_NAMES = {'h5': '5h', 'week': 'week', 'month': 'month'}


def _limit_id(window):
    """What a limit is, whichever row it stands in. None for a service's plain 5-hour or weekly limit."""
    scope = window.get('name') or window.get('scope') or (window.get('label') or '').lower()
    return f"{scope}-{window['period']}" if scope and window.get('period') else None


def rank_limits(key, windows, meta, observed):
    """(the rows of the card, the limits that have no row). A card has three rows; when a limit without one
    is nearly used up, it takes the third row, so the card never looks better than the tray icon.
    observed: when the service was read, for the windows that do not have a time of their own."""
    def dated(v):
        return dict(v, observed=office_bridge.stamp(v.get('observed')) or observed)

    def fresh(v):
        return office_dashboard.is_fresh(v.get('period', 'month'), v['observed'], office_bridge.stamp(v.get('reset')), now)
    now = time.time() * 1000
    windows = {w: dated(v) for w, v in windows.items()}
    shown = {_limit_id(v) for v in windows.values()}
    rest = []
    for item in meta.get('scoped') or []:
        if isinstance(item, dict) and item.get('period') in _SPAN_NAMES and _limit_id(item) not in shown:
            name = _SCOPE_NAMES.get(item['scope'], str(item.get('name') or item['scope']).title()[:7])
            rest.append(dict(dated(item), label=f"{name} {_SPAN_NAMES[item['period']]}"
                             if key == 'antigravity' else name))
    top = max(filter(fresh, rest), key=lambda r: r['pct'], default=None)
    third = windows.get('month') or {}
    if base(key) != 'cursor' and top and top['pct'] >= max(CLOSE, third.get('pct') is not None and fresh(third) and third['pct']):
        rest.remove(top)
        if third.get('pct') is not None:
            rest.append(third)
        windows['month'] = top
    return windows, rest


def compute_service(key, cfg, now_u, now_l, remote=None):
    """Return dict w -> {pct, used, limit, reset_l, pool, na, stale, old} for
    one service. stale: no current reading; old: the last one, too old to count but still shown. remote: {window: {pct|na, reset, pool}} live snapshot."""
    res = {}
    tz = cfg['tz_off']
    svc = cfg['services'][key]
    for w, _ in WINDOWS:
        rw = (remote or {}).get(w) if svc['mode'] == 'auto' else None
        if rw and rw.get('na'):
            res[w] = dict(pct=None, used=None, limit=None, reset_l=None,
                          na=True, stale=False, note=rw.get('note'))
            continue
        if rw and rw.get('pct') is not None:
            pct = rw['pct']
            reset_l = _iso_to_local(rw.get('reset'), tz)
            used, lim, pool = None, None, rw.get('pool')
            if pool and pool[0] is not None and pool[1]:
                used, lim = pool[0], pool[1]
            note = rw.get('note')
            if reset_l is not None and reset_l <= now_l:
                if base(key) == 'cursor':
                    res[w] = dict(pct=None, used=None, limit=None, reset_l=None,
                                  na=True, stale=True, note='awaiting next reading')
                    continue
                # the window reset after this snapshot: start the new one at 0
                pct = 0.0
                rw = dict(rw, count=rw.get('count') and (0, rw['count'][1]))
                if used is not None:
                    used, pool = 0, (0, pool[1])
                reset_l = _roll_reset(rw.get('period', w), reset_l, now_l)
                note = 'new window starts with next use' if reset_l is None else 'est.'
            seen = rw.get('observed')
            guess = note in ('est.', 'new window starts with next use')
            old = not guess and seen is not None and not office_dashboard.is_fresh(
                rw.get('period', w), seen, None, office_bridge.stamp(now_u))
            if old and not note:
                note = collectors.read_ago((office_bridge.stamp(now_u) - seen) / 1000)
            res[w] = dict(pct=pct, used=used, limit=lim, reset_l=reset_l,
                          money=office_bridge.budget(rw.get('money')), count=rw.get('count'),
                          pool=pool, stale=guess or old, old=old, note=note)
            continue
        if svc['mode'] == 'auto':
            res[w] = dict(pct=None, used=None, limit=None, reset_l=None,
                          na=True, stale=False, note='no live data')
            continue
        m = cfg['services'][key]['manual'].get(w) or {}
        pct = office_bridge.number(m.get('pct'))
        recorded = office_bridge.stamp(m.get('observed'))
        if pct is None or not 0 <= pct <= 100 or not recorded:
            res[w] = dict(pct=None, na=True, note='no saved reading')
            continue
        reset_l = parse_reset(m.get('reset', ''))
        age = office_bridge.stamp(now_u) - recorded
        if (reset_l and reset_l <= now_l) or age >= office_dashboard.AGE_HOURS[w] * 3600000:
            res[w] = dict(pct=None, na=True, note='update the manual reading')
            continue
        res[w] = dict(pct=pct, used=None, limit=None, reset_l=reset_l,
                      pool=None, stale=False)
    return res

def _roll_reset(w, reset_l, now_l):
    """The next reset after now for a window whose known reset has passed.
    5-hour windows start with the next message, so their reset is unknown."""
    if w in ('day', 'week'):
        while reset_l <= now_l:
            reset_l += datetime.timedelta(days=7 if w == 'week' else 1)
        return reset_l
    if w == 'month':
        while reset_l <= now_l:
            y, m = divmod(reset_l.month, 12)
            day = min(reset_l.day, calendar.monthrange(reset_l.year + y, m + 1)[1])
            reset_l = reset_l.replace(year=reset_l.year + y, month=m + 1, day=day)
        return reset_l
    return None

def orchestra_installed():
    """Whether Pixel AI Orchestra is on this computer, from Windows' own list of installed programs."""
    if sys.platform != 'win32':
        return False
    import winreg
    path = r'Software\Microsoft\Windows\CurrentVersion\Uninstall'
    for root, view in ((winreg.HKEY_CURRENT_USER, 0), (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY)):
        try:
            with winreg.OpenKey(root, path, 0, winreg.KEY_READ | view) as apps:
                for i in range(winreg.QueryInfoKey(apps)[0]):
                    try:
                        with winreg.OpenKey(apps, winreg.EnumKey(apps, i)) as k:
                            name = str(winreg.QueryValueEx(k, 'DisplayName')[0])
                    except OSError:
                        continue
                    if name.startswith(('Pixel AI Orchestra', 'Test Orchestra')):     # its test build's name
                        return True
        except OSError:
            continue
    return False

def blend_status(pct, color):
    """The status colour without steps: green at 0%, yellow at 70%, red from 90%, mixed in between.
    color gives the colour of a status in the current theme and colour filter."""
    pct = max(0, min(90, pct))
    low, high, start, end = ('best', 'good', 0, 70) if pct < 70 else ('good', 'avoid', 70, 90)
    share = (pct - start) / (end - start)
    return '#%02x%02x%02x' % tuple(round(a + (b - a) * share)
                                   for a, b in zip(_rgb(color(low)), _rgb(color(high))))


def columns_for(n, panel=True):
    """Cards per row for n services, so that every row of the popup is full. The Pixel AI Orchestra
    panel takes the one cell that is left, or a low row of its own under a full block:
    0 → row · 1 → side by side · 2, 4 → 2 + row · 3 → 2 x 2 · 5 → 3 x 2 · 6 → 3 + row · 7 → 4 x 2 · 8 → 4 + row …"""
    if not panel:                  # the cards of a last row that is not full share its width
        return 2 if n in (0, 1, 2, 4) else 3 if n in (3, 5, 6, 9) else 4
    if n <= 4:
        return 2
    if n <= 6:
        return 3
    return next((c for c in (4, 3) if n % c in (0, c - 1)), 4)


def popup_width(cols):
    return round(30 + 1090 / 3 * cols)

# ── App ───────────────────────────────────────────────────────────────────────
def own_window(window, owner):
    """Make the hidden `owner` the Windows owner of `window`. Task Manager and the window switchers
    list only visible windows without an owner, and the parked popup counts as visible."""
    try:
        user32 = ctypes.WinDLL('user32')
        user32.GetAncestor.argtypes, user32.GetAncestor.restype = [ctypes.c_void_p, ctypes.c_uint], ctypes.c_void_p
        user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        user32.SetWindowLongPtrW.restype = ctypes.c_void_p
        outer, above = (user32.GetAncestor(w.winfo_id(), 2) for w in (window, owner))       # GA_ROOT
        user32.SetWindowLongPtrW(outer, -8, above)                                          # GWLP_HWNDPARENT
    except (AttributeError, OSError) as exc:
        collectors._dbg('window owner: ' + type(exc).__name__)


class App:
    _orchestra = True        # Pixel AI Orchestra is installed: show its panel

    def __init__(self, single=0):
        # Tk's thread waits for Python's lock at every widget call. The default 5 ms turns one busy
        # reader into a style change of several seconds.
        sys.setswitchinterval(0.0005)
        self.S = load_cfg()
        self._new_here = self.S.pop('new_here')
        if self._new_here is not False:
            if self._new_here:
                collectors.drop_snapshot()        # Claude's last reading came from the other computer
            save_cfg(self.S)
        self._apply_style()
        self._C = {}
        self._usage  = {}          # service -> window dict
        self._cards   = {}
        self._visible = False
        self._icon = None
        self._logo_photo = None
        self._scan_lock = threading.Lock()
        self._scan_pending = False
        self._scan_generation = 0
        self._office = None
        self._orchestra = orchestra_installed()

        self._root = tk.Tk(className='ClaWus')
        self._root.title('ClaWus')
        screens.points_at_100(self._root)
        self._root.withdraw()
        # the exe has no console: an error in a UI callback would vanish without a trace
        self._root.report_callback_exception = lambda kind, exc, tb: collectors._dbg(f'ui: {error_place(kind, tb)}')
        self._mk_window_icon()
        self._mk_colors()
        self._mk_popup_window()
        self._build_content()
        self._start_tray()
        self._start_loops()
        if single:
            threading.Thread(target=self._second_start, args=(single,), daemon=True).start()
        self._rescan(force=True)
        self._root.mainloop()

    def _second_start(self, handle):
        """ClaWus was started again: show the popup of this one."""
        wait = ctypes.WinDLL('kernel32').WaitForSingleObject
        while wait(ctypes.c_void_p(handle), 0xFFFFFFFF) == 0:
            self._root.after(0, lambda: self._visible and not self._astray() or self._show())

    def _mk_window_icon(self):
        """The ClaWus logo on every window and dialog, instead of Tk's feather."""
        try:
            big = load_logo(256)
            self._icons = [ImageTk.PhotoImage(big.resize((n, n), Image.LANCZOS), master=self._root)
                           for n in (16, 20, 24, 32, 48, 256)]
            self._root.iconphoto(True, *self._icons)
        except (OSError, tk.TclError) as exc:
            collectors._dbg('window icon: ' + type(exc).__name__)

    # ── style / colors ─────────────────────────────────────────────────────
    def _apply_style(self):
        self._pixel = self.S.get('style', 'Pixel') == 'Pixel'
        self._F = 'Consolas' if self._pixel else 'Segoe UI'

    def _mk_colors(self):
        self._C = theme_colors(self.S['theme'], self.S['cf'])
        if getattr(self, '_root', None):
            self._paint_controls()

    def _paint_controls(self):
        """Drop-downs, scrollbars and tick boxes in the theme's colours. Windows' own ttk look
        ignores colours, 'clam' takes them; the style is shared, so a theme change is one call."""
        C, st = self._C, ttk.Style(self._root)
        if st.theme_use() != 'clam':
            st.theme_use('clam')
        st.configure('TCombobox', arrowsize=self._px(13), relief='flat')
        for style, family in (('Pixel', 'Consolas'), ('Classic', 'Segoe UI')):
            line = tkfont.Font(root=self._root, font=(family, screens.font_size(9, self._scale))).metrics('linespace')
            room = max(0, screens.px(screens.BOX, self._scale) - line - 4)       # 4: clam's own border
            st.configure(f'{style}.TCombobox', padding=(self._px(6), room // 2, self._px(6), room - room // 2))
        st.map('TCombobox', **{opt: [('focus', C[on]), ('', C[off])] for opt, on, off in (
            ('fieldbackground', 'bg', 'bg'), ('background', 'bg', 'bg'), ('foreground', 'text', 'text'),
            ('arrowcolor', 'text', 'text'), ('bordercolor', 'accent', 'muted'),
            ('lightcolor', 'bg', 'bg'), ('darkcolor', 'bg', 'bg'),
            ('selectbackground', 'bg', 'bg'), ('selectforeground', 'text', 'text'))})
        for bar in ('Vertical.TScrollbar', 'Horizontal.TScrollbar'):
            st.configure(bar, troughcolor=C['bg'], bordercolor=C['bg'], relief='flat', arrowsize=self._px(14))
            st.map(bar, **{k: [('', C[r])] for k, r in (('background', 'border'), ('lightcolor', 'border'),
                                                       ('darkcolor', 'border'), ('arrowcolor', 'on_border'))})
        pics = []
        for on in (False, True):
            img = Image.new('RGBA', (88, 64), (0, 0, 0, 0))      # drawn at 4x, the right part is the gap
            d = ImageDraw.Draw(img)
            d.rounded_rectangle([2, 2, 61, 61], 10, fill=C['accent' if on else 'bg'],
                                outline=C['accent' if on else 'muted'], width=5)
            if on:
                d.line([16, 33, 27, 45, 48, 20], fill=C['on_accent'], width=8, joint='curve')
            pics.append(img.resize((self._px(22), self._px(16)), Image.LANCZOS))
        for right in (False, True):                                # the Used / Left switch
            img = Image.new('RGBA', (136, 72), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            d.rounded_rectangle([2, 2, 133, 69], 34, fill=C['accent'])
            x = 74 if right else 12
            d.ellipse([x, 11, x + 50, 61], fill=C['on_accent'])
            pics.append(img.resize((self._px(34), self._px(18)), Image.LANCZOS))
        if getattr(self, '_ticks', None):
            for old, img in zip(self._ticks + self._pills, pics):
                old.paste(img)
        else:
            made = [ImageTk.PhotoImage(img, master=self._root) for img in pics]
            self._ticks, self._pills = made[:2], made[2:]

    _combos = ()

    def _combo(self, parent, var, values, width, words=None):
        """A drop-down in the popup's font and colours, its open list included. `words` turns a value
        into the text to show; `var` keeps the value itself."""
        shown = var
        if words:
            text, value, least = {}, {}, width
            font = tkfont.Font(root=parent, font=(self._F, 9))
            zero = font.measure('0')         # the unit of a list's width
            shown = tk.StringVar(master=parent)
            shown.trace_add('write', lambda *_: value[shown.get()] != var.get() and var.set(value[shown.get()]))
            var.trace_add('write', lambda *_: text[var.get()] != shown.get() and shown.set(text[var.get()]))
        cb = ttk.Combobox(parent, textvariable=shown, values=values, state='readonly',
                          width=width, font=(self._F, 9), style='Pixel.TCombobox' if self._pixel else 'Classic.TCombobox')
        cb.shown = shown                     # Tk forgets a variable once Python lets go of it
        if words:
            def name():
                text.clear()             # in the order of `values`, without those that are gone
                text.update({v: words(v) for v in values})
                value.clear()
                value.update({t: v for v, t in text.items()})
                cb.configure(values=list(value), width=max(least, *(max(len(t), -(-font.measure(t) // zero)) for t in value)))
                shown.set(text.get(var.get(), var.get()))
            cb.rename = name                 # to be called when `values` has changed
            if parent.winfo_toplevel() is self._pop:
                self._worded(name)
            else:                            # a dialog's list is gone before the language can change
                name()

        def dress():
            C = self._C
            box = cb.tk.call('ttk::combobox::PopdownWindow', cb)
            cb.tk.call(f'{box}.f.l', 'configure', '-font', (self._F, screens.font_size(9, self._scale)), '-background', C['bg'],
                       '-foreground', C['text'], '-selectbackground', C['accent'],
                       '-selectforeground', C['on_accent'], '-highlightthickness', 0, '-borderwidth', 0)

        cb.configure(postcommand=dress)
        self._combos = [*(b for b in self._combos if b.winfo_exists()), cb]
        return cb

    def _worded(self, change):
        """Do `change`, which writes a translated text, and do it again when the language changes."""
        change()
        self._words.append(change)

    def _check(self, parent, text, var, command=None, pics=None):
        """A tick box drawn in the theme's colours."""
        C = self._C
        pics = pics or self._ticks
        cb = tk.Checkbutton(parent, text=text, variable=var, font=(self._F, 9), indicatoron=False,
                            image=pics[0], selectimage=pics[1], compound='left' if text else 'none',
                            relief='flat', offrelief='flat', overrelief='flat', bd=0, cursor='hand2',
                            fg=C['text'], bg=C['card'], selectcolor=C['card'],
                            activebackground=C['card'], activeforeground=C['text'])
        if command:
            cb.configure(command=command)
        return cb

    def dc(self, st):
        return self._C[f'{st}_dot']

    def level_color(self, pct):
        """The one colour of `pct` percent used: in the cards, the table and the tray icon."""
        return blend_status(pct, self.dc)

    # ── tray ──────────────────────────────────────────────────────────────────
    def _start_tray(self):
        menu = pystray.Menu(
            pystray.MenuItem(lambda _i: tr('Open / Close'), self._tray_click, default=True),
            pystray.MenuItem(lambda _i: tr('Refresh now'), self._tray_refresh),
            pystray.MenuItem(lambda _i: tr('Token usage'), lambda *_: self._root.after(0, self._open_tokens)),
            pystray.MenuItem(lambda _i: tr('Subscriptions'), lambda *_: self._root.after(0, self._open_fees)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(lambda _i: tr('Limit alerts'), lambda *_: self._root.after(0, self._on_alerts),
                             checked=lambda _i: bool(self.S.get('alerts', True))),
            pystray.MenuItem(self._level_title, pystray.Menu(self._level_choices),
                             enabled=lambda _i: bool(self.S.get('alerts', True))),
            pystray.MenuItem(self._quiet_title, pystray.Menu(self._quiet_choices),
                             enabled=lambda _i: bool(self.S.get('alerts', True))),
            pystray.MenuItem(lambda _i: tr('Icon colour follows'), pystray.Menu(self._icon_choices)),
            pystray.MenuItem(lambda _i: tr('Shown cards'), pystray.Menu(self._use_choices)),
            pystray.MenuItem(lambda _i: tr('Check for updates'),
                             lambda *_: self._root.after(0, lambda: self._look_for_update(asked=True))),
            pystray.MenuItem(lambda _i: tr('What ClaWus reads'), lambda *_: self._root.after(0, self._explain)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(lambda _i: tr('Quit'), self._quit))
        self._icon = pystray.Icon('clawus', self._tray_image(),
                                  self._ttitle(), menu)
        self._watch_session(self._icon)
        self._icon.run_detached()

    def _watch_session(self, icon):
        """Windows tells the icon's window when the user signs out or shuts down, and ends ClaWus after that."""
        def ends(sure, _flags):
            if sure:
                self.ended = None                # said here: the main loop does not come back
                trace_end('Windows ends the session')
        if hasattr(icon, '_message_handlers'):
            # WM_QUERYENDSESSION: pystray's own answer, 0, stands for "do not shut down"
            icon._message_handlers.update({0x11: lambda *_: 1, 0x16: ends})

    def _level_title(self, _i=None):
        return f"{tr('Warn at')}: {', '.join(f'{n}%' for n in self.S['levels'])}"

    def _level_choices(self):
        """The menu of the percentages that give a message; any number of them, at least one."""
        def item(n):
            return pystray.MenuItem(f'{n}%', lambda *_: self._root.after(0, self._on_level, n),
                                    checked=lambda _i: n in self.S['levels'])
        yield from map(item, pace.CHOICES)

    def _on_level(self, n):
        levels = [x for x in pace.CHOICES if (x in self.S['levels']) != (x == n)]
        if levels:                               # the last one stays: "Limit alerts" turns them all off
            self.S['levels'] = levels
            self.S['told'] = {}                  # what is above a new level already is no news
            save_cfg(self.S)
        if self._icon:
            self._icon.update_menu()

    def _hour(self, n):
        return fmt_clock(datetime.time(n), self.S['use24'])

    def _quiet_title(self, _i=None):
        if not self.S['quiet']:
            return tr('Quiet hours')
        return f"{tr('Quiet hours')}: {self._hour(self.S['quiet_from'])}-{self._hour(self.S['quiet_to'])}"

    def _quiet_choices(self):
        """The menu of the hours without messages: on or off, the first hour and the end."""
        def hours(name, other):
            def item(n):
                return pystray.MenuItem(self._hour(n), lambda *_: self._root.after(0, self._on_quiet, name, n),
                                        checked=lambda _i: self.S[name] == n, radio=True,
                                        enabled=lambda _i: self.S[other] != n)
            return pystray.Menu(*map(item, range(24)))
        yield pystray.MenuItem(tr('On'), lambda *_: self._root.after(0, self._on_quiet),
                               checked=lambda _i: self.S['quiet'])
        yield pystray.MenuItem(f"{tr('From')}: {self._hour(self.S['quiet_from'])}", hours('quiet_from', 'quiet_to'))
        yield pystray.MenuItem(f"{tr('Until')}: {self._hour(self.S['quiet_to'])}", hours('quiet_to', 'quiet_from'))

    def _on_quiet(self, name=None, hour=None):
        """Turn the quiet hours on or off, or choose an hour, which turns them on."""
        if name:
            self.S[name] = hour
        self.S['quiet'] = bool(name) or not self.S['quiet']
        save_cfg(self.S)
        if self._icon:
            self._icon.update_menu()

    def _is_quiet(self):
        return bool(self.S['quiet']) and pace.is_quiet(lnow(self.S['tz_off']).hour, self.S['quiet_from'], self.S['quiet_to'])

    def _icon_choices(self):
        """The menu of whose limits colour the tray icon: every service and API, or one."""
        def item(value, text):
            return pystray.MenuItem(text, lambda *_: self._root.after(0, self._on_icon, value),
                                    checked=lambda _i: (self._icon_service() or 'all') == value, radio=True)
        yield item('all', tr('All services'))
        for k, cfg in list(self.S['services'].items()):
            if cfg.get('enabled') and k in SERVICES:
                yield item(k, SERVICES[k]['name'].replace('&', '&&'))
        for k in self._icon_apis():
            yield item(k, api_usage.title(k[4:], self._api().data.get(k[4:]), True).replace('&', '&&'))

    def _use_choices(self):
        """The menu of what the cards are about: the limits of subscriptions, the costs of APIs, or both."""
        def item(value, text):
            return pystray.MenuItem(tr(text), lambda *_: self._root.after(0, self._on_use, value),
                                    checked=lambda _i: (self.S['use'] or 'both') == value, radio=True)
        for value, text in USES.items():
            yield item(value, text)

    def _on_use(self, use):
        """Without subscriptions their services are switched off, so nothing asks for their limits either;
        choosing them again brings the same ones back."""
        if use == self.S['use']:
            return
        services, before = self.S['services'], {k: self.S[k] for k in ('use', 'parked', 'services')}
        if use == 'api':
            changed = [k for k, cfg in services.items() if cfg.get('enabled')]
        else:
            changed = [k for k in self.S['parked'] if k in services and not services[k].get('enabled')]
        self.S.update(use=use, parked=changed if use == 'api' else [],
                      services={k: dict(cfg, enabled=use != 'api') if k in changed else cfg for k, cfg in services.items()})
        if save_cfg(self.S) is False:
            from tkinter import messagebox
            self.S.update(before)
            messagebox.showerror('ClaWus', tr('Could not save your settings.'), parent=self._pop)
            return
        self._scan_generation += 1
        for key in changed:
            getattr(self, '_remote', {}).pop(key, None)
        if use == 'api':
            self._waiting = frozenset()
        else:
            self._waiting = set(self._waiting) | {k for k in changed if self.S['services'][k]['mode'] == 'auto'}
        self._relayout()
        for key in changed:
            self._sync_settings(key)
        self._recompute()
        self._rescan(force=True)
        if self._icon:
            self._icon.update_menu()

    def _settle_use(self):
        """A service or an API that was added is shown, whatever was chosen before."""
        added = set(self._api().data) - self._api_known
        if self.S['use'] == 'api' and self._shown() or self.S['use'] == 'plans' and added:
            self.S.update(use='both', parked=[])
            save_cfg(self.S)
            if self._icon:
                self._icon.update_menu()

    def _on_icon(self, value):
        self.S['icon'] = value
        save_cfg(self.S)
        self._draw_icon()
        if self._icon:
            self._icon.update_menu()

    def _icon_service(self):
        """The service or API ('api:' before its name) that colours the icon, or None for all of them."""
        chosen = self.S.get('icon')
        if chosen in self._icon_apis():
            return chosen
        return chosen if (self.S['services'].get(chosen) or {}).get('enabled') else None

    def _icon_apis(self):
        return ['api:' + k for k in self._api_shown() if k]

    def _icon_color(self):
        """The colour of the fullest limit, flowing from green over yellow to red."""
        chosen = self._icon_service()
        if chosen:
            pcts = self._pcts(chosen)
        else:
            pcts = [p for k, cfg in self.S['services'].items() if cfg.get('enabled') for p in self._pcts(k)]
            pcts += [p for k in self._icon_apis() for p in self._pcts(k)]
        return self.level_color(max(pcts)) if pcts else NO_READING

    def _tray_image(self):
        return make_dot(self._icon_color())

    _menu_services = None

    def _draw_icon(self):
        if not self._icon:
            return
        self._icon.icon = self._tray_image()
        self._icon.title = self._ttitle()
        offered = [(k, SERVICES[k]['name']) for k, cfg in self.S['services'].items()
                   if cfg.get('enabled') and k in SERVICES] + self._icon_apis()
        if offered != self._menu_services:       # a service came or went: the menu lists them
            self._menu_services = offered
            self._icon.update_menu()

    def _pcts(self, k):
        """Every current percentage of a service, the Orchestra rows included. For an API: how much of its budget or
        limit is used; a balance counts as full when it is low, and as unused when it is not."""
        if k.startswith('api:'):
            row = self._api().data.get(k[4:]) or {}
            if not row:
                return []
            used, low = api_usage.used(row), api_usage.low(row)
            return [p for p in (used, None if low is None else 100 * low) if p is not None]
        pcts = [d.get('pct') for _id, _name, d in self._limits(k)
                if not (d.get('na') or d.get('stale'))
                and d.get('pct') is not None]
        alias = 'google' if k == 'antigravity' else k
        if self._office and pcts:                        # a card without a reading has none here either
            pcts.extend(row['used'] for row in self._office.metrics['rows']
                        if row['provider'] == alias and row['fresh'])
        return pcts

    def _ttitle(self):
        parts = []
        source = self._icon_service()
        for k, cfg in sorted(self.S['services'].items(), key=lambda s: s[0] != source):   # the icon's first
            if not cfg.get('enabled'):
                continue
            pcts = self._pcts(k)
            name = {'antigravity': 'Google'}.get(k, SERVICES[k]['name'][:14 if is_account(k) else 8])
            if pcts:
                worst = max(pcts)
                parts.append(f"{name} {tr('{}% left', round(max(0, 100 - worst)))}" if self.S.get('show') == 'left'
                             else f"{name} {worst:.0f}%")
            else:
                parts.append(f"{name} —")
        apis = []
        for k in self._icon_apis():
            row = self._api().data.get(k[4:])
            if row:
                apis.insert(0 if k == source else len(apis), f'{api_usage.title(k[4:], row, True)} {self._api_words(row)}')
        parts = apis + parts if source and source.startswith('api:') else parts + apis
        return f"ClaWus  |  {' · '.join(parts) if parts else tr('AI limits')}"[:127]      # Windows' limit

    def _api_words(self, row):
        """An API in a few words: the share of its limit, else its balance, else what this month cost."""
        import api_chart                                 # it draws with this module
        used, now, currency = api_usage.used(row), api_usage.month(row), row.get('currency') or 'USD'
        if used is not None:
            return tr('{}% left', round(max(0, 100 - used))) if self.S.get('show') == 'left' else f'{used:.0f}%'
        held = row.get('balance')
        return api_chart.money(now['cost'] if held is None else held, currency)

    def _tray_click(self, *_):
        self._clicked = screens.cursor()         # now: the mouse is on the icon, so this is its screen
        self._root.after(0, self._toggle)

    def _tray_refresh(self, *_): self._root.after(0, self._check_again)
    ended = 'window closed'       # why the main loop came to its end, for the log

    def _quit(self, *_): self._root.after(0, self._do_quit)
    def _do_quit(self, why='quit'):
        self.ended = why
        if self._icon:
            self._icon.stop()
        self._root.destroy()

    # ── popup ─────────────────────────────────────────────────────────────────
    def _mk_popup_window(self):
        W, H = 1120, 580
        sw = self._root.winfo_screenwidth()
        sh = self._root.winfo_screenheight()
        self._W, self._H = W, H
        pop = tk.Toplevel(self._root)
        pop.withdraw()
        pop.title('ClaWus')
        pop.overrideredirect(True)
        pop.protocol('WM_DELETE_WINDOW', self._hide)    # Alt+F4 hides it; Tk's default destroys it for good
        pop.attributes('-topmost', True)
        pop.geometry(f"{W}x{H}+{sw-W-12}+{sh-H-56}")
        self._pop = pop
        pop.bind('<Button-1>', self._clicked_popup)
        pop.bind('<Escape>', lambda _e: self._close_settings() or self._tokens and self._tokens.leave() or self._close_tokens() or self._close_fees())
        pop.bind('<Return>', lambda e: self._tokens._open_key(e) if self._tokens else self._fees and self._save_fees())
        for key, by in (('<Left>', -1), ('<Right>', 1)):
            pop.bind(key, lambda e, by=by: self._tokens and self._tokens._step(e, by))

    def _build_content(self):
        """Build the popup's content for the current style, on top of the other style's."""
        self._cards, self._words = {}, []
        self._cols = self._columns()
        C = self._C
        outer = tk.Frame(self._pop, bg=C['border'], padx=1, pady=1)
        self._outer = outer
        body = tk.Frame(outer, bg=C['bg'])
        body.pack(fill='both', expand=True)

        self._mk_header(body)
        self._mk_cards(body)

        self._mk_settings(body)
        self._sync_cards()
        self._refresh()
        screens.scale_tree(outer, self._scale)
        self._tighten(self._cards)
        self._show_update()
        self._fit_height()
        if not self._behind:
            self._put_on_top()

    def _put_on_top(self):
        """Both styles stay placed on top of each other; a style change only raises one. Placing comes
        after sizing: measuring widgets that are not on screen yet costs next to nothing."""
        self._outer.place(x=0, y=0, relwidth=1, relheight=1)
        self._outer.lift()

    def _shown(self):
        """The services with a card: the ones that are enabled."""
        return [k for k in SERVICES if self.S['services'][k].get('enabled', True)]

    _api_known = frozenset()             # the connected APIs when the cards were built

    def _api_shown(self):
        """The APIs with a card: the connected ones. '' is the card that offers to connect one."""
        if self.S['use'] == 'plans':
            return []
        store = self._api()
        return [k for k in api_usage.NAMES if k in store.data] or [''] * (self.S['use'] in ('api', 'both'))

    def _columns(self):
        return columns_for(len(self._shown()) + len(self._api_shown()), self._orchestra)

    def _relayout(self):
        """A service was switched on or off: build both styles again for the new number of cards.
        The old ones stay on screen until the new one covers them."""
        self._close_tokens(leaving=False)
        self._close_fees()
        self._close_settings()
        self._settle_use()
        if self._office:
            self._office.close()
        old = {self._outer, *(v[0]['_outer'] for v in self.__dict__.get('_views', {}).values())}
        self._drop_charts()
        self._office, self._views, self._need = None, {}, {}
        if self._visible:                    # more cards per row may need a smaller scale here
            self._cols = self._columns()
            self._set_scale(self._best_scale())
        self._behind = True
        try:
            self._build_content()
        finally:
            self._behind = False
        self._gone = [*self._gone, *old]
        if self._visible:                    # the rest takes a second: _tidy does it once the popup is closed
            self._put_on_top()
            self._root.after(250, lambda: [outer.place_forget() for outer in old if outer.winfo_exists()])
        else:
            self._prebuild()
            self._root.after(50, self._tidy)

    _gone = ()               # the popup's former contents, covered by the new one

    def _tidy(self):
        """Unseen work after a change of cards: drop the old widgets, build the other style."""
        if self._visible:
            return
        gone, self._gone = self._gone, ()
        for outer in gone:
            outer.destroy()
        self._prebuild()

    _behind = False          # True while the style that is not on screen gets built

    # ── the two styles, kept side by side ─────────────────────────────────────
    _VIEW = ('_fees_btn', '_limits_btn', '_outer', '_grid', '_tokens_btn', '_cards', '_api_cards', '_office', '_refresh_btn', '_settings_btn', '_add_btn', '_panel', '_sv', '_tv', '_fv', '_suv', '_lv', '_langv', '_sides', '_words')

    def _keep_view(self):
        """Remember the widgets (and the colours they wear) of the style on screen."""
        if '_views' not in self.__dict__:
            self._views = {}
        self._views['Pixel' if self._pixel else 'Classic'] = (
            {k: getattr(self, k) for k in self._VIEW}, self._C)

    def _use_view(self, view):
        """Bring a kept style back: its widgets, then everything that changed meanwhile."""
        parts, worn = view
        self.__dict__.update(parts)
        self._swap_colors(self._outer, worn)
        self._sv.set(self.S.get('style', 'Pixel'))
        self._tv.set(self.S['theme'])
        self._fv.set(self.S['cf'])
        self._suv.set(self.S['startup'])
        self._lv.set(self.S['show'] == 'left')
        self._show_side()
        self._name_tabs()
        self._sync_cards()
        self._refresh()
        self._fit_height()
        self._put_on_top()

    def _prebuild(self):
        """Build the other style under the one on screen, so the first switch is quick too."""
        cur = self.S.get('style', 'Pixel')
        other = next(s for s in STYLES if s != cur)
        if other in self.__dict__.get('_views', {}):
            return
        self._keep_view()
        self._office = None
        self.S['style'] = other
        self._behind = True
        try:
            self._apply_style()
            self._build_content()
            self._keep_view()
        finally:
            self._behind = False
            self.S['style'] = cur
            self._apply_style()
            self._use_view(self._views[cur])
        self._root.after(400, self._lay_under, self._views[other][0]['_outer'])

    def _lay_under(self, outer):
        """Place the other style below the one on screen, once that one is painted."""
        if outer.winfo_exists() and not outer.winfo_manager():
            outer.place(x=0, y=0, relwidth=1, relheight=1)
            outer.lower()

    def _fit_height(self):
        """Window height = what the taller of the two styles needs, so a style change does not
        resize the popup. A visible popup keeps its bottom edge where it was."""
        self._pop.update_idletasks()
        need = self._outer.winfo_reqheight()
        self._need = {**getattr(self, '_need', {}), self._pixel: self._height()}
        chart = self._charts.get(self._pixel)
        if chart:                            # its room is kept free: a new height repaints everything, which takes seconds
            self._need['chart'] = need - self._grid.winfo_reqheight() + chart.need
        if self._fees:                       # kept after the page is closed, for the same reason
            self._need['fees'] = need - self._grid.winfo_reqheight() + self._fees.winfo_reqheight() + self._px(8)
        height = max(self._need.values())
        _left, top, _right, bottom = self._work_area()
        size = round(popup_width(self._cols) * self._scale), min(height, bottom - top)
        if size == (self._W, self._H):
            return
        if self._visible:                    # the bottom right corner stays where it is
            x = self._pop.winfo_x() + self._W - size[0]
            y = max(top, self._pop.winfo_y() + self._H - size[1])
            self._pop.geometry(f"{size[0]}x{size[1]}+{x}+{y}")
        self._W, self._H = size

    # ── header ────────────────────────────────────────────────────────────────
    def _mk_header(self, p):
        C = self._C
        h = tk.Frame(p, bg=C['card'], height=38)
        h.pack(fill='x'); h.pack_propagate(False)
        try:
            if self._logo_photo is None:       # scaled once, reused by every rebuild
                self._logo_photo = ImageTk.PhotoImage(self._logo())
            logo = tk.Label(h, image=self._logo_photo, bg=C['card'], bd=0)
            logo.pack(side='left', padx=(5,0))
        except Exception:
            logo = h
        title = tk.Label(h, text='ClaWus', font=(self._F,12,'bold'), fg=C['accent'], bg=C['card'])
        title.pack(side='left', padx=(6,0))
        # the close button of a normal Windows window: 46 px wide, in the corner, filled when pointed at
        slot = tk.Frame(h, bg=C['card'], width=46)
        slot.pack(side='right', fill='y'); slot.pack_propagate(False)
        x = tk.Button(slot, text=chr(0xE8BB), bd=0, relief='flat', font=('Segoe MDL2 Assets', 8),
                      fg=C['text'], bg=C['card'], activeforeground=C['text'],
                      activebackground=C['card'])
        x.pack(fill='both', expand=True)

        self._langv = tk.StringVar(value=language.current)
        lang = self._combo(h, self._langv, list(language.NAMES), 9, language.NAMES.get)
        lang.pack(side='right', padx=(0,8))
        lang.bind('<<ComboboxSelected>>', self._on_language)
        self._hover_help(lang, SETTING_HELP['Language'])

        self._settings_btn = settings = self._framed(h, '', self._toggle_settings)
        settings.master.pack_configure(padx=(0,8))
        self._worded(lambda: self._button_text(settings, tr('Settings')))
        self._hover_help(settings, lambda: '' if self._settings_open else
                         tr('Look, limits, start with Windows, add a service, refresh.'))

        # the three pages, in this order from the left
        self._tokens_btn = tokens = self._framed(h, '', self._tokens_tab)
        self._fees_btn = fees = self._framed(h, '', self._open_fees)
        self._limits_btn = limits = self._framed(h, '', lambda: self._close_fees() or self._close_tokens())
        for tab, gap in ((tokens, 18), (fees, 4), (limits, 4)):
            tab.master.pack_configure(padx=(0,gap))
        self._worded(self._name_tabs)
        self._hover_help(tokens, 'Tokens used per day, as a chart.')
        self._hover_help(fees, SETTING_HELP['Subscriptions'])
        self._hover_help(limits, lambda: tr('Back to the limits.') if self._tokens or self._fees else '')

        update = self._framed(h, '', self._do_update, width=13)
        update.master.pack_forget()
        self._update_btns = [*getattr(self, '_update_btns', []), update]

        def paint(on):
            C = self._C              # read now: a theme change recolours without a rebuild
            bg, fg = (C['avoid'], text_on(C['avoid'])) if on else (C['card'], C['text'])
            x.config(bg=bg, activebackground=bg, fg=fg, activeforeground=fg)

        x.config(command=lambda: (paint(False), self._hide()))
        x.bind('<Enter>', lambda _e: paint(True))
        x.bind('<Leave>', lambda _e: paint(False))
        for w in (h, logo, title):
            w.bind('<ButtonPress-1>', self._hp)
            w.bind('<B1-Motion>', self._hd)

    def _hp(self, e):
        self._hx = e.x_root - self._pop.winfo_x()
        self._hy = e.y_root - self._pop.winfo_y()

    def _hd(self, e):
        self._pop.geometry(f"+{e.x_root-self._hx}+{e.y_root-self._hy}")

    def _mk_cards(self, p):
        C = self._C
        self._cards, self._api_cards, self._api_known = {}, {}, frozenset(self._api().data)
        self._grid = grid = tk.Frame(p, bg=C['bg'])
        grid.pack(fill='both', expand=True, padx=14, pady=8)
        keys = [(self._build_card, k) for k in self._shown()] + [(self._build_api_card, k) for k in self._api_shown()]
        cols = self._cols
        if self._office:
            self._office.close()
        # without the panel a short last row is stretched: its cards are wider, nothing stays empty
        rest = 0 if self._orchestra else len(keys) % cols
        for c in range(cols):
            # the width they get anyway: without it the Orchestra panel makes the columns below it wider
            grid.columnconfigure(c, weight=1, uniform='cards', minsize=362)
        last = tk.Frame(grid, bg=C['bg'])
        if rest:
            last.grid(row=len(keys) // cols, column=0, columnspan=cols, sticky='nsew')
            last.rowconfigure(0, weight=1)
            for c in range(rest):
                last.columnconfigure(c, weight=1, uniform='cards')
        for i, (build, key) in enumerate(keys):
            r, c = divmod(i, cols)
            wide = i >= len(keys) - rest
            card = tk.Frame(last if wide else grid, bg=C['card'], padx=10, pady=8,
                            highlightbackground=C['border'],
                            highlightthickness=2 if self._pixel else 1)
            card.grid(row=0 if wide else r, column=c, padx=4, pady=4, sticky='nsew')
            grid.rowconfigure(r, weight=1, uniform='rows')
            build(card, key)
        if self._orchestra:
            row, col = divmod(len(keys), cols)
            self._office = office_dashboard.Panel(self, grid, row, col, cols-col)
            return
        if not keys:
            empty = tk.Label(grid, font=(self._F, 10), fg=C['muted'], bg=C['bg'], pady=24)
            empty.grid(row=0, column=0, columnspan=cols)
            self._worded(lambda: empty.config(text=tr('No services yet. Choose one under Settings, Add.')))
        # never on screen: the tray still counts the windows that do not fit on the cards
        self._office = office_dashboard.Panel(self, tk.Frame(p), 0, 0, 1)

    def _build_card(self, card, key):
        C = self._C
        cfg = self.S['services'][key]
        s = SERVICES[key]
        head = tk.Frame(card, bg=C['card'])
        head.pack(fill='x', pady=(0,6))
        dot = tk.Label(head, text='  ', bg=self.dc('best'), width=2)
        dot.pack(side='left')
        self._cards.setdefault(key, {})['dot'] = dot
        tk.Label(head, text=s['name'], font=(self._F,10,'bold'),
                 fg=C['text'], bg=C['card']).pack(side='left', padx=(6,4))
        mode = tr('auto' if cfg['mode'] == 'auto' else 'manual')
        if self._pixel:
            chip = tk.Label(head, text=f"[{cfg['plan']} · {mode}]",
                            font=(self._F,8), fg=C['accent2'], bg=C['card'])
        else:
            chip = tk.Label(head, text=f"{cfg['plan']} · {mode}",
                            font=(self._F,8), fg=C['muted'], bg=C['card'])
        chip.pack(side='left')
        self._cards[key]['chip'] = chip
        cfg_btn = tk.Button(head, text='...', bd=0, width=3,
                            font=(self._F,9,'bold'), fg=C['muted'],
                            bg=C['card'], activebackground=C['card'],
                            activeforeground=C['accent'], cursor='hand2',
                            command=lambda k=key: self._open_config(k))
        cfg_btn.pack(side='right')
        if base(key) == 'cursor':
            self._cards[key]['out'] = out = tk.Button(
                head, bd=0, padx=2, pady=0, font=(self._F,8), fg=C['muted'], bg=C['card'],
                activebackground=C['card'], activeforeground=C['accent'], cursor='hand2',
                command=lambda: self._cursor_out_click(key))
            self._worded(lambda: out.config(text=tr('Sign out')))
        self._cards[key]['rows'] = {}
        for w, wlabel in WINDOWS:
            wl = ROW_LABELS.get(base(key), {}).get(w, wlabel)
            slot = tk.Frame(card, bg=C['card'])
            slot.pack(fill='x', expand=True)
            row = tk.Frame(slot, bg=C['card'])
            row.pack(fill='x', pady=(5,0))
            lab = tk.Label(row, text=tr(wl), font=(self._F,9,'bold'),
                           fg=C['muted'], bg=C['card'], width=7, anchor='w')
            lab.pack(side='left')
            pct = tk.Label(row, text='—', font=(self._F,9,'bold'),
                           fg=C['text'], bg=C['card'], width=5, anchor='e')
            pct.pack(side='right')
            bar = tk.Canvas(row, width=92, height=14,
                            bg=C['card'] if self._pixel else C['track'],
                            highlightthickness=0, bd=0)
            bar.pack(side='left', padx=(2,4), fill='x', expand=True)
            bar.pixel = self._pixel
            bar.bind('<Configure>', lambda _e, bar=bar: self._paint_bar(bar))
            self._hover_help(bar, lambda bar=bar: getattr(bar, 'note', ''))
            info = tk.Label(slot, text='', font=(self._F,8),
                            fg=C['muted'], bg=C['card'], anchor='w')
            info.pack(fill='x', padx=(56,0))
            self._cards[key]['rows'][w] = dict(slot=slot, row=row, lab=lab, bar=bar, pct=pct, info=info)
        if base(key) in ('claude', 'codex'):             # one line, on the card only while there are credits
            line = tk.Frame(card, bg=C['card'])
            lab = tk.Label(line, font=(self._F,9,'bold'), fg=C['muted'], bg=C['card'], width=7, anchor='w', bd=0, pady=0, padx=3)
            lab.pack(side='left')
            self._worded(lambda: lab.config(text=tr('Credits')))
            left = tk.Label(line, font=(self._F,9,'bold'), fg=C['accent'], bg=C['card'], anchor='w', bd=0, pady=0)
            left.pack(side='left', padx=(2,0))
            self._cards[key]['credit'] = line, left
        if base(key) == 'cursor' or base(key) in cli_login.PROGRAMS or collectors.needs_key(key):
            self._cards[key]['ask'] = self._build_sign_in(card, key)

    def _build_sign_in(self, card, key):
        """What a card shows instead of its rows while nobody is signed in. Returns (frame, update)."""
        C = self._C
        ask = tk.Frame(card, bg=C['card'])
        title = tk.Label(ask, font=(self._F,10,'bold'), fg=C['text'], bg=C['card'], anchor='w', justify='left')
        text = tk.Label(ask, font=(self._F,8), fg=C['muted'], bg=C['card'], anchor='w', justify='left',
                        wraplength=300)         # the window is measured before the card has its width
        foot = tk.Frame(ask, bg=C['card'])
        foot.pack(fill='x', pady=(2,0))
        text.pack(fill='x', pady=(2,0))
        needs_key = collectors.needs_key(key)
        button = self._framed(foot, '', lambda: self._cursor_sign_in(key) if base(key) == 'cursor' else
                              self._open_config(key) if needs_key else self._cli_sign_in(key))
        button.master.pack(side='right')                 # beside the title: a card with one row has no height for it below
        title.pack(in_=foot, side='left', fill='x')
        foot.lower()
        ask.bind('<Configure>', lambda e: text.config(wraplength=max(1, e.width - 4)))

        def update():
            state = cursor_login.state(key)
            title.config(text=tr('Waiting for your browser…' if state == 'waiting' else SIGN_IN))
            text.config(text=tr({'waiting': 'Confirm the sign-in on Cursor’s page.',
                                 'failed': 'Cursor did not confirm the sign-in. Try again.',
                                 'store': 'Windows could not store or delete the sign-in.'}.get(
                                     state, 'Cursor’s page opens in your browser. Sign in there with this account, not the other one.'
                                     if is_account(key) else
                                     'Cursor’s page opens in your browser. The sign-in is kept encrypted on this computer.')))
            self._button_text(button, tr('Cancel' if state == 'waiting' else 'Sign in'))

        def update_cli():
            name, state = cli_login.PROGRAMS[base(key)][0], cli_login.state(key)
            if (self._meta.get(key) or {}).get('sign_in') == 'program':
                words = (tr('{} is not installed', name), tr('ClaWus reads the limits through it. Install it, then sign in here.'),
                         tr('Install'))
            elif state == 'waiting':
                words = tr('Waiting for your browser…'), tr('Finish the sign-in in the window of {}.', name), tr('Cancel')
            else:
                words = (tr(SIGN_IN), tr('The sign-in was not finished. Try again.') if state else
                         tr('{} opens in a window of its own. Choose OpenCode Go there and sign in.' if base(key) == 'opencode' else
                            '{} opens in a window of its own; you sign in through your browser.', name), tr('Sign in'))
            title.config(text=words[0])
            text.config(text=words[1])
            self._button_text(button, words[2])

        def update_key():
            title.config(text=tr(SIGN_IN))
            text.config(text=tr('This account needs a Mistral API key of its own.' if base(key) == 'mistral' else
                                'ClaWus reads these limits with an API key of your {} plan.', self._key_from(key)[0]))
            self._button_text(button, tr('Connect'))
        if base(key) != 'cursor':
            update = update_key if needs_key else update_cli
        self._worded(update)
        return ask, update

    def _key_from(self, key):
        """(whose key an account needs, the page where it is made)"""
        return collectors.KEYED.get(base(key)) or ('Mistral', api_usage.PROVIDERS['mistral'][2])

    def _delete_key(self, key):
        """The first account of a service that is read with a key: its card stays and asks for another one."""
        try:
            api_usage.keep_account_key(key, None)
        except Exception as exc:
            from tkinter import messagebox
            collectors._dbg(f'{key}: key not deleted: {type(exc).__name__}')
            messagebox.showerror('ClaWus', tr('Windows could not store or delete the key.'), parent=self._cfg_dlg)
            return
        collectors.forget_account(key)
        getattr(self, '_remote', {}).pop(key, None)
        self._scan_generation += 1
        self._cfg_dlg.destroy()
        self._recompute()
        self._rescan(force=True)

    def _cli_sign_in(self, key):
        """The button on the card of a service that has its own program."""
        if (self._meta.get(key) or {}).get('sign_in') == 'program':
            webbrowser.open(cli_login.PROGRAMS[base(key)][2])
        elif cli_login.state(key) == 'waiting':
            cli_login.cancel(key)
        else:
            cli_login.start(key, lambda: self._cli_signed(key))
        self._refresh_cards()

    def _cli_signed(self, key):
        """In the background: the sign-in's window has closed."""
        collectors.forget([key])
        try:
            self._root.after(0, lambda: (self._refresh_cards(), self._rescan_force()))
        except RuntimeError:                             # the app is closing
            pass

    def _cursor_sign_in(self, key='cursor'):
        if cursor_login.state(key) == 'waiting':
            cursor_login.cancel(key)
        else:
            cursor_login.start(lambda: self._cursor_signed(key), key)
        self._refresh_cards()

    def _cursor_signed(self, key='cursor'):
        """In the background: the browser is done, or it took too long."""
        collectors.forget([key])
        try:
            self._root.after(0, lambda: (self._refresh_cards(), self._rescan_force()))
        except RuntimeError:                             # the app is closing
            pass

    def _cursor_out_click(self, key='cursor'):
        """Sign out on the card: the first click asks, a second one within four seconds does it."""
        out = self._cards[key]['out']
        if out.cget('text') == tr('Sign out?'):
            out.config(text=tr('Sign out'), fg=self._C['muted'])
            self._cursor_sign_out(key=key)
            return
        out.config(text=tr('Sign out?'), fg=self._C['accent'])

        def back():
            try:
                out.config(text=tr('Sign out'), fg=self._C['muted'])
            except tk.TclError:                          # rebuilt meanwhile
                pass
        self._root.after(4000, back)

    def _cursor_sign_out(self, dialog=None, key='cursor'):
        gone = cursor_login.sign_out(key)
        collectors.forget([key])
        if dialog:
            dialog.destroy()
        self._refresh_cards()
        self._rescan_force()
        if not gone:
            from tkinter import messagebox
            messagebox.showerror('ClaWus', tr('Windows could not store or delete the sign-in.'), parent=self._pop)

    def _build_api_card(self, card, name):
        """What one connected API costs; a click opens its page. Without a name: the offer to connect one."""
        C, f = self._C, self._F

        def label(parent, size=8, color='muted', bold=False):
            return tk.Label(parent, font=(f, size, 'bold') if bold else (f, size), fg=C[color], bg=C['card'],
                            anchor='w', justify='left')

        head = tk.Frame(card, bg=C['card'])
        head.pack(fill='x', pady=(0,6))
        dot = tk.Label(head, text='  ', bg=NO_READING, width=2)
        dot.pack(side='left')
        title = label(head, 10, 'text', True)
        title.config(text=api_usage.title(name, self._api().data.get(name), True) if name else 'API')
        if name:                         # before the title, which a long name makes wide
            tk.Button(head, text='...', bd=0, width=3, font=(f,9,'bold'), fg=C['muted'], bg=C['card'],
                      activebackground=C['card'], activeforeground=C['accent'], cursor='hand2',
                      command=lambda: self._open_api(name)).pack(side='right')
        title.pack(side='left', padx=(6,4))
        if not name:
            text = label(card, 9)
            text.pack(fill='x', pady=(5,8))
            self._worded(lambda: text.config(text=tr('Connect a key to see here what your API costs.')))
            foot = tk.Frame(card, bg=C['card'])
            foot.pack(fill='x')
            join = self._framed(foot, '', self._open_api)
            join.master.pack(side='left')
            self._worded(lambda: self._button_text(join, tr('Connect')))
            card.bind('<Configure>', lambda e: text.config(wraplength=max(1, e.width - self._px(28))))
            return
        sums = tk.Frame(card, bg=C['card'])
        sums.pack(fill='x', expand=True)
        what, today = label(sums), label(sums)
        what.pack(side='left')
        today.pack(side='right')
        total = label(card, 14, 'text', True)
        total.pack(fill='x')
        row = tk.Frame(card, bg=C['card'])
        row.pack(fill='x', expand=True)
        pct = tk.Label(row, font=(f,9,'bold'), fg=C['text'], bg=C['card'], width=5, anchor='e')
        bar = tk.Canvas(row, width=92, height=14, bg=C['card'] if self._pixel else C['track'], highlightthickness=0, bd=0)
        bar.pixel = self._pixel
        bar.bind('<Configure>', lambda _e: self._paint_bar(bar))
        limit, state = label(card), label(card)
        limit.pack(fill='x')
        state.pack(fill='x', expand=True)
        card.bind('<Configure>', lambda e: [text.config(wraplength=max(1, e.width - self._px(28))) for text in (limit, state)])
        for part in (card, head, dot, title, sums, what, today, total, row, pct, bar, limit, state):
            part.config(cursor='hand2')
            part.bind('<ButtonRelease-1>', lambda _e: self._open_api(name))
        self._api_cards[name] = dict(dot=dot, title=title, what=what, today=today, total=total, pct=pct, bar=bar, limit=limit, state=state)

    _api_cards = {}
    _api_drawn = None                    # the version of the readings on the cards
    _api_job = None

    def _refresh_apis(self):
        import api_chart                                 # it draws with this module
        C, store = self._C, self._api()
        self._api_drawn, left = store.version, self.S.get('show') == 'left'
        for name, card in self._api_cards.items():
            row = store.data.get(name)
            if not row:                                  # deleted a moment ago: the cards are built again on the way back
                continue
            now, wrong = api_chart.brief(row, left), store.failed.get(name)
            card['title'].config(text=api_usage.title(name, row, True))
            for key in ('what', 'total', 'today', 'limit'):
                card[key].config(text=now[key])
            used = now['used']
            if used is None:
                card['pct'].pack_forget()
                card['bar'].pack_forget()
            else:
                shown = max(0, 100 - used) if left else used
                card['pct'].config(text=f'{min(shown, 999):.0f}%', fg=self.level_color(used))
                card['pct'].pack(side='right')
                card['bar'].pack(side='left', padx=(0,4), fill='x', expand=True)
                self._draw_bar(card['bar'], min(shown, 100), self.level_color(used))
            card['state'].config(text=api_chart.problem(wrong) if wrong else now['until'], fg=C['avoid_hi' if wrong else 'muted'])
            pcts = self._pcts('api:' + name)             # a low balance too, as on the tray icon
            card['dot'].config(bg=self.level_color(max(pcts)) if pcts else C['accent'])

    def _api_sync(self, asked=False):
        """Renew the readings of the connected APIs, also while the popup is closed. The store asks each at most once an hour."""
        self._api().refresh(asked)
        self._api_follow()

    def _api_follow(self):
        """Put the answers on the cards as they arrive."""
        if self._api_job:
            self._root.after_cancel(self._api_job)
            self._api_job = None
        store = self._api()
        if self._api_drawn != store.version:
            self._refresh_apis()
            self._draw_icon()
            self._alert(services=False)
        if store.busy:
            self._api_job = self._root.after(500, self._api_follow)

    # ── settings bar ─────────────────────────────────────────────────────────
    def _mk_settings(self, p):
        """The panel under the Settings button of the header. It lies over the cards while it is open."""
        C = self._C
        self._panel = panel = tk.Frame(p, bg=C['card'], padx=14, pady=10, highlightbackground=C['muted'],
                                       highlightthickness=2 if self._pixel else 1)
        panel.columnconfigure(1, weight=1)

        def label(name):
            row = panel.grid_size()[1]
            lab = tk.Label(panel, font=(self._F,9), fg=C['text'], bg=C['card'])
            self._worded(lambda: lab.config(text=tr(name)))
            lab.grid(row=row, column=0, sticky='w', padx=(0,16), pady=4)
            self._hover_help(lab, SETTING_HELP[name])
            return row

        def combo(name, var, values, changed, words=None):
            row = label(name)
            cb = self._combo(panel, var, values, 14, words)
            cb.grid(row=row, column=1, sticky='ew', pady=4)
            cb.bind('<<ComboboxSelected>>', changed)
            self._hover_help(cb, SETTING_HELP[name])

        self._sv = tk.StringVar(value=self.S.get('style', 'Pixel'))
        combo('Style', self._sv, STYLES, self._on_style)
        self._tv = tk.StringVar(value=self.S['theme'])
        combo('Theme', self._tv, THEME_NAMES, self._on_theme)
        self._fv = tk.StringVar(value=self.S['cf'])
        combo('Filter', self._fv, list(FILTERS), self._on_filter, tr)

        f = tk.Frame(panel, bg=C['card'])
        f.grid(row=label('Limits'), column=1, sticky='w', pady=4)
        self._lv = tk.BooleanVar(value=self.S['show'] == 'left')
        used = tk.Label(f, font=(self._F,9), bg=C['card'], cursor='hand2')
        left = tk.Label(f, font=(self._F,9), bg=C['card'], cursor='hand2')
        self._worded(lambda: (used.config(text=tr('Used')), left.config(text=tr('Left'))))
        pill = self._check(f, '', self._lv, self._on_show, self._pills)
        for part in (used, pill, left):
            part.pack(side='left')
            self._hover_help(part, SETTING_HELP['Limits'])
        self._sides = (used, left)
        for side, lab in ((False, used), (True, left)):
            lab.bind('<Button-1>', lambda _e, side=side: (self._lv.set(side), self._on_show()))
        self._show_side()

        self._suv = tk.BooleanVar(value=self.S['startup'])
        tick = self._check(panel, tr('Start with Windows'), self._suv, self._on_startup)
        tick.grid(row=panel.grid_size()[1], column=0, columnspan=2, sticky='w', pady=4)
        self._worded(lambda: tick.config(text=tr('Start with Windows')))
        self._hover_help(tick, SETTING_HELP['Startup'])

        foot = tk.Frame(panel, bg=C['card'])
        foot.grid(row=panel.grid_size()[1], column=0, columnspan=2, sticky='ew', pady=(8,0))
        same = lambda: max(12, len(tr('Add')) + 2, len(tr('Refresh')))
        self._refresh_btn = again = self._framed(foot, '', self._check_again)
        self._worded(lambda: self._button_text(again, tr('Refresh'), same()))
        self._add_btn = add = self._framed(foot, '', lambda: self._add_menu(add))
        add.master.pack_configure(side='left')
        self._worded(lambda: self._button_text(add, tr('Add') + ' ▾', same()))
        self._hover_help(add, 'Show another service, or connect an API')

    # ── what the subscriptions cost ──────────────────────────────────────────
    _rates, _rates_at = None, 0
    _fees = None                         # the page with the prices, over the cards
    _fee_draft = {}                      # {card: {field: text}} typed but not saved, '' for the region: it outlives the page

    def _fee_rows(self):
        """The cards that stand for a subscription: every one on screen; the API has its own page."""
        return [k for k in SERVICES if self.S['services'].get(k, {}).get('enabled')]

    def _fee_plan(self, key, cfg=None):
        """The plan of a card; some services have no list of plans, they only say a name."""
        cfg = cfg or self.S['services'][key]
        if cfg.get('plan') == 'Pro' and cfg['mode'] == 'auto' and cfg.get('tier'):
            return cfg['tier']
        return cfg.get('plan') or str(self._meta.get(key, {}).get('plan') or '')

    def _fee(self, key):
        """(price, currency) the user pays for a card, after a student discount, or None."""
        cfg = self.S['services'][key]
        price, unit = self._full_fee(key) or (None, subscriptions.currency(self._region()))
        price = subscriptions.less(price, subscriptions.discount(cfg))
        return None if price is None else (price, unit)

    def _full_fee(self, key):
        return subscriptions.fee(self.S['services'][key], self._region(), base(key), self._fee_plan(key))

    def _student(self, parent, off, plan):
        """A tick and a percentage for a student discount. `off`: what is set; `plan`: () -> (service, plan).
        The tick fills in the maker's own discount when it is known. Returns (frame, text, field)."""
        box = tk.Frame(parent, bg=self._C['card'])
        text = tk.StringVar(master=box, value=off if isinstance(off, str) else self._fee_fields((off, ''))[0])
        on = tk.BooleanVar(master=box, value=bool(text.get()))

        def ticked():
            wanted = on.get()
            known = subscriptions.student(*plan()) if wanted else None
            text.set(self._fee_fields((known, ''))[0])
            if wanted and not known:
                on.set(True)                             # emptied the field: the tick waits for a percentage
                field.focus_set()
        tick = self._check(box, '', on, ticked)
        tick.pack(side='left', padx=(0,4))
        field = self._entry(box, text, 6)
        field.master.pack(side='left')
        text.trace_add('write', lambda *_: on.set(bool(text.get().strip())))
        box.tick, box.on = tick, on                      # Tk forgets a variable once Python lets go of it
        return box, text, field

    def _region(self):
        return self.S.get('region') or 'XX'

    def _fee_sum(self, sums, region):
        """One sum in the region's currency, "≈" when it was converted, or one per currency."""
        import api_chart                                 # it draws with this module
        into = subscriptions.currency(region)
        parts = subscriptions.total(sums, into, self._rates or self.S.get('rates'))
        mixed = len(parts) == 1 and any(unit != into and value for value, unit in sums) and parts[0][1] == into
        return ('≈ ' if mixed else '') + ' + '.join(api_chart.money(*part) for part in parts) if parts else '–'

    def _ask_rates(self):
        """The day's exchange rates, asked for only when the page with the prices is opened."""
        if self._rates and time.time() - self._rates_at < 12 * 3600:
            return
        got = []

        def ask():
            try:
                got.append(subscriptions.read_rates(collectors._response))
            except Exception as exc:
                collectors._dbg('rates: ' + type(exc).__name__)
                got.append(None)

        def look():
            if not got:
                self._root.after(200, look)
            elif got[0]:
                self._rates, self._rates_at = got[0], time.time()
                if self._fees:
                    self._add_fees()
        threading.Thread(target=ask, daemon=True).start()
        self._root.after(200, look)

    def _open_fees(self):
        """Show the prices of the subscriptions in the place of the cards."""
        if self._fees:
            return
        if not self._visible:
            self._show()
        if self._office:
            self._office.close()
        self._close_settings()
        self._name_tabs('fees')
        self._close_tokens()
        self._fees = self._fee_page()
        self._name_tabs()
        self._fit_height()
        self._ask_rates()
        self._fees.focus_force()                         # for Escape

    def _close_fees(self):
        """Back to the cards. True if the page was there. What was typed and not saved waits for the next time."""
        old, self._fees = self._fees, None
        if not old:
            return False
        old.destroy()
        self._name_tabs()
        return True

    def _renew_fees(self):
        """Another style or language, or other prices: the open page is built again."""
        if self._fees:
            self._fees.destroy()
            self._fees = self._fee_page()
            self._name_tabs()
            self._fit_height()

    def _fee_page(self):
        C, kept, draft = self._C, len(self._words), self._fee_draft
        page = tk.Frame(self._grid, bg=C['card'], highlightbackground=C['border'], highlightthickness=2 if self._pixel else 1)
        top = tk.Frame(page, bg=C['card'])
        top.pack(fill='x', padx=16, pady=(10,6))
        tk.Label(top, text=tr('Subscriptions'), font=(self._F,13,'bold'), fg=C['text'], bg=C['card']).pack(side='left')
        self._fee_region = region = tk.StringVar(master=page, value=draft.get('', self._region()))
        names = sorted(subscriptions.REGIONS, key=lambda c: (c == 'XX', tr(subscriptions.REGIONS[c][0])))
        self._combo(top, region, names, 20, lambda c: tr(subscriptions.REGIONS[c][0])).pack(side='right')
        tk.Label(top, text=tr('Region'), font=(self._F,9), fg=C['muted'], bg=C['card']).pack(side='right', padx=(0,8))

        sums = tk.Frame(page, bg=C['card'])
        sums.pack(fill='x', padx=16)
        self._fee_out = []
        for column, (head, color) in enumerate((('Total per month', 'accent'), ('Paid so far (estimate)', 'text'))):
            tk.Label(sums, text=tr(head), font=(self._F,9), fg=C['muted'], bg=C['card']
                     ).grid(row=0, column=column, sticky='w', padx=(0,40))
            out = tk.Label(sums, font=(self._F,14,'bold'), fg=C[color], bg=C['card'])
            out.grid(row=1, column=column, sticky='w', padx=(0,40))
            self._fee_out.append(out)
        # only there while something is not saved
        self._fee_btns = btns = tk.Frame(sums, bg=C['card'])
        sums.columnconfigure(2, weight=1)
        same = max(8, len(tr('Save')), len(tr('Cancel')))
        self._framed(btns, tr('Save'), self._save_fees, same, strong=True).master.pack_configure(padx=(8,0))
        self._framed(btns, tr('Cancel'), self._undo_fees, same)

        body = tk.Frame(page, bg=C['card'])
        body.pack(fill='x', padx=16, pady=(8,0))
        for column, head in ((0, 'Service'), (1, 'Plan'), (2, 'Per month'), (4, 'Student discount (%)'), (5, 'You pay'),
                             (6, 'Since (month.year)')):
            tk.Label(body, text=tr(head), font=(self._F,8), fg=C['muted'], bg=C['card']
                     ).grid(row=0, column=column, columnspan=2 if column == 2 else 1, sticky='w', padx=(0,8))
            body.columnconfigure(column, weight=column not in (2, 6))
        self._fee_vars = {}
        for row, key in enumerate(self._fee_rows(), 1):
            cfg = self.S['services'][key]
            tk.Label(body, text=SERVICES[key]['name'], font=(self._F,9,'bold'), fg=C['text'], bg=C['card']
                     ).grid(row=row, column=0, sticky='w', padx=(0,8), pady=3)
            tk.Label(body, text=self._fee_plan(key) or '–', font=(self._F,9), fg=C['muted'], bg=C['card']
                     ).grid(row=row, column=1, sticky='w', padx=(0,8))
            since = str(cfg.get('since') or '')
            v = self._fee_vars[key] = dict(price=tk.StringVar(master=page), unit=tk.StringVar(master=page),
                                           since=tk.StringVar(master=page, value=f'{since[5:]}.{since[:4]}' if since else ''), known=None)
            self._offer_fee(key, cfg.get('fee') and self._full_fee(key))
            price = self._entry(body, v['price'], 8)
            price.master.grid(row=row, column=2, sticky='w', padx=(0,4))
            self._combo(body, v['unit'], subscriptions.CURRENCIES, 5).grid(row=row, column=3, sticky='w', padx=(0,8))
            start = self._entry(body, v['since'], 8)
            start.master.grid(row=row, column=6, sticky='w')
            v['student'], v['off'], off = self._student(body, subscriptions.discount(cfg), lambda k=key: (base(k), self._fee_plan(k)))
            v['student'].grid(row=row, column=4, sticky='w', padx=(0,8))
            v['pays'] = tk.Label(body, font=(self._F,9), fg=C['text'], bg=C['card'])
            v['pays'].grid(row=row, column=5, sticky='w', padx=(0,8))
            v['fields'] = price, start, off
            v['offered'].update(since=v['since'].get(), off=v['off'].get())
            for name, text in draft.get(key, {}).items():
                v[name].set(text)
        region.trace_add('write', lambda *_: self._fee_region_changed())
        self._fee_note = tk.Label(page, font=(self._F,8), fg=C['muted'], bg=C['card'], justify='left', anchor='w',
                                  wraplength=popup_width(self._cols) - 80)
        self._fee_note.pack(fill='x', padx=16, pady=(8,8))
        for v in self._fee_vars.values():
            for name in ('price', 'unit', 'since', 'off'):
                v[name].trace_add('write', lambda *_: self._add_fees())
        self._add_fees()
        del self._words[kept:]                           # a new language builds the page again
        screens.scale_tree(page, self._scale)
        px = self._px
        page.place(x=px(4), y=px(4), relwidth=1, relheight=1, width=-px(8), height=-px(8))
        return page

    def _undo_fees(self):
        self._fee_draft = {}
        self._renew_fees()
        self._fees.focus_set()                           # the field that had it is gone

    def _offer_fee(self, key, own=None):
        """Put the user's own price, or the known one of the region, into the fields."""
        v, region = self._fee_vars[key], self._fee_region.get()
        v['known'] = subscriptions.known(region, base(key), self._fee_plan(key))
        price, unit = self._fee_fields(own or v['known'], region)
        v.setdefault('offered', {}).update(price=price, unit=unit)
        v['price'].set(price)
        v['unit'].set(unit)

    def _fee_fields(self, fee, region=None):
        """A price as its two fields show it: (text, currency)."""
        price, unit = fee or (None, subscriptions.currency(region or self._region()))
        text = '' if price is None else f'{price:.2f}'.removesuffix('.00')
        return text if language.current == 'en' else text.replace('.', ','), unit

    def _fee_region_changed(self):
        """Another region: its known prices, but what the user entered stays."""
        for key, v in self._fee_vars.items():
            try:
                price = subscriptions.parse_price(v['price'].get())
            except ValueError:
                continue
            if price is None or (price, v['unit'].get()) == v['known']:
                self._offer_fee(key)
            else:
                v['known'] = subscriptions.known(self._fee_region.get(), base(key), self._fee_plan(key))
        self._add_fees()

    def _read_fees(self):
        """{card: (price or None, currency, since, discount or None)} of the fields, and whether all of them can be read."""
        out, good = {}, True
        for key, v in self._fee_vars.items():
            read = []
            for field, text, parse in zip(v['fields'], (v['price'].get(), v['since'].get(), v['off'].get()),
                                          (subscriptions.parse_price, subscriptions.parse_since, subscriptions.parse_discount)):
                try:
                    read.append(parse(text))
                    field.config(highlightbackground=self._C['muted'], highlightcolor=self._C['accent'])
                except ValueError:
                    read.append(None)
                    good = False
                    field.config(highlightbackground=self._C['avoid'], highlightcolor=self._C['avoid'])
            out[key] = read[0], v['unit'].get(), read[1], read[2]
        return out, good

    def _add_fees(self):
        """After every change: the sums, what the user pays, and whether there is something to save."""
        rows, _good = self._read_fees()
        typed = {key: {name: v[name].get() for name, text in v['offered'].items() if v[name].get() != text}
                 for key, v in self._fee_vars.items()}
        self._fee_draft = {key: texts for key, texts in typed.items() if texts}
        if self._fee_region.get() != self._region():
            self._fee_draft[''] = self._fee_region.get()
        if self._fee_draft:
            self._fee_btns.grid(row=0, column=2, rowspan=2, sticky='e')
        else:
            self._fee_btns.grid_remove()
        import api_chart                                 # it draws with this module
        pays = {key: (subscriptions.less(price, off), unit, since) for key, (price, unit, since, off) in rows.items()}
        for key, (price, unit, _since) in pays.items():
            self._fee_vars[key]['pays'].config(text='–' if price is None else api_chart.money(price, unit))
        month = [(price, unit) for price, unit, _since in pays.values() if price is not None]
        paid = [(price * subscriptions.payments(since), unit) for price, unit, since in pays.values() if price is not None and since]
        self._fee_out[0].config(text=self._fee_sum(month, self._fee_region.get()))
        self._fee_out[1].config(text=self._fee_sum(paid, self._fee_region.get()))
        missing = sum(price is None for price, _unit, _since in pays.values())
        self._fee_note.config(text=(tr('Without a price: {}. Enter what you pay.', missing) + '\n' if missing else '') + tr(
            'Known prices are of {}, for the web, with VAT (US: before tax). An app store or a discount can differ: then enter your own. '
            'Paid so far counts every month at this price.', language.day(datetime.date.fromisoformat(subscriptions.READ), True)) + '\n' + tr(
            'Student discount: tick it if you have one. ClaWus knows those of Mistral Pro and GitHub Copilot; for the others enter the percentage.'))

    def _save_fees(self):
        rows, good = self._read_fees()
        if not good or not self._fee_draft:
            return
        before = self.S.get('region', ''), copy.deepcopy(self.S['services'])
        self.S['region'] = self._fee_region.get()
        if self._rates:
            self.S['rates'] = self._rates               # for the sum in the settings until they are asked again
        for key, (price, unit, since, off) in rows.items():
            cfg = self.S['services'][key]
            cfg.pop('fee', None)
            cfg.pop('since', None)
            cfg.pop('student', None)
            if price is not None and (price, unit) != self._fee_vars[key]['known']:
                cfg['fee'] = [price, unit]
            if since:
                cfg['since'] = since
            if off:
                cfg['student'] = off
        if save_cfg(self.S) is False:
            from tkinter import messagebox
            self.S['region'], self.S['services'] = before
            messagebox.showerror('ClaWus', tr('Could not save your settings.'), parent=self._pop)
            return
        self._undo_fees()                                # all of it is saved now

    _settings_open = False

    def _toggle_settings(self):
        if not self._close_settings():
            self._settings_open = True
            if self._office:
                self._office.close()
            self._place_settings()

    def _place_settings(self):
        """Show or hide the panel of the style on screen, as `_settings_open` says."""
        if self._settings_open:
            # under the header; its right edge is the one of the language list
            self._panel.place(relx=1, x=-self._px(54), y=self._px(40), anchor='ne')
            self._panel.lift()
            self._panel.focus_set()                      # for Escape
        else:
            self._panel.place_forget()

    def _close_settings(self):
        """True if the panel was open."""
        was, self._settings_open = self._settings_open, False
        self._close_add()
        self._place_settings()
        return was

    def _clicked_popup(self, event):
        """A click beside the Add list closes it, a click beside the settings closes them."""
        self._close_add()
        inside = str(event.widget)
        if self._settings_open and event.widget is not self._settings_btn and \
                inside != str(self._panel) and not inside.startswith(str(self._panel) + '.'):
            self._close_settings()

    def _height(self):
        """What the style on screen needs: its cards, or the settings where those are taller."""
        return max(self._outer.winfo_reqheight(), self._px(40 + 10) + self._panel.winfo_reqheight())

    def _hidden(self):
        return [k for k in SERVICES if k not in self._shown()]

    def _add_menu(self, button):
        """The services without a card, listed at the button; a click brings one back."""
        if self._close_add() or time.monotonic() - self._add_closed < .3:
            return                   # a second click on Add only closes the list
        C = self._C
        self._add_list = win = tk.Toplevel(self._pop, bg=C['muted'], padx=1, pady=1)
        win.overrideredirect(True)
        win.attributes('-topmost', True)
        found = collectors.installed()
        notes = {'login': 'found', 'program': 'Sign in', None: 'by hand'}
        rows = [(SERVICES[k]['name'], '' if is_own(k) else
                 tr('Sign in' if (k == 'cursor' or is_account(k)) and found.get(k) != 'login' else
                    'Connect' if k in collectors.KEYED and k not in found else
                    'needs agy' if k == 'antigravity' and found.get(k) == 'program' else notes[found.get(k)]),
                 lambda k=k: self._add_service(k) if is_own(k) or is_account(k) or k in found or k == 'cursor' else
                 self._open_config(k, adding=True))
                for k in sorted(self._hidden(), key=lambda k: ('login', 'program').index(found[k]) if k in found else 2)]
        for k in [k for k in SERVICES if k in collectors.SEVERAL]:
            more = self._new_account(k)
            if more and k in self._shown():
                rows.append((tr('{}: another account', SERVICES[k]['name'].split(' /')[0]), '',
                             lambda more=more: self._open_config(more, adding=True)))
        rows.append(('API', tr('Connect'), self._open_api))
        for text, note, command in rows:
            row = tk.Frame(win, bg=C['bg'], cursor='hand2')
            row.pack(fill='x')
            name = tk.Label(row, text=text, anchor='w', padx=8, pady=3, font=(self._F, 9), fg=C['text'], bg=C['bg'])
            name.pack(side='left')
            side = tk.Label(row, text=note, padx=8, font=(self._F, 9), fg=C['muted'], bg=C['bg'])
            side.pack(side='right')

            def paint(on, parts=(row, name, side)):
                for part in parts:
                    part.config(bg=C['accent' if on else 'bg'])
                parts[1].config(fg=C['on_accent' if on else 'text'])
                parts[2].config(fg=C['on_accent' if on else 'muted'])
            row.bind('<Enter>', lambda _e, paint=paint: paint(True))
            row.bind('<Leave>', lambda _e, paint=paint: paint(False))
            for part in (row, name, side):
                part.bind('<ButtonRelease-1>', lambda _e, command=command: (self._close_settings(), command()))
        screens.scale_tree(win, self._scale)
        win.update_idletasks()
        frame = button.master
        width = max(frame.winfo_width(), win.winfo_reqwidth())
        x = min(frame.winfo_rootx(), self._pop.winfo_rootx() + self._W - width - 8)
        height, y = win.winfo_reqheight(), frame.winfo_rooty() + frame.winfo_height() + 3
        if y + height > self._work_area()[3]:            # no room below the button
            y = max(self._work_area()[1], frame.winfo_rooty() - height - 3)
        win.geometry(f'{width}x{height}+{x}+{y}')
        win.bind('<Escape>', lambda _e: self._close_add())
        win.bind('<FocusOut>', lambda _e: self._close_add())
        win.focus_force()

    _add_list = None
    _add_closed = 0

    def _close_add(self):
        win, self._add_list = self._add_list, None
        if win is None:
            return False
        self._add_closed = time.monotonic()
        win.destroy()
        return True

    @staticmethod
    def _new_key():
        return next(f'own-{n}' for n in range(1, 99) if f'own-{n}' not in SERVICES)

    @staticmethod
    def _new_account(service):
        """The key of one more account of this service; None when there are enough."""
        return next((k for k in (f'{service}-{n}' for n in range(2, collectors.MAX_ACCOUNTS + 1)) if k not in SERVICES), None)

    def _add_service(self, key):
        before = self.S['services'][key]
        self.S['services'][key] = cfg = dict(copy.deepcopy(before), enabled=True)
        cfg.pop('count', None)
        if save_cfg(self.S) is False:
            from tkinter import messagebox
            self.S['services'][key] = before
            messagebox.showerror('ClaWus', tr('Could not save your settings.'), parent=self._pop)
            return
        self._scan_generation += 1
        getattr(self, '_remote', {}).pop(key, None)
        if cfg['mode'] == 'auto':
            self._waiting = set(self._waiting) | {key}
        self._relayout()
        self._sync_settings(key)
        self._recompute()
        self._rescan(force=True)

    def _reveal(self, win):
        reveal(win)

    def _title_bar(self, win):
        theme_title(win, self._C)

    def _framed(self, parent, text, command, width=8, strong=False):
        """A quiet button with a thin frame; the `strong` one is filled with the accent colour."""
        C = self._C
        fg, bg, on = ('on_accent', 'accent', 'on_accent') if strong else ('text', 'bg', 'accent')
        button = screens.box(parent, lambda frame: tk.Button(
            frame, text=text, width=max(width, len(text)), bd=0, relief='flat',
            font=(self._F, 9, 'bold') if strong else (self._F, 9), fg=C[fg], bg=C[bg], activeforeground=C[on],
            activebackground=C[bg], cursor='hand2', command=command), bg=C['accent' if strong else 'muted'], padx=1, pady=1)
        button.master.pack(side='right')
        return button

    @staticmethod
    def _button_text(button, text, width=8):
        button.config(text=text, width=max(width, len(text)))
        screens.fit_box(button.master)

    def _show_side(self):
        """The side of the Used / Left switch that counts is bright, the other one quiet."""
        for lab, on in zip(self._sides, (self.S['show'] == 'used', self.S['show'] == 'left')):
            lab.config(fg=self._C['text' if on else 'muted'])

    def _hover_help(self, widget, text):
        """A small note above `widget` while the mouse rests on it. Windows does not always report that
        the mouse left (the popup closes, a drop-down opens), so the note also checks by itself."""
        def over():
            try:
                return self._visible and widget.winfo_containing(*widget.winfo_pointerxy()) is widget
            except (tk.TclError, KeyError):         # rebuilt meanwhile, or over a drop-down's list
                return False

        def show():
            self._tip_job = None
            note = text() if callable(text) else tr(text)
            if not note or not over():
                return
            C = self._C            # read now: a theme change recolours without a rebuild
            self._tip = t = tk.Toplevel(self._pop)
            t.withdraw()
            t.overrideredirect(True)
            t.attributes('-topmost', True)
            tk.Label(t, text=note, justify='left', font=(self._F,9),
                     fg=C['text'], bg=C['bg'], padx=8, pady=6,
                     highlightbackground=C['border'], highlightthickness=1).pack()
            screens.scale_tree(t, self._scale)
            t.update_idletasks()
            left, _top, right, _bottom = self._work_area()
            x = max(left, min(widget.winfo_rootx(), right - t.winfo_reqwidth() - 8))
            y = widget.winfo_rooty() - t.winfo_reqheight() - 4
            if y < _top:                             # no room above
                y = widget.winfo_rooty() + widget.winfo_height() + 4
            t.geometry(f'+{x}+{y}')
            t.deiconify()
            self._tip_job = self._root.after(150, watch)

        def watch():
            self._tip_job = None
            if over():
                self._tip_job = self._root.after(150, watch)
            else:
                self._close_tip()

        def enter(_e):
            self._close_tip()
            self._tip_job = self._root.after(400, show)

        widget.bind('<Enter>', enter, add='+')
        widget.bind('<Leave>', lambda _e: self._close_tip(), add='+')
        widget.bind('<ButtonPress>', lambda _e: self._close_tip(), add='+')

    _tip = _tip_job = None

    def _close_tip(self):
        """Take the note away, or the one that is about to show."""
        job, self._tip_job = self._tip_job, None
        if job:
            self._root.after_cancel(job)
        tip, self._tip = self._tip, None
        if tip:
            tip.destroy()

    # ── per-service limit config dialog ──────────────────────────────────────
    def _open_config(self, key, adding=False):
        """The settings of one service. `adding`: it has no card yet, so start with entering by hand
        unless it can be read with a key or is another account."""
        C = self._C
        dlg = tk.Toplevel(self._pop)
        dlg.withdraw()
        dlg.title(tr('ClaWus Limits'))
        dlg.configure(bg=C['bg'])
        dlg.resizable(False, False)
        dlg.attributes('-topmost', True)
        dlg.bind('<Escape>', lambda _event: dlg.destroy())
        self._cfg_dlg = dlg
        self._cfg_drafts = copy.deepcopy(self.S['services'])
        new = key not in SERVICES
        if adding:
            draft = self._cfg_drafts.setdefault(key, _default_service_cfg(key))
            draft.update(enabled=True, mode='auto' if is_account(key) or collectors.needs_key(key) else 'manual')
            if is_account(key) and base(key) in collectors.FOLDERS:
                draft['folder'] = collectors.new_folder(key)

        top = tk.Frame(dlg, bg=C['bg'])
        top.pack(fill='x', padx=16, pady=(14,8))
        tk.Label(top, text=tr('Name' if new else 'Service'), font=(self._F,10,'bold'),
                 fg=C['accent'], bg=C['bg']).pack(side='left')
        self._cfg_svc = tk.StringVar(value=key)
        names = {s['name']: k for k, s in SERVICES.items()}
        self._cfg_name = name = tk.StringVar(
            value=SERVICES[key]['name'] if not new else f"{SERVICES[base(key)]['name'].split(' /')[0]} {key.split('-')[1]}"
            if is_account(key) else '')
        if new:
            field = self._entry(top, name, 24)
            field.master.pack(side='right')
        else:
            field = self._combo(top, name, list(names), 20)
            field.pack(side='right')

            def picked(_event):
                self._cfg_svc.set(names[name.get()])
                self._rebuild_config_body()
            field.bind('<<ComboboxSelected>>', picked)

        self._cfg_body = tk.Frame(dlg, bg=C['card'], padx=14, pady=10, highlightbackground=C['border'],
                                  highlightthickness=2 if self._pixel else 1)
        self._cfg_body.pack(fill='both', padx=16)
        self._rebuild_config_body()

        btns = tk.Frame(dlg, bg=C['bg'])
        btns.pack(fill='x', padx=16, pady=(10,14))
        same = max(8, len(tr('Save')), len(tr('Cancel')))
        self._framed(btns, tr('Save'), self._save_config, same, strong=True).master.pack_configure(padx=(8,0))
        self._framed(btns, tr('Cancel'), dlg.destroy, same)
        screens.scale_tree(dlg, self._scale)
        self._title_bar(dlg)
        dlg.update_idletasks()
        left, top_edge, right, bottom = self._work_area()
        x = self._pop.winfo_rootx() + (self._W - dlg.winfo_reqwidth()) // 2
        y = self._pop.winfo_rooty() + 40
        dlg.geometry('+%d+%d' % (max(left + 8, min(x, right - dlg.winfo_reqwidth() - 24)),
                                 max(top_edge + 8, min(y, bottom - self._px(432)))))
        reveal(dlg)
        if new and dlg.winfo_exists():
            field.focus_set()

    # What is read, asked, shared and never sent. README.md, Privacy, says the same in more words.
    READS = (
        ('Read on this computer',
         'The sign-ins and logs of the AI tools you use here. From the logs ClaWus takes only token counts, '
         'limits, times and model names.'),
        ('Asked over the internet',
         'Anthropic, Mistral, Cursor, OpenCode and Nous (Hermes) are asked for your usage with your own sign-in. Codex, Antigravity, '
         'Copilot and Grok are read through their own programs, which ask OpenAI, Google, GitHub and xAI. GLM (z.ai), Kimi Code and '
         'MiniMax are asked with the API key you enter. GitHub is asked after the start and then '
         'once a day for a new version. If you connect an API, its provider is asked for your costs once an hour. '
         'The European Central Bank is asked for exchange rates when you open the prices of your subscriptions.'),
        ('Shared on this computer',
         'A small file for Pixel AI Orchestra with percentages, model names and daily token counts. '
         'It stays on this computer.'),
        ('Never sent',
         'Your chats. A sign-in or a key goes only to the company it belongs to. ClaWus has no server and no account '
         'of its own.'))
    _about = None

    _new_here = False

    def _explain(self):
        """Say what ClaWus reads and where it asks: on the first start, and from the tray menu."""
        if self._about and self._about.winfo_exists():
            self._about.lift()
            self._about.focus_force()
            return
        C = self._C
        if not self._visible:
            self._aim()                                  # the screen of the tray icon that was clicked
        self._about = dlg = tk.Toplevel(self._pop)
        dlg.withdraw()
        dlg.title(tr('What ClaWus reads'))
        dlg.configure(bg=C['bg'])
        dlg.resizable(False, False)
        dlg.attributes('-topmost', True)
        asks = self._new_here and not self.S['use']      # the first start also asks which cards to show
        for key in ('<Escape>', '<Return>')[:1 if asks else 2]:
            dlg.bind(key, lambda _event: dlg.destroy())
        tk.Label(dlg, text=tr('What ClaWus reads'), font=(self._F,12,'bold'), fg=C['accent'], bg=C['bg']
                 ).pack(anchor='w', padx=16, pady=(14,8))
        card = tk.Frame(dlg, bg=C['card'], padx=14, pady=4, highlightbackground=C['border'],
                        highlightthickness=2 if self._pixel else 1)
        card.pack(fill='both', padx=16)
        for head, text in self.READS:
            tk.Label(card, text=tr(head), font=(self._F,9,'bold'), fg=C['text'], bg=C['card']
                     ).pack(anchor='w', pady=(6,0))
            tk.Label(card, text=tr(text), font=(self._F,9), fg=C['muted'], bg=C['card'], wraplength=430,
                     justify='left').pack(anchor='w', pady=(0,6))
        foot = tk.Frame(dlg, bg=C['bg'])
        foot.pack(fill='x', padx=16, pady=(10,14))
        tk.Label(foot, text=tr('To stop reading a service, click ... on its card and switch it off. '
                               'Right-click the tray icon to read this again.'),
                 font=(self._F,8), fg=C['muted'], bg=C['bg'], wraplength=340, justify='left').pack(side='left')
        if asks:
            ask = tk.Frame(dlg, bg=C['bg'])
            ask.pack(fill='x', padx=16, pady=(12,0), before=foot)
            tk.Label(ask, text=tr('What do you use?'), font=(self._F,11,'bold'), fg=C['text'], bg=C['bg']).pack(anchor='w')
            tk.Label(ask, text=tr('ClaWus shows the limits of subscriptions, and what an API costs once you connect its key. '
                                  'To change this later, right-click the tray icon and open "Shown cards".'),
                     font=(self._F,9), fg=C['muted'], bg=C['bg'], wraplength=460, justify='left').pack(anchor='w', pady=(2,8))
            row = tk.Frame(ask, bg=C['bg'])
            row.pack(fill='x')
            wide = max(len(tr(text)) for text in USES.values()) + 2
            for use, text in USES.items():
                self._framed(row, tr(text), lambda use=use: (dlg.destroy(), self._on_use(use)), wide, strong=True
                             ).master.pack(side='left', padx=(0,8))
        else:
            self._framed(foot, tr('Close'), dlg.destroy, strong=True).master.pack_configure(padx=(8,0))
        screens.scale_tree(dlg, self._scale)
        self._title_bar(dlg)
        dlg.update_idletasks()
        left, top, right, bottom = self._work_area()
        w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight() + self._px(40)       # with the title bar
        x, y = right - w - self._px(24), bottom - h - self._px(12)              # beside the tray
        if self._visible:
            x = self._pop.winfo_rootx() + (self._W - w) // 2
            y = self._pop.winfo_rooty() + (self._H - h) // 2
        dlg.geometry('+%d+%d' % (max(left + 8, min(x, right - w - 8)), max(top + 8, min(y, bottom - h))))
        reveal(dlg)

    def _entry(self, parent, var, width):
        """An entry field; as with `_framed`, its `.master` goes into the layout."""
        C = self._C
        return screens.box(parent, lambda frame: tk.Entry(
            frame, textvariable=var, width=width, font=(self._F,9), bg=C['bg'], fg=C['text'], insertbackground=C['text'],
            relief='flat', bd=2, highlightthickness=1, highlightbackground=C['muted'], highlightcolor=C['accent']), bg=C['bg'])

    def _change_mode(self):
        # Keep settings in the dialog until Save. Re-reading self.S here used to
        # immediately reset the new mode and make manual input unreachable.
        current = self._cfg_drafts[self._cfg_svc.get()]
        v = self._cfg_vars
        current.update(enabled=bool(v['en'].get()), mode=v['mode'].get(), plan=v['plan'].get())
        for w, entry in v.get('manual', {}).items():
            current['manual'][w] = dict(pct=entry['pct'].get(), reset=entry['reset'].get(), draft=True)
        self._rebuild_config_body()

    def _rebuild_config_body(self):
        old = self._cfg_body.winfo_children()
        page = tk.Frame(self._cfg_body, bg=self._C['card'])     # swapped in when complete
        C = self._C
        key = self._cfg_svc.get()
        cfg = self._cfg_drafts[key]
        s = SERVICES.get(base(key), OWN)
        self._cfg_vars = {}

        en = tk.BooleanVar(value=cfg.get('enabled', True))
        mode = tk.StringVar(value=cfg.get('mode', 'auto'))
        plan = tk.StringVar(value=cfg.get('plan', s['default_plan']))

        row = tk.Frame(page, bg=C['card']); row.pack(fill='x', pady=3)
        self._check(row, tr('Enabled'), en).pack(side='left')
        if is_own(key):
            if key in SERVICES:
                self._framed(row, tr('Remove'), lambda: self._remove_own(key))
        else:
            tk.Label(row, text='   ' + tr('Mode'), font=(self._F,9), fg=C['muted'],
                     bg=C['card']).pack(side='left', padx=(16,4))
            mcb = self._combo(row, mode, ['auto', 'manual'], 8, tr)
            mcb.pack(side='left')
            mcb.bind('<<ComboboxSelected>>', lambda e: self._change_mode())
            tk.Label(row, text='   ' + tr('Plan'), font=(self._F,9), fg=C['muted'],
                     bg=C['card']).pack(side='left', padx=(16,4))
            pcb = self._combo(row, plan, list(s['plans']), 10)
            pcb.pack(side='left')
            pcb.bind('<<ComboboxSelected>>', lambda e: self._change_mode())      # another plan can have other windows
        self._cfg_vars.update(en=en, mode=mode, plan=plan)
        if key in SERVICES and (is_own(key) or is_account(key)):         # a name of the user's own can change
            line = tk.Frame(page, bg=C['card'])
            line.pack(fill='x', pady=(6,2))
            tk.Label(line, text=tr('Name'), font=(self._F,9), fg=C['text'], bg=C['card']).pack(side='left')
            name = self._cfg_vars['name'] = tk.StringVar(value=cfg['name'])
            name.trace_add('write', lambda *_: cfg.update(name=name.get()))      # kept when the page is built again
            self._entry(line, name, 24).master.pack(side='right')

        hint = (tr('Limits come from the provider.') if mode.get() == 'auto' else
                (tr('ClaWus cannot read this service.') + ' ') * is_own(key) +
                tr('Enter the percentage already used. Saving confirms the readings now. '
                   'Leave both fields blank for a window without data.'))
        tk.Label(page, text=hint, font=(self._F,8),
                 fg=C['muted'], bg=C['card'], wraplength=400, justify='left'
                 ).pack(anchor='w', pady=(4,6))

        line = tk.Frame(page, bg=C['card'])
        line.pack(fill='x', pady=(0,4))
        tk.Label(line, text=tr('Per month'), font=(self._F,9), fg=C['text'], bg=C['card']).pack(side='left')
        known = subscriptions.known(self._region(), base(key), self._fee_plan(key, cfg))
        offered = self._fee_fields(cfg.get('fee') or known)
        price, unit = (tk.StringVar(master=page, value=text) for text in cfg.get('fee_typed') or offered)
        self._combo(line, unit, subscriptions.CURRENCIES, 5).pack(side='right')
        field = self._entry(line, price, 9)
        field.master.pack(side='right', padx=(0,4))

        def fee_typed(*_):                               # the draft's: an untouched price follows the plan
            now = price.get(), unit.get()
            cfg.update(fee_typed=now if now != offered else None)
        for part in (price, unit):
            part.trace_add('write', fee_typed)
        self._cfg_vars.update(price=price, unit=unit, price_field=field, known=known)
        line = tk.Frame(page, bg=C['card'])
        line.pack(fill='x', pady=(0,4))
        tk.Label(line, text=tr('Student discount (%)'), font=(self._F,9), fg=C['text'], bg=C['card']).pack(side='left')
        box, off, off_field = self._student(line, cfg.get('off_typed', subscriptions.discount(cfg)),
                                            lambda: (base(key), self._fee_plan(key, cfg)))
        box.pack(side='right')
        off.trace_add('write', lambda *_: cfg.update(off_typed=off.get()))       # the draft's
        self._cfg_vars.update(student=box, off=off, off_field=off_field)

        if base(key) in collectors.FOLDERS and mode.get() == 'auto':
            folder = cfg.get('folder') or ''
            line = tk.Frame(page, bg=C['card'])
            line.pack(fill='x', pady=(0,2))
            tk.Label(line, text=tr('Sign-in folder'), font=(self._F,9), fg=C['text'], bg=C['card']).pack(side='left')
            self._framed(line, tr('Choose…'), lambda: self._choose_folder(key))
            if folder and not is_account(key):
                self._framed(line, tr('Usual folder'), lambda: self._set_folder(key, '')).master.pack_configure(padx=(0,6))
            shown = folder or str(collectors.login_folder(key)) if folder == self.S['services'].get(key, {}).get('folder', '') \
                else folder or tr('Usual folder')
            tk.Label(page, text=shown, font=(self._F,8), fg=C['muted'], bg=C['card'], wraplength=400,
                     justify='left').pack(anchor='w')
            if folder:
                found = collectors.has_login(key, folder)
                tk.Label(page, text=tr('There is a sign-in in this folder.' if found else
                                       'No sign-in in this folder yet. After saving, sign in on the card.'),
                         font=(self._F,8), fg=C['text' if found else 'accent'], bg=C['card'], wraplength=400,
                         justify='left').pack(anchor='w', pady=(0,4))

        if collectors.needs_key(key) and mode.get() == 'auto':
            whose, made = self._key_from(key)
            line = tk.Frame(page, bg=C['card'])
            line.pack(fill='x', pady=(0,2))
            tk.Label(line, text=tr('API key'), font=(self._F,9), fg=C['text'], bg=C['card']).pack(side='left')
            self._framed(line, tr('Create a key'), lambda: webbrowser.open(made))
            typed = self._cfg_vars['key'] = tk.StringVar(value=cfg.get('typed', ''))
            typed.trace_add('write', lambda *_: cfg.update(typed=typed.get()))   # the draft's, never saved with the settings
            field = self._entry(line, typed, 24)
            field.config(show='•')
            field.master.pack(side='right', padx=(0,6))
            said = tr('The key is saved encrypted in the Windows Credential Manager, only on this computer, and is sent only to {}.', whose)
            held = key in self.S['services'] and collectors._own_key(key)
            if held:
                said = tr('A key is saved. Type another one to replace it.') + ' ' + said
            tk.Label(page, text=said, font=(self._F,8), fg=C['muted'], bg=C['card'], wraplength=400,
                     justify='left').pack(anchor='w', pady=(0,4))
            if held and not is_account(key):             # that of another account goes with Remove
                line = tk.Frame(page, bg=C['card'])
                line.pack(fill='x', pady=(0,4))
                self._framed(line, tr('Delete key'), lambda: self._delete_key(key))

        if is_account(key):
            line = tk.Frame(page, bg=C['card'])
            line.pack(fill='x', pady=(6,4))
            words = (tr('Each account has a folder of its own. To use this account in a terminal, set {} to that folder.',
                        'XDG_DATA_HOME, XDG_STATE_HOME' if base(key) == 'opencode' else collectors.FOLDERS[base(key)][0]) if base(key) in collectors.FOLDERS else
                     tr('This account is signed in only for ClaWus. Removing it here deletes that sign-in from this computer.'))
            tk.Label(line, text=words, font=(self._F,8), fg=C['muted'], bg=C['card'],
                     wraplength=290 if key in SERVICES else 400, justify='left').pack(side='left')
            if key in SERVICES:
                self._framed(line, tr('Remove'), lambda: self._remove_own(key))

        if base(key) == 'cursor' and key in SERVICES and cursor_login.token(key):
            line = tk.Frame(page, bg=C['card'])
            line.pack(fill='x', pady=(0,4))
            tk.Label(line, text=tr('Signed in for ClaWus'), font=(self._F,9), fg=C['text'], bg=C['card']).pack(side='left')
            self._framed(line, tr('Sign out'), lambda: self._cursor_sign_out(self._cfg_dlg, key))

        windows = plan_windows(key, plan.get())
        if mode.get() == 'manual':
            mrow = tk.Frame(page, bg=C['card'])
            mrow.pack(fill='x', pady=(10,0))
            tk.Label(mrow, text=tr('Current window state (manual)'),
                     font=(self._F,9,'bold'), fg=C['text'], bg=C['card']
                     ).pack(anchor='w')
            mg = tk.Frame(page, bg=C['card'])
            mg.pack(fill='x')
            tk.Label(mg, text=tr('window'), font=(self._F,8,'bold'),
                     fg=C['muted'], bg=C['card'], width=8
                     ).grid(row=0, column=0, sticky='w')
            tk.Label(mg, text=tr('% used'), font=(self._F,8,'bold'),
                     fg=C['muted'], bg=C['card'], width=max(8, len(tr('% used')))
                     ).grid(row=0, column=1)
            tk.Label(mg, text=tr('resets at  (YYYY-MM-DD HH:MM)'),
                     font=(self._F,8,'bold'), fg=C['muted'], bg=C['card']
                     ).grid(row=0, column=2, sticky='w')
            self._cfg_vars['manual'] = {}
            for i, (w, wlabel) in enumerate(windows):
                m = cfg['manual'].get(w) or {}
                tk.Label(mg, text=tr(wlabel), font=(self._F,9),
                         fg=C['muted'], bg=C['card'], width=8, anchor='w'
                         ).grid(row=i+1, column=0, sticky='w', pady=2)
                known = m.get('observed') or m.get('draft') or m.get('pct')
                pv = tk.StringVar(value=str(m.get('pct', '')) if known else '')
                self._entry(mg, pv, 8).master.grid(row=i+1, column=1, padx=4)
                rv = tk.StringVar(value=m.get('reset', ''))
                self._entry(mg, rv, 20).master.grid(row=i+1, column=2, padx=4)
                self._cfg_vars['manual'][w] = dict(pct=pv, reset=rv)
        screens.scale_tree(page, self._scale)
        page.update_idletasks()
        for widget in old:
            widget.destroy()
        page.pack(fill='both')

    def _choose_folder(self, key):
        from tkinter import filedialog
        folder = filedialog.askdirectory(parent=self._cfg_dlg, mustexist=True, title=tr('Sign-in folder'),
                                         initialdir=self._cfg_drafts[key].get('folder') or str(collectors.login_folder(key)))
        if folder and self._cfg_dlg.winfo_exists():
            self._set_folder(key, collectors.picked_folder(key, folder))

    def _set_folder(self, key, folder):
        self._cfg_drafts[key]['folder'] = folder         # used after Save
        self._change_mode()

    def _save_config(self):
        from tkinter import messagebox
        key = self._cfg_svc.get()
        v = self._cfg_vars
        new = key not in SERVICES
        before = self.S['services'].get(key) or dict(_default_service_cfg(key), enabled=False)
        cfg = copy.deepcopy(before)
        if new or 'name' in v:
            cfg['name'] = name = ' '.join((self._cfg_name if new else v['name']).get().split())
            if not 0 < len(name) <= 20 or name.casefold() in (s['name'].casefold() for k, s in SERVICES.items() if k != key):
                messagebox.showwarning('ClaWus', tr('Give the service a name of its own, up to 20 characters.'),
                                       parent=self._cfg_dlg)
                return
        if v['en'].get():
            cfg.pop('count', None)
        cfg.update(enabled=bool(v['en'].get()), mode=v['mode'].get(), plan=v['plan'].get())
        read = []
        for name, field, parse in (('price', 'price_field', subscriptions.parse_price), ('off', 'off_field', subscriptions.parse_discount)):
            try:
                read.append(parse(v[name].get()))
            except ValueError:
                v[field].config(highlightbackground=self._C['avoid'], highlightcolor=self._C['avoid'])
                v[field].focus_set()
                return
        price, off = read
        cfg.pop('student', None)
        if off:
            cfg['student'] = off
        cfg.pop('fee', None)                             # empty: back to the known price
        if price is not None and (price, v['unit'].get()) != v['known']:
            cfg['fee'] = [price, v['unit'].get()]
        moved = base(key) in collectors.FOLDERS and cfg.get('folder', '') != self._cfg_drafts[key].get('folder', '')
        if moved:
            cfg['folder'] = self._cfg_drafts[key]['folder']
            if collectors.folder_taken(key, cfg['folder']):
                messagebox.showwarning('ClaWus', tr('Another account already uses this folder.'), parent=self._cfg_dlg)
                return
        typed = v['key'].get().strip() if 'key' in v else ''
        if typed and not api_usage.good_key(typed):
            messagebox.showwarning('ClaWus', tr('The provider did not accept this key. Check that it is complete, still valid and of the right kind.'),
                                   parent=self._cfg_dlg)
            return
        try:
            if 'manual' in v:
                at = time.time()
                for w, mv in v['manual'].items():
                    cfg['manual'][w] = office_dashboard.manual_entry(mv['pct'].get(), mv['reset'].get(), at)
                for w in NO_WINDOW.get((base(key), cfg['plan']), ()):
                    cfg['manual'][w] = office_dashboard.manual_entry('', '', at)
        except ValueError as exc:
            messagebox.showwarning('ClaWus', tr(str(exc)), parent=self._cfg_dlg)
            return
        try:
            if typed or new and collectors.needs_key(key):      # one left from before is not this account's
                api_usage.keep_account_key(key, typed)
        except Exception as exc:
            collectors._dbg(f'{key}: key not kept: {type(exc).__name__}')
            messagebox.showerror('ClaWus', tr('Windows could not store or delete the key.'), parent=self._cfg_dlg)
            return
        self.S['services'][key] = cfg
        if save_cfg(self.S) is False:
            if new:
                del self.S['services'][key]
            else:
                self.S['services'][key] = before
            messagebox.showerror('ClaWus', tr('Could not save your settings.'), parent=self._cfg_dlg)
            return
        if new and is_account(key):
            add_account(key, cfg['name'])
            self.S['services'] = {k: self.S['services'][k] for k in SERVICES}
            if base(key) not in collectors.FOLDERS:
                collectors.use_folder(key, '')
            if base(key) == 'cursor':
                cursor_login.sign_out(key)               # one left from before is not this account's
        elif new:
            SERVICES[key] = dict(OWN, name=cfg['name'])
        renamed = 'name' in v and cfg['name'] != SERVICES[key]['name']
        if renamed:
            SERVICES[key]['name'] = cfg['name']
        if moved:
            cli_login.cancel(key)                        # a sign-in still open belongs to the folder before
            collectors.use_folder(key, cfg['folder'])
            collectors.forget_account(key)
            getattr(self, '_remote', {}).pop(key, None)
            if base(key) == 'claude':
                cfg['plan'] = collectors.claude_plan_info(key)
                save_cfg(self.S)
        if typed:
            collectors.forget_account(key)
            getattr(self, '_remote', {}).pop(key, None)
        self._scan_generation += 1
        self._cfg_dlg.destroy()
        # Clear old measurements on a source switch. Do not retain disabled readings.
        if (cfg['mode'], cfg['enabled']) != (before['mode'], before['enabled']):
            getattr(self, '_remote', {}).pop(key, None)
        if cfg['enabled'] != before['enabled'] or renamed:
            self._relayout()
        else:
            self._sync_cards()
        self._sync_settings(key)
        self._renew_fees()
        self._recompute()
        self._rescan(force=True)

    def _remove_own(self, key):
        """Forget a service that was added by hand, or another account. An account's folder stays with the
        sign-in in it; a sign-in or key that is kept only for ClaWus goes."""
        gone, icon = self.S['services'].pop(key), self.S['icon']
        if icon == key:
            self.S['icon'] = 'all'
        if save_cfg(self.S) is False:
            from tkinter import messagebox
            self.S['services'][key], self.S['icon'] = gone, icon
            messagebox.showerror('ClaWus', tr('Could not save your settings.'), parent=self._cfg_dlg)
            return
        self._cfg_dlg.destroy()
        SERVICES.pop(key, None)
        self.S.get('told', {}).pop(key, None)
        if is_account(key):
            deleted = True
            if base(key) == 'cursor':
                deleted = cursor_login.sign_out(key)
            elif collectors.needs_key(key):
                try:
                    api_usage.keep_account_key(key, None)
                except Exception as exc:
                    collectors._dbg(f'{key}: key not deleted: {type(exc).__name__}')
                    deleted = False
            else:
                cli_login.cancel(key)
            collectors.drop_account(key)
            if not deleted:
                from tkinter import messagebox
                messagebox.showerror('ClaWus', tr('Windows could not store or delete the sign-in.'), parent=self._pop)
        getattr(self, '_remote', {}).pop(key, None)
        self._scan_generation += 1
        self._relayout()
        self._recompute()
        self._rescan(force=True)

    def _sync_settings(self, key=None):
        """Apply a manual edit immediately, even while a scan is running."""
        packet = {'schema': office_bridge.SCHEMA, 'providers': {}}
        if key and not is_own(key) and not is_account(key):
            name = 'google' if key == 'antigravity' else key
            packet['providers'][name] = {'status': 'missing', 'windows': []}
        try:
            office_bridge.publish(office_bridge.apply_manual(
                packet, self.S['services'], self.S['tz_off']))
        except OSError as exc:
            collectors._dbg('office sync: ' + type(exc).__name__)

    # ── settings callbacks ───────────────────────────────────────────────────
    def _on_style(self, *_):
        self.S['style'] = self._sv.get(); self._rebuild(); save_cfg(self.S)

    def _on_theme(self, *_):
        self.S['theme'] = self._tv.get(); self._recolor(); save_cfg(self.S)

    def _on_filter(self, *_):
        self.S['cf'] = self._fv.get(); self._recolor(); save_cfg(self.S)

    def _on_show(self, *_):
        self.S['show'] = 'left' if self._lv.get() else 'used'
        self._show_side(); self._after_colors(); save_cfg(self.S)

    def _on_startup(self, *_):
        self.S['startup'] = self._suv.get()
        set_startup(self.S['startup']); save_cfg(self.S)

    def _on_language(self, *_):
        if self._langv.get() == language.current:
            return
        self.S['lang'] = self._langv.get()
        language.use(self.S['lang'])
        self._reword()
        save_cfg(self.S)
        if self._icon:
            self._icon.update_menu()

    def _reword(self):
        """Language change: same widgets, new texts, in both styles. Building them again took seconds."""
        if self._office:
            self._office.close()
        self._close_add()
        kept = {k: getattr(self, k) for k in (*self._VIEW, '_C', '_pixel')}
        views = [{**parts, '_C': worn, '_pixel': name == 'Pixel'}
                 for name, (parts, worn) in self.__dict__.get('_views', {}).items()
                 if parts['_outer'] is not self._outer]
        heights = {}
        try:
            for view in (kept, *views):
                self.__dict__.update(view)
                for change in self._words:
                    change()
                self._langv.set(language.current)
                self._sync_cards()
                self._refresh()
                self._pop.update_idletasks()         # the style on screen is drawn first
                heights[self._pixel] = self._height()
        finally:
            self.__dict__.update(kept)
        self._show_update()
        self._need = {**self._need, **heights}
        self._renew_tokens(words=True)
        self._renew_fees()
        self._fit_height()

    def _rebuild(self):
        """Style change: the shapes differ. Each style is built once and then only raised."""
        if self._office:
            self._office.close()
        self._keep_view()
        self._apply_style()
        self._mk_colors()
        view = self._views.get('Pixel' if self._pixel else 'Classic')
        if view:
            self._use_view(view)
        else:
            self._office = None
            self._build_content()
        self._renew_tokens()
        self._renew_fees()
        self._place_settings()

    def _logo(self):
        logo = load_logo(self._px(28))
        if (FILTERS.get(self.S['cf']) or {}).get('gray'):
            logo = Image.merge('LA', (logo.convert('L'), logo.getchannel('A'))).convert('RGBA')
        return logo

    def _recolor(self):
        """Theme / filter change: same widgets, new colours."""
        old = self._C
        self._mk_colors()
        if self._logo_photo:
            self._logo_photo.paste(self._logo())
        self._swap_colors(self._outer, old)
        dialog = self._office and self._office.dialog
        if dialog and dialog.winfo_exists():
            self._swap_colors(dialog, old)
            self._title_bar(dialog)
        self._after_colors()
        self._renew_tokens()

    def _swap_colors(self, top, old):
        """Recolour everything under `top` from the colours `old` to self._C. Every colour role
        has its own hex value (theme_colors keeps them apart), so old → new is unambiguous."""
        new = self._C
        if old == new:
            return
        swap = {}
        for k, v in old.items():
            swap.setdefault(v.lower(), new[k])
        stack = [top]
        while stack:
            w = stack.pop()
            stack.extend(w.winfo_children())
            change = {}
            for opt in _COLOR_OPTS:
                try:
                    v = str(w.cget(opt)).lower()
                except tk.TclError:
                    continue
                if v in swap and swap[v].lower() != v:
                    change[opt] = swap[v]
            if change:
                w.configure(change)

    def _after_colors(self):
        self._refresh()            # bars and status colours are drawn from self._C
        self._draw_icon()

    # ── screen and scale ──────────────────────────────────────────────────────
    _scale = 1               # how large the popup is drawn, 1 = 100%
    _screen = None           # (work area, scale) of the screen the popup belongs to
    _clicked = None          # where the tray icon was clicked

    def _px(self, value):
        return screens.px(value, self._scale)

    def _work_area(self):
        if not self._screen:
            self._screen = screens.area() or (
                (0, 0, self._root.winfo_screenwidth(), self._root.winfo_screenheight() - 48), 1)
        return self._screen[0]

    def _aim(self):
        """Take the screen with the tray icon, and the size that is right for it."""
        point, self._clicked = self._clicked or screens.icon_point(self._icon), None
        self._screen = screens.area(point)
        self._set_scale(self._best_scale())

    def _best_scale(self):
        """The scaling of the screen, less where the popup would not fit on it."""
        left, top, right, bottom = self._work_area()
        room = min((right - left) / popup_width(self._cols), (bottom - top) / (self._H / self._scale))
        want = self._screen[1]
        return want if want <= room else max(.75, int(room * 100) / 100)

    def _set_scale(self, scale):
        """Resize both styles in place. The window follows with the next _fit_height."""
        if scale == self._scale:
            return
        self._scale = scale
        self._drop_charts()                  # built for the old size
        others = [parts['_outer'] for parts, _worn in self.__dict__.get('_views', {}).values()
                  if parts['_outer'] is not self._outer]
        if self._pop.attributes('-alpha') == 0:
            self._pop.withdraw()             # a drawn window repaints after every single change
        for outer in others:
            outer.place_forget()
            self._root.after(400, self._lay_under, outer)
        old = [self._logo_photo, *self._ticks, *self._pills]
        self._ticks = self._pills = None
        self._paint_controls()
        self._logo_photo = ImageTk.PhotoImage(self._logo(), master=self._root)
        images = {str(a): b for a, b in zip(old, [self._logo_photo, *self._ticks, *self._pills]) if a}
        outers = {self._pixel: self._outer}
        for name, (parts, _worn) in self.__dict__.get('_views', {}).items():
            outers.setdefault(name == 'Pixel', parts['_outer'])
        for outer in outers.values():
            screens.scale_tree(outer, scale, images)
        for cards in (self._cards, *(parts['_cards'] for parts, _worn in self.__dict__.get('_views', {}).values())):
            self._tighten(cards)
        self._show_update()
        self._pop.update_idletasks()
        self._need = {pixel: outer.winfo_reqheight() for pixel, outer in outers.items()}

    # ── show / hide ───────────────────────────────────────────────────────────
    def _toggle(self):
        if self._visible and not self._astray(): self._hide()
        else: self._show()

    def _show(self):
        self._visible = True
        self._aim()
        self._fit_height()
        _left, _top, right, bottom = self._work_area()
        spot = f"{self._W}x{self._H}+{right-self._W}+{bottom-self._H}"
        self._pop.geometry(spot)
        if not self._pop.winfo_ismapped():      # not parked yet: draw it unseen first
            self._pop.attributes('-alpha', 0)
            self._pop.deiconify()
            own_window(self._pop, self._root)
            self._pop.update()
            if not self._visible:               # closed again by a second click meanwhile
                return
        # Tk moves the window later, and forgets the new place when Windows reports the old one first
        for _ in range(5):
            self._pop.update_idletasks()
            if not self._astray():
                break
            collectors._dbg('popup: moved again')
            self._pop.geometry(spot)
        self._pop.attributes('-alpha', 1)
        self._pop.lift()
        self._pop.update_idletasks()
        if self._astray():
            collectors._dbg('popup: moved again, late')
            self._pop.geometry(spot)
        self._rescan(force=True)

    def _astray(self):
        """The popup is still where _park keeps it."""
        return self._pop.winfo_y() < -10000

    _tokens = _token_store = None        # the token chart over the cards, and the counts it keeps showing
    _charts = {}                         # {pixel style: its chart}, kept once built

    _api_store = _token_api = None       # the readings of the user's own API, and the provider while its page is open

    def _api(self):
        self._api_store = self._api_store or api_usage.Store()
        return self._api_store

    _api_home = False                    # the page was opened from the cards: Back leads to them

    def _open_api(self, name=None):
        """The page of the API costs: of one provider from its card, else from the Add list."""
        if self._tokens:
            self._tokens.open_api()
        else:
            self._api_home = True
            self._token_api = name or next(iter(self._api().data), 'claude')
            self._open_tokens()

    def _open_tokens(self):
        """Show the token chart in the place of the cards."""
        if self._tokens:
            return
        if not self._visible:
            self._show()
        if self._office:
            self._office.close()
        self._close_settings()
        self._close_fees()
        self._name_tabs('tokens')
        self._pop.update_idletasks()                     # the click is answered before the chart is drawn
        self._tokens = self._chart()
        self._tokens.show()
        self._fit_height()
        self._tokens.frame.focus_force()                 # for the arrow keys and Escape

    @staticmethod
    def _service_name(key):
        return SERVICES[key]['name'].split(' /')[0]

    def _switched_off(self):
        """The services and accounts without a card: their logs are not read for the token chart either."""
        return [k for k, cfg in list(self.S['services'].items()) if not cfg.get('enabled', True) and not cfg.get('count')]

    def _chart(self):
        """The chart of this style in the present colours. Built once per style and language."""
        colors = chart_colors(self._C, self.S['cf'])
        chart = self._charts.get(self._pixel)
        if not chart:
            self._token_store = self._token_store or token_usage.Store(off=self._switched_off)
            kept = len(self._words)
            chart = token_chart.View(self, self._token_store, colors)
            del self._words[kept:]                       # a new language builds the chart again
            self._charts = {**self._charts, self._pixel: chart}
        elif chart.C != self._C or chart.colors != colors:
            chart.recolor(self._C, colors)
        return chart

    def _ready_chart(self):
        """Build the chart while the popup is closed, so that the first click finds it ready."""
        if self._visible or self._gone or self._charts.get(self._pixel):
            return
        self._chart().hide()
        self._fit_height()
        self._pop.geometry(f"{self._W}x{self._H}+0+-20000")

    def _drop_charts(self):
        """Forget the charts that are not on screen."""
        for chart in self._charts.values():
            if chart is not self._tokens:
                chart.close()
        self._charts = {k: v for k, v in self._charts.items() if v is self._tokens}

    def _renew_tokens(self, words=False):
        """Another style, theme or, with `words`, language: the open chart follows."""
        old = self._tokens
        if words:
            self._drop_charts()
            self._charts = {}
        if not old:
            return
        self._tokens = self._chart()
        if self._tokens is not old:
            self._tokens.show()
            old.close() if words else old.hide()
        self._name_tabs()
        self._fit_height()

    def _close_tokens(self, leaving=True):
        """Back to the cards. True if the chart was there. An API that was connected or deleted meanwhile
        gets or loses its card, unless the caller builds the cards itself."""
        old, self._tokens = self._tokens, None
        if not old:
            return False
        self._name_tabs()
        self._pop.update_idletasks()
        old.hide()
        self._token_inside = ()
        self._token_api, self._api_home = None, False
        if leaving and set(self._api().data) != self._api_known:
            self._relayout()
        else:
            self._refresh_apis()
            self._fit_height()
        self._api_follow()
        return True

    def _tokens_tab(self):
        """The tab of the token chart; over the API costs it leads to the chart as well."""
        if self._tokens and self._tokens.api:
            self._api_home = False
            self._tokens.leave()
        else:
            self._open_tokens()

    def _name_tabs(self, now=None):
        """Name the three tabs and fill the one of the page on screen, or of `now`, which is about to open."""
        now = now or ('tokens' if self._tokens else 'fees' if self._fees else 'limits')
        for key, tab, name in (('limits', self._limits_btn, 'Limits'), ('fees', self._fees_btn, 'Subscriptions'),
                               ('tokens', self._tokens_btn, 'Token usage')):
            fg, bg, on, frame = (self._C[c] for c in (('on_accent', 'accent', 'on_accent', 'accent') if key == now else
                                                     ('text', 'bg', 'accent', 'muted')))
            tab.config(fg=fg, bg=bg, activeforeground=on, activebackground=bg)
            tab.master.config(bg=frame)
            self._button_text(tab, tr(name))

    def _hide(self):
        self._visible = False
        self._close_settings()
        self._close_tip()
        for box in self._combos:                # an open list would stay on the screen as well
            if box.winfo_exists():
                box.tk.call('ttk::combobox::Unpost', box)
        if self._office:
            self._office.close()
        self._pop.withdraw()                    # gives the keyboard back to the program before
        self._close_tokens()                    # the next opening shows the limits
        self._close_fees()
        self._root.after(100, self._park)

    def _park(self):
        """Keep the closed popup drawn, invisible and far off the screen. Windows paints a newly
        shown window widget by widget; a parked one only has to move into place."""
        if self._visible:
            return
        self._pop.attributes('-alpha', 0)
        self._pop.geometry(f"{self._W}x{self._H}+0+-20000")
        self._pop.deiconify()
        own_window(self._pop, self._root)
        if self._gone:
            self._root.after(200, self._tidy)
        self._root.after(400, self._ready_chart)

    # ── loops ─────────────────────────────────────────────────────────────────
    def _start_loops(self):
        def loop():
            n = 0
            while True:
                time.sleep(30)
                n += 1
                try:
                    trim_fault()
                    self._root.after(0, self._tick)
                    # soon after the start, then daily; hourly while GitHub does not answer
                    if n % 2880 == 1 or n % 120 == 1 and self._check_failed:
                        self._root.after(0, self._look_for_update)
                    if n % 2 == 0:        # rescan files every 60s
                        self._root.after(0, self._rescan_force)
                except Exception:
                    break
        threading.Thread(target=loop, daemon=True).start()
        threading.Thread(target=self._watch_logins, daemon=True).start()
        self._root.after(300, lambda: (self._aim(), self._prebuild(), self._show() if self._new_here else self._park()))
        if self._new_here:
            self._root.after(900, self._explain)
        self._root.after(1500, self._api_sync)

    def _watch_logins(self, pause=10):
        """Notice a sign-in, sign-out, account change or reinstall by itself: when a CLI's stored
        login changes, drop what was cached for it and read again right away."""
        seen = collectors.login_state()
        while True:
            time.sleep(pause)
            try:
                now = collectors.login_state()
                changed = [k for k in now if now[k] != seen.get(k)]
                seen = now
                if changed:
                    collectors.forget(changed)
                    self._root.after(0, self._rescan_force)
                if orchestra_installed() != self._orchestra:
                    self._root.after(0, self._orchestra_changed)
            except RuntimeError:       # the window is gone: the app is closing
                break
            except Exception as exc:
                collectors._dbg('login watch: ' + type(exc).__name__)

    def _orchestra_changed(self):
        """Pixel AI Orchestra was installed or removed: show or drop its panel."""
        here = orchestra_installed()
        if here != self._orchestra:
            self._orchestra = here
            self._relayout()

    def _rescan_force(self, *_):
        self._rescan(force=True)

    def _check_again(self):
        """Refresh button / tray item: ask every service again instead of using cached answers."""
        collectors.forget()
        self._waiting = {k for k, cfg in self.S['services'].items()
                         if cfg.get('enabled', True) and cfg['mode'] == 'auto'}
        self._sync_cards()
        self._api_sync(asked=True)
        self._rescan(force=True)
        if self._tokens:
            self._tokens.count()

    _waiting = frozenset()        # services whose card says "checking…" until they answer

    def _rescan(self, force=False):
        """Run collectors in a background thread, then apply on the UI."""
        if not force:
            self._recompute()
            return
        # One scan at a time: slow network calls used to let the 60 s timer
        # start a second scan on top of a running one.
        if not self._scan_lock.acquire(blocking=False):
            self._scan_pending = True
            return
        self._scan_pending = False
        gen = self._scan_generation
        store = self._token_store = self._token_store or token_usage.Store(off=self._switched_off)
        settings = copy.deepcopy(self.S['services'])
        tz = self.S['tz_off']
        enabled = {k: v.get('enabled', True) and v.get('mode') != 'manual' for k, v in settings.items()}

        def publish(snapshot):
            def apply_if_current():
                if gen != self._scan_generation:
                    return
                try:
                    office_bridge.publish(office_bridge.apply_manual(snapshot, settings, tz))
                except Exception as exc:
                    collectors._dbg('office export: ' + type(exc).__name__)
            self._root.after(0, apply_if_current)

        def show(raw):
            """Put each reading on its card as it arrives; the slowest one holds nobody up."""
            def arrived():
                if gen == self._scan_generation:
                    if not self._scan_pending:       # an answer to an older question does not count
                        self._waiting = {k for k in self._waiting if not collectors.answered(k, raw)}
                    self._apply_events(raw)
                    self._sync_cards()
            self._root.after(0, arrived)

        def finish(raw):
            self._scan_lock.release()
            if gen == self._scan_generation and raw is not None:
                self._apply_events(raw)
            if self._scan_pending:
                self._rescan(force=True)
            elif self._waiting:
                self._waiting = frozenset()
                self._sync_cards()

        def work():
            raw = None
            active = dict(enabled, google=enabled.get('antigravity', True))
            try:
                raw = collectors.collect_all(enabled, on_result=publish, on_raw=show)
                publish(office_bridge.make_snapshot(raw, collectors.measured_at(), active))
            except Exception as exc:
                collectors._dbg('scan: ' + type(exc).__name__)
            finally:
                self._root.after(0, lambda: finish(raw))
            for what, task in (('tokens', lambda: token_usage.share(store)),
                               ('models', lambda: model_list.share(active))):      # last: some tools take seconds to answer
                try:
                    task()
                except Exception as exc:
                    collectors._dbg(f'{what}: {type(exc).__name__}')

        threading.Thread(target=work, daemon=True).start()

    def _apply_events(self, raw):
        """Take over the services that `raw` has an answer for; the others keep what they show."""
        self._remote = dict(getattr(self, '_remote', None) or {})
        self._meta = dict(self._meta)
        self._rowless = dict(self._rowless)
        measured = {k: office_bridge.stamp(at) for k, at in collectors.measured_at().items()}
        for key, cfg in self.S['services'].items():
            if not collectors.answered(key, raw):
                continue
            windows, meta = _remote_windows(key, raw)
            observed = (office_bridge.stamp(meta.get('fetched')) or measured.get('google' if key == 'antigravity' else key)
                        or int(time.time() * 1000))
            self._remote[key], self._rowless[key] = rank_limits(key, windows, meta, observed)
            self._meta[key] = meta
            plan = meta.get('plan')
            if plan and plan in SERVICES[key]['plans'] and cfg['mode'] == 'auto':
                cfg['plan'] = plan
                if base(key) == 'codex':
                    cfg['tier'] = meta.get('tier')       # which of the two Pro plans, for its price
        self._sync_cards()
        self._recompute()
        self._alert()

    _meta = {}
    _rowless = {}                 # service -> its limits that have no row on the card

    def _limits(self, key):
        """(what it is, its name, its reading) of every limit of a service, also those the card has no row for."""
        auto = self.S['services'][key]['mode'] == 'auto'
        for w, wlabel in self._windows(key):
            yield (auto and _limit_id(self._raw(key, w)) or w, self._label(key, w, wlabel),
                   (self._usage.get(key) or {}).get(w) or {})
        for item in self._rowless.get(key) or [] if auto else []:
            period = item['period']
            yield (_limit_id(item), tr(item['label']), compute_service(
                key, self.S, unow(), lnow(self.S['tz_off']), {period: item})[period])

    def _api_news(self, told, quiet, left):
        """The messages of the connected APIs: a budget or limit that fills up, a balance that gets low.
        `told` is kept per limit and per floor, so that another one starts afresh."""
        import api_chart                                 # it draws with this module
        lines, store = [], self._api()
        for name in api_usage.NAMES:
            row, slot = store.data.get(name), 'api:' + name
            if not row or self.S['use'] == 'plans':
                told.pop(slot, None)
                continue
            title = api_usage.title(name, row, True)
            now, currency = api_usage.month(row), row.get('currency') or 'USD'
            old, mine = told.get(slot) or {}, {}
            pct, low = api_usage.used(row), api_usage.low(row)
            if pct is not None:
                at = f"used {now['limit']}"
                level, news = pace.alert(old.get(at), pct, self.S['levels'])
                news = news if news != 'renewed' else None       # a new month is no news
                mine[at] = old[at] if quiet and news else level
                if news and not quiet:
                    line = tr('{}% left', round(max(0, 100 - pct))) if left else tr('{}% used', round(pct))
                    if now['limit']:
                        line += f" ({api_chart.money(now['used'], currency)} / {api_chart.money(now['limit'], currency)})"
                    lines.append(f'{title}: {line}')
            elif (at := f"used {row.get('budget') or row.get('limit')}") in old:
                mine[at] = 0                             # a new month without costs yet: its first warning is news
            if low is not None:
                at = f'low {api_usage.floor(row)}'
                news = low and old.get(at) is False
                mine[at] = False if quiet and news else low
                if news and not quiet:
                    held = ' + '.join(api_chart.money(*part) for part in ((row['balance'], currency), *row.get('others', ())))
                    lines.append(f"{title}: {tr('low balance, {}', held)}")
            if mine:
                told[slot] = mine
            else:
                told.pop(slot, None)
        return lines

    def _alert(self, services=True):
        """Say once when a limit gets close, and when it is available again. In the quiet hours a warning
        waits: the first reading after them gives it, if the limit is still that full.
        services: False when only the APIs have a new reading."""
        told = self.S.setdefault('told', {})
        before, lines, left = copy.deepcopy(told), [], self.S.get('show') == 'left'
        now_l = lnow(self.S['tz_off'])
        quiet = self.S.get('alerts', True) and self._is_quiet()
        for key, cfg in self.S['services'].items() if services else ():
            if not cfg.get('enabled', True) or cfg['mode'] != 'auto':
                told.pop(key, None)              # a later reading starts afresh
                continue
            for w, name, d in self._limits(key):
                if d.get('na') or d.get('stale') or d.get('pct') is None:
                    continue
                pct, mine = d['pct'], told.setdefault(key, {})
                level, news = pace.alert(mine.get(w), pct, self.S['levels'])
                if quiet and news and news != 'renewed':
                    continue                     # not told yet
                mine[w] = level
                if quiet or not news:
                    continue
                amount = tr('{}% left', round(max(0, 100 - pct))) if left else tr('{}% used', round(pct))
                line = f"{SERVICES[key]['name']} {name}: "
                if news == 'renewed':
                    line += tr('available again, {}', amount)
                else:
                    line += amount
                    if d.get('reset_l'):
                        line += ', ' + tr('resets in {}', fmt_countdown(d['reset_l'] - now_l))
                lines.append(line)
        lines += self._api_news(told, quiet, left)
        if told != before:
            save_cfg(self.S)
        if lines and self.S.get('alerts', True):
            self._notify('\n'.join(lines))

    def _notify(self, text):
        if self._icon:
            try:
                self._icon.notify(text[:250], 'ClaWus')
            except Exception as exc:             # a message is never worth a crash
                collectors._dbg('notify: ' + type(exc).__name__)

    def _on_alerts(self, *_):
        self.S['alerts'] = not self.S.get('alerts', True)
        save_cfg(self.S)
        if self._icon:
            self._icon.update_menu()

    # ── updates ───────────────────────────────────────────────────────────────
    _update = None                # the newer release, once one is found
    _updating = False
    _check_failed = False

    def _look_for_update(self, asked=False):
        """In a thread: ask GitHub for a newer release. `asked`: by the user, who gets an answer."""
        if self._updating:
            return

        def work():
            try:
                updater.tidy()
                info, text = updater.latest(), 'ClaWus is up to date.'
            except Exception as exc:
                collectors._dbg('update check: ' + type(exc).__name__)
                info, text = None, 'Could not look for updates.'
                self._check_failed = True
            else:
                self._check_failed = False
            try:
                self._root.after(0, lambda: self._found(info, text if asked else None))
            except RuntimeError:
                pass                             # closing
        threading.Thread(target=work, daemon=True).start()

    def _found(self, info, answer=None):
        if info:
            self._update = info
            self._show_update()
            if answer or self.S.get('told_version') != info['version'] and not self._is_quiet():
                self.S['told_version'] = info['version']
                save_cfg(self.S)
                self._notify(tr('ClaWus {} is available. Open ClaWus and press Update.', info['version']))
        elif answer:
            self._notify(tr(answer))

    def _show_update(self):
        """The Update button in the header of both styles, only while there is a newer release."""
        self._update_btns = [b for b in getattr(self, '_update_btns', []) if b.winfo_exists()]
        for b in self._update_btns:
            if self._update:
                text = tr('Updating…') if self._updating else tr('Update {}', self._update['version'])
                self._button_text(b, text, 13)
                b.master.pack(side='right', padx=(0, self._px(10)))

    def _do_update(self):
        if self._updating or not self._update:
            return
        if not updater.installed_here():         # copied or built by hand: no Setup may replace it
            webbrowser.open(updater.PAGE)
            return
        self._updating = True
        self._show_update()
        info = self._update

        def work():
            try:
                updater.start(updater.download(info))
                self._root.after(0, self._do_quit, 'update')
            except Exception as exc:
                collectors._dbg('update: ' + type(exc).__name__)
                self._root.after(0, failed)

        def failed():
            self._updating = False
            self._show_update()
            self._notify(tr('The update did not work. ClaWus stays as it is.'))
        threading.Thread(target=work, daemon=True).start()

    def _sync_cards(self):
        """Plan chip of every card, from the settings and the last reading."""
        for key, card in self._cards.items():
            cfg = self.S['services'][key]
            state = tr('checking…' if key in self._waiting else cfg['mode'])
            txt = f"{cfg['plan']} · {state}" if cfg['plan'] else state
            card['chip'].config(text=f'[{txt}]' if self._pixel else txt)

    def _recompute(self):
        self.S['tz_off'], self.S['use24'] = local_offset(), windows_24h()
        now_u, now_l = unow(), lnow(self.S['tz_off'])
        self._usage = {}
        for key, cfg in self.S['services'].items():
            if cfg['mode'] == 'auto' and key not in (getattr(self, '_remote', None) or {}):
                # nothing has answered yet: say so, a 0% would be a wrong reading
                self._usage[key] = {w: dict(pct=None, na=True, note='reading…') for w, _ in WINDOWS}
                continue
            self._usage[key] = compute_service(
                key, self.S, now_u, now_l,
                remote=(getattr(self, '_remote', {}) or {}).get(key))
        self._refresh()
        if self._icon:
            self._draw_icon()
            if screens.keep_icon(self._icon):
                collectors._dbg('tray icon added again')

    def _tick(self):
        self._recompute()          # recompute countdowns from cached events
        self._api_sync()

    # ── refresh UI ────────────────────────────────────────────────────────────
    def _refresh(self):
        self.S['tz_off'], self.S['use24'] = local_offset(), windows_24h()
        self._refresh_cards()
        self._refresh_apis()
        if self._office:
            self._office.refresh()

    def _raw(self, key, w):
        return ((getattr(self, '_remote', None) or {}).get(key) or {}).get(w) or {}

    def _label(self, key, w, wlabel):
        if self.S['services'][key]['mode'] == 'manual':
            return tr(wlabel)
        return tr(self._raw(key, w).get('label') or ROW_LABELS.get(base(key), {}).get(w, wlabel))

    def _windows(self, key):
        """The windows this service has. One that the provider does not report, or that the plan is
        known not to have, gets no row."""
        cfg = self.S['services'][key]
        offered = [w for w, _ in plan_windows(key, cfg['plan'])]
        remote = (getattr(self, '_remote', None) or {}).get(key) or {}
        shown = []
        for w, label in WINDOWS:
            d = (self._usage.get(key) or {}).get(w) or {}
            if cfg['mode'] == 'manual':
                keep = w in offered or d.get('pct') is not None
            elif (remote.get(w) or {}).get('pct') is not None:
                keep = True
            elif (remote.get(w) or {}).get('label') and d.get('note') == 'unlimited':
                keep = True                      # Copilot's chat and completions
            else:
                keep = w in offered and (base(key), w) != ('codex', 'month') and not (
                    w in remote and d.get('na') and d.get('note') in (None, 'not reported'))
            if keep:
                shown.append((w, label))
        return shown or WINDOWS

    def _credit(self, key):
        """What is left of the credits the user has added to Claude or ChatGPT, '' without any."""
        credit = (self._meta.get(key) or {}).get('credit') if self.S['services'][key]['mode'] == 'auto' else None
        if credit and credit.startswith('+'):            # Claude: '+€12.50'
            return tr('{} left', credit[1:])
        return language.note(credit) if credit else ''

    def _space_rows(self, card):
        """The room around a card's rows, from the sizes they were built with, at the scale of now."""
        for r in card['rows'].values():
            for part in (r['row'], r['lab'], r['pct'], r['info']):
                opts, _font, _manager, place, _gaps = screens.design(part)
                if part is r['row']:
                    part.pack_configure(pady=0 if card['tight'] else tuple(map(self._px, place['pady'])))
                    continue
                pady, border, padx = (opts.get(name, 0) for name in ('pady', 'borderwidth', 'padx'))
                if card['tight']:                        # what the border took at the sides stays
                    part.config(pady=0, bd=0, padx=self._px(padx) + self._px(border))
                else:
                    part.config(pady=self._px(pady), bd=self._px(border), padx=self._px(padx))

    def _tighten(self, cards):
        """After scale_tree, which gives every widget the size it was built with."""
        for card in cards.values():
            if card.get('tight'):
                self._space_rows(card)

    def _place_rows(self, card, shown, credit):
        """Put the rows on a card. With credits under three limits the rows move closer together, so the
        card stays as high as the others."""
        card['tight'] = bool(credit) and len(shown) > 2
        self._space_rows(card)
        for r in card['rows'].values():
            r['slot'].pack_forget()
        if card.get('credit'):
            card['credit'][0].pack_forget()
        for w, _ in shown:
            card['rows'][w]['slot'].pack(fill='x', expand=True)
        if credit:
            card['credit'][0].pack(fill='x', expand=True)

    def _refresh_cards(self):
        C = self._C
        u24 = self.S['use24']
        now_l = lnow(self.S['tz_off'])
        for key, card in self._cards.items():
            cfg = self.S['services'][key]
            if not cfg.get('enabled'):
                for w, r in card['rows'].items():
                    r['pct'].config(text=tr('off'), fg=C['muted'])
                    r['info'].config(text=tr('disabled'))
                    self._draw_bar(r['bar'], 0, C['border'])
                card['dot'].config(bg=C['border'])
                continue
            u = self._usage.get(key) or {}
            worst = None                         # no current reading: grey, not green
            shown = self._windows(key)
            if card.get('out'):
                if cursor_login.signed(key):
                    card['out'].pack(side='right')
                else:
                    card['out'].pack_forget()
            if card.get('ask'):
                frame, update = card['ask']
                if cfg['mode'] == 'auto' and any(d.get('note') == SIGN_IN for d in u.values()):
                    update()
                    if card.get('shown') != SIGN_IN:
                        card['shown'] = SIGN_IN
                        self._place_rows(card, (), '')
                        frame.pack(fill='both', expand=True)
                        if self._visible:            # the text may need more room than the rows had
                            self._root.after_idle(self._fit_height)
                    card['dot'].config(bg=NO_READING)
                    continue
                frame.pack_forget()
            credit = self._credit(key) if card.get('credit') else ''
            if card.get('shown') != (shown, bool(credit)):
                card['shown'] = shown, bool(credit)
                self._place_rows(card, shown, credit)
            if credit:
                card['credit'][1].config(text=credit)
            for w, wlabel in shown:
                r = card['rows'][w]
                r['lab'].config(text=self._label(key, w, wlabel))
                r['info'].config(fg=C['muted'])
                d = u.get(w) or {'na': True, 'note': 'reading…'}
                if d.get('na'):
                    r['pct'].config(text='—', fg=C['muted'])
                    r['info'].config(text=language.note(d.get('note') or 'n/a'))
                    self._draw_bar(r['bar'], 0, C['border'])
                    continue
                old = d.get('old')
                if d.get('stale') and not old:
                    r['pct'].config(text='—', fg=C['muted'])
                    r['info'].config(text=tr('stale, run the CLI to refresh'))
                    self._draw_bar(r['bar'], 0, C['border'])
                    continue
                pct = min(d.get('pct', 0), 999)
                if not old:
                    worst = max(pct, worst or 0)
                colour = C['muted'] if old else self.level_color(pct)
                left = self.S.get('show') == 'left'
                shown = max(0, 100 - pct) if left else pct
                r['pct'].config(text=f"{shown:.0f}%", fg=colour)
                # info text
                reset_l = d.get('reset_l')
                period = w if cfg['mode'] == 'manual' else self._raw(key, w).get('period') or w
                passed, out = pace.pace(period, pct, reset_l, now_l)
                if old:
                    passed = out = None              # its speed says nothing about now
                self._draw_bar(r['bar'], min(shown, 100), colour,
                               1 - passed if left and passed is not None else passed)
                pool, extra = d.get('pool'), ''
                if d.get('money'):
                    base = office_dashboard.amount(d['money'], left)
                elif d.get('count'):                     # Copilot's requests
                    used, cap = d['count']
                    base = f'{cap - used if left else used:.0f} / {cap:.0f}'
                elif pool and pool[0] is not None and pool[1]:
                    included = {'used': pool[0], 'cap': pool[1], 'currency': 'USD'}
                    same = office_dashboard.same_measure(pct, included)
                    base = office_dashboard.amount(included, left) if same else None
                    if not same:
                        extra = tr('Included in the plan: {} used', office_dashboard.amount(included))
                else:
                    base = None
                if passed is not None:
                    soon = out and out - now_l < datetime.timedelta(hours=20)
                    r['bar'].note = pace.explain(
                        passed, pct, (fmt_clock if soon else fmt_dt_short)(out, u24) if out else '', left)
                if extra:                            # dollars that measure something else than the bar
                    r['bar'].note = '\n'.join(filter(None, (r['bar'].note, extra)))
                note = language.note(d.get('note'))
                if reset_l is None:
                    info = base or (tr('no reset entered') if cfg['mode'] == 'manual' else '—')
                else:
                    rem = fmt_countdown(reset_l - now_l)
                    at = (fmt_clock(reset_l, u24) if period == 'h5'       # Cursor's first row is a month
                          else fmt_dt_short(reset_l, u24))
                    info = f"{base} · {at}" if base else tr('resets {}', at)
                    if not old:                  # the age of an old reading needs the room
                        info += f" · {rem}"
                if note:
                    info = f"{note} · {info}" if info and info != '—' else note
                r['info'].config(text=info)
            card['dot'].config(bg=NO_READING if worst is None else self.level_color(worst))

    def _draw_bar(self, canvas, pct, color, mark=None):
        """`mark`: where the bar would be if the limit were used evenly over its window, 0..1."""
        canvas.look, canvas.note = (pct, color, mark), ''
        self._paint_bar(canvas)

    def _paint_bar(self, canvas):
        """Draw a bar as wide as its card leaves room for."""
        if not hasattr(canvas, 'look'):
            return
        pct, color, mark = canvas.look
        canvas.delete('all')
        w, h = canvas.winfo_width(), int(canvas['height'])
        if w <= 1:                      # not on screen yet; <Configure> draws it then
            return
        if canvas.pixel:
            segs, gap = 20 if w > self._px(180) else 10, self._px(2)
            filled = round(segs * min(max(pct, 0), 100) / 100)
            if pct > 0:
                filled = max(1, filled)
            for i in range(segs):
                x, end = i * (w + gap) // segs, (i + 1) * (w + gap) // segs - gap
                c = color if i < filled else self._C['track']
                canvas.create_rectangle(x, 0, end - 1, h - 1, fill=c,
                                        outline=c if i < filled else self._C['edge'])
        else:
            canvas.create_rectangle(0, 0, w - 1, h - 1, outline=self._C['edge'])
            fw = max(1, int(w * pct / 100)) if pct > 0 else 0
            if fw:
                canvas.create_rectangle(0, 0, fw, h, fill=color, outline='')
        if mark is not None:                # a line with a gap on both sides, visible on any colour
            gap, line = self._px(1), self._px(2)
            x = round(mark * (w - line - 2 * gap)) + gap
            canvas.create_rectangle(x - gap, 0, x + line + gap, h, fill=self._C['card'], outline='')
            canvas.create_rectangle(x, 0, x + line, h, fill=self._C['text'], outline='')

def claim_single():
    """A handle for the one running ClaWus. None: another one runs, and it was asked to open its popup."""
    if sys.platform != 'win32':
        return 0
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateEventW.restype = ctypes.c_void_p
    handle = k32.CreateEventW(None, False, False, 'Local\\ClaWus-open')
    if handle and ctypes.get_last_error() == 183:       # ERROR_ALREADY_EXISTS
        k32.SetEvent(ctypes.c_void_p(handle))
        k32.CloseHandle(ctypes.c_void_p(handle))
        return None
    return handle or 0


# ── Trace of a stop ───────────────────────────────────────────────────────────
FAULT_MAX = 64 * 1024               # bytes
_fault = None                       # the open clawus-fault.log: a crash inside Python or Tk writes to it


def error_place(kind, tb):
    """An error's type and where it happened, innermost first. Never its text, which can hold a path."""
    calls = [f'{Path(frame.f_code.co_filename).name}:{line}' for frame, line in traceback.walk_tb(tb)]
    return f"{kind.__name__} at {' < '.join(calls[:-4:-1]) or '-'}"


def trace_errors():
    """Write every error that nothing caught to the log. The exe has no console that would show it."""
    def failed(kind, exc, tb):
        collectors._dbg(f'main: {error_place(kind, tb)}')
        sys.__excepthook__(kind, exc, tb)

    def thread_failed(args):
        if args.exc_type is not SystemExit:
            collectors._dbg(f'thread: {error_place(args.exc_type, args.exc_traceback)}')
        threading.__excepthook__(args)
    sys.excepthook, threading.excepthook = failed, thread_failed


def trace_start():
    global _fault
    how = f"start: ClaWus {collectors.VERSION}, {'program' if getattr(sys, 'frozen', False) else 'source'}"
    collectors._dbg(how)
    try:
        _fault = open(HERE / 'clawus-fault.log', 'a+b', buffering=0)
        trim_fault()
        _fault.write(f'{datetime.datetime.now(datetime.timezone.utc).isoformat()} {how}\n'.encode())
        faulthandler.enable(_fault)
    except OSError as exc:
        collectors._dbg('fault log: ' + type(exc).__name__)


def trim_fault():
    """Windows errors that a library handles itself are written down too, so the file can grow while ClaWus runs."""
    try:
        if _fault:
            collectors.shorten(_fault, FAULT_MAX)
    except (OSError, ValueError):
        pass


def trace_end(why):
    collectors._dbg('exit: ' + why)
    threading.excepthook = threading.__excepthook__      # a reader that is still busy fails without its window


def main():
    trace_errors()
    screens.per_monitor()
    single = claim_single()
    if single is not None:                       # a second start only opens the popup of the first: no trace
        trace_start()
        app = App(single)
        if app.ended:
            trace_end(app.ended)


if __name__ == '__main__':
    main()
