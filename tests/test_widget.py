"""Offline tests for how the widget turns live snapshots into card rows.

Run from the project folder:  python -m unittest discover -s tests -v
"""
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import widget
import sandbox  # noqa: F401


def _cfg(tz=1.0):
    svc = {'mode': 'auto',
           'manual': {w: {'pct': 0, 'reset': ''} for w, _ in widget.WINDOWS}}
    return {'tz_off': tz, 'services': {k: dict(svc) for k in widget.SERVICES}}


class RemoteWindows(unittest.TestCase):
    def test_claude_live_values_are_used(self):
        raw = {'claude_remote': {
            'h5': {'pct': 5.0, 'reset': '2026-11-14T16:00:00+00:00', 'pool': None},
            'week': {'pct': 74.0, 'reset': '2026-11-15T12:00:00+00:00', 'pool': None},
            'month': {'pct': 53.0, 'reset': '2026-11-15T12:00:00+00:00', 'pool': None,
                      'period': 'week', 'label': 'Fable'},
            'credit': '+$12.50'}}
        rem, meta = widget._remote_windows('claude', raw)
        now_l = datetime(2026, 11, 14, 13, 0)
        res = widget.compute_service('claude', _cfg(), now_l, now_l, remote=rem)
        self.assertEqual(res['h5']['pct'], 5.0)
        self.assertEqual(res['h5']['reset_l'], datetime(2026, 11, 14, 17, 0))   # UTC+1
        self.assertEqual(res['week']['pct'], 74.0)
        self.assertEqual(res['week']['reset_l'], datetime(2026, 11, 15, 13, 0))
        self.assertEqual(res['month']['pct'], 53.0)
        self.assertEqual(rem['month']['label'], 'Fable')
        self.assertEqual(meta['credit'], '+$12.50')

    def test_codex_credits_are_named_only_when_there_are_any(self):
        def note(cr):
            rem, meta = widget._remote_windows('codex', {'codex_rl': {'credits': cr}})
            self.assertNotIn('month', rem)
            return meta['credit']
        self.assertIsNone(note({'unlimited': False, 'has': False, 'balance': '0'}))
        self.assertIsNone(note({'unlimited': False, 'has': True, 'balance': '0'}))
        self.assertEqual(note({'unlimited': False, 'has': True, 'balance': '1250'}), '1,250 left')
        self.assertEqual(note({'unlimited': False, 'has': True, 'balance': '12.5'}), '12.50 left')
        self.assertEqual(note({'unlimited': True, 'has': True, 'balance': '0'}), 'unlimited')
        self.assertIsNone(note(None))

    def test_fable_row_rolls_by_a_week(self):
        raw = {'claude_remote': {'month': {
            'pct': 53.0, 'reset': '2026-11-15T12:00:00+00:00', 'pool': None,
            'period': 'week', 'label': 'Fable'}}}
        rem = widget._remote_windows('claude', raw)[0]
        now_l = datetime(2026, 11, 16, 9, 0)
        res = widget.compute_service('claude', _cfg(), now_l, now_l, remote=rem)
        self.assertEqual(res['month']['pct'], 0.0)
        self.assertEqual(res['month']['reset_l'], datetime(2026, 11, 22, 13, 0))

    def test_without_a_live_reading_no_card_shows_a_guess(self):
        now_l = datetime(2026, 11, 14, 13, 0)
        for key in widget.SERVICES:
            res = widget.compute_service(key, _cfg(), now_l, now_l, remote={})
            for w, _ in widget.WINDOWS:
                self.assertTrue(res[w]['na'])
                self.assertEqual(res[w]['note'], 'no live data')

    def test_mistral_month_only(self):
        raw = {'mistral_remote': {'na': ['h5', 'week'], 'month': {
            'pct': 40.0, 'reset': '2026-12-01T00:00:00+00:00', 'pool': None}}}
        rem = widget._remote_windows('mistral', raw)[0]
        now_l = datetime(2026, 11, 14, 13, 0)
        res = widget.compute_service('mistral', _cfg(), now_l, now_l, remote=rem)
        self.assertTrue(res['h5']['na'])
        self.assertTrue(res['week']['na'])
        self.assertEqual(res['month']['pct'], 40.0)
        self.assertEqual(res['month']['reset_l'], datetime(2026, 12, 1, 1, 0))

    def test_passed_reset_rolls_to_the_next_window(self):
        raw = {'codex_rl': {'fetched': datetime(2026, 11, 7, 21, 0),
                            'h5': {'pct': 4.0, 'reset': '2026-11-07T22:59:19+00:00'},
                            'week': {'pct': 17.0, 'reset': '2026-11-13T05:00:11+00:00'}}}
        rem = widget._remote_windows('codex', raw)[0]
        now_l = datetime(2026, 11, 14, 13, 0)
        res = widget.compute_service('codex', _cfg(), now_l, now_l, remote=rem)
        self.assertEqual(res['h5']['pct'], 0.0)
        self.assertIsNone(res['h5']['reset_l'])
        self.assertEqual(res['h5']['note'], 'new window starts with next use')
        self.assertEqual(res['week']['pct'], 0.0)
        self.assertEqual(res['week']['reset_l'], datetime(2026, 11, 20, 6, 0, 11))
        self.assertEqual(res['week']['note'], 'est.')

    def test_month_roll_keeps_the_day(self):
        self.assertEqual(widget._roll_reset('month', datetime(2026, 1, 31, 9, 0),
                                            datetime(2026, 2, 10, 0, 0)),
                         datetime(2026, 2, 28, 9, 0))
        self.assertEqual(widget._roll_reset('month', datetime(2026, 11, 5, 0, 0),
                                            datetime(2026, 12, 20, 0, 0)),
                         datetime(2027, 1, 5, 0, 0))

    def test_cursor_signed_out_says_so(self):
        rem = widget._remote_windows('cursor', {'cursor_remote': {'signed_out': True}})[0]
        now_l = datetime(2026, 11, 14, 13, 0)
        res = widget.compute_service('cursor', _cfg(), now_l, now_l, remote=rem)
        for w, _ in widget.WINDOWS:
            self.assertTrue(res[w]['na'])
            self.assertEqual(res[w]['note'], widget.SIGN_IN)


class Colors(unittest.TestCase):
    def test_every_theme_and_filter_reads(self):
        for theme in widget.THEMES:
            for cf in widget.FILTERS:
                C = widget.theme_colors(theme, cf)
                for k in ('text', 'muted', 'accent', 'accent2', 'best', 'good', 'avoid'):
                    self.assertGreaterEqual(widget.contrast(C[k], C['card']), 4.5,
                                            f'{theme} + {cf}: {k}')
                self.assertGreaterEqual(widget.contrast(C['on_accent'], C['accent']), 4.5,
                                        f'{theme} + {cf}: button text')
                self.assertGreaterEqual(widget.contrast(C['on_border'], C['border']), 4.5,
                                        f'{theme} + {cf}: unselected button text')
                self.assertEqual(len({C['best'], C['good'], C['avoid']}), 3,
                                 f'{theme} + {cf}: usage colours must differ')
                self.assertEqual(len({C[k] for k in widget._ROLES}), len(widget._ROLES),
                                 f'{theme} + {cf}: every colour role needs its own value')

    # Machado et al. 2009, full severity, on linear RGB
    EYES = {'deutan': ((.367322, .860646, -.227968), (.280085, .672501, .047413), (-.011820, .042940, .968881)),
            'protan': ((.152286, 1.052583, -.204868), (.114503, .786281, .099216), (-.003882, -.048116, 1.051998)),
            'tritan': ((1.255528, -.076749, -.178779), (-.078411, .930809, .147602), (.004733, .691367, .303900))}

    def _seen(self, colour, eye):
        """OKLab x 100 of a colour as that eye type sees it."""
        rgb = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
               for v in (c / 255 for c in widget._rgb(colour))]
        if eye:
            rgb = [min(1, max(0, sum(a * b for a, b in zip(row, rgb)))) for row in self.EYES[eye]]
        r, g, b = rgb
        l, m, s = ((.4122214708 * r + .5363325363 * g + .0514459929 * b) ** (1 / 3),
                   (.2119034982 * r + .6806995451 * g + .1073969566 * b) ** (1 / 3),
                   (.0883024619 * r + .2817188376 * g + .6299787005 * b) ** (1 / 3))
        return (100 * (.2104542553 * l + .7936177850 * m - .0040720468 * s),
                100 * (1.9779984951 * l - 2.4285922050 * m + .4505937099 * s),
                100 * (.0259040371 * l + .7827717662 * m - .8086757660 * s))

    def test_filters_keep_the_usage_colours_apart_for_their_eyes(self):
        eyes = {'Weak green': ['deutan'], 'Weak red': ['protan'],
                'Weak blue': ['tritan'], 'Grayscale': [None],
                'High contrast': [None, 'deutan', 'protan', 'tritan']}
        for theme in widget.THEMES:
            for cf, kinds in eyes.items():
                C = widget.theme_colors(theme, cf)
                for k in ('best', 'good', 'avoid'):
                    self.assertGreaterEqual(widget.contrast(C[k], C['track']), 2.9, f'{theme} + {cf}: {k} bar')
                for eye in kinds:
                    b, g, a = (self._seen(C[k], eye) for k in ('best', 'good', 'avoid'))
                    for pair, x, y in (('best/good', b, g), ('good/avoid', g, a), ('best/avoid', b, a)):
                        gap = sum((p - q) ** 2 for p, q in zip(x, y)) ** .5
                        self.assertGreaterEqual(gap, 11, f'{theme} + {cf} seen by {eye}: {pair} {gap:.1f}')

    def test_grayscale_and_high_contrast_change_the_whole_popup(self):
        for theme in widget.THEMES:
            for k, colour in widget.theme_colors(theme, 'Grayscale').items():
                rgb = widget._rgb(colour)
                self.assertLessEqual(max(rgb) - min(rgb), 9, f'{theme}: {k} {colour}')    # roles are kept a few units apart
            C = widget.theme_colors(theme, 'High contrast')
            for k in ('bg', 'card'):
                self.assertGreater(widget.contrast(C[k], C['text']), 20, theme)

    def test_every_weak_filter_knows_every_theme(self):
        for cf in ('Weak green', 'Weak red', 'Weak blue'):
            self.assertEqual(set(widget.FILTERS[cf]), set(widget.THEMES))

    def test_old_names_still_load(self):
        self.assertEqual(widget.theme_colors('Navy', 'None'), widget.theme_colors('Dark', 'Off'))
        self.assertEqual(widget.theme_colors('Purple', 'Grayscale Inverted'),
                         widget.theme_colors('Mocha', 'Grayscale'))
        for old, new in widget.OLD_THEMES.items():
            self.assertNotIn(old, widget.THEMES)
            self.assertIn(new, widget.THEMES)

    def test_the_original_themes_in_their_order(self):
        self.assertEqual(widget.THEME_NAMES, ['Dark', 'Light', 'Mocha', 'Macchiato',
                                              'Frappe', 'Latte'])


if __name__ == '__main__':
    unittest.main()
