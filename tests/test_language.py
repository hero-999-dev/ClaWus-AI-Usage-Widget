"""Every language says everything, and only what is shown is translated."""
import ast
import datetime
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import collectors
import language
import widget
import sandbox  # noqa: F401

HERE = Path(widget.__file__).parent


class LanguageTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(language.use, language.current)

    def test_every_text_has_every_language_and_the_same_gaps(self):
        for text, others in language.TEXT.items():
            self.assertEqual(len(others), len(language.NAMES) - 1, text)
            for other in others:
                self.assertTrue(other.strip(), text)
                self.assertEqual(other.count('{}'), text.count('{}'), other)
                self.assertEqual(other.count('\n'), text.count('\n'), other)
        for code in language.NAMES:
            self.assertEqual(len(language.MONTHS[code].split()), 12, code)
            self.assertEqual(len(language.UNITS[code]), 3, code)

    def test_the_explanation_is_translated(self):
        for head, text in widget.App.READS:
            self.assertIn(head, language.TEXT)
            self.assertIn(text, language.TEXT)

    def test_every_text_the_code_shows_is_translated(self):
        for name in ('widget.py', 'pace.py', 'office_dashboard.py', 'token_chart.py', 'api_chart.py'):
            for node in ast.walk(ast.parse((HERE / name).read_text(encoding='utf-8'))):
                if isinstance(node, ast.Call) and getattr(node.func, 'id', '') == 'tr':
                    parts = node.args[0]
                    choices = [parts.body, parts.orelse] if isinstance(parts, ast.IfExp) else [parts]
                    for text in (c.value for c in choices if isinstance(c, ast.Constant)):
                        self.assertIn(text, language.TEXT, name)
        shown = [*widget.SETTING_HELP.values(), *widget.FILTERS, *(label for _w, label in widget.WINDOWS)]
        self.assertEqual([t for t in shown if t not in language.TEXT], [])

    def test_every_remark_on_a_reading_is_translated(self):
        remarks = set()
        for name in ('widget.py', 'collectors.py'):
            for node in ast.walk(ast.parse((HERE / name).read_text(encoding='utf-8'))):
                pairs = (zip(node.keys, node.values) if isinstance(node, ast.Dict) else
                         ((ast.Constant(k.arg), k.value) for k in node.keywords) if isinstance(node, ast.Call) else ())
                remarks |= {v.value for k, v in pairs if getattr(k, 'value', '') == 'note'
                            and isinstance(v, ast.Constant) and isinstance(v.value, str)}
        self.assertIn('needs agy', remarks)
        self.assertEqual(remarks - set(language.TEXT), set())

    def test_remarks_with_numbers(self):
        language.use('tr')
        for english, turkish in (('read 5m ago', '5 dk önce okundu'), ('3h-old snapshot', '3 sa önceki veri'),
                                 ('12 left', '12 kaldı'), ('signed out, open Claude', 'çıkış yapılmış, Claude aç'),
                                 ('Fable', 'Fable'), (None, None)):
            self.assertEqual(language.note(english), turkish)
        self.assertEqual(widget.fmt_countdown(datetime.timedelta(days=3, hours=4)), '3 g 4 sa')
        self.assertEqual(widget.fmt_dt_short(datetime.datetime(2026, 12, 6, 11, 38), True), '06 Ara 11:38')
        language.use('xx')
        self.assertEqual(language.current, 'en')
        self.assertEqual(language.note('read 5m ago'), 'read 5m ago')


class ReaderTests(unittest.TestCase):
    def test_a_hanging_program_is_ended_with_its_children(self):
        with tempfile.TemporaryDirectory() as folder:
            child = 'import time; time.sleep(30)'
            code = f'import subprocess, sys, time; subprocess.Popen([sys.executable, "-c", {child!r}]); time.sleep(30)'
            start = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                collectors._run([sys.executable, '-c', code], 2, folder)
            self.assertLess(time.monotonic() - start, 15)
            out, status = collectors._run([sys.executable, '-c', 'print(7)'], 20, folder)
            self.assertEqual((out.strip(), status), (b'7', 0))

    def test_agy_is_asked_once_more_after_a_time_out(self):
        late = subprocess.TimeoutExpired('agy', 20)
        with patch.object(collectors, '_agy_binary', return_value=sys.executable), patch.object(collectors, '_dbg') as said, \
                patch.object(collectors, 'agy_buckets', return_value={'week': {}}):
            with patch.object(collectors, '_run', side_effect=[late, (json.dumps({}).encode(), 0)]):
                self.assertEqual(collectors._agy_cli_usage(), {'week': {}})
            said.assert_not_called()
            with patch.object(collectors, '_run', side_effect=[late, late]):
                self.assertIsNone(collectors._agy_cli_usage())
            said.assert_called_once()


if __name__ == '__main__':
    unittest.main()
