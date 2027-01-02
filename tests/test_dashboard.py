"""Offline bridge and tray tests using fake counters, temporary files and an unmapped Tk root."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import os
import copy
import ctypes
import json
import tempfile
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch

import collectors
import office_dashboard as ui
import office_bridge as bridge
import widget
import sandbox  # noqa: F401


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time() * 1000)
        self.h = 3_600_000

    def test_dashboard_preserves_all_scopes_and_actual_billing_unit(self):
        now = self.now
        google = {'scoped': [
            dict(period=period, scope=scope, reset=now+self.h, pct=used)
            for period in ('h5', 'week') for scope, used in (('gemini', 71), ('external', 99))]}
        m = dict(currency='EUR', used=.008, cap=25)
        raw = {'cursor_remote': {'signed_out': True}, 'antigravity_remote': google,
               'mistral_remote': {'source': 'service', 'month': {'money': m, 'pct': .032}}}
        x = ui.summary(bridge.make_snapshot(raw, now=now), now=now, tz=5.5)
        self.assertEqual((x['count'], x['sources'], x['stale']), (5, 2, 0))
        self.assertEqual(x['next'][1], 'Antigravity')
        self.assertEqual(x['at'], datetime.fromtimestamp((now + 5.5*self.h)/1000, timezone.utc).replace(tzinfo=None))
        self.assertIn('EUR <0.01/25', [r.get('money') for r in x['rows']])
        self.assertIn('Dashboard signed out', [r['state'] for r in x['rows']])
        self.assertEqual(sum(r.get('scope') == 'Third-party' for r in x['rows']), 2)

    def test_the_table_has_cursors_dollars_only_when_they_match_the_percentage(self):
        for pct, beside in ((20.17, ''), (99.85, 'USD 19.97/20')):
            snap = bridge.make_snapshot({'cursor_remote': {'month': {'pct': pct, 'pool': (19.97, 20.0)}}})
            row = next(r for r in ui.summary(snap)['rows'] if r['provider'] == 'cursor')
            self.assertEqual(row['money'], beside)

    def test_stale_reset_and_unreported_are_separate(self):
        snap = bridge.make_snapshot({'codex_rl': {
            'h5': {'pct': 95}, 'week': {'pct': 4, 'reset': self.now - 1},
            'month': {'pct': 1, 'reset': self.now+1}}}, now=self.now-self.h)
        x = ui.summary(snap, now=self.now)
        self.assertEqual((x['count'], x['sources'], x['stale']), (1, 1, 2))
        self.assertEqual({r['state'] for r in x['rows']}, {'No reading', 'Stale', 'Reset passed', 'Local'})

    def test_mistral_card_keeps_money_without_reset(self):
        money = dict(used=9.91, cap=25, currency='EUR')
        cfg = {'tz_off': 0, 'services': {'mistral': widget._default_service_cfg('mistral')}}
        dt = datetime(2026, 12, 19)
        card = widget.compute_service('mistral', cfg, dt, dt, {'month': {'money': money, 'pct': 39.64}})
        self.assertEqual(ui.amount(card['month']['money']), 'EUR 9.91/25')
        self.assertEqual(ui.amount({'currency': 'EUR', 'used': -4, 'cap': 25}), '')

    def test_blank_manual_and_intentional_zero_differ(self):
        self.assertNotIn('observed', ui.manual_entry('', '', self.now))
        self.assertEqual(ui.manual_entry('0', '', self.now)['observed'], self.now)
        self.assertEqual(ui.manual_entry('1,2', '', self.now)['pct'], 1.2)
        for pct, reset in [('x', ''), ('', '2027-01-01 09:00'), ('-1', ''), ('NaN', ''),
                           ('100.5', ''), ('22', '2027-99-31 09:00')]:
            with self.assertRaises(ValueError):
                ui.manual_entry(pct, reset, self.now)

    def test_expired_manual_number_is_not_a_free_window(self):
        svc = widget._default_service_cfg('mistral')
        svc['mode'] = 'manual'
        svc['manual']['h5'] = ui.manual_entry('97', '2026-12-19 08:15', self.now)
        cfg = dict(tz_off=0, services={'mistral': svc})
        dt = datetime.fromtimestamp(self.now/1000, timezone.utc).replace(tzinfo=None)
        card = widget.compute_service('mistral', cfg, dt, dt)
        self.assertTrue(all(row['na'] for row in card.values()))

    def test_new_provider_plan_drops_old_windows_without_reviving_old_samples(self):
        old = bridge.make_snapshot({'codex_rl': {'h5': {'pct': 100}, 'week': {'pct': 88}}}, now=self.now-5000)
        new = bridge.make_snapshot({'codex_rl': {'week': {'pct': 15}}}, now=self.now)
        for a, b in ((old, new), (new, old)):
            rows = bridge.merge(a, b, now=self.now)['providers']['codex']['windows']
            self.assertEqual([(r['period'], r['used']) for r in rows], [('week', 15)])
        stale = bridge.merge(old, bridge.make_snapshot({}))['providers']['codex']
        self.assertEqual((stale['status'], len(stale['windows'])), ('unavailable', 2))

    def test_concurrent_provider_updates_are_not_lost(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'quota.json'
            def send(name):
                snap = bridge.make_snapshot({bridge.SOURCES[name]: {'week': {'pct': 25}}})
                snap['providers'] = {name: snap['providers'][name]}
                return bridge.publish(snap, path)
            with ThreadPoolExecutor(max_workers=7) as pool:
                list(pool.map(send, list(bridge.SOURCES) * 3))
            providers = bridge.read_json(path)['providers']
            self.assertEqual(set(providers), set(bridge.SOURCES))
            self.assertTrue(all(len(item['windows']) == 1 for item in providers.values()))

    def test_refresh_does_not_override_a_concurrent_manual_edit_or_disable(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)/'quota.json'
            late = bridge.make_snapshot({'codex_rl': {'week': {'pct': 25}}, 'cursor_remote': {'month': {'pct': 51}}})
            user = dict(codex={'enabled': False}, cursor={'mode': 'manual', 'manual': {
                'month': ui.manual_entry('39', '', self.now)}})
            bridge.publish(bridge.apply_manual(bridge.make_snapshot({}), user), p)
            saved = bridge.publish(late, p, auxiliary=True)['providers']
            self.assertEqual(saved['codex']['status'], 'disabled')
            self.assertTrue(saved['cursor']['manual'])
            self.assertEqual(saved['cursor']['windows'][0]['used'], 39)

    def test_bad_settings_cannot_truncate_previous_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)/'settings.json'
            bridge.atomic_json(p, {'safe': True})
            with self.assertRaises(ValueError):
                bridge.atomic_json(p, {'bad': float('nan')})
            self.assertEqual(bridge.read_json(p), {'safe': True})
            self.assertEqual(list(p.parent.iterdir()), [p])


def marked(app):
    """The tabs that are drawn as the open one."""
    return [n for n in ('_limits_btn', '_fees_btn', '_tokens_btn') if getattr(app, n).cget('bg') == app._C['accent']]


class WidgetLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = widget.tk.Tk()
            cls.root.withdraw()
        except widget.tk.TclError as exc:
            raise unittest.SkipTest(f'Tk unavailable: {exc}') from exc

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'quota.json'
        fake = patch.object(bridge, 'target', return_value=self.path)
        fake.start()
        self.addCleanup(fake.stop)
        # a real count would read the user's logs, outlive the test and write into the project's debug log
        still = patch.object(widget.token_usage.Store, 'start')
        still.start()
        self.addCleanup(still.stop)
        # API costs that a test saves are not for the next one
        self.addCleanup((widget.HERE / 'clawus-api.json').unlink, missing_ok=True)
        self.app = a = widget.App.__new__(widget.App)
        a._root = self.root
        a.S = {**widget.DEFAULTS, 'tz_off': 1, 'services': {key: widget._default_service_cfg(key)
                                                           for key in widget.SERVICES}}
        for key in ('copilot', 'opencode', 'hermes', *widget.NEWER):          # as for everyone who had ClaWus before them
            a.S['services'][key]['enabled'] = False
        a._cards, a._usage = {}, {}
        a._icon = a._office = None
        a._visible = False
        a._logo_photo = None
        a._scan_generation = 0
        a._apply_style()
        a._mk_colors()
        a._mk_popup_window()
        self.addCleanup(a._pop.destroy)
        # What still waits belongs to the window that closes now, and an error in a callback fails the test.
        self.addCleanup(lambda: [self.root.tk.call('after', 'cancel', job) for job in self.root.tk.splitlist(
            self.root.tk.call('after', 'info'))])
        errors = []
        self.root.report_callback_exception = lambda kind, exc, _trace: errors.append(f'{kind.__name__}: {exc}')
        self.addCleanup(lambda: self.assertEqual(errors, []))
        a._build_content()

    def test_five_host_cards_and_summary_fit_both_styles(self):
        a = self.app
        bridge.publish(bridge.make_snapshot({'antigravity_remote': {'scoped': [
            dict(period='h5', scope='external', pct=99)]}}))
        for style in ('Classic', 'Pixel'):
            a.S['style'] = style
            a._rebuild()
            a._usage = {}                        # a card without a reading: its row in the panel does not count
            self.assertEqual((a._pcts('antigravity'), a._icon_color()), ([], widget.NO_READING))
            a._usage = {'antigravity': {'week': {'pct': 40}}}
            self.assertEqual(set(a._cards), {'claude','codex','antigravity','cursor','mistral'})
            self.assertIn('GLM uses Mistral', a._office.hosts.cget('text'))
            self.assertIn('Grok uses Cursor', a._office.hosts.cget('text'))
            self.assertEqual(a._office.metrics['count'], 1)
            self.assertIn('99%', a._ttitle())
            self.assertEqual(a._icon_color(), a.dc('avoid').lower())
            self.assertIn('1 current', a._office.total.cget('text'))
            self.assertLessEqual(a._outer.winfo_reqwidth(), a._W)
            self.assertLessEqual(len(a._ttitle()), 127)
            cv = a._office.canvas = widget.tk.Canvas(a._pop)
            a._office._fill_table()
            self.assertEqual(sum(cv.type(i) == 'text' for i in cv.find_all()), 7*8)

    @staticmethod
    def antigravity(external, gemini=20, week=40):
        def bucket(scope, period, used):
            at = datetime.now(timezone.utc) + timedelta(hours=2 if period == '5h' else 72)
            return {'id': f'{scope}-{period}', 'window': period, 'remaining_fraction': 1 - used / 100,
                    'reset_time': at.isoformat()}
        return {'antigravity_remote': widget.collectors.agy_buckets({'command': {'data': {'groups': [{'buckets': [
            bucket('gemini', '5h', gemini), bucket('gemini', 'weekly', 30),
            bucket('3p', 'weekly', week), bucket('3p', '5h', external)]}]}}})}

    def read(self, raw, measured=None):
        """One reading of the services in `raw`; the messages it gave."""
        with patch.object(widget, 'save_cfg'), patch.object(self.app, '_notify') as notify, \
                patch.object(widget.collectors, 'measured_at', return_value=measured or {}):
            self.app._apply_events(raw)
        return [call.args[0] for call in notify.call_args_list]

    def shown(self, key):
        card = self.app._cards[key]
        return [(row['lab']['text'], row['pct']['text']) for row in (card['rows'][w] for w, _ in card['shown'][0])]

    def test_a_limit_without_a_row_is_told_and_shown_when_it_gets_close(self):
        a = self.app
        a.S['told'] = {}
        self.assertEqual(self.read(self.antigravity(96)), [])           # the first reading is silent
        a.S['told'] = {}
        self.assertEqual(self.read(self.antigravity(60)), [])
        self.assertEqual(self.shown('antigravity')[2], ('3P week', '40%'))
        self.assertEqual(self.read(self.antigravity(79)), [])
        told = self.read(self.antigravity(96))
        self.assertEqual(len(told), 1)
        self.assertIn('Antigravity 3P 5h: 96% used', told[0])
        self.assertEqual(self.shown('antigravity')[2], ('3P 5h', '96%'))
        self.assertEqual(a._cards['antigravity']['dot'].cget('bg'), a.dc('avoid').lower())
        self.assertEqual(self.read(self.antigravity(96)), [])
        told = self.read(self.antigravity(2))                           # the row changes back: one message, no false one
        self.assertEqual(len(told), 1)
        self.assertIn('3P 5h: available again', told[0])
        self.assertEqual(self.shown('antigravity')[2], ('3P week', '40%'))
        told = self.read(self.antigravity(90, week=99))
        self.assertEqual(self.shown('antigravity')[2], ('3P week', '99%'))
        self.assertEqual(len(told[0].splitlines()), 2)                  # both limits, each by its name

    def test_an_old_reading_is_shown_but_counts_nowhere(self):
        a, now = self.app, widget.unow()
        a.S['told'] = {'claude': {'h5': 0}, 'codex': {'week': 0}}
        reset = (now + timedelta(hours=2)).isoformat() + 'Z'
        old = {'claude': time.time() - 7200}
        self.assertEqual(self.read({'claude_remote': {'h5': {'pct': 96, 'reset': reset}}}, old), [])
        self.assertEqual(self.shown('claude')[0], ('5h', '96%'))
        card = a._cards['claude']
        self.assertIn('read 2h ago', card['rows']['h5']['info'].cget('text'))
        self.assertEqual(card['rows']['h5']['pct'].cget('fg'), a._C['muted'])
        self.assertEqual((card['dot'].cget('bg'), a._pcts('claude')), (widget.NO_READING, []))
        self.read({'claude_remote': {'h5': {'pct': 96, 'reset': reset}}}, {'claude': time.time()})
        self.assertEqual((card['dot'].cget('bg'), a._pcts('claude')), (a.dc('avoid').lower(), [96]))
        # Two windows of one service can have two ages: only the old one is grey, and it gives no message.
        a.S['told'] = {'claude': {'h5': 0, 'week': 0}}
        told = self.read({'claude_remote': {'h5': {'pct': 82, 'reset': reset, 'observed': time.time()},
                                            'week': {'pct': 97, 'observed': time.time() - 13 * 3600}}})
        self.assertEqual((len(told), len(told[0].splitlines()), a._pcts('claude')), (1, 1, [82]))
        self.assertEqual(card['rows']['week']['pct'].cget('fg'), a._C['muted'])
        self.assertIn('read 13h ago', card['rows']['week']['info'].cget('text'))
        self.assertNotEqual(card['rows']['h5']['pct'].cget('fg'), a._C['muted'])
        # A weekly limit moves slowly: two hours count, a day does not.
        for hours, counted in ((2, [87]), (24, [])):
            self.read({'codex_rl': {'fetched': now - timedelta(hours=hours), 'week': {'pct': 87, 'reset': (
                now + timedelta(hours=72)).isoformat() + 'Z'}}})
            self.assertEqual(self.shown('codex')[0], ('Weekly', '87%'))
            self.assertEqual(a._pcts('codex'), counted)

    def test_a_service_without_a_reading_is_grey_not_green(self):
        self.read({'cursor_remote': {'managed_login': True}})
        self.assertEqual(self.app._cards['cursor']['dot'].cget('bg'), widget.NO_READING)

    def test_the_cursor_card_asks_for_a_sign_in_and_shows_its_rows_again(self):
        a, login = self.app, widget.cursor_login
        self.addCleanup(login._states.clear)
        self.addCleanup(widget.language.use, 'en')
        self.read({'cursor_remote': {'signed_out': True}})
        card = a._cards['cursor']
        frame = card['ask'][0]
        foot, title, text = frame.winfo_children()
        button = foot.winfo_children()[0].winfo_children()[0]
        rows = lambda: [bool(r['slot'].winfo_manager()) for r in card['rows'].values()]
        self.assertTrue(frame.winfo_manager())
        self.assertFalse(any(rows()))
        self.assertEqual((title.cget('text'), button.cget('text')), ('Sign in required', 'Sign in'))
        with patch.object(login, 'start', side_effect=lambda done, key: login._states.update({key: 'waiting'})) as start:
            button.invoke()
        self.assertEqual(start.call_args.args[1], 'cursor')
        self.assertIn('Waiting', title.cget('text'))
        button.invoke()                                                      # now it says Cancel
        self.assertEqual((login.state(), button.cget('text')), ('', 'Sign in'))
        login._states['cursor'] = 'failed'
        a._refresh_cards()
        self.assertIn('did not confirm', text.cget('text'))
        login._states.clear()
        self.read({'cursor_remote': {'fetched': datetime.now(timezone.utc).replace(tzinfo=None), 'month': {'pct': 51}}})
        self.assertFalse(frame.winfo_manager())
        self.assertTrue(any(rows()))

    def test_copilot_names_its_three_quotas(self):
        a = self.app
        self.addCleanup(a._meta.clear)
        self.addCleanup(a.S.update, show=a.S.get('show', 'used'))
        a.S['services']['copilot']['enabled'] = True
        a._relayout()
        free = {'isUnlimitedEntitlement': True, 'remainingPercentage': 100}
        def read(**quotas):
            self.read({'copilot_remote': widget.collectors.copilot_answer({'quotaSnapshots': quotas})})
            rows = a._cards['copilot']['rows']
            return [tuple(rows[w][part].cget('text') for part in ('lab', 'pct', 'info')) for w, _ in a._windows('copilot')]
        premium = {'entitlementRequests': 200, 'usedRequests': 50, 'remainingPercentage': 75}
        a.S['show'] = 'used'
        self.assertEqual(read(premium_interactions=premium, chat=free, completions=free),
                         [('Premium', '25%', '50 / 200'), ('Chat', '—', 'unlimited'), ('Code', '—', 'unlimited')])
        a.S['show'] = 'left'
        self.assertEqual(read(premium_interactions=premium)[0], ('Premium', '75%', '150 / 200'))
        self.assertEqual(len(read(premium_interactions=premium)), 1)         # what is not reported gets no row
        a.S['show'] = 'used'
        limited = {'entitlementRequests': 2000, 'usedRequests': 500, 'remainingPercentage': 75}
        self.assertEqual(read(premium_interactions=premium, chat=free, completions=limited)[2], ('Code', '25%', '500 / 2000'))

    def test_every_other_card_asks_for_its_own_program(self):
        a, login = self.app, widget.cli_login
        self.addCleanup(a._meta.clear)
        for key in login.PROGRAMS:
            a.S['services'][key]['enabled'] = True
        a._relayout()
        for key, (name, _command, page) in login.PROGRAMS.items():
            frame = a._cards[key]['ask'][0]
            foot, title, text = frame.winfo_children()
            button = foot.winfo_children()[0].winfo_children()[0]
            self.read({'logins': {key: 'program'}, widget.collectors._LIVE[key]: None})
            self.assertTrue(frame.winfo_manager())
            self.assertEqual((title.cget('text'), button.cget('text')), (name + ' is not installed', 'Install'))
            with patch.object(widget.webbrowser, 'open') as opened:
                button.invoke()
            opened.assert_called_once_with(page)
            self.read({'logins': {key: 'login'}, widget.collectors._LIVE[key]: None})
            self.assertEqual((title.cget('text'), button.cget('text')), ('Sign in required', 'Sign in'))
            with patch.object(login, 'start') as start, patch.object(login, 'state', return_value='waiting'):
                a._refresh_cards()
                self.assertEqual(button.cget('text'), 'Cancel')
                with patch.object(login, 'cancel') as cancel:
                    button.invoke()
                cancel.assert_called_once_with(key)
                start.assert_not_called()
            with patch.object(login, 'start') as start:
                button.invoke()
            self.assertEqual(start.call_args[0][0], key)
            with patch.object(login, 'state', return_value='failed'):
                a._refresh_cards()
                self.assertIn('not finished', text.cget('text'))
            a._refresh_cards()

    def test_the_sign_in_folder_is_chosen_in_the_settings(self):
        a, c = self.app, widget.collectors
        self.addCleanup(c.use_folder, 'codex', '')
        self.addCleanup(a.S['services']['codex'].pop, 'folder', None)
        above = Path(tempfile.mkdtemp(dir=widget.HERE))
        folder = above / '.codex'
        folder.mkdir()
        (folder / 'auth.json').write_text('{}')
        def parts():
            todo, out = [a._cfg_body], {}
            while todo:
                w = todo.pop()
                todo += w.winfo_children()
                if w.winfo_class() in ('Button', 'Label'):
                    out[w.cget('text')] = w
            return out
        a._open_config('mistral')
        self.assertNotIn('Sign-in folder', parts())
        a._cfg_dlg.destroy()
        a._open_config('codex')
        self.assertNotIn('Usual folder', parts())
        with patch('tkinter.filedialog.askdirectory', return_value=''):         # cancelled
            parts()['Choose…'].invoke()
        self.assertNotIn('Usual folder', parts())
        with patch('tkinter.filedialog.askdirectory', return_value=str(above)):
            parts()['Choose…'].invoke()
        self.assertIn(str(folder), parts())
        self.assertIn('There is a sign-in in this folder.', parts())
        self.assertNotIn('CODEX_HOME', os.environ)                              # not before Save
        with patch.object(widget, 'save_cfg', return_value=True), patch.object(a, '_rescan') as scan, \
                patch.object(c, 'forget_account') as forget:
            a._save_config()
        scan.assert_called_once_with(force=True)
        forget.assert_called_once_with('codex')
        self.assertEqual((os.environ['CODEX_HOME'], a.S['services']['codex']['folder']), (str(folder), str(folder)))
        self.assertNotIn('CODEX_HOME', c.own_environment())
        a._open_config('codex')
        parts()['Usual folder'].invoke()
        with patch.object(widget, 'save_cfg', return_value=True), patch.object(a, '_rescan'):
            a._save_config()
        self.assertNotIn('CODEX_HOME', os.environ)
        self.assertEqual(a.S['services']['codex']['folder'], '')

    def test_the_settings_sign_out_only_what_clawus_signed_in(self):
        a, login = self.app, widget.cursor_login
        def button():
            a._open_config('cursor')
            found, todo = None, [a._cfg_body]
            while todo:
                w = todo.pop()
                todo += w.winfo_children()
                if w.winfo_class() == 'Button' and w.cget('text') == 'Sign out':
                    found = w
            return found
        with patch.object(login, 'token', return_value=None):
            self.assertIsNone(button())
            a._cfg_dlg.destroy()
        with patch.object(login, 'token', return_value='x'), patch.object(login, 'sign_out') as out, \
                patch.object(a, '_rescan') as scan:
            button().invoke()
        out.assert_called_once_with('cursor')
        scan.assert_called_once_with(force=True)

    def test_the_cursor_card_signs_out_with_a_second_click(self):
        a, login = self.app, widget.cursor_login
        out = a._cards['cursor']['out']
        with patch.object(login, 'signed', return_value=False):
            a._refresh_cards()
        self.assertFalse(out.winfo_manager())                                # not signed in through ClaWus
        for gone in (True, False):
            with patch.object(login, 'signed', return_value=True), patch.object(login, 'sign_out', return_value=gone) as sign_out, \
                    patch('tkinter.messagebox.showerror') as error, patch.object(a, '_rescan') as scan:
                a._refresh_cards()
                self.assertTrue(out.winfo_manager())
                out.invoke()
                sign_out.assert_not_called()
                self.assertEqual(out.cget('text'), 'Sign out?')
                out.invoke()
            sign_out.assert_called_once_with('cursor')
            scan.assert_called_once_with(force=True)
            self.assertEqual(error.called, not gone)
            self.assertEqual(out.cget('text'), 'Sign out')

    def test_the_token_chart(self):
        a = self.app
        self.addCleanup(widget.language.use, 'en')
        days = {(date.today() - timedelta(days=n)).isoformat(): {'claude': (n * 1_000_000, 5, 1000), 'codex': (7, 7, 7)}
                for n in range(1, 40)}
        store = widget.token_usage.Store(self.path)
        store.start = lambda: None
        store.days = days
        a._token_store, a._show = store, lambda: None
        for code in ('en', 'de', 'pl'):
            widget.language.use(code)
            for style in widget.STYLES:
                a.S['style'] = style
                a._rebuild()
                a._open_tokens()
                win = a._tokens
                self.assertIs(win.frame.master, a._grid)                          # in the place of the cards
                self.assertEqual(marked(a), ['_tokens_btn'])
                for span, bars in (('7', 7), ('10', 10), ('15', 15), ('60', 60), ('90', 90), ('all', 39 + 1), ('7', 7)):
                    win.span.set(span)
                    self.assertEqual((len(win.rows), len(win.dates)), (bars, bars), span)
                self.assertEqual(win._index(), len(win.dates) - 1)
                win._pick(0)
                self.assertIn(widget.language.day(win.dates[0]), win.note.cget('text'))
                win._pick(-5)
                self.assertEqual(win._index(), 0)
                win.span.set('30')
                self.assertEqual((len(win.rows), win._index()), (30, 29))
                fills = lambda: {win.canvas.itemcget(i, 'fill') for i in win.canvas.find_all()}
                self.assertTrue(win.legend.winfo_manager())
                self.assertLessEqual({win.colors['claude'][0], win.colors['codex'][0]}, fills())
                win._pick(0)
                self.assertIn('Codex 14', win.split.cget('text'))
                win.service.set('codex')
                self.assertEqual(win.rows[0], (7, 7, 7))
                self.assertFalse(win.legend.winfo_manager())
                self.assertEqual([s.cget('bg') for s in win.swatches], list(win.colors['codex']))
                self.assertLessEqual(set(win.colors['codex']), fills())
                win.service.set('all')                                            # and back again
                self.assertTrue(win.legend.winfo_manager())
                self.assertFalse(any(s.winfo_manager() for s in win.swatches))
                self.assertEqual(win.choices, ['all', 'claude', 'codex', 'mistral'])
                self.assertFalse(win.keys['cursor'].winfo_manager())
                day = days[max(days)]
                day['cursor'] = (3, 3, 3)                                         # a count finds another service
                store.version += 1
                win._watch()
                self.assertEqual(win.choices, ['all', 'claude', 'codex', 'mistral', 'cursor'])
                self.assertEqual(len(win.services.cget('values')), 5)
                self.assertTrue(win.keys['cursor'].winfo_manager())
                self.assertFalse(win.keys['antigravity'].winfo_manager())
                del day['cursor']
                store.version += 1
                win._watch()
                self.assertFalse(win.keys['cursor'].winfo_manager())
                hour = datetime.now().replace(minute=0, second=0, microsecond=0)
                store.hours = {hour.isoformat(): {'claude': (3, 5, 4)}, (hour - timedelta(days=1)).isoformat(): {'claude': (99, 9, 9)}}
                win.service.set('all')
                win.span.set('1')
                self.assertEqual((len(win.rows), win._index(), sum(map(sum, win.rows))), (24, hour.hour, 12))
                self.assertIn(f'{hour:%H:%M} – ', win.note.cget('text'))
                self.assertIn('7', win.peak.cget('text'))
                texts = [win.canvas.itemcget(i, 'text') for i in win.canvas.find_all() if win.canvas.type(i) == 'text']
                self.assertIn('00:00', texts)
                win._pick(23)
                self.assertIn('23:00 – 00:00', win.note.cget('text'))
                win.span.set('30')
                self.assertEqual(win._index(), 29)
                win.service.set('codex')
                win.service.set('mistral')
                texts = [win.canvas.itemcget(i, 'text') for i in win.canvas.find_all()]
                self.assertEqual(texts, [widget.tr('No token counts found.')])
                self.assertEqual((a._open_tokens(), a._tokens), (None, win))      # a second click opens no second one
                self.assertTrue(a._close_tokens())
                self.assertFalse(a._close_tokens())
                self.assertEqual(marked(a), ['_limits_btn'])
                a._open_tokens()                                                  # the choice is remembered
                self.assertEqual((a._tokens.service.get(), a._tokens.span.get()), ('mistral', '30'))
                win = a._tokens
                a.S['cf'] = 'Weak red'                                            # recoloured in place
                a._recolor()
                self.assertIs(a._tokens, win)
                now = widget.chart_colors(a._C, 'Weak red')
                self.assertEqual([m.cget('bg') for m in win.marks.values()], [c[0] for c in now.values()])
                a._reword()                                                       # built again
                self.assertIsNot(a._tokens, win)
                self.assertFalse(win.frame)
                win = a._tokens
                a._close_tokens()
                self.assertFalse(win.frame.winfo_manager())                       # hidden, but kept
                self.assertIsNone(win._job)
                height = a._H
                a.S['cf'] = 'Off'
                a._recolor()
                a._open_tokens()
                self.assertIs(a._tokens, win)
                self.assertEqual(a._H, height)                                    # the popup keeps its size
                self.assertEqual(win.marks['claude'].cget('bg'), widget.chart_colors(a._C, 'Off')['claude'][0])
                a._close_tokens()
                a._token_view = ('all', '7')

    def test_the_token_chart_of_one_account(self):
        a, day = self.app, date.today().isoformat()
        store = a._token_store = widget.token_usage.Store(self.path)
        store.start = a._show = lambda: None
        mine = f"claude:{widget.token_usage.home('work')}"
        store.days = {day: {'claude': (30, 3, 3), 'codex': (7, 7, 7)}}
        apart = {'days': {day: {'claude:': (10, 1, 1), mine: (20, 2, 2)}}, 'models': {day: {mine: {'m1': 22}}}, 'costs': {day: {mine: {'m1': 1.5}}}}
        services = {**widget.SERVICES, 'claude-2': {**widget.SERVICES['claude'], 'name': 'Claude Work'}}
        with patch.dict(widget.SERVICES, services), patch.dict(widget.collectors.ACCOUNTS, {'claude-2': 'work'}, clear=True), \
                patch.dict(a.S['services'], {'claude-2': {'enabled': False}}):
            for style in widget.STYLES:
                store.accounts = {}
                a.S['style'] = style
                a._rebuild()
                a._token_view = ('all', '7')
                a._open_tokens()
                win = a._tokens
                self.assertEqual(win.choices, ['all', 'claude', 'codex', 'mistral'])
                store.accounts = apart
                store.version += 1
                win._watch()
                self.assertEqual(win.choices, ['all', 'claude', 'claude:', mine, 'codex', 'mistral'])
                self.assertEqual(win.services.cget('values')[1:4], ('Claude: all accounts', a._service_name('claude'), 'Claude Work'))
                win.services.shown.set('Claude Work')
                self.assertEqual((win.service.get(), win.rows[-1], win.sums['cost'].cget('text')), (mine, (20, 2, 2), '≈ $1.50'))
                self.assertEqual(win.cells[0][1].cget('text'), 'm1')
                self.assertEqual([s.cget('bg') for s in win.swatches], list(win.colors['claude']))
                win.service.set('claude:')
                self.assertEqual(win.rows[-1], (10, 1, 1))
                win.service.set('claude')
                self.assertEqual(win.rows[-1], (30, 3, 3))
                win.service.set(mine)
                with patch.dict(widget.collectors.ACCOUNTS, {}, clear=True):             # removed: its service instead
                    store.version += 1
                    win._watch()
                    self.assertEqual((win.service.get(), win.rows[-1], win.services.get()), ('claude', (30, 3, 3), 'Claude'))
                a._close_tokens()

    def test_the_models_and_the_hours_of_a_day(self):
        a = self.app
        today = date.today()
        store = a._token_store = widget.token_usage.Store(self.path)
        store.start = a._show = lambda: None
        names = [f'm{n}' for n in range(8)]
        for n in range(1, 200):
            day = (today - timedelta(days=n)).isoformat()
            store.days[day] = {'claude': (90, 5, 10), 'codex': (0, 0, 0)}
            store.models[day] = {'claude': dict(zip(names, (40, 20, 10, 8, 7, 6, 5)))}
            store.hours[day + 'T09:00:00'] = {'claude': (60, 5, 5)}
            store.hours[day + 'T14:00:00'] = {'claude': (30, 0, 5)}
        texts = lambda: [' '.join(t.cget('text') for t in cell[1:]) for cell in win.cells if cell[0].winfo_manager()]
        for style in widget.STYLES:
            a.S['style'] = style
            a._rebuild()
            a._token_view = ('claude', '7')
            a._open_tokens()
            win, height = a._tokens, a._H
            self.assertFalse(win.back.master.winfo_manager())
            self.assertEqual(texts(), ['m0 240 40%', 'm1 120 20%', 'm2 60 10%', 'm3 48 8%', 'm4 42 7%', '3 more models 90 15%'])
            win.enter()                                                   # nothing used today: nothing to open
            self.assertFalse(win.hourly)
            win._pick(2)
            win._click(SimpleNamespace(x=win._cols[0] + win._cols[1] * 3.5))
            day = today - timedelta(days=3)
            self.assertEqual((win.hourly, len(win.rows), win._index(), win.title.cget('text')), (True, 24, 9, widget.language.day(day)))
            self.assertEqual(texts()[0], 'm0 40 40%')
            self.assertTrue(win.back.master.winfo_manager())
            win.enter()                                                   # an hour holds nothing more
            self.assertEqual(len(a._token_inside), 1)
            a._rebuild()
            self.assertTrue(a._tokens.hourly)                             # a rebuild stays inside the day
            win = a._tokens
            self.assertTrue(win.leave())
            self.assertEqual((win.hourly, win.dates[win._index()]), (False, day))
            self.assertFalse(win.leave())
            win.span.set('all')                                           # a bar of a week, then its day
            win._pick(5)
            week = win.dates[5]
            win.enter()
            self.assertEqual((win.hourly, win.dates), (False, [week + timedelta(days=n) for n in range(7)]))
            win._pick(1)
            win.enter()
            self.assertEqual((win.hourly, len(a._token_inside)), (True, 2))
            win.service.set('all')                                        # another service stays inside
            self.assertTrue(win.hourly and win.legend.winfo_manager())
            self.assertFalse(win.models.winfo_manager())
            win.leave()
            self.assertEqual(win.dates[win._index()], week + timedelta(days=1))
            win.leave(all=True)
            self.assertEqual((a._token_inside, win.title.cget('text'), a._H), ((), 'Token usage', height))
            win._pick(5)
            win.enter()
            a._close_tokens()
            self.assertEqual(a._token_inside, ())                         # the next opening starts outside

    def test_cards_stay_on_screen_when_one_is_added_or_dropped(self):
        a = self.app
        for visible in (True, False):
            a._visible = visible
            for on in (False, True):
                a.S['services']['cursor']['enabled'] = on
                a._relayout()
                self.assertEqual(a._outer.winfo_manager(), 'place', (visible, on))
        a._visible = False

    def test_the_token_chart_follows_the_style_and_the_height(self):
        a = self.app
        store = a._token_store = widget.token_usage.Store(self.path)
        store.start = a._show = lambda: None
        words = len(a._words)
        a._open_tokens()
        self.assertEqual(len(a._words), words)
        self.assertGreaterEqual(a._H, min(a._outer.winfo_reqheight() - a._grid.winfo_reqheight() + a._tokens.need,
                                          a._work_area()[3] - a._work_area()[1]))
        for style in reversed(widget.STYLES):
            a.S['style'] = style
            a._rebuild()
            self.assertIs(a._tokens.frame.master, a._grid)
            self.assertEqual(len([w for w in a._grid.winfo_children() if w is a._tokens.frame]), 1)
        a._relayout()
        self.assertIsNone(a._tokens)

    def test_a_side_window_takes_the_focus(self):
        win = widget.tk.Toplevel(self.root)
        self.addCleanup(win.destroy)
        win.withdraw()
        with patch.object(win, 'focus_force') as focus:
            widget.reveal(win)
        focus.assert_called_once_with()
        win.grab_release()

    def test_the_token_window_shows_how_far_the_count_is(self):
        a = self.app
        store = a._token_store = widget.token_usage.Store(self.path)
        store.start = lambda: setattr(store, 'progress', .4)
        a._show = lambda: None
        a._open_tokens()
        self.assertIn('40%', a._tokens.peak.cget('text'))
        store.progress, store.failed = None, True
        a._tokens._watch()
        self.assertEqual(a._tokens.peak.cget('text'), 'Could not read the logs.')
        self.assertIsNone(a._tokens._job)
        a._hide()
        self.assertIsNone(a._tokens)                    # the next opening shows the limits

    def test_a_kept_style_comes_back_with_current_colours_and_settings(self):
        a = self.app
        first, start = a._outer, a.S['style']
        other = next(s for s in widget.STYLES if s != start)
        a._prebuild()
        self.assertIs(a._outer, first)
        self.assertEqual(a.S['style'], start)
        a.S['style'] = other
        a._rebuild()
        second = a._outer
        self.assertIsNot(second, first)
        a.S['theme'] = 'Latte'
        a._recolor()
        a.S['services']['cursor']['mode'] = 'manual'
        a.S['style'] = start
        a._rebuild()
        self.assertIs(a._outer, first)            # raised, not built again
        self.assertEqual(a._tv.get(), 'Latte')
        self.assertIn('manual', a._cards['cursor']['chip'].cget('text'))
        worn, stack = set(), [first]
        while stack:
            w = stack.pop()
            stack.extend(w.winfo_children())
            worn.add(str(w.cget('bg')).lower() if 'bg' in w.keys() else '')
        gone = {v.lower() for v in widget.theme_colors('Dark', 'Off').values()}
        now = {v.lower() for v in a._C.values()}
        self.assertFalse(worn & (gone - now))

    def test_the_language_changes_at_once_and_is_kept(self):
        a = self.app
        self.addCleanup(widget.language.use, 'en')
        for key in ('codex', 'cursor', 'mistral'):
            a.S['services'][key]['enabled'] = False        # two columns, the tightest settings row
        a._orchestra = False
        a._relayout()
        with patch.object(widget, 'save_cfg', return_value=True) as saved:
            for code in widget.language.NAMES:
                a._langv.set(code)
                a._on_language()
                for style in widget.STYLES:
                    a.S['style'] = style
                    a._rebuild()
                    a._pop.update_idletasks()
                    self.assertLessEqual(a._outer.winfo_reqwidth(), a._W, (code, style))
        self.assertEqual(saved.call_count, len(widget.language.NAMES) - 1)      # English was on already
        self.assertEqual(a.S['lang'], 'pt')
        self.assertIn('resta', a._cards['claude']['chip'].cget('text') + widget.tr('{}% left', 5))

    def test_a_new_card_shows_before_the_unseen_work(self):
        a = self.app
        a._relayout()
        a._tidy()
        old, a._visible = a._outer, True
        self.addCleanup(setattr, a, '_visible', False)
        a._relayout()
        self.assertEqual(len(a._views), 0)                   # the other style waits
        self.assertTrue(old.winfo_exists())
        a._tidy()
        self.assertTrue(old.winfo_exists())                  # still open: nothing happens
        a._visible = False
        a._tidy()
        self.assertFalse(old.winfo_exists())
        self.assertEqual(set(a._views), {'Pixel', 'Classic'})
        self.assertEqual(len(a._pop.winfo_children()) - sum(isinstance(w, widget.tk.Toplevel) for w in a._pop.winfo_children()), 2)

    def test_what_clawus_reads_opens_once_and_closes(self):
        a = self.app
        with patch.object(widget, 'reveal'):
            a._explain()
            dlg = a._about
            a._explain()                                     # asked again: the same window
            self.assertIs(a._about, dlg)
            texts, todo = [], [dlg]
            while todo:
                w = todo.pop()
                todo.extend(w.winfo_children())
                if w.winfo_class() == 'Label':
                    texts.append(w.cget('text'))
                elif w.winfo_class() == 'Button':
                    close = w
            for pair in a.READS:
                self.assertLessEqual(set(pair), set(texts))
            close.invoke()
            self.assertFalse(dlg.winfo_exists())
            a._explain()
            self.assertIsNot(a._about, dlg)
            a._about.destroy()

    def test_only_a_first_start_explains_itself(self):
        a = self.app
        for new, wanted in ((True, 1), (None, 0), (False, 0)):
            jobs = []
            with patch.object(a, '_new_here', new, create=True), patch.object(widget.threading, 'Thread'), \
                    patch.object(a._root, 'after', lambda ms, job: jobs.append(job)):
                a._start_loops()
            self.assertEqual(jobs.count(a._explain), wanted, new)

    def test_the_language_changes_after_the_settings_of_a_card_were_open(self):
        a = self.app
        self.addCleanup(widget.language.use, 'en')
        errors = []
        self.addCleanup(setattr, a._root, 'report_callback_exception', a._root.report_callback_exception)
        a._root.report_callback_exception = lambda *e: errors.append(e[1])
        with patch.object(widget, 'save_cfg', return_value=True) as save:
            a._open_config('claude')
            a._cfg_dlg.destroy()
            a._langv.set('tr')
            a._on_language()
        save.assert_called()
        self.assertEqual((widget.language.current, errors), ('tr', []))

    def test_a_language_change_keeps_the_widgets_and_leaves_no_old_text(self):
        a = self.app
        self.addCleanup(widget.language.use, 'en')

        def texts():
            out, stack = [], [a._outer]
            while stack:
                w = stack.pop()
                if not w.winfo_manager():
                    continue                         # a row that is not shown gets its text when it is
                stack.extend(w.winfo_children())
                for opt in ('values', 'width') if isinstance(w, widget.ttk.Combobox) else ('text', 'width'):
                    try:
                        out.append((str(w), opt, str(w.cget(opt))))
                    except widget.tk.TclError:
                        pass
                if isinstance(w, widget.ttk.Combobox):
                    out.append((str(w), 'shown', w.get()))
            return out

        def look():
            seen = []
            for style in ('Classic', 'Pixel'):
                a.S['style'] = style
                a._rebuild()
                seen.append([row[1:] for row in texts()])
            return seen

        with patch.object(widget, 'save_cfg', return_value=True):
            for orchestra in (True, False):
                for off in ((), ('codex', 'cursor', 'mistral')):
                    for key in widget.SERVICES:
                        a.S['services'][key]['enabled'] = key not in off
                    a._orchestra = orchestra
                    widget.language.use('en')
                    a._relayout()
                    for code in ('tr', 'de', 'en'):
                        before = a._outer
                        a._langv.set(code)
                        a._on_language()
                        self.assertIs(a._outer, before)
                        changed, need = look(), dict(a._need)
                        a._relayout()                    # the same popup, built in that language
                        self.assertEqual(changed, look(), (code, orchestra, off))
                        self.assertEqual(need, a._need, (code, orchestra, off))

    def test_a_language_chosen_on_screen_is_used_in_both_styles(self):
        a = self.app
        was = widget.language.current
        self.addCleanup(widget.language.use, was)

        def boxes(w):
            for c in w.winfo_children():
                if isinstance(c, widget.ttk.Combobox) and 'Türkçe' in c.cget('values'):
                    yield c
                yield from boxes(c)

        def choose(name):
            box, = boxes(a._outer)
            box.current(box.cget('values').index(name))
            box.event_generate('<<ComboboxSelected>>')
            a._pop.update_idletasks()

        with patch.object(widget, 'save_cfg', return_value=True), patch.object(a, '_recompute'):
            widget.language.use('en')
            a._relayout()                        # also builds the style that is not on screen
            choose('Türkçe')
            self.assertEqual((widget.language.current, a.S['lang']), ('tr', 'tr'))
            a.S['style'] = 'Classic' if a._pixel else 'Pixel'
            a._rebuild()
            choose('Deutsch')
            self.assertEqual((widget.language.current, a.S['lang']), ('de', 'de'))
            choose('English')
            self.assertEqual(widget.language.current, 'en')

    def test_the_icon_colour_flows_without_steps(self):
        a = self.app
        at = lambda pct: widget._rgb(widget.blend_status(pct, a.dc))
        for pct, status in ((0, 'best'), (70, 'good'), (90, 'avoid'), (100, 'avoid'), (130, 'avoid')):
            self.assertEqual(at(pct), widget._rgb(a.dc(status)))
        for theme in widget.THEMES:
            a.S['theme'] = theme
            a._mk_colors()
            for low in range(90):
                self.assertLess(max(abs(x - y) for x, y in zip(at(low), at(low + 1))), 16)
        self.assertEqual(len({at(p) for p in range(0, 91, 10)}), 10)

    def test_a_card_has_the_colour_of_the_tray_icon(self):
        a = self.app
        now = datetime.now()
        a.S['icon'] = 'codex'
        for pct in (0, 30, 61, 70, 85, 97):
            a._remote = {'codex': {'week': dict(pct=pct)}}
            a._usage = {'codex': {'week': dict(pct=pct, reset_l=now + timedelta(days=2), stale=False)}}
            a._meta = {}
            a._refresh_cards()
            card = a._cards['codex']
            look = widget.blend_status(pct, a.dc)
            self.assertEqual(a._icon_color(), look)
            self.assertEqual((card['dot'].cget('bg'), card['rows']['week']['pct'].cget('fg'), card['rows']['week']['bar'].look[1]),
                             (look,) * 3, pct)

    def test_the_mixed_colours_can_be_read_on_a_card(self):
        for theme in widget.THEMES:
            for cf in widget.FILTERS:
                C = widget.theme_colors(theme, cf)
                for pct in range(0, 91, 5):
                    self.assertGreaterEqual(widget.contrast(widget.blend_status(pct, C.__getitem__), C['card']), 4.5, (theme, cf, pct))

    def test_the_icon_colour_follows_the_chosen_service(self):
        a = self.app
        a._office = None
        for key in widget.SERVICES:
            a.S['services'][key]['enabled'] = key in ('claude', 'antigravity')
        reading = lambda pct, **more: dict(pct=pct, **more)
        a._usage = {'claude': {'h5': reading(38), 'week': reading(70)}, 'antigravity': {'week': reading(95)}}
        a.S['icon'] = 'all'
        self.assertEqual(a._icon_color(), a.dc('avoid').lower())
        with patch.object(widget, 'save_cfg', return_value=True) as saved:
            a._on_icon('claude')
        saved.assert_called_once()
        self.assertEqual(a._icon_color(), a.dc('good').lower())                      # Claude's 70, not Google's 95
        self.assertIn('| Claude', a._ttitle().replace('  ', ' '))            # the tooltip names it first
        a.S['show'] = 'left'
        self.assertEqual(a._icon_color(), a.dc('good').lower())
        self.assertEqual(a._tray_image().getpixel((32, 32))[:3], widget._rgb(a.dc('good')))
        a._usage['claude'] = {'h5': reading(95, stale=True), 'week': reading(None, na=True)}
        self.assertEqual(a._icon_color(), widget.NO_READING)                 # never an old reading
        self.assertEqual(len(list(a._icon_choices())), 3)                    # all, Claude, Antigravity
        a.S['services']['claude']['enabled'] = False
        self.assertEqual(a._icon_color(), a.dc('avoid').lower())                     # removed: back to all
        self.assertEqual(len(list(a._icon_choices())), 2)

    def test_the_icon_can_follow_an_api(self):
        a = self.app
        a._office = None
        for cfg in a.S['services'].values():
            cfg['enabled'] = False
        day = {'cost': 45.0, 'tokens': [1, 2, 3], 'models': {}}
        rows = {'openrouter': dict(days={datetime.now(timezone.utc).date().isoformat(): day}, at=time.time(), budget=50),
                'deepseek': dict(days={}, at=time.time(), balance=9.5)}
        a._api().data = rows
        a.S.update(use='both', icon='all')
        self.assertEqual(len(list(a._icon_choices())), 3)
        self.assertEqual(a._icon_color(), widget.blend_status(90, a.dc))
        a.S['icon'] = 'api:deepseek'
        self.assertEqual(a._icon_color(), widget.blend_status(0, a.dc))
        self.assertIn('| DeepSeek API $9.50', a._ttitle().replace('  ', ' '))
        self.assertIn('OpenRouter API 90%', a._ttitle())
        rows['deepseek']['balance'] = .5
        self.assertEqual(a._icon_color(), widget.blend_status(100, a.dc))
        a.S['use'] = 'plans'                                                # their cards are hidden: back to all
        self.assertEqual((a._icon_service(), a._icon_color()), (None, widget.NO_READING))
        self.assertNotIn('API', a._ttitle())

    def test_a_month_in_the_first_row_shows_its_date(self):
        a = self.app
        a._remote = {'cursor': {'h5': dict(pct=22, period='month', label='Auto')}}
        when = datetime(2027, 1, 6, 11, 38)
        a._usage = {'cursor': {'h5': dict(pct=22, reset_l=when, stale=False)}}
        with patch.object(widget, 'now_local', return_value=datetime(2026, 12, 25), create=True):
            a._refresh_cards()
        self.assertIn('06 Jan', a._cards['cursor']['rows']['h5']['info'].cget('text'))

    def test_dollars_that_measure_something_else_are_not_beside_the_percentage(self):
        a = self.app
        row = a._cards['cursor']['rows']['month']
        a._remote = {'cursor': {'month': dict(pct=20, period='month', label='Total')}}
        when = widget.lnow(a.S['tz_off']) + timedelta(days=6)
        for pct, pool, beside in ((20.17, (19.97, 20.0), False), (99.85, (19.97, 20.0), True), (100, (25.0, 20.0), True)):
            for show in ('used', 'left'):
                a.S['show'] = show
                a._usage = {'cursor': {'month': dict(pct=pct, reset_l=when, stale=False, pool=pool)}}
                a._refresh_cards()
                self.assertEqual('USD' in row['info'].cget('text'), beside)
                self.assertEqual('USD 19.97/20 used' in row['bar'].note, not beside)
        self.assertIn('·', row['info'].cget('text'))                         # the reset is still there

    def test_a_switched_off_service_loses_its_card_and_comes_back(self):
        a = self.app
        before = copy.deepcopy(a.S['services'])
        try:
            for on, cards, cols in ((False, 4, 2), (True, 5, 3)):
                with patch.object(widget, 'save_cfg', return_value=True), \
                        patch.object(a, '_sync_settings'), patch.object(a, '_rescan'):
                    a._open_config('cursor')
                    a._cfg_vars['en'].set(on)
                    a._save_config()
                self.assertEqual((len(a._cards), a._cols), (cards, cols))
                self.assertEqual('cursor' in a._cards, on)
                self.assertEqual(a._W, widget.popup_width(cols))
                self.assertEqual(set(a._views), set(widget.STYLES))       # both styles know the new layout
        finally:
            a.S['services'] = before

    def test_a_window_the_plan_does_not_have_gets_no_row(self):
        a = self.app
        a.S['services']['codex']['plan'] = 'Pro'
        shown = lambda: [w for w, r in a._cards['codex']['rows'].items() if r['slot'].winfo_manager()]
        a._recompute()
        self.assertEqual(shown(), ['week'])
        a._remote = {'codex': {'h5': {'pct': 5.0, 'reset': None}, 'week': {'pct': 9.0, 'reset': None}}}
        a._recompute()                              # a live reading always counts
        self.assertEqual(shown(), ['h5', 'week'])
        a.S['services']['codex']['plan'] = 'Plus'
        a._remote = {'codex': {'h5': {'na': True, 'note': 'not reported'}, 'week': {'pct': 9.0, 'reset': None}}}
        a._recompute()
        self.assertEqual(shown(), ['week'])
        a._open_config('codex')
        try:
            self.assertNotIn('limits', a._cfg_vars)
        finally:
            a._cfg_dlg.destroy()

    def test_refresh_marks_each_card_until_it_answers(self):
        a = self.app
        chip = lambda k: a._cards[k]['chip'].cget('text')
        with patch.object(a, '_rescan'), patch.object(widget.collectors, 'forget'):
            a._check_again()
        self.assertIn('checking', chip('mistral'))
        a._waiting = {'claude'}
        a._sync_cards()
        self.assertNotIn('checking', chip('mistral'))
        self.assertIn('checking', chip('claude'))

    def test_the_closed_popup_waits_drawn_and_unseen(self):
        a = self.app
        a._visible = False
        a._park()
        a._pop.update()
        self.assertTrue(a._pop.winfo_ismapped())
        self.assertEqual(a._pop.attributes('-alpha'), 0)
        self.assertLess(a._pop.winfo_y() + a._H, -1000)
        try:
            with patch.object(a, '_rescan'):
                a._show()
            a._pop.update()
            self.assertEqual(a._pop.attributes('-alpha'), 1)
            self.assertGreater(a._pop.winfo_y(), -1)
            a._park()                               # an open popup stays where it is
            self.assertEqual(a._pop.attributes('-alpha'), 1)
        finally:
            a._visible = False
            a._pop.withdraw()

    def test_a_second_account_comes_and_goes(self):
        a = self.app
        a._sync_settings = lambda key=None: None
        self.addCleanup(widget.SERVICES.pop, 'claude-2', None)
        self.addCleanup(collectors.drop_account, 'claude-2')
        with patch.object(collectors, 'HOME', self.path.parent), patch('tkinter.messagebox.showwarning') as warned, \
                patch.object(a, '_rescan'), patch.object(a, '_draw_icon'):
            a._open_config(a._new_account('claude'), adding=True)
            a._cfg_drafts['claude-2']['folder'] = str(self.path.parent / '.claude')      # that of the first account
            a._save_config()
            self.assertEqual((warned.call_count, 'claude-2' in widget.SERVICES), (1, False))
            a._cfg_drafts['claude-2']['folder'] = str(self.path.parent / '.claude-2')
            a._save_config()
            self.assertEqual(list(widget.SERVICES)[:2], ['claude', 'claude-2'])
            self.assertEqual((widget.SERVICES['claude-2']['name'], a._new_account('claude')), ('Claude 2', 'claude-3'))
            self.assertEqual(collectors.ACCOUNTS, {'claude-2': str(self.path.parent / '.claude-2')})
            a._open_config('claude-2')
            for name, taken in (('chatgpt / codex', 1), ('', 1), ('x' * 21, 1), ('claude 2', 0), ('  My  work ', 0)):
                warned.reset_mock()
                if not a._cfg_dlg.winfo_exists():
                    a._open_config('claude-2')
                a._cfg_vars['name'].set(name)
                a._rebuild_config_body()                 # another mode or folder keeps what was typed
                a._save_config()
                self.assertEqual(warned.call_count, taken, name)
            self.assertEqual((widget.SERVICES['claude-2']['name'], a.S['services']['claude-2']['name']), ('My work',) * 2)
            self.assertEqual(widget.SERVICES['claude']['name'], 'Claude')
            a._open_config('claude')
            self.assertNotIn('name', a._cfg_vars)        # the services themselves keep theirs
            a._cfg_dlg.destroy()
            a.S['icon'] = 'claude-2'
            a._open_config('claude-2')
            a._remove_own('claude-2')
        self.assertNotIn('claude-2', a.S['services'])
        self.assertEqual((collectors.ACCOUNTS, a.S['icon']), ({}, 'all'))

    def test_a_service_read_with_a_key(self):
        a, keys = self.app, {}
        with patch.object(widget.api_usage, 'keep_account_key', lambda name, key: keys.update({name: key or None})), \
                patch.object(collectors, '_own_key', keys.get), patch.object(a, '_rescan'), \
                patch.object(widget, 'save_cfg', return_value=True):
            a._open_config('glm', adding=True)
            self.assertEqual(a._cfg_vars['mode'].get(), 'auto')
            a._cfg_vars['key'].set('made-up-key-of-the-test')
            a._save_config()
            self.assertEqual(keys, {'glm': 'made-up-key-of-the-test'})
            self.assertTrue(a.S['services']['glm']['enabled'])
            self.assertNotIn('typed', a.S['services']['glm'])
            self.read({'glm_remote': {'h5': {'pct': 12, 'reset': None}, 'na': ['week', 'month']}})
            self.assertEqual([w for w, _ in a._windows('glm')], ['h5'])
            a._open_config('glm')
            a._delete_key('glm')
            self.assertEqual(keys, {'glm': None})
            self.assertTrue(a.S['services']['glm']['enabled'])
            self.read({'glm_remote': None, 'logins': {'glm': 'login'}})
            self.assertTrue(a._cards['glm']['ask'][0].winfo_manager())
            with patch.object(a, '_open_config') as opened:
                a._cards['glm']['ask'][0].winfo_children()[0].winfo_children()[0].winfo_children()[0].invoke()
            opened.assert_called_once_with('glm')

    def test_more_accounts_of_cursor_mistral_and_copilot(self):
        a = self.app
        a._sync_settings = lambda key=None: None
        kept, login = {}, widget.cursor_login
        def keep(name, key):
            kept.pop(name, None)
            kept.update({name: key} if key else {})
        for key in ('cursor-2', 'mistral-2', 'copilot-2'):
            self.addCleanup(widget.SERVICES.pop, key, None)
            self.addCleanup(collectors.drop_account, key)
        with patch.object(widget.api_usage, 'keep_account_key', keep), patch.object(widget.api_usage, 'account_key', kept.get), \
                patch.object(login, 'sign_out', return_value=True) as sign_out, patch.object(login, 'start') as start, \
                patch('tkinter.messagebox.showwarning') as warned, patch.object(a, '_rescan'), patch.object(a, '_draw_icon'):
            kept['mistral-2'] = 'left from before'
            for service in ('cursor', 'mistral', 'copilot'):
                a._open_config(a._new_account(service), adding=True)
                a._save_config()
            warned.assert_not_called()
            sign_out.assert_called_once_with('cursor-2')
            self.assertEqual(kept, {})
            self.assertEqual([collectors.ACCOUNTS[k] for k in ('cursor-2', 'mistral-2')], ['', ''])
            self.assertTrue(collectors.ACCOUNTS['copilot-2'].endswith('.copilot-2'))
            out = {'signed_out': True}
            self.read({'cursor-2_remote': out, 'mistral-2_remote': None, 'copilot-2_remote': out,
                       'logins': {'mistral-2': 'login', 'copilot-2': 'login'}})
            for key in ('cursor-2', 'mistral-2', 'copilot-2'):
                self.assertTrue(a._cards[key]['ask'][0].winfo_manager(), key)
            press = lambda key: a._cards[key]['ask'][0].winfo_children()[0].winfo_children()[0].winfo_children()[0].invoke()
            press('cursor-2')
            self.assertEqual(start.call_args.args[1], 'cursor-2')
            press('mistral-2')                           # it asks for the key, and never starts Vibe
            a._cfg_vars['key'].set('too short')
            a._save_config()
            self.assertEqual((warned.call_count, kept), (1, {}))
            a._cfg_vars['key'].set(' made-up-mistral-key-0002 ')
            a._rebuild_config_body()
            a._save_config()
            self.assertEqual(kept, {'mistral-2': 'made-up-mistral-key-0002'})
            self.assertNotIn('made-up-mistral', json.dumps(a.S, default=str))
            for key in ('cursor-2', 'mistral-2', 'copilot-2'):
                a._open_config(key)
                a._remove_own(key)
            self.assertEqual((kept, sign_out.call_count, collectors.ACCOUNTS), ({}, 2, {}))

    def test_add_menu_brings_a_hidden_service_back(self):
        a = self.app
        for i, key in enumerate(widget.SERVICES):
            a.S['services'][key]['enabled'] = i != 2
        a._relayout()
        key = a._hidden()[0]
        self.assertNotIn(key, a._cards)
        button = widget.tk.Button(a._outer)
        def rows():
            a._add_menu(button)
            return [tuple(p.cget('text') for p in r.winfo_children()) for r in a._add_list.winfo_children()]
        name = widget.SERVICES[key]['name']
        for found, note in (({}, 'Sign in'), ({key: 'program'}, 'Sign in'), ({key: 'login'}, 'found')):       # Cursor
            a._add_closed = 0
            with patch.object(widget.collectors, 'installed', return_value=found):
                self.assertEqual(rows(), [(name, note), ('Claude: another account', ''),
                                      ('ChatGPT: another account', ''), ('Mistral: another account', ''),
                                      ('Copilot: another account', ''), ('OpenCode: another account', ''),
                                      ('Hermes: another account', ''), ('Grok: another account', ''),
                                      ('GLM: another account', ''), ('Kimi Code: another account', ''),
                                      ('MiniMax: another account', ''), ('API', 'Connect')])
            a._close_add()
        with patch.object(a, '_hidden', return_value=['antigravity']), \
                patch.object(widget.collectors, 'installed', return_value={'antigravity': 'program'}):
            a._add_closed = 0
            self.assertEqual(rows()[0], ('Antigravity', 'needs agy'))
            a._close_add()
        for found, note in (({}, 'by hand'), ({'codex': 'program'}, 'Sign in')):
            with patch.object(a, '_hidden', return_value=['codex']), \
                    patch.object(widget.collectors, 'installed', return_value=found):
                a._add_closed = 0
                self.assertEqual(rows()[0], (widget.SERVICES['codex']['name'], note))
                a._close_add()
        a._add_closed = 0
        a._add_menu(button)
        a._add_menu(button)                                  # a second click closes it
        self.assertIsNone(a._add_list)
        with patch.object(widget, 'save_cfg', return_value=False), patch('tkinter.messagebox.showerror'):
            a._add_service(key)
        self.assertEqual(a._hidden(), [key])                 # not saved: nothing changes
        with patch.object(widget, 'save_cfg', return_value=True), patch.object(a, '_rescan') as scan:
            a._add_service(key)
        self.assertEqual(a._hidden(), [])
        self.assertIn('checking', a._cards[key]['chip'].cget('text'))
        scan.assert_called_once_with(force=True)

    def test_the_add_list_leads_to_the_api_page(self):
        a = self.app
        with patch.object(a, '_show'), patch.object(widget.api_usage.Store, 'refresh'):
            a._open_api()
            self.assertIsNotNone(a._tokens.api)
            a._tokens.leave()                                # back to where it was opened: the cards
            self.assertIsNone(a._tokens)
            a._open_tokens()
            self.assertIsNone(a._tokens.api)
            a._open_api()                                    # the chart is open already
            self.assertIsNotNone(a._tokens.api)
            a._tokens.leave()
            self.assertIsNone(a._tokens.api)
            a._close_tokens()

    def test_a_key_is_deleted_with_the_second_click(self):
        a, usage = self.app, widget.api_usage
        kept = {'openai'}
        with patch.object(a, '_show'), patch.object(usage.Store, 'refresh'), \
                patch.object(usage.Store, 'kept', lambda _s, name: name in kept), patch.object(usage.Store, '_drop', kept.discard):
            a._api().data['openai'] = {'days': {}, 'at': 1}
            a._open_api()
            page = a._tokens.api
            page.provider.set('openai')
            self.assertEqual((page.list.get(), page.end.cget('text')), ('OpenAI ✓', 'Delete key'))
            page.end.invoke()
            self.assertEqual((page.end.cget('text'), kept), ('Delete it?', {'openai'}))
            page.provider.set('claude')                      # the question is not kept for another one
            page.provider.set('openai')
            self.assertEqual(page.end.cget('text'), 'Delete key')
            page.end.invoke()
            page.end.invoke()
            self.assertEqual((kept, a._api().data, page.list.get()), (set(), {}, 'OpenAI'))
            self.assertIn('OpenAI', page.state.cget('text'))
            self.assertEqual(page.lost.master.winfo_manager(), '')
            kept.add('openai')                               # its readings are lost, the key is not
            page._fill()
            self.assertEqual(page.lost.master.winfo_manager(), 'pack')
            page.lost.invoke()
            page.lost.invoke()
            self.assertEqual(kept, set())
            a._close_tokens()

    @staticmethod
    def _cost(cost=30.0, **more):
        today = datetime.now(timezone.utc).date().isoformat()
        return {'days': {today: {'cost': cost, 'tokens': [1, 2, 3], 'models': {}}}, 'at': time.time(), **more}

    def test_a_connected_api_has_a_card_beside_the_subscriptions(self):
        a, usage = self.app, widget.api_usage
        self.assertEqual(a._api_cards, {})                   # nothing changes for who connects none
        with patch.object(usage.Store, 'refresh'), patch.object(a, '_show'), patch.object(widget, 'save_cfg'):
            a._open_api()
            a._api().data.update(claude=self._cost(budget=40), deepseek={
                'days': {}, 'daily': False, 'balance': 9.5, 'at': time.time(), 'currency': 'USD'})
            self.assertTrue(a._tokens.leave())               # Back leads to the cards, with the new ones on them
            self.assertIsNone(a._tokens)
            self.assertEqual(set(a._api_cards), {'claude', 'deepseek'})
            self.assertEqual(len(a._cards), len(a._shown()))
            card = a._api_cards['claude']
            self.assertEqual([card[k].cget('text') for k in ('what', 'total', 'today', 'pct')],
                             ['This month', '$30.00', 'Today: $30.00', '75%'])
            self.assertEqual(a._api_cards['deepseek']['total'].cget('text'), '$9.50')
            self.assertEqual(a._api_cards['deepseek']['bar'].winfo_manager(), '')
            a.S['show'] = 'left'
            a._refresh()
            self.assertEqual(card['pct'].cget('text'), '25%')
            self.assertTrue(a._api_cards['deepseek']['total'].bind('<ButtonRelease-1>'))
            a._open_api('deepseek')
            page = a._tokens.api
            self.assertEqual(page.provider.get(), 'deepseek')
            self.assertEqual((page.warn.winfo_manager(), page.plan.winfo_manager(), page.floor.get()), ('pack', '', '5'))
            for typed, kept, shown in (('x', None, 'x'), ('0', 0, '0'), ('12,5', 12.5, '12.50'), ('', None, '5')):
                page.floor.set(typed)
                page._save_floor()
                self.assertEqual((a._api().data['deepseek'].get('floor'), page.floor.get()), (kept, shown))
            a._api().data.pop('claude')
            a._close_tokens()
            self.assertEqual(set(a._api_cards), {'deepseek'})
            a.S['style'] = 'Classic'
            a._rebuild()
            self.assertEqual(set(a._api_cards), {'deepseek'})

    def test_the_api_page_of_an_organization(self):
        a, usage = self.app, widget.api_usage
        today = datetime.now(timezone.utc).date()
        old = (today.replace(day=1) - timedelta(days=1)).isoformat()
        day = lambda cost: {'cost': cost, 'tokens': [1, 2, 3], 'models': {'m': [cost, 6]}, 'by': {'person': {'u1': cost}, 'key': {'k1': cost}}}
        row = {'days': {today.isoformat(): day(30.0), old: day(12.0)}, 'names': {'u1': 'Ada'}, 'at': time.time(), 'limit': None}
        with patch.object(a, '_show'), patch.object(widget, 'save_cfg'), patch.object(usage.Store, 'refresh'), \
                patch.object(usage.Store, 'older') as older, patch.object(usage.Store, '_save'), patch.object(usage.Store, 'kept', return_value=False):
            a._api().data['openai'] = row
            a._open_api('openai')
            page = a._tokens.api
            self.assertEqual(page.views, ['models', 'key', 'person'])
            page.view_by.set('person')
            self.assertIn('Ada', str([x.cget('text') for x in self._labels(page.models)]))
            page.month.set(old[:7])
            self.assertEqual((page.sums['cost'].cget('text'), page.heads['today'].cget('text')), ('$12.00', 'Per day'))
            self.assertEqual((page.view_by.get(), len(page.days), page.days[-1].isoformat()), ('person', int(old[8:]), old))
            page._watch()
            older.assert_called_with('openai', old[:7])
            self.assertEqual(page.naming.winfo_manager(), '')
            page.more.invoke()                               # another organization
            self.assertEqual((page.provider.get(), page.list.get(), page.month.get(), page.view_by.get()), ('openai-2', 'OpenAI 2', '', 'models'))
            self.assertEqual((page.called.winfo_manager(), page.report.winfo_manager()), ('pack', ''))
            a._api().data['openai-2'] = {**row, 'label': 'work'}
            page._fill()
            self.assertEqual((page.list.get(), page.naming.winfo_manager()), ('OpenAI (work) ✓', 'pack'))
            page.label_now.set('shop')
            page._save_label()
            self.assertEqual(page.list.get(), 'OpenAI (shop) ✓')
            a._close_tokens()
            self.assertEqual([c['title'].cget('text') for c in a._api_cards.values()], ['OpenAI API', 'OpenAI API (shop)'])

    @staticmethod
    def _labels(w):
        return [x for c in w.winfo_children() for x in ([c] if c.winfo_class() == 'Label' else WidgetLayout._labels(c))]

    def test_the_card_of_an_api_that_fails_says_so_and_keeps_its_numbers(self):
        a = self.app
        a._api().data['openai'] = self._cost()
        a._api().failed['openai'] = 'offline'
        a._relayout()
        card = a._api_cards['openai']
        self.assertEqual((card['total'].cget('text'), card['state'].cget('text')),
                         ('$30.00', 'No connection. Try again later.'))

    def test_apis_are_renewed_while_the_popup_is_closed(self):
        a = self.app
        store = a._api()
        store.data['openai'] = self._cost(1.0)
        a._relayout()
        with patch.object(store, 'refresh') as ask, patch.object(a._root, 'after') as later:
            store.busy['openai'] = 1
            a._tick()
            ask.assert_called_once_with(False)
            self.assertIn(a._api_follow, [c.args[1] for c in later.call_args_list])
            store.busy.clear()
            store.data['openai'] = self._cost(2.0)
            store.version += 1
            a._api_job = None
            a._api_follow()
        self.assertEqual(a._api_cards['openai']['total'].cget('text'), '$2.00')

    def test_the_dot_of_an_api_has_the_colour_of_the_tray_icon(self):
        a, usage = self.app, widget.api_usage
        row = {'days': {}, 'daily': False, 'balance': 6.0, 'floor': 5, 'at': time.time()}
        with patch.object(usage.Store, 'refresh'):
            a._api().data['deepseek'] = row
            a.S['icon'] = 'api:deepseek'
            a._relayout()
            for held, status in ((6.0, 'best'), (3.0, 'avoid')):
                row['balance'] = held
                a._refresh_apis()
                card = a._api_cards['deepseek']
                self.assertEqual(card['dot'].cget('bg').lower(), a._icon_color().lower())
                self.assertEqual(card['dot'].cget('bg').lower(), a.dc(status).lower())
            self.assertEqual(card['what'].cget('text'), 'Low balance')

    def test_the_first_warning_of_a_new_month_is_given(self):
        a, usage = self.app, widget.api_usage
        today = datetime.now(timezone.utc).date()
        old = (today.replace(day=1) - timedelta(days=1)).isoformat()
        day = lambda cost: {'cost': cost, 'tokens': [0, 0, 0], 'models': {}}
        row = a._api().data['together'] = {'days': {old: day(48.0)}, 'budget': 50, 'at': time.time(), 'until': 1.0}
        told = {'api:together': {'used 50': 95}}                         # last month's warning
        self.assertEqual(a._api_news(told, False, False), [])
        self.assertEqual(told, {'api:together': {'used 50': 0}})
        row['days'][today.isoformat()] = day(49.0)
        self.assertEqual(len(a._api_news(told, False, False)), 1)
        self.assertEqual(a._api_news(told, False, False), [])

    def test_the_api_page_of_a_month_without_costs_yet(self):
        a, usage = self.app, widget.api_usage
        today = datetime.now(timezone.utc).date()
        old = (today.replace(day=1) - timedelta(days=1)).isoformat()
        row = {'days': {old: {'cost': 9.0, 'tokens': [1, 2, 3], 'models': {}}}, 'budget': 50, 'at': time.time(), 'until': 1.0}
        with patch.object(a, '_show'), patch.object(widget, 'save_cfg'), patch.object(usage.Store, 'refresh'), \
                patch.object(usage.Store, 'kept', return_value=False):
            a._api().data['together'] = row
            a._open_api('together')
            page = a._tokens.api
            self.assertEqual([page.sums[k].cget('text') for k in ('cost', 'today', 'input')], ['–'] * 3)
            self.assertEqual(page.plan.winfo_manager(), 'pack')          # the budget can be changed all the same
            page._day = today
            page.draw()
            self.assertIn(': –, ', page.note.cget('text'))
            page._name_models([('Ada', 2.0, 0), (None, 3.0, 0)], 'USD', 'person')
            self.assertEqual([cell[1].cget('text') for cell in page.cells[:2]], ['Ada', 'Not broken down'])

    def test_the_services_that_are_off_are_not_counted(self):
        a = self.app
        for key, cfg in a.S['services'].items():
            cfg['enabled'] = key != 'claude'
        a._token_store, a._charts = None, {}
        a._chart()
        self.assertEqual(a._token_store.off(), ['claude'])

    def test_a_model_that_only_read_from_the_cache(self):
        a, today = self.app, date.today().isoformat()
        store = a._token_store = widget.token_usage.Store(self.path)
        store.start = a._show = lambda: None
        store.days[today] = {'codex': (0, 800, 0)}
        store.models[today] = {'codex': {'gpt-6.2-sol': 0}}
        store.costs[today] = {'codex': {'gpt-6.2-sol': 1.5}}
        a._charts, a._token_view = {}, ('codex', '7')
        a._open_tokens()
        cells = [[t.cget('text') for t in cell[1:]] for cell in a._tokens.cells if cell[0].winfo_manager()]
        self.assertEqual(cells, [['gpt-6.2-sol', '0', '– · ≈ $1.50']])

    def test_the_choice_of_cards(self):
        a = self.app
        services = a.S['services']
        services['cursor']['enabled'] = False
        on = lambda: [k for k, c in a.S['services'].items() if c['enabled']]
        before = on()
        with patch.object(widget, 'save_cfg', return_value=True), patch.object(a, '_rescan'), patch.object(a, '_show'), \
                patch.object(widget.api_usage.Store, 'refresh'):
            a._on_use('api')
            self.assertEqual((on(), a._cards, a._api_shown(), a._pcts('claude')), ([], {}, [''], []))
            a._on_use('both')
            self.assertEqual((on(), list(a._cards), a._api_shown()), (before, before, ['']))
            a._on_use('plans')
            self.assertEqual((on(), a._api_shown()), (before, []))
            a._open_api()                                    # an API that is connected is shown all the same
            a._api().data['openai'] = self._cost()
            a._close_tokens()
            self.assertEqual((a.S['use'], set(a._api_cards)), ('both', {'openai'}))
            a._on_use('plans')
            self.assertEqual((a.S['use'], a._api_cards), ('plans', {}))
            a._on_use('api')
            a._add_service('cursor')                         # and so is a service that is added
            self.assertEqual((a.S['use'], on(), set(a._api_cards)), ('both', ['cursor'], {'openai'}))
        with patch.object(widget, 'save_cfg', return_value=False), patch('tkinter.messagebox.showerror') as told:
            a._on_use('api')
        told.assert_called_once()
        self.assertEqual((a.S['use'], on()), ('both', ['cursor']))

    def test_the_first_start_asks_what_to_show(self):
        a = self.app

        def buttons(w):
            return [x for c in w.winfo_children() for x in ([c] if c.winfo_class() == 'Button' else buttons(c))]
        with patch.object(widget, 'reveal'), patch.object(a, '_on_use') as chosen:
            for new, use, wanted in ((True, '', ['Subscriptions', 'API', 'Both']), (False, '', ['Close']), (True, 'api', ['Close'])):
                a._new_here, a.S['use'] = new, use
                a._explain()
                found = buttons(a._about)
                self.assertEqual([b.cget('text') for b in found], wanted)
                found[-1].invoke()
                self.assertFalse(a._about.winfo_exists())
            chosen.assert_called_once_with('both')

    def test_the_choice_of_cards_is_kept_but_not_on_another_computer(self):
        self.addCleanup(lambda: [widget.SERVICES.pop(k) for k in list(widget.SERVICES) if widget.is_own(k)])
        with tempfile.TemporaryDirectory() as td, patch.object(widget, 'HERE', Path(td)), \
                patch.object(widget.collectors, 'installed', return_value={}):
            s = widget.load_cfg()
            self.assertEqual((s['use'], s['parked']), ('', []))
            s['services']['own-1'] = dict(widget._default_service_cfg('own-1'), name='Mine', enabled=False)
            s.update(use='api', parked=['claude', 'own-1'])
            widget.save_cfg(s)
            again = widget.load_cfg()
            self.assertEqual((again['use'], again['parked']), ('api', ['claude', 'own-1']))
            with patch.object(widget, 'this_computer', return_value='elsewhere'):
                moved = widget.load_cfg()
            self.assertEqual((moved['use'], moved['parked'], moved['services']['own-1']['enabled']), ('', [], True))
            s.update(use='nonsense', parked=5)
            widget.save_cfg(s)
            broken = widget.load_cfg()
            self.assertEqual((broken['use'], broken['parked']), ('', []))

    def test_the_settings_open_under_their_button_and_close_again(self):
        a = self.app
        click = lambda w: a._clicked_popup(Mock(widget=w))
        for style in widget.STYLES:
            a.S['style'] = style
            a._rebuild()
            self.assertEqual(a._panel.winfo_manager(), '')
            a._settings_btn.invoke()
            self.assertEqual(a._panel.winfo_manager(), 'place')
            a._pop.update_idletasks()
            lists = [w for w in a._panel.winfo_children() if isinstance(w, widget.ttk.Combobox)]
            self.assertEqual((len(lists), len({w.winfo_reqwidth() for w in lists})), (3, 1))
            self.assertEqual(a._add_btn.master.winfo_reqwidth(), a._refresh_btn.master.winfo_reqwidth())
            for w in (a._panel, lists[0], a._refresh_btn, a._settings_btn):      # the button closes by its command
                click(w)
                self.assertTrue(a._settings_open)
            click(a._grid)
            self.assertEqual((a._settings_open, a._panel.winfo_manager()), (False, ''))
            a._settings_btn.invoke()
            a._settings_btn.invoke()
            self.assertEqual((a._settings_open, a._panel.winfo_manager()), (False, ''))
        with patch.object(widget, 'save_cfg'):
            a._settings_btn.invoke()                     # another style keeps the settings open, in its own look
            old = a._panel
            a._sv.set(next(s for s in widget.STYLES if s != a.S['style']))
            a._on_style()
            self.assertIsNot(a._panel, old)
            self.assertEqual(a._panel.winfo_manager(), 'place')
        a._relayout()
        self.assertEqual((a._settings_open, a._panel.winfo_manager()), (False, ''))

    def test_every_box_has_the_same_height(self):
        a = self.app

        def boxes(top):
            kinds = (widget.ttk.Combobox, widget.tk.Entry, widget.tk.Button)
            stack, found = [top], []
            while stack:
                w = stack.pop()
                stack.extend(w.winfo_children())
                if w is a._cards['cursor']['out']:                           # words without a frame, like '...'
                    more = next(b for b in w.master.winfo_children() if b.winfo_class() == 'Button' and b.cget('text') == '...')
                    self.assertLessEqual(w.winfo_reqheight(), more.winfo_reqheight())    # the card's head does not grow
                    continue
                if isinstance(w, kinds) and w.cget('text' if isinstance(w, widget.tk.Button) else 'width') not in ('...', '\ue8bb'):
                    outer = w if isinstance(w, widget.ttk.Combobox) else w.master
                    found.append((outer.winfo_reqheight(), str(w)))
            return found
        for style in widget.STYLES:
            a.S['style'] = style
            a._rebuild()
            for scale in (1, 1.25, 1.5, 1.75, 2, 3):
                a._set_scale(scale)
                with patch.object(a, '_show'), patch.object(widget.api_usage.Store, 'refresh'), patch.object(widget, 'reveal'), \
                        patch.object(a, '_best_scale', return_value=scale):
                    with patch.object(a, '_ask_rates'):
                        a._open_fees()
                    a._fee_vars['claude']['since'].set('01.2026')           # Save and Cancel are there
                    found = boxes(a._fees)
                    a._undo_fees()
                    a._open_api()
                    a._open_config('claude', adding=True)
                    a._explain()
                    found += boxes(a._outer) + boxes(a._cfg_dlg) + boxes(a._about)
                    a._cfg_dlg.destroy()
                    a._about.destroy()
                    a._close_tokens()
                self.assertGreater(len(found), 20)
                self.assertEqual([f for f in found if f[0] != widget.screens.px(widget.screens.BOX, scale)], [], (style, scale))

    def test_the_page_with_the_prices_of_the_subscriptions(self):
        a = self.app
        cfg = a.S['services']
        cfg['codex'].update(plan='Pro', mode='auto', tier='Pro 100')
        self.assertEqual(a._fee_plan('codex'), 'Pro 100')
        cfg['codex'].update(mode='manual')                                  # chosen by hand: either of the two
        self.assertEqual(a._fee_plan('codex'), 'Pro')
        cfg['codex'].update(mode='auto', tier=None)
        a.S['region'] = 'US'
        cfg['claude'].update(plan='Max 5x')
        cfg['codex'].update(plan='Pro')
        rates = {'EUR': 1.0, 'USD': 1.25, 'PLN': 5.0, 'GBP': .8, 'TRY': 50.0, 'BRL': 6.0}
        with patch.object(a, '_show'), patch.object(a, '_ask_rates') as asked:
            a._toggle_settings()
            a._close_settings()
            asked.assert_not_called()                                       # not before the page is opened
            a._open_fees()
            asked.assert_called_once()
            v, out = a._fee_vars, a._fee_out
            self.assertEqual(out[0].cget('text'), '$120.00')                # Claude 100, Cursor 20, Codex not known
            self.assertFalse(a._fee_btns.winfo_manager())                   # nothing to save yet
            self.assertEqual(list(v), [k for k in widget.SERVICES if cfg[k]['enabled']])
            self.assertEqual([v[k]['price'].get() for k in ('claude', 'codex', 'mistral')], ['100', '', '0'])
            self.assertIn('Without a price: 1.', a._fee_note.cget('text'))
            v['codex']['price'].set('400,50')                               # the user's own price stays in any region
            v['codex']['unit'].set('PLN')
            a._fee_region.set('DE')
            self.assertEqual((v['claude']['price'].get(), v['claude']['unit'].get()), ('107.10', 'EUR'))
            self.assertEqual((v['codex']['price'].get(), v['codex']['unit'].get()), ('400,50', 'PLN'))
            self.assertIn(' + ', out[0].cget('text'))                       # no rates yet: one sum per currency
            a._rates = rates
            a._add_fees()
            self.assertEqual(out[0].cget('text'), '≈ €206.24')              # 107.10 + 400.50/5 + 23.80/1.25
            this = datetime.now()
            v['claude']['since'].set(f'{this.month}.{this.year}')
            self.assertEqual(out[1].cget('text'), '€107.10')
            v['claude']['since'].set('13.2026')                             # nothing is saved while a field is wrong
            with patch.object(widget, 'save_cfg') as saved:
                a._save_fees()
                saved.assert_not_called()
            v['claude']['since'].set('01.2026')
            with patch.object(widget, 'save_cfg', return_value=False), patch('tkinter.messagebox.showerror') as told:
                a._save_fees()
            told.assert_called_once()
            self.assertEqual((a.S['region'], 'fee' in a.S['services']['codex']), ('US', False))
            with patch.object(widget, 'save_cfg', return_value=True):
                a._save_fees()
            cfg = a.S['services']
            self.assertEqual((a.S['region'], cfg['codex']['fee'], cfg['claude']['since']), ('DE', [400.5, 'PLN'], '2026-01'))
            self.assertNotIn('fee', cfg['claude'])                          # a known price follows the table
            self.assertEqual((a._fee_out[0].cget('text'), a._fee_draft), ('≈ €206.24', {}))
            self.assertFalse(a._fee_btns.winfo_manager())
            self.assertEqual((a._fee_vars['codex']['price'].get(), a._fee_vars['claude']['since'].get()), ('400.50', '01.2026'))

    def test_the_tabs(self):
        a = self.app
        store = a._token_store = widget.token_usage.Store(self.path)
        store.start = lambda: None
        a.S['region'] = 'US'
        self.addCleanup(widget.language.use, 'en')
        with patch.object(a, '_show'), patch.object(a, '_ask_rates'), patch.object(widget.api_usage.Store, 'refresh'):
            a._pop.update_idletasks()
            tabs = [a._limits_btn, a._fees_btn, a._tokens_btn]
            self.assertEqual([t.cget('text') for t in tabs], ['Limits', 'Subscriptions', 'Token usage'])
            order = [w for w in tabs[0].master.master.pack_slaves() if w in [t.master for t in tabs]]
            self.assertEqual(order, [t.master for t in reversed(tabs)])      # packed from the right
            words = len(a._words)
            for tab, page in (('_fees_btn', '_fees'), ('_tokens_btn', '_tokens'), ('_fees_btn', '_fees'), ('_limits_btn', None)):
                getattr(a, tab).invoke()
                self.assertEqual(marked(a), [tab])
                self.assertEqual([p for p in ('_fees', '_tokens') if getattr(a, p)], [page] if page else [])
            self.assertEqual(len(a._words), words)
            a._open_api()
            a._tokens_btn.invoke()                                          # from the API costs to the chart
            self.assertFalse(a._tokens.api)
            a._fees_btn.invoke()
            page = a._fees
            a._fees_btn.invoke()
            self.assertIs(a._fees, page)                                    # no second one
            self.assertGreaterEqual(a._H, a._outer.winfo_reqheight() - a._grid.winfo_reqheight() + page.winfo_reqheight())

            a._fee_vars['claude']['price'].set('77')                        # typed, not saved: it outlives all of this
            a._fee_region.set('DE')
            for code, style in (('de', 'Classic'), ('en', 'Pixel')):
                a._langv.set(code)
                a._on_language()
                a.S['style'] = style
                a._rebuild()
                self.assertEqual((a._fee_vars['claude']['price'].get(), a._fee_region.get(), marked(a)), ('77', 'DE', ['_fees_btn']))
                self.assertIs(a._fees.master, a._grid)
            a._tokens_btn.invoke()
            a._fees_btn.invoke()
            self.assertEqual(a._fee_vars['claude']['price'].get(), '77')
            self.assertTrue(a._fee_btns.winfo_manager())
            a._undo_fees()
            self.assertEqual((a._fee_region.get(), a._fee_btns.winfo_manager()), ('US', ''))
            self.assertNotEqual(a._fee_vars['claude']['price'].get(), '77')
            a._relayout()
            self.assertEqual((a._fees, marked(a)), (None, ['_limits_btn']))
            a._open_fees()
            a._hide()
            self.assertEqual((a._fees, marked(a)), (None, ['_limits_btn']))

    def test_the_settings_do_not_have_the_subscriptions(self):
        a, found = self.app, []
        stack = [a._panel]
        while stack:
            w = stack.pop()
            stack.extend(w.winfo_children())
            if w.winfo_class() in ('Label', 'Button'):
                found.append(w.cget('text'))
        self.assertGreater(len(found), 5)
        self.assertNotIn('Subscriptions', found)

    def test_every_card_has_the_same_width(self):
        a = self.app
        for style in widget.STYLES:
            a.S['style'] = style
            a._rebuild()
            for count in (2, 5, 9, 10, 11):                                 # with 10 the Orchestra panel spans two columns
                for i, c in enumerate(a.S['services'].values()):
                    c['enabled'] = i < count
                a._relayout()
                a._pop.update_idletasks()
                a._grid.master.update_idletasks()
                columns = range(a._cols)
                wide = a._W - 2 * a._px(14)
                a._grid.grid_propagate(False)
                a._grid.configure(width=wide)
                a._pop.geometry(f'{a._W}x{a._H}')
                a._pop.update_idletasks()
                sizes = [a._grid.grid_bbox(c, 0)[2] for c in columns]
                self.assertLessEqual(max(sizes) - min(sizes), 1, (style, count, sizes))

    def test_the_price_in_the_settings_of_a_card(self):
        a = self.app
        a.S['region'] = 'PL'
        a.S['services']['claude'].update(plan='Max 5x', mode='auto')

        def save():
            with patch.object(widget, 'save_cfg', return_value=True), patch.object(a, '_rescan'):
                a._save_config()
        with patch.object(widget, 'reveal'):
            a._open_config('claude')
            v = a._cfg_vars
            self.assertEqual((v['price'].get(), v['unit'].get()), ('449', 'PLN'))
            v['plan'].set('Pro')                                            # an untouched price follows the plan
            a._change_mode()
            self.assertEqual(a._cfg_vars['price'].get(), '89')
            a._cfg_vars['price'].set('70,50')
            a._cfg_vars['plan'].set('Max 5x')                               # a typed one stays
            a._change_mode()
            self.assertEqual(a._cfg_vars['price'].get(), '70,50')
            a._cfg_vars['price'].set('x')                                   # not a price: nothing saved, window stays
            save()
            self.assertTrue(a._cfg_dlg.winfo_exists())
            self.assertNotIn('fee', a.S['services']['claude'])
            a._cfg_vars['price'].set('70,50')
            save()
            self.assertEqual(a.S['services']['claude']['fee'], [70.5, 'PLN'])
            self.assertNotIn('fee_typed', a.S['services']['claude'])
            self.assertIn('fee', a.S['services']['claude'])
            a._open_config('claude')
            self.assertEqual(a._cfg_vars['price'].get(), '70.50')
            save()                                                          # saved untouched: still the user's own
            self.assertEqual(a.S['services']['claude']['fee'], [70.5, 'PLN'])
            a._open_config('claude')
            a._cfg_vars['price'].set('')                                    # empty: the known price again
            save()
            self.assertNotIn('fee', a.S['services']['claude'])
            self.assertEqual(a._fee('claude'), (449, 'PLN'))

    def test_a_student_discount(self):
        a = self.app
        a.S['region'] = 'US'
        cfg = a.S['services']
        for key, c in cfg.items():
            c['enabled'] = key in ('claude', 'mistral', 'copilot')
        cfg['claude'].update(plan='Max 5x', mode='auto')
        cfg['mistral'].update(plan='Pro', mode='auto')

        def save(window):
            with patch.object(widget, 'save_cfg', return_value=True), patch.object(a, '_rescan'):
                window()
        with patch.object(widget, 'reveal'), patch.object(a, '_show'), patch.object(a, '_ask_rates'):
            a._open_fees()
            v = a._fee_vars
            self.assertIn('Without a price: 1.', a._fee_note.cget('text'))
            for key in ('mistral', 'copilot', 'claude'):
                v[key]['student'].tick.invoke()
            self.assertEqual([v[k]['off'].get() for k in ('mistral', 'copilot', 'claude')], ['60.04', '100', ''])
            self.assertTrue(v['claude']['student'].on.get())                # waits for the user's percentage
            self.assertEqual([v[k]['pays'].cget('text') for k in ('mistral', 'copilot', 'claude')], ['$5.99', '$0.00', '$100.00'])
            self.assertNotIn('Without a price', a._fee_note.cget('text'))
            v['claude']['off'].set('120')                                   # not a discount: nothing saved
            save(a._save_fees)
            self.assertNotIn('student', a.S['services']['mistral'])
            v['claude']['off'].set('25')
            self.assertEqual(a._fee_out[0].cget('text'), '$80.99')
            save(a._save_fees)
            cfg = a.S['services']
            self.assertEqual([cfg[k].get('student') for k in ('mistral', 'copilot', 'claude')], [60.04, 100, 25])
            self.assertNotIn('fee', cfg['claude'])                          # the full price still follows the table
            self.assertEqual(a._fee_out[0].cget('text'), '$80.99')
            # the field shows the full price again
            self.assertEqual((a._fee_vars['claude']['price'].get(), a._fee_vars['claude']['off'].get()), ('100', '25'))
            a._fee_vars['mistral']['student'].tick.invoke()                 # the tick off: no discount
            self.assertEqual(a._fee_vars['mistral']['pays'].cget('text'), '$14.99')
            save(a._save_fees)
            self.assertNotIn('student', a.S['services']['mistral'])

            a._open_config('claude')
            self.assertEqual(a._cfg_vars['off'].get(), '25')
            a._cfg_vars['off'].set('x')
            save(a._save_config)
            self.assertTrue(a._cfg_dlg.winfo_exists())
            a._cfg_vars['off'].set('50')
            a._change_mode()                                                # kept when the page is built again
            self.assertEqual(a._cfg_vars['off'].get(), '50')
            save(a._save_config)
            self.assertEqual((a.S['services']['claude']['student'], a._fee('claude')), (50, (50, 'USD')))
            self.assertNotIn('off_typed', a.S['services']['claude'])
            a._open_config('claude')
            a._cfg_vars['student'].tick.invoke()
            save(a._save_config)
            self.assertEqual(a._fee('claude'), (100, 'USD'))

    def test_added_credits_are_a_fourth_row_in_a_card_of_the_same_height(self):
        a = self.app
        now = datetime.now()
        row = dict(pct=40, reset_l=now + timedelta(hours=2), stale=False)
        for style in widget.STYLES:
            a.S['style'] = style
            for scale in (1, 1.25, 1.5, 1.75, 2, 3):
                a._set_scale(scale)
                a._meta = {}
                a._remote = {'claude': {w: dict(pct=40) for w, _ in widget.WINDOWS}, 'codex': {'h5': {'na': True}, 'week': dict(pct=1)}}
                a._usage = {'claude': {w: dict(row) for w, _ in widget.WINDOWS}, 'codex': {'h5': dict(pct=None, na=True), 'week': dict(row)}}
                a._rebuild()
                a._refresh_cards()

                def rows(key):
                    slots = [r['slot'] for r in a._cards[key]['rows'].values()] + [a._cards[key]['credit'][0]]
                    return sum(bool(s.winfo_manager()) for s in slots)

                def height(key):
                    a._pop.update_idletasks()
                    return a._cards[key]['credit'][0].master.winfo_reqheight()
                before = height('claude')
                self.assertEqual((rows('claude'), rows('codex')), (3, 1))
                a._meta = {'claude': {'credit': '+€12.50'}, 'codex': {'credit': '1,250 left'}}
                a._refresh_cards()
                self.assertEqual((rows('claude'), rows('codex')), (4, 2))
                self.assertEqual([a._cards[k]['credit'][1].cget('text') for k in ('claude', 'codex')], ['€12.50 left', '1,250 left'])
                self.assertLessEqual(height('claude'), before, (style, scale))
                tight = height('claude')
                a._set_scale(4)                              # to a screen of another scale and back
                a._set_scale(scale)
                self.assertEqual(height('claude'), tight, (style, scale))
                old = a._outer
                a._build_content()                           # built from nothing with credits already there
                a._keep_view()
                old.destroy()
                self.assertEqual((rows('claude'), height('claude')), (4, tight), (style, scale))
                a._meta = {}
                a._refresh_cards()
                self.assertEqual((rows('claude'), height('claude')), (3, before), (style, scale))

    def test_a_service_can_be_added_by_hand_and_removed(self):
        a = self.app
        self.addCleanup(lambda: [widget.SERVICES.pop(k) for k in list(widget.SERVICES) if widget.is_own(k)])
        key = a._new_key()
        with patch.object(widget, 'save_cfg', return_value=True), patch.object(a, '_rescan'), \
                patch('tkinter.messagebox.showwarning') as warn:
            a._open_config(key, adding=True)
            for bad in ('  ', 'claude', 'x' * 21):
                a._cfg_name.set(bad)
                a._save_config()
            self.assertEqual(warn.call_count, 3)
            self.assertNotIn(key, a.S['services'])
            a._cfg_name.set(' My  AI ')
            a._cfg_vars['manual']['week']['pct'].set('42')
            a._save_config()
            self.assertEqual(widget.SERVICES[key]['name'], 'My AI')
            self.assertEqual(a._cards[key]['rows']['week']['pct'].cget('text'), '42%')
            self.assertNotIn(key, bridge.read_json(self.path)['providers'])
            self.assertNotEqual(a._new_key(), key)
            a._apply_events({})
            a._open_config(key)
            a._remove_own(key)
        self.assertNotIn(key, a._cards)
        self.assertNotIn(key, a.S['services'])

    def test_a_service_that_is_not_found_is_added_by_hand(self):
        a = self.app
        a.S['services']['cursor']['enabled'] = False
        a._relayout()
        a._open_config('cursor', adding=True)
        self.assertEqual((a._cfg_vars['en'].get(), a._cfg_vars['mode'].get()), (True, 'manual'))
        self.assertFalse(a.S['services']['cursor']['enabled'])          # Cancel leaves it alone
        with patch.object(widget, 'save_cfg', return_value=True), patch.object(a, '_rescan'):
            a._save_config()
        self.assertIn('cursor', a._cards)

    def test_first_start_shows_what_is_signed_in(self):
        self.addCleanup(lambda: [widget.SERVICES.pop(k) for k in list(widget.SERVICES) if widget.is_own(k)])
        on = lambda s: [k for k, c in s['services'].items() if c['enabled']]
        with tempfile.TemporaryDirectory() as td, patch.object(widget, 'HERE', Path(td)), \
                patch.object(widget.collectors, 'installed', return_value={'codex': 'login', 'cursor': 'program'}) as look:
            s = widget.load_cfg()
            self.assertIs(s['new_here'], True)
            self.assertEqual(on(s), ['codex'])
            s['services']['claude']['enabled'] = True
            s['services']['own-1'] = dict(widget._default_service_cfg('own-1'), name='Mine')
            s['startup'] = True
            widget.save_cfg(s)
            again = widget.load_cfg()
            self.assertIs(again['new_here'], False)
            self.assertEqual((on(again), again['startup']), (['claude', 'codex', 'own-1'], True))
            self.assertEqual(look.call_count, 1)
            with patch.object(widget, 'this_computer', return_value='elsewhere'):     # a copied folder
                moved = widget.load_cfg()
            self.assertEqual((on(moved), moved['startup']), (['codex', 'own-1'], False))
            data = bridge.read_json(Path(td)/'settings.json')
            del data['computer']                                  # settings from before 2.6.0
            bridge.atomic_json(Path(td)/'settings.json', data)
            self.assertIsNone(widget.load_cfg()['new_here'])

    def test_a_close_request_hides_the_popup_and_does_not_destroy_it(self):
        a = self.app
        a._visible = True
        with patch.object(a, '_park'):                                       # it would run after the test
            a._pop.tk.call(a._pop.protocol('WM_DELETE_WINDOW') or 'error')   # what Alt+F4 runs
            end = time.monotonic() + .2
            while time.monotonic() < end:
                a._root.update()
        self.assertTrue(a._pop.winfo_exists())
        self.assertFalse(a._visible)

    def test_popup_comes_on_screen_when_windows_reports_the_old_place(self):
        a = self.app
        a._park()
        a._root.update()
        self.assertTrue(a._astray())
        real, lost = a._pop.geometry, []

        def forgetful(*spot):                    # the first move onto the screen gets lost
            if spot and '-20000' not in spot[0] and not lost:
                lost.append(spot[0])
                return None
            return real(*spot)
        with patch.object(a._pop, 'geometry', forgetful), patch.object(a, '_rescan'):
            a._show()
            a._root.update()
        self.assertTrue(lost)
        self.assertFalse(a._astray())
        real(f'{a._W}x{a._H}+0+-20000')          # lost later on: the next click brings it back
        a._root.update()
        with patch.object(a, '_rescan'):
            a._toggle()
        a._root.update()
        self.assertTrue(a._visible)
        self.assertFalse(a._astray())

    def test_parked_popup_is_not_listed_as_an_open_window(self):
        a = self.app
        a._park()
        a._root.update()
        user32 = ctypes.WinDLL('user32')
        user32.GetAncestor.restype = user32.GetWindow.restype = ctypes.c_void_p
        outer = user32.GetAncestor(ctypes.c_void_p(a._pop.winfo_id()), 2)
        self.assertTrue(user32.GetWindow(ctypes.c_void_p(outer), 4))         # GW_OWNER
        self.assertEqual(a._pop.title(), 'ClaWus')

    def test_hover_help_never_outlives_the_popup(self):
        a = self.app
        a._relayout()
        label = a._sides[0]
        a._visible = False
        a._park()                                            # drawn, but off the screen
        a._root.update()
        a._visible = True
        a._settings_btn.invoke()                             # the words are in the settings
        a._root.update()
        def wait(done, limit=3):
            end = time.monotonic() + limit
            while not done() and time.monotonic() < end:
                a._root.update()
                time.sleep(.01)
            self.assertTrue(done())
        # no <Leave> ever arrives in here
        with patch.object(label, 'winfo_containing', return_value=label) as under:
            label.event_generate('<Enter>')
            wait(lambda: a._tip is not None)
            under.return_value = None
            wait(lambda: a._tip is None)
            under.return_value = label
            label.event_generate('<Enter>')
            wait(lambda: a._tip is not None)
            a._hide()
            self.assertIsNone(a._tip)
            label.event_generate('<Enter>')                  # closed: nothing may appear any more
            a._hide()
            self.assertIsNone(a._tip_job)
            parked = time.monotonic() + .3
            wait(lambda: time.monotonic() > parked)          # let the delayed parking finish

    def test_no_text_is_cut_beside_the_orchestra_panel_in_any_language(self):
        a = self.app
        self.addCleanup(widget.language.use, widget.language.current)
        a.S['services']['cursor']['enabled'] = False       # four cards: the panel has a row of its own
        notes = ('Only limits, models and token totals are shared.', 'Cursor limits are in Cursor Usage.',
                 'Cursor signed out. Office checks the CLI.')
        for style in widget.STYLES:
            a.S['style'] = style
            for code in widget.language.NAMES:
                widget.language.use(code)
                a._rebuild()
                panel = a._office
                tr = widget.language.tr
                panel.total.config(text=tr('{} sources · {} current · {} stale', 4, 10, 0))
                when = panel._date(widget.datetime.datetime(2026, 12, 25, 22, 0))
                panel.when.config(text=tr('Latest reading  {}\nNext reset  {}', when, f'Claude · {when}'))
                for note in notes:
                    panel.cursor.config(text=tr(note))
                    a._pop.update_idletasks()
                    self.assertLessEqual(a._outer.winfo_reqwidth(), a._W, (style, code, note))
        for var, names in ((a._tv, widget.THEME_NAMES),):
            box = next(c for c in a._combos if str(c.cget('textvariable')) == str(var))
            self.assertGreater(int(box.cget('width')), max(map(len, names)))

    def test_every_row_of_the_popup_is_full(self):
        for n in range(0, 13):
            cols = widget.columns_for(n)
            self.assertIn(cols, (2, 3, 4))          # never one tall column
            if n != 10:                    # the panel fills one cell or a whole row
                self.assertIn(n % cols, (0, cols - 1), n)

    def test_left_shows_what_remains(self):
        a = self.app
        a._remote = {'claude': {'week': {'pct': 30.0, 'reset': None}}}
        a._recompute()
        pct = lambda: a._cards['claude']['rows']['week']['pct'].cget('text')
        with patch.object(widget, 'save_cfg', return_value=True):
            for left, text in ((True, '70%'), (False, '30%')):
                a._lv.set(left)
                a._on_show()
                self.assertEqual(pct(), text)
        self.assertEqual(widget.office_dashboard.amount({'used': 2.5, 'cap': 10, 'currency': 'EUR'}, True), 'EUR 7.5/10')

    def test_a_card_shows_its_reading_at_once_and_never_an_invented_zero(self):
        a = self.app
        row = lambda key, w: a._cards[key]['rows'][w]
        self.assertEqual(row('claude', 'week')['pct'].cget('text'), '—')      # just built
        a._remote = {}
        a._recompute()
        self.assertEqual(row('claude', 'week')['pct'].cget('text'), '—')
        self.assertIn('reading', row('claude', 'week')['info'].cget('text'))
        a._apply_events({'claude_remote': {'h5': {'pct': 26.0}, 'week': {'pct': 57.0}}})
        self.assertEqual(row('claude', 'week')['pct'].cget('text'), '57%')
        self.assertEqual(row('codex', 'week')['pct'].cget('text'), '—')
        a._apply_events({'codex_rl': {'week': {'pct': 92.0}}})      # the other card keeps its own
        self.assertEqual(row('claude', 'week')['pct'].cget('text'), '57%')
        self.assertEqual(row('codex', 'week')['pct'].cget('text'), '92%')
        a._apply_events({'claude_remote': None})                    # no reading, so no number either
        self.assertEqual(row('claude', 'week')['pct'].cget('text'), '—')
        self.assertEqual(row('claude', 'week')['info'].cget('text'), 'no live data')

    def test_time_follows_windows_and_has_no_settings(self):
        with tempfile.TemporaryDirectory() as td, patch.object(widget, 'HERE', Path(td)):
            bridge.atomic_json(Path(td)/'settings.json', {
                'theme': 'Latte', 'tz_label': 'UTC+09:00 — Tokyo', 'season': 'summer', 'use24': 'old'})
            with patch.object(widget, 'windows_24h', return_value=False):
                s = widget.load_cfg()
            self.assertEqual((s['theme'], s['tz_off'], s['use24']), ('Latte', widget.local_offset(), False))
            self.assertTrue(widget.save_cfg(s))
            saved = bridge.read_json(Path(td)/'settings.json')
            self.assertFalse({'tz_label', 'season', 'use24', 'tz_off'} & set(saved))
        texts, stack = [], [self.app._outer]
        while stack:
            w = stack.pop()
            stack.extend(w.winfo_children())
            if 'text' in w.keys():
                texts.append(str(w.cget('text')))
        self.assertFalse({'Timezone', 'Season', 'Time Format', 'Winter'} & set(texts))

    def test_setting_names_carry_no_question_mark(self):
        stack = [self.app._outer]
        while stack:
            w = stack.pop()
            stack.extend(w.winfo_children())
            if isinstance(w, widget.tk.Label):
                self.assertFalse(str(w.cget('text')).endswith('?'), w.cget('text'))
                self.assertNotEqual(str(w.cget('cursor')), 'question_arrow')

    def test_mode_switch_stages_changes_until_valid_save(self):
        a = self.app
        a._cfg_dlg = widget.tk.Toplevel(a._pop)
        a._cfg_dlg.withdraw()
        a._cfg_body = widget.tk.Frame(a._cfg_dlg)
        a._cfg_svc = widget.tk.StringVar(value='cursor')
        a._cfg_drafts = widget.copy.deepcopy(a.S['services'])
        a._rebuild_config_body()
        a._cfg_vars['mode'].set('manual')
        a._change_mode()
        self.assertEqual(a._cfg_vars['mode'].get(), 'manual')
        self.assertEqual(a.S['services']['cursor']['mode'], 'auto')
        a._cfg_vars['manual']['month']['pct'].set('34,5')
        with patch.object(a, '_rescan'), patch.object(widget, 'save_cfg', return_value=True):
            a._save_config()
        self.assertEqual(a.S['services']['cursor']['mode'], 'manual')
        group = bridge.read_json(self.path)['providers']['cursor']
        self.assertTrue(group['manual'])
        self.assertEqual(len(group['windows']), 1)
        self.assertEqual(group['windows'][0]['used'], 34.5)
        self.assertIn('manual', a._cards['cursor']['chip'].cget('text'))
        self.assertEqual(a._scan_generation, 1)


class WithoutOrchestraTests(unittest.TestCase):
    def test_rows_without_the_panel_are_full_or_stretched(self):
        self.assertEqual([widget.columns_for(n, False) for n in range(10)], [2, 2, 2, 3, 2, 3, 3, 4, 4, 3])

    @unittest.skipUnless(os.name == 'nt', 'reads the Windows registry')
    def test_found_by_its_entry_among_the_installed_programs(self):
        import winreg
        base = rf'Software\ClaWus-test-{os.getpid()}'
        real = winreg.OpenKey

        def open_key(root, path, *rest):
            return real(winreg.HKEY_CURRENT_USER, base, *rest) if isinstance(root, int) else real(root, path, *rest)
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r'\one') as k, \
                    patch.object(winreg, 'OpenKey', open_key):
                self.assertFalse(widget.orchestra_installed())                # an entry without a name
                for name, found in (('Orchestral Suite', False), ('Orchestra 0.2.0', False),
                                    ('Pixel AI Orchestra 1.0.0', True), ('Test Orchestra 0.2.0', True)):
                    winreg.SetValueEx(k, 'DisplayName', 0, winreg.REG_SZ, name)
                    self.assertEqual(widget.orchestra_installed(), found, name)
        finally:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, base + r'\one')
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, base)


@unittest.skipUnless(os.name == 'nt', 'named events are a Windows thing')
class SingleInstanceTests(unittest.TestCase):
    def test_second_start_asks_the_first_one_to_open(self):
        import ctypes
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        real, name = k32.CreateEventW, f'Local\\ClaWus-test-{os.getpid()}'
        real.restype = ctypes.c_void_p

        class Kernel:
            SetEvent, CloseHandle = k32.SetEvent, k32.CloseHandle
        Kernel.CreateEventW = type('F', (), {'__call__': lambda s, a, b, c, _n: real(a, b, c, name)})()
        with patch.object(widget.ctypes, 'WinDLL', return_value=Kernel):
            first = widget.claim_single()
            self.assertTrue(first)
            self.assertIsNone(widget.claim_single())
        self.assertEqual(k32.WaitForSingleObject(ctypes.c_void_p(first), 0), 0)
        k32.CloseHandle(ctypes.c_void_p(first))


if __name__ == '__main__':
    unittest.main()
