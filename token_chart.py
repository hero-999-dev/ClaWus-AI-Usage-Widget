"""The tokens used per day, or per hour of one day, in the place of the cards, drawn from the counts of token_usage."""
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import date, datetime, timedelta

import collectors
import language
import prices
import screens
import token_usage
from language import tr

NAMES = {'claude': 'Claude', 'codex': 'Codex', 'mistral': 'Mistral Vibe', 'antigravity': 'Antigravity', 'cursor': 'Cursor',
         'opencode': 'OpenCode', 'hermes': 'Hermes', 'copilot': 'Copilot'}
# without counts these are not named: few have them, and the first two are counted only through Pixel AI Orchestra
IF_USED = ('antigravity', 'cursor', 'opencode', 'hermes', 'copilot')
IN_A_ROW = 5           # names in one row of the key of the colours
SPANS = ('1', '7', '10', '15', '30', '60', '90', 'all')
MODELS = 6             # the models of one service that get a place of their own
DAY_BARS = 92          # longer times get a bar per 7 days, or per 28 when those are too many as well
# Each service in its company's colour: Claude's orange, OpenAI's green, Mistral's yellow (its orange is
# too close to Claude's), Google's blue, Cursor's white or black. OpenCode, Hermes and Copilot have what is left. A colour filter keeps the family of
# each colour and moves them as far apart as its eye type needs; tests/test_tokens.py measures that.
# {filter: (on dark cards, on light cards)}
SERVICE_COLORS = {
    'Off': (('#D97757', '#2BD4A8', '#FFD800', '#4285F4', '#FFFFFF', '#A283AA', '#AEA4EF', '#78FFA5'),
            ('#B8532F', '#10A37F', '#C79200', '#1967D2', '#262626', '#840876', '#0C001F', '#0000C3')),
    'Weak green': (('#FD8537', '#0F9B89', '#FFF12F', '#9EBDFF', '#FFFFFF', '#E911FD', '#B0DCBA', '#699600'),
                   ('#842B02', '#1590A1', '#B49600', '#0922D7', '#000000', '#23146A', '#290103', '#7869FF')),
    'Weak red': (('#FD8537', '#25C2C2', '#FFF12F', '#8688FE', '#FFFFFF', '#FE436B', '#B0CB6A', '#FF00C3'),
                 ('#6E1E00', '#086B6C', '#A69C13', '#4074FB', '#000000', '#1E0260', '#6411B7', '#A596B4')),
    'Weak blue': (('#FF8162', '#11A22F', '#F4CE23', '#78C7FD', '#FFFFFF', '#A1B63C', '#A5832F', '#96FFD2'),
                  ('#9A3C00', '#044B11', '#B49600', '#3E52FC', '#000000', '#560140', '#F80DC2', '#00003C')),
    'Grayscale': (('#C0C0C0', '#878787', '#E1E1E1', '#A5A5A5', '#FFFFFF', '#D1D1D1', '#959595', '#F0F0F0'),
                  ('#696969', '#262626', '#9C9C9C', '#474747', '#000000', '#121212', '#828282', '#030303')),
    'High contrast': (('#FD5B0B', '#2196A7', '#F4CE23', '#9EBDFF', '#FFFFFF', '#7109DA', '#952E07', '#A569FF'),
                      ('#6E1E00', '#107C8B', '#B49600', '#3600AA', '#000000', '#1C0339', '#FD00F7', '#A54B00'))}


def number(n):
    """1234567 as "1.2M": three digits at most."""
    if n < 1000:
        return str(n)
    n, unit = next((n / size, unit) for size, unit in ((1000, 'K'), (10**6, 'M'), (10**9, 'B'))
                   if n < 999.5 * size or unit == 'B')
    text = f'{n:.1f}' if n < 99.95 else f'{n:.0f}'
    text = text.removesuffix('.0')
    return (text if language.current == 'en' else text.replace('.', ',')) + unit


def axis_step(top):
    """The distance between the axis lines, 1, 2 or 5 times a power of ten: two to five lines."""
    step = 1
    while top / step > 5:
        step = step * 5 // 2 if str(step)[0] == '2' else step * 2
    return step


def service_colors(dark, cf):
    """{service: colour} on a dark or light card with this colour filter."""
    return dict(zip(NAMES, SERVICE_COLORS[cf][not dark]))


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


def by_model(days, models, dates, service):
    """[(model, tokens without the cache)] of one service, the most used first. The last one is None: the
    answers whose log does not name their model, or is gone."""
    found, rest = {}, sum(row[0] + row[2] for row in totals(days, dates, service))
    for day in dates:
        for name, n in models.get(day.isoformat(), {}).get(service, {}).items():
            found[name] = found.get(name, 0) + n
            rest -= n
    return sorted(found.items(), key=lambda x: (-x[1], x[0])) + [(None, rest)] * (rest > 0)


def spent(days, models, costs, dates, service):
    """(dollars at the API prices, tokens without the cache that have no price) of these days."""
    money, bare = 0, sum(row[0] + row[2] for row in totals(days, dates, service))
    for day in dates:
        for key, found in costs.get(day.isoformat(), {}).items():
            if service in ('all', key):
                money += sum(found.values())
                counts = models.get(day.isoformat(), {}).get(key, {})
                bare -= sum(counts.get(name, 0) for name in found)
    return money, max(0, bare)


def bar_days(n):
    """How many days one bar stands for when n days are shown."""
    return 1 if n <= DAY_BARS else 7 if n <= DAY_BARS * 7 else 28


def together(rows, size):
    """The rows added up in groups of `size`."""
    return [tuple(map(sum, zip(*rows[i:i + size]))) for i in range(0, len(rows), size)]


class View:
    def __init__(self, owner, store, colors):
        """`colors`: {service: (input, output)}; with all services shown the first one stands for the service."""
        self.owner, self.store = owner, store
        C, f, px = owner._C, owner._F, owner._px
        self.C, self.colors = C, colors
        self._busy = None                                # since when a count runs
        self._job, self._seen, self._day, self._cols = None, None, None, None
        dlg = self.frame = tk.Frame(owner._grid, bg=C['card'], highlightbackground=C['border'],
                                    highlightthickness=2 if owner._pixel else 1)

        def label(parent, text='', color='text', size=9, bold=False):
            return tk.Label(parent, text=text, fg=C[color], bg=C['card'], anchor='w', justify='left',
                            font=(f, size, 'bold') if bold else (f, size))

        top = tk.Frame(dlg, bg=C['card'])
        top.pack(fill='x', padx=16, pady=(10, 6))
        self.back = owner._framed(top, tr('Back'), self.leave, len(tr('Back')))
        self.back.master.pack(side='left', padx=(0, 8))
        self.title = label(top, tr('Token usage'), size=13, bold=True)
        self.title.pack(side='left')
        # kept across openings: whoever looks at Codex looks at Codex again
        self.service = tk.StringVar(dlg, owner.__dict__.get('_token_view', ('all', '7'))[0])
        self.span = tk.StringVar(dlg, owner.__dict__.get('_token_view', ('all', '7'))[1])
        self.named, self.offers = self._named(), self._offers()
        self._keep_choice()
        self.choices = list(self.offers)
        self.services = owner._combo(top, self.service, self.choices, 17, lambda key: self.offers.get(key, key))
        self.services.pack(side='right')
        spans = owner._combo(top, self.span, list(SPANS), 17, lambda n: tr('All time') if n == 'all' else tr('Today') if n == '1' else tr('Last {} days', n))
        spans.pack(side='right', padx=(0, 8))
        self.api = None                                  # the page of the API costs, while it is open
        owner._framed(top, 'API', self.open_api, len(tr('Back'))).master.pack(side='right', padx=(0, 8))
        spans.bind('<<ComboboxSelected>>', lambda _e: self.leave(all=True))      # another time, or the same one again
        for var in (self.service, self.span):
            var.trace_add('write', self._choose)

        sums = tk.Frame(dlg, bg=C['card'])
        sums.pack(fill='x', padx=16)
        self.sums, self.swatches = {}, []
        for column, (key, name) in enumerate((('input', 'Input'), ('output', 'Output'), ('cache', 'From cache'),
                                               ('cost', 'At API prices'))):
            sums.columnconfigure(column, weight=1)
            cell = tk.Frame(sums, bg=C['card'])
            cell.grid(row=0, column=column, sticky='w')
            head = tk.Frame(cell, bg=C['card'])
            head.pack(anchor='w')
            if key in ('input', 'output'):
                self.swatches.append(tk.Frame(head, bg=C['card'], width=10, height=10))
                self.swatches[-1].pack(side='left', padx=(3, 3))
            label(head, tr(name), 'muted').pack(side='left')
            if key == 'cache':
                label(head, '(' + tr('not in the chart') + ')', 'muted').pack(side='left')
            line = tk.Frame(cell, bg=C['card'])
            line.pack(anchor='w')
            self.sums[key] = label(line, '0', size=14, bold=True)
            self.sums[key].pack(side='left')
        self.bare = label(line, color='muted')           # how many tokens have no price
        self.bare.pack(side='left')

        # the key of the chart with all services: colour, name and tokens of each
        self.legend = tk.Frame(dlg, bg=C['card'])
        self.legend.pack(fill='x', padx=16, pady=(8, 0))
        self.shares, self.keys, self.marks = {}, {}, {}
        for key, name in NAMES.items():
            cell = self.keys[key] = tk.Frame(self.legend, bg=C['card'])
            self.marks[key] = tk.Frame(cell, bg=colors[key][0], width=10, height=10)
            self.marks[key].pack(side='left', padx=(3, 3))
            label(cell, name, 'muted').pack(side='left')
            self.shares[key] = label(cell, '0', bold=True)
            self.shares[key].pack(side='left')

        self._name_services(NAMES)                       # all of them, for the height

        # the models of one service: name, tokens and share of each
        self.models, self.cells = tk.Frame(dlg, bg=C['card']), []
        self.models.pack(fill='x', padx=16, pady=(8, 0))
        for i in range(MODELS):
            self.models.columnconfigure(i % 2, weight=1, uniform='model')
            cell = tk.Frame(self.models, bg=C['card'])
            cell.grid(row=i // 2, column=i % 2, sticky='w')
            self.cells.append((cell, label(cell, color='muted'), label(cell, '0', bold=True), label(cell, color='muted')))
            for text in self.cells[-1][1:]:
                text.pack(side='left')

        cv = self.canvas = tk.Canvas(dlg, bg=C['card'], highlightthickness=0, bd=0)
        cv.pack(fill='both', expand=True, padx=16, pady=(10, 4))
        cv.bind('<Configure>', lambda _e: self.draw())
        cv.bind('<Motion>', self._point)
        cv.bind('<Button-1>', self._click)
        self.note = label(dlg, bold=True)
        self.note.pack(fill='x', padx=16)
        self.split = label(dlg)
        self.split.pack(fill='x', padx=16, pady=(2, 0))
        self.peak = label(dlg, color='muted')
        self.peak.pack(fill='x', padx=16, pady=(2, 0))
        self.foot = label(dlg, tr('Counted from the logs on this computer. Cursor and Antigravity keep no counts there: only their use through Pixel AI Orchestra is shown.')
                          + ' ' + tr('The dollars are an estimate at the public API prices of {}; a subscription does not cost that.',
                                     language.day(date.fromisoformat(prices.READ), True)),
                          'muted')
        self.foot.pack(fill='x', padx=16, pady=(2, 8))

        screens.scale_tree(dlg, owner._scale)
        self.fonts = [tkfont.Font(root=dlg, family=f, size=screens.font_size(n, owner._scale)) for n in (9, 11)]
        cv.config(width=px(620), height=px(150))
        for text in (self.note, self.split, self.peak, self.foot):
            text.config(wraplength=owner._W - px(2 * 18 + 2 * 16 + 8))
        # what only one of the two views shows, with its place: _fill takes it away and puts it back
        self._places = [(w, {**w.pack_info(), 'before': after}) for w, after in (
            (self.legend, cv), (self.split, self.peak), (self.models, cv),
            *((s, s.master.winfo_children()[1]) for s in self.swatches))]
        dlg.update_idletasks()                           # now both are there: the height with room for the higher one
        self._need = dlg.winfo_reqheight() + px(8) - min(self.models.winfo_reqheight() + px(8),
                                                        self.legend.winfo_reqheight() + self.split.winfo_reqheight() + px(10))
        self._name_services(self.named)
        self._fill()
        self._place()

    @property
    def need(self):
        return max(self._need, self.api.need if self.api else 0)

    def open_api(self):
        if not self.api:
            import api_chart                             # it draws with this module
            kept = len(self.owner._words)
            self.api = api_chart.Page(self, self.owner._api())
            del self.owner._words[kept:]                 # a new language builds the page again
            self.owner._fit_height()
            self.api.frame.focus_set()

    def _close_api(self):
        if self.api:
            self.api.close()
            self.api = None

    def _place(self):
        px = self.owner._px
        self.frame.place(x=px(4), y=px(4), relwidth=1, relheight=1, width=-px(8), height=-px(8))

    def show(self):
        """Over the cards, with the choice made last (maybe in the chart of the other style)."""
        service, span = self.owner.__dict__.get('_token_view', ('all', '7'))
        if (service, span) != (self.service.get(), self.span.get()) and service in self.choices:
            self.service.set(service)
            self.span.set(span)
        if not self.frame.winfo_manager():
            self._place()
        self._day = None
        self.count()
        if self._seen != self._state() or self._index() != self._drawn:
            self._fill()
        if self.owner.__dict__.get('_token_api'):        # it was open in the other style or language
            self.open_api()

    def hide(self):
        """Away, but kept: showing it again takes a moment, building it takes much longer."""
        if self._job:
            self.frame.after_cancel(self._job)
            self._job = None
        self._close_api()
        self.frame.place_forget()

    def recolor(self, C, colors):
        """Another theme or filter. The owner has recoloured the widgets; the services and the bars are left."""
        self.C, self.colors = C, colors
        for key, mark in self.marks.items():
            mark.config(bg=colors[key][0])
        self._fill()
        if self.api:
            self.api._fill()

    def open(self):
        return bool(self.frame and self.frame.winfo_exists())

    def close(self, *_):
        if self.open():
            if self._job:
                self.frame.after_cancel(self._job)
            self._close_api()
            self.frame.destroy()
        self.frame = self._job = None

    def count(self):
        """Look for new tokens now."""
        if self.api:
            self.api.store.refresh(asked=True)
        self.store.start()
        if not self._job:
            self._watch()

    # ── what is shown ──────────────────────────────────────────────────────
    def _watch(self):
        """The counting runs in the background; show how far it is and what it has found."""
        self._job = None
        if not self.open():
            return
        busy = self.store.progress is not None
        self._busy = (self._busy or time.monotonic()) if busy else None
        if self._seen != self._state():
            self._fill()
        if busy:
            self._job = self.frame.after(300, self._watch)

    def _state(self):
        done = self.store.progress
        return date.today(), self.store.version, None if done is None else int(done * 100), self.store.failed, self._inside(), tuple(self._offers().items())

    def _named(self):
        """The services the list and the key of the colours name."""
        return [k for k in NAMES if k not in IF_USED or any(k in rows for rows in self.store.days.values())]

    def _offers(self):
        """{choice: its text} of the list: every service, and each account of one that has several with counts."""
        offers, counted = {'all': tr('All services')}, {key for row in self.store.accounts.get('days', {}).values() for key in row}
        for service in self._named():
            offers[service] = NAMES[service]
            more = {f'{service}:{token_usage.home(folder)}': key for key, folder in list(collectors.ACCOUNTS.items())
                    if folder and collectors.base(key) == service}
            more = {choice: key for choice, key in more.items() if choice in counted}
            if more:
                offers[service] = tr('{}: all accounts', NAMES[service])
                for choice, key in {**({f'{service}:': service} if f'{service}:' in counted else {}), **more}.items():
                    name = self.owner._service_name(key)
                    name = name if len(name) <= 24 else name[:23] + '…'
                    offers[choice] = f'{name} ({key})' if name in offers.values() else name      # the list tells them apart by their text
        return offers

    def _keep_choice(self):
        """An account that is gone from the list gives way to its service."""
        if self.service.get() not in self.offers:
            service = self.service.get().split(':')[0]
            self.service.set(service if service in self.offers else 'all')

    def _name_services(self, named):
        for column in range(IN_A_ROW):                   # each as wide as its text, the rest shared out
            self.legend.columnconfigure(column, weight=int(column < len(named)))
        for key in NAMES:
            self.keys[key].grid_remove()
        for i, key in enumerate(named):
            self.keys[key].grid(row=i // IN_A_ROW, column=i % IN_A_ROW, sticky='w')

    def _choose(self, *_):
        self.owner._token_view = (self.service.get(), self.span.get())
        self._day = None
        self._fill()

    # ── inside a bar ───────────────────────────────────────────────────────
    def _inside(self):
        """[(first day, how many days)] of the bars that are open, one in the other. Another style keeps it."""
        return self.owner.__dict__.get('_token_inside', ())

    def _opens(self, i):
        return not self.hourly and any(self.rows[i])

    def enter(self):
        """Show what the chosen bar is made of: the hours of a day, or the days of a longer time."""
        i = self._index()
        if self._opens(i):
            self.owner._token_inside = (*self._inside(), (self.dates[i], self.size))
            self._day = None
            self._fill()

    def leave(self, all=False):
        """One step back, with the bar still chosen. False if no bar is open."""
        if self.api and not all and self.owner._api_home:    # it was opened from the cards
            return self.owner._close_tokens()
        if self.api and not all:
            self._close_api()
            self.owner._token_api = None
            self.owner._fit_height()
            self.frame.focus_set()
            return True
        inside = self._inside()
        if inside:
            self.owner._token_inside = () if all else inside[:-1]
            self._day = None if all else inside[-1][0]
            self._fill()
        return bool(inside)

    def _fill(self):
        self._seen = self._state()
        if self.named != self._named():                  # the first count has found another service
            self.named = self._named()
            self._name_services(self.named)
        if self.offers != self._offers():
            self.offers = self._offers()
            self._keep_choice()
            self.choices[:] = self.offers
            self.services.rename()
        today = date.today()
        span, service = self.span.get(), self.service.get()
        inside = self._inside()
        last, n = today, 0
        if inside:
            first, n = inside[-1]
            last = first + timedelta(days=n - 1)
        self.hourly = n == 1 or not inside and span == '1'
        if self.hourly or inside:
            pass
        elif span == 'all':                              # from the first day with a count
            n = max(7, (today - date.fromisoformat(min(self.store.days, default=today.isoformat()))).days + 1)
        else:
            n = int(span)
        self.size = size = bar_days(n)
        self.years = (today - last).days + n > 300       # the same day may come twice
        n = -(-n // size) * size
        # one account has its counts apart, in the same form
        found = self.store.accounts if ':' in service else vars(self.store)
        by_day, by_hour, models, costs = (found.get(name, {}) for name in ('days', 'hours', 'models', 'costs'))
        counts = by_hour if self.hourly else by_day
        days = ([datetime(last.year, last.month, last.day, hour) for hour in range(24)] if self.hourly else
                [last - timedelta(days=i) for i in range(n - 1, -1, -1)])
        self.dates = days[::size]                        # the first day of each bar
        self.rows = together(totals(counts, days, service), size)
        single = parts(counts, days, service)
        self.parts = together(single, size)
        self.highest = max(((sum(row), day) for row, day in zip(single, days)), key=lambda x: x[0])
        self.inks = [pair[0] for pair in self.colors.values()] if service == 'all' else self.colors[service.split(':')[0]]
        for i, (widget, place) in enumerate(self._places):
            if (i < 2) == (service == 'all'):            # the first two belong to the chart of all services
                widget.pack(**place)
            else:
                widget.pack_forget()
        if service == 'all':
            for key, column in zip(NAMES, zip(*self.parts)):
                self.shares[key].config(text=number(sum(column)))
        else:
            for swatch, ink in zip(self.swatches, self.inks):
                swatch.config(bg=ink)
            self._name_models(by_day, models, costs, [last] if self.hourly else days, service)
        self.title.config(text=self._name_days(*inside[-1]) if inside else tr('Token usage'))
        if inside:
            self.back.master.pack(side='left', padx=(0, 8), before=self.title)
        else:
            self.back.master.pack_forget()
        for n, key in enumerate(('input', 'cache', 'output')):
            self.sums[key].config(text=number(sum(row[n] for row in self.rows)))
        money, bare = spent(by_day, models, costs, [last] if self.hourly else days, service)
        self.sums['cost'].config(text=self._dollars(money) if money or not bare else '—')
        self.bare.config(text='(' + tr('{} without a price', number(bare)) + ')' if bare else '')
        self.draw()

    @staticmethod
    def _dollars(money):
        import api_chart                                 # it draws with this module
        return '≈ ' + api_chart.money(money)

    def _name_models(self, by_day, models, spending, dates, service):
        found = by_model(by_day, models, dates, service)
        whole = sum(n for _name, n in found)
        costs = {}
        for day in dates:
            for name, money in spending.get(day.isoformat(), {}).get(service, {}).items():
                costs[name] = costs.get(name, 0) + money
        named = [(tr('Unknown model') if name is None else name, n) for name, n in found]
        if len(named) > MODELS:
            more = named[MODELS - 1:]
            named[MODELS - 1:] = [(tr('{} more models', len(more)), sum(n for _name, n in more))]
        for (cell, name, tokens, share), row in zip(self.cells, named + [None] * MODELS):      # "2 more models" has no price here
            if row:
                part = row[1] / whole * 100 if whole else None       # all of it came from the cache
                name.config(text=row[0])
                tokens.config(text=number(row[1]))
                share.config(text='–' if part is None else '<1%' if part < 1 else f'{min(part, 99) if len(named) > 1 else part:.0f}%')
                if row[0] in costs:
                    share.config(text=f"{share['text']} · {self._dollars(costs[row[0]])}")
                cell.grid()
            else:
                cell.grid_remove()

    def draw(self):
        cv, C, px = self.canvas, self.C, self.owner._px
        cv.delete('all')
        self._cols, self._drawn = None, self._index()
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 50:                                       # not laid out yet
            w, h = int(cv['width']), int(cv['height'])
        small, big = self.fonts
        heights = [sum(row) for row in self.parts]
        top = max(heights)
        self._tell()
        done = self.store.progress
        if done is not None and (not top or self._busy and time.monotonic() - self._busy > 1.5):    # the short ones need no bar
            middle, wide, thick = (h // 2 + px(18), px(300), px(8)) if not top else (px(2), w, px(4))
            left = (w - min(w, wide)) // 2
            for share, color in ((1, 'border'), (done, 'accent')):
                cv.create_rectangle(left, middle - thick // 2, left + round(min(w, wide) * share), middle + thick // 2, fill=C[color], width=0)
        if not top:
            text = tr('No token counts found.') if done is None else tr('Reading the logs: {}%', int(done * 100))
            cv.create_text(w // 2, h // 2, text=text, font=big, fill=C['muted'])
            return
        step = axis_step(top)
        ticks = range(0, top + 1, step)
        x0 = max(small.measure(number(t)) for t in ticks) + px(10)
        y0, y1 = h - small.metrics('linespace') - px(8), px(8)
        slot = (w - x0) / len(heights)
        self._cols = x0, slot
        chosen = self._drawn
        cv.create_rectangle(x0 + slot * chosen, y1 - px(6), x0 + slot * (chosen + 1), y0, fill=C['bg'], width=0)
        for t in ticks:
            y = y0 - round((y0 - y1) * t / top)
            cv.create_line(x0, y, w, y, fill=C['muted'] if t == 0 else C['border'])
            cv.create_text(x0 - px(6), y, text=number(t), anchor='e', font=small, fill=C['muted'])
        bar = max(2, min(px(44), round(slot * .7)))
        names = [f'{day:%H:%M}' if self.hourly else language.day(day, self.years) for day in self.dates]
        room = max(map(small.measure, names)) + px(10)
        # where the last name begins: it may have moved in from the edge
        free = min(w - px(3) - small.measure(names[-1]), x0 + slot * (len(names) - .5) - small.measure(names[-1]) / 2)
        every = next((n for n in ((1, 2, 3, 4, 6, 12) if self.hourly else (1, 2, 5, 10, 20)) if slot * n >= room), 50)
        for i, (name, row) in enumerate(zip(names, self.parts)):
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
            middle, edge, last = x + bar / 2, w - px(3), i == len(heights) - 1
            if i % every == 0 if self.hourly else last or (len(heights) - 1 - i) % every == 0 and middle + small.measure(name) / 2 + px(8) <= free:
                fits = middle + small.measure(name) / 2 <= edge        # else it ends at the edge
                cv.create_text(middle if fits else edge, h, text=name, anchor='s' if fits else 'se',
                               font=small, fill=C['text'] if i == chosen else C['muted'])

    def _name(self, i):
        """The day or the hour of a bar, or its first and last day."""
        first = self.dates[i]
        if self.hourly:
            return f'{first:%H:%M} – {first + timedelta(hours=1):%H:%M}'
        return self._name_days(first, self.size)

    def _name_days(self, first, n):
        name = language.day(first, self.years)
        return name if n == 1 else f'{name} – {language.day(first + timedelta(days=n - 1), self.years)}'

    def _tell(self):
        done = self.store.progress
        i = self._index()
        top, day = self.highest
        n_in, cache, n_out = map(number, self.rows[i])
        self.note.config(text=tr('{}: input {}, output {}, from cache {}', self._name(i), n_in, n_out, cache))
        self.split.config(text=' · '.join(f'{name} {number(n)}' for name, n in zip(NAMES.values(), self.parts[i]) if n)
                          if self.service.get() == 'all' else '')
        if done is not None:
            text = tr('Reading the logs: {}%', int(done * 100))
        elif self.store.failed:
            text = tr('Could not read the logs.')
        elif top:
            text = (tr('Highest hour: {}, {} without cache', f'{day:%H:%M}', number(top)) if self.hourly else
                    tr('Highest day: {}, {} without cache', language.day(day, self.years), number(top))
                    + ' · ' + tr('Click a day to see its hours.' if self.size == 1 else 'Click a bar to see its days.'))
        else:
            text = ''
        self.peak.config(text=text)

    # ── choosing a day ─────────────────────────────────────────────────────
    def _index(self):
        """The bar the note is about: the one pointed at, else today or this hour, inside a bar the highest one."""
        if self._day in self.dates:
            return self.dates.index(self._day)
        if self._inside():
            return max(range(len(self.parts)), key=lambda i: sum(self.parts[i]))
        return datetime.now().hour if self.hourly else len(self.dates) - 1

    def _pick(self, i):
        i = max(0, min(len(self.dates) - 1, i))
        if i != self._index():
            self._day = self.dates[i]
            self.draw()

    def _point(self, event):
        if self._cols and event.x >= self._cols[0]:
            self._pick(int((event.x - self._cols[0]) / self._cols[1]))
        self.canvas.config(cursor='hand2' if self._cols and event.x >= self._cols[0] and self._opens(self._index()) else '')

    def _click(self, event):
        self.frame.focus_set()                           # the keys go on from here
        self._point(event)
        if self._cols and event.x >= self._cols[0]:
            self.enter()

    def _step(self, event, by):
        if self.api:
            if event.widget.winfo_class() not in ('TCombobox', 'Entry'):
                self.api.step(by)
            return
        if event.widget.winfo_class() != 'TCombobox':    # there the arrows change the choice
            self._pick(self._index() + by)

    def _open_key(self, event):
        if not self.api and event.widget.winfo_class() not in ('TCombobox', 'Button'):
            self.enter()
