"""Read the same sanitized quota records as Pixel Office. No connections here."""
from datetime import datetime, timedelta, timezone
import time

import language
import office_bridge as bridge
import screens
from language import tr

NAMES = {'claude': 'Claude', 'codex': 'Codex', 'google': 'Antigravity', 'mistral': 'Mistral',
         'cursor': 'Cursor', 'copilot': 'Copilot'}
PERIODS = {'h5': '5 hours', 'week': 'Weekly', 'month': 'Monthly'}
AGE_HOURS = {'h5': 1, 'day': 6, 'week': 12, 'month': 24}
STATUS = {'missing': 'No reading', 'unavailable': 'Unavailable', 'signed_out': 'Sign in',
          'blocked': 'Blocked', 'disabled': 'Disabled'}
SCOPES = {'all': 'Shared', 'external': 'Third-party', 'gemini': 'Gemini',
          'auto': 'Auto', 'api': 'API'}
SOURCES = {'manual': 'Manual', 'service': 'Provider', 'snapshot': 'Local', 'header': 'Headers'}


def is_fresh(period, observed, reset, now):
    """One rule for the cards, the tray icon, the messages and Orchestra: how old a reading may be, and that its
    limit has not started again since. Times in milliseconds."""
    return now - observed < AGE_HOURS[period] * 3_600_000 and not (reset and reset <= now)


def amount(value, left=False):
    """The currency in provider metadata is authoritative, including for tiny nonzero amounts.
    left: the money that remains instead of the money spent."""
    m = bridge.budget(value)
    if not m:
        return ''
    def show(v):
        return '<0.01' if 0 < v < .01 else f'{v:.2f}'.rstrip('0').rstrip('.')
    return f"{m['currency']} {show(max(0, m['cap'] - m['used']) if left else m['used'])}/{show(m['cap'])}"


def same_measure(pct, money):
    """Does this money say the same as the percentage beside it? Cursor's dollars are only those included in the
    plan, its percentage also counts the bonus use, so the dollars can be gone at 20%."""
    m = bridge.budget(money)
    return bool(m and m['cap']) and abs(min(m['used'] / m['cap'], 1) * 100 - min(pct, 100)) <= 2


def as_local(stamp, hours):
    if not stamp:
        return None
    try:
        return (datetime.fromtimestamp(stamp / 1000, timezone.utc) +
                timedelta(hours=hours)).replace(tzinfo=None)
    except (ValueError, OSError, OverflowError):
        return None


def manual_entry(value, reset, observed):
    pct = str(value).strip().replace(',', '.')
    when = str(reset).strip()
    if not pct and not when:
        return {'reset': '', 'pct': 0}
    number = bridge.number(pct)
    if number is None or not 0 <= number <= 100:
        raise ValueError('Enter a used percentage from 0 to 100. Clear both fields to omit the window.')
    if when:
        try:
            when = datetime.strptime(when, '%Y-%m-%d %H:%M').strftime('%Y-%m-%d %H:%M')
        except ValueError:
            raise ValueError('Use YYYY-MM-DD HH:MM for the reset, or leave it blank.') from None
    return {'pct': number, 'reset': when, 'observed': observed}


def summary(snapshot, *, now=None, tz=0):
    """Show every scope. Count fresh windows under the same age/reset rules as Pixel Office."""
    now = now or int(time.time() * 1000)
    records = bridge.sanitize(snapshot, now)['providers']
    rows, available = [], set()
    expired = recent = 0
    latest, upcoming = 0, None
    for name, label in NAMES.items():
        rec = records.get(name) or {}
        windows = rec.get('windows', [])
        if not windows:
            note = STATUS.get(rec.get('status'), 'No reading')
            if name == 'cursor' and rec.get('status') == 'signed_out':
                note = 'Dashboard signed out'
            if name == 'cursor' and rec.get('status') == 'managed_login':
                note = 'CLI-managed login'
            rows.append(dict(name=label, state=note, fresh=False, provider=name))
            continue
        for w in sorted(windows, key=lambda x: (x['scope'], tuple(PERIODS).index(x['period']))):
            reset, observed = w['reset'], w['observed']
            latest = max(latest, observed)
            ended = bool(reset and reset <= now)
            current = is_fresh(w['period'], observed, reset, now)
            state = 'Reset passed' if ended else 'Stale' if not current else SOURCES[w['source']]
            if current:
                available.add(name)
                recent += 1
                if reset and (not upcoming or reset < upcoming[0]):
                    upcoming = (reset, label)
            else:
                expired += 1
            rows.append(dict(
                name=label, scope=SCOPES.get(w['scope'], w['scope'].title()), period=PERIODS[w['period']],
                used=w['used'], money='' if name == 'cursor' and not same_measure(w['used'], w.get('money'))
                else amount(w.get('money')), reset=as_local(reset, tz),
                observed=as_local(observed, tz), fresh=current, state=state, provider=name))
    return dict(rows=rows, sources=len(available), count=recent, stale=expired,
                at=as_local(latest, tz), next=(as_local(upcoming[0], tz), upcoming[1]) if upcoming else None)



class Panel:
    """The two free card cells show what the Office process can currently see."""

    def __init__(self, owner, grid, row, column, span):
        import tkinter as tk
        self.owner = owner
        self.dialog = None
        self.last = None
        self.metrics = {'rows': []}
        c = owner._C
        f = owner._F
        box = tk.Frame(grid, bg=c['card'], padx=12, pady=9,
                       highlightbackground=c['border'], highlightthickness=2 if owner._pixel else 1)
        self.box = box
        box.grid(row=row, column=column, columnspan=span, padx=4, pady=4, sticky='nsew')
        title = tk.Frame(box, bg=c['card'])
        title.pack(fill='x')
        tk.Label(title, text='PIXEL AI ORCHESTRA' if owner._pixel else 'Pixel AI Orchestra', bg=c['card'],
                 fg=c['accent'], font=(f, 10, 'bold')).pack(side='left')
        more = owner._framed(title, '', self.details, strong=True)
        owner._worded(lambda: owner._button_text(more, tr('All windows') + '  ›'))
        # a panel with a row of its own is wide and low: its text stands in three blocks side by side
        first = second = third = box
        if span > 1:
            blocks = tk.Frame(box, bg=c['card'])
            blocks.pack(fill='x', pady=(4, 0))
            first, second, third = (tk.Frame(blocks, bg=c['card']) for _ in range(3))
            for column, part in enumerate((first, second, third)):
                part.grid(row=0, column=column, sticky='nw' if column == 0 else 'n' if column == 1 else 'ne')
                blocks.columnconfigure(column, weight=1)
        small = 1 if span > 1 and owner._pixel else 0      # its fixed-width font needs more room
        self.total = tk.Label(first, text='', font=(f, 10 - small, 'bold'), bg=c['card'], fg=c['text'],
                              justify='left', wraplength=298)
        self.total.pack(anchor='w', pady=(8, 0))
        self.when = tk.Label(second, text='', font=(f, 9 - small), bg=c['card'], fg=c['muted'],
                             justify='left', wraplength=298)
        self.when.pack(anchor='w', pady=(3, 0))
        self.hosts = tk.Label(third, font=(f, 9 - small), bg=c['card'], fg=c['text'], justify='left', wraplength=298)
        self.hosts.pack(anchor='w', pady=(6, 0))
        owner._worded(lambda: self.hosts.config(text=tr('GLM uses Mistral · Grok uses Cursor')))
        # the longest text; in a wide panel the title row has the room for it in every language
        self.cursor = tk.Label(title if span > 1 else third, text='', font=(f, 8), bg=c['card'], fg=c['muted'],
                               justify='left', wraplength=0 if span > 1 else 298)
        if span > 1:
            self.cursor.pack(side='left', padx=(12, 0))
        else:
            self.cursor.pack(anchor='w', pady=(1, 0))

    def refresh(self):
        tz, fmt = self.owner.S['tz_off'], self.owner.S['use24']
        data = summary(bridge.read_json(bridge.target()), tz=tz)
        self.metrics = data
        self.total.config(text=tr('{} sources · {} current · {} stale', data['sources'], data['count'], data['stale']))
        from_time = self._date(data['at']) if data['at'] else tr('waiting for data')
        next_item = data['next']
        reset = (f"{next_item[1]} · {self._date(next_item[0])}" if next_item else tr('unknown'))
        self.when.config(text=tr('Latest reading  {}\nNext reset  {}', from_time, reset))
        cursor = next(row for row in data['rows'] if row['provider'] == 'cursor')
        note = 'Cursor signed out. Office checks the CLI.' if (
            cursor['state'] == 'Dashboard signed out') else 'Only limits, models and token totals are shared.'
        if cursor['state'] == 'CLI-managed login':
            note = 'Cursor limits are in Cursor Usage.'
        self.cursor.config(text=tr(note))
        if self.dialog and self.dialog.winfo_exists() and self.last != (data, tz, fmt):
            self._fill_table()
        self.last = (data, tz, fmt)

    def _date(self, dt):
        return f"{language.day(dt)} {dt.strftime('%H:%M' if self.owner.S['use24'] else '%I:%M %p')}" if dt else '—'

    def close(self, *_):
        if self.dialog and self.dialog.winfo_exists():
            self.dialog.destroy()
        self.dialog = None

    def details(self):
        import tkinter as tk
        from tkinter import ttk
        if self.dialog and self.dialog.winfo_exists():
            self.dialog.lift()
            return
        self.refresh()
        c, f = self.owner._C, self.owner._F
        dlg = tk.Toplevel(self.owner._pop)
        self.dialog = dlg
        dlg.withdraw()
        dlg.title('ClaWus · Pixel Office')
        dlg.configure(bg=c['bg'])
        dlg.transient(self.owner._pop)
        dlg.bind('<Escape>', self.close)
        dlg.protocol('WM_DELETE_WINDOW', self.close)
        top = tk.Frame(dlg, bg=c['bg'])
        top.pack(fill='x', padx=16, pady=(13, 9))
        tk.Label(top, text=tr('Shared quota windows'), fg=c['text'], bg=c['bg'],
                 font=(f, 13, 'bold')).pack(side='left')
        self.owner._framed(top, tr('Close'), self.close, strong=True)
        view = tk.Frame(dlg, bg=c['bg'])
        view.pack(fill='both', expand=True, padx=16)
        view.rowconfigure(0, weight=1)
        view.columnconfigure(0, weight=1)
        cv = self.canvas = tk.Canvas(view, bg=c['bg'], highlightthickness=0, bd=0)
        cv.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(view, command=cv.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        horizontal = ttk.Scrollbar(view, orient='horizontal', command=cv.xview)
        horizontal.grid(row=1, column=0, sticky='ew')
        cv.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        dlg.bind('<MouseWheel>', lambda e: cv.yview_scroll(-1 if e.delta > 0 else 1, 'units'))
        cv.bind('<Configure>', lambda _e: self._fill_table())
        self._fill_table()
        tk.Label(dlg, text=tr('Times follow Windows. Only current readings count toward the summary.'),
                 bg=c['bg'], fg=c['muted'], font=(f, 9), anchor='w').pack(fill='x', padx=16, pady=(5, 14))
        px = self.owner._px
        screens.scale_tree(dlg, self.owner._scale)
        dlg.update_idletasks()
        left, top_edge, right, bottom = self.owner._work_area()
        width = min(right-left-48, max(px(850), self.need[0]+px(54)))
        height = min(bottom-top_edge-52, max(px(360), self.need[1]+px(140)))
        x = max(left+6, min(right-width-24, self.owner._pop.winfo_rootx()+18))
        y = max(top_edge+6, min(bottom-height-24, self.owner._pop.winfo_rooty()+26))
        dlg.geometry(f'{width}x{height}+{x}+{y}')
        self.owner._title_bar(dlg)
        dlg.attributes('-topmost', True)
        self.owner._reveal(dlg)

    def _fill_table(self):
        """Draw the table on one canvas: a label per cell means a window per cell, slow to show."""
        from tkinter import font as tkfont
        c, f, cv, px = self.owner._C, self.owner._F, self.canvas, self.owner._px
        fonts = {strong: tkfont.Font(root=cv, family=f, size=screens.font_size(9, self.owner._scale), weight='bold' if strong else 'normal')
                 for strong in (True, False)}
        height = fonts[True].metrics('linespace') + px(12)
        lines = []
        def line(idx, values, emphasis=None):
            cells = []
            for col, value in enumerate(values):
                strong = idx == 0 or col in (0, 3)
                fg = c['on_border'] if idx == 0 else c['text'] if strong else c['muted']
                if idx and col == 3 and emphasis:
                    fg = emphasis
                cells.append((str(value), fonts[strong], fg))
            lines.append((c['border'] if idx == 0 else c['card'] if idx % 2 else c['bg'], cells))
        left = self.owner.S.get('show') == 'left'
        line(0, [tr(t) for t in ('Plan', 'Scope', 'Window', 'Left' if left else 'Used', 'Spend / cap', 'Reset',
                                 'Measured', 'Source / status')])
        for idx, row in enumerate(self.metrics['rows'], 1):
            used = row.get('used')
            pct = '—' if used is None else f'{round(max(0, 100 - used), 3) if left else used:g}%'
            color = c['muted'] if not row['fresh'] else c['avoid' if used >= 90 else 'good' if used >= 70 else 'best']
            line(idx, [row['name'], tr(row.get('scope', '—')), tr(row.get('period', '—')), pct, row.get('money') or '—',
                       self._date(row.get('reset')), self._date(row.get('observed')), tr(row['state'])], color)
        widths = [max(font.measure(text) for text, font, _fg in column) + px(18)
                  for column in zip(*(cells for _bg, cells in lines))]
        self.need = sum(widths), height * len(lines)
        full = max(self.need[0], cv.winfo_width())
        spare = (full - self.need[0]) / len(widths)
        cv.delete('all')
        for idx, (bg, cells) in enumerate(lines):
            cv.create_rectangle(0, idx * height, full, (idx + 1) * height, fill=bg, width=0)
            x = px(9)
            for (text, font, fg), width in zip(cells, widths):
                cv.create_text(x, (idx + .5) * height, text=text, font=font, fill=fg, anchor='w')
                x += width + spare
        cv.configure(scrollregion=(0, 0, full, self.need[1]))
        self._fonts = fonts          # Tk forgets a named font once Python lets go of it

