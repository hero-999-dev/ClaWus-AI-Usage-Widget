"""The window with the tokens used per day, drawn from the counts of token_usage."""
import tkinter as tk
import tkinter.font as tkfont
from datetime import date, timedelta

import language
import screens
from language import tr

NAMES = {'claude': 'Claude', 'codex': 'Codex', 'mistral': 'Mistral Vibe'}
SPANS = ('7', '30')
# Each service in its company's colour: Claude's orange, OpenAI's green, Mistral's yellow (its orange is
# too close to Claude's). Every set stays apart for every eye type (tests/test_tokens.py), so the
# "Weak ..." filters need no colours of their own.
SERVICE_COLORS = {'dark': ('#D97757', '#2BD4A8', '#FFD800'), 'light': ('#B8532F', '#10A37F', '#C79200'),
                  'light strong': ('#9A3D1A', '#0A6B53', '#A67C00')}


def number(n):
    """1234567 as "1.2M": three digits at most below a thousand millions."""
    if n < 1000:
        return str(n)
    n, unit = (n / 1000, 'K') if n < 999_500 else (n / 1_000_000, 'M')
    text = f'{n:.1f}' if n < 99.95 else f'{n:.0f}'
    text = text.removesuffix('.0')
    return (text if language.current == 'en' else text.replace('.', ',')) + unit


def axis_step(top):
    """The distance between the axis lines, 1, 2 or 5 times a power of ten: two to five lines."""
    step = 1
    while top / step > 5:
        step = step * 5 // 2 if str(step)[0] == '2' else step * 2
    return step


def service_colors(C, dark, gray, strong):
    """{service: colour} on this card. Grayscale has no hues: there the services are three greys."""
    row = (C['best'], C['good'], C['avoid']) if gray else \
        SERVICE_COLORS['dark' if dark else 'light strong' if strong else 'light']
    return dict(zip(NAMES, row))


def series_colors(base, C, contrast, rgb):
    """(input, output) of one service. Output is its colour moved towards the text, or towards the card
    where colour and text are too much alike, so the two stay apart in every theme and colour filter."""
    def mix(other, share):
        return '#%02x%02x%02x' % tuple(round(a + (b - a) * share) for a, b in zip(rgb(base), rgb(C[other])))
    light = mix('text', .8)
    return base, light if contrast(light, base) >= 1.7 else mix('card', .5)


def totals(days, dates, service):
    """[(input, cache, output)] for each of the dates; service 'all' adds the services up."""
    out = []
    for day in dates:
        rows = [v for k, v in days.get(day.isoformat(), {}).items() if service in ('all', k)]
        out.append(tuple(map(sum, zip(*rows))) if rows else (0, 0, 0))
    return out


def parts(days, dates, service):
    """What each bar is made of, from the bottom up: input and output of one service, or with 'all'
    the tokens of each service. The cache is in neither."""
    if service != 'all':
        return [(row[0], row[2]) for row in totals(days, dates, service)]
    return list(zip(*([row[0] + row[2] for row in totals(days, dates, k)] for k in NAMES)))


class Window:
    def __init__(self, owner, store, colors):
        """`colors`: {service: (input, output)}; with all services shown the first one stands for the service."""
        self.owner, self.store = owner, store
        C, f, px = owner._C, owner._F, owner._px
        self.C, self.colors = C, colors
        self._job, self._seen, self._day, self._cols = None, None, None, None
        dlg = self.dialog = tk.Toplevel(owner._pop)
        dlg.withdraw()
        dlg.title('ClaWus · ' + tr('Token usage'))
        dlg.configure(bg=C['card'])
        dlg.transient(owner._pop)
        dlg.bind('<Escape>', self.close)
        dlg.protocol('WM_DELETE_WINDOW', self.close)
        dlg.bind('<Left>', lambda e: self._step(e, -1))
        dlg.bind('<Right>', lambda e: self._step(e, 1))

        def label(parent, text='', color='text', size=9, bold=False):
            return tk.Label(parent, text=text, fg=C[color], bg=C['card'], anchor='w', justify='left',
                            font=(f, size, 'bold') if bold else (f, size))

        top = tk.Frame(dlg, bg=C['card'])
        top.pack(fill='x', padx=16, pady=(13, 8))
        label(top, tr('Token usage'), size=13, bold=True).pack(side='left')
        # kept across openings: whoever looks at Codex looks at Codex again
        self.service = tk.StringVar(dlg, owner.__dict__.get('_token_view', ('all', '7'))[0])
        self.span = tk.StringVar(dlg, owner.__dict__.get('_token_view', ('all', '7'))[1])
        services = {'all': tr('All services'), **NAMES}
        owner._combo(top, self.service, list(services), 12, services.get).pack(side='right')
        owner._combo(top, self.span, list(SPANS), 12, lambda n: tr('Last {} days', n)).pack(side='right', padx=(0, 8))
        for var in (self.service, self.span):
            var.trace_add('write', self._choose)

        sums = tk.Frame(dlg, bg=C['card'])
        sums.pack(fill='x', padx=16)
        self.sums, self.swatches = {}, []
        for column, (key, name) in enumerate((('input', 'Input'), ('output', 'Output'), ('cache', 'From cache'))):
            sums.columnconfigure(column, weight=1, uniform='sum')
            cell = tk.Frame(sums, bg=C['card'])
            cell.grid(row=0, column=column, sticky='w')
            head = tk.Frame(cell, bg=C['card'])
            head.pack(anchor='w')
            if key != 'cache':
                self.swatches.append(tk.Frame(head, bg=C['card'], width=10, height=10))
                self.swatches[-1].pack(side='left', padx=(3, 3))
            label(head, tr(name), 'muted').pack(side='left')
            if key == 'cache':
                label(head, '(' + tr('not in the chart') + ')', 'muted').pack(side='left')
            self.sums[key] = label(cell, '0', size=14, bold=True)
            self.sums[key].pack(anchor='w')

        # the key of the chart with all services: colour, name and tokens of each
        self.legend = tk.Frame(dlg, bg=C['card'])
        self.legend.pack(fill='x', padx=16, pady=(8, 0))
        self.shares = {}
        for column, (key, name) in enumerate(NAMES.items()):
            self.legend.columnconfigure(column, weight=1, uniform='share')
            cell = tk.Frame(self.legend, bg=C['card'])
            cell.grid(row=0, column=column, sticky='w')
            tk.Frame(cell, bg=colors[key][0], width=10, height=10).pack(side='left', padx=(3, 3))
            label(cell, name, 'muted').pack(side='left')
            self.shares[key] = label(cell, '0', bold=True)
            self.shares[key].pack(side='left')

        cv = self.canvas = tk.Canvas(dlg, bg=C['card'], highlightthickness=0, bd=0)
        cv.pack(fill='both', expand=True, padx=16, pady=(10, 4))
        cv.bind('<Configure>', lambda _e: self.draw())
        cv.bind('<Motion>', self._point)
        self.note = label(dlg, bold=True)
        self.note.pack(fill='x', padx=16)
        self.split = label(dlg)
        self.split.pack(fill='x', padx=16, pady=(2, 0))
        self.peak = label(dlg, color='muted')
        self.peak.pack(fill='x', padx=16, pady=(2, 0))
        self.foot = label(dlg, tr('Counted from the logs on this computer. Cursor and Antigravity keep no counts there.'),
                          'muted')
        self.foot.pack(fill='x', padx=16, pady=(2, 12))

        screens.scale_tree(dlg, owner._scale)
        self.fonts = [tkfont.Font(root=dlg, family=f, size=screens.font_size(n, owner._scale)) for n in (9, 11)]
        cv.config(width=px(620), height=px(220))
        # what only one of the two views shows, with its place: _views takes it away and puts it back
        self._places = [(w, {**w.pack_info(), 'before': after}) for w, after in (
            (self.legend, cv), (self.split, self.peak), *((s, s.master.winfo_children()[1]) for s in self.swatches))]
        self.store.start()
        dlg.update_idletasks()                           # measured with both, so either view has room
        size = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        self._fill()
        dlg.update_idletasks()
        left, top_edge, right, bottom = owner._work_area()
        width, height = min(right-left-48, size[0]), min(bottom-top_edge-52, size[1])
        for text in (self.note, self.split, self.peak, self.foot):
            text.config(wraplength=width - px(32))
        x = max(left+6, min(right-width-24, owner._pop.winfo_rootx()+18))
        y = max(top_edge+6, min(bottom-height-60, owner._pop.winfo_rooty()+26))
        dlg.geometry(f'{width}x{height}+{x}+{y}')
        dlg.minsize(min(width, px(460)), min(height, px(330)))
        owner._title_bar(dlg)
        dlg.attributes('-topmost', True)
        owner._reveal(dlg)
        if self.open():
            self._watch()

    def open(self):
        return bool(self.dialog and self.dialog.winfo_exists())

    def close(self, *_):
        if self.open():
            if self._job:
                self.dialog.after_cancel(self._job)
            self.dialog.destroy()
        self.dialog = self._job = None

    # ── what is shown ──────────────────────────────────────────────────────
    def _watch(self):
        """The counting runs in the background; show how far it is and what it has found."""
        self._job = None
        if not self.open():
            return
        busy = self.store.progress is not None
        if self._seen != self._state():
            self._fill()
        if busy:
            self._job = self.dialog.after(300, self._watch)

    def _state(self):
        done = self.store.progress
        return self.store.version, None if done is None else int(done * 100), self.store.failed

    def _choose(self, *_):
        self.owner._token_view = (self.service.get(), self.span.get())
        self._day = None
        self._fill()

    def _fill(self):
        self._seen = self._state()
        today = date.today()
        self.dates = [today - timedelta(days=n) for n in range(int(self.span.get()) - 1, -1, -1)]
        service = self.service.get()
        self.rows = totals(self.store.days, self.dates, service)
        self.parts = parts(self.store.days, self.dates, service)
        self.inks = [pair[0] for pair in self.colors.values()] if service == 'all' else self.colors[service]
        for i, (widget, place) in enumerate(self._places):
            if (i < 2) == (service == 'all'):
                widget.pack(**place)
            else:
                widget.pack_forget()
        if service == 'all':
            for key, column in zip(NAMES, zip(*self.parts)):
                self.shares[key].config(text=number(sum(column)))
        else:
            for swatch, ink in zip(self.swatches, self.inks):
                swatch.config(bg=ink)
        for n, key in enumerate(('input', 'cache', 'output')):
            self.sums[key].config(text=number(sum(row[n] for row in self.rows)))
        self.draw()

    def draw(self):
        cv, C, px = self.canvas, self.C, self.owner._px
        cv.delete('all')
        self._cols = None
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 50:                                       # not laid out yet
            w, h = int(cv['width']), int(cv['height'])
        small, big = self.fonts
        heights = [sum(row) for row in self.parts]
        top = max(heights)
        self._tell(top, heights)
        if not top:
            text = '' if self.store.progress is not None else tr('No token counts found.')
            cv.create_text(w // 2, h // 2, text=text, font=big, fill=C['muted'])
            return
        step = axis_step(top)
        ticks = range(0, top + 1, step)
        x0 = max(small.measure(number(t)) for t in ticks) + px(10)
        y0, y1 = h - small.metrics('linespace') - px(8), px(8)
        slot = (w - x0) / len(heights)
        self._cols = x0, slot
        chosen = self._index()
        cv.create_rectangle(x0 + slot * chosen, y1 - px(6), x0 + slot * (chosen + 1), y0, fill=C['bg'], width=0)
        for t in ticks:
            y = y0 - round((y0 - y1) * t / top)
            cv.create_line(x0, y, w, y, fill=C['muted'] if t == 0 else C['border'])
            cv.create_text(x0 - px(6), y, text=number(t), anchor='e', font=small, fill=C['muted'])
        bar = max(2, min(px(44), round(slot * .7)))
        every = 1 if len(heights) <= 10 else 5
        for i, (day, row) in enumerate(zip(self.dates, self.parts)):
            x = round(x0 + slot * i + (slot - bar) / 2)
            low = y0
            for value, color in zip(row, self.inks):
                gap = px(1) if low < y0 else 0           # a thin line of the card between two parts
                size = round((y0 - y1) * value / top)
                if value:
                    size = max(size, gap + 1)            # little use is still seen
                if size > gap:
                    cv.create_rectangle(x, low - size, x + bar, low - gap, fill=color, width=0)
                    low -= size
            if self.owner._pixel:                        # Pixel style: the bar is a stack of blocks
                back = C['bg'] if i == chosen else C['card']
                for y in range(y0 - px(5), low, -px(6)):
                    cv.create_rectangle(x, y, x + bar, y + px(1), fill=back, width=0)
            if (len(heights) - 1 - i) % every == 0:
                middle, edge = x + bar / 2, w - px(3)
                fits = middle + small.measure(language.day(day)) / 2 <= edge        # else it ends at the edge
                cv.create_text(middle if fits else edge, h, text=language.day(day), anchor='s' if fits else 'se',
                               font=small, fill=C['text'] if i == chosen else C['muted'])

    def _tell(self, top, heights):
        done = self.store.progress
        i = self._index()
        n_in, cache, n_out = map(number, self.rows[i])
        self.note.config(text=tr('{}: input {}, output {}, from cache {}', language.day(self.dates[i]), n_in, n_out, cache))
        self.split.config(text=' · '.join(f'{name} {number(n)}' for name, n in zip(NAMES.values(), self.parts[i]) if n)
                          if self.service.get() == 'all' else '')
        if done is not None:
            text = tr('Reading the logs: {}%', int(done * 100))
        elif self.store.failed:
            text = tr('Could not read the logs.')
        elif top:
            text = tr('Highest day: {}, {} without cache', language.day(self.dates[heights.index(top)]), number(top))
        else:
            text = ''
        self.peak.config(text=text)

    # ── choosing a day ─────────────────────────────────────────────────────
    def _index(self):
        return self.dates.index(self._day) if self._day in self.dates else len(self.dates) - 1

    def _pick(self, i):
        i = max(0, min(len(self.dates) - 1, i))
        if i != self._index():
            self._day = self.dates[i]
            self.draw()

    def _point(self, event):
        if self._cols and event.x >= self._cols[0]:
            self._pick(int((event.x - self._cols[0]) / self._cols[1]))

    def _step(self, event, by):
        if event.widget.winfo_class() != 'TCombobox':    # there the arrows change the choice
            self._pick(self._index() + by)
