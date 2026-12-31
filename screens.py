"""Which screen the popup opens on, how large it is drawn there, and the tray icon's presence.

Sizes in the UI code are written for 100% scaling. `scale_tree` keeps those design values on each
widget and applies them times the scale, so a move to another screen needs no rebuild.
"""
import ctypes
import sys
import tkinter as tk
from ctypes import wintypes

WINDOWS = sys.platform == 'win32'


def per_monitor():
    """Tell Windows that ClaWus draws sharply on every screen itself. Call before the first window."""
    if not WINDOWS:
        return
    try:
        user32 = ctypes.WinDLL('user32')
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):        # per monitor, version 2
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.WinDLL('shcore').SetProcessDpiAwareness(2)                    # before Windows 10 1703
    except (AttributeError, OSError):
        pass


def cursor():
    point = wintypes.POINT()
    if WINDOWS and ctypes.WinDLL('user32').GetCursorPos(ctypes.byref(point)):
        return point.x, point.y
    return None


class _IconId(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('hWnd', wintypes.HWND), ('uID', wintypes.UINT),
                ('guid', ctypes.c_byte * 16)]


def icon_point(icon):
    """The middle of the pystray icon on the screen, or None."""
    hwnd = getattr(icon, '_hwnd', None)
    if not WINDOWS or not hwnd:
        return None
    ident = _IconId(cbSize=ctypes.sizeof(_IconId), hWnd=hwnd, uID=0)         # pystray leaves uID at 0
    rect = wintypes.RECT()
    try:
        if ctypes.WinDLL('shell32').Shell_NotifyIconGetRect(ctypes.byref(ident), ctypes.byref(rect)):
            return None
    except (AttributeError, OSError):
        return None
    return (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2


class _MonitorInfo(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT), ('rcWork', wintypes.RECT),
                ('dwFlags', wintypes.DWORD)]


def area(point=None):
    """((left, top, right, bottom), scale) of the screen at `point`, the main screen without one. The
    area leaves out the taskbar, whatever its side and height. None when Windows gives no answer."""
    if not WINDOWS:
        return None
    try:
        user32 = ctypes.WinDLL('user32')
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        # the nearest screen for a point, the main one (it holds 0,0) without
        monitor = user32.MonitorFromPoint(wintypes.POINT(*(point or (0, 0))), 2 if point else 1)
        info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
        work = info.rcWork
        x, y = wintypes.UINT(96), wintypes.UINT(96)
        try:
            ctypes.WinDLL('shcore').GetDpiForMonitor(ctypes.c_void_p(monitor), 0, ctypes.byref(x), ctypes.byref(y))
        except (AttributeError, OSError):
            pass
        return (work.left, work.top, work.right, work.bottom), (x.value or 96) / 96
    except (AttributeError, OSError):
        return None


def keep_icon(icon):
    """Put the tray icon back if Windows lost it. pystray adds it again when Explorer restarts, but it
    does not notice when that one try fails. True when the icon had to be added."""
    if not WINDOWS or not getattr(icon, '_hwnd', None) or not icon.visible:
        return False
    from pystray._util import win32
    data = win32.NOTIFYICONDATAW(cbSize=ctypes.sizeof(win32.NOTIFYICONDATAW), hWnd=icon._hwnd,
                                 uFlags=win32.NIF_TIP, szTip=icon.title)
    if win32.Shell_NotifyIcon(win32.NIM_MODIFY, data):
        return False
    icon._show()
    return True


def points_at_100(root):
    """Font sizes in points count as at 100% scaling; the scale is applied by scale_tree."""
    if abs(float(root.tk.call('tk', 'scaling')) - 4 / 3) > .01:
        root.tk.call('tk', 'scaling', 4 / 3)
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont'):
            root.tk.call('font', 'configure', name, '-size', -12)


def px(value, scale):
    """A design size at `scale`; a line never gets thinner than one pixel."""
    if not value or scale == 1:
        return value
    return max(1, round(value * scale)) if value > 0 else round(value * scale)


def font_size(points, scale):
    return points if scale == 1 else -round(points * 4 / 3 * scale)


_SIZES = ('padx', 'pady', 'borderwidth', 'highlightthickness', 'wraplength')


def _number(value):
    try:
        return round(float(str(value)))
    except ValueError:
        return 0


def _pads(w, info):
    """padx / pady of a pack or grid entry as one number or a pair."""
    out = {}
    for side in ('padx', 'pady'):
        pair = tuple(_number(v) for v in w.tk.splitlist(str(info.get(side, 0)) if not isinstance(info.get(side), tuple) else info[side]))
        if any(pair):
            out[side] = pair
    return out


def _design(w):
    """What `w` was built with, at 100%."""
    opts = {}
    for opt in _SIZES + (('width', 'height') if w.winfo_class() in ('Frame', 'Canvas') else ()):
        try:
            value = _number(w.cget(opt))
        except tk.TclError:
            continue
        if value:
            opts[opt] = value
    try:
        font = w.tk.splitlist(w.cget('font'))
    except tk.TclError:
        font = ()
    if len(font) == 1:                       # TkDefaultFont and its like
        font = ('Segoe UI', 9)
    manager = w.winfo_manager()
    place = _pads(w, w.pack_info() if manager == 'pack' else w.grid_info()) if manager in ('pack', 'grid') else {}
    gaps = {}
    if w.winfo_class() == 'Frame':
        for col in range(w.grid_size()[0]):
            gap = _number(w.columnconfigure(col)['minsize'])
            if gap:
                gaps[col] = gap
    return opts, font, manager, place, gaps


def design(w):
    """`_design`, noted down at the first call: that one comes before anything changes the widget's sizes."""
    if '_design' not in w.__dict__:
        w._design = _design(w)
    return w._design


BOX = 24                    # the height of every button, drop-down and entry field


def box(parent, make, scale=1, **frame):
    """What `make(frame)` builds, in a frame of the shared height; `.master` is what goes into the layout.
    Placed, not packed: Tk gives the three kinds, and every font, a height of their own."""
    outer = tk.Frame(parent, **frame)
    inner = make(outer)
    inner.place(x=0, y=0, relwidth=1, relheight=1)
    outer._box = inner, scale
    fit_box(outer)
    return inner


def fit_box(outer, scale=None):
    """After another text, font or scale: as wide as its content asks for."""
    inner, old = outer._box
    scale = scale or old
    outer._box = inner, scale
    outer.configure(width=inner.winfo_reqwidth() + 2 * _number(outer.cget('padx')), height=px(BOX, scale))


def scale_tree(top, scale, images=None):
    """Give everything under `top` its size at `scale`. `images`: old picture name → new picture."""
    stack, boxes = [top], []
    while stack:
        w = stack.pop()
        stack.extend(w.winfo_children())
        if '_box' in w.__dict__:
            boxes.append(w)
        if scale == 1 and '_design' not in w.__dict__:       # built at 100% and shown at 100%
            continue
        opts, font, manager, place, gaps = design(w)
        change = {opt: px(value, scale) for opt, value in opts.items()}
        if len(font) > 1 and _number(font[1]) > 0:
            change['font'] = (font[0], font_size(_number(font[1]), scale), *font[2:])
        for opt in ('image', 'selectimage') if images else ():
            try:
                new = images.get(str(w.cget(opt)))
            except tk.TclError:
                continue
            if new:
                change[opt] = new
        if change:
            w.configure(**change)
        if place and w.winfo_manager() == manager:
            (w.pack_configure if manager == 'pack' else w.grid_configure)(
                **{side: tuple(px(v, scale) for v in pair) for side, pair in place.items()})
        for col, gap in gaps.items():
            w.columnconfigure(col, minsize=px(gap, scale))
    for w in boxes:                          # last: their content has its font now
        fit_box(w, scale)
