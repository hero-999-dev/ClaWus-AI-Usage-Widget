# -*- coding: utf-8 -*-
"""Offline tests for collectors.py: no network, no real transcripts.

Run from the project folder:  python -m unittest discover -s tests -v
Every test points HOME at a temporary folder, so nothing under the real
~/.claude or ~/.codex is read.
"""
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import collectors  # noqa: E402


def claude_line(ts, inp=100, out=50, cache=0, model='claude-opus-5-5'):
    return json.dumps({'timestamp': ts, 'message': {
        'model': model, 'usage': {'input_tokens': inp, 'output_tokens': out,
                                  'cache_creation_input_tokens': cache}}}) + '\n'


def read_lines():
    """Every usage line under the temporary home, through the incremental reader."""
    def record(d, _s):
        return (d['timestamp'], d['message']['usage']['input_tokens'])
    return [e for p in collectors._recent_jsonl(collectors.HOME / '.claude' / 'projects', 'lines')
            for e in collectors._scan('lines', p, b'"usage"', record)]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.proj = self.home / '.claude' / 'projects' / 'p'
        self.proj.mkdir(parents=True)
        collectors._INC.clear()
        self._home = mock.patch.object(collectors, 'HOME', self.home)
        self._home.start()
        self.snap = self.home / 'snapshot.json'
        self._snap = mock.patch.object(collectors, '_snapshot_path', return_value=self.snap)
        self._snap.start()

    def tearDown(self):
        self._snap.stop()
        self._home.stop()
        collectors._INC.clear()
        self.tmp.cleanup()


class IncrementalReader(Base):
    def test_reads_usage_lines_only(self):
        f = self.proj / 'a.jsonl'
        f.write_text(claude_line('2026-11-14T10:00:00Z')
                     + json.dumps({'type': 'user', 'message': {'content': 'hi'}}) + '\n'
                     + 'not json "usage"\n', encoding='utf-8')
        ev = read_lines()
        self.assertEqual(ev, [('2026-11-14T10:00:00Z', 100)])

    def test_only_appended_bytes_are_read_again(self):
        f = self.proj / 'a.jsonl'
        f.write_text(claude_line('2026-11-14T10:00:00Z'), encoding='utf-8')
        self.assertEqual(len(read_lines()), 1)
        with mock.patch.object(collectors.json, 'loads', wraps=json.loads) as loads:
            self.assertEqual(len(read_lines()), 1)
            self.assertEqual(loads.call_count, 0)      # unchanged file: nothing parsed
            with open(f, 'a', encoding='utf-8') as h:
                h.write(claude_line('2026-11-14T10:05:00Z'))
            self.assertEqual(len(read_lines()), 2)
            self.assertEqual(loads.call_count, 1)      # only the new line

    def test_half_written_line_waits(self):
        f = self.proj / 'a.jsonl'
        line = claude_line('2026-11-14T10:00:00Z')
        f.write_text(line[:20], encoding='utf-8')
        self.assertEqual(read_lines(), [])
        with open(f, 'a', encoding='utf-8') as h:
            h.write(line[20:])
        self.assertEqual(len(read_lines()), 1)

    def test_shrunk_file_is_read_from_start(self):
        f = self.proj / 'a.jsonl'
        f.write_text(claude_line('2026-11-14T10:00:00Z') * 3, encoding='utf-8')
        self.assertEqual(len(read_lines()), 3)
        f.write_text(claude_line('2026-11-14T11:00:00Z'), encoding='utf-8')
        self.assertEqual(len(read_lines()), 1)

    def test_old_and_deleted_files_dropped(self):
        old = self.proj / 'old.jsonl'
        old.write_text(claude_line('2026-08-01T10:00:00Z'), encoding='utf-8')
        t = time.time() - (collectors.MAX_FILE_AGE_DAYS + 1) * 86400
        os.utime(old, (t, t))
        new = self.proj / 'new.jsonl'
        new.write_text(claude_line('2026-11-14T10:00:00Z'), encoding='utf-8')
        self.assertEqual(len(read_lines()), 1)
        new.unlink()
        self.assertEqual(read_lines(), [])
        self.assertFalse([k for k in collectors._INC if k[0] == 'lines'])

    def test_large_file_memory_stays_small(self):
        import tracemalloc
        f = self.proj / 'big.jsonl'
        filler = json.dumps({'type': 'user', 'message': {'content': 'x' * 2000}}) + '\n'
        with open(f, 'w', encoding='utf-8') as h:
            for i in range(20000):                    # ~40 MB, 1 in 10 lines has usage
                h.write(claude_line('2026-11-14T10:00:00Z') if i % 10 == 0 else filler)
        tracemalloc.start()
        ev = read_lines()
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertEqual(len(ev), 2000)
        self.assertLess(peak, 8 * 2**20, f'peak {peak / 2**20:.1f} MB')


class Codex(Base):
    def test_codex_rate_limits_latest_snapshot(self):
        d = self.home / '.codex' / 'sessions'
        d.mkdir(parents=True)
        snap = lambda ts, pct: json.dumps({'timestamp': ts, 'payload': {'rate_limits': {
            'plan_type': 'plus',
            'primary': {'used_percent': pct, 'resets_at': 1800000000},
            'secondary': {'used_percent': 1, 'resets_at': 1800000000}}}}) + '\n'
        (d / 's.jsonl').write_text(snap('2026-11-14T10:00:00Z', 10)
                                   + snap('2026-11-14T11:00:00Z', 42), encoding='utf-8')
        rl = collectors.codex_rate_limits()
        self.assertEqual(rl['h5']['pct'], 42.0)
        self.assertEqual(rl['plan'], 'Plus')

    def test_hosted_models_are_not_services(self):
        self.assertNotIn('grok', collectors.measured_at())
        self.assertNotIn('glm', collectors.measured_at())


class ClaudeRemoteBackoff(Base):
    def setUp(self):
        super().setUp()
        (self.home / '.claude').mkdir(exist_ok=True)
        (self.home / '.claude' / '.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'accessToken': 'test'}}), encoding='utf-8')
        collectors._remote_cache.update(at=0.0, ok=0.0, data=None, retry=0.0)
        self._dbg = mock.patch.object(collectors, '_dbg')
        self._dbg.start()

    def tearDown(self):
        self._dbg.stop()
        collectors._remote_cache.update(at=0.0, ok=0.0, data=None, retry=0.0)
        super().tearDown()

    def test_429_waits_ten_minutes(self):
        err = urllib.error.HTTPError('u', 429, 'Too Many Requests', {}, None)
        with mock.patch.object(collectors, '_urlopen', side_effect=err) as op:
            self.assertIsNone(collectors.claude_remote_usage())
            self.assertIsNone(collectors.claude_remote_usage())
            self.assertEqual(op.call_count, 1)         # second call did not hit the server
        self.assertGreater(collectors._remote_cache['retry'] - time.time(), 590)

    def test_failure_keeps_last_snapshot_however_old(self):
        snap = {'h5': {'pct': 5.0, 'reset': '2026-11-14T16:00:00+00:00', 'pool': None}}
        collectors._remote_cache.update(at=time.time() - 3 * 3600, data=snap, retry=0.0)
        err = urllib.error.HTTPError('u', 429, 'Too Many Requests', {}, None)
        with mock.patch.object(collectors, '_urlopen', side_effect=err):
            for _ in range(2):                                      # the second one is during the back-off
                row = collectors.claude_remote_usage()['h5']
                self.assertEqual((row['pct'], row['note']), (5.0, 'read 3h ago'))
            for age, text in ((300, None), (1200, 'read 20m ago'), (5400, 'read 90m ago'), (3 * 86400, 'read 3d ago')):
                collectors._remote_cache.update(ok=time.time() - age)
                self.assertEqual(collectors.claude_remote_usage()['h5'].get('note'), text)


class ClaudeFableAndCredit(Base):
    API = {'five_hour': {'utilization': 5.0, 'resets_at': '2026-11-14T16:00:00+00:00'},
           'seven_day': {'utilization': 74.0, 'resets_at': '2026-11-15T12:00:00+00:00'},
           'limits': [{'kind': 'weekly_all', 'percent': 74},
                      {'kind': 'weekly_scoped', 'percent': 53,
                       'resets_at': '2026-11-15T12:00:00+00:00',
                       'scope': {'model': {'display_name': 'Fable'}}}],
           'extra_usage': {'is_enabled': False, 'used_credits': 766.0,
                           'currency': 'EUR', 'decimal_places': 2},
           'spend': {'balance': None}}

    def setUp(self):
        super().setUp()
        (self.home / '.claude').mkdir(exist_ok=True)
        (self.home / '.claude' / '.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'accessToken': 'test'}}), encoding='utf-8')
        collectors._remote_cache.update(at=0.0, ok=0.0, data=None, retry=0.0)

    def tearDown(self):
        collectors._remote_cache.update(at=0.0, ok=0.0, data=None, retry=0.0)
        super().tearDown()

    def _fetch(self, api):
        body = json.dumps(api).encode()
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = body
        with mock.patch.object(collectors, '_urlopen', return_value=resp):
            return collectors.claude_remote_usage()

    def test_fable_is_the_third_row(self):
        res = self._fetch(self.API)
        self.assertEqual(res['month']['pct'], 53.0)
        self.assertEqual(res['month']['period'], 'week')
        self.assertEqual(res['month']['label'], 'Fable')
        self.assertNotIn('credit', res)            # no credits added

    def test_snapshot_survives_a_restart(self):
        self._fetch(self.API)
        self.assertTrue(self.snap.is_file())
        collectors._remote_cache.update(at=0.0, ok=0.0, data=None, retry=0.0, loaded=False)
        err = urllib.error.HTTPError('u', 429, 'Too Many Requests', {}, None)
        with mock.patch.object(collectors, '_urlopen', side_effect=err), \
                mock.patch.object(collectors, '_dbg'):
            res = collectors.claude_remote_usage(max_age=0)  # exercise 429 after a disk restore
            self.assertTrue(err.closed)
            self.assertGreater(collectors._remote_cache['retry'], time.time())
        self.assertEqual(res['week']['pct'], 74.0)
        self.assertEqual(res['month']['label'], 'Fable')

    def test_added_credit_is_shown(self):
        api = dict(self.API, spend={'balance': {'amount_minor': 1250, 'currency': 'USD',
                                                'exponent': 2}})
        self.assertEqual(self._fetch(api)['credit'], '+$12.50')
        api = dict(self.API, spend={}, extra_usage={
            'is_enabled': True, 'monthly_limit': 2000, 'used_credits': 766.0,
            'currency': 'EUR', 'decimal_places': 2})
        self.assertEqual(collectors._claude_credit(api), '+€12.34')


class Antigravity(Base):
    @mock.patch.object(collectors, '_agy_cli_usage', return_value=None)
    def test_three_quota_groups(self, _cli):
        models = {
            'gemini-3.8-flash-high': {'modelProvider': 'MODEL_PROVIDER_GOOGLE', 'quotaInfo': {
                'remainingFraction': 0.75, 'resetTime': '2026-11-14T17:13:11Z'}},
            'gemini-4-hydrogen-low': {'modelProvider': 'MODEL_PROVIDER_GOOGLE', 'quotaInfo': {
                'remainingFraction': 1, 'resetTime': '2026-11-14T17:13:11Z'}},
            'gemini-4-argon-medium': {'modelProvider': 'MODEL_PROVIDER_GOOGLE', 'quotaInfo': {
                'remainingFraction': 1, 'resetTime': '2026-11-21T12:13:11Z'}},
            'claude-opus-5-5-high': {'modelProvider': 'MODEL_PROVIDER_ANTHROPIC', 'quotaInfo': {
                'remainingFraction': 0.4807164, 'resetTime': '2026-11-16T13:35:09Z'}},
            'chat_20706': {'modelProvider': 'MODEL_PROVIDER_GOOGLE',
                           'quotaInfo': {'remainingFraction': 1}},
            'gemini-4-carbon-disabled': {'quotaInfo': None}}
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps({'models': models}).encode()
        collectors._antigravity_cache.update(at=0.0, data=None, plan=None)
        with mock.patch.object(collectors, '_antigravity_credential',
                               return_value={'refresh_token': 'r'}), \
                mock.patch.object(collectors, '_antigravity_access', return_value='a'), \
                mock.patch.object(collectors, '_antigravity_plan', return_value='Pro'), \
                mock.patch.object(collectors, '_urlopen', return_value=resp):
            res = collectors.antigravity_usage()
        collectors._antigravity_cache.update(at=0.0, data=None, plan=None)
        self.assertEqual(res['plan'], 'Pro')
        self.assertAlmostEqual(res['h5']['pct'], 25.0)               # most-used Gemini model
        self.assertEqual(res['h5']['reset'], '2026-11-14T17:13:11Z')
        self.assertAlmostEqual(res['week']['pct'], 51.92836, places=3)
        self.assertEqual(res['month']['label'], 'Argon')
        self.assertEqual(res['month']['period'], 'week')
        self.assertIsNone(res['month']['reset'])                    # unused: no clock yet
        self.assertEqual(res['month']['note'], 'starts with next use')
        self.assertEqual(res['na'], [])


class AntigravityPlan(unittest.TestCase):
    def _plan(self, answer):
        collectors._antigravity_cache.update(plan=None, plan_at=0)
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps(answer).encode()
        with mock.patch.object(collectors, '_urlopen', return_value=resp):
            plan = collectors._antigravity_plan('a', time.time())
        collectors._antigravity_cache.update(plan=None, plan_at=0)
        return plan

    def test_paid_tier_wins_over_current_tier(self):
        self.assertEqual(self._plan({'currentTier': {'id': 'free-tier'},
                                     'paidTier': {'id': 'g1-pro-tier'}}), 'Pro')
        self.assertEqual(self._plan({'paidTier': {'id': 'g1-ultra-tier'}}), 'Ultra')
        self.assertEqual(self._plan({'currentTier': {'id': 'free-tier'}}), 'Free')


class CursorAndMistral(Base):
    def test_cursor_401_reports_signed_out(self):
        collectors._cursor_cache.update(at=0.0, data=None)
        err = urllib.error.HTTPError('u', 401, 'Unauthorized', {}, None)
        with mock.patch.object(collectors, '_cursor_token', return_value=('t', 'pro')), \
                mock.patch.object(collectors, '_urlopen', side_effect=err):
            self.assertTrue(collectors.cursor_usage()['signed_out'])
        collectors._cursor_cache.update(at=0.0, data=None)

    def test_mistral_402_reports_blocked(self):
        collectors._mistral_cache.update(at=0.0, data=None)
        err = urllib.error.HTTPError('u', 402, 'Payment Required', {}, None)
        with mock.patch.object(collectors, '_mistral_key', return_value='k'), \
                mock.patch.object(collectors, '_urlopen', side_effect=err):
            res = collectors.mistral_usage()
        self.assertTrue(res['month']['na'])
        self.assertIn('payment', res['month']['note'])
        self.assertEqual(res['na'], ['h5', 'week'])
        collectors._mistral_cache.update(at=0.0, data=None)

    def test_mistral_month_from_headers(self):
        collectors._mistral_cache.update(at=0.0, data=None)

        class Resp:
            headers = {'x-ratelimit-limit-tokens-month': '1000000',
                       'x-ratelimit-remaining-tokens-month': '250000'}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{}'
        with mock.patch.object(collectors, '_mistral_key', return_value='k'), \
                mock.patch.object(collectors, '_urlopen', return_value=Resp()):
            res = collectors.mistral_usage()
        self.assertAlmostEqual(res['month']['pct'], 75.0)
        reset = datetime.fromisoformat(res['month']['reset'])
        self.assertEqual((reset.day, reset.hour), (1, 0))
        self.assertGreater(reset, datetime.now(reset.tzinfo))
        collectors._mistral_cache.update(at=0.0, data=None)

    def test_mistral_probe_uses_a_mistral_model(self):
        vibe = self.home / '.vibe'
        vibe.mkdir()
        cfg = vibe / 'config.toml'
        cases = [('active_model = "glm"\n[[models]]\nalias = "glm"\nname = "zai-glm-5-3"\n',
                  'mistral-small-latest'),
                 ('active_model = "dev"\n[[models]]\nalias = "dev"\nname = "devstral-medium-latest"\n',
                  'devstral-medium-latest'),
                 ('active_model = "mistral-large-latest"\n', 'mistral-large-latest')]
        for text, want in cases:
            cfg.write_text(text, encoding='utf-8')
            self.assertEqual(collectors._mistral_active_model(), want)


class DebugLog(unittest.TestCase):
    def test_one_line_per_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / 'collectors.py'
            with mock.patch.object(collectors, '__file__', str(fake)):
                collectors._dbg('a')
                collectors._dbg('b')
            lines = (Path(tmp) / 'clawus-debug.log').read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 2)


if __name__ == '__main__':
    unittest.main()
