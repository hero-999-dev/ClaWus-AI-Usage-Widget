import datetime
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
                         'The white line is the time: 50% has passed.\nAt this speed, your limit runs out at about 20:06.')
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
