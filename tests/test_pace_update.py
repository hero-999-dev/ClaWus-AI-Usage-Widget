import ctypes
import datetime
import sys
import time
import hashlib
import io
import re
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import collectors
import pace
import updater
import widget
import sandbox  # noqa: F401
from test_dashboard import WidgetLayout as _Layout

NOW = datetime.datetime(2026, 12, 23, 12)


def h(n):
    return NOW + datetime.timedelta(hours=n)


class PaceTests(unittest.TestCase):
    def test_runs_out_before_the_reset(self):
        passed, out = pace.pace('h5', 80, h(2.5), NOW)       # 80% in half the window
        self.assertEqual(passed, .5)
        self.assertEqual(out, NOW + datetime.timedelta(hours=2.5) / 4)

    def test_no_estimate(self):
        for period, pct, reset in (('h5', 40, h(2.5)),        # lasts
                                   ('h5', 100, h(2.5)),       # used up
                                   ('week', 60, h(24 * 6.9)), # too early
                                   ('week', 9, h(24))):       # hardly used
            self.assertIsNone(pace.pace(period, pct, reset, NOW)[1])
        self.assertEqual(pace.pace('h5', 50, None, NOW), (None, None))
        self.assertEqual(pace.pace('h5', 50, h(9), NOW), (None, None))

    def test_the_line_is_explained(self):
        self.assertEqual(pace.explain(.5, 92, '20:06'), 'You have used 92% of this limit.\n'
                         'The line is the time: 50% has passed.\nAt this speed, your limit runs out at about 20:06.')
        self.assertIn('lasts until the reset', pace.explain(.5, 10))
        self.assertIn('too early', pace.explain(.05, 9))
        self.assertIn('again after the reset', pace.explain(.9, 100))
        rest = pace.explain(.75, 60, left=True)
        self.assertIn('You have 40% of this limit left.', rest)
        self.assertIn('25% is left until the reset', rest)

    def test_month_length(self):
        self.assertEqual(pace.window_start('month', datetime.datetime(2027, 3, 31)), datetime.datetime(2027, 2, 28))
        self.assertEqual(pace.window_start('month', datetime.datetime(2027, 1, 5)), datetime.datetime(2026, 12, 5))

    def test_each_level_is_told_once_and_renewal(self):
        told, said = None, []
        for pct in (85, 86, 79, 81, 95, 96, 100, 0, 3, 82, 96, 83, 95):
            told, news = pace.alert(told, pct)
            said.append(news)
        self.assertEqual(said, [None, None, None, None, 95, None, None, 'renewed', None, 80, 95, None, 95])


    def test_own_levels(self):
        told, said = 0, []
        for pct in (49, 50, 69, 95, 41, 40, 71):
            told, news = pace.alert(told, pct, [50, 70])
            said.append(news)
        self.assertEqual(said, [None, 50, None, 70, None, 'renewed', 70])

    def test_quiet_hours(self):
        self.assertEqual([n for n in range(24) if pace.is_quiet(n, 22, 8)], [*range(8), 22, 23])
        self.assertEqual([n for n in range(24) if pace.is_quiet(n, 9, 12)], [9, 10, 11])
        self.assertEqual([n for n in range(24) if pace.is_quiet(n, 22, 0)], [22, 23])


class AlertTests(_Layout):
    def test_a_failed_cursor_read_keeps_its_percentage(self):
        raw = {'cursor_remote': dict(month=dict(pct=42.0, reset=None), na=['h5', 'week'], stale=True,
                                     fetched=time.time() - 180)}
        windows, _ = widget._remote_windows('cursor', raw)
        self.assertEqual(windows['month']['note'], 'read 3m ago')
        now = datetime.datetime(2026, 12, 24, 12)
        cfg = {'tz_off': 0, 'services': {'cursor': {'mode': 'auto'}}}
        row = widget.compute_service('cursor', cfg, now, now, windows)['month']
        self.assertEqual((row['pct'], row['stale']), (42.0, False))

    def test_only_a_bar_with_a_line_has_a_note(self):
        a = self.app
        bar = a._cards['claude']['rows']['h5']['bar']
        a._usage = {'claude': {'h5': dict(pct=80, reset_l=widget.lnow(a.S['tz_off']) + datetime.timedelta(hours=2, minutes=30))}}
        a._refresh_cards()
        self.assertIn('the time: 50% has passed', bar.note)
        a._usage = {'claude': {'h5': dict(pct=80, reset_l=None)}}
        a._refresh_cards()
        self.assertEqual(bar.note, '')

    def _read(self, pct, **more):
        a = self.app
        a._usage = {'claude': {'h5': dict(pct=pct, reset_l=widget.lnow(a.S['tz_off']) +
                                          datetime.timedelta(hours=2, minutes=1), **more)}}
        a._alert()

    def test_messages(self):
        a, said = self.app, []
        a.S['services']['cursor']['enabled'] = False
        a._windows = lambda key: [('h5', '5h')]
        a._notify = said.append
        with patch.object(widget, 'save_cfg') as save:
            self._read(50)
            self._read(81)
            self._read(82)
            self._read(0, stale=True)          # a guess after the reset is not a reading
            self.assertEqual(save.call_count, 2)
            self._read(2)
            a.S['alerts'] = False
            self._read(97)
        self.assertEqual(said, ['Claude 5h: 81% used, resets in 2h 0m', 'Claude 5h: available again, 2% used'])

    def test_messages_of_apis(self):
        a, said, quiet = self.app, [], False
        a._notify, a._is_quiet = said.append, lambda: quiet
        a.S.update(told={}, use='both')
        month = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m')
        row = {'days': {}, 'daily': False, 'month': [month, 10.0], 'budget': 50, 'balance': 9.0, 'at': time.time()}
        data = a._api().data
        data['openrouter'] = row

        def read(**more):
            row.update(more)
            a._alert(services=False)
            return [said.pop() for _ in range(len(said))]
        with patch.object(widget, 'save_cfg'):
            self.assertEqual(read(), [])
            self.assertEqual(read(month=[month, 40.5]), ['OpenRouter API: 81% used ($40.50 / $50.00)'])
            self.assertEqual(read(month=[month, 41]), [])
            self.assertEqual(read(budget=45), [])                # another budget starts afresh
            self.assertEqual(read(balance=4.2), ['OpenRouter API: low balance, $4.20'])
            self.assertEqual(read(balance=4), [])
            self.assertEqual(read(balance=20, month=[month, 0]), [])
            quiet = True
            self.assertEqual(read(balance=3, month=[month, 44]), [])
            quiet = False
            self.assertEqual(read(), ['OpenRouter API: 98% used ($44.00 / $45.00)\nOpenRouter API: low balance, $3.00'])
            self.assertEqual(read(balance=20), [])
            self.assertEqual(read(balance=1, others=[[30, 'CNY']]), [])      # enough in the other currency
            self.assertEqual(read(floor=0, balance=0, others=[]), [])
            a.S['use'] = 'plans'
            self.assertEqual(read(), [])
            self.assertNotIn('api:openrouter', a.S['told'])
        data.clear()

    def test_a_warning_waits_for_the_end_of_the_quiet_hours(self):
        a, said, quiet = self.app, [], True
        a.S['services']['cursor']['enabled'] = False
        a.S['told'] = {}
        a._windows = lambda key: [('h5', '5h')]
        a._notify = said.append
        a._is_quiet = lambda: quiet
        with patch.object(widget, 'save_cfg'):
            self._read(20)
            self._read(85)
            self._read(3)                      # started again in the night: nothing left to tell
            quiet = False
            self._read(4)
            self.assertEqual(said, [])
            quiet = True
            self._read(85)
            self._read(96)
            a._found(dict(version='9.0.0'))    # a new version is no reason to make a sound either
            self.assertEqual(said, [])
            quiet = False
            self._read(97)
            self._read(98)
            self.assertEqual(said, ['Claude 5h: 97% used, resets in 2h 0m'])
            a._found(dict(version='9.0.0'))
        self.assertEqual(len(said), 2)

    def test_the_quiet_time_follows_the_clock(self):
        a = self.app
        a.S.update(quiet=True, quiet_from=22, quiet_to=8)
        for hour, quiet in ((21, False), (22, True), (3, True), (8, False)):
            with patch.object(widget, 'lnow', return_value=NOW.replace(hour=hour)):
                self.assertEqual(a._is_quiet(), quiet, hour)
                a.S['quiet'] = False
                self.assertFalse(a._is_quiet())
                a.S['quiet'] = True

    def test_broken_settings_fall_back(self):
        for bad in (dict(levels='x', quiet_from='a'), dict(levels=[7], quiet_from=5, quiet_to=5), dict(levels=None, quiet_to=24)):
            with tempfile.TemporaryDirectory() as folder, patch.object(widget, 'HERE', Path(folder)):
                (Path(folder) / 'settings.json').write_text(widget.json.dumps(bad), encoding='utf-8')
                s = widget.load_cfg()
            self.assertEqual((s['levels'], s['quiet_from'], s['quiet_to']), ([80, 95], 22, 8))

    @unittest.skipUnless(sys.platform == 'win32', 'the menu of Windows')
    def test_every_entry_of_the_message_menus(self):
        """The real Windows menu, read back and used entry by entry, in every language."""
        a, user = self.app, ctypes.WinDLL('user32')
        user.GetSubMenu.restype = ctypes.c_void_p
        user.GetSubMenu.argtypes = user.GetMenuItemID.argtypes = ctypes.c_void_p, ctypes.c_int
        user.GetMenuItemCount.argtypes = (ctypes.c_void_p,)
        user.GetMenuStringW.argtypes = ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint
        user.GetMenuState.argtypes = ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint

        def entries(menu):
            for i in range(user.GetMenuItemCount(menu)):
                text = ctypes.create_unicode_buffer(99)
                user.GetMenuStringW(menu, i, text, 99, 0x400)
                state, sub = user.GetMenuState(menu, i, 0x400), user.GetSubMenu(menu, i)
                yield text.value, bool(state & 8), bool(state & 3), sub, user.GetMenuItemID(menu, i)

        def under(*path):
            rows = list(entries(a._icon._menu_handle[0]))
            for start in path:
                sub = next(row[3] for row in rows if row[0].startswith(start))
                rows = list(entries(sub))
            return rows

        def press(row):
            a._icon._menu_handle[1][row[4] - 1](a._icon)
            a._root.update()

        self.addCleanup(widget.language.use, widget.language.current)
        with patch.object(widget.pystray.Icon, 'run_detached', create=True), patch.object(widget, 'save_cfg') as save:
            a._start_tray()
            self.addCleanup(setattr, a, '_icon', None)
            for code in widget.language.NAMES:
                widget.language.use(code)
                a.S.update(alerts=True, levels=[80, 95], quiet=False, quiet_from=22, quiet_to=8, use24=True)
                a._icon.update_menu()
                warn, quiet = widget.tr('Warn at'), widget.tr('Quiet hours')
                self.assertEqual([r[0] for r in under(warn) if r[1]], ['80%', '95%'])
                for i in range(6):
                    before = under(warn)[i][1]
                    press(under(warn)[i])
                    self.assertNotEqual(under(warn)[i][1], before)
                self.assertEqual(a.S['levels'], [50, 60, 70, 90])
                for i in (0, 1, 2, 4):
                    press(under(warn)[i])
                self.assertEqual(a.S['levels'], [90])                   # one always stays
                press(under(quiet)[0])
                self.assertTrue(a.S['quiet'] and under(quiet)[0][1])
                press(under(quiet)[0])
                self.assertFalse(a.S['quiet'] or under(quiet)[0][1])
                for name, start, other in (('quiet_from', 'From', 8), ('quiet_to', 'Until', 23)):
                    self.assertEqual([i for i, r in enumerate(under(quiet, widget.tr(start))) if r[2]], [other])
                    for i in range(24):
                        if i != other:
                            press(under(quiet, widget.tr(start))[i])
                            self.assertEqual((a.S[name], a.S['quiet']), (i, True))
                            self.assertEqual([r[0] for r in under(quiet, widget.tr(start)) if r[1]], [f'{i:02}:00'])
                self.assertTrue(any(r[0] == f'{quiet}: 23:00-22:00' for r in entries(a._icon._menu_handle[0])))
                a.S['alerts'] = False
                a._icon.update_menu()
                off = [r[0] for r in entries(a._icon._menu_handle[0]) if r[0] and r[2]]
                self.assertEqual([t.split(':')[0] for t in off], [warn, quiet])
        self.assertTrue(save.called)

    def test_update_button_in_the_header(self):
        a = self.app
        a._pop.update_idletasks()
        button = a._update_btns[-1]
        self.assertFalse(button.master.winfo_manager())
        with patch.object(widget, 'save_cfg'):
            a._found(dict(version='9.0.0'))
        self.assertTrue(button.master.winfo_manager())
        self.assertEqual(button['text'], 'Update 9.0.0')
        with patch.object(widget.webbrowser, 'open') as page, patch.object(updater, 'installed_here', return_value=False), \
                patch.object(updater, 'start') as start:
            a._do_update()
        page.assert_called_once_with(updater.PAGE)
        start.assert_not_called()


for _name in [n for n in dir(_Layout) if n.startswith('test')]:      # only the set-up is shared
    setattr(AlertTests, _name, None)
del _Layout


def release(version='9.1.0', **more):
    name = f'ClaWus-Setup-{version}.exe'
    return dict(tag_name='v' + version, assets=[dict(name=name, digest='sha256:' + 'a' * 64)], **more)


class UpdaterTests(unittest.TestCase):
    def test_one_version_everywhere(self):
        root = Path(widget.__file__).parent
        for name in ('widget.py', 'README.md'):
            self.assertEqual(re.search(r'ClaWus (\d+\.\d+\.\d+)', (root / name).read_text(encoding='utf-8'))[1],
                             collectors.VERSION)

    def test_only_a_newer_complete_release_counts(self):
        self.assertEqual(updater.parse(release())['version'], '9.1.0')
        self.assertIsNotNone(updater.parse(release('2.10.0'), '2.9.0'))
        for bad in (release('2.6.0'), release(collectors.VERSION), release(prerelease=True), [], {},
                    dict(release(), tag_name='v9.1.0/../x'), dict(release(), assets=[]),
                    dict(release(), assets=[dict(name='ClaWus-Setup-9.1.0.exe', digest=None)])):
            self.assertIsNone(updater.parse(bad))

    def test_private_repository_goes_through_gh(self):
        for code in (404, 403):                 # private, or the hourly limit is reached
            refused = urllib.error.HTTPError('u', code, 'x', {}, io.BytesIO())
            with patch.object(updater, '_open', side_effect=refused), \
                    patch.object(updater, '_gh', return_value=b'{"tag_name": "v0.1.0"}') as gh:
                self.assertIsNone(updater.latest())
                gh.return_value = None
                self.assertRaises(OSError, updater.latest)

    def test_download_is_checked(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(tempfile, 'gettempdir', return_value=tmp), \
                patch.object(tempfile, 'tempdir', tmp):
            info = dict(version='9.1.0', name='s.exe', url='https://x', sha256=hashlib.sha256(b'good').hexdigest())
            with patch.object(updater, '_open', side_effect=lambda *_: io.BytesIO(b'good')):
                self.assertEqual(updater.download(info).read_bytes(), b'good')
            with patch.object(updater, '_open', side_effect=lambda *_: io.BytesIO(b'evil')):
                self.assertRaises(OSError, updater.download, info)
            self.assertEqual(len(list(Path(tmp).iterdir())), 1)
            updater.tidy()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_a_checkout_is_not_an_installation(self):
        self.assertFalse(updater.installed_here())
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(updater.installed_here(tmp))


if __name__ == '__main__':
    unittest.main()
