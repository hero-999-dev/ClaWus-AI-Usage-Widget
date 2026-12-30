"""What the user's API cost: a page over the token chart, drawn from the readings of api_usage."""
import re
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from datetime import datetime, timedelta, timezone

import api_usage
import language
import screens
from language import tr
from token_chart import MODELS, axis_step, number

DAYS = 31


SIGNS = {'USD': '$', 'EUR': '€', 'CNY': '¥'}


def money(value, currency='USD'):
    """$0.42, $1,234.50, and "<$0.01" for what would round to nothing. "–" for what is not known."""
    if value is None:
        return '–'
    if 0 < value < .005:
        return '<' + money(.01, currency)
    sign = SIGNS.get(currency, currency + ' ')
    text = f'{abs(value):,.2f}'
    if language.current != 'en':
        text = text.translate(str.maketrans(',.', '.,'))
    return ('-' if value <= -.005 else '') + sign + text


def amount(text):
    """The sum someone typed: "50", "12.50" or "12,50". None for nothing; ValueError for anything else."""
    text = text.strip().lstrip(''.join(SIGNS.values())).strip()
    if not text:
        return None
    if not re.fullmatch(r'\d{1,7}([.,]\d{1,2})?', text):
        raise ValueError
    return float(text.replace(',', '.')) or None


def provider_help(name):
    if name == 'claude':
        return tr('Needs an Admin key of your Claude Console organization, or a Claude Enterprise key with read:analytics. An individual account has to set up an organization first. An Admin key can also manage members and keys; ClaWus only reads with it.')
    if name == 'openai':
        return tr('Needs an Admin key of your OpenAI organization, which its owners can create. Such a key can also manage the organization; ClaWus only reads with it.')
    if name == 'openrouter':
        return tr('Any OpenRouter key shows its own spending and its limit. A management key shows every day and model.')
    if name == 'mistral':
        return tr('An ordinary Mistral key is enough. Mistral tells how much of the API budget is used, but not the costs per day.')
    if name == 'together':
        return tr('Needs a project key of Together AI. It shows the costs of every day, up to yesterday.')
    if name == 'xai':
        return tr('Needs a management key of your xAI team. Such a key can also manage the team; ClaWus only reads with it. xAI tells the costs of the month, but not per day.')
    title = api_usage.PROVIDERS[name][0]
    return tr('An ordinary {} key is enough. {} tells only the balance that is left, but not the costs.', title, title)


def problem(kind):
    return {'refused': tr('The provider did not accept this key for reading costs.'),
            'offline': tr('No connection. Try again later.'),
            'store': tr('Windows could not store or delete the key.')}.get(kind, tr('The costs could not be read.'))


def brief(row, left=False):
    """One API on its card: {'what', 'total', 'today', 'limit', 'until'} as texts, and 'used' in percent or None."""
    now, currency = api_usage.month(row), row.get('currency') or 'USD'
    held = row.get('balance')
    held = None if held is None else ' + '.join(money(*part) for part in ((held, currency), *row.get('others', ())))
    used = api_usage.used(row)
    said, today = [], ''
    if now['cost'] is not None:
        what, total = tr('This month'), money(now['cost'], currency)
        if now['today'] is not None or row.get('daily', True):
            today = f"{tr('Today')}: {money(now['today'] or 0, currency)}"
    elif held is not None:
        what, total, held = tr('Balance'), held, None
    elif used is not None:
        what = tr('This month')
        total = tr('{}% left', round(max(0, 100 - used))) if left else tr('{} of {} used', f'{used:.0f}%', '100%')
    else:
        what, total = tr('This month'), money(None)
    if now['limit'] is not None:
        said.append(tr('{} of {} used', money(now['used'], currency), money(now['limit'], currency)))
    if held is not None:
        said.append(tr('Balance: {}', held))
    until = datetime.fromtimestamp(row.get('until') or row['at'])
    return {'what': what, 'total': total, 'today': today, 'limit': ' · '.join(said), 'used': used,
            'until': tr('Data until {}', f'{language.day(until.date(), False)} {until:%H:%M}')}


class Page:
    def __init__(self, view, store):
        self.view, self.store, owner = view, store, view.owner
        self.owner = owner
        C, f, px = owner._C, owner._F, owner._px
        self._job = self._day = self._cols = self._seen = None
        self.days, self.costs = [], []
        page = self.frame = tk.Frame(view.frame, bg=C['card'])

        def label(parent, text='', color='text', size=9, bold=False):
            return tk.Label(parent, text=text, fg=C[color], bg=C['card'], anchor='w', justify='left',
                            font=(f, size, 'bold') if bold else (f, size))

        same = max(len(tr('Connect')), len(tr('Create a key')), len(tr('Save')), len(tr('Delete key')), len(tr('Delete it?')))

        def button(parent, text, command, side, padx, width=same):
            made = owner._framed(parent, text, command, width)
            made.master.pack(side=side, padx=padx)
            return made

        top = tk.Frame(page, bg=C['card'])
        top.pack(fill='x', padx=16, pady=(10, 6))
        self.back = button(top, tr('Back'), view.leave, 'left', (0, 8), len(tr('Back')))
        label(top, tr('API costs'), size=13, bold=True).pack(side='left')
        chosen = owner.__dict__.get('_token_api') or next(iter(store.data), 'claude')
        self.provider = tk.StringVar(page, chosen)
        self.list = owner._combo(top, self.provider, list(api_usage.PROVIDERS), 17,
                                 lambda k: api_usage.PROVIDERS[k][0] + (' ✓' if k in store.data else ''))
        self.list.pack(side='right')
        self._joined = set(store.data)                   # the ones with a tick in the list
        self.provider.trace_add('write', self._choose)
        self.state = label(page, color='accent')
        self.state.pack(fill='x', padx=16)

        # without a key: what it needs, and the place for it
        self.form = tk.Frame(page, bg=C['card'])
        self.what = label(self.form)
        self.what.pack(fill='x', pady=(4, 8))
        row = tk.Frame(self.form, bg=C['card'])
        row.pack(fill='x')
        self.key = tk.StringVar(page)
        self.entry = owner._entry(row, self.key, 34)
        self.entry.config(show='•')
        self.entry.master.pack(side='left', padx=(0, 8))
        self.entry.bind('<Return>', self._connect)
        self.join = button(row, tr('Connect'), self._connect, 'left', (0, 8))
        button(row, tr('Create a key'), self._create, 'left', 0)
        self.lost = button(row, tr('Delete key'), self._delete, 'left', (8, 0))      # a key without readings
        self.safe = label(self.form, color='muted')
        self.safe.pack(fill='x', pady=(8, 0))
        apart = label(self.form, tr('ClaWus then shows what the provider bills for its API. The counted tokens stay apart, because the same use can be in both.'), 'muted')
        apart.pack(fill='x', pady=(8, 0))

        # with a key: the month, the limit, the days and the models
        self.report = tk.Frame(page, bg=C['card'])
        sums = tk.Frame(self.report, bg=C['card'])
        sums.pack(fill='x')
        self.sums = {}
        for column, (key, name) in enumerate((('cost', tr('This month')), ('today', tr('Today')), ('input', tr('Input')),
                                              ('output', tr('Output')), ('cache', tr('From cache')))):
            sums.columnconfigure(column, weight=1, uniform='sum')
            cell = tk.Frame(sums, bg=C['card'])
            cell.grid(row=0, column=column, sticky='w')
            label(cell, name, 'muted').pack(anchor='w')
            self.sums[key] = label(cell, '0', size=14, bold=True)
            self.sums[key].pack(anchor='w')
        self.limit = label(self.report)
        self.limit.pack(fill='x', pady=(6, 2))
        self.meter = tk.Canvas(self.report, bg=C['bg'], highlightthickness=0, bd=0)
        self.meter.pack(fill='x')
        self.models, self.cells = tk.Frame(self.report, bg=C['card']), []
        self.models.pack(fill='x', pady=(8, 0))
        for i in range(MODELS):
            self.models.columnconfigure(i % 2, weight=1, uniform='model')
            cell = tk.Frame(self.models, bg=C['card'])
            cell.grid(row=i // 2, column=i % 2, sticky='w')
            self.cells.append((cell, label(cell, color='muted'), label(cell, '0', bold=True), label(cell, color='muted')))
            for text in self.cells[-1][1:]:
                text.pack(side='left')
        # from the bottom up, so that a low window takes from the chart
        foot = tk.Frame(self.report, bg=C['card'])
        foot.pack(side='bottom', fill='x', pady=(4, 0))
        self.end = button(foot, tr('Delete key'), self._delete, 'right', 0)
        self.end.master.pack(anchor='s')
        # only for a provider that tells its balance; beside a budget it takes its height from the chart
        warn = self.warn = tk.Frame(foot, bg=C['card'])
        self.warned = label(warn, tr('Low balance warning ({}, 0 = off)', '$'), 'muted')
        self.warned.pack(side='left', padx=(0, 6))
        self.floor = tk.StringVar(page)
        self.least = owner._entry(warn, self.floor, same)
        self.least.master.pack(side='left', padx=(0, 8))
        self.least.bind('<Return>', self._save_floor)
        button(warn, tr('Save'), self._save_floor, 'left', 0)
        plan = self.plan = tk.Frame(foot, bg=C['card'])
        plan.pack(anchor='w')
        self.planned = label(plan, tr('Monthly budget ({})', '$'), 'muted')
        self.planned.pack(side='left', padx=(0, 6))
        self.budget = tk.StringVar(page)
        self.money = owner._entry(plan, self.budget, same)
        self.money.master.pack(side='left', padx=(0, 8))
        self.money.bind('<Return>', self._save)
        button(plan, tr('Save'), self._save, 'left', 0)
        self._sure = None                                # the job that takes the question back
        self.until = label(self.report, color='muted')
        self.until.pack(side='bottom', fill='x', pady=(2, 0))
        self.note = label(self.report, bold=True)
        self.note.pack(side='bottom', fill='x')
        cv = self.canvas = tk.Canvas(self.report, bg=C['card'], highlightthickness=0, bd=0)
        cv.pack(fill='both', expand=True, pady=(8, 4))
        cv.bind('<Configure>', lambda _e: self.draw())
        cv.bind('<Motion>', self._point)
        cv.bind('<Button-1>', lambda _e: self.frame.focus_set())
        self.meter.bind('<Configure>', lambda _e: self._fill_meter())

        screens.scale_tree(page, owner._scale)
        self.fonts = [tkfont.Font(root=page, family=f, size=screens.font_size(n, owner._scale)) for n in (9, 11)]
        cv.config(width=px(620), height=px(120))
        self.meter.config(width=px(620), height=px(8))
        for text in (self.state, self.what, self.safe, apart, self.limit, self.until, self.note):
            text.config(wraplength=owner._W - px(2 * 18 + 2 * 16 + 6))
        self.report.pack(fill='both', expand=True, padx=16, pady=(0, 10))
        page.update_idletasks()
        self.need = page.winfo_reqheight() + px(8)
        self._used = None
        self._choose()
        page.place(x=0, y=0, relwidth=1, relheight=1)
        page.lift()
        self._watch()

    def close(self):
        if self._job:
            self.frame.after_cancel(self._job)
            self._job = None
        self._calm()
        self.key.set('')                                 # a key that was typed is not kept in a closed page
        self.frame.destroy()

    def _watch(self):
        """Readings come in the background; while the page is open they are renewed every hour."""
        self.store.refresh()
        if self._seen != self._state():
            self._fill()
        self._job = self.frame.after(500, self._watch)

    def _state(self):
        return self.store.version, self.provider.get(), datetime.now(timezone.utc).date()

    # ── what the user does ─────────────────────────────────────────────────
    def _choose(self, *_):
        name = self.owner._token_api = self.provider.get()
        self.key.set('')
        self._calm()                                     # the question was about the other provider
        self._day = None
        budget = self.store.data.get(name, {}).get('budget')
        self.budget.set('' if budget is None else f'{budget:.2f}'.removesuffix('.00'))
        self._show_floor()
        self._fill()

    def _connect(self, *_):
        name = self.provider.get()
        if name not in self.store.busy and self.key.get().strip():
            self.store.connect(name, self.key.get())
            self._fill()

    def _create(self):
        webbrowser.open(api_usage.PROVIDERS[self.provider.get()][2])

    def _delete(self):
        """The first click asks, the second one within four seconds deletes the key and its numbers."""
        if not self._sure:
            self._sure = self.frame.after(4000, self._calm)
            for b in (self.end, self.lost):
                b.config(text=tr('Delete it?'))
            return
        self._calm()
        name = self.provider.get()
        done = self.store.disconnect(name)
        if done:
            self.budget.set('')
        self._fill()
        if done:
            self.state.config(text=tr('Deleted from this computer. The key itself still works until you delete it at {} too.',
                                      api_usage.PROVIDERS[name][0]))

    def _calm(self):
        if self._sure:
            self.frame.after_cancel(self._sure)
            self._sure = None
            for b in (self.end, self.lost):
                b.config(text=tr('Delete key'))

    def _save(self, *_):
        try:
            self.store.budget(self.provider.get(), amount(self.budget.get()))
        except ValueError:
            self.state.config(text=tr('Enter the budget as a number, such as 50 or 12.50.'))
            return
        self.frame.focus_set()
        self._fill()

    def _show_floor(self):
        self.floor.set(f'{api_usage.floor(self.store.data.get(self.provider.get(), {})):.2f}'.removesuffix('.00'))

    def _save_floor(self, *_):
        text = self.floor.get()
        try:
            least = amount(text)
        except ValueError:
            self.state.config(text=tr('Enter the amount as a number, such as 5 or 12.50.'))
            return
        if least is None and text.strip():
            least = 0.0                                  # off; an empty box goes back to the usual one
        self.store.budget(self.provider.get(), least, 'floor')
        self._show_floor()
        self.frame.focus_set()
        self._fill()

    # ── what is shown ──────────────────────────────────────────────────────
    def _fill(self):
        self._seen = self._state()
        name = self.provider.get()
        title, row = api_usage.PROVIDERS[name][0], self.store.data.get(name)
        busy, wrong = name in self.store.busy, self.store.failed.get(name)
        self.state.config(text=tr('Asking {}...', title) if busy else problem(wrong) if wrong else '')
        if self._joined != set(self.store.data):
            self._joined = set(self.store.data)
            self.list.rename()
        if not row:
            self.report.pack_forget()
            if self.store.kept(name) and not busy:
                self.lost.master.pack(side='left', padx=(8, 0))
            else:
                self.lost.master.pack_forget()
            self.form.pack(fill='both', expand=True, padx=16, pady=(0, 10))
            self.what.config(text=provider_help(name))
            self.safe.config(text=tr('The key is saved encrypted in the Windows Credential Manager, only on this computer, and is sent only to {}.', title))
            self.join.config(state='disabled' if busy else 'normal')
            return
        self.key.set('')                                 # connected: it is in the Credential Manager now
        self.form.pack_forget()
        self.report.pack(fill='both', expand=True, padx=16, pady=(0, 10))
        now, currency = api_usage.month(row), row.get('currency') or 'USD'
        self.sums['cost'].config(text=money(now['cost'], currency))
        self.sums['today'].config(text=money(now['today'], currency))
        for key, n in zip(('input', 'cache', 'output'), now['tokens']):
            self.sums[key].config(text='–' if n is None else number(n))
        said, self._used = [], None
        if now['limit'] is not None:
            said.append(tr('{} of {} used', money(now['used'], currency), money(now['limit'], currency)))
            self._used = now['used'] / now['limit']
        elif row.get('percent') is not None:
            said.append(tr('{} of {} used', f"{row['percent']:.0f}%", '100%'))
            self._used = row['percent'] / 100
        if row.get('balance') is not None:
            said.append(tr('Balance: {}', ' + '.join(money(*part) for part in ((row['balance'], currency), *row.get('others', ())))))
        self.plan.pack_forget()
        self.warn.pack_forget()
        if row.get('balance') is not None:
            self.warn.pack(anchor='w')
            self.warned.config(text=tr('Low balance warning ({}, 0 = off)', SIGNS.get(currency, currency)))
        if now['cost'] is not None:                      # otherwise nothing a budget could be compared with
            self.plan.pack(anchor='w', pady=(self.owner._px(6) if self.warn.winfo_manager() else 0, 0))
            self.planned.config(text=tr('Monthly budget ({})', SIGNS.get(currency, currency)))
        self.limit.config(text=' · '.join(said) or ('' if now['cost'] is None else
                                                    tr('No limit known. Enter a monthly budget to see how much of it is used.')))
        self._fill_meter()
        self._name_models(now['models'], currency)
        last = datetime.now(timezone.utc).date()
        self.days = [last - timedelta(days=i) for i in range(DAYS - 1, -1, -1)]
        self.costs = [row['days'].get(day.isoformat(), {}).get('cost', 0) for day in self.days]
        until = datetime.fromtimestamp(row.get('until') or row['at'])
        self.until.config(text=tr('Data until {}. Later use can be missing. Days are in UTC.', f'{language.day(until.date(), False)} {until:%H:%M}'))
        self.draw()

    def _fill_meter(self):
        cv, C = self.meter, self.owner._C
        cv.delete('all')
        if self._used is not None:
            color = C['accent'] if self._used < .9 else C['avoid']
            cv.create_rectangle(0, 0, round(cv.winfo_width() * max(0, min(1, self._used))), cv.winfo_height(), fill=color, width=0)

    def _name_models(self, found, currency):
        rows = [(name or tr('Unknown model'), cost, tokens) for name, cost, tokens in found]
        if len(rows) > MODELS:
            more = rows[MODELS - 1:]
            rows[MODELS - 1:] = [(tr('{} more models', len(more)), sum(r[1] for r in more), sum(r[2] for r in more))]
        for (cell, name, cost, tokens), row in zip(self.cells, rows + [None] * MODELS):
            if row:
                name.config(text=row[0])
                cost.config(text=money(row[1], currency))
                tokens.config(text=number(row[2]) if row[2] else '')
                cell.grid()
            else:
                cell.grid_remove()

    def draw(self):
        cv, C, px = self.canvas, self.owner._C, self.owner._px
        cv.delete('all')
        self._cols = None
        if not self.days:
            return
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 50:                                       # not laid out yet
            w, h = int(cv['width']), int(cv['height'])
        small, big = self.fonts
        whole = self.store.data.get(self.provider.get(), {})
        if not whole.get('daily', True):
            self.note.config(text='')
            cv.create_text(w // 2, h // 2, text=tr('{} does not tell the costs per day.', api_usage.PROVIDERS[self.provider.get()][0]),
                           font=big, fill=C['muted'])
            return
        i = self._index()
        day = self.days[i]
        row = whole.get('days', {}).get(day.isoformat())
        self.note.config(text=tr('{}: {}, {} tokens without cache', language.day(day, False), money(self.costs[i]),
                                 number(row['tokens'][0] + row['tokens'][2] if row else 0)))
        cents = [max(0, round(cost * 100)) for cost in self.costs]
        top = max(cents)
        if not top:
            cv.create_text(w // 2, h // 2, text=tr('No costs in the last {} days.', DAYS), font=big, fill=C['muted'])
            return
        ticks = range(0, top + 1, axis_step(top))
        x0 = max(small.measure(money(t / 100)) for t in ticks) + px(10)
        y0, y1 = h - small.metrics('linespace') - px(8), px(8)
        slot = (w - x0) / len(cents)
        self._cols = x0, slot
        cv.create_rectangle(x0 + slot * i, y1 - px(6), x0 + slot * (i + 1), y0, fill=C['bg'], width=0)
        for t in ticks:
            y = y0 - round((y0 - y1) * t / top)
            cv.create_line(x0, y, w, y, fill=C['muted'] if t == 0 else C['border'])
            cv.create_text(x0 - px(6), y, text=money(t / 100), anchor='e', font=small, fill=C['muted'])
        bar = max(2, round(slot * .7))
        for n, value in enumerate(cents):
            x = round(x0 + slot * n + (slot - bar) / 2)
            if value:
                low = y0 - max(1, round((y0 - y1) * value / top))
                cv.create_rectangle(x, low, x + bar, y0, fill=C['accent'], width=0)
                if self.owner._pixel:                    # a stack of blocks, as in the token chart
                    for y in range(y0 - px(5), low, -px(6)):
                        cv.create_rectangle(x, y, x + bar, y + px(1), fill=C['bg' if n == i else 'card'], width=0)
            if (len(cents) - 1 - n) % 5 == 0:
                last = n == len(cents) - 1
                cv.create_text(w - px(3) if last else x + bar / 2, h, text=language.day(self.days[n], False),
                               anchor='se' if last else 's', font=small, fill=C['text'] if n == i else C['muted'])

    # ── choosing a day ─────────────────────────────────────────────────────
    def _index(self):
        """The day the note is about: the one pointed at, else the last one the provider has told about."""
        told = self.store.data.get(self.provider.get(), {}).get('days', {})
        day = self._day or max((d for d in self.days if d.isoformat() in told), default=None)
        return self.days.index(day) if day in self.days else len(self.days) - 1

    def step(self, by):
        if self.days:
            self._day = self.days[max(0, min(len(self.days) - 1, self._index() + by))]
            self.draw()

    def _point(self, event):
        if self._cols and event.x >= self._cols[0]:
            i = max(0, min(len(self.days) - 1, int((event.x - self._cols[0]) / self._cols[1])))
            if i != self._index():
                self._day = self.days[i]
                self.draw()
